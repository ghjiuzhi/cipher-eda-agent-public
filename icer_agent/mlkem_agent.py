from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from .passport import DesignPassport
from .ppa import rank_candidates
from .project_config import ProjectConfig
from .runtime.classifier import classify_failure
from .vivado import VivadoRunResult, build_vivado_batch_command, parse_vivado_metrics, run_vivado_batch
from .mlkem_frontier import generate_mlkem_followups


VivadoRunner = Callable[[Path, Path, str | Path], VivadoRunResult]


class MLKEMAgentController:
    """Baseline-driven ML-KEM project adapter.

    The first migration stage intentionally avoids algorithm-specific RTL
    generation. It proves that the runtime can ingest and evaluate a non-AES
    crypto IP project through the same project entrypoint.
    """

    def __init__(
        self,
        *,
        config: ProjectConfig,
        provider: object | None = None,
        synth_runner: VivadoRunner | None = None,
        implementation_runner: VivadoRunner | None = None,
        llm_timeout_sec: float = 180.0,
        focus_candidates: list[str] | None = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.synth_runner = synth_runner
        self.implementation_runner = implementation_runner
        self.llm_timeout_sec = llm_timeout_sec
        self.focus_candidates = focus_candidates or []

    def run(self, *, dry_run: bool = False) -> dict[str, object]:
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        run_dir = self.config.runs_dir / timestamp
        passport = DesignPassport(run_dir=run_dir, flow=self.config.name)

        _require_hdl_files(self.config.baseline_rtl_dir, "baseline RTL")
        candidate_dir = self._prepare_baseline_candidate(run_dir)
        self._write_algorithm_facts(run_dir)
        self._write_candidate_manifest(run_dir)
        self._write_migration_report(run_dir, dry_run=dry_run)

        passport.record_step(
            stage="mlkem_project_load",
            status="passed",
            inputs=[str(self.config.config_path), str(self.config.baseline_rtl_dir), str(self.config.testbench_dir)],
            outputs=[
                "analysis/algorithm_facts.json",
                "candidate_manifest.json",
                "candidates/baseline",
                "mlkem_migration_report.md",
            ],
            command=None,
            log_path=None,
            summary="Loaded ML-KEM-512 baseline project into an isolated run directory.",
            metrics={
                "algorithm": self.config.algorithm,
                "top_module": self.config.top_module,
                "scenario": self.config.scenario.name,
                "candidate_count": 1,
            },
            stage_policy={
                "protect_original_source": self.config.agent.protect_original_source,
                "source_mode": self.config.source_mode,
                "from_scratch_rtl_generation": False,
            },
        )
        passport.write()

        if dry_run:
            self._write_auto_run_queue(run_dir)
            passport.record_step(
                stage="mlkem_baseline_plan",
                status="skipped",
                inputs=["candidates/baseline"],
                outputs=["auto_run_queue.json"],
                command=" ".join(build_vivado_batch_command(Path("scripts/run_synth.tcl"), executable=self._vivado_executable())),
                log_path=None,
                summary="Dry run only: ML-KEM KAT simulation, synthesis, optional implementation, and PPA ledger are planned.",
                metrics={"llm_timeout_sec": self.llm_timeout_sec},
            )
            passport.write()
            status = "dry_run_ready"
        else:
            status = self._run_baseline_synth(candidate_dir, passport)

        record = {
            "flow": self.config.name,
            "algorithm": self.config.algorithm,
            "run_dir": str(run_dir),
            "final_status": status,
            "passport": str(run_dir / "design_passport.json"),
            "candidate_manifest": str(run_dir / "candidate_manifest.json"),
            "algorithm_facts": str(run_dir / "analysis" / "algorithm_facts.json"),
        }
        _write(run_dir / "flow_record.json", json.dumps(record, ensure_ascii=False, indent=2))
        return record

    def _prepare_baseline_candidate(self, run_dir: Path) -> Path:
        return self._prepare_candidate(run_dir, name="baseline")

    def _prepare_candidate(self, run_dir: Path, *, name: str, synth_directive: str | None = None) -> Path:
        candidate_dir = run_dir / "candidates" / name
        _copy_tree_contents(self.config.baseline_rtl_dir, candidate_dir / "rtl")
        _copy_tree_contents(self.config.testbench_dir, candidate_dir / "tb")
        if self.config.constraints_dir.exists():
            _copy_tree_contents(self.config.constraints_dir, candidate_dir / "constraints")
        models_dir = self.config.project_dir / "models"
        if models_dir.exists():
            _copy_tree_contents(models_dir, candidate_dir / "models")
        ip_dir = self.config.project_dir / "ip"
        if ip_dir.exists():
            _copy_tree_contents(ip_dir, candidate_dir / "ip")
        (candidate_dir / "scripts").mkdir(parents=True, exist_ok=True)
        synth_tcl = _build_mlkem_vivado_tcl(
            top_module=self.config.top_module,
            part=self.config.vivado.part,
            clock_period_ns=self.config.vivado.clock_period_ns,
            synth_directive=synth_directive,
        )
        _write(candidate_dir / "scripts" / "run_synth.tcl", synth_tcl)
        if self.config.vivado.implementation_enabled:
            impl_tcl = _build_mlkem_implementation_tcl(
                top_module=self.config.top_module,
                part=self.config.vivado.part,
                clock_period_ns=self.config.vivado.clock_period_ns,
                synth_directive=self.config.vivado.synth_directive,
                place_directive=self.config.vivado.place_directive,
                route_directive=self.config.vivado.route_directive,
            )
            _write(candidate_dir / "scripts" / "run_implementation.tcl", impl_tcl)
        return candidate_dir

    def _write_algorithm_facts(self, run_dir: Path) -> None:
        facts = {
            "algorithm": self.config.algorithm,
            "algorithm_normalized": "ml-kem-512",
            "family": "post_quantum_kem",
            "standard": "NIST FIPS 203",
            "hash_xof_standard": "NIST FIPS 202 SHA3/SHAKE",
            "operations": ["keygen", "encaps", "decaps"],
            "core_structures": ["ntt", "polyvec", "mod_q", "shake", "kat"],
            "security_parameter": "512",
            "optimization_mode": "baseline_driven",
            "from_scratch_rtl_generation": False,
        }
        _write(run_dir / "analysis" / "algorithm_facts.json", json.dumps(facts, ensure_ascii=False, indent=2))

    def _write_candidate_manifest(self, run_dir: Path) -> None:
        manifest = {
            "algorithm": self.config.algorithm,
            "source_policy": {
                "protect_original_source": self.config.agent.protect_original_source,
                "writes_are_confined_to_run_dir": True,
            },
            "candidates": [
                {
                    "name": "baseline",
                    "kind": "baseline",
                    "algorithm": self.config.algorithm,
                    "top_module": self.config.top_module,
                    "rtl": "candidates/baseline/rtl",
                    "testbench": "candidates/baseline/tb",
                    "constraints": "candidates/baseline/constraints",
                    "baseline_driven_only": True,
                }
            ],
        }
        _write(run_dir / "candidate_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    def _write_auto_run_queue(self, run_dir: Path) -> None:
        queue = {
            "algorithm": self.config.algorithm,
            "dry_run": True,
            "queue": [
                {
                    "candidate": "baseline",
                    "stages": ["kat_sim", "synth", "ooc_implementation"],
                    "kat_oracle": "models",
                    "writes": ["candidates/baseline/reports", "candidates/baseline/metrics.json", "ppa_summary.json"],
                }
            ],
        }
        _write(run_dir / "auto_run_queue.json", json.dumps(queue, ensure_ascii=False, indent=2))

    def _write_migration_report(self, run_dir: Path, *, dry_run: bool) -> None:
        report = (
            "# ML-KEM-512 Migration Report\n\n"
            "Mode: baseline-driven crypto IP adapter.\n\n"
            "Algorithm facts: kem, ml-kem-512, keygen, encaps, decaps, ntt, shake.\n\n"
            "Source policy: the baseline RTL, testbench, constraints, and optional KAT models are copied into the run directory; "
            "the source project is not rewritten.\n\n"
            f"Dry run: {str(dry_run).lower()}.\n\n"
            "Next evidence gates: fixed KAT simulation, Vivado synthesis, optional OOC implementation, then PPA ranking.\n"
        )
        _write(run_dir / "mlkem_migration_report.md", report)

    def _run_baseline_synth(self, candidate_dir: Path, passport: DesignPassport) -> str:
        executable = self._vivado_executable()
        if _is_file_like_executable(self.config.vivado.executable) and not self.config.vivado.executable.exists():
            passport.record_step(
                stage="mlkem_vivado_environment",
                status="failed",
                inputs=[str(self.config.vivado.executable)],
                outputs=[],
                command=None,
                log_path=None,
                summary=f"Configured Vivado executable does not exist: {self.config.vivado.executable}",
                failure_class="infrastructure_failure",
            )
            passport.write()
            return "infrastructure_failed"

        candidate_record = self._run_synth_candidate(candidate_dir, name="baseline", stage="mlkem_vivado_baseline", passport=passport)

        if self.config.vivado.implementation_enabled and candidate_record["passed"]:
            implementation_record = self._run_baseline_implementation(candidate_dir, passport)
            candidate_record["implementation"] = implementation_record
            if implementation_record["passed"]:
                candidate_record["metrics"] = implementation_record["metrics"]
            _write(candidate_dir / "metrics.json", json.dumps(candidate_record, ensure_ascii=False, indent=2))
            if not implementation_record["passed"]:
                return "implementation_failed"

        candidate_records = [candidate_record]
        summary = self._rank_candidate_records(candidate_records)
        run_dir = candidate_dir.parent.parent
        if summary["ranked"] and self.config.agent.autonomy_mode == "evidence_converged":
            summary = self._run_mlkem_ppa_campaign(run_dir, candidate_records, summary, passport)
        _write(run_dir / "ppa_summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
        passport.record_step(
            stage="mlkem_ppa_ranking",
            status="passed" if summary["ranked"] else "failed",
            inputs=["candidates/*/metrics.json"],
            outputs=["ppa_summary.json"],
            command=None,
            log_path=None,
            summary="Ranked ML-KEM baseline candidate using the project PPA objective weights.",
            metrics={"passing_candidates": len(summary["ranked"]), "rejected_candidates": len(summary["rejected"])},
        )
        passport.write()
        return "completed" if summary["ranked"] else "no_passing_candidates"

    def _run_synth_candidate(self, candidate_dir: Path, *, name: str, stage: str, passport: DesignPassport) -> dict[str, Any]:
        executable = self._vivado_executable()
        result = self._run_vivado_candidate(candidate_dir, executable)
        log_text = result.stdout + result.stderr
        metrics = parse_vivado_metrics(candidate_dir / "reports") if result.passed else {}
        failure = None if result.passed else classify_failure("vivado_synth", log_text).value
        candidate_record = {
            "name": name,
            "passed": result.passed,
            "metrics": metrics,
            "command": result.command,
            "log_path": str(result.log_path),
            "failure_class": failure,
            "returncode": result.returncode,
        }
        _write(candidate_dir / "metrics.json", json.dumps(candidate_record, ensure_ascii=False, indent=2))
        passport.record_step(
            stage=stage,
            status="passed" if result.passed else "failed",
            inputs=[f"candidates/{name}"],
            outputs=[f"candidates/{name}/reports", f"candidates/{name}/metrics.json"],
            command=result.command,
            log_path=str(result.log_path),
            summary=f"ML-KEM Vivado synthesis for {name} returncode={result.returncode}",
            metrics=metrics,
            failure_class=failure,
        )
        passport.write()
        return candidate_record

    def _rank_candidate_records(self, candidate_records: list[dict[str, Any]]) -> dict[str, Any]:
        return rank_candidates(
            candidate_records,
            weights=self.config.scenario.objective_weights,
            min_wns_ns=float(self.config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
        )

    def _run_mlkem_ppa_campaign(
        self,
        run_dir: Path,
        candidate_records: list[dict[str, Any]],
        summary: dict[str, Any],
        passport: DesignPassport,
    ) -> dict[str, Any]:
        iterations: list[dict[str, Any]] = []
        generated_followups: list[str] = []
        best_by_iteration: list[dict[str, Any]] = []
        stop_reason = "not_started"
        already_run = {str(record.get("name")) for record in candidate_records}
        existing_candidates = {path.name for path in (run_dir / "candidates").iterdir() if path.is_dir()}
        closed_directions: set[str] = set()

        for iteration_index in range(max(0, self.config.agent.max_campaign_iterations)):
            frontier = generate_mlkem_followups(
                summary,
                already_run=already_run,
                existing_candidates=existing_candidates,
                closed_directions=closed_directions,
                max_followups=self.config.agent.max_followups_per_iteration,
            )
            followups = list(frontier.get("followups") or [])
            if not followups:
                stop_reason = str(frontier.get("stop_reason") or "no_runnable_followups")
                break

            iteration_results: list[dict[str, Any]] = []
            for followup in followups:
                name = str(followup["name"])
                candidate_dir = self._prepare_candidate(run_dir, name=name, synth_directive=followup.get("synth_directive"))
                record = self._run_synth_candidate(
                    candidate_dir,
                    name=name,
                    stage="mlkem_ppa_campaign_iteration",
                    passport=passport,
                )
                record["direction_id"] = followup.get("direction_id")
                record["candidate_tier"] = followup.get("candidate_tier")
                record["optimization_type"] = followup.get("optimization_type")
                _write(candidate_dir / "metrics.json", json.dumps(record, ensure_ascii=False, indent=2))
                candidate_records.append(record)
                iteration_results.append(record)
                generated_followups.append(name)
                already_run.add(name)
                existing_candidates.add(name)

            summary = self._rank_candidate_records(candidate_records)
            best = dict(summary["ranked"][0]) if summary.get("ranked") else {}
            if best:
                best_by_iteration.append({"name": best.get("name"), "metrics": best.get("metrics", {})})
            iterations.append(
                {
                    "index": iteration_index,
                    "generated_followups": [str(item["name"]) for item in followups],
                    "results": iteration_results,
                    "best": best,
                    "stop_reason": "iteration_complete",
                }
            )

        if stop_reason == "not_started":
            stop_reason = "max_campaign_iterations_reached"
        state = {
            "iterations": iterations,
            "generated_followups": generated_followups,
            "best_by_iteration": best_by_iteration,
            "closed_directions": sorted(closed_directions),
            "stop_reason": stop_reason,
        }
        _write(run_dir / "mlkem_campaign_state.json", json.dumps(state, ensure_ascii=False, indent=2))
        _write(run_dir / "mlkem_campaign_summary.md", _mlkem_campaign_summary_markdown(state))
        return summary

    def _run_baseline_implementation(self, candidate_dir: Path, passport: DesignPassport) -> dict[str, Any]:
        executable = self._vivado_executable()
        result = self._run_vivado_implementation(candidate_dir, executable)
        log_text = result.stdout + result.stderr
        metrics = parse_vivado_metrics(candidate_dir / "reports") if result.passed else {}
        failure = None if result.passed else classify_failure("vivado_implementation", log_text).value
        implementation_record = {
            "name": "baseline",
            "passed": result.passed,
            "metrics": metrics,
            "command": result.command,
            "log_path": str(result.log_path),
            "failure_class": failure,
            "returncode": result.returncode,
        }
        _write(candidate_dir / "implementation_metrics.json", json.dumps(implementation_record, ensure_ascii=False, indent=2))
        passport.record_step(
            stage="mlkem_implementation_baseline",
            status="passed" if result.passed else "failed",
            inputs=["candidates/baseline", "candidates/baseline/metrics.json"],
            outputs=["candidates/baseline/reports", "candidates/baseline/implementation_metrics.json"],
            command=result.command,
            log_path=str(result.log_path),
            summary=f"ML-KEM baseline Vivado implementation returncode={result.returncode}",
            metrics=metrics,
            failure_class=failure,
        )
        passport.write()
        return implementation_record

    def _run_vivado_candidate(self, candidate_dir: Path, executable: str | Path) -> VivadoRunResult:
        if self.synth_runner is not None:
            return self.synth_runner(candidate_dir, Path("scripts/run_synth.tcl"), executable)
        return run_vivado_batch(run_dir=candidate_dir, script_path=Path("scripts/run_synth.tcl"), executable=executable)

    def _run_vivado_implementation(self, candidate_dir: Path, executable: str | Path) -> VivadoRunResult:
        if self.implementation_runner is not None:
            return self.implementation_runner(candidate_dir, Path("scripts/run_implementation.tcl"), executable)
        return run_vivado_batch(run_dir=candidate_dir, script_path=Path("scripts/run_implementation.tcl"), executable=executable)

    def _vivado_executable(self) -> str | Path:
        return self.config.vivado.executable or Path("vivado")


def _is_file_like_executable(executable: Path | None) -> bool:
    if executable is None:
        return False
    return executable.is_absolute() or executable.parent != Path(".")


def _copy_tree_contents(source: Path, destination: Path) -> None:
    if not source.exists():
        raise FileNotFoundError(f"Required project path does not exist: {source}")
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target, dirs_exist_ok=True)
        else:
            shutil.copy2(child, target)


def _require_hdl_files(path: Path, label: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Required project path does not exist: {path}")
    if not any(child.is_file() and child.suffix.lower() in {".v", ".sv", ".vhd", ".vhdl"} for child in path.iterdir()):
        raise ValueError(f"{label} directory must contain at least one Verilog/SystemVerilog file: {path}")


def _build_mlkem_vivado_tcl(*, top_module: str, part: str, clock_period_ns: float, synth_directive: str | None = None) -> str:
    synth_line = (
        f"synth_design -top $top_module -part $part_name -directive {synth_directive}"
        if synth_directive
        else "synth_design -top $top_module -part $part_name"
    )
    return f"""set top_module {top_module}
set part_name {part}
set report_dir reports
set output_dir outputs
file mkdir $report_dir
file mkdir $output_dir
create_project -in_memory -part $part_name
set ip_files [glob -nocomplain ip/*/*.xci ip/*/*/*.xci]
if {{[llength $ip_files] > 0}} {{
  foreach ip_file $ip_files {{
    read_ip $ip_file
  }}
  catch {{upgrade_ip [get_ips]}} upgrade_ip_msg
  generate_target synthesis [get_ips]
  synth_ip [get_ips] -force
  set ip_synth_vhdl [glob -nocomplain ip/*/*/synth/*.vhd]
  if {{[llength $ip_synth_vhdl] > 0}} {{
    read_vhdl $ip_synth_vhdl
  }}
}}
if {{[llength [glob -nocomplain rtl/*.v rtl/*.sv]] > 0}} {{
  read_verilog -sv [glob -nocomplain rtl/*.v rtl/*.sv]
}}
if {{[llength [glob -nocomplain rtl/*.vhd rtl/*.vhdl]] > 0}} {{
  read_vhdl [glob -nocomplain rtl/*.vhd rtl/*.vhdl]
}}
if {{[llength [glob -nocomplain constraints/*.xdc]] > 0}} {{
  read_xdc [glob -nocomplain constraints/*.xdc]
}} else {{
  create_clock -period {clock_period_ns} [get_ports clk]
}}
{synth_line}
report_utilization -file $report_dir/utilization.rpt
report_timing_summary -file $report_dir/timing_summary.rpt
report_power -file $report_dir/power.rpt
write_checkpoint -force $output_dir/${{top_module}}_synth.dcp
"""


def _build_mlkem_implementation_tcl(
    *,
    top_module: str,
    part: str,
    clock_period_ns: float,
    synth_directive: str | None = None,
    place_directive: str | None = None,
    route_directive: str | None = None,
) -> str:
    synth_line = (
        f"synth_design -top $top_module -part $part_name -mode out_of_context -directive {synth_directive}"
        if synth_directive
        else "synth_design -top $top_module -part $part_name -mode out_of_context"
    )
    place_line = f"place_design -directive {place_directive}" if place_directive else "place_design"
    route_line = f"route_design -directive {route_directive}" if route_directive else "route_design"
    return f"""set top_module {top_module}
set part_name {part}
set report_dir reports
set output_dir outputs
file mkdir $report_dir
file mkdir $output_dir
create_project -in_memory -part $part_name
set ip_files [glob -nocomplain ip/*/*.xci ip/*/*/*.xci]
if {{[llength $ip_files] > 0}} {{
  foreach ip_file $ip_files {{
    read_ip $ip_file
  }}
  catch {{upgrade_ip [get_ips]}} upgrade_ip_msg
  generate_target synthesis [get_ips]
  synth_ip [get_ips] -force
  set ip_synth_vhdl [glob -nocomplain ip/*/*/synth/*.vhd]
  if {{[llength $ip_synth_vhdl] > 0}} {{
    read_vhdl $ip_synth_vhdl
  }}
}}
if {{[llength [glob -nocomplain rtl/*.v rtl/*.sv]] > 0}} {{
  read_verilog -sv [glob -nocomplain rtl/*.v rtl/*.sv]
}}
if {{[llength [glob -nocomplain rtl/*.vhd rtl/*.vhdl]] > 0}} {{
  read_vhdl [glob -nocomplain rtl/*.vhd rtl/*.vhdl]
}}
if {{[llength [glob -nocomplain constraints/*.xdc]] > 0}} {{
  read_xdc [glob -nocomplain constraints/*.xdc]
}} else {{
  create_clock -period {clock_period_ns} [get_ports clk]
}}
{synth_line}
opt_design
{place_line}
{route_line}
report_utilization -file $report_dir/implementation_utilization.rpt
report_timing_summary -file $report_dir/implementation_timing_summary.rpt
report_power -file $report_dir/implementation_power.rpt
report_route_status -file $report_dir/route_status.rpt
report_drc -file $report_dir/drc.rpt
write_checkpoint -force $output_dir/${{top_module}}_impl.dcp
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def _mlkem_campaign_summary_markdown(state: dict[str, Any]) -> str:
    rows = ["# ML-KEM Autonomous PPA Campaign", "", f"Stop reason: `{state.get('stop_reason', '')}`.", ""]
    generated = list(state.get("generated_followups") or [])
    rows.append("Generated follow-ups: " + (", ".join(f"`{name}`" for name in generated) if generated else "none") + ".")
    rows.append("")
    for item in state.get("best_by_iteration") or []:
        metrics = dict(item.get("metrics") or {})
        rows.append(
            f"- Best: `{item.get('name')}` LUT={metrics.get('lut')} FF={metrics.get('ff')} "
            f"BRAM={metrics.get('bram')} DSP={metrics.get('dsp')} WNS={metrics.get('wns_ns')}"
        )
    return "\n".join(rows) + "\n"
