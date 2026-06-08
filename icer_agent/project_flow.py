from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Callable

from .aes_agent import AESAgentController
from .llm import LLMProvider
from .mlkem_agent import MLKEMAgentController
from .passport import DesignPassport
from .project_config import ProjectConfig, load_project_config
from .ppa import rank_candidates
from .runtime.classifier import classify_failure
from .vivado import VivadoRunResult, build_vivado_batch_command, build_vivado_tcl, parse_vivado_metrics, run_vivado_batch


VivadoRunner = Callable[[Path, Path, str | Path], VivadoRunResult]


class ProjectFlowController:
    def __init__(
        self,
        *,
        config_path: Path,
        provider: LLMProvider | None = None,
        vivado_runner: VivadoRunner | None = None,
        focus_candidates: list[str] | None = None,
    ) -> None:
        self.config_path = config_path
        self.provider = provider
        self.vivado_runner = vivado_runner
        self.focus_candidates = focus_candidates or []

    def run(self, *, dry_run: bool = False) -> dict[str, object]:
        config = load_project_config(self.config_path)
        if config.flow_mode == "autonomous_agent":
            if self.provider is None:
                raise ValueError("Autonomous agent flow requires an LLM provider.")
            if _is_mlkem_algorithm(config.algorithm):
                return MLKEMAgentController(
                    config=config,
                    provider=self.provider,
                    synth_runner=self.vivado_runner,
                    implementation_runner=self.vivado_runner,
                    llm_timeout_sec=config.llm.timeout_sec,
                    focus_candidates=self.focus_candidates,
                ).run(dry_run=dry_run)
            if not _is_aes_algorithm(config.algorithm):
                raise ValueError(f"Unsupported autonomous_agent algorithm: {config.algorithm}")
            return AESAgentController(
                config=config,
                provider=self.provider,
                synth_runner=self.vivado_runner,
                llm_timeout_sec=config.llm.timeout_sec,
                focus_candidates=self.focus_candidates,
            ).run(dry_run=dry_run)
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        run_dir = config.runs_dir / timestamp
        passport = DesignPassport(run_dir=run_dir, flow=config.name)
        _require_hdl_files(config.baseline_rtl_dir, "baseline RTL")
        candidate_specs = config.candidates[: max(1, config.agent.max_candidates)]
        if self.focus_candidates:
            focus = set(self.focus_candidates)
            candidate_specs = [
                candidate
                for candidate in candidate_specs
                if candidate.name in focus or candidate.kind in focus or candidate.direction_id in focus
            ]
            if not any(candidate.kind == "baseline" for candidate in candidate_specs):
                baseline = next((candidate for candidate in config.candidates if candidate.kind == "baseline"), None)
                if baseline is not None:
                    candidate_specs.insert(0, baseline)
        candidate_dirs = _prepare_candidates(run_dir, config, candidate_specs)
        executable = config.vivado.executable or Path("vivado")

        passport.record_step(
            stage="project_load",
            status="passed",
            inputs=[str(config.config_path), str(config.baseline_rtl_dir), str(config.testbench_dir)],
            outputs=[f"candidates/{candidate.name}" for candidate in candidate_specs],
            command=None,
            log_path=None,
            summary="Loaded external project configuration and copied baseline artifacts into an isolated run directory.",
            metrics={
                "algorithm": config.algorithm,
                "top_module": config.top_module,
                "scenario": config.scenario.name,
                "vivado_part": config.vivado.part,
                "candidate_count": len(candidate_specs),
            },
            stage_policy={
                "protect_original_source": config.agent.protect_original_source,
                "source_mode": config.source_mode,
            },
        )
        passport.write()

        if dry_run:
            status = "dry_run_ready"
            passport.record_step(
                stage="vivado_plan",
                status="skipped",
                inputs=[f"candidates/{candidate.name}" for candidate in candidate_specs],
                outputs=[f"candidates/{candidate.name}/reports" for candidate in candidate_specs],
                command="; ".join(
                    " ".join(build_vivado_batch_command(Path("scripts/run_vivado.tcl"), executable=executable))
                    for _candidate in candidate_specs
                ),
                log_path=None,
                summary="Dry run only: Vivado commands and isolated candidates are ready.",
            )
            passport.write()
        else:
            candidate_results = []
            if _is_file_like_executable(config.vivado.executable) and not config.vivado.executable.exists():
                status = "infrastructure_failed"
                passport.record_step(
                    stage="vivado_environment",
                    status="failed",
                    inputs=[str(config.vivado.executable)],
                    outputs=[],
                    command=None,
                    log_path=None,
                    summary=f"Configured Vivado executable does not exist: {config.vivado.executable}",
                    failure_class="infrastructure_failure",
                )
                passport.write()
            else:
                for candidate in candidate_specs:
                    candidate_dir = candidate_dirs[candidate.name]
                    result = self._run_vivado_candidate(candidate_dir, executable)
                    log_text = result.stdout + result.stderr
                    metrics = parse_vivado_metrics(candidate_dir / "reports") if result.passed else {}
                    failure = None if result.passed else classify_failure("vivado_synth", log_text).value
                    candidate_record = {
                        "name": candidate.name,
                        "passed": result.passed,
                        "metrics": metrics,
                        "command": result.command,
                        "log_path": str(result.log_path),
                        "failure_class": failure,
                        "returncode": result.returncode,
                    }
                    candidate_results.append(candidate_record)
                    _write(candidate_dir / "metrics.json", json.dumps(candidate_record, ensure_ascii=False, indent=2))
                    passport.record_step(
                        stage=f"vivado_{candidate.name}",
                        status="passed" if result.passed else "failed",
                        inputs=[f"candidates/{candidate.name}"],
                        outputs=[f"candidates/{candidate.name}/reports", f"candidates/{candidate.name}/metrics.json"],
                        command=result.command,
                        log_path=str(result.log_path),
                        summary=f"Vivado candidate {candidate.name} returncode={result.returncode}",
                        metrics=metrics,
                        failure_class=failure,
                    )
                    passport.write()
                summary = rank_candidates(
                    candidate_results,
                    weights=config.scenario.objective_weights,
                    min_wns_ns=float(config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
                )
                _write(run_dir / "ppa_summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
                _write(run_dir / "final_recommendation.md", _recommendation_markdown(summary))
                _write(run_dir / "signoff_checklist.md", _signoff_markdown(summary))
                status = "completed" if summary["ranked"] else "no_passing_candidates"
                passport.record_step(
                    stage="ppa_ranking",
                    status="passed" if summary["ranked"] else "failed",
                    inputs=[f"candidates/{candidate.name}/metrics.json" for candidate in candidate_specs],
                    outputs=["ppa_summary.json", "final_recommendation.md", "signoff_checklist.md"],
                    command=None,
                    log_path=None,
                    summary="Ranked candidates by hard constraints first, then low-power weighted PPA score.",
                    metrics={"passing_candidates": len(summary["ranked"]), "rejected_candidates": len(summary["rejected"])},
                )
                passport.write()

        record = {
            "flow": config.name,
            "run_dir": str(run_dir),
            "final_status": status,
            "passport": str(run_dir / "design_passport.json"),
        }
        _write(run_dir / "flow_record.json", json.dumps(record, ensure_ascii=False, indent=2))
        return record

    def _run_vivado_candidate(self, candidate_dir: Path, executable: str | Path) -> VivadoRunResult:
        if self.vivado_runner is not None:
            return self.vivado_runner(candidate_dir, Path("scripts/run_vivado.tcl"), executable)
        return run_vivado_batch(run_dir=candidate_dir, script_path=Path("scripts/run_vivado.tcl"), executable=executable)


def _prepare_candidates(run_dir: Path, config: ProjectConfig, candidate_specs) -> dict[str, Path]:
    candidate_dirs: dict[str, Path] = {}
    for candidate in candidate_specs:
        candidate_dir = run_dir / "candidates" / candidate.name
        candidate_dirs[candidate.name] = candidate_dir
        _copy_tree_contents(config.baseline_rtl_dir, candidate_dir / "rtl")
        _copy_tree_contents(config.testbench_dir, candidate_dir / "tb")
        if config.constraints_dir.exists():
            _copy_tree_contents(config.constraints_dir, candidate_dir / "constraints")
        (candidate_dir / "scripts").mkdir(parents=True, exist_ok=True)
        clock_period = candidate.clock_period_ns or config.vivado.clock_period_ns
        vivado_tcl = build_vivado_tcl(
            top_module=config.top_module,
            part=config.vivado.part,
            clock_period_ns=clock_period,
            strategy=candidate.strategy,
        ).replace("candidates/baseline/", "")
        _write(candidate_dir / "scripts" / "run_vivado.tcl", vivado_tcl)
    return candidate_dirs


def _is_file_like_executable(executable: Path | None) -> bool:
    if executable is None:
        return False
    return executable.is_absolute() or executable.parent != Path(".")


def _is_aes_algorithm(algorithm: str) -> bool:
    return "aes" in algorithm.casefold()


def _is_mlkem_algorithm(algorithm: str) -> bool:
    normalized = algorithm.casefold().replace("_", "-").replace(" ", "-")
    return normalized.startswith("ml-kem") or normalized.startswith("mlkem") or "kyber" in normalized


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
    if not any(child.is_file() and child.suffix.lower() in {".v", ".sv"} for child in path.iterdir()):
        raise ValueError(f"{label} directory must contain at least one Verilog/SystemVerilog file: {path}")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def _recommendation_markdown(summary: dict[str, object]) -> str:
    ranked = summary.get("ranked", [])
    if not ranked:
        return "# Final Recommendation\n\nNo passing candidate met the hard constraints.\n"
    best = ranked[0]
    return (
        "# Final Recommendation\n\n"
        f"Recommended candidate: `{best['name']}`\n\n"
        f"Score: `{best.get('score')}`\n\n"
        "This candidate passed the hard constraints and ranked best under the low-power objective.\n"
    )


def _signoff_markdown(summary: dict[str, object]) -> str:
    ranked = summary.get("ranked", [])
    return (
        "# Signoff Checklist\n\n"
        f"- [x] Candidate sweep executed: {len(ranked) > 0}\n"
        f"- [x] PPA summary generated\n"
        f"- [{'x' if ranked else ' '}] At least one candidate passed timing hard constraints\n"
        "- [ ] Functional simulation coverage connected to generated golden reference\n"
        "- [ ] Human review of final RTL before promotion to baseline\n"
    )
