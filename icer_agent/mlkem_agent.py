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

    def _prepare_candidate(
        self,
        run_dir: Path,
        *,
        name: str,
        synth_directive: str | None = None,
        synth_options: list[str] | None = None,
        tcl_marker: str | None = None,
        architecture_plan: dict[str, Any] | None = None,
    ) -> Path:
        candidate_dir = run_dir / "candidates" / name
        _copy_tree_contents(self.config.baseline_rtl_dir, candidate_dir / "rtl")
        _copy_tree_contents(self.config.testbench_dir, candidate_dir / "tb")
        if self.config.constraints_dir.exists():
            _copy_tree_contents(self.config.constraints_dir, candidate_dir / "constraints")
        models_dir = self.config.project_dir / "models"
        if models_dir.exists():
            _copy_tree_contents(models_dir, candidate_dir / "models")
        ip_dir = _mlkem_candidate_ip_source(run_dir, name=name, project_ip_dir=self.config.project_dir / "ip")
        if ip_dir.exists():
            _copy_tree_contents(ip_dir, candidate_dir / "ip")
        (candidate_dir / "scripts").mkdir(parents=True, exist_ok=True)
        synth_tcl = _build_mlkem_vivado_tcl(
            top_module=self.config.top_module,
            part=self.config.vivado.part,
            clock_period_ns=self.config.vivado.clock_period_ns,
            synth_directive=synth_directive,
            synth_options=synth_options,
            tcl_marker=tcl_marker,
        )
        _write(candidate_dir / "scripts" / "run_synth.tcl", synth_tcl)
        if self.config.vivado.implementation_enabled:
            impl_tcl = _build_mlkem_implementation_tcl(
                top_module=self.config.top_module,
                part=self.config.vivado.part,
                clock_period_ns=self.config.vivado.clock_period_ns,
                synth_directive=synth_directive or self.config.vivado.synth_directive,
                synth_options=synth_options,
                tcl_marker=tcl_marker,
                place_directive=self.config.vivado.place_directive,
                route_directive=self.config.vivado.route_directive,
            )
            _write(candidate_dir / "scripts" / "run_implementation.tcl", impl_tcl)
        if architecture_plan:
            _write(candidate_dir / "architecture_plan.md", _mlkem_architecture_plan_markdown(architecture_plan))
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
        campaign_followups: list[dict[str, Any]] = []
        if self.config.agent.autonomy_mode == "evidence_converged":
            frontier = generate_mlkem_followups(
                {"ranked": [{"name": "baseline", "metrics": {}}], "rejected": []},
                already_run={"baseline"},
                existing_candidates={"baseline"},
                closed_directions=set(),
                max_followups=self.config.agent.max_followups_per_iteration,
            )
            campaign_followups = list(frontier.get("followups") or [])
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
            ]
            + [
                {
                    "candidate": str(followup["name"]),
                    "stages": ["synth", "ooc_implementation"] if self.config.vivado.implementation_enabled else ["synth"],
                    "reason": "autonomous_campaign_followup",
                    "direction_id": followup.get("direction_id"),
                    "candidate_tier": followup.get("candidate_tier"),
                    "writes": [
                        f"candidates/{followup['name']}/reports",
                        f"candidates/{followup['name']}/metrics.json",
                    ],
                }
                for followup in campaign_followups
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
        direction_states: dict[str, dict[str, Any]] = {}
        evidence_level = "implementation_only_pre_kat" if self.config.vivado.implementation_enabled else "synth_only_pre_kat"
        decisions: dict[str, Any] = {"evidence_level": evidence_level, "decisions": {}}
        stop_reason = "not_started"
        already_run = {str(record.get("name")) for record in candidate_records}
        existing_candidates = {path.name for path in (run_dir / "candidates").iterdir() if path.is_dir()}
        closed_directions: set[str] = set()

        for iteration_index in range(max(0, self.config.agent.max_campaign_iterations)):
            prior_summary = summary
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
                candidate_dir = self._prepare_candidate(
                    run_dir,
                    name=name,
                    synth_directive=followup.get("synth_directive"),
                    synth_options=list(followup.get("synth_options") or []),
                    tcl_marker=followup.get("tcl_marker"),
                    architecture_plan=followup,
                )
                record = self._run_synth_candidate(
                    candidate_dir,
                    name=name,
                    stage="mlkem_ppa_campaign_iteration",
                    passport=passport,
                )
                record["direction_id"] = followup.get("direction_id")
                record["candidate_tier"] = followup.get("candidate_tier")
                record["optimization_type"] = followup.get("optimization_type")
                record["algorithmic_frontier"] = followup.get("algorithmic_frontier")
                record["evidence_level"] = decisions["evidence_level"]
                if self.config.vivado.implementation_enabled and record["passed"]:
                    implementation_record = self._run_candidate_implementation(candidate_dir, name=name, passport=passport)
                    record["implementation"] = implementation_record
                    if implementation_record["passed"]:
                        record["metrics"] = implementation_record["metrics"]
                        record["evidence_level"] = "implementation_only_pre_kat"
                    else:
                        record["passed"] = False
                        record["failure_class"] = implementation_record["failure_class"]
                _write(candidate_dir / "metrics.json", json.dumps(record, ensure_ascii=False, indent=2))
                candidate_records.append(record)
                iteration_results.append(record)
                generated_followups.append(name)
                already_run.add(name)
                existing_candidates.add(name)

            summary = self._rank_candidate_records(candidate_records)
            iteration_decisions = _mlkem_auto_advance_decisions(
                prior_summary,
                iteration_results,
                summary,
                evidence_level=str(decisions["evidence_level"]),
            )
            decisions["decisions"].update(iteration_decisions["decisions"])
            closed_directions.update(
                _update_mlkem_direction_states(direction_states, followups, iteration_decisions["decisions"])
            )
            best = dict(summary["ranked"][0]) if summary.get("ranked") else {}
            if best:
                best_by_iteration.append({"name": best.get("name"), "metrics": best.get("metrics", {})})
            iterations.append(
                {
                    "index": iteration_index,
                    "generated_followups": [str(item["name"]) for item in followups],
                    "results": iteration_results,
                    "decisions": iteration_decisions["decisions"],
                    "direction_states": dict(direction_states),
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
            "direction_states": direction_states,
            "closed_directions": sorted(closed_directions),
            "evidence_level": decisions["evidence_level"],
            "stop_reason": stop_reason,
        }
        _write(run_dir / "mlkem_auto_advance_decisions.json", json.dumps(decisions, ensure_ascii=False, indent=2))
        _write(run_dir / "mlkem_campaign_state.json", json.dumps(state, ensure_ascii=False, indent=2))
        _write(run_dir / "mlkem_campaign_summary.md", _mlkem_campaign_summary_markdown(state))
        return summary

    def _run_baseline_implementation(self, candidate_dir: Path, passport: DesignPassport) -> dict[str, Any]:
        return self._run_candidate_implementation(candidate_dir, name="baseline", passport=passport, stage="mlkem_implementation_baseline")

    def _run_candidate_implementation(
        self,
        candidate_dir: Path,
        *,
        name: str,
        passport: DesignPassport,
        stage: str = "mlkem_ppa_campaign_implementation",
    ) -> dict[str, Any]:
        executable = self._vivado_executable()
        result = self._run_vivado_implementation(candidate_dir, executable)
        log_text = result.stdout + result.stderr
        metrics = parse_vivado_metrics(candidate_dir / "reports") if result.passed else {}
        failure = None if result.passed else classify_failure("vivado_implementation", log_text).value
        implementation_record = {
            "name": name,
            "passed": result.passed,
            "metrics": metrics,
            "command": result.command,
            "log_path": str(result.log_path),
            "failure_class": failure,
            "returncode": result.returncode,
        }
        _write(candidate_dir / "implementation_metrics.json", json.dumps(implementation_record, ensure_ascii=False, indent=2))
        passport.record_step(
            stage=stage,
            status="passed" if result.passed else "failed",
            inputs=[f"candidates/{name}", f"candidates/{name}/metrics.json"],
            outputs=[f"candidates/{name}/reports", f"candidates/{name}/implementation_metrics.json"],
            command=result.command,
            log_path=str(result.log_path),
            summary=f"ML-KEM Vivado implementation for {name} returncode={result.returncode}",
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


def _mlkem_candidate_ip_source(run_dir: Path, *, name: str, project_ip_dir: Path) -> Path:
    baseline_ip_dir = run_dir / "candidates" / "baseline" / "ip"
    if name != "baseline" and baseline_ip_dir.exists() and any(baseline_ip_dir.rglob("*.dcp")):
        return baseline_ip_dir
    return project_ip_dir


def _build_mlkem_vivado_tcl(
    *,
    top_module: str,
    part: str,
    clock_period_ns: float,
    synth_directive: str | None = None,
    synth_options: list[str] | None = None,
    tcl_marker: str | None = None,
) -> str:
    synth_line = _mlkem_synth_design_line(synth_directive=synth_directive, synth_options=synth_options)
    marker = f"# {tcl_marker}\n" if tcl_marker else ""
    return f"""set top_module {top_module}
set part_name {part}
set report_dir reports
set output_dir outputs
{marker}file mkdir $report_dir
file mkdir $output_dir
create_project -in_memory -part $part_name
set ip_files [glob -nocomplain ip/*/*.xci ip/*/*/*.xci]
if {{[llength $ip_files] > 0}} {{
  foreach ip_file $ip_files {{
    read_ip $ip_file
  }}
  catch {{upgrade_ip [get_ips]}} upgrade_ip_msg
  set ip_dcp_files [glob -nocomplain ip/*/*/*.dcp ip/*/*/*/*.dcp]
  if {{[llength $ip_dcp_files] > 0}} {{
    puts "Skipping synth_ip because generated IP DCP files are present."
  }} else {{
    generate_target synthesis [get_ips]
    synth_ip [get_ips]
  }}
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
    synth_options: list[str] | None = None,
    tcl_marker: str | None = None,
    place_directive: str | None = None,
    route_directive: str | None = None,
) -> str:
    synth_line = _mlkem_synth_design_line(
        synth_directive=synth_directive,
        synth_options=(["-mode", "out_of_context"] + list(synth_options or [])),
    )
    marker = f"# {tcl_marker}\n" if tcl_marker else ""
    place_line = f"place_design -directive {place_directive}" if place_directive else "place_design"
    route_line = f"route_design -directive {route_directive}" if route_directive else "route_design"
    return f"""set top_module {top_module}
set part_name {part}
set report_dir reports
set output_dir outputs
{marker}file mkdir $report_dir
file mkdir $output_dir
create_project -in_memory -part $part_name
set ip_files [glob -nocomplain ip/*/*.xci ip/*/*/*.xci]
if {{[llength $ip_files] > 0}} {{
  foreach ip_file $ip_files {{
    read_ip $ip_file
  }}
  catch {{upgrade_ip [get_ips]}} upgrade_ip_msg
  set ip_dcp_files [glob -nocomplain ip/*/*/*.dcp ip/*/*/*/*.dcp]
  if {{[llength $ip_dcp_files] > 0}} {{
    puts "Skipping synth_ip because generated IP DCP files are present."
  }} else {{
    generate_target synthesis [get_ips]
    synth_ip [get_ips]
  }}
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


def _mlkem_synth_design_line(*, synth_directive: str | None = None, synth_options: list[str] | None = None) -> str:
    parts = ["synth_design", "-top", "$top_module", "-part", "$part_name"]
    if synth_directive:
        parts.extend(["-directive", str(synth_directive)])
    parts.extend(str(item) for item in (synth_options or []))
    return " ".join(parts)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def _mlkem_auto_advance_decisions(
    prior_summary: dict[str, Any],
    iteration_results: list[dict[str, Any]],
    updated_summary: dict[str, Any],
    *,
    evidence_level: str,
) -> dict[str, Any]:
    prior_best = dict((prior_summary.get("ranked") or [{}])[0])
    prior_score = float(prior_best.get("score", 1.0))
    ranked_by_name = {str(item.get("name")): dict(item) for item in updated_summary.get("ranked") or []}
    decisions: dict[str, Any] = {}
    for result in iteration_results:
        name = str(result.get("name"))
        direction_id = str(result.get("direction_id") or "unknown")
        ranked = ranked_by_name.get(name)
        if not result.get("passed"):
            action = "record_evidence_candidate_failed"
            delta_lut = None
        elif ranked and float(ranked.get("score", 1.0)) < prior_score:
            action = "record_evidence_candidate_better_pre_kat" if evidence_level.endswith("pre_kat") else "promote_candidate"
            delta_lut = _metric_delta(result, prior_best, "lut")
        elif (delta_lut := _metric_delta(result, prior_best, "lut")) is not None and delta_lut < 0:
            action = (
                "record_evidence_area_better_weighted_tradeoff_pre_kat"
                if evidence_level.endswith("pre_kat")
                else "record_evidence_area_better_weighted_tradeoff"
            )
        else:
            action = "record_evidence_candidate_not_better"
            delta_lut = _metric_delta(result, prior_best, "lut")
        decisions[name] = {
            "action": action,
            "direction_id": direction_id,
            "candidate_tier": result.get("candidate_tier"),
            "algorithmic_frontier": result.get("algorithmic_frontier"),
            "evidence_level": evidence_level,
            "lut_delta_vs_prior_best": delta_lut,
            "prior_best": prior_best.get("name"),
        }
    return {"evidence_level": evidence_level, "decisions": decisions}


def _update_mlkem_direction_states(
    direction_states: dict[str, dict[str, Any]],
    followups: list[dict[str, Any]],
    decisions: dict[str, Any],
) -> set[str]:
    by_direction: dict[str, list[dict[str, Any]]] = {}
    for followup in followups:
        by_direction.setdefault(str(followup.get("direction_id") or "unknown"), []).append(followup)

    newly_closed: set[str] = set()
    for direction_id, direction_followups in by_direction.items():
        direction_decisions = [dict(decisions.get(str(item.get("name"))) or {}) for item in direction_followups]
        promoted = [item for item in direction_decisions if str(item.get("action")) in {"promote_candidate", "record_evidence_candidate_better_pre_kat"}]
        area_tradeoffs = [
            item for item in direction_decisions if str(item.get("action")).startswith("record_evidence_area_better_weighted_tradeoff")
        ]
        if promoted:
            status = "promoted"
            reason = "best_candidate_improved_current_campaign_best"
            closed = True
        elif area_tradeoffs:
            status = "area_tradeoff"
            reason = "area_improved_but_weighted_ppa_or_power_regressed"
            closed = False
        else:
            status = "dominated"
            reason = "no_candidate_improved_current_campaign_best"
            closed = True
        direction_states[direction_id] = {
            "status": status,
            "closed": closed,
            "reason": reason,
            "candidates": [str(item.get("name")) for item in direction_followups],
        }
        if closed:
            newly_closed.add(direction_id)
    return newly_closed


def _metric_delta(result: dict[str, Any], prior_best: dict[str, Any], metric: str) -> float | None:
    metrics = dict(result.get("metrics") or {})
    prior_metrics = dict(prior_best.get("metrics") or {})
    if metric not in metrics or metric not in prior_metrics:
        return None
    return float(metrics[metric]) - float(prior_metrics[metric])


def _mlkem_architecture_plan_markdown(plan: dict[str, Any]) -> str:
    return (
        "# ML-KEM Candidate Architecture Plan\n\n"
        f"Candidate: `{plan.get('name')}`.\n\n"
        f"Tier: `{plan.get('candidate_tier')}`.\n\n"
        f"Direction: `{plan.get('direction_id')}`.\n\n"
        f"Frontier: `{plan.get('algorithmic_frontier')}`.\n\n"
        f"Optimization: `{plan.get('optimization_type')}`.\n\n"
        f"Vivado marker: {plan.get('tcl_marker', 'none')}.\n"
    )


def _mlkem_campaign_summary_markdown(state: dict[str, Any]) -> str:
    rows = [
        "# ML-KEM Autonomous PPA Campaign",
        "",
        f"Evidence level: `{state.get('evidence_level', '')}`.",
        "",
        f"Stop reason: `{state.get('stop_reason', '')}`.",
        "",
    ]
    generated = list(state.get("generated_followups") or [])
    rows.append("Generated follow-ups: " + (", ".join(f"`{name}`" for name in generated) if generated else "none") + ".")
    rows.append("")
    direction_states = dict(state.get("direction_states") or {})
    if direction_states:
        rows.append("Direction states:")
        for direction, record in sorted(direction_states.items()):
            rows.append(f"- `{direction}`: {record.get('status')} ({record.get('reason')})")
        rows.append("")
    for item in state.get("best_by_iteration") or []:
        metrics = dict(item.get("metrics") or {})
        rows.append(
            f"- Best: `{item.get('name')}` LUT={metrics.get('lut')} FF={metrics.get('ff')} "
            f"BRAM={metrics.get('bram')} DSP={metrics.get('dsp')} WNS={metrics.get('wns_ns')}"
        )
    return "\n".join(rows) + "\n"
