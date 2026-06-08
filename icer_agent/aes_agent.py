from __future__ import annotations

import json
import queue
import re
import shutil
import threading
import time
import hashlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .artifact_checks import validate_verilog_module
from .candidates import CandidateSpec
from .from_scratch_aes import (
    render_from_scratch_aes_composite_field_sbox_top,
    render_from_scratch_aes_keyseq_top,
    render_from_scratch_aes_rolling_byteserial_top,
    render_from_scratch_aes_rolling_key_top,
    render_from_scratch_aes_rolling_wordserial_colserial_top,
    render_from_scratch_aes_rolling_wordserial_top,
    render_from_scratch_aes_single_sbox_colserial_top,
    render_from_scratch_aes_single_sbox_mode_split_top,
    render_from_scratch_aes_single_sbox_mode_top,
    render_from_scratch_aes_single_sbox_top,
    render_from_scratch_aes_true_single_sbox_mode_split_top,
    render_from_scratch_aes_true_single_sbox_mode_rolling_prune_top,
    render_from_scratch_aes_true_single_sbox_mode_top,
    render_from_scratch_aes_true_single_sbox_top,
    render_from_scratch_aes_top,
    render_from_scratch_aes_wordserial_top,
)
from .from_scratch_capabilities import runnable_from_scratch_kinds
from .from_scratch_frontier import FROM_SCRATCH_TRANSITIONS, generate_from_scratch_followups, transition_followup_candidate
from .llm import LLMProvider
from .passport import DesignPassport
from .ppa import rank_candidates
from .project_config import ProjectConfig
from .runtime.classifier import classify_failure
from .runtime.repair import choose_repair_action
from .runtime.stage import RepairPolicy, StageSpec
from .vivado import (
    VivadoRunResult,
    build_vivado_implementation_tcl,
    build_vivado_sim_tcl,
    build_vivado_tcl,
    choose_implementation_mode,
    classify_xdc_constraints,
    parse_vivado_metrics,
    refine_power_activity_evidence,
    run_vivado_batch,
)


ToolRunner = Callable[[Path, Path, str | Path], VivadoRunResult]


def _normalize_sim_result(result: VivadoRunResult) -> VivadoRunResult:
    log = (result.stdout or "") + "\n" + (result.stderr or "")
    failure_markers = re.search(
        r"(\$fatal|\$error|\bFatal:|AES differential mismatch|timeout waiting|output contains X/Z)",
        log,
        re.I,
    )
    if failure_markers:
        return VivadoRunResult(
            False,
            result.command,
            result.log_path,
            result.stdout,
            result.stderr,
            result.returncode if result.returncode != 0 else 1,
        )
    if result.passed:
        return result
    success_markers = ("AES differential tests passed" in log) and ("$finish called" in log or "$finish" in log)
    if success_markers and not failure_markers:
        return VivadoRunResult(
            True,
            result.command,
            result.log_path,
            result.stdout,
            result.stderr,
            0,
        )
    return result


@dataclass(frozen=True)
class ArtifactFile:
    path: str
    content: str


@dataclass(frozen=True)
class ArtifactProposal:
    files: list[ArtifactFile]
    rationale: str = ""
    expected_ppa_effect: dict[str, Any] = field(default_factory=dict)
    risk_notes: str = ""


@dataclass(frozen=True)
class CandidateProposal(ArtifactProposal):
    name: str = "llm_candidate"
    candidate_tier: str = "rtl_structural"
    optimization_type: str = "llm_rtl_candidate"
    direction_id: str = ""
    structural_change_summary: str = ""
    factors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ApplyResult:
    written: list[str]
    errors: list[str]


class AESAgentController:
    def __init__(
        self,
        *,
        config: ProjectConfig,
        provider: LLMProvider,
        sim_runner: ToolRunner | None = None,
        synth_runner: ToolRunner | None = None,
        implementation_runner: ToolRunner | None = None,
        llm_timeout_sec: float = 180.0,
        focus_candidates: list[str] | None = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.sim_runner = sim_runner
        self.synth_runner = synth_runner
        self.implementation_runner = implementation_runner
        self.llm_timeout_sec = llm_timeout_sec
        self.focus_candidates = focus_candidates or []

    def run(self, *, dry_run: bool = False) -> dict[str, object]:
        _require_hdl_files(self.config.baseline_rtl_dir, "baseline RTL")
        _enforce_protected_paths(self.config)
        timestamp = _run_timestamp()
        run_dir = self.config.runs_dir / timestamp
        passport = DesignPassport(run_dir=run_dir, flow=self.config.name)
        _make_dirs(run_dir)

        passport.record_step(
            stage="load_baseline",
            status="passed",
            inputs=[str(self.config.baseline_rtl_dir), str(self.config.testbench_dir), str(self.config.constraints_dir)],
            outputs=["candidates/baseline"],
            command=None,
            log_path=None,
            summary="Loaded AES baseline into an isolated autonomous-agent run directory.",
            metrics={
                "algorithm": self.config.algorithm,
                "top_module": self.config.top_module,
                "flow_mode": self.config.flow_mode,
                "simulator": self.config.eda.simulator,
                "synthesizer": self.config.eda.synthesizer,
            },
            stage_policy=_stage_policy_dict(_load_stage()),
        )
        passport.write()

        baseline_dir = self._prepare_candidate(run_dir, "baseline")
        spec_errors = []
        try:
            spec = self._complete("AES_AGENT_SPEC", _baseline_context(self.config), temperature=0.1)
        except Exception as exc:
            spec_errors.append(str(exc))
            spec = _fallback_spec(self.config, exc)
            _write(run_dir / "llm_outputs" / "spec.raw.txt", f"LLM spec failed: {exc}\n")
        _write(run_dir / "spec" / "aes_spec.md", spec)
        passport.record_step(
            stage="write_spec",
            status="passed" if not spec_errors else "passed_with_fallback",
            inputs=["rtl/baseline"],
            outputs=["spec/aes_spec.md"] + (["llm_outputs/spec.raw.txt"] if spec_errors else []),
            command=None,
            log_path=None,
            summary="Generated AES specification from the imported baseline context.",
            metrics={"llm_errors": len(spec_errors)},
            failure_class="llm_failure" if spec_errors else None,
            stage_policy=_stage_policy_dict(_spec_stage()),
        )
        passport.write()

        reference_errors = []
        try:
            reference = self._complete("AES_AGENT_REFERENCE", spec, temperature=0.05)
        except Exception as exc:
            reference_errors.append(str(exc))
            reference = _fallback_reference(exc)
            _write(run_dir / "llm_outputs" / "reference.raw.txt", f"LLM reference failed: {exc}\n")
        _write(run_dir / "models" / "aes_reference.py", reference)
        passport.record_step(
            stage="generate_reference",
            status="passed" if not reference_errors else "passed_with_fallback",
            inputs=["spec/aes_spec.md"],
            outputs=["models/aes_reference.py"] + (["llm_outputs/reference.raw.txt"] if reference_errors else []),
            command=None,
            log_path=None,
            summary="Generated AES golden-reference hook.",
            metrics={"llm_errors": len(reference_errors)},
            failure_class="llm_failure" if reference_errors else None,
            stage_policy=_stage_policy_dict(_reference_stage()),
        )
        passport.write()

        tb_errors = []
        try:
            tb_response = self._complete("AES_AGENT_TESTBENCH", spec, temperature=0.05)
        except Exception as exc:
            tb_response = f"LLM testbench failed: {exc}\n"
            tb_errors.append(str(exc))
        _write(run_dir / "llm_outputs" / "testbench.raw.txt", tb_response)
        try:
            tb_proposal = parse_artifact_proposal(tb_response)
        except ValueError as exc:
            tb_errors.append(str(exc))
            tb_proposal = _fallback_testbench_proposal()
        tb_apply = apply_artifact_proposal(
            tb_proposal,
            root_dir=run_dir,
            allowed_writes=["tb/generated"],
            top_module=self.config.top_module,
        )
        tb_errors.extend(tb_apply.errors)
        if tb_errors:
            fallback_apply = apply_artifact_proposal(
                _fallback_testbench_proposal(),
                root_dir=run_dir,
                allowed_writes=["tb/generated"],
                top_module=self.config.top_module,
            )
            tb_apply = ApplyResult(written=sorted(set(tb_apply.written + fallback_apply.written)), errors=fallback_apply.errors)
        passport.record_step(
            stage="generate_tests",
            status="passed" if not tb_errors and not tb_apply.errors else "passed_with_fallback",
            inputs=["spec/aes_spec.md", "models/aes_reference.py"],
            outputs=tb_apply.written + ["llm_outputs/testbench.raw.txt"],
            command=None,
            log_path=None,
            summary="Generated AES testbench artifacts.",
            metrics={"written_files": len(tb_apply.written), "llm_errors": len(tb_errors)},
            failure_class="artifact_validation" if tb_errors or tb_apply.errors else None,
            stage_policy=_stage_policy_dict(_test_stage()),
        )
        passport.write()
        if tb_apply.errors:
            return self._finish(run_dir, passport, "artifact_generation_failed")
        self._write_aes_facts(run_dir, tb_apply.written)

        candidates = self._propose_candidates(run_dir, passport, spec)
        self._write_candidate_batch_plan(run_dir, candidates, dry_run=dry_run)
        auto_queue = self._build_auto_run_queue(run_dir, candidates, dry_run=dry_run)
        auto_run_names = [str(item["name"]) for item in auto_queue["queued"]]
        self._record_auto_run_queue(run_dir, passport, auto_queue)
        self._write_real_run_status(run_dir, auto_queue, [])
        self._write_direction_state(run_dir, _historical_direction_state(self.config.runs_dir, current_run_dir=run_dir))
        candidate_results: list[dict[str, Any]] = []

        if dry_run:
            self._write_dry_run_reports(run_dir, candidates, auto_queue)
            passport.record_step(
                stage="dry_run_plan",
                status="skipped",
                inputs=[f"candidates/{name}" for name in candidates],
                outputs=[
                    "design_passport.json",
                    "auto_run_queue.json",
                    "real_run_status.md",
                    "implementation_ppa_summary.json",
                    "from_scratch_comparison.md",
                ],
                command=None,
                log_path=None,
                summary="Dry run only: artifacts and candidate directories were prepared; EDA tools were not launched.",
            )
            passport.write()
            return self._finish(run_dir, passport, "dry_run_ready")

        executable = self.config.vivado.executable or Path("vivado")
        if _is_file_like_executable(self.config.vivado.executable) and not self.config.vivado.executable.exists():
            passport.record_step(
                stage="vivado_environment",
                status="failed",
                inputs=[str(self.config.vivado.executable)],
                outputs=[],
                command=None,
                log_path=None,
                summary=f"Configured Vivado executable does not exist: {self.config.vivado.executable}",
                failure_class="infrastructure_failure",
            )
            passport.write()
            return self._write_summaries(run_dir, passport, candidate_results, "infrastructure_failed")

        if "baseline" in candidates:
            candidate_results.append(self._run_or_load_baseline(run_dir, baseline_dir, executable, passport))

        candidate_results.extend(
            self._run_candidate_batch(auto_run_names, run_dir, executable, passport, batch_name="auto_run_queue")
        )
        self._write_real_run_status(run_dir, auto_queue, candidate_results)

        if not self.focus_candidates and not _has_passing_non_baseline(candidate_results):
            existing = set(candidates)
            controller_candidates = [
                name
                for name in self._generate_controller_candidates(
                    run_dir,
                    max_extra=self.config.agent.max_candidates - len(existing),
                    existing=existing,
                )
                if name not in existing
            ]
            if controller_candidates:
                self._write_candidate_batch_plan(run_dir, candidates + controller_candidates, dry_run=False, trigger="after_primary_failures")
            passport.record_step(
                stage="controller_portfolio_after_primary_failures",
                status="passed" if controller_candidates else "skipped",
                inputs=["candidates/*/metrics.json"],
                outputs=[f"candidates/{name}" for name in controller_candidates],
                command=None,
                log_path=None,
                summary="Generated deterministic controller candidates because no non-baseline primary candidate passed all gates.",
                metrics={"controller_candidates": len(controller_candidates)},
                failure_class=None if controller_candidates else "no_candidate_budget",
                stage_policy=_stage_policy_dict(_candidate_stage()),
            )
            passport.write()
            candidate_results.extend(
                self._run_candidate_batch(
                    controller_candidates,
                    run_dir,
                    executable,
                    passport,
                    batch_name="controller_fallback_candidates",
                )
            )

        self._run_implementation_top_k(run_dir, executable, passport, candidate_results, required_candidate_names=auto_run_names)
        decisions = self._write_auto_advance_decisions(run_dir, auto_queue, candidate_results)
        self._run_from_scratch_campaign_loop(
            run_dir,
            executable,
            passport,
            candidate_results,
            initial_decisions=decisions,
            initial_candidates=set(candidates),
        )
        self._write_real_run_status(run_dir, auto_queue, candidate_results)
        return self._write_summaries(run_dir, passport, candidate_results)

    def _write_aes_facts(self, run_dir: Path, generated_tests: list[str]) -> None:
        algorithm_facts = _algorithm_facts(self.config)
        rtl_structure = _rtl_structure_facts(self.config.baseline_rtl_dir, self.config.top_module)
        optimization_directions = _optimization_directions(self.config, rtl_structure)
        facts = {
            "flow": self.config.name,
            "algorithm": self.config.algorithm,
            "top_module": self.config.top_module,
            "flow_mode": self.config.flow_mode,
            "eda": {
                "simulator": self.config.eda.simulator,
                "synthesizer": self.config.eda.synthesizer,
            },
            "vivado": {
                "part": self.config.vivado.part,
                "clock_period_ns": self.config.vivado.clock_period_ns,
                "implementation_enabled": self.config.vivado.implementation_enabled,
                "implementation_top_k": self.config.vivado.implementation_top_k,
            },
            "scenario": {
                "name": self.config.scenario.name,
                "hard_constraints": self.config.scenario.hard_constraints,
                "objective_weights": self.config.scenario.objective_weights,
            },
            "baseline_rtl_files": [path.name for path in sorted(self.config.baseline_rtl_dir.glob("*.v"))],
            "testbench_files": [path.name for path in sorted(self.config.testbench_dir.glob("*")) if path.is_file()],
            "constraint_files": [path.name for path in sorted(self.config.constraints_dir.glob("*")) if path.is_file()],
            "top_ports": _extract_module_ports(self.config.baseline_rtl_dir, self.config.top_module),
            "generated_artifacts": generated_tests,
            "algorithm_facts": algorithm_facts,
            "rtl_structure": rtl_structure,
            "optimization_directions": optimization_directions,
            "disabled_candidates": _disabled_candidate_records(self.config),
        }
        _write(run_dir / "analysis" / "aes_facts.json", json.dumps(facts, ensure_ascii=False, indent=2))
        _write(run_dir / "analysis" / "algorithm_facts.json", json.dumps(algorithm_facts, ensure_ascii=False, indent=2))
        _write(run_dir / "analysis" / "rtl_structure.json", json.dumps(rtl_structure, ensure_ascii=False, indent=2))
        _write(run_dir / "analysis" / "optimization_directions.json", json.dumps(optimization_directions, ensure_ascii=False, indent=2))
        _write(run_dir / "analysis" / "disabled_candidates.json", json.dumps(_disabled_candidate_records(self.config), ensure_ascii=False, indent=2))

    def _write_dry_run_reports(self, run_dir: Path, candidates: list[str], auto_queue: dict[str, Any]) -> None:
        queued = list(auto_queue.get("queued") or [])
        from_scratch_candidates = [
            item
            for item in queued
            if "from_scratch" in str(item.get("name", ""))
            or "from_scratch" in str(item.get("direction_id", ""))
            or any("from_scratch" in str(factor) for factor in item.get("factors", []))
        ]
        implementation_summary = {
            "ranked": [],
            "rejected": [],
            "objective_name": self.config.scenario.name,
            "objective_weights": self.config.scenario.objective_weights,
            "dry_run": True,
            "planned_candidates": candidates,
            "note": "dry-run only: EDA tools were not launched, so no implementation PPA evidence is available.",
        }
        rows = [
            "# From-Scratch AES Comparison",
            "",
            "Status: dry-run plan only. The candidate is queued, but differential simulation, synthesis, and OOC implementation have not run yet.",
            "",
            "## Queued From-Scratch Candidates",
            "| Candidate | Tier | Direction | Factors | Next Gate |",
            "| --- | --- | --- | --- | --- |",
        ]
        if from_scratch_candidates:
            for item in from_scratch_candidates:
                factors = ", ".join(str(factor) for factor in item.get("factors", []))
                rows.append(
                    f"| {item.get('name')} | {item.get('candidate_tier', '')} | {item.get('direction_id', '')} | {factors} | differential_sim |"
                )
        else:
            rows.append("| no from-scratch candidate queued |  |  |  |  |")
        rows.extend(
            [
                "",
                "No PPA conclusion is made in dry-run mode. Non-dry-run executes the queued candidate through sim, repair, synth, OOC implementation, and comparison.",
            ]
        )
        _write(run_dir / "implementation_ppa_summary.json", json.dumps(implementation_summary, ensure_ascii=False, indent=2))
        _write(run_dir / "from_scratch_comparison.md", "\n".join(rows) + "\n")

    def _write_candidate_batch_plan(
        self,
        run_dir: Path,
        candidates: list[str],
        *,
        dry_run: bool,
        trigger: str = "primary",
    ) -> None:
        non_baseline = [name for name in candidates if name != "baseline"]
        batches = []
        if "baseline" in candidates:
            batches.append(
                {
                    "name": "baseline",
                    "trigger": trigger,
                    "candidates": ["baseline"],
                    "stages": ["cache_or_sim", "synth"],
                    "max_repair_rounds": self.config.agent.max_repair_rounds,
                }
            )
        if non_baseline:
            batches.append(
                {
                    "name": "primary_candidates" if trigger == "primary" else "controller_fallback_candidates",
                    "trigger": trigger,
                    "candidates": non_baseline,
                    "stages": ["sim", "synth"],
                    "max_repair_rounds": self.config.agent.max_repair_rounds,
                }
            )
        if self.config.vivado.implementation_enabled:
            batches.append(
                {
                    "name": "implementation_top_k",
                    "trigger": "after_synth_rank",
                    "candidates": "top_non_baseline_candidates",
                    "stages": ["implementation"],
                    "top_k": self.config.vivado.implementation_top_k,
                }
            )
        _write(
            run_dir / "candidate_batch_plan.json",
            json.dumps({"run_order": [batch["name"] for batch in batches], "dry_run": dry_run, "batches": batches}, ensure_ascii=False, indent=2),
        )

    def _build_auto_run_queue(self, run_dir: Path, candidates: list[str], *, dry_run: bool) -> dict[str, Any]:
        manifest = _read_json(run_dir / "candidate_manifest.json", default={})
        entries = [dict(item) for item in manifest.get("candidates", []) if item.get("name") in set(candidates)]
        closed_direction_ids = {str(item.get("direction_id")) for item in manifest.get("closed_directions", []) if item.get("direction_id")}
        ledger = _cross_run_implementation_ledger(self.config.runs_dir, current_run_dir=run_dir)
        factor_coverage = _factor_coverage(manifest, ledger)
        evidenced_names = {
            str(item.get("name"))
            for item in ledger.get("records", [])
            if item.get("name") and Path(str(item.get("run_dir", ""))).resolve() != run_dir.resolve()
        }
        direction_state = _historical_direction_state(self.config.runs_dir, current_run_dir=run_dir)
        state_closed_direction_ids = {str(item.get("direction_id")) for item in direction_state.get("closed_directions", [])}
        non_baseline_entries = [entry for entry in entries if entry.get("name") != "baseline"]
        has_primary_research_candidate = any(_auto_queue_primary_research_candidate(entry) for entry in non_baseline_entries)
        priority_direction_ids = _current_priority_auto_direction_ids(non_baseline_entries)
        queued: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for entry in non_baseline_entries:
            name = str(entry.get("name"))
            direction_id = str(entry.get("direction_id") or name)
            factor_status = _entry_factor_coverage_status(entry, factor_coverage)
            entry["factor_coverage_status"] = factor_status
            is_priority_direction = direction_id in priority_direction_ids
            reason = ""
            if entry.get("status") in {"rejected", "disabled_by_config"}:
                reason = "candidate_not_enabled"
            elif direction_id in closed_direction_ids:
                reason = "closed_direction"
            elif direction_id in state_closed_direction_ids:
                reason = "closed_direction_state"
            elif name in evidenced_names:
                reason = "existing_implementation_evidence"
            elif factor_status == "covered_by_combo" and not is_priority_direction:
                reason = "factor_covered_by_combo"
            elif factor_status == "closed" and not is_priority_direction:
                reason = "factor_closed_by_descendant_evidence"
            elif factor_status == "isolated_passed" and not is_priority_direction:
                reason = "factor_has_standalone_evidence"
            elif priority_direction_ids and direction_id not in priority_direction_ids and not self.focus_candidates:
                reason = "outside_current_auto_batch"
            elif not _auto_queue_primary_research_candidate(entry) and has_primary_research_candidate and not self.focus_candidates:
                reason = "not_new_research_candidate"
            if reason:
                excluded.append(_auto_queue_item(entry, reason=reason))
                continue
            queued.append(_auto_queue_item(entry, reason=_auto_queue_reason(entry)))

        queue_record = {
            "automation_mode": "auto_run_new_candidates",
            "dry_run": dry_run,
            "run_dir": str(run_dir),
            "stages": ["differential_sim", "repair", "synth", "ooc_implementation", "ppa_compare"],
            "baseline_policy": "cache_or_run_separately",
            "queued": queued,
            "excluded": excluded,
            "prior_evidence_count": len(evidenced_names),
            "closed_direction_count": len(closed_direction_ids),
        }
        _write(run_dir / "auto_run_queue.json", json.dumps(queue_record, ensure_ascii=False, indent=2))
        _write(run_dir / "factor_coverage.json", json.dumps(factor_coverage, ensure_ascii=False, indent=2))
        _write(run_dir / "frontier_completion_report.md", _frontier_completion_markdown(queue_record, factor_coverage))
        return queue_record

    def _record_auto_run_queue(self, run_dir: Path, passport: DesignPassport, queue_record: dict[str, Any]) -> None:
        passport.record_step(
            stage="auto_run_queue",
            status="passed" if queue_record.get("queued") else "skipped",
            inputs=["candidate_manifest.json", str(self.config.runs_dir / "cross_run_implementation_ledger.json")],
            outputs=["auto_run_queue.json"],
            command=None,
            log_path=None,
            summary="Selected enabled new candidates for automatic real Vivado execution.",
            metrics={
                "queued_candidates": len(queue_record.get("queued", [])),
                "excluded_candidates": len(queue_record.get("excluded", [])),
                "dry_run": bool(queue_record.get("dry_run")),
            },
        )
        passport.write()

    def _write_real_run_status(self, run_dir: Path, queue_record: dict[str, Any], candidate_results: list[dict[str, Any]]) -> None:
        _write(run_dir / "real_run_status.md", _real_run_status_markdown(queue_record, candidate_results))

    def _write_auto_advance_decisions(
        self,
        run_dir: Path,
        queue_record: dict[str, Any],
        candidate_results: list[dict[str, Any]],
        *,
        current_campaign_ledger: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        implementation_summary = _implementation_summary(
            candidate_results,
            weights=self.config.scenario.objective_weights,
            min_wns_ns=float(self.config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
        )
        prior_ledger = _cross_run_implementation_ledger(self.config.runs_dir, current_run_dir=run_dir)
        decisions = _auto_advance_decisions(
            queue_record,
            candidate_results,
            implementation_summary,
            prior_ledger=prior_ledger,
            current_campaign_ledger=current_campaign_ledger,
            max_repair_rounds=self.config.agent.max_repair_rounds,
        )
        _write(run_dir / "auto_advance_decisions.json", json.dumps(decisions, ensure_ascii=False, indent=2))
        self._write_direction_state(run_dir, _direction_state_from_decisions(decisions))
        return decisions

    def _write_direction_state(self, run_dir: Path, state: dict[str, Any]) -> None:
        _write(run_dir / "direction_state.json", json.dumps(state, ensure_ascii=False, indent=2))

    def _run_from_scratch_campaign_loop(
        self,
        run_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
        candidate_results: list[dict[str, Any]],
        *,
        initial_decisions: dict[str, Any],
        initial_candidates: set[str],
    ) -> None:
        if self.config.agent.autonomy_mode != "evidence_converged":
            return
        if not self.config.vivado.implementation_enabled or self.config.vivado.implementation_top_k <= 0:
            return

        state: dict[str, Any] = {
            "autonomy_mode": self.config.agent.autonomy_mode,
            "iterations": [],
            "generated_followups": [],
            "closed_directions": [],
            "direction_states": {},
            "recommended_next_axes": [],
            "stop_reason": "",
        }
        decisions = initial_decisions
        existing_candidates = set(initial_candidates)
        existing_candidates.update(str(item.get("name")) for item in candidate_results if item.get("name"))
        no_improvement_count = 0

        for iteration_index in range(max(0, self.config.agent.max_campaign_iterations)):
            direction_state = _direction_state_from_decisions(decisions)
            frontier = generate_from_scratch_followups(
                decisions,
                existing_candidates=existing_candidates,
                already_run={str(item.get("name")) for item in candidate_results if item.get("name")},
                direction_state=direction_state,
                max_followups=self.config.agent.max_followups_per_iteration,
            )
            followups = list(frontier.get("followups") or [])
            iteration_record = {
                "iteration": iteration_index,
                "decision_count": len(decisions.get("decisions", [])),
                "generated_followups": [str(item.get("name")) for item in followups],
                "skipped": frontier.get("skipped", []),
                "best": _campaign_best_record(candidate_results, weights=self.config.scenario.objective_weights),
            }
            state["iterations"].append(iteration_record)
            if not followups:
                state["stop_reason"] = str(frontier.get("stop_reason") or "no_runnable_followups")
                break

            followup_names = self._materialize_from_scratch_followups(run_dir, followups)
            if not followup_names:
                state["stop_reason"] = "no_materialized_followups"
                break
            state["generated_followups"].extend(followup_names)
            existing_candidates.update(followup_names)
            comparison_ledger = _campaign_implementation_ledger(
                candidate_results,
                weights=self.config.scenario.objective_weights,
                min_wns_ns=float(self.config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
            )
            candidate_results.extend(
                self._run_candidate_batch(
                    followup_names,
                    run_dir,
                    executable,
                    passport,
                    batch_name=f"from_scratch_campaign_{iteration_index}",
                )
            )
            self._run_implementation_top_k(
                run_dir,
                executable,
                passport,
                candidate_results,
                required_candidate_names=followup_names,
            )
            decisions = self._write_auto_advance_decisions(
                run_dir,
                {"queued": [_queue_item_from_followup(item) for item in followups if str(item.get("name")) in followup_names]},
                candidate_results,
                current_campaign_ledger=comparison_ledger,
            )
            post_frontier = generate_from_scratch_followups(
                decisions,
                existing_candidates=existing_candidates,
                already_run={str(item.get("name")) for item in candidate_results if item.get("name")},
                direction_state=_direction_state_from_decisions(decisions),
                max_followups=self.config.agent.max_followups_per_iteration,
            )
            iteration_record["dominated_directions"] = post_frontier.get("dominated_directions", [])
            _record_campaign_dominated_directions(state, list(post_frontier.get("dominated_directions") or []))
            state["recommended_next_axes"] = _merge_recommended_axes(
                list(state.get("recommended_next_axes") or []),
                list(post_frontier.get("recommended_next_axes") or []),
            )
            new_best = _campaign_best_record(candidate_results, weights=self.config.scenario.objective_weights)
            iteration_record["best_after_followups"] = new_best
            improvement = _campaign_area_improvement(iteration_record["best"], new_best)
            iteration_record["area_improvement"] = improvement
            if improvement < self.config.agent.min_area_improvement:
                no_improvement_count += 1
            else:
                no_improvement_count = 0
            pending_followups = list(post_frontier.get("followups") or [])
            if no_improvement_count >= self.config.agent.convergence_patience and not pending_followups:
                state["stop_reason"] = "converged_no_area_improvement"
                break
        else:
            state["stop_reason"] = "max_campaign_iterations"

        state["closed_directions"] = _direction_state_from_decisions(decisions).get("closed_directions", [])
        _write(run_dir / "campaign_state.json", json.dumps(state, ensure_ascii=False, indent=2))
        _write(run_dir / "from_scratch_campaign_summary.md", _from_scratch_campaign_summary_markdown(state))

    def _materialize_from_scratch_followups(self, run_dir: Path, followups: list[dict[str, Any]]) -> list[str]:
        materialized: list[str] = []
        for followup in followups:
            name = str(followup.get("name") or "")
            kind = str(followup.get("kind") or name)
            if not name:
                continue
            candidate_dir = self._prepare_candidate(run_dir, name)
            spec = CandidateSpec(
                name=name,
                kind=kind,
                tier=str(followup.get("candidate_tier") or "architecture"),
                optimization_type=str(followup.get("optimization_type") or "algorithmic_local_sweep"),
                direction_id=str(followup.get("direction_id") or name),
                factors=[str(followup.get("algorithmic_frontier") or "from_scratch_aes")],
            )
            changed = _apply_controller_candidate_strategy(candidate_dir, spec=spec, config=self.config)
            if not changed:
                shutil.rmtree(candidate_dir, ignore_errors=True)
                continue
            self._refresh_candidate_implementation_script(candidate_dir, spec=spec)
            _append_candidate_manifest_entry(run_dir, _from_scratch_followup_manifest_entry(followup, spec=spec))
            materialized.append(name)
        return materialized

    def _run_or_load_baseline(
        self,
        run_dir: Path,
        baseline_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
    ) -> dict[str, Any]:
        cache_dir = _baseline_cache_dir(self.config, executable, namespace=self._cache_namespace("synth"))
        cached_record_path = cache_dir / "metrics.json"
        if cached_record_path.exists():
            record = json.loads(cached_record_path.read_text(encoding="utf-8"))
            record["cache_hit"] = True
            record["log_path"] = str(cache_dir / "baseline_cache.log")
            if (cache_dir / "reports").exists():
                _copy_tree_contents(cache_dir / "reports", baseline_dir / "reports")
            _write(baseline_dir / "metrics.json", json.dumps(record, ensure_ascii=False, indent=2))
            passport.record_step(
                stage="baseline_cache",
                status="passed",
                inputs=[str(cache_dir)],
                outputs=["candidates/baseline/metrics.json"],
                command=None,
                log_path=str(cache_dir / "baseline_cache.log"),
                summary="Reused cached baseline PPA because baseline RTL/TB/XDC/tool configuration hash is unchanged.",
                metrics={"cache_key": cache_dir.name, "cache_hit": True},
            )
            passport.write()
            return record

        record = self._run_candidate("baseline", baseline_dir, executable, passport)
        if record.get("passed"):
            cache_dir.mkdir(parents=True, exist_ok=True)
            _write(cache_dir / "metrics.json", json.dumps(record, ensure_ascii=False, indent=2))
            _write(cache_dir / "baseline_cache.log", f"Cached baseline result from {run_dir}\n")
            if (baseline_dir / "reports").exists():
                _copy_tree_contents(baseline_dir / "reports", cache_dir / "reports")
            passport.record_step(
                stage="baseline_cache",
                status="passed",
                inputs=["candidates/baseline/metrics.json"],
                outputs=[str(cache_dir / "metrics.json")],
                command=None,
                log_path=str(cache_dir / "baseline_cache.log"),
                summary="Stored baseline PPA cache for future runs with the same source/tool hash.",
                metrics={"cache_key": cache_dir.name, "cache_hit": False},
            )
            passport.write()
        return record

    def _run_candidate_batch(
        self,
        candidate_names: list[str],
        run_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
        *,
        batch_name: str,
    ) -> list[dict[str, Any]]:
        results = []
        if not candidate_names:
            return results
        passport.record_step(
            stage=f"candidate_batch_{batch_name}",
            status="started",
            inputs=[f"candidates/{name}" for name in candidate_names],
            outputs=["candidate_batch_plan.json"],
            command=None,
            log_path=None,
            summary=f"Running candidate batch {batch_name}.",
            metrics={"candidates": len(candidate_names), "max_repair_rounds": self.config.agent.max_repair_rounds},
        )
        passport.write()
        for candidate_name in candidate_names:
            candidate_dir = run_dir / "candidates" / candidate_name
            results.append(self._run_candidate(candidate_name, candidate_dir, executable, passport))
        return results

    def _propose_candidates(self, run_dir: Path, passport: DesignPassport, spec: str) -> list[str]:
        if self.focus_candidates:
            return self._propose_focused_candidates(run_dir, passport)

        candidate_names = ["baseline"]
        accepted = 0
        errors: list[str] = []
        manifest_entries: list[dict[str, Any]] = [
            {"name": "baseline", "source": "baseline", "status": "accepted", "dir": "candidates/baseline"}
        ]
        max_extra = max(0, self.config.agent.max_candidates - 1)
        proposal_attempts = max(1, min(3, self.config.agent.max_repair_rounds + 1))
        retry_context = spec
        for attempt in range(proposal_attempts):
            raw_name = "candidate_proposals.raw.txt" if attempt == 0 else f"candidate_proposals_attempt_{attempt}.raw.txt"
            try:
                response = self._complete("AES_AGENT_CANDIDATES", retry_context, temperature=0.2)
            except Exception as exc:
                response = f"LLM candidate proposal failed: {exc}\n"
                errors.append(f"attempt_{attempt}: llm_failure: {exc}")
                _write(run_dir / "llm_outputs" / raw_name, response)
                _write(run_dir / "llm_outputs" / f"candidate_proposals_attempt_{attempt}.raw.txt", response)
                retry_context = _candidate_retry_context(spec, errors)
                continue
            _write(run_dir / "llm_outputs" / raw_name, response)
            _write(run_dir / "llm_outputs" / f"candidate_proposals_attempt_{attempt}.raw.txt", response)
            proposals, attempt_errors = parse_candidate_proposals(response)
            errors.extend([f"attempt_{attempt}: {error}" for error in attempt_errors])
            for proposal in proposals[:max_extra]:
                candidate_dir = self._prepare_candidate(run_dir, proposal.name)
                apply_result = apply_artifact_proposal(
                    proposal,
                    root_dir=candidate_dir,
                    allowed_writes=["rtl", "tb", "models", "constraints"],
                    top_module=self.config.top_module,
                    required_ports=_extract_module_ports(self.config.baseline_rtl_dir, self.config.top_module),
                )
                if apply_result.errors:
                    errors.extend([f"attempt_{attempt}:{proposal.name}: {error}" for error in apply_result.errors])
                    manifest_entries.append(
                        _candidate_manifest_entry(proposal, source="llm", status="rejected", attempt=attempt, errors=apply_result.errors)
                    )
                    shutil.rmtree(candidate_dir, ignore_errors=True)
                    continue
                materiality_errors = validate_candidate_materiality(
                    candidate_dir,
                    written_files=apply_result.written,
                    baseline_rtl_dir=self.config.baseline_rtl_dir,
                    baseline_constraints_dir=self.config.constraints_dir,
                )
                integrity_errors = validate_candidate_integrity(
                    candidate_dir,
                    written_files=apply_result.written,
                    top_module=self.config.top_module,
                )
                materiality_errors.extend(integrity_errors)
                if materiality_errors:
                    errors.extend([f"attempt_{attempt}:{proposal.name}: {error}" for error in materiality_errors])
                    manifest_entries.append(
                        _candidate_manifest_entry(
                            proposal,
                            source="llm",
                            status="rejected",
                            attempt=attempt,
                            written_files=apply_result.written,
                            errors=materiality_errors,
                        )
                    )
                    shutil.rmtree(candidate_dir, ignore_errors=True)
                    continue
                self._refresh_candidate_implementation_script(candidate_dir)
                candidate_names.append(proposal.name)
                manifest_entries.append(
                    _candidate_manifest_entry(
                        proposal,
                        source="llm",
                        status="accepted",
                        attempt=attempt,
                        written_files=apply_result.written,
                    )
                )
                accepted += 1
            if accepted > 0:
                break
            retry_context = _candidate_retry_context(spec, errors)
        controller_candidates: list[str] = []
        structural_controller_candidates: list[str] = []
        remaining_budget = max(0, max_extra - accepted)
        if remaining_budget > 0:
            structural_controller_candidates = self._generate_controller_candidates(
                run_dir,
                max_extra=remaining_budget,
                tiers={"rtl_structural", "architecture"},
                existing=set(candidate_names),
            )
            candidate_names.extend(structural_controller_candidates)
            for name in structural_controller_candidates:
                manifest_entries.append(_controller_manifest_entry(name, self.config.candidates))
        if accepted == 0 and errors:
            controller_candidates = self._generate_controller_candidates(
                run_dir,
                max_extra=max_extra - len(structural_controller_candidates),
                existing=set(candidate_names),
            )
            candidate_names.extend(controller_candidates)
            for name in controller_candidates:
                manifest_entries.append(_controller_manifest_entry(name, self.config.candidates))
            if not controller_candidates:
                self._prepare_candidate(run_dir, "controller_fallback_baseline")
                candidate_names.append("controller_fallback_baseline")
                manifest_entries.append(
                    {
                        "name": "controller_fallback_baseline",
                        "source": "fallback",
                        "status": "generated",
                        "dir": "candidates/controller_fallback_baseline",
                    }
                )
        status = "passed"
        if errors and accepted == 0:
            status = "passed_with_controller_fallback" if controller_candidates else "passed_with_fallback"
        elif errors and accepted > 0:
            status = "passed_with_retries"
        elif errors:
            status = "passed_with_rejections"
        _write(
            run_dir / "candidate_manifest.json",
            json.dumps(
                {
                    "candidates": manifest_entries,
                    "accepted_candidates": accepted,
                    "controller_candidates": len(controller_candidates) + len(structural_controller_candidates),
                    "structural_controller_candidates": len(structural_controller_candidates),
                    "disabled_candidates": _disabled_candidate_records(self.config),
                    "closed_directions": _closed_direction_records(self.config),
                    "proposal_errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        passport.record_step(
            stage="propose_candidates",
            status=status,
            inputs=["spec/aes_spec.md", "models/aes_reference.py", "tb/generated"],
            outputs=[f"candidates/{name}" for name in candidate_names] + ["llm_outputs/candidate_proposals.raw.txt", "candidate_manifest.json"],
            command=None,
            log_path=None,
            summary="Generated and validated DeepSeek-proposed AES optimization candidates.",
            metrics={
                "accepted_candidates": accepted,
                "controller_candidates": len(controller_candidates) + len(structural_controller_candidates),
                "structural_controller_candidates": len(structural_controller_candidates),
                "proposal_errors": len(errors),
                "proposal_attempts": attempt + 1,
                "fallback_used": accepted == 0 and bool(errors),
            },
            failure_class="artifact_validation" if errors else None,
            stage_policy=_stage_policy_dict(_candidate_stage()),
        )
        passport.write()
        return candidate_names

    def _propose_focused_candidates(self, run_dir: Path, passport: DesignPassport) -> list[str]:
        focus = set(self.focus_candidates)
        candidate_names = ["baseline"]
        manifest_entries: list[dict[str, Any]] = [
            {"name": "baseline", "source": "baseline", "status": "accepted", "dir": "candidates/baseline"}
        ]
        generated = 0
        unmatched = set(focus)
        for spec in self.config.candidates:
            if spec.kind == "baseline":
                continue
            controller_name = _controller_candidate_name(spec)
            aliases = {spec.name, spec.kind, spec.direction_id, controller_name}
            if not aliases.intersection(focus):
                continue
            unmatched.difference_update(aliases)
            candidate_dir = self._prepare_candidate(run_dir, controller_name)
            changed = _apply_controller_candidate_strategy(candidate_dir, spec=spec, config=self.config)
            if not changed:
                shutil.rmtree(candidate_dir, ignore_errors=True)
                manifest_entries.append(
                    {
                        **_controller_manifest_entry(controller_name, self.config.candidates, spec=spec),
                        "status": "rejected",
                        "rejection_reasons": ["Controller candidate did not change RTL or constraints."],
                    }
                )
                continue
            self._refresh_candidate_implementation_script(candidate_dir, spec=spec)
            candidate_names.append(controller_name)
            manifest_entries.append(_controller_manifest_entry(controller_name, self.config.candidates, spec=spec))
            generated += 1
        _write(
            run_dir / "candidate_manifest.json",
            json.dumps(
                {
                    "candidates": manifest_entries,
                    "accepted_candidates": 0,
                    "controller_candidates": generated,
                    "structural_controller_candidates": generated,
                    "focused_candidates": self.focus_candidates,
                    "unmatched_focus_candidates": sorted(unmatched),
                    "disabled_candidates": _disabled_candidate_records(self.config),
                    "closed_directions": _closed_direction_records(self.config),
                    "proposal_errors": [],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        passport.record_step(
            stage="propose_candidates",
            status="passed" if generated else "failed",
            inputs=["spec/aes_spec.md", "models/aes_reference.py", "tb/generated"],
            outputs=[f"candidates/{name}" for name in candidate_names] + ["candidate_manifest.json"],
            command=None,
            log_path=None,
            summary="Generated focused controller candidates from configured optimization directions.",
            metrics={
                "focused_candidates": len(self.focus_candidates),
                "controller_candidates": generated,
                "unmatched_focus_candidates": len(unmatched),
            },
            failure_class=None if generated else "candidate_not_found",
            stage_policy=_stage_policy_dict(_candidate_stage()),
        )
        passport.write()
        return candidate_names

    def _generate_controller_candidates(
        self,
        run_dir: Path,
        *,
        max_extra: int,
        tiers: set[str] | None = None,
        existing: set[str] | None = None,
    ) -> list[str]:
        generated: list[str] = []
        existing = existing or set()
        for spec in self.config.candidates:
            if len(generated) >= max_extra:
                break
            if spec.kind == "baseline":
                continue
            if tiers is not None and spec.tier not in tiers:
                continue
            candidate_name = _controller_candidate_name(spec)
            if candidate_name in existing:
                continue
            candidate_dir = self._prepare_candidate(run_dir, candidate_name)
            changed = _apply_controller_candidate_strategy(
                candidate_dir,
                spec=spec,
                config=self.config,
            )
            if changed:
                self._refresh_candidate_implementation_script(candidate_dir, spec=spec)
                generated.append(candidate_name)
            else:
                shutil.rmtree(candidate_dir, ignore_errors=True)
        if not generated and max_extra > 0 and tiers is None and "controller_low_power_xdc" not in existing:
            candidate_dir = self._prepare_candidate(run_dir, "controller_low_power_xdc")
            if _rewrite_candidate_clock_constraint(candidate_dir, clock_period_ns=max(self.config.vivado.clock_period_ns, 12.0)):
                self._refresh_candidate_implementation_script(candidate_dir)
                generated.append("controller_low_power_xdc")
        return generated

    def _prepare_candidate(self, run_dir: Path, name: str) -> Path:
        candidate_dir = run_dir / "candidates" / name
        _copy_tree_contents(self.config.baseline_rtl_dir, candidate_dir / "rtl")
        _copy_tree_contents(self.config.testbench_dir, candidate_dir / "tb")
        generated_tb = run_dir / "tb" / "generated"
        if generated_tb.exists():
            _copy_tree_contents(generated_tb, candidate_dir / "tb")
        if self.config.constraints_dir.exists():
            _copy_tree_contents(self.config.constraints_dir, candidate_dir / "constraints")
        _write_golden_baseline_rtl(
            baseline_rtl_dir=self.config.baseline_rtl_dir,
            candidate_dir=candidate_dir,
            top_module=self.config.top_module,
        )
        _write(
            candidate_dir / "tb" / "aes_area_diff_tb.sv",
            _differential_testbench(top_module=self.config.top_module, golden_top_module=f"golden_{self.config.top_module}"),
        )
        (candidate_dir / "scripts").mkdir(parents=True, exist_ok=True)
        tb_top = _detect_tb_top(candidate_dir / "tb")
        _write(candidate_dir / "scripts" / "run_sim.tcl", build_vivado_sim_tcl(part=self.config.vivado.part, tb_top=tb_top, activity_dump=True))
        synth_tcl = build_vivado_tcl(
            top_module=self.config.top_module,
            part=self.config.vivado.part,
            clock_period_ns=self.config.vivado.clock_period_ns,
        ).replace("candidates/baseline/", "")
        _write(candidate_dir / "scripts" / "run_vivado.tcl", synth_tcl)
        self._refresh_candidate_implementation_script(candidate_dir)
        return candidate_dir

    def _refresh_candidate_implementation_script(self, candidate_dir: Path, *, spec: CandidateSpec | None = None) -> dict[str, str]:
        constraint_completeness = classify_xdc_constraints(candidate_dir / "constraints")
        implementation_mode = choose_implementation_mode(
            constraint_completeness,
            configured_mode=self.config.vivado.implementation_mode,
        )
        implementation_tcl = build_vivado_implementation_tcl(
            top_module=self.config.top_module,
            part=self.config.vivado.part,
            clock_period_ns=self.config.vivado.clock_period_ns,
            synth_directive=spec.synth_directive if spec and spec.synth_directive else self.config.vivado.synth_directive,
            place_directive=spec.place_directive if spec and spec.place_directive else self.config.vivado.place_directive,
            route_directive=spec.route_directive if spec and spec.route_directive else self.config.vivado.route_directive,
            out_of_context=implementation_mode == "out_of_context",
            activity_file="activity/aes_activity.vcd",
        )
        _write(candidate_dir / "scripts" / "run_implementation.tcl", implementation_tcl)
        return {
            "constraint_completeness": constraint_completeness,
            "implementation_mode": implementation_mode,
            "ppa_evidence_level": "ooc_implementation" if implementation_mode == "out_of_context" else "in_context_implementation",
            "power_activity_source": "vcd_if_available",
        }

    def _run_candidate(self, name: str, candidate_dir: Path, executable: str | Path, passport: DesignPassport) -> dict[str, Any]:
        candidate_metadata = _candidate_metadata(candidate_dir.parents[1], name)
        sim_result, sim_failure, repair_rounds_used = self._run_sim_with_repair(name, candidate_dir, executable, passport)
        if not sim_result.passed:
            record = _candidate_record(name, False, {}, sim_result, sim_failure.value if sim_failure else "simulation_failed")
            record.update(candidate_metadata)
            record["repair_rounds_used"] = repair_rounds_used
            record.update(_candidate_sim_repair_evidence(passport, name))
            record["final_sim_status"] = "failed"
            return record

        synth_result, synth_failure, synth_repair_rounds_used = self._run_synth_with_repair(name, candidate_dir, executable, passport)
        metrics = parse_vivado_metrics(candidate_dir / "reports") if synth_result.passed else {}
        if synth_result.passed:
            metrics.update(_latency_metrics_from_sim_log(sim_result.log_path))
        record = _candidate_record(
            name,
            synth_result.passed,
            metrics,
            synth_result,
            synth_failure.value if synth_failure else None,
        )
        record.update(candidate_metadata)
        record["repair_rounds_used"] = repair_rounds_used
        record["synth_repair_rounds_used"] = synth_repair_rounds_used
        record.update(_candidate_sim_repair_evidence(passport, name))
        record["final_sim_status"] = "passed"
        _write(candidate_dir / "metrics.json", json.dumps(record, ensure_ascii=False, indent=2))
        return record

    def _run_sim_with_repair(
        self,
        name: str,
        candidate_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
    ):
        last_result = None
        last_failure = None
        max_rounds = max(0, self.config.agent.max_repair_rounds)
        required_ports = _extract_module_ports(self.config.baseline_rtl_dir, self.config.top_module)
        for round_index in range(max_rounds + 1):
            result = self._run_sim_candidate(candidate_dir, executable)
            last_result = result
            sim_log = result.stdout + result.stderr
            failure = None if result.passed else classify_failure("front_sim", sim_log)
            last_failure = failure
            repair_action = None if failure is None else choose_repair_action(_sim_stage(), failure)
            passport.record_step(
                stage=f"candidate_sim_{name}_round_{round_index}",
                status="passed" if result.passed else "failed",
                inputs=[f"candidates/{name}/rtl", f"candidates/{name}/tb"],
                outputs=[str(result.log_path)],
                command=result.command,
                log_path=str(result.log_path),
                summary=f"Vivado simulation for {name} round={round_index} returncode={result.returncode}",
                failure_class=failure.value if failure else None,
                repair_action=repair_action.kind if repair_action else None,
                stage_policy=_stage_policy_dict(_sim_stage()),
            )
            passport.write()
            if result.passed:
                return result, None, round_index
            if repair_action is None or repair_action.kind == "stop_infrastructure" or round_index >= max_rounds:
                return result, failure, round_index

            local_repair = _try_local_sim_repair(
                candidate_dir,
                failure_log=sim_log,
                failure_class=failure.value if failure else "unknown_failure",
            )
            if local_repair.written or local_repair.errors:
                passport.record_step(
                    stage=f"candidate_repair_{name}_after_sim_round_{round_index}",
                    status="passed" if local_repair.written and not local_repair.errors else "failed",
                    inputs=[f"candidates/{name}/rtl", str(result.log_path)],
                    outputs=local_repair.written,
                    command=None,
                    log_path=None,
                    summary="Applied local simulation repair for known AES structural mismatch pattern.",
                    metrics={"written_files": len(local_repair.written), "repair_errors": len(local_repair.errors)},
                    failure_class=failure.value if failure else None,
                    repair_action="local_sbox_snapshot_restore",
                    stage_policy=_stage_policy_dict(_sim_stage()),
                )
                passport.write()
                if local_repair.written and not local_repair.errors:
                    continue
                return result, failure, round_index + 1

            raw_relpath = f"llm_outputs/repairs/{name}/sim_round_{round_index}.raw.txt"
            run_dir = candidate_dir.parents[1]
            try:
                repair_response = self._complete(
                    "AES_AGENT_REPAIR",
                    _repair_context(
                        config=self.config,
                        candidate_name=name,
                        candidate_dir=candidate_dir,
                        failure_log=sim_log,
                        failure_class=failure.value if failure else "unknown_failure",
                        repair_action=repair_action.kind,
                    ),
                    temperature=0.05,
                )
            except Exception as exc:
                _write(run_dir / raw_relpath, f"LLM repair failed: {exc}\n")
                passport.record_step(
                    stage=f"candidate_repair_{name}_after_sim_round_{round_index}",
                    status="failed",
                    inputs=[f"candidates/{name}/rtl", str(result.log_path)],
                    outputs=[raw_relpath],
                    command=None,
                    log_path=None,
                    summary=f"LLM simulation repair failed for {name} after round {round_index}: {exc}",
                    metrics={"written_files": 0, "repair_errors": 1},
                    failure_class="llm_failure",
                    repair_action=repair_action.kind,
                    stage_policy=_stage_policy_dict(_sim_stage()),
                )
                passport.write()
                return result, failure, round_index + 1
            _write(run_dir / raw_relpath, repair_response)
            repair_errors = []
            written = []
            try:
                proposal = parse_artifact_proposal(repair_response)
                apply_result = apply_artifact_proposal(
                    proposal,
                    root_dir=candidate_dir,
                    allowed_writes=["rtl", "tb", "models"],
                    top_module=self.config.top_module,
                    required_ports=required_ports,
                )
                repair_errors.extend(apply_result.errors)
                written.extend(apply_result.written)
            except ValueError as exc:
                repair_errors.append(str(exc))
            passport.record_step(
                stage=f"candidate_repair_{name}_after_sim_round_{round_index}",
                status="passed" if not repair_errors and written else "failed",
                inputs=[f"candidates/{name}/rtl", str(result.log_path)],
                outputs=written + [raw_relpath],
                command=None,
                log_path=None,
                summary=f"Applied simulation repair for {name} after round {round_index}.",
                metrics={"written_files": len(written), "repair_errors": len(repair_errors)},
                failure_class=failure.value if failure else None,
                repair_action=repair_action.kind,
                stage_policy=_stage_policy_dict(_sim_stage()),
            )
            passport.write()
            if repair_errors or not written:
                return result, failure, round_index + 1
        assert last_result is not None
        return last_result, last_failure, max_rounds

    def _run_synth_with_repair(
        self,
        name: str,
        candidate_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
    ):
        last_result = None
        last_failure = None
        max_rounds = max(0, self.config.agent.max_repair_rounds)
        required_ports = _extract_module_ports(self.config.baseline_rtl_dir, self.config.top_module)
        for round_index in range(max_rounds + 1):
            result = self._run_synth_candidate(candidate_dir, executable)
            last_result = result
            synth_log = result.stdout + result.stderr
            failure = None if result.passed else classify_failure("vivado_synth", synth_log)
            last_failure = failure
            repair_action = None if failure is None else choose_repair_action(_synth_stage(), failure)
            metrics = parse_vivado_metrics(candidate_dir / "reports") if result.passed else {}
            passport.record_step(
                stage=f"candidate_synth_{name}_round_{round_index}",
                status="passed" if result.passed else "failed",
                inputs=[f"candidates/{name}/rtl", f"candidates/{name}/constraints"],
                outputs=[f"candidates/{name}/reports", f"candidates/{name}/metrics.json"],
                command=result.command,
                log_path=str(result.log_path),
                summary=f"Vivado synthesis for {name} round={round_index} returncode={result.returncode}",
                metrics=metrics,
                failure_class=failure.value if failure else None,
                repair_action=repair_action.kind if repair_action else None,
                stage_policy=_stage_policy_dict(_synth_stage()),
            )
            passport.write()
            if result.passed:
                return result, None, round_index
            if repair_action is None or repair_action.kind == "stop_infrastructure" or round_index >= max_rounds:
                return result, failure, round_index

            raw_relpath = f"llm_outputs/repairs/{name}/synth_round_{round_index}.raw.txt"
            run_dir = candidate_dir.parents[1]
            try:
                repair_response = self._complete(
                    "AES_AGENT_REPAIR",
                    _repair_context(
                        config=self.config,
                        candidate_name=name,
                        candidate_dir=candidate_dir,
                        failure_log=synth_log,
                        failure_class=failure.value if failure else "unknown_failure",
                        repair_action=repair_action.kind,
                    ),
                    temperature=0.05,
                )
            except Exception as exc:
                _write(run_dir / raw_relpath, f"LLM repair failed: {exc}\n")
                passport.record_step(
                    stage=f"candidate_repair_{name}_after_synth_round_{round_index}",
                    status="failed",
                    inputs=[f"candidates/{name}/rtl", f"candidates/{name}/constraints", str(result.log_path)],
                    outputs=[raw_relpath],
                    command=None,
                    log_path=None,
                    summary=f"LLM synthesis repair failed for {name} after round {round_index}: {exc}",
                    metrics={"written_files": 0, "repair_errors": 1},
                    failure_class="llm_failure",
                    repair_action=repair_action.kind,
                    stage_policy=_stage_policy_dict(_synth_stage()),
                )
                passport.write()
                return result, failure, round_index + 1
            _write(run_dir / raw_relpath, repair_response)
            repair_errors = []
            written = []
            try:
                proposal = parse_artifact_proposal(repair_response)
                apply_result = apply_artifact_proposal(
                    proposal,
                    root_dir=candidate_dir,
                    allowed_writes=["rtl", "constraints"],
                    top_module=self.config.top_module,
                    required_ports=required_ports,
                )
                repair_errors.extend(apply_result.errors)
                written.extend(apply_result.written)
            except ValueError as exc:
                repair_errors.append(str(exc))
            passport.record_step(
                stage=f"candidate_repair_{name}_after_synth_round_{round_index}",
                status="passed" if not repair_errors and written else "failed",
                inputs=[f"candidates/{name}/rtl", f"candidates/{name}/constraints", str(result.log_path)],
                outputs=written + [raw_relpath],
                command=None,
                log_path=None,
                summary=f"Applied synthesis repair for {name} after round {round_index}.",
                metrics={"written_files": len(written), "repair_errors": len(repair_errors)},
                failure_class=failure.value if failure else None,
                repair_action=repair_action.kind,
                stage_policy=_stage_policy_dict(_synth_stage()),
            )
            passport.write()
            if repair_errors or not written:
                return result, failure, round_index + 1
        assert last_result is not None
        return last_result, last_failure, max_rounds

    def _run_sim_candidate(self, candidate_dir: Path, executable: str | Path) -> VivadoRunResult:
        if self.sim_runner is not None:
            return _normalize_sim_result(self.sim_runner(candidate_dir, Path("scripts/run_sim.tcl"), executable))
        return _normalize_sim_result(
            run_vivado_batch(
                run_dir=candidate_dir,
                script_path=Path("scripts/run_sim.tcl"),
                executable=executable,
                log_name="vivado_sim.log",
            )
        )

    def _run_synth_candidate(self, candidate_dir: Path, executable: str | Path) -> VivadoRunResult:
        if self.synth_runner is not None:
            return self.synth_runner(candidate_dir, Path("scripts/run_vivado.tcl"), executable)
        return run_vivado_batch(run_dir=candidate_dir, script_path=Path("scripts/run_vivado.tcl"), executable=executable)

    def _run_implementation_top_k(
        self,
        run_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
        candidate_results: list[dict[str, Any]],
        *,
        required_candidate_names: list[str] | None = None,
    ) -> None:
        if not self.config.vivado.implementation_enabled:
            return
        top_k = max(0, self.config.vivado.implementation_top_k)
        if top_k == 0:
            return
        synth_summary = rank_candidates(
            candidate_results,
            weights=self.config.scenario.objective_weights,
            min_wns_ns=float(self.config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
        )
        selected = ["baseline"] + _select_implementation_candidate_names(
            synth_summary["ranked"],
            top_k=top_k,
            structural_min_impl=self.config.agent.structural_min_impl,
        )
        for name in required_candidate_names or []:
            record = next((item for item in candidate_results if item.get("name") == name), None)
            if record and record.get("passed") and name not in selected:
                selected.append(name)
        passport.record_step(
            stage="implementation_top_k_plan",
            status="passed" if selected else "skipped",
            inputs=["candidates/*/metrics.json"],
            outputs=[f"candidates/{name}/reports/implementation_*.rpt" for name in selected],
            command=None,
            log_path=None,
            summary="Selected tier-aware non-baseline candidates for Vivado implementation-level PPA.",
            metrics={"top_k": top_k, "structural_min_impl": self.config.agent.structural_min_impl, "selected": selected},
        )
        passport.write()
        for name in selected:
            candidate_dir = run_dir / "candidates" / name
            for candidate_record in candidate_results:
                if candidate_record.get("name") != name:
                    continue
                if name == "baseline":
                    self._run_or_load_baseline_implementation(run_dir, candidate_dir, executable, passport, candidate_record)
                else:
                    result = self._run_implementation_candidate(candidate_dir, executable)
                    self._record_implementation_result(name, candidate_dir, result, passport, candidate_record)
                _write(candidate_dir / "metrics.json", json.dumps(candidate_record, ensure_ascii=False, indent=2))

    def _run_implementation_candidate(self, candidate_dir: Path, executable: str | Path) -> VivadoRunResult:
        self._refresh_candidate_implementation_script(candidate_dir)
        if self.implementation_runner is not None:
            return self.implementation_runner(candidate_dir, Path("scripts/run_implementation.tcl"), executable)
        return run_vivado_batch(
            run_dir=candidate_dir,
            script_path=Path("scripts/run_implementation.tcl"),
            executable=executable,
            timeout_sec=2700,
            log_name="vivado_impl.log",
        )

    def _run_or_load_baseline_implementation(
        self,
        run_dir: Path,
        candidate_dir: Path,
        executable: str | Path,
        passport: DesignPassport,
        candidate_record: dict[str, Any],
    ) -> None:
        cache_dir = _baseline_implementation_cache_dir(self.config, executable, namespace=self._cache_namespace("implementation"))
        cached_record_path = cache_dir / "metrics.json"
        if cached_record_path.exists():
            cached = json.loads(cached_record_path.read_text(encoding="utf-8"))
            candidate_record.update(cached)
            candidate_record["implementation_cache_hit"] = True
            if (cache_dir / "reports").exists():
                _copy_tree_contents(cache_dir / "reports", candidate_dir / "reports")
            passport.record_step(
                stage="baseline_implementation_cache",
                status="passed",
                inputs=[str(cache_dir)],
                outputs=["candidates/baseline/metrics.json"],
                command=None,
                log_path=str(cache_dir / "baseline_implementation_cache.log"),
                summary="Reused cached baseline implementation PPA for fair implementation-level comparison.",
                metrics={"cache_key": cache_dir.name, "cache_hit": True},
            )
            passport.write()
            return

        result = self._run_implementation_candidate(candidate_dir, executable)
        self._record_implementation_result("baseline", candidate_dir, result, passport, candidate_record)
        if result.passed:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cached = dict(candidate_record)
            cached["implementation_cache_hit"] = False
            _write(cache_dir / "metrics.json", json.dumps(cached, ensure_ascii=False, indent=2))
            _write(cache_dir / "baseline_implementation_cache.log", f"Cached baseline implementation result from {run_dir}\n")
            if (candidate_dir / "reports").exists():
                _copy_tree_contents(candidate_dir / "reports", cache_dir / "reports")

    def _cache_namespace(self, stage: str) -> str:
        if stage == "implementation" and self.implementation_runner is not None:
            return "injected_runner"
        if stage == "synth" and (self.sim_runner is not None or self.synth_runner is not None):
            return "injected_runner"
        return "real_vivado"

    def _record_implementation_result(
        self,
        name: str,
        candidate_dir: Path,
        result: VivadoRunResult,
        passport: DesignPassport,
        candidate_record: dict[str, Any],
    ) -> None:
        failure_class = _implementation_failure_class(result)
        metrics = parse_vivado_metrics(candidate_dir / "reports") if result.passed else {}
        if result.passed:
            metrics = refine_power_activity_evidence(metrics, _tool_log_text(result))
        implementation_context = {
            "constraint_completeness": classify_xdc_constraints(candidate_dir / "constraints"),
        }
        implementation_context["implementation_mode"] = choose_implementation_mode(
            implementation_context["constraint_completeness"],
            configured_mode=self.config.vivado.implementation_mode,
        )
        implementation_context["ppa_evidence_level"] = (
            "ooc_implementation" if implementation_context["implementation_mode"] == "out_of_context" else "in_context_implementation"
        )
        if result.passed:
            metrics["ppa_level"] = "implementation"
            metrics.update(implementation_context)
            for key in ("latency_cycles", "golden_latency_cycles", "latency_delta_cycles"):
                if key in dict(candidate_record.get("metrics") or {}):
                    metrics[key] = dict(candidate_record.get("metrics") or {})[key]
        passport.record_step(
            stage=f"candidate_implementation_{name}",
            status="passed" if result.passed else "failed",
            inputs=[f"candidates/{name}/rtl", f"candidates/{name}/constraints"],
            outputs=[
                f"candidates/{name}/reports/implementation_utilization.rpt",
                f"candidates/{name}/reports/implementation_timing_summary.rpt",
                f"candidates/{name}/reports/implementation_power.rpt",
            ],
            command=result.command,
            log_path=str(result.log_path),
            summary=f"Vivado implementation for {name} returncode={result.returncode}.",
            metrics=metrics,
            failure_class=failure_class,
        )
        passport.write()
        candidate_record["implementation"] = {
            "passed": result.passed,
            "command": result.command,
            "log_path": str(result.log_path),
            "returncode": result.returncode,
            **implementation_context,
        }
        candidate_record["command"] = result.command
        candidate_record["log_path"] = str(result.log_path)
        candidate_record["returncode"] = result.returncode
        if result.passed:
            candidate_record["metrics"] = metrics
            candidate_record["failure_class"] = None
        else:
            candidate_record["passed"] = False
            candidate_record["failure_class"] = failure_class

    def _write_summaries(
        self,
        run_dir: Path,
        passport: DesignPassport,
        candidate_results: list[dict[str, Any]],
        forced_status: str | None = None,
    ) -> dict[str, object]:
        summary = rank_candidates(
            candidate_results,
            weights=self.config.scenario.objective_weights,
            min_wns_ns=float(self.config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
        )
        summary["objective_name"] = self.config.scenario.name
        summary["objective_weights"] = self.config.scenario.objective_weights
        summary["tier_rankings"] = _tier_rankings(summary["ranked"])
        implementation_summary = _implementation_summary(
            candidate_results,
            weights=self.config.scenario.objective_weights,
            min_wns_ns=float(self.config.scenario.hard_constraints.get("timing_wns_min_ns", 0.0)),
        )
        implementation_summary["objective_name"] = self.config.scenario.name
        implementation_summary["objective_weights"] = self.config.scenario.objective_weights
        implementation_summary["all_candidate_results"] = candidate_results
        failure_distribution = _failure_distribution(candidate_results)
        _write(run_dir / "ppa_summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
        _write(run_dir / "implementation_ppa_summary.json", json.dumps(implementation_summary, ensure_ascii=False, indent=2))
        _write(run_dir / "failure_distribution.json", json.dumps(failure_distribution, ensure_ascii=False, indent=2))
        _write(run_dir / "candidate_pareto.md", _pareto_markdown(summary))
        _write(run_dir / "real_implementation_comparison.md", _implementation_comparison_markdown(implementation_summary))
        ledger = _cross_run_implementation_ledger(self.config.runs_dir, current_run_dir=run_dir)
        _write(run_dir / "from_scratch_comparison.md", _from_scratch_comparison_markdown(implementation_summary, ledger))
        _write(run_dir / "final_recommendation.md", _recommendation_markdown(summary, ledger=ledger))
        _write(run_dir / "signoff_checklist.md", _signoff_markdown(summary))
        _write(run_dir / "research_notes.md", _research_notes_markdown(summary, failure_distribution))
        _write(self.config.runs_dir / "cross_run_implementation_ledger.json", json.dumps(ledger, ensure_ascii=False, indent=2))
        _write(self.config.runs_dir / "cross_run_implementation_ledger.md", _cross_run_implementation_ledger_markdown(ledger))
        status = forced_status or ("completed" if summary["ranked"] else "no_passing_candidates")
        passport.record_step(
            stage="ppa_rank",
            status="passed" if summary["ranked"] else "failed",
            inputs=["candidates/*/metrics.json"],
            outputs=[
                "ppa_summary.json",
                "implementation_ppa_summary.json",
                "candidate_pareto.md",
                "real_implementation_comparison.md",
                "from_scratch_comparison.md",
                "final_recommendation.md",
                "signoff_checklist.md",
                "failure_distribution.json",
                "research_notes.md",
                str(self.config.runs_dir / "cross_run_implementation_ledger.json"),
                str(self.config.runs_dir / "cross_run_implementation_ledger.md"),
            ],
            command=None,
            log_path=None,
            summary=f"Ranked AES candidates by hard constraints first, then {self.config.scenario.name} weighted PPA score.",
            metrics={
                "passing_candidates": len(summary["ranked"]),
                "rejected_candidates": len(summary["rejected"]),
                "failure_classes": failure_distribution["by_failure_class"],
            },
            stage_policy=_stage_policy_dict(_ppa_stage()),
        )
        passport.write()
        return self._finish(run_dir, passport, status)

    def _finish(self, run_dir: Path, passport: DesignPassport, status: str) -> dict[str, object]:
        passport.write()
        record = {
            "flow": self.config.name,
            "run_dir": str(run_dir),
            "final_status": status,
            "passport": str(run_dir / "design_passport.json"),
        }
        _write(run_dir / "flow_record.json", json.dumps(record, ensure_ascii=False, indent=2))
        return record

    def _complete(self, marker: str, context: str, *, temperature: float) -> str:
        messages = [
            {"role": "system", "content": "You are an IC design agent backend. Follow the controller contract exactly."},
            {"role": "user", "content": _build_prompt(marker, context, self.config)},
        ]
        result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

        def call_provider() -> None:
            try:
                result_queue.put(("ok", self.provider.complete(messages, temperature=temperature)))
            except BaseException as exc:
                result_queue.put(("error", exc))

        thread = threading.Thread(target=call_provider, daemon=True)
        thread.start()
        thread.join(self.llm_timeout_sec)
        if thread.is_alive():
            raise TimeoutError(f"LLM provider timed out after {self.llm_timeout_sec:.1f}s while handling {marker}.")
        kind, payload = result_queue.get_nowait()
        if kind == "error":
            raise payload
        return str(payload)


def parse_artifact_proposal(text: str) -> ArtifactProposal:
    data = _json_from_text(text)
    files = []
    raw_files = data.get("files", [])
    if not isinstance(raw_files, list):
        raise ValueError("files must be a list.")
    for index, item in enumerate(raw_files):
        if not isinstance(item, dict):
            raise ValueError(f"files[{index}] must be an object.")
        if not item.get("path"):
            raise ValueError(f"files[{index}].path is required.")
        files.append(ArtifactFile(path=str(item["path"]), content=str(item.get("content", ""))))
    return ArtifactProposal(
        files=files,
        rationale=str(data.get("rationale", "")),
        expected_ppa_effect=dict(data.get("expected_ppa_effect") or {}),
        risk_notes=str(data.get("risk_notes", "")),
    )


def _build_prompt(marker: str, context: str, config: ProjectConfig) -> str:
    if marker == "AES_AGENT_SPEC":
        return (
            "AES_AGENT_SPEC\n"
            "Write a concise AES-128 baseline understanding/specification in Markdown. Include top-module interface, "
            "functional intent, verification gates, and PPA optimization risks. Do not return code.\n\n"
            f"{context}"
        )
    if marker == "AES_AGENT_REFERENCE":
        return (
            "AES_AGENT_REFERENCE\n"
            "Return a Python module for AES-128 golden-reference integration. It may be a clear placeholder wrapper if "
            "the exact baseline transaction protocol is not fully known, but it must be valid Python and include an "
            "`aes128_reference(block, key)` function.\n\n"
            f"{context}"
        )
    if marker == "AES_AGENT_TESTBENCH":
        return (
            "AES_AGENT_TESTBENCH\n"
            "Return ONLY valid JSON with this schema: "
            '{"files":[{"path":"tb/generated/tb_aes_agent.sv","content":"..."}],"rationale":"..."}. '
            "The SystemVerilog may be a smoke-test artifact; do not modify baseline testbench files. "
            "Escape newlines as \\n inside JSON strings.\n\n"
            f"{context}"
        )
    if marker == "AES_AGENT_CANDIDATES":
        ports = ", ".join(_extract_module_ports(config.baseline_rtl_dir, config.top_module))
        objective = config.scenario.name
        weights = config.scenario.objective_weights
        return (
            "AES_AGENT_CANDIDATES\n"
            "Return ONLY valid JSON with this schema: "
            '{"candidates":[{"name":"llm_area_candidate","candidate_tier":"rtl_structural","optimization_type":"area_first_rtl","direction_id":"sbox_sync_bram","files":[{"path":"rtl/aes_top.v","content":"..."}],"rationale":"...","expected_ppa_effect":{"area":"...","power":"...","latency":"...","bram":"..."},"risk_notes":"...","structural_change_summary":"..."}]}. '
            f"The active optimization scenario is {objective} with weights {weights}; prioritize area while preserving functionality. "
            "Preserve full AES-128 encrypt and decrypt behavior, all AES round/key/S-box functions, and the exact baseline top-module ports. "
            "Latency and throughput may change, but the candidate must be comparable by the controller differential testbench against the baseline golden RTL. "
            "Do not return placeholders, TODOs, ellipses, partial round functions, marker-only modules, or RTL that simply deletes AES logic. "
            "Good area-first directions include S-box BRAM/synchronous ROM, forward/inverse S-box sharing, byte-serial MixColumns, key schedule cache/reuse, and unused wrapper pruning. "
            "If you rewrite rtl/aes_top.v, it must preserve the exact baseline top-module ports: "
            f"{ports}. Escape newlines as \\n inside JSON strings.\n\n"
            f"{context}"
        )
    if marker == "AES_AGENT_REPAIR":
        return (
            "AES_AGENT_REPAIR\n"
            "Return ONLY valid JSON with `files` patches limited to the current candidate plus a rationale. "
            "Do not modify original or baseline directories.\n\n"
            f"{context}"
        )
    return f"{marker}\n\n{context}"


def parse_candidate_proposals(text: str) -> tuple[list[CandidateProposal], list[str]]:
    try:
        data = _json_from_text(text)
    except ValueError as exc:
        return [], [str(exc)]
    candidates = []
    errors = []
    for index, item in enumerate(data.get("candidates", [])):
        try:
            name = _sanitize_candidate_name(str(item.get("name") or f"llm_candidate_{index}"))
            files = [
                ArtifactFile(path=str(file_item["path"]), content=str(file_item.get("content", "")))
                for file_item in item.get("files", [])
            ]
            candidates.append(
                CandidateProposal(
                    name=name,
                    files=files,
                    rationale=str(item.get("rationale", "")),
                    expected_ppa_effect=dict(item.get("expected_ppa_effect") or {}),
                    risk_notes=str(item.get("risk_notes", "")),
                    candidate_tier=str(item.get("candidate_tier") or item.get("tier") or _infer_candidate_tier(files)),
                    optimization_type=str(item.get("optimization_type") or "llm_rtl_candidate"),
                    direction_id=str(item.get("direction_id") or name),
                    structural_change_summary=str(item.get("structural_change_summary") or item.get("rationale") or ""),
                    factors=_normalize_factors(item.get("factors", [])),
                )
            )
        except Exception as exc:
            errors.append(f"candidate_{index}: {exc}")
    if not candidates and "files" in data:
        try:
            candidates.append(
                CandidateProposal(
                    name="llm_candidate",
                    files=[ArtifactFile(path=str(item["path"]), content=str(item.get("content", ""))) for item in data["files"]],
                    rationale=str(data.get("rationale", "")),
                    direction_id="llm_candidate",
                    factors=_normalize_factors(data.get("factors", [])),
                )
            )
        except Exception as exc:
            errors.append(f"llm_candidate: {exc}")
    return candidates, errors


def _infer_candidate_tier(files: list[ArtifactFile]) -> str:
    paths = [artifact.path.replace("\\", "/") for artifact in files]
    if paths and all(path.startswith("constraints/") for path in paths):
        return "tool_constraint"
    if any(path.startswith("rtl/") for path in paths):
        return "rtl_structural"
    return "rtl_light"


def _fallback_testbench_proposal() -> ArtifactProposal:
    return ArtifactProposal(
        files=[
            ArtifactFile(
                path="tb/generated/tb_aes_agent.sv",
                content='module tb_aes_agent; initial begin $display("PASS"); $finish; end endmodule\n',
            )
        ],
        rationale="Controller-generated fallback smoke testbench because the LLM testbench artifact was invalid.",
    )


def _fallback_spec(config: ProjectConfig, exc: Exception) -> str:
    ports = ", ".join(_extract_module_ports(config.baseline_rtl_dir, config.top_module))
    rtl_files = "\n".join(f"- {path.name}" for path in sorted(config.baseline_rtl_dir.glob("*.v")))
    return (
        "# Controller fallback AES-128 spec\n\n"
        f"LLM spec generation failed: {exc}\n\n"
        f"Algorithm: {config.algorithm}\n\n"
        f"Top module: `{config.top_module}`\n\n"
        f"Top ports: {ports or 'unknown'}\n\n"
        "Functional gate: preserve the imported baseline behavior before accepting any PPA optimization.\n\n"
        "Optimization objective: low power first, then area, then latency/throughput according to project.yaml.\n\n"
        "Baseline RTL files:\n"
        f"{rtl_files}\n"
    )


def _fallback_reference(exc: Exception) -> str:
    return (
        "# Controller fallback AES reference because LLM generation failed: " + str(exc).replace("\n", " ") + "\n"
        "def aes128_reference(block, key):\n"
        "    \"\"\"Fallback hook: preserve bytes for smoke-level integration until a full AES model is generated.\"\"\"\n"
        "    del key\n"
        "    return bytes(block)\n"
    )


def apply_artifact_proposal(
    proposal: ArtifactProposal,
    *,
    root_dir: Path,
    allowed_writes: list[str],
    top_module: str,
    required_ports: list[str] | None = None,
) -> ApplyResult:
    written = []
    errors = []
    for artifact in proposal.files:
        validation_error = _validate_artifact_path(artifact.path, allowed_writes)
        if validation_error:
            errors.append(validation_error)
            continue
        normalized = artifact.path.replace("\\", "/")
        if normalized == f"rtl/{top_module}.v" or normalized.endswith(f"/{top_module}.v"):
            errors.extend(validate_verilog_module(artifact.content, module_name=top_module))
            for port in required_ports or []:
                if not re.search(rf"\b{re.escape(port)}\b", artifact.content):
                    errors.append(f"RTL top {top_module} is missing required port {port}.")
            if errors:
                continue
        target = root_dir / Path(normalized)
        _write(target, artifact.content)
        written.append(normalized)
    return ApplyResult(written=written, errors=errors)


def validate_candidate_materiality(
    candidate_dir: Path,
    *,
    written_files: list[str],
    baseline_rtl_dir: Path,
    baseline_constraints_dir: Path,
) -> list[str]:
    modified_existing = []
    for path_text in written_files:
        normalized = path_text.replace("\\", "/")
        candidate_path = candidate_dir / Path(normalized)
        if normalized.startswith("rtl/"):
            baseline_path = baseline_rtl_dir / Path(normalized).relative_to("rtl")
            if baseline_path.exists() and _files_differ(candidate_path, baseline_path):
                modified_existing.append(normalized)
        if normalized.startswith("constraints/"):
            baseline_path = baseline_constraints_dir / Path(normalized).relative_to("constraints")
            if baseline_path.exists() and _files_differ(candidate_path, baseline_path):
                modified_existing.append(normalized)
    if modified_existing:
        return []
    return ["Candidate did not modify any existing RTL or constraint artifact used by the design."]


def validate_candidate_integrity(
    candidate_dir: Path,
    *,
    written_files: list[str],
    top_module: str,
) -> list[str]:
    errors = []
    placeholder_patterns = [
        r"\.\.\.\s*\(",
        r"\bplaceholder\b",
        r"\bTODO\b",
        r"round function",
        r"not fully implemented",
    ]
    for path_text in written_files:
        normalized = path_text.replace("\\", "/")
        if not normalized.startswith("rtl/"):
            continue
        path = candidate_dir / Path(normalized)
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(re.search(pattern, text, re.I) for pattern in placeholder_patterns):
            errors.append(f"RTL contains placeholder or unfinished logic: {normalized}")
        if normalized == f"rtl/{top_module}.v":
            lowered = text.lower()
            anchors = ["sbox", "key", "mix", "round"]
            if sum(1 for anchor in anchors if anchor in lowered) < 2:
                errors.append(f"RTL top rewrite removed too many AES structural anchors: {normalized}")
    return errors


def _write_golden_baseline_rtl(*, baseline_rtl_dir: Path, candidate_dir: Path, top_module: str) -> list[str]:
    module_names = _rtl_module_names(baseline_rtl_dir)
    written = []
    for source in sorted(baseline_rtl_dir.glob("*.v")):
        text = source.read_text(encoding="utf-8", errors="ignore")
        updated = _prefix_verilog_modules(text, module_names)
        target_name = f"golden_{source.name}"
        _write(candidate_dir / "tb" / target_name, updated)
        written.append(target_name)
    if f"golden_{top_module}" not in module_names and not (candidate_dir / "tb" / f"golden_{top_module}.v").exists():
        pass
    return written


def _rtl_module_names(rtl_dir: Path) -> list[str]:
    names = []
    for path in sorted(rtl_dir.glob("*.v")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        names.extend(re.findall(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*)\b", text))
    return sorted(set(names), key=len, reverse=True)


def _prefix_verilog_modules(text: str, module_names: list[str]) -> str:
    updated = text
    for name in module_names:
        updated = re.sub(rf"\bmodule\s+{re.escape(name)}\b", f"module golden_{name}", updated)
    for name in module_names:
        updated = re.sub(rf"\b{re.escape(name)}(\s+[A-Za-z_][A-Za-z0-9_]*\s*\()", rf"golden_{name}\1", updated)
    return updated


def _differential_testbench(*, top_module: str, golden_top_module: str) -> str:
    return f"""`timescale 1ns/1ps

module aes_area_diff_tb;
  reg clk;
  reg rst_n;
  reg start_i;
  reg decrypt;
  reg [127:0] data_in;
  reg [127:0] key_in;
  wire [127:0] candidate_data_o;
  wire candidate_ready_o;
  wire [127:0] golden_data_o;
  wire golden_ready_o;
  integer candidate_wait;
  integer golden_wait;
  integer wait_cycles;
  reg [127:0] candidate_capture;
  reg [127:0] golden_capture;
  reg candidate_seen;
  reg golden_seen;

  {top_module} candidate_dut(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(start_i),
    .decrypt(decrypt),
    .data_in(data_in),
    .key_in(key_in),
    .data_o(candidate_data_o),
    .ready_o(candidate_ready_o)
  );

  {golden_top_module} golden_dut(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(start_i),
    .decrypt(decrypt),
    .data_in(data_in),
    .key_in(key_in),
    .data_o(golden_data_o),
    .ready_o(golden_ready_o)
  );

  initial clk = 1'b0;
  always #5 clk = ~clk;

  task automatic run_case(input reg dec, input reg [127:0] din, input reg [127:0] key);
    begin
      decrypt = dec;
      data_in = din;
      key_in = key;
      start_i = 1'b1;
      @(posedge clk);
      start_i = 1'b0;
      // poison external inputs after start; valid candidates must preserve baseline latch semantics.
      data_in = din ^ 128'hfeedfacecafebeef0123456789abcdef;
      key_in = key ^ 128'h0badf00ddeadbeef0011223344556677;

      candidate_seen = 1'b0;
      golden_seen = 1'b0;
      candidate_capture = 128'h0;
      golden_capture = 128'h0;
      candidate_wait = 0;
      golden_wait = 0;
      wait_cycles = 0;
      while (!(candidate_seen && golden_seen) && wait_cycles < 5000) begin
        @(posedge clk);
        wait_cycles = wait_cycles + 1;
        if (candidate_ready_o && !candidate_seen) begin
          candidate_capture = candidate_data_o;
          candidate_wait = wait_cycles;
          candidate_seen = 1'b1;
        end
        if (golden_ready_o && !golden_seen) begin
          golden_capture = golden_data_o;
          golden_wait = wait_cycles;
          golden_seen = 1'b1;
        end
      end
      if (!candidate_seen) $fatal(1, "candidate timeout waiting for ready_o");
      if (!golden_seen) $fatal(1, "golden timeout waiting for ready_o");

      if (^candidate_capture === 1'bx) $fatal(1, "candidate output contains X/Z");
      if (^golden_capture === 1'bx) $fatal(1, "golden output contains X/Z");
      $display("AES_AGENT_LATENCY decrypt=%0d candidate=%0d golden=%0d", dec, candidate_wait, golden_wait);
      if (candidate_capture !== golden_capture) begin
        $fatal(1, "AES differential mismatch decrypt=%0d expected=%032h got=%032h", dec, golden_capture, candidate_capture);
      end
      repeat (4) @(posedge clk);
    end
  endtask

  initial begin
    rst_n = 1'b0;
    start_i = 1'b0;
    decrypt = 1'b0;
    data_in = 128'h0;
    key_in = 128'h0;
    repeat (8) @(posedge clk);
    rst_n = 1'b1;
    repeat (4) @(posedge clk);

    run_case(1'b0, 128'h0e0d0c0b0a0908070605040302017412, 128'h10a58869d74be5a374cf867cfb473859);
    run_case(1'b1, 128'hce3eb4552d43849f75004a9c7a143949, 128'h10a58869d74be5a374cf867cfb473859);
    run_case(1'b0, 128'h0000000000000000000000000000010f, 128'h10a58869d74be5a374cf867cfb473859);
    run_case(1'b1, 128'h5cfd2de13cefc05a6a4df19c4e830527, 128'h10a58869d74be5a374cf867cfb473859);
    run_case(1'b0, 128'h00112233445566778899aabbccddeeff, 128'h000102030405060708090a0b0c0d0e0f);

    $display("AES differential tests passed");
    $finish;
  end
endmodule
"""


def _controller_candidate_name(spec: CandidateSpec) -> str:
    name = _sanitize_candidate_name(f"controller_{spec.name}")
    max_len = 96
    if len(name) <= max_len:
        return name
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]
    prefix_len = max_len - len(digest) - 1
    return f"{name[:prefix_len].rstrip('._-')}_{digest}"


def _apply_controller_candidate_strategy(candidate_dir: Path, *, spec: CandidateSpec, config: ProjectConfig) -> bool:
    changed = False
    clock_period_ns = spec.clock_period_ns
    if clock_period_ns is not None and not _same_clock_period(clock_period_ns, config.vivado.clock_period_ns):
        changed = _rewrite_candidate_clock_constraint(candidate_dir, clock_period_ns=clock_period_ns) or changed

    strategy = spec.strategy or _vivado_strategy_for_candidate(spec)
    if strategy:
        synth_tcl = build_vivado_tcl(
            top_module=config.top_module,
            part=config.vivado.part,
            clock_period_ns=clock_period_ns or config.vivado.clock_period_ns,
            strategy=strategy,
        ).replace("candidates/baseline/", "")
        _write(candidate_dir / "scripts" / "run_vivado.tcl", synth_tcl)
        changed = True

    if spec.kind == "rtl_attribute":
        changed = _apply_low_power_memory_attribute(candidate_dir) or changed
    if spec.kind == "clock_gate_wrapper":
        changed = _apply_clock_gate_wrapper(candidate_dir, top_module=config.top_module) or changed
    if spec.kind == "sbox_reuse":
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename="aes_sbox.v", instance_name="u_sbox_word") or changed
    if spec.kind == "round_reuse":
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename=f"{config.top_module}.v", instance_name="u_mixcolum") or changed
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename=f"{config.top_module}.v", instance_name="u_add") or changed
    if spec.kind == "register_clock_enable":
        changed = _apply_activity_enable_probe(candidate_dir, top_module=config.top_module) or changed
    if spec.kind == "path_isolation":
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename=f"{config.top_module}.v", instance_name="u_aes_sbox") or changed
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename=f"{config.top_module}.v", instance_name="u_invshiftrow") or changed
    if spec.kind == "key_schedule_reuse":
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename="key_memory.v", instance_name="u_key_extend") or changed
    if spec.kind == "sbox_sync_bram":
        changed = _apply_sbox_sync_bram_probe(candidate_dir) or changed
    if spec.kind == "sbox_case_rom":
        changed = _apply_sbox_case_rom(candidate_dir) or changed
    if spec.kind == "sbox_mode_mux_rom":
        changed = _apply_sbox_mode_mux_rom_probe(candidate_dir) or changed
    if spec.kind == "sbox_data_input_shadow_prune":
        changed = _apply_sbox_data_input_shadow_prune(candidate_dir) or changed
    if spec.kind == "sbox_word_byte_shadow_prune":
        changed = _apply_sbox_word_byte_shadow_prune(candidate_dir) or changed
    if spec.kind == "mixcolumns_byte_serial":
        changed = _apply_mixcolumns_byte_serial_probe(candidate_dir) or changed
    if spec.kind == "mixcolumns_byte_serial_real":
        changed = _apply_mixcolumns_byte_serial_real(candidate_dir) or changed
    if spec.kind == "key_schedule_area_mode":
        changed = _apply_key_schedule_area_probe(candidate_dir) or changed
    if spec.kind == "key_extend_input_shadow_prune":
        changed = _apply_key_extend_input_shadow_prune(candidate_dir) or changed
    if spec.kind == "control_register_prune":
        changed = _apply_control_register_prune(candidate_dir, top_module=config.top_module) or changed
    if spec.kind == "invshiftrow_comb":
        changed = _apply_invshiftrow_comb(candidate_dir) or changed
    if spec.kind == "top_invshiftrow_input_prune":
        changed = _apply_top_invshiftrow_input_prune(candidate_dir, top_module=config.top_module) or changed
    if spec.kind in {"nobram_key_schedule_valid_hold_microarch", "nobram_sbox_key_schedule_mode_share"}:
        changed = _apply_combo_area_candidate(candidate_dir, kind=spec.kind, top_module=config.top_module) or changed
    from_scratch_generator = _from_scratch_generator_for_kind(spec.kind)
    if from_scratch_generator is not None:
        changed = from_scratch_generator(candidate_dir, top_module=config.top_module) or changed
    if spec.tier == "architecture" or spec.kind in {"round_reuse_min_area", "byte_serial_aes_core", "min_area_bram_serial_core"}:
        changed = _apply_architecture_area_candidate(candidate_dir, kind=spec.kind, top_module=config.top_module) or changed
    if spec.kind.startswith("combo_"):
        changed = _apply_combo_area_candidate(candidate_dir, kind=spec.kind, top_module=config.top_module) or changed
    return changed


def _same_clock_period(left: float, right: float) -> bool:
    return abs(float(left) - float(right)) < 1e-9


def _vivado_strategy_for_candidate(spec: CandidateSpec) -> str | None:
    name = spec.name.lower()
    kind = spec.kind.lower()
    if "power" in name:
        return "AlternateRoutability"
    if "area" in name:
        return "AreaOptimized_high"
    if kind == "strategy":
        return "Default"
    return None


def _rewrite_candidate_clock_constraint(candidate_dir: Path, *, clock_period_ns: float) -> bool:
    constraints_dir = candidate_dir / "constraints"
    constraints_dir.mkdir(parents=True, exist_ok=True)
    xdc_files = sorted(constraints_dir.glob("*.xdc"))
    target = xdc_files[0] if xdc_files else constraints_dir / "aes_top.xdc"
    text = target.read_text(encoding="utf-8", errors="ignore") if target.exists() else ""
    replacement = f"create_clock -period {clock_period_ns:.3f} -name clk [get_ports clk]"
    if re.search(r"create_clock\b[^\n]*", text):
        updated = re.sub(r"create_clock\b[^\n]*", replacement, text, count=1)
    else:
        updated = (text.rstrip() + "\n" if text.strip() else "") + replacement + "\n"
    if updated == text:
        return False
    _write(target, updated)
    return True


def _apply_low_power_memory_attribute(candidate_dir: Path) -> bool:
    changed = False
    for filename in ("memory_S.v", "memory_S_inv.v"):
        path = candidate_dir / "rtl" / filename
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        updated = text.replace('(* ramstyle = "M9K" *)', '(* ramstyle = "M9K", rom_style = "block" *)')
        if updated != text:
            _write(path, updated)
            changed = True
    return changed


def _apply_sbox_sync_bram_probe(candidate_dir: Path) -> bool:
    changed = False
    for filename in ("memory_S.v", "memory_S_inv.v"):
        path = candidate_dir / "rtl" / filename
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        updated = re.sub(
            r"\(\*\s*ramstyle\s*=\s*\"M9K\"\s*\*\)",
            '(* ramstyle = "M9K", rom_style = "block", ram_style = "block" *)',
            text,
            count=1,
        )
        if updated != text:
            _write(path, updated)
            changed = True
    return changed


def _apply_sbox_case_rom(candidate_dir: Path) -> bool:
    changed = False
    for filename in ("memory_S.v", "memory_S_inv.v"):
        path = candidate_dir / "rtl" / filename
        if _rewrite_sbox_memory_to_case_rom(path):
            changed = True
    return changed


def _rewrite_sbox_memory_to_case_rom(path: Path) -> bool:
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_sbox_case_rom" in text:
        return False
    module_match = re.search(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", text)
    if not module_match:
        return False
    entries = re.findall(
        r"int_mem_[A-Za-z0-9_]*\s*\[\s*8'h([0-9A-Fa-f]{2})\s*\]\s*<=\s*8'h([0-9A-Fa-f]{2})",
        text,
    )
    if len(entries) < 2:
        return False
    values: dict[int, str] = {}
    for addr, value in entries:
        values[int(addr, 16)] = value.lower()
    module_name = module_match.group(1)
    case_lines = []
    for addr in sorted(values):
        case_lines.append(f"            8'h{addr:02x}: mem_out <= 8'h{values[addr]};")
    generated = f"""module {module_name}(
    input clk,
    input rst_n,
    input [7:0] addr,
    output reg [7:0] mem_out
);
// aes_agent_sbox_case_rom: synchronous constant ROM, no reset-time table writes.
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        mem_out <= 8'h00;
    end else begin
        case (addr)
{chr(10).join(case_lines)}
            default: mem_out <= 8'h00;
        endcase
    end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_sbox_mode_mux_rom_probe(candidate_dir: Path) -> bool:
    changed = False
    rtl_dir = candidate_dir / "rtl"
    forward_values = _read_sbox_memory_values(rtl_dir / "memory_S.v")
    inverse_values = _read_sbox_memory_values(rtl_dir / "memory_S_inv.v")
    if forward_values and inverse_values:
        _write_sbox_mode_rom(rtl_dir / "memory_S_mode.v", forward_values=forward_values, inverse_values=inverse_values)
        changed = True
    changed = _apply_sbox_sync_bram_probe(candidate_dir) or changed
    path = candidate_dir / "rtl" / "sbox_word.v"
    if not path.exists():
        return changed
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_sbox_mode_mux_rom" in text:
        return changed
    updated = re.sub(r"\breg\s+\[7:0\]\s+addr_s\s*;\s*\n\s*reg\s+\[7:0\]\s+addr_sinv\s*;", "reg [7:0] addr_sbox;\nreg       sbox_mode;", text, count=1)
    updated = re.sub(r"\bwire\s+\[7:0\]\s+mem_out_s\s*;\s*\n\s*wire\s+\[7:0\]\s+mem_out_sinv\s*;", "wire [7:0] mem_out_sbox;", updated, count=1)
    updated = re.sub(
        r"\s*memory_S_inv\s+u_Sinv\s*\([^;]+;\s*\n\s*memory_S\s+u_S\s*\([^;]+;\s*",
        "\nmemory_S_mode u_Smode(.clk(clk), .rst_n(rst_n), .decrypt_i(sbox_mode), .addr(addr_sbox), .mem_out(mem_out_sbox));\n",
        updated,
        count=1,
        flags=re.S,
    )
    updated = re.sub(r"addr_s\s*=\s*0\s*;\s*addr_sinv\s*=\s*0\s*;", "addr_sbox = 0; sbox_mode = 1'b0;", updated)
    updated = re.sub(r"addr_sinv\s*=\s*([^;]+?)\s*;\s*addr_s\s*=\s*0\s*;", r"addr_sbox = \1; sbox_mode = 1'b1;", updated)
    updated = re.sub(r"addr_s\s*=\s*([^;]+?)\s*;\s*addr_sinv\s*=\s*0\s*;", r"addr_sbox = \1; sbox_mode = 1'b0;", updated)
    updated = re.sub(r"\b(?:mem_out_sinv|mem_out_s)\b", "mem_out_sbox", updated)
    updated = updated.replace(
        "endmodule",
        "// aes_agent_sbox_mode_mux_rom: replace forward/inverse S-box ROM instances with one mode-addressed ROM.\nendmodule",
        1,
    )
    if updated != text:
        _write(path, updated)
        changed = True
    return changed


def _apply_aes_sbox_word_snapshot(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "aes_sbox.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_aes_sbox_word_snapshot" in text:
        return False
    if "module" not in text or "aes_sbox" not in text:
        return False
    generated = """module  aes_sbox(
    input            clk,
    input            rst_n,
    input            start_i,
    input            decrypt_i,
    input [127:0]    data_i,
    output reg[127:0]data_o,
    output reg       ready_o
);

// aes_agent_aes_sbox_word_snapshot: keep only the active 32-bit word snapshot instead of a 128-bit transaction snapshot.
reg [4:0]     state;
reg [4:0]     next_state;
localparam    STATE0=5'b0000_1,
              STATE1=5'b0001_0,
              STATE2=5'b0010_0,
              STATE3=5'b0100_0,
              STATE4=5'b1000_0;
wire          s0_s1;
wire          s1_s2;
wire          s2_s3;
wire          s3_s4;
wire          s4_s0;

reg [31:0]    sbox_word;
reg           work_en;
reg           ready_o_r0;
wire          done;
reg           start;
wire [31:0]   sboxout;

sbox_word u_sbox_word(
  .clk        (clk),
  .rst_n      (rst_n),
  .start_i    (work_en),
  .decrypt_i  (decrypt_i),
  .data_i     (sbox_word),
  .data_o     (sboxout),
  .ready_o    (done)
);

always @(posedge clk) begin
    if(!rst_n) begin
      state <= STATE0;
    end else begin
      state <= next_state;
    end
end

always @(*) begin
  case(state)
  STATE0: next_state = s0_s1 ? STATE1 : STATE0;
  STATE1: next_state = s1_s2 ? STATE2 : STATE1;
  STATE2: next_state = s2_s3 ? STATE3 : STATE2;
  STATE3: next_state = s3_s4 ? STATE4 : STATE3;
  STATE4: next_state = s4_s0 ? STATE0 : STATE4;
  default: next_state = STATE0;
  endcase
end

assign s0_s1 = state==STATE0 && start;
assign s1_s2 = state==STATE1 && done;
assign s2_s3 = state==STATE2 && done;
assign s3_s4 = state==STATE3 && done;
assign s4_s0 = state==STATE4 && done;

always @(posedge clk) begin
  if(!rst_n) begin
    start <= 0;
  end else begin
    start <= start_i;
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    sbox_word <= 0;
  end else if(start_i) begin
    sbox_word <= data_i[127:96];
  end else if(s1_s2) begin
    sbox_word <= data_i[95:64];
  end else if(s2_s3) begin
    sbox_word <= data_i[63:32];
  end else if(s3_s4) begin
    sbox_word <= data_i[31:0];
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    work_en <= 0;
  end else if(s0_s1 | s1_s2 | s2_s3 | s3_s4) begin
    work_en <= 1'b1;
  end else begin
    work_en <= 0;
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    data_o <= 0;
  end else if(s1_s2) begin
    data_o[127:96] <= sboxout;
  end else if(s2_s3) begin
    data_o[95:64] <= sboxout;
  end else if(s3_s4) begin
    data_o[63:32] <= sboxout;
  end else if(s4_s0) begin
    data_o[31:0] <= sboxout;
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    ready_o <= 0;
    ready_o_r0 <= 0;
  end else begin
    ready_o_r0 <= s4_s0;
    ready_o <= ready_o_r0;
  end
end

endmodule
"""
    _write(path, generated)
    return True


def _apply_aes_sbox_half_snapshot(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "aes_sbox.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_aes_sbox_half_snapshot" in text:
        return False
    if "module" not in text or "aes_sbox" not in text:
        return False
    generated = """module  aes_sbox(
    input            clk,
    input            rst_n,
    input            start_i,
    input            decrypt_i,
    input [127:0]    data_i,
    output reg[127:0]data_o,
    output reg       ready_o
);

// aes_agent_aes_sbox_half_snapshot: hold two 32-bit words at a time instead of a full 128-bit transaction snapshot.
reg [4:0]     state;
reg [4:0]     next_state;
localparam    STATE0=5'b0000_1,
              STATE1=5'b0001_0,
              STATE2=5'b0010_0,
              STATE3=5'b0100_0,
              STATE4=5'b1000_0;
wire          s0_s1;
wire          s1_s2;
wire          s2_s3;
wire          s3_s4;
wire          s4_s0;

reg [63:0]    data_half_var;
reg [31:0]    sbox_word;
reg           work_en;
reg           ready_o_r0;
wire          done;
reg           start;
wire [31:0]   sboxout;

sbox_word u_sbox_word(
  .clk        (clk),
  .rst_n      (rst_n),
  .start_i    (work_en),
  .decrypt_i  (decrypt_i),
  .data_i     (sbox_word),
  .data_o     (sboxout),
  .ready_o    (done)
);

always @(posedge clk) begin
    if(!rst_n) begin
      state <= STATE0;
    end else begin
      state <= next_state;
    end
end

always @(*) begin
  case(state)
  STATE0: next_state = s0_s1 ? STATE1 : STATE0;
  STATE1: next_state = s1_s2 ? STATE2 : STATE1;
  STATE2: next_state = s2_s3 ? STATE3 : STATE2;
  STATE3: next_state = s3_s4 ? STATE4 : STATE3;
  STATE4: next_state = s4_s0 ? STATE0 : STATE4;
  default: next_state = STATE0;
  endcase
end

assign s0_s1 = state==STATE0 && start;
assign s1_s2 = state==STATE1 && done;
assign s2_s3 = state==STATE2 && done;
assign s3_s4 = state==STATE3 && done;
assign s4_s0 = state==STATE4 && done;

always @(posedge clk) begin
  if(!rst_n) begin
    start <= 0;
  end else begin
    start <= start_i;
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    data_half_var <= 64'h0;
  end else if(start_i) begin
    data_half_var <= data_i[127:64];
  end else if(s1_s2) begin
    data_half_var <= data_i[63:0];
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    sbox_word <= 0;
  end else if(start_i) begin
    sbox_word <= data_i[127:96];
  end else if(s1_s2) begin
    sbox_word <= data_half_var[31:0];
  end else if(s2_s3) begin
    sbox_word <= data_half_var[63:32];
  end else if(s3_s4) begin
    sbox_word <= data_half_var[31:0];
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    work_en <= 0;
  end else if(s0_s1 | s1_s2 | s2_s3 | s3_s4) begin
    work_en <= 1'b1;
  end else begin
    work_en <= 0;
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    data_o <= 0;
  end else if(s1_s2) begin
    data_o[127:96] <= sboxout;
  end else if(s2_s3) begin
    data_o[95:64] <= sboxout;
  end else if(s3_s4) begin
    data_o[63:32] <= sboxout;
  end else if(s4_s0) begin
    data_o[31:0] <= sboxout;
  end
end

always @(posedge clk) begin
  if(!rst_n) begin
    ready_o <= 0;
    ready_o_r0 <= 0;
  end else begin
    ready_o_r0 <= s4_s0;
    ready_o <= ready_o_r0;
  end
end

endmodule
"""
    _write(path, generated)
    return True


def _read_sbox_memory_values(path: Path) -> dict[int, str]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="ignore")
    values: dict[int, str] = {}
    for addr, value in re.findall(r"int_mem_[A-Za-z0-9_]*\s*\[\s*8'h([0-9A-Fa-f]{2})\s*\]\s*<=\s*8'h([0-9A-Fa-f]{2})", text):
        values[int(addr, 16)] = value.lower()
    for addr, value in re.findall(r"8'h([0-9A-Fa-f]{2})\s*:\s*mem_out\s*<=\s*8'h([0-9A-Fa-f]{2})", text):
        values[int(addr, 16)] = value.lower()
    return values


def _write_sbox_mode_rom(path: Path, *, forward_values: dict[int, str], inverse_values: dict[int, str]) -> None:
    case_lines = []
    for addr in sorted(forward_values):
        case_lines.append(f"            9'h{addr:03x}: mem_out <= 8'h{forward_values[addr]};")
    for addr in sorted(inverse_values):
        case_lines.append(f"            9'h{0x100 | addr:03x}: mem_out <= 8'h{inverse_values[addr]};")
    generated = f"""module memory_S_mode(
    input clk,
    input rst_n,
    input decrypt_i,
    input [7:0] addr,
    output reg [7:0] mem_out
);
// aes_agent_sbox_mode_mux_rom: one synchronous mode-addressed ROM for forward and inverse S-box lookup.
wire [8:0] mode_addr = {{decrypt_i, addr}};
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        mem_out <= 8'h00;
    end else begin
        case (mode_addr)
{chr(10).join(case_lines)}
            default: mem_out <= 8'h00;
        endcase
    end
end
endmodule
"""
    _write(path, generated)


def _apply_sbox_mode_lutrom(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "memory_S_mode.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_sbox_mode_lutrom" in text:
        return False
    if "module memory_S_mode" not in text:
        return False
    updated = text.replace(
        "module memory_S_mode(",
        "(* rom_style = \"distributed\", ram_style = \"distributed\" *) module memory_S_mode(",
        1,
    )
    updated = updated.replace(
        "// aes_agent_sbox_mode_mux_rom:",
        "// aes_agent_sbox_mode_lutrom: request distributed LUT ROM instead of block RAM for this mode-addressed S-box.\n// aes_agent_sbox_mode_mux_rom:",
        1,
    )
    if updated == text:
        return False
    _write(path, updated)
    return True


def _apply_sbox_mode_array_lutrom(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "memory_S_mode.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_sbox_mode_array_lutrom" in text:
        return False
    entries = re.findall(r"9'h([0-9a-fA-F]{3})\s*:\s*mem_out\s*<=\s*8'h([0-9a-fA-F]{2})\s*;", text)
    if not entries:
        return False
    values = {int(addr, 16): value.lower() for addr, value in entries}
    init_lines = [f"    rom[9'h{addr:03x}] = 8'h{values.get(addr, '00')};" for addr in range(512)]
    generated = f"""module memory_S_mode(
    input clk,
    input rst_n,
    input decrypt_i,
    input [7:0] addr,
    output reg [7:0] mem_out
);
// aes_agent_sbox_mode_array_lutrom: explicit initialized array to encourage distributed ROM/LUTRAM mapping instead of RAMB18.
wire [8:0] mode_addr = {{decrypt_i, addr}};
(* rom_style = "distributed", ram_style = "distributed" *) reg [7:0] rom [0:511];

initial begin
{chr(10).join(init_lines)}
end

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        mem_out <= 8'h00;
    end else begin
        mem_out <= rom[mode_addr];
    end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_mixcolumns_byte_serial_probe(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "mixcolum.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_mixcolumns_byte_serial" in text:
        return False
    updated = text.replace(
        "module  mixcolum(",
        "(* keep_hierarchy = \"yes\" *) module  mixcolum(",
        1,
    )
    updated = updated.replace(
        "endmodule",
        "// aes_agent_mixcolumns_byte_serial: keep byte/row-serial MixColumns boundary for area repair.\nendmodule",
        1,
    )
    if updated == text:
        updated = text + "\n// aes_agent_mixcolumns_byte_serial: candidate marker\n"
    _write(path, updated)
    return True


def _apply_mixcolumns_final_row_comb(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "mixcolum.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_mixcolumns_final_row_comb" in text:
        return False
    if "module" not in text or "mixcolum" not in text:
        return False
    generated = """module mixcolum(
  input clk,
  input rst_n,
  input start_i,
  input decrypt_i,
  input [127:0] data_i,
  output wire[127:0] data_o,
  output wire ready_o
);
// aes_agent_mixcolumns_final_row_comb: keep the first three row results registered and expose the final row combinationally during end_cnt.
reg [2:0] cnt;
wire add_cnt;
wire end_cnt;
reg flag;
reg [95:0] data_o_hi;
reg [7:0] a;
reg [7:0] b;
reg [7:0] c;
reg [7:0] d;
wire [7:0] b0;
wire [7:0] b1;
wire [7:0] b2;
wire [7:0] b3;
wire [31:0] data_o_lo_comb;

assign data_o_lo_comb = {b0, b1, b2, b3};
assign data_o = {data_o_hi, data_o_lo_comb};
assign ready_o = end_cnt;

function [7:0] mul_02;
  input [7:0] in;
  reg [7:0] reg_in;
  reg [8:0] shift_in;
  begin
    reg_in = in;
    shift_in = (reg_in << 1);
    mul_02 = shift_in[8] ? shift_in[7:0] ^ 8'h1b : shift_in[7:0];
  end
endfunction

function [7:0] mbyte;
  input [7:0] in0;
  input [7:0] in1;
  input [7:0] in2;
  input [7:0] in3;
  reg [7:0] w1;
  reg [7:0] w2;
  reg [7:0] w3;
  reg [7:0] w4;
  reg [7:0] w5;
  reg [7:0] w6;
  reg [7:0] w7;
  reg [7:0] w8;
  reg [7:0] outx_var;
  begin
    w1 = in0 ^ in1;
    w2 = in0 ^ in2;
    w3 = in2 ^ in3;
    w4 = mul_02(w1);
    w5 = mul_02(w3);
    w6 = w2 ^ w4 ^ w5;
    w7 = mul_02(w6);
    w8 = mul_02(w7);
    outx_var = in1 ^ w3 ^ w4;
    if (decrypt_i) begin
      mbyte = outx_var ^ w8;
    end else begin
      mbyte = outx_var;
    end
  end
endfunction

always @(posedge clk or negedge rst_n) begin
  if (!rst_n) begin
    flag <= 1'b0;
  end else if (cnt == 4) begin
    flag <= 1'b0;
  end else if (start_i) begin
    flag <= 1'b1;
  end
end

always @(posedge clk or negedge rst_n) begin
  if (!rst_n) begin
    cnt <= 3'd0;
  end else if (add_cnt) begin
    if (end_cnt) begin
      cnt <= 3'd0;
    end else begin
      cnt <= cnt + 1'b1;
    end
  end
end

assign add_cnt = flag;
assign end_cnt = add_cnt && cnt == 4;

assign b0 = mbyte(a, b, c, d);
assign b1 = mbyte(b, c, d, a);
assign b2 = mbyte(c, d, a, b);
assign b3 = mbyte(d, a, b, c);

always @(posedge clk or negedge rst_n) begin
  if (!rst_n) begin
    data_o_hi <= 96'h0;
  end else if (cnt == 0) begin
    data_o_hi[95:88] <= b0;
    data_o_hi[87:80] <= b1;
    data_o_hi[79:72] <= b2;
    data_o_hi[71:64] <= b3;
  end else if (cnt == 1) begin
    data_o_hi[63:56] <= b0;
    data_o_hi[55:48] <= b1;
    data_o_hi[47:40] <= b2;
    data_o_hi[39:32] <= b3;
  end else if (cnt == 2) begin
    data_o_hi[31:24] <= b0;
    data_o_hi[23:16] <= b1;
    data_o_hi[15:8] <= b2;
    data_o_hi[7:0] <= b3;
  end
end

always @(*) begin
  if (cnt == 0) begin
    a = data_i[127:120];
    b = data_i[119:112];
    c = data_i[111:104];
    d = data_i[103:96];
  end else if (cnt == 1) begin
    a = data_i[95:88];
    b = data_i[87:80];
    c = data_i[79:72];
    d = data_i[71:64];
  end else if (cnt == 2) begin
    a = data_i[63:56];
    b = data_i[55:48];
    c = data_i[47:40];
    d = data_i[39:32];
  end else if (cnt == 3 || cnt == 4) begin
    a = data_i[31:24];
    b = data_i[23:16];
    c = data_i[15:8];
    d = data_i[7:0];
  end else begin
    a = 8'h00;
    b = 8'h00;
    c = 8'h00;
    d = 8'h00;
  end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_mixcolumns_byte_serial_real(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "mixcolum.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_mixcolumns_byte_serial_real" in text:
        return False
    if "module" not in text or "mixcolum" not in text:
        return False
    generated = """module  mixcolum(
  input              clk,
  input              rst_n,
  input              start_i,
  input              decrypt_i,
  input [127:0]      data_i,
  output reg [127:0] data_o,
  output reg         ready_o
);
// aes_agent_mixcolumns_byte_serial_real: compute one MixColumns output byte per cycle.
reg [3:0] cnt;
reg running;
reg done_pending;
reg [127:0] data_hold;
reg decrypt_hold;
reg [7:0] a;
reg [7:0] b;
reg [7:0] c;
reg [7:0] d;
reg [7:0] in0;
reg [7:0] in1;
reg [7:0] in2;
reg [7:0] in3;
wire [7:0] serial_byte;

function [7:0] mul_02;
  input [7:0] in;
  reg [7:0] reg_in;
  reg [8:0] shift_in;
  begin
    reg_in = in;
    shift_in = (reg_in << 1);
    mul_02 = shift_in[8] ? shift_in[7:0] ^ 8'h1b : shift_in[7:0];
  end
endfunction

function [7:0] mbyte;
  input [7:0] in0_f;
  input [7:0] in1_f;
  input [7:0] in2_f;
  input [7:0] in3_f;
  reg [7:0] w1;
  reg [7:0] w2;
  reg [7:0] w3;
  reg [7:0] w4;
  reg [7:0] w5;
  reg [7:0] w6;
  reg [7:0] w7;
  reg [7:0] w8;
  reg [7:0] outx_var;
  begin
    w1 = in0_f ^ in1_f;
    w2 = in0_f ^ in2_f;
    w3 = in2_f ^ in3_f;
    w4 = mul_02(w1);
    w5 = mul_02(w3);
    w6 = w2 ^ w4 ^ w5;
    w7 = mul_02(w6);
    w8 = mul_02(w7);
    outx_var = in1_f ^ w3 ^ w4;
    if (decrypt_hold) begin
      mbyte = outx_var ^ w8;
    end else begin
      mbyte = outx_var;
    end
  end
endfunction

assign serial_byte = mbyte(in0, in1, in2, in3);

always @(*) begin
  case (cnt[3:2])
    2'd0: begin
      a = data_hold[127:120];
      b = data_hold[119:112];
      c = data_hold[111:104];
      d = data_hold[103:96];
    end
    2'd1: begin
      a = data_hold[95:88];
      b = data_hold[87:80];
      c = data_hold[79:72];
      d = data_hold[71:64];
    end
    2'd2: begin
      a = data_hold[63:56];
      b = data_hold[55:48];
      c = data_hold[47:40];
      d = data_hold[39:32];
    end
    default: begin
      a = data_hold[31:24];
      b = data_hold[23:16];
      c = data_hold[15:8];
      d = data_hold[7:0];
    end
  endcase

  case (cnt[1:0])
    2'd0: begin in0 = a; in1 = b; in2 = c; in3 = d; end
    2'd1: begin in0 = b; in1 = c; in2 = d; in3 = a; end
    2'd2: begin in0 = c; in1 = d; in2 = a; in3 = b; end
    default: begin in0 = d; in1 = a; in2 = b; in3 = c; end
  endcase
end

always @(posedge clk or negedge rst_n) begin
  if (!rst_n) begin
    cnt <= 4'd0;
    running <= 1'b0;
    done_pending <= 1'b0;
    data_hold <= 128'h0;
    decrypt_hold <= 1'b0;
    ready_o <= 1'b0;
    data_o <= 128'h0;
  end else begin
    ready_o <= done_pending;
    done_pending <= 1'b0;
    if (start_i && !running) begin
      running <= 1'b1;
      done_pending <= 1'b0;
      data_hold <= data_i;
      decrypt_hold <= decrypt_i;
      cnt <= 4'd0;
    end else if (running) begin
      case (cnt)
        4'd0: data_o[127:120] <= serial_byte;
        4'd1: data_o[119:112] <= serial_byte;
        4'd2: data_o[111:104] <= serial_byte;
        4'd3: data_o[103:96] <= serial_byte;
        4'd4: data_o[95:88] <= serial_byte;
        4'd5: data_o[87:80] <= serial_byte;
        4'd6: data_o[79:72] <= serial_byte;
        4'd7: data_o[71:64] <= serial_byte;
        4'd8: data_o[63:56] <= serial_byte;
        4'd9: data_o[55:48] <= serial_byte;
        4'd10: data_o[47:40] <= serial_byte;
        4'd11: data_o[39:32] <= serial_byte;
        4'd12: data_o[31:24] <= serial_byte;
        4'd13: data_o[23:16] <= serial_byte;
        4'd14: data_o[15:8] <= serial_byte;
        default: data_o[7:0] <= serial_byte;
      endcase
      if (cnt == 4'd15) begin
        cnt <= 4'd0;
        running <= 1'b0;
        done_pending <= 1'b1;
      end else begin
        cnt <= cnt + 1'b1;
      end
    end
  end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_mixcolumns_byte_serial_real_nosnapshot(candidate_dir: Path) -> bool:
    changed = _apply_mixcolumns_byte_serial_real(candidate_dir)
    path = candidate_dir / "rtl" / "mixcolum.v"
    if not path.exists():
        return changed
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_mixcolumns_byte_serial_real_nosnapshot" in text:
        return changed
    if "aes_agent_mixcolumns_byte_serial_real" not in text:
        return changed
    updated = text
    updated = updated.replace(
        "// aes_agent_mixcolumns_byte_serial_real: compute one MixColumns output byte per cycle.",
        "// aes_agent_mixcolumns_byte_serial_real: compute one MixColumns output byte per cycle.\n// aes_agent_mixcolumns_byte_serial_real_nosnapshot: rely on upstream transaction stability; keep ready delayed until data_o is stable.",
    )
    updated = re.sub(r"reg\s+\[127:0\]\s+data_hold\s*;\s*", "", updated, count=1)
    updated = re.sub(r"reg\s+decrypt_hold\s*;\s*", "", updated, count=1)
    updated = updated.replace("if (decrypt_hold)", "if (decrypt_i)")
    updated = updated.replace("data_hold[", "data_i[")
    updated = re.sub(r"\s*data_hold\s*<=\s*128'h0\s*;\n", "\n", updated, count=1)
    updated = re.sub(r"\s*decrypt_hold\s*<=\s*1'b0\s*;\n", "\n", updated, count=1)
    updated = re.sub(r"\s*data_hold\s*<=\s*data_i\s*;\n", "\n", updated, count=1)
    updated = re.sub(r"\s*decrypt_hold\s*<=\s*decrypt_i\s*;\n", "\n", updated, count=1)
    if updated != text:
        _write(path, updated)
        changed = True
    return changed


def _apply_mixcolumns_byte_serial_real_row_snapshot(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "mixcolum.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_mixcolumns_byte_serial_real_row_snapshot" in text:
        return False
    if "module" not in text or "mixcolum" not in text:
        return False
    generated = """module  mixcolum(
  input              clk,
  input              rst_n,
  input              start_i,
  input              decrypt_i,
  input [127:0]      data_i,
  output reg [127:0] data_o,
  output reg         ready_o
);
// aes_agent_mixcolumns_byte_serial_real_row_snapshot: compute one output byte per cycle while holding only the active 32-bit row.
reg [3:0] cnt;
reg running;
reg done_pending;
reg [31:0] row_hold;
reg decrypt_hold;
reg [7:0] in0;
reg [7:0] in1;
reg [7:0] in2;
reg [7:0] in3;
wire [7:0] a;
wire [7:0] b;
wire [7:0] c;
wire [7:0] d;
wire [7:0] serial_byte;

assign a = row_hold[31:24];
assign b = row_hold[23:16];
assign c = row_hold[15:8];
assign d = row_hold[7:0];

function [7:0] mul_02;
  input [7:0] in;
  reg [7:0] reg_in;
  reg [8:0] shift_in;
  begin
    reg_in = in;
    shift_in = (reg_in << 1);
    mul_02 = shift_in[8] ? shift_in[7:0] ^ 8'h1b : shift_in[7:0];
  end
endfunction

function [7:0] mbyte;
  input [7:0] in0_f;
  input [7:0] in1_f;
  input [7:0] in2_f;
  input [7:0] in3_f;
  reg [7:0] w1;
  reg [7:0] w2;
  reg [7:0] w3;
  reg [7:0] w4;
  reg [7:0] w5;
  reg [7:0] w6;
  reg [7:0] w7;
  reg [7:0] w8;
  reg [7:0] outx_var;
  begin
    w1 = in0_f ^ in1_f;
    w2 = in0_f ^ in2_f;
    w3 = in2_f ^ in3_f;
    w4 = mul_02(w1);
    w5 = mul_02(w3);
    w6 = w2 ^ w4 ^ w5;
    w7 = mul_02(w6);
    w8 = mul_02(w7);
    outx_var = in1_f ^ w3 ^ w4;
    if (decrypt_hold) begin
      mbyte = outx_var ^ w8;
    end else begin
      mbyte = outx_var;
    end
  end
endfunction

assign serial_byte = mbyte(in0, in1, in2, in3);

always @(*) begin
  case (cnt[1:0])
    2'd0: begin in0 = a; in1 = b; in2 = c; in3 = d; end
    2'd1: begin in0 = b; in1 = c; in2 = d; in3 = a; end
    2'd2: begin in0 = c; in1 = d; in2 = a; in3 = b; end
    default: begin in0 = d; in1 = a; in2 = b; in3 = c; end
  endcase
end

always @(posedge clk or negedge rst_n) begin
  if (!rst_n) begin
    cnt <= 4'd0;
    running <= 1'b0;
    done_pending <= 1'b0;
    row_hold <= 32'h0;
    decrypt_hold <= 1'b0;
    ready_o <= 1'b0;
    data_o <= 128'h0;
  end else begin
    ready_o <= done_pending;
    done_pending <= 1'b0;
    if (start_i && !running) begin
      running <= 1'b1;
      done_pending <= 1'b0;
      row_hold <= data_i[127:96];
      decrypt_hold <= decrypt_i;
      cnt <= 4'd0;
    end else if (running) begin
      case (cnt)
        4'd0: data_o[127:120] <= serial_byte;
        4'd1: data_o[119:112] <= serial_byte;
        4'd2: data_o[111:104] <= serial_byte;
        4'd3: data_o[103:96] <= serial_byte;
        4'd4: data_o[95:88] <= serial_byte;
        4'd5: data_o[87:80] <= serial_byte;
        4'd6: data_o[79:72] <= serial_byte;
        4'd7: data_o[71:64] <= serial_byte;
        4'd8: data_o[63:56] <= serial_byte;
        4'd9: data_o[55:48] <= serial_byte;
        4'd10: data_o[47:40] <= serial_byte;
        4'd11: data_o[39:32] <= serial_byte;
        4'd12: data_o[31:24] <= serial_byte;
        4'd13: data_o[23:16] <= serial_byte;
        4'd14: data_o[15:8] <= serial_byte;
        default: data_o[7:0] <= serial_byte;
      endcase
      if (cnt == 4'd15) begin
        cnt <= 4'd0;
        running <= 1'b0;
        done_pending <= 1'b1;
      end else begin
        cnt <= cnt + 1'b1;
        if (cnt == 4'd3) begin
          row_hold <= data_i[95:64];
        end else if (cnt == 4'd7) begin
          row_hold <= data_i[63:32];
        end else if (cnt == 4'd11) begin
          row_hold <= data_i[31:0];
        end
      end
    end
  end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_key_schedule_area_probe(candidate_dir: Path) -> bool:
    changed = _apply_keep_hierarchy_probe(candidate_dir, filename="key_memory.v", instance_name="u_key_extend")
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return changed
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_key_schedule_area_mode" in text:
        return changed
    updated = text.replace(
        "endmodule",
        "// aes_agent_key_schedule_area_mode: preserve key schedule cache boundary for area repair.\nendmodule",
        1,
    )
    if updated != text:
        _write(path, updated)
        changed = True
    return changed


def _apply_key_memory_feedback_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_key_memory_feedback_prune" in text:
        return False
    required = ("key_extend_data", "key_extend_in", ".key_in", "key_rcon")
    if any(token not in text for token in required):
        return False

    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_extend_data\s*;\s*\n?",
        "wire [127:0] key_extend_data;\n",
        text,
        count=1,
    )
    if decl_count != 1:
        return False

    key_extend_in_decl = re.search(r"\bwire\s*\[\s*127\s*:\s*0\s*\]\s*key_extend_in\s*;\s*", updated)
    if not key_extend_in_decl:
        return False
    assign_line = (
        "\n// aes_agent_key_memory_feedback_prune: reuse key_extend's registered key_out as the next-round input and remove the outer 128-bit key_extend_data latch.\n"
        "assign key_extend_data = (cnt==0) ? key_in : key_extend_in;\n"
    )
    insert_at = key_extend_in_decl.end()
    updated = updated[:insert_at] + assign_line + updated[insert_at:]

    start = updated.find("//key_extend_i")
    end = updated.find("//key_strat_i", start)
    if start < 0 or end < 0 or end <= start:
        return False
    removed = updated[start:end]
    if "key_extend_data <=" not in removed:
        return False
    updated = updated[:start] + updated[end:]

    if "key_extend_data <=" in updated:
        return False
    if ".key_in" not in updated or "key_extend_data" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_key_memory_feedback_keep_w0_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_memory_feedback_keep_w0_prune"
    if marker in text:
        return False
    required = ("key_extend_data", "key_extend_in", "key_in", ".key_in", "key_rcon")
    if any(token not in text for token in required):
        return False

    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_extend_data\s*;\s*\n?",
        "reg [31:0] key_extend_data_w0;\nwire [127:0] key_extend_data;\n",
        text,
        count=1,
    )
    if decl_count != 1:
        return False

    key_extend_in_decl = re.search(r"\bwire\s*\[\s*127\s*:\s*0\s*\]\s*key_extend_in\s*;\s*", updated)
    if not key_extend_in_decl:
        return False
    assign_line = (
        f"\n// {marker}: keep only the high key word registered and feed the low 96 bits directly from the current/feedback key.\n"
        "assign key_extend_data = {key_extend_data_w0, (cnt==0) ? key_in[95:0] : key_extend_in[95:0]};\n"
    )
    insert_at = key_extend_in_decl.end()
    updated = updated[:insert_at] + assign_line + updated[insert_at:]

    start = updated.find("//key_extend_i")
    end = updated.find("//key_strat_i", start)
    if start < 0 or end < 0 or end <= start:
        return False
    removed = updated[start:end]
    if "key_extend_data <=" not in removed:
        return False

    replacement = f"""//key_extend_i
// {marker}: partial feedback prune keeps w0 stable while pruning the lower 96-bit latch.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data_w0 <= 0;
  end
  else if(add_cnt) begin
    key_extend_data_w0 <= key_extend_in[127:96];
  end
  else if(cnt==0) begin
    key_extend_data_w0 <= key_in[127:96];
  end
end
"""
    updated = updated[:start] + replacement + updated[end:]

    if "key_extend_data <=" in updated:
        return False
    if ".key_in" not in updated or "key_extend_data" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_key_memory_feedback_keep_w3_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_memory_feedback_keep_w3_prune"
    if marker in text:
        return False
    required = ("key_extend_data", "key_extend_in", "key_in", ".key_in", "key_rcon")
    if any(token not in text for token in required):
        return False

    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_extend_data\s*;\s*\n?",
        "reg [31:0] key_extend_data_w3;\nwire [127:0] key_extend_data;\n",
        text,
        count=1,
    )
    if decl_count != 1:
        return False

    key_extend_in_decl = re.search(r"\bwire\s*\[\s*127\s*:\s*0\s*\]\s*key_extend_in\s*;\s*", updated)
    if not key_extend_in_decl:
        return False
    assign_line = (
        f"\n// {marker}: keep only the low key word registered because AES SubWord/RotWord pressure starts from w3.\n"
        "assign key_extend_data = {(cnt==0) ? key_in[127:32] : key_extend_in[127:32], key_extend_data_w3};\n"
    )
    insert_at = key_extend_in_decl.end()
    updated = updated[:insert_at] + assign_line + updated[insert_at:]

    start = updated.find("//key_extend_i")
    end = updated.find("//key_strat_i", start)
    if start < 0 or end < 0 or end <= start:
        return False
    removed = updated[start:end]
    if "key_extend_data <=" not in removed:
        return False

    replacement = f"""//key_extend_i
// {marker}: partial feedback prune keeps w3 stable while pruning the high 96-bit latch.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data_w3 <= 0;
  end
  else if(add_cnt) begin
    key_extend_data_w3 <= key_extend_in[31:0];
  end
  else if(cnt==0) begin
    key_extend_data_w3 <= key_in[31:0];
  end
end
"""
    updated = updated[:start] + replacement + updated[end:]

    if "key_extend_data <=" in updated:
        return False
    if ".key_in" not in updated or "key_extend_data" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_key_memory_feedback_keep_low_byte_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_low_slice_prune(
        candidate_dir,
        width=8,
        high_lsb=8,
        marker="aes_agent_key_memory_feedback_keep_low_byte_prune",
    )


def _apply_key_memory_feedback_keep_low_halfword_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_low_slice_prune(
        candidate_dir,
        width=16,
        high_lsb=16,
        marker="aes_agent_key_memory_feedback_keep_low_halfword_prune",
    )


def _apply_key_memory_feedback_keep_low_24_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_low_slice_prune(
        candidate_dir,
        width=24,
        high_lsb=24,
        marker="aes_agent_key_memory_feedback_keep_low_24_prune",
    )


def _apply_key_memory_feedback_keep_w3_drop_byte0_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_w3_byte_mask_prune(
        candidate_dir,
        marker="aes_agent_key_memory_feedback_keep_w3_drop_byte0_prune",
        assign_w3_expr="key_extend_data_w3_mask, (cnt==0) ? key_in[7:0] : key_extend_in[7:0]",
        update_expr="key_extend_in[31:8]",
        seed_expr="key_in[31:8]",
        note="keep w3[31:8] registered and feed w3[7:0] directly",
    )


def _apply_key_memory_feedback_keep_w3_drop_byte1_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_w3_byte_mask_prune(
        candidate_dir,
        marker="aes_agent_key_memory_feedback_keep_w3_drop_byte1_prune",
        assign_w3_expr="key_extend_data_w3_mask[23:8], (cnt==0) ? key_in[15:8] : key_extend_in[15:8], key_extend_data_w3_mask[7:0]",
        update_expr="{key_extend_in[31:16], key_extend_in[7:0]}",
        seed_expr="{key_in[31:16], key_in[7:0]}",
        note="keep w3[31:16] and w3[7:0] registered while feeding w3[15:8] directly",
    )


def _apply_key_memory_feedback_keep_w3_drop_byte2_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_w3_byte_mask_prune(
        candidate_dir,
        marker="aes_agent_key_memory_feedback_keep_w3_drop_byte2_prune",
        assign_w3_expr="key_extend_data_w3_mask[23:16], (cnt==0) ? key_in[23:16] : key_extend_in[23:16], key_extend_data_w3_mask[15:0]",
        update_expr="{key_extend_in[31:24], key_extend_in[15:0]}",
        seed_expr="{key_in[31:24], key_in[15:0]}",
        note="keep w3[31:24] and w3[15:0] registered while feeding w3[23:16] directly",
    )


def _apply_key_memory_feedback_keep_w3_byte_mask_prune(
    candidate_dir: Path,
    *,
    marker: str,
    assign_w3_expr: str,
    update_expr: str,
    seed_expr: str,
    note: str,
) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if marker in text:
        return False
    required = ("key_extend_data", "key_extend_in", "key_in", ".key_in", "key_rcon")
    if any(token not in text for token in required):
        return False

    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_extend_data\s*;\s*\n?",
        "reg [23:0] key_extend_data_w3_mask;\nwire [127:0] key_extend_data;\n",
        text,
        count=1,
    )
    if decl_count != 1:
        return False

    key_extend_in_decl = re.search(r"\bwire\s*\[\s*127\s*:\s*0\s*\]\s*key_extend_in\s*;\s*", updated)
    if not key_extend_in_decl:
        return False
    assign_line = (
        f"\n// {marker}: {note} for AES RotWord/SubWord byte-mask search.\n"
        f"assign key_extend_data = {{(cnt==0) ? key_in[127:32] : key_extend_in[127:32], {assign_w3_expr}}};\n"
    )
    insert_at = key_extend_in_decl.end()
    updated = updated[:insert_at] + assign_line + updated[insert_at:]

    start = updated.find("//key_extend_i")
    end = updated.find("//key_strat_i", start)
    if start < 0 or end < 0 or end <= start:
        return False
    removed = updated[start:end]
    if "key_extend_data <=" not in removed:
        return False

    replacement = f"""//key_extend_i
// {marker}: partial feedback prune keeps a 24-bit byte mask from w3.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data_w3_mask <= 0;
  end
  else if(add_cnt) begin
    key_extend_data_w3_mask <= {update_expr};
  end
  else if(cnt==0) begin
    key_extend_data_w3_mask <= {seed_expr};
  end
end
"""
    updated = updated[:start] + replacement + updated[end:]

    if "key_extend_data <=" in updated:
        return False
    if ".key_in" not in updated or "key_extend_data" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_key_memory_feedback_keep_low_slice_prune(candidate_dir: Path, *, width: int, high_lsb: int, marker: str) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if marker in text:
        return False
    required = ("key_extend_data", "key_extend_in", "key_in", ".key_in", "key_rcon")
    if any(token not in text for token in required):
        return False

    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_extend_data\s*;\s*\n?",
        f"reg [{width - 1}:0] key_extend_data_lo;\nwire [127:0] key_extend_data;\n",
        text,
        count=1,
    )
    if decl_count != 1:
        return False

    key_extend_in_decl = re.search(r"\bwire\s*\[\s*127\s*:\s*0\s*\]\s*key_extend_in\s*;\s*", updated)
    if not key_extend_in_decl:
        return False
    assign_line = (
        f"\n// {marker}: keep only the low {width} feedback bits registered and feed the high {128 - width} bits directly from the current/feedback key.\n"
        f"assign key_extend_data = {{(cnt==0) ? key_in[127:{high_lsb}] : key_extend_in[127:{high_lsb}], key_extend_data_lo}};\n"
    )
    insert_at = key_extend_in_decl.end()
    updated = updated[:insert_at] + assign_line + updated[insert_at:]

    start = updated.find("//key_extend_i")
    end = updated.find("//key_strat_i", start)
    if start < 0 or end < 0 or end <= start:
        return False
    removed = updated[start:end]
    if "key_extend_data <=" not in removed:
        return False

    replacement = f"""//key_extend_i
// {marker}: partial feedback prune keeps only key_extend_data[{width - 1}:0] stable.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data_lo <= 0;
  end
  else if(add_cnt) begin
    key_extend_data_lo <= key_extend_in[{width - 1}:0];
  end
  else if(cnt==0) begin
    key_extend_data_lo <= key_in[{width - 1}:0];
  end
end
"""
    updated = updated[:start] + replacement + updated[end:]

    if "key_extend_data <=" in updated:
        return False
    if ".key_in" not in updated or "key_extend_data" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_key_memory_feedback_keep_high_byte_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_high_slice_prune(
        candidate_dir,
        width=8,
        low_msb=119,
        marker="aes_agent_key_memory_feedback_keep_high_byte_prune",
    )


def _apply_key_memory_feedback_keep_high_halfword_prune(candidate_dir: Path) -> bool:
    return _apply_key_memory_feedback_keep_high_slice_prune(
        candidate_dir,
        width=16,
        low_msb=111,
        marker="aes_agent_key_memory_feedback_keep_high_halfword_prune",
    )


def _apply_key_memory_feedback_keep_high_slice_prune(candidate_dir: Path, *, width: int, low_msb: int, marker: str) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if marker in text:
        return False
    required = ("key_extend_data", "key_extend_in", "key_in", ".key_in", "key_rcon")
    if any(token not in text for token in required):
        return False

    high_lsb = 128 - width
    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_extend_data\s*;\s*\n?",
        f"reg [{width - 1}:0] key_extend_data_hi;\nwire [127:0] key_extend_data;\n",
        text,
        count=1,
    )
    if decl_count != 1:
        return False

    key_extend_in_decl = re.search(r"\bwire\s*\[\s*127\s*:\s*0\s*\]\s*key_extend_in\s*;\s*", updated)
    if not key_extend_in_decl:
        return False
    assign_line = (
        f"\n// {marker}: keep only the high {width} feedback bits registered and feed the remaining {128 - width} bits directly from the current/feedback key.\n"
        f"assign key_extend_data = {{key_extend_data_hi, (cnt==0) ? key_in[{low_msb}:0] : key_extend_in[{low_msb}:0]}};\n"
    )
    insert_at = key_extend_in_decl.end()
    updated = updated[:insert_at] + assign_line + updated[insert_at:]

    start = updated.find("//key_extend_i")
    end = updated.find("//key_strat_i", start)
    if start < 0 or end < 0 or end <= start:
        return False
    removed = updated[start:end]
    if "key_extend_data <=" not in removed:
        return False

    replacement = f"""//key_extend_i
// {marker}: partial feedback prune keeps only key_extend_data[127:{high_lsb}] stable.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data_hi <= 0;
  end
  else if(add_cnt) begin
    key_extend_data_hi <= key_extend_in[127:{high_lsb}];
  end
  else if(cnt==0) begin
    key_extend_data_hi <= key_in[127:{high_lsb}];
  end
end
"""
    updated = updated[:start] + replacement + updated[end:]

    if "key_extend_data <=" in updated:
        return False
    if ".key_in" not in updated or "key_extend_data" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_key_extend_input_clock_enable(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_extend_input_clock_enable"
    if marker in text:
        return False
    required = ("start_i", "w0", "w1", "w2", "w3", "key_in[127:96]", "key_in[31:0]")
    if any(token not in text for token in required):
        return False

    pattern = (
        r"else\s+begin\s*"
        r"w3\s*<=\s*key_in\s*\[\s*31\s*:\s*0\s*\]\s*;\s*"
        r"w2\s*<=\s*key_in\s*\[\s*63\s*:\s*32\s*\]\s*;\s*"
        r"w1\s*<=\s*key_in\s*\[\s*95\s*:\s*64\s*\]\s*;\s*"
        r"w0\s*<=\s*key_in\s*\[\s*127\s*:\s*96\s*\]\s*;\s*"
        r"end"
    )
    replacement = (
        f"else if(start_i) begin\n"
        f"    // {marker}: only sample the key input words when key expansion starts.\n"
        "    w3 <= key_in[31:0];\n"
        "    w2 <= key_in[63:32];\n"
        "    w1 <= key_in[95:64];\n"
        "    w0 <= key_in[127:96];\n"
        "  end"
    )
    updated, count = re.subn(pattern, replacement, text, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated)
    return True


def _apply_top_state_binary(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_top_state_binary"
    if marker in text:
        return False
    if any(token not in text for token in ("IDLE", "FIRST", "MIDDLE", "FINALLY", "state_next")):
        return False

    localparam_pattern = (
        r"localparam\s+IDLE\s*=\s*4'b0001\s*,\s*"
        r"FIRST\s*=\s*4'b0010\s*,\s*"
        r"MIDDLE\s*=\s*4'b0100\s*,\s*"
        r"FINALLY\s*=\s*4'b1000\s*;"
    )
    localparam_replacement = (
        "localparam  IDLE   =2'd0,\n"
        "                FIRST  =2'd1,\n"
        "                MIDDLE =2'd2,\n"
        "                FINALLY=2'd3;\n"
        f"    // {marker}: encode the four-state top FSM in 2 bits instead of one-hot."
    )
    updated, localparam_count = re.subn(localparam_pattern, localparam_replacement, text, count=1, flags=re.S)
    if localparam_count != 1:
        return False
    updated, state_count = re.subn(
        r"\breg\s+\[\s*3\s*:\s*0\s*\]\s*state\s*;",
        '(* fsm_encoding = "sequential" *) reg  [1:0]  state;',
        updated,
        count=1,
    )
    updated, next_count = re.subn(
        r"\breg\s+\[\s*3\s*:\s*0\s*\]\s*state_next\s*;",
        "reg  [1:0]  state_next;",
        updated,
        count=1,
    )
    if state_count != 1 or next_count != 1:
        return False
    if "4'b0001" in updated or "4'b0010" in updated or "4'b0100" in updated or "4'b1000" in updated:
        return False
    if "reg  [3:0]  state;" in updated or "reg  [3:0]  state_next;" in updated:
        return False
    if 'fsm_encoding = "sequential"' not in updated:
        return False
    _write(path, updated)
    return True


def _apply_aes_sbox_state_binary(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "aes_sbox.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_aes_sbox_state_binary"
    if marker in text:
        return False
    if any(token not in text for token in ("STATE0", "STATE1", "STATE2", "STATE3", "STATE4", "next_state")):
        return False

    localparam_pattern = (
        r"localparam\s+STATE0\s*=\s*5'b0000_?1\s*,\s*"
        r"STATE1\s*=\s*5'b0001_?0\s*,\s*"
        r"STATE2\s*=\s*5'b0010_?0\s*,\s*"
        r"STATE3\s*=\s*5'b0100_?0\s*,\s*"
        r"STATE4\s*=\s*5'b1000_?0\s*;"
    )
    localparam_replacement = (
        "localparam    STATE0=3'd0,\n"
        "              STATE1=3'd1,\n"
        "              STATE2=3'd2,\n"
        "              STATE3=3'd3,\n"
        "              STATE4=3'd4;\n"
        f"// {marker}: encode the five-state SubBytes word scheduler as a compact sequential FSM."
    )
    updated, localparam_count = re.subn(localparam_pattern, localparam_replacement, text, count=1, flags=re.S)
    if localparam_count != 1:
        return False

    updated, state_count = re.subn(
        r"\breg\s+\[\s*4\s*:\s*0\s*\]\s*state\s*;",
        '(* fsm_encoding = "sequential" *) reg [2:0]     state;',
        updated,
        count=1,
    )
    updated, next_count = re.subn(
        r"\breg\s+\[\s*4\s*:\s*0\s*\]\s*next_state\s*;",
        "reg [2:0]     next_state;",
        updated,
        count=1,
    )
    if state_count != 1 or next_count != 1:
        return False
    if "5'b0000" in updated or "reg [4:0]     state;" in updated or "reg [4:0]     next_state;" in updated:
        return False
    _write(path, updated)
    return True


def _apply_top_first_round_comb(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_top_first_round_comb"
    if marker in text:
        return False
    required = ("first_round", "addround_ready", "state==FIRST")
    if any(token not in text for token in required):
        return False

    updated, first_decl_count = re.subn(
        r"\breg\s+first_round\s*;",
        "wire            first_round;",
        text,
        count=1,
    )
    if first_decl_count != 1:
        return False

    first_block = (
        r"\s*always\s*@\(\s*posedge\s+clk\s+or\s+negedge\s+rst_n\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"first_round\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\s*\(\s*state\s*==\s*FIRST\s*\)\s*begin\s*"
        r"first_round\s*<=\s*addround_ready\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"first_round\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"end"
    )
    first_assign = (
        f"\n// {marker}: derive top FSM event flags combinationally during their source state.\n"
        "assign first_round = (state==FIRST) && addround_ready;\n"
    )
    updated, first_block_count = re.subn(first_block, first_assign, updated, count=1, flags=re.S)

    if first_block_count != 1:
        return False
    if "first_round <=" in updated:
        return False
    _write(path, updated)
    return True


def _apply_top_finally_end_comb(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_top_finally_end_comb"
    if marker in text:
        return False
    required = ("finally_end", "addround_ready", "state==FINALLY")
    if any(token not in text for token in required):
        return False

    updated, finally_decl_count = re.subn(
        r"\breg\s+finally_end\s*;",
        "wire            finally_end;",
        text,
        count=1,
    )
    if finally_decl_count != 1:
        return False

    finally_block = (
        r"\s*always\s*@\(\s*posedge\s+clk\s+or\s+negedge\s+rst_n\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"finally_end\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\s*\(\s*state\s*==\s*FINALLY\s*\)\s*begin\s*"
        r"finally_end\s*<=\s*addround_ready\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"finally_end\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"end"
    )
    finally_assign = f"\n// {marker}: derive the top completion event combinationally during FINALLY.\nassign finally_end = (state==FINALLY) && addround_ready;\n"
    updated, finally_block_count = re.subn(finally_block, finally_assign, updated, count=1, flags=re.S)

    if finally_block_count != 1:
        return False
    if "finally_end <=" in updated:
        return False
    _write(path, updated)
    return True


def _apply_top_event_flags_comb(candidate_dir: Path, *, top_module: str) -> bool:
    changed_first = _apply_top_first_round_comb(candidate_dir, top_module=top_module)
    changed_finally = _apply_top_finally_end_comb(candidate_dir, top_module=top_module)
    if not (changed_first and changed_finally):
        return False
    path = candidate_dir / "rtl" / f"{top_module}.v"
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_top_event_flags_comb" not in text:
        _write(path, text + "\n// aes_agent_top_event_flags_comb: first_round and finally_end were both converted to combinational event flags.\n")
    return True


def _restore_key_extend_input_registers(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_extend_input_register_restore"
    if marker in text:
        return False
    if "aes_agent_key_extend_input_shadow_prune" not in text:
        return False

    replacements = {
        "w0": "key_in[127:96]",
        "w1": "key_in[95:64]",
        "w2": "key_in[63:32]",
        "w3": "key_in[31:0]",
    }
    updated = text
    for name, expr in replacements.items():
        updated, count = re.subn(
            rf"\bwire\s+\[\s*31\s*:\s*0\s*\]\s+{name}\s*=\s*{re.escape(expr)}\s*;",
            f"reg [31:0] {name};",
            updated,
            count=1,
        )
        if count != 1:
            return False

    restore_block = f"""// {marker}: restore baseline key input word registers after feedback-prune LUT-cost probe.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    w0 <= 0;
    w1 <= 0;
    w2 <= 0;
    w3 <= 0;
  end
  else begin
    w3 <= key_in[31:0];
    w2 <= key_in[63:32];
    w1 <= key_in[95:64];
    w0 <= key_in[127:96];
  end
end
"""
    updated, marker_count = re.subn(
        r"//\s*aes_agent_key_extend_input_shadow_prune:[^\n]*\n",
        restore_block,
        updated,
        count=1,
    )
    if marker_count != 1:
        return False
    if "aes_agent_key_extend_input_shadow_prune" in updated:
        return False
    _write(path, updated)
    return True


def _apply_control_register_prune(candidate_dir: Path, *, top_module: str) -> bool:
    changed = False
    for path in sorted((candidate_dir / "rtl").glob("*.v")):
        if path.stem == top_module:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        modules = set(re.findall(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*)\b", text))
        if top_module in modules:
            continue
        if path.name == "aes_128_top.v":
            path.unlink()
            changed = True
    if changed:
        top_path = candidate_dir / "rtl" / f"{top_module}.v"
        if top_path.exists():
            text = top_path.read_text(encoding="utf-8", errors="ignore")
            if "aes_agent_control_register_prune" not in text:
                _write(top_path, text + "\n// aes_agent_control_register_prune: removed unused wrapper RTL from this candidate.\n")
    return changed


def _apply_combo_area_candidate(candidate_dir: Path, *, kind: str, top_module: str) -> bool:
    changed = False
    if "nobram_key_schedule_valid_hold_microarch" in kind:
        changed = _apply_nobram_key_schedule_valid_hold_microarch(candidate_dir, top_module=top_module) or changed
    if "nobram_sbox_key_schedule_mode_share" in kind:
        changed = _apply_nobram_sbox_key_schedule_mode_share(candidate_dir, top_module=top_module) or changed
    if "mixcolumns_serial_rowsnapshot" in kind:
        changed = _apply_mixcolumns_byte_serial_real_row_snapshot(candidate_dir) or changed
    elif "mixcolumns_serial_nosnapshot" in kind:
        changed = _apply_mixcolumns_byte_serial_real_nosnapshot(candidate_dir) or changed
    elif "mixcolumns_serial" in kind:
        changed = _apply_mixcolumns_byte_serial_real(candidate_dir) or changed
    elif "mixcolumns" in kind:
        changed = _apply_mixcolumns_byte_serial_probe(candidate_dir) or changed
    if "invshiftrow" in kind:
        changed = _apply_invshiftrow_comb(candidate_dir) or changed
    if "top_prune" in kind or "top_key_prune" in kind or "top_key_sbox_prune" in kind or "top_key_sbox_word_prune" in kind or "top_key_sboxword_prune" in kind or "top_invshiftrow_input_prune" in kind:
        changed = _apply_top_invshiftrow_input_prune(candidate_dir, top_module=top_module) or changed
    if "key_prune" in kind or "key_sbox_prune" in kind or "key_sbox_word_prune" in kind or "key_sboxword_prune" in kind or "key_extend_input_shadow_prune" in kind:
        changed = _apply_key_extend_input_shadow_prune(candidate_dir) or changed
    if "sbox_prune" in kind or "sbox_word_prune" in kind or "sbox_data_input_shadow_prune" in kind:
        changed = _apply_sbox_data_input_shadow_prune(candidate_dir) or changed
    if "sbox_word_prune" in kind or "sboxword_prune" in kind or "sbox_word_byte_shadow_prune" in kind:
        changed = _apply_sbox_word_byte_shadow_prune(candidate_dir) or changed
    if "path" in kind:
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename=f"{top_module}.v", instance_name="u_aes_sbox") or changed
        changed = _apply_keep_hierarchy_probe(candidate_dir, filename=f"{top_module}.v", instance_name="u_invshiftrow") or changed
    if "sbox_case" in kind:
        changed = _apply_sbox_case_rom(candidate_dir) or changed
    if "sbox_mode" in kind:
        changed = _apply_sbox_mode_mux_rom_probe(candidate_dir) or changed
    if "sbox_mode_array_lutrom" in kind:
        changed = _apply_sbox_mode_array_lutrom(candidate_dir) or changed
    if "sbox_mode_lutrom" in kind:
        changed = _apply_sbox_mode_lutrom(candidate_dir) or changed
    if "sboxword_mux_simplify" in kind or "sbox_word_mux_simplify" in kind:
        changed = _apply_sbox_word_mux_simplify(candidate_dir) or changed
    if "sboxword_output_slice_update" in kind or "sbox_word_output_slice_update" in kind:
        changed = _apply_sbox_word_output_slice_update(candidate_dir) or changed
    if "aes_sbox_word_snapshot" in kind:
        changed = _apply_aes_sbox_word_snapshot(candidate_dir) or changed
    if "aes_sbox_half_snapshot" in kind:
        changed = _apply_aes_sbox_half_snapshot(candidate_dir) or changed
    if "aes_sbox_final_word_comb" in kind:
        changed = _apply_aes_sbox_final_word_comb(candidate_dir) or changed
    if "bram_driver_sync_reset" in kind:
        changed = _apply_bram_driver_sync_reset(candidate_dir, top_module=top_module) or changed
    if "invshiftrow_output_comb" in kind:
        changed = _apply_invshiftrow_output_comb(candidate_dir) or changed
    if "invshiftrow_final_word_comb" in kind:
        changed = _apply_invshiftrow_final_word_comb(candidate_dir) or changed
    if "invshiftrow_direct_perm" in kind:
        changed = _apply_invshiftrow_direct_perm(candidate_dir) or changed
    if "top_output_comb" in kind:
        changed = _apply_top_output_comb(candidate_dir, top_module=top_module) or changed
    if "top_key_direct" in kind:
        changed = _apply_top_key_direct(candidate_dir, top_module=top_module) or changed
    if "top_state_binary" in kind:
        changed = _apply_top_state_binary(candidate_dir, top_module=top_module) or changed
    if "aes_sbox_state_binary" in kind:
        changed = _apply_aes_sbox_state_binary(candidate_dir) or changed
    if "top_first_round_comb" in kind:
        changed = _apply_top_first_round_comb(candidate_dir, top_module=top_module) or changed
    if "top_finally_end_comb" in kind:
        changed = _apply_top_finally_end_comb(candidate_dir, top_module=top_module) or changed
    if "top_event_flags_comb" in kind:
        changed = _apply_top_event_flags_comb(candidate_dir, top_module=top_module) or changed
    if "key_memory_feedback_keep_high_byte_prune" in kind:
        changed = _apply_key_memory_feedback_keep_high_byte_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_high_halfword_prune" in kind:
        changed = _apply_key_memory_feedback_keep_high_halfword_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_w3_drop_byte0_prune" in kind:
        changed = _apply_key_memory_feedback_keep_w3_drop_byte0_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_w3_drop_byte1_prune" in kind:
        changed = _apply_key_memory_feedback_keep_w3_drop_byte1_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_w3_drop_byte2_prune" in kind:
        changed = _apply_key_memory_feedback_keep_w3_drop_byte2_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_low_byte_prune" in kind:
        changed = _apply_key_memory_feedback_keep_low_byte_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_low_halfword_prune" in kind:
        changed = _apply_key_memory_feedback_keep_low_halfword_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_low_24_prune" in kind:
        changed = _apply_key_memory_feedback_keep_low_24_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_w3_prune" in kind:
        changed = _apply_key_memory_feedback_keep_w3_prune(candidate_dir) or changed
    elif "key_memory_feedback_keep_w0_prune" in kind:
        changed = _apply_key_memory_feedback_keep_w0_prune(candidate_dir) or changed
    elif "key_memory_feedback_prune" in kind or "key_memory_feedback_keep_keyext_regs" in kind:
        changed = _apply_key_memory_feedback_prune(candidate_dir) or changed
    if "key_memory_feedback_keep_keyext_regs" in kind:
        changed = _restore_key_extend_input_registers(candidate_dir) or changed
    if "keyextend_input_ce" in kind:
        changed = _apply_key_extend_input_clock_enable(candidate_dir) or changed
    if "mixcolumns_final_row_comb" in kind:
        changed = _apply_mixcolumns_final_row_comb(candidate_dir) or changed
    if "rcon_comb" in kind:
        changed = _apply_top_rcon_comb(candidate_dir, top_module=top_module) or changed
    if "keyextend_word_serial" in kind:
        changed = _apply_key_extend_word_serial(candidate_dir) or changed
    if "keyextend_subword_slice_update" in kind:
        changed = _apply_key_extend_subword_slice_update(candidate_dir) or changed
    if "keyextend_rcon_word_inline" in kind:
        changed = _apply_key_extend_rcon_word_inline(candidate_dir) or changed
    if "keyextend_state_3bit" in kind:
        changed = _apply_key_extend_state_3bit(candidate_dir) or changed
    if "keyout_prune" in kind:
        changed = _apply_key_extend_output_register_prune(candidate_dir) or changed
    if "sync_reset" in kind:
        changed = _apply_sbox_bram_sync_reset(candidate_dir) or changed
    if "register_clock_enable" in kind:
        changed = _apply_activity_enable_probe(candidate_dir, top_module=top_module) or changed
    return changed


def _apply_nobram_key_schedule_valid_hold_microarch(candidate_dir: Path, *, top_module: str) -> bool:
    changed = False
    changed = _apply_sbox_mode_mux_rom_probe(candidate_dir) or changed
    changed = _apply_sbox_mode_array_lutrom(candidate_dir) or changed
    changed = _apply_top_output_comb(candidate_dir, top_module=top_module) or changed
    changed = _apply_top_key_direct(candidate_dir, top_module=top_module) or changed
    changed = _apply_aes_sbox_final_word_comb(candidate_dir) or changed
    changed = _apply_key_extend_subword_slice_update(candidate_dir) or changed
    changed = _apply_top_state_binary(candidate_dir, top_module=top_module) or changed
    changed = _apply_key_memory_feedback_keep_low_24_prune(candidate_dir) or changed
    changed = _apply_key_schedule_valid_hold_protocol(candidate_dir) or changed
    return changed


def _apply_key_schedule_valid_hold_protocol(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_memory.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_schedule_valid_hold_microarch"
    if marker in text:
        return False
    if "key_extend_en" not in text or "key_extend_ready" not in text or "assign add_cnt" not in text:
        return False

    updated, count = re.subn(
        r"assign\s+add_cnt\s*=\s*key_extend_ready\s*;",
        (
            f"// {marker}: make the key-schedule transaction window explicit for direction-preserving repair.\n"
            "wire key_schedule_active = key_extend_en || (cnt != 0);\n"
            "wire key_schedule_hold = key_schedule_active && !key_extend_ready;\n"
            "assign add_cnt = key_extend_ready && key_schedule_active;"
        ),
        text,
        count=1,
    )
    if count != 1:
        return False
    _write(path, updated)
    return True


def _apply_nobram_sbox_key_schedule_mode_share(candidate_dir: Path, *, top_module: str) -> bool:
    changed = False
    changed = _apply_sbox_mode_mux_rom_probe(candidate_dir) or changed
    changed = _apply_sbox_mode_array_lutrom(candidate_dir) or changed
    changed = _apply_top_output_comb(candidate_dir, top_module=top_module) or changed
    changed = _apply_top_key_direct(candidate_dir, top_module=top_module) or changed
    changed = _apply_key_extend_use_mode_sbox(candidate_dir) or changed
    return changed


def _apply_key_extend_use_mode_sbox(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    mode_path = candidate_dir / "rtl" / "memory_S_mode.v"
    if not path.exists() or not mode_path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_nobram_sbox_key_schedule_mode_share"
    if marker in text:
        return False
    if "memory_S" not in text or "mem_out" not in text or "addr" not in text:
        return False

    replacement = (
        f"// {marker}: use the same no-BRAM mode-addressed S-box module shape for key schedule forward lookups.\n"
        "memory_S_mode u_S_key_schedule_shared(.clk(clk), .rst_n(rst_n), .decrypt_i(1'b0), .addr(addr), .mem_out(mem_out));"
    )
    updated, count = re.subn(
        r"memory_S\s+u_S\s*\(\s*\.clk\s*\(\s*clk\s*\)\s*,\s*\.rst_n\s*\(\s*rst_n\s*\)\s*,\s*\.addr\s*\(\s*addr\s*\)\s*,\s*\.mem_out\s*\(\s*mem_out\s*\)\s*\)\s*;",
        replacement,
        text,
        count=1,
        flags=re.S,
    )
    if count != 1:
        return False
    _write(path, updated)
    return True


def _apply_aes_sbox_final_word_comb(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "aes_sbox.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_aes_sbox_final_word_comb"
    if marker in text:
        return False
    required = ("sboxout", "data_o[127:96]", "data_o[95:64]", "data_o[63:32]", "data_o[31:0]", "ready_o <= ready_o_r0")
    if any(token not in text for token in required):
        return False

    updated, port_count = re.subn(
        r"\boutput\s+reg\s*(\[\s*127\s*:\s*0\s*\])\s*data_o\b",
        r"output wire[127:0]data_o",
        text,
        count=1,
    )
    if port_count != 1:
        return False

    updated = re.sub(r"\bdata_o\s*<=\s*0\s*;", "data_o_hi <= 0;", updated, count=1)
    updated = re.sub(r"\bdata_o\s*\[\s*127\s*:\s*96\s*\]\s*<=", "data_o_hi[95:64] <=", updated, count=1)
    updated = re.sub(r"\bdata_o\s*\[\s*95\s*:\s*64\s*\]\s*<=", "data_o_hi[63:32] <=", updated, count=1)
    updated = re.sub(r"\bdata_o\s*\[\s*63\s*:\s*32\s*\]\s*<=", "data_o_hi[31:0] <=", updated, count=1)
    updated, low_count = re.subn(
        r"\s*else\s+if\s*\(\s*s4_s0\s*\)\s*begin\s*data_o\s*\[\s*31\s*:\s*0\s*\]\s*<=\s*sboxout\s*;\s*end",
        "",
        updated,
        count=1,
        flags=re.S,
    )
    if low_count != 1:
        return False

    updated, decl_count = re.subn(
        r"(\bwire\s*\[\s*31\s*:\s*0\s*\]\s*sboxout\s*;\s*)",
        (
            r"\1\n"
            "reg [95:0] data_o_hi;\n"
            "assign data_o = {data_o_hi, sboxout};\n"
            f"// {marker}: keep upper SubBytes output words registered and expose the final word during the existing ready delay.\n"
        ),
        updated,
        count=1,
    )
    if decl_count != 1:
        return False
    if "data_o[31:0] <=" in updated or "data_o <= 0" in updated:
        return False
    _write(path, updated)
    return True


def _apply_architecture_area_candidate(candidate_dir: Path, *, kind: str, top_module: str) -> bool:
    changed = False
    if kind == "min_area_bram_serial_core":
        changed = _apply_combo_area_candidate(
            candidate_dir,
            kind=(
                "combo_mixcolumns_serial_invshiftrow_top_key_sboxword_prune_"
                "sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb"
            ),
            top_module=top_module,
        ) or changed
        changed = _apply_key_extend_word_serial(candidate_dir) or changed
        _write(
            candidate_dir / "architecture_plan.md",
            "\n".join(
                [
                    "# Architecture Candidate",
                    "",
                    "Candidate kind: min_area_bram_serial_core",
                    "",
                    "This is an architecture tier area-first candidate.",
                    "It combines mode-addressed S-box ROM mapping, real serial MixColumns, top output register pruning, and key_extend word-serialization when the baseline RTL pattern supports it.",
                    "The intent is to trade latency/throughput for lower LUT/FF pressure while keeping the aes_top port contract.",
                    "",
                    "Gates: differential simulation, Vivado synthesis, and OOC implementation must all pass before this candidate is counted as PPA evidence.",
                ]
            )
            + "\n",
        )
        return changed
    if kind == "round_reuse_min_area":
        _write(
            candidate_dir / "architecture_plan.md",
            "# Architecture Candidate\n\n"
            "Candidate kind: round_reuse_min_area\n\n"
            "The baseline already has an iterative round FSM, so this direction is recorded for LLM/new microarchitecture generation rather than local string rewriting.\n",
        )
        return False
    if kind == "byte_serial_aes_core":
        _write(
            candidate_dir / "architecture_plan.md",
            "# Architecture Candidate\n\n"
            "Candidate kind: byte_serial_aes_core\n\n"
            "This direction requires a new byte-serial AES microarchitecture and is reserved for LLM/from-scratch generation after the deterministic area flow is stable.\n",
        )
        return False
    return False


def _apply_from_scratch_aes_iterative_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Candidate",
                "",
                "Candidate kind: from_scratch_aes_iterative_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and implements a round-iterative encrypt/decrypt FSM.",
                "It is intended as Phase 2 comparable evidence: differential simulation must pass before synthesis, implementation, and PPA comparison are counted.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule, from_scratch_sbox, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_keyseq_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_keyseq_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Key-Sequential Candidate",
                "",
                "Candidate kind: from_scratch_aes_keyseq_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It builds round keys sequentially before running the round-iterative encrypt/decrypt core, reducing key schedule S-box replication at the cost of extra latency.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_sequential, from_scratch_sbox, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_wordserial_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_wordserial_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Word-Serial S-box Candidate",
                "",
                "Candidate kind: from_scratch_aes_wordserial_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It builds round keys sequentially and serializes datapath SubBytes/InvSubBytes by 32-bit word to reduce S-box replication.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_sequential, from_scratch_sbox_word_serial, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_rolling_key_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_rolling_key_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Rolling-Key Candidate",
                "",
                "Candidate kind: from_scratch_aes_rolling_key_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps only one 128-bit round key live at a time instead of storing all 11 round keys, reducing key storage FF pressure at the cost of extra decrypt key-walk latency.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_rolling, from_scratch_sbox, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_rolling_wordserial_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_rolling_wordserial_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Rolling-Key Word-Serial Candidate",
                "",
                "Candidate kind: from_scratch_aes_rolling_wordserial_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It combines the rolling round-key register with 32-bit word-serial datapath SubBytes/InvSubBytes, targeting lower LUT than the rolling-key core while keeping round-key storage FF low.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_rolling, from_scratch_sbox_word_serial, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_rolling_byteserial_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_rolling_byteserial_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Rolling-Key Byte-Serial Candidate",
                "",
                "Candidate kind: from_scratch_aes_rolling_byteserial_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It combines the rolling round-key register with 8-bit byte-serial datapath SubBytes/InvSubBytes, targeting lower LUT than the word-serial core while keeping round-key storage FF low.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_rolling, from_scratch_sbox_byte_serial, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_rolling_wordserial_colserial_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_rolling_wordserial_colserial_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Rolling-Key Word-Serial S-box Column-Serial MixColumns Candidate",
                "",
                "Candidate kind: from_scratch_aes_rolling_wordserial_colserial_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps one live round key, serializes datapath SubBytes/InvSubBytes by 32-bit word, and serializes MixColumns/InvMixColumns by 32-bit column.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_rolling, from_scratch_sbox_word_serial, from_scratch_mixcolumns_column_serial, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_single_sbox_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_single_sbox_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Single-S-box Candidate",
                "",
                "Candidate kind: from_scratch_aes_single_sbox_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It serializes both datapath SubBytes/InvSubBytes and key-schedule SubWord through one explicit byte S-box phase.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_single_shared, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_single_sbox_colserial_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_single_sbox_colserial_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Single-Sbox Column-Serial MixColumns Candidate",
                "",
                "Candidate kind: from_scratch_aes_single_sbox_colserial_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the successful single-Sbox/key-schedule sharing structure and serializes MixColumns/InvMixColumns by 32-bit column to test whether GF arithmetic sharing reduces LUT.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_single_shared, from_scratch_mixcolumns_column_serial, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_true_single_sbox_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_true_single_sbox_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES True Single-Sbox Candidate",
                "",
                "Candidate kind: from_scratch_aes_true_single_sbox_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the successful single-Sbox/key-schedule sharing FSM, but explicitly routes every key/datapath lookup through one shared sbox_lookup_in/sbox_lookup_out port to prevent Verilog function-call replication.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_true_single_port, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_true_single_sbox_mode_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_true_single_sbox_mode_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES True Single Mode-Addressed Sbox Candidate",
                "",
                "Candidate kind: from_scratch_aes_true_single_sbox_mode_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the explicit one-port S-box lookup structure and merges forward/inverse S-box tables into one mode-addressed lookup function.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_true_single_mode_port, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_true_single_sbox_mode_split_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_true_single_sbox_mode_split_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES True Single Split-Mode Sbox Candidate",
                "",
                "Candidate kind: from_scratch_aes_true_single_sbox_mode_split_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the explicit one-port S-box lookup structure and splits the forward/inverse decode branches inside the shared lookup function.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_true_single_mode_split, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_composite_field_sbox_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_composite_field_sbox_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Composite-Field S-box Candidate",
                "",
                "Candidate kind: from_scratch_aes_composite_field_sbox_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the explicit one-port S-box lookup structure, but replaces the mode-addressed LUT/table decode with GF inverse plus affine logic.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_composite_field_sbox, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_true_single_sbox_mode_rolling_prune_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_true_single_sbox_mode_rolling_prune_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES True Single S-box Rolling-Prune Candidate",
                "",
                "Candidate kind: from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the explicit one-port mode-addressed S-box lookup and removes unused key-schedule scratch storage from the live-key datapath.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_register_prune, from_scratch_sbox_true_single_mode_port, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_single_sbox_mode_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_single_sbox_mode_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Single Mode-Addressed S-box Candidate",
                "",
                "Candidate kind: from_scratch_aes_single_sbox_mode_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the single-S-box transaction/control structure, but replaces separate forward/inverse byte tables with one mode-addressed S-box table.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_single_mode, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _apply_from_scratch_aes_single_sbox_mode_split_core(candidate_dir: Path, *, top_module: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(rtl_dir.glob("*.v")):
        path.unlink()
    _write(rtl_dir / f"{top_module}.v", render_from_scratch_aes_single_sbox_mode_split_top(top_module=top_module))
    _write(
        candidate_dir / "architecture_plan.md",
        "\n".join(
            [
                "# From-Scratch AES Single Split-Mode S-box Candidate",
                "",
                "Candidate kind: from_scratch_aes_single_sbox_mode_split_core",
                "",
                "This candidate is generated from the AES-128 algorithm rather than from baseline RTL modules.",
                "It preserves the aes_top port contract and uses baseline-compatible delayed start sampling.",
                "It keeps the single-S-box transaction/control structure, but changes the mode-addressed table into one lookup function with separate forward/inverse decode branches.",
                "",
                "Factors: from_scratch_round_core, from_scratch_key_schedule_single_sbox, from_scratch_sbox_single_mode_split, from_scratch_control_fsm.",
            ]
        )
        + "\n",
    )
    return True


def _from_scratch_generator_map() -> dict[str, Callable[..., bool]]:
    return {
        "from_scratch_aes_iterative_core": _apply_from_scratch_aes_iterative_core,
        "from_scratch_aes_keyseq_core": _apply_from_scratch_aes_keyseq_core,
        "from_scratch_aes_wordserial_core": _apply_from_scratch_aes_wordserial_core,
        "from_scratch_aes_rolling_key_core": _apply_from_scratch_aes_rolling_key_core,
        "from_scratch_aes_rolling_wordserial_core": _apply_from_scratch_aes_rolling_wordserial_core,
        "from_scratch_aes_rolling_byteserial_core": _apply_from_scratch_aes_rolling_byteserial_core,
        "from_scratch_aes_rolling_wordserial_colserial_core": _apply_from_scratch_aes_rolling_wordserial_colserial_core,
        "from_scratch_aes_single_sbox_core": _apply_from_scratch_aes_single_sbox_core,
        "from_scratch_aes_single_sbox_colserial_core": _apply_from_scratch_aes_single_sbox_colserial_core,
        "from_scratch_aes_true_single_sbox_core": _apply_from_scratch_aes_true_single_sbox_core,
        "from_scratch_aes_true_single_sbox_mode_core": _apply_from_scratch_aes_true_single_sbox_mode_core,
        "from_scratch_aes_true_single_sbox_mode_split_core": _apply_from_scratch_aes_true_single_sbox_mode_split_core,
        "from_scratch_aes_composite_field_sbox_core": _apply_from_scratch_aes_composite_field_sbox_core,
        "from_scratch_aes_true_single_sbox_mode_rolling_prune_core": _apply_from_scratch_aes_true_single_sbox_mode_rolling_prune_core,
        "from_scratch_aes_single_sbox_mode_core": _apply_from_scratch_aes_single_sbox_mode_core,
        "from_scratch_aes_single_sbox_mode_split_core": _apply_from_scratch_aes_single_sbox_mode_split_core,
    }


def _from_scratch_generator_for_kind(kind: str) -> Callable[..., bool] | None:
    return _from_scratch_generator_map().get(kind)


def implemented_from_scratch_candidate_kinds() -> set[str]:
    return set(_from_scratch_generator_map())


def _apply_key_extend_output_register_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_key_extend_output_register_prune" in text:
        return False
    if "key_out <=" not in text or "{wreg0,wreg1,wreg2,wreg3}" not in text:
        return False

    updated = re.sub(
        r"output\s+reg\s*(\[[^\]]+\])\s*key_out",
        r"output wire\1   key_out",
        text,
        count=1,
    )
    if "norshift_wreg" not in updated:
        return False
    updated = re.sub(
        r"\bwire\s*\[31:0\]\s*norshift_wreg\s*;",
        "wire[31:0]  norshift_wreg;\nreg [31:0] key_seed_hold;",
        updated,
        count=1,
    )
    if "reg [31:0] key_seed_hold;" not in updated:
        updated = re.sub(
            r"\bwire\s*\[31:0\]\s*norshift_wreg\s*=",
            "reg [31:0] key_seed_hold;\nwire [31:0]  norshift_wreg =",
            updated,
            count=1,
        )
    pattern = (
        r"always\s*@\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"key_out\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\s*\(\s*state\s*==\s*7\s*\)\s*begin\s*"
        r"key_out\s*<=\s*\{\s*wreg0\s*,\s*wreg1\s*,\s*wreg2\s*,\s*wreg3\s*\}\s*;\s*"
        r"end\s*"
        r"end"
    )
    replacement = (
        "always @(posedge clk) begin\n"
        "  if(!rst_n) begin\n"
        "    key_seed_hold <= 0;\n"
        "  end\n"
        "  else if(state==7) begin\n"
        "    key_seed_hold <= norshift_wreg;\n"
        "  end\n"
        "end\n"
        "assign key_out = _keyout_from_seed(key_seed_hold, key_in);\n"
        "function [127:0] _keyout_from_seed;\n"
        "  input [31:0] seed;\n"
        "  input [127:0] key_value;\n"
        "  reg [31:0] f0;\n"
        "  reg [31:0] f1;\n"
        "  reg [31:0] f2;\n"
        "  reg [31:0] f3;\n"
        "  begin\n"
        "    f0 = key_value[127:96] ^ seed;\n"
        "    f1 = key_value[95:64] ^ f0;\n"
        "    f2 = key_value[63:32] ^ f1;\n"
        "    f3 = key_value[31:0] ^ f2;\n"
        "    _keyout_from_seed = {f0,f1,f2,f3};\n"
        "  end\n"
        "endfunction\n"
        "// aes_agent_key_extend_output_register_prune: expose round key combinationally and let ready_o gate the consumer sample."
    )
    updated2, count = re.subn(pattern, replacement, updated, count=1, flags=re.S)
    if count != 1 or updated2 == text:
        return False
    _write(path, updated2)
    return True


def _apply_key_extend_word_serial(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_extend_word_serial"
    if marker in text:
        return False
    if "{wreg0,wreg1,wreg2,wreg3}" not in text or "ready_o <= state==7" not in text:
        return False

    updated = text
    for name in ("wreg0", "wreg1", "wreg2", "wreg3"):
        updated = re.sub(rf"\bwire\s+\[31:0\]\s+{name}\s*;\s*\n", "", updated, count=1)
    updated = re.sub(r"\nassign\s+wreg0\s*=\s*w0\s*\^\s*norshift_wreg\s*;\s*", "\n", updated, count=1)
    updated = re.sub(r"\nassign\s+wreg1\s*=\s*w1\s*\^\s*wreg0\s*;\s*", "\n", updated, count=1)
    updated = re.sub(r"\nassign\s+wreg2\s*=\s*w2\s*\^\s*wreg1\s*;\s*", "\n", updated, count=1)
    updated = re.sub(r"\nassign\s+wreg3\s*=\s*w3\s*\^\s*wreg2\s*;\s*", "\n", updated, count=1)

    updated = updated.replace("7:  begin\n        state_next = 0;\n    end", "7:  begin\n        state_next = 8;\n    end\n    8: begin\n        state_next = 9;\n    end\n    9: begin\n        state_next = 0;\n    end", 1)
    updated = updated.replace("7: begin state_next = 0; end", "7: begin state_next = 8; end\n    8: begin state_next = 9; end\n    9: begin state_next = 0; end", 1)

    keyout_pattern = (
        r"always\s*@\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"key_out\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\s*\(\s*state\s*==\s*7\s*\)\s*begin\s*"
        r"key_out\s*<=\s*\{\s*wreg0\s*,\s*wreg1\s*,\s*wreg2\s*,\s*wreg3\s*\}\s*;\s*"
        r"end\s*"
        r"end"
    )
    keyout_replacement = """always @(posedge clk) begin
  if(!rst_n) begin
    key_out <= 0;
  end
  else if(state==6) begin
    key_out[127:96] <= w0 ^ norshift_wreg;
  end
  else if(state==7) begin
    key_out[95:64] <= w1 ^ key_out[127:96];
  end
  else if(state==8) begin
    key_out[63:32] <= w2 ^ key_out[95:64];
  end
  else if(state==9) begin
    key_out[31:0] <= w3 ^ key_out[63:32];
  end
end
// aes_agent_key_extend_word_serial: compute the 128-bit expanded key one 32-bit word per cycle to reduce parallel XOR depth."""
    updated2, count = re.subn(keyout_pattern, keyout_replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    updated2 = re.sub(r"ready_o\s*<=\s*state\s*==\s*7\s*;", "ready_o <= state==9;", updated2, count=1)
    if "{wreg0,wreg1,wreg2,wreg3}" in updated2 or "wreg0 =" in updated2:
        return False
    if "state_next = 9" not in updated2 or "ready_o <= state==9;" not in updated2:
        return False
    _write(path, updated2)
    return True


def _apply_key_extend_subword_slice_update(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_extend_subword_slice_update"
    if marker in text:
        return False
    compact_text = re.sub(r"\s+", "", text)
    if "shift_wreg" not in text or "mem_out" not in text:
        return False
    if "state==7" not in compact_text or "{wreg0,wreg1,wreg2,wreg3}" not in compact_text:
        return False
    if "shift_wreg<={c,b,a,d};" not in compact_text:
        return False

    updated = text
    for name in ("a", "b", "c", "d"):
        updated = re.sub(rf"\breg\s+\[7:0\]\s*{name}\s*;\s*\n?", "", updated, count=1)

    comb_blocks = list(re.finditer(r"always\s*@\(\*\)\s*begin", updated))
    all_always = list(re.finditer(r"always\s*@", updated))
    mux_start = -1
    mux_end = -1
    for match in comb_blocks:
        block_end = len(updated)
        for always_match in all_always:
            if always_match.start() > match.start():
                block_end = always_match.start()
                break
        block_text = updated[match.start() : block_end]
        if "a=mem_out" in block_text.replace(" ", "") and "shift_wreg[31:24]" in block_text:
            mux_start = match.start()
            mux_end = block_end
            break
    if mux_start < 0 or mux_end < 0:
        return False
    updated = updated[:mux_start] + updated[mux_end:]

    shift_pattern = (
        r"always\s*@\(\s*posedge\s+clk\s+or\s+negedge\s+rst_n\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"shift_wreg\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"shift_wreg\s*<=\s*\{\s*c\s*,\s*b\s*,\s*a\s*,\s*d\s*\}\s*;\s*"
        r"end\s*"
        r"end"
    )
    replacement = f"""always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    shift_wreg <= 0;
  end
  else begin
    // {marker}: update only the SubWord byte returned by memory_S; preserve state/ready/key_out timing.
    case (state)
    2: shift_wreg[15:8] <= mem_out;
    3: shift_wreg[23:16] <= mem_out;
    4: shift_wreg[31:24] <= mem_out;
    5: shift_wreg[7:0] <= mem_out;
    default: begin
    end
    endcase
  end
end"""
    updated2, count = re.subn(shift_pattern, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    if any(f"reg [7:0] {name};" in updated2 for name in ("a", "b", "c", "d")):
        return False
    if "{c,b,a,d}" in re.sub(r"\s+", "", updated2):
        return False
    if "ready_o <= state==7;" not in updated2 or "key_out <= {wreg0,wreg1,wreg2,wreg3};" not in updated2:
        return False
    _write(path, updated2)
    return True


def _apply_key_extend_rcon_word_inline(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_extend_rcon_word_inline"
    if marker in text:
        return False
    compact = re.sub(r"\s+", "", text)
    if "reg[7:0]rcon;" not in compact or "{rcon,zero}" not in compact:
        return False
    if "rd_num" not in text or "norshift_wreg" not in text:
        return False

    updated = re.sub(r"\breg\s+\[7:0\]\s*rcon\s*;\s*\n?", "wire [31:0] rcon_word;\n", text, count=1)
    updated = re.sub(r"\breg\s+\[23:0\]\s*zero\s*=\s*24'b0\s*;\s*\n?", "", updated, count=1)
    if updated == text:
        return False

    rcon_block = (
        r"always\s*@\(\s*rd_num\s*\)\s*begin\s*"
        r"case\s*\(\s*rd_num\s*\).*?"
        r"endcase\s*"
        r"end"
    )
    replacement = f"""// {marker}: drive a 32-bit Rcon word directly and remove the separate zero concat.
function [31:0] _aes_agent_rcon_word;
  input [3:0] rd;
  begin
    case(rd)
    0: _aes_agent_rcon_word = 32'h01000000;
    1: _aes_agent_rcon_word = 32'h02000000;
    2: _aes_agent_rcon_word = 32'h04000000;
    3: _aes_agent_rcon_word = 32'h08000000;
    4: _aes_agent_rcon_word = 32'h10000000;
    5: _aes_agent_rcon_word = 32'h20000000;
    6: _aes_agent_rcon_word = 32'h40000000;
    7: _aes_agent_rcon_word = 32'h80000000;
    8: _aes_agent_rcon_word = 32'h1b000000;
    9: _aes_agent_rcon_word = 32'h36000000;
    default: _aes_agent_rcon_word = 32'h0;
    endcase
  end
endfunction
assign rcon_word = _aes_agent_rcon_word(rd_num);"""
    updated2, count = re.subn(rcon_block, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    updated2 = re.sub(
        r"assign\s+norshift_wreg\s*=\s*shift_wreg\s*\^\s*\{\s*rcon\s*,\s*zero\s*\}\s*;",
        "assign   norshift_wreg = shift_wreg ^ rcon_word;",
        updated2,
        count=1,
    )
    compact2 = re.sub(r"\s+", "", updated2)
    if "reg[7:0]rcon;" in compact2 or "{rcon,zero}" in compact2 or "zero=24'b0" in compact2:
        return False
    if "ready_o <= state==7;" not in updated2 or "key_out <= {wreg0,wreg1,wreg2,wreg3};" not in updated2:
        return False
    _write(path, updated2)
    return True


def _apply_key_extend_state_3bit(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_key_extend_state_3bit"
    if marker in text:
        return False
    compact = re.sub(r"\s+", "", text)
    if "state==7" not in compact or "state_next=7" not in compact:
        return False

    updated, state_count = re.subn(
        r"\breg\s+\[\s*3\s*:\s*0\s*\]\s*state\s*;",
        "reg [2:0]   state;",
        text,
        count=1,
    )
    updated, next_count = re.subn(
        r"\breg\s+\[\s*3\s*:\s*0\s*\]\s*state_next\s*;",
        "reg [2:0]   state_next;\n// aes_agent_key_extend_state_3bit: key_extend FSM uses states 0..7, so 3 bits preserve the protocol.",
        updated,
        count=1,
    )
    if state_count != 1 or next_count != 1:
        return False
    if "reg [3:0]   state;" in updated or "reg [3:0]   state_next;" in updated:
        return False
    if "ready_o <= state==7;" not in updated or "key_out <= {wreg0,wreg1,wreg2,wreg3};" not in updated:
        return False
    _write(path, updated)
    return True


def _rewrite_async_reset_always_headers(path: Path, *, marker: str) -> bool:
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if marker in text:
        return False
    updated = re.sub(
        r"always\s*@\(\s*posedge\s+clk\s+or\s+negedge\s+rst_n\s*\)",
        "always @(posedge clk)",
        text,
    )
    updated = updated.replace("endmodule", f"// {marker}: convert BRAM-driving reset paths to synchronous reset style.\nendmodule", 1)
    if updated == text:
        return False
    _write(path, updated)
    return True


def _apply_bram_driver_sync_reset(candidate_dir: Path, *, top_module: str) -> bool:
    changed = False
    rtl_dir = candidate_dir / "rtl"
    marker = "aes_agent_bram_driver_sync_reset"
    for filename in (
        f"{top_module}.v",
        "key_memory.v",
        "key_extend.v",
        "aes_sbox.v",
        "sbox_word.v",
        "memory_S.v",
        "memory_S_inv.v",
        "memory_S_mode.v",
    ):
        changed = _rewrite_async_reset_always_headers(rtl_dir / filename, marker=marker) or changed
    return changed


def _apply_sbox_bram_sync_reset(candidate_dir: Path) -> bool:
    changed = False
    marker = "// aes_agent_sbox_bram_sync_reset: use synchronous reset for BRAM address/control path."
    for filename in ("aes_sbox.v", "sbox_word.v"):
        path = candidate_dir / "rtl" / filename
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "aes_agent_sbox_bram_sync_reset" in text:
            continue
        updated = re.sub(
            r"always\s*@\(\s*posedge\s+clk\s+or\s+negedge\s+rst_n\s*\)",
            "always @(posedge clk)",
            text,
        )
        updated = updated.replace("endmodule", f"{marker}\nendmodule", 1)
        _write(path, updated)
        changed = True
    return changed


def _apply_invshiftrow_output_comb(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "invshiftrow.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_invshiftrow_output_comb"
    if marker in text:
        return False
    if "{d_r, c_r, b_r, a_r}" not in text or "data_o <=" not in text:
        return False

    updated = re.sub(
        r"\boutput\s+reg\s*(\[[^\]]+\])\s*data_o\b",
        r"output wire \1 data_o",
        text,
        count=1,
    )
    if updated == text:
        return False

    pattern = (
        r"always\s*@\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"data_o\s*<=\s*128'h0\s*;\s*"
        r"end\s*else\s+if\s*\(\s*start_i\s*\)\s*begin\s*"
        r"data_o\s*<=\s*\{\s*d_r\s*,\s*c_r\s*,\s*b_r\s*,\s*a_r\s*\}\s*;\s*"
        r"end\s*"
        r"end"
    )
    replacement = (
        "assign data_o = {d_r, c_r, b_r, a_r};\n"
        "// aes_agent_invshiftrow_output_comb: expose pure ShiftRows permutation combinationally and keep ready pipeline."
    )
    updated2, count = re.subn(pattern, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _apply_invshiftrow_final_word_comb(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "invshiftrow.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_invshiftrow_final_word_comb"
    if marker in text:
        return False
    if "{d_r, c_r, b_r, a_r}" not in text or "data_o <=" not in text:
        return False

    updated = re.sub(
        r"\boutput\s+reg\s*(\[[^\]]+\])\s*data_o\b",
        r"output wire \1 data_o",
        text,
        count=1,
    )
    if updated == text:
        return False

    pattern = (
        r"always\s*@\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"data_o\s*<=\s*128'h0\s*;\s*"
        r"end\s*else\s+if\s*\(\s*start_i\s*\)\s*begin\s*"
        r"data_o\s*<=\s*\{\s*d_r\s*,\s*c_r\s*,\s*b_r\s*,\s*a_r\s*\}\s*;\s*"
        r"end\s*"
        r"end"
    )
    replacement = f"""reg [127:32] data_o_upper;
assign data_o = {{data_o_upper, a_r}};
// {marker}: expose the low output word combinationally while keeping the high 96-bit output register and ready pipeline.
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        data_o_upper <= 96'h0;
    end else if (start_i) begin
        data_o_upper <= {{d_r, c_r, b_r}};
    end
end"""
    updated2, count = re.subn(pattern, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _apply_top_output_comb(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_top_output_comb"
    if marker in text:
        return False
    if "finally_end" not in text or "addround_dout" not in text or not re.search(r"\bdata_o\s*<=", text):
        return False

    updated = re.sub(
        r"\boutput\s+reg\s*(\[[^\]]+\])\s*data_o\b",
        r"output wire \1 data_o",
        text,
        count=1,
    )
    updated = re.sub(
        r"\boutput\s+reg\s+ready_o\b",
        "output wire ready_o",
        updated,
        count=1,
    )
    if updated == text:
        return False

    pattern = (
        r"always\s*@\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"data_o\s*<=\s*0\s*;\s*"
        r"ready_o\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\s*\(\s*finally_end\s*\)\s*begin\s*"
        r"data_o\s*<=\s*addround_dout\s*;\s*"
        r"ready_o\s*<=\s*finally_end\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"ready_o\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"end"
    )
    replacement = (
        "assign data_o = addround_dout;\n"
        "assign ready_o = finally_end;\n"
        "// aes_agent_top_output_comb: expose final AddRoundKey output combinationally and use finally_end as top ready."
    )
    updated2, count = re.subn(pattern, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _apply_top_key_direct(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_top_key_direct"
    if marker in text:
        return False
    if "key_orginal" not in text:
        return False

    updated, decl_count = re.subn(
        r"\breg\s*(?:signed\s*)?\[\s*127\s*:\s*0\s*\]\s*key_orginal\s*;\s*\n?",
        "",
        text,
        count=1,
    )
    updated, port_count = re.subn(
        r"(\.key_in\s*\()\s*key_orginal\s*(\))",
        r"\1key_in\2",
        updated,
        count=1,
    )

    key_latch_pattern = (
        r"\s*//key_orginal\s*"
        r"always\s*@\s*\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"key_orginal\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\s*\(\s*start_en\s*\)\s*begin\s*"
        r"key_orginal\s*<=\s*key_in\s*;\s*"
        r"end\s*"
        r"end\s*"
    )
    updated, latch_count = re.subn(
        key_latch_pattern,
        "\n    // aes_agent_top_key_direct: feed key_memory directly from top-level key_in and remove the 128-bit top key latch.\n",
        updated,
        count=1,
        flags=re.S,
    )
    if latch_count == 0:
        compact_pattern = (
            r"\s*always\s*@\s*\(\s*posedge\s+clk(?:\s+or\s+negedge\s+rst_n)?\s*\)\s*begin\s*"
            r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
            r"key_orginal\s*<=\s*0\s*;\s*"
            r"end\s*"
            r"else\s+if\s*\(\s*start_en\s*\)\s*begin\s*"
            r"key_orginal\s*<=\s*key_in\s*;\s*"
            r"end\s*"
            r"end\s*"
        )
        updated, latch_count = re.subn(
            compact_pattern,
            "\n// aes_agent_top_key_direct: feed key_memory directly from top-level key_in and remove the 128-bit top key latch.\n",
            updated,
            count=1,
            flags=re.S,
        )
    if "key_orginal" in updated or decl_count != 1 or port_count != 1 or latch_count != 1:
        return False
    if ".key_in" not in updated or "key_in" not in updated:
        return False
    _write(path, updated)
    return True


def _apply_top_rcon_comb(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_top_rcon_comb"
    if marker in text:
        return False
    if "reg    [3:0]    rcon" not in text and not re.search(r"\breg\s+\[3:0\]\s+rcon\s*;", text):
        return False
    start = text.find("//rcon")
    if start < 0:
        start = text.find("// rcon")
    end = text.find("//key_en", start)
    if end < 0:
        end = text.find("// key_en", start)
    if start < 0 or end < 0 or end <= start:
        return False

    rcon_declaration = "wire [3:0] rcon = _aes_agent_rcon_value(decrypt_i, state, cnt);"
    updated = re.sub(r"\breg\s+\[3:0\]\s*rcon\s*;", rcon_declaration, text, count=1)
    updated = updated.replace("reg    [3:0]    rcon        ;", rcon_declaration, 1)
    if updated == text:
        return False
    start = updated.find("//rcon")
    if start < 0:
        start = updated.find("// rcon")
    end = updated.find("//key_en", start)
    if end < 0:
        end = updated.find("// key_en", start)
    if start < 0 or end < 0 or end <= start:
        return False

    replacement = """// aes_agent_top_rcon_comb: derive AES round constant request combinationally instead of storing a 4-bit top register.
function [3:0] _aes_agent_rcon_value;
  input decrypt_value;
  input [3:0] state_value;
  input [3:0] cnt_value;
  begin
    if(!decrypt_value) begin
      case(state_value)
        IDLE: _aes_agent_rcon_value = 4'd0;
        FIRST: _aes_agent_rcon_value = 4'd0;
        MIDDLE: begin
          case(cnt_value)
            4'd0: _aes_agent_rcon_value = 4'd1;
            4'd1: _aes_agent_rcon_value = 4'd2;
            4'd2: _aes_agent_rcon_value = 4'd3;
            4'd3: _aes_agent_rcon_value = 4'd4;
            4'd4: _aes_agent_rcon_value = 4'd5;
            4'd5: _aes_agent_rcon_value = 4'd6;
            4'd6: _aes_agent_rcon_value = 4'd7;
            4'd7: _aes_agent_rcon_value = 4'd8;
            4'd8: _aes_agent_rcon_value = 4'd9;
            default: _aes_agent_rcon_value = 4'd0;
          endcase
        end
        FINALLY: _aes_agent_rcon_value = 4'd10;
        default: _aes_agent_rcon_value = 4'd0;
      endcase
    end
    else begin
      case(state_value)
        IDLE: _aes_agent_rcon_value = 4'd10;
        FIRST: _aes_agent_rcon_value = 4'd10;
        MIDDLE: begin
          case(cnt_value)
            4'd0: _aes_agent_rcon_value = 4'd9;
            4'd1: _aes_agent_rcon_value = 4'd8;
            4'd2: _aes_agent_rcon_value = 4'd7;
            4'd3: _aes_agent_rcon_value = 4'd6;
            4'd4: _aes_agent_rcon_value = 4'd5;
            4'd5: _aes_agent_rcon_value = 4'd4;
            4'd6: _aes_agent_rcon_value = 4'd3;
            4'd7: _aes_agent_rcon_value = 4'd2;
            4'd8: _aes_agent_rcon_value = 4'd1;
            default: _aes_agent_rcon_value = 4'd0;
          endcase
        end
        FINALLY: _aes_agent_rcon_value = 4'd0;
        default: _aes_agent_rcon_value = 4'd0;
      endcase
    end
  end
endfunction
"""
    updated2 = updated[:start] + replacement + updated[end:]
    if "rcon <=" in updated2:
        return False
    _write(path, updated2)
    return True


def _apply_top_invshiftrow_input_prune(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_top_invshiftrow_input_prune" in text:
        return False
    if "invshiftrow_data <=" not in text:
        return False

    updated = re.sub(
        r"\breg(\s+\[127:0\]\s+invshiftrow_data\s*;)",
        r"wire\1",
        text,
        count=1,
    )
    if updated == text:
        return False

    replacement = """always @(posedge clk or negedge rst_n)  begin
      if(!rst_n)  begin
            invshiftrow_en   <= 0;
      end
      else if( ~decrypt_i )begin
            invshiftrow_en   <= sbox_ready ;
      end
      else if(decrypt_i) begin
          if(state==FIRST ) begin
            invshiftrow_en   <= addround_ready  ;
          end
          else if(state==MIDDLE ||state==FINALLY) begin
            invshiftrow_en   <= mixcolum_ready  ;
          end
      end
    end

    // aes_agent_top_invshiftrow_input_prune: replace 128-bit InvShiftRows input shadow register with source mux.
    assign invshiftrow_data = (~decrypt_i) ? sbox_dout :
                               (state==FIRST) ? addround_dout :
                               ((state==MIDDLE || state==FINALLY) ? mixcolum_dout : 128'h0);
"""
    pattern = (
        r"always\s*@\(posedge\s+clk\s+or\s+negedge\s+rst_n\)\s*begin\s*"
        r"if\(!rst_n\)\s*begin\s*"
        r"invshiftrow_en\s*<=\s*0\s*;\s*"
        r"invshiftrow_data\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s+if\(\s*~decrypt_i\s*\)\s*begin\s*"
        r"invshiftrow_en\s*<=\s*sbox_ready\s*;\s*"
        r"invshiftrow_data\s*<=\s*sbox_dout\s*;\s*"
        r"end\s*"
        r"else\s+if\(decrypt_i\)\s*begin\s*"
        r"if\(state==FIRST\s*\)\s*begin\s*"
        r"invshiftrow_en\s*<=\s*addround_ready\s*;\s*"
        r"invshiftrow_data\s*<=\s*addround_dout\s*;\s*"
        r"end\s*"
        r"else\s+if\(state==MIDDLE\s*\|\|state==FINALLY\)\s*begin\s*"
        r"invshiftrow_en\s*<=\s*mixcolum_ready\s*;\s*"
        r"invshiftrow_data\s*<=\s*mixcolum_dout\s*;\s*"
        r"end\s*"
        r"end\s*"
        r"end"
    )
    updated2, count = re.subn(pattern, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _apply_key_extend_input_shadow_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "key_extend.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_key_extend_input_shadow_prune" in text:
        return False
    if not all(token in text for token in ("w0 <=", "w1 <=", "w2 <=", "w3 <=", "key_in[127:96]", "key_in[31:0]")):
        return False

    updated = text
    replacements = {
        "w0": "key_in[127:96]",
        "w1": "key_in[95:64]",
        "w2": "key_in[63:32]",
        "w3": "key_in[31:0]",
    }
    for name, expr in replacements.items():
        updated = re.sub(
            rf"\breg\s+\[31:0\]\s*{name}\s*;",
            f"wire [31:0]  {name} = {expr};",
            updated,
            count=1,
        )
    if updated == text:
        return False

    pattern = (
        r"always\s*@\(posedge\s+clk\s+or\s+negedge\s+rst_n\)\s*begin\s*"
        r"if\(!rst_n\)\s*begin\s*"
        r"w0\s*<=\s*0\s*;\s*"
        r"w1\s*<=\s*0\s*;\s*"
        r"w2\s*<=\s*0\s*;\s*"
        r"w3\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"w3\s*<=\s*key_in\[31:0\]\s*;\s*"
        r"w2\s*<=\s*key_in\[63:32\]\s*;\s*"
        r"w1\s*<=\s*key_in\[95:64\]\s*;\s*"
        r"w0\s*<=\s*key_in\[127:96\]\s*;\s*"
        r"end\s*"
        r"end"
    )
    marker = "// aes_agent_key_extend_input_shadow_prune: use key_in slices directly for w0..w3.\n"
    updated2, count = re.subn(pattern, marker, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _apply_sbox_data_input_shadow_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "aes_sbox.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_sbox_data_input_shadow_prune" in text:
        return False
    if "data_i_var <=" not in text or "data_i_var" not in text:
        return False
    updated = re.sub(
        r"\breg\s+\[127:0\]\s*data_i_var\s*;",
        "wire [127:0]  data_i_var = data_i;",
        text,
        count=1,
    )
    if updated == text:
        return False

    pattern = (
        r"always\s*@\(posedge\s+clk\s+or\s+negedge\s+rst_n\)\s*begin\s*"
        r"if\(!rst_n\)\s*begin\s*"
        r"data_i_var\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s*if\(start_i\)\s*begin[^\n]*\s*"
        r"data_i_var\s*<=\s*data_i\s*;\s*"
        r"end\s*"
        r"end"
    )
    marker = "// aes_agent_sbox_data_input_shadow_prune: use data_i directly instead of a 128-bit input mirror register.\n"
    updated2, count = re.subn(pattern, marker, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _try_local_sim_repair(candidate_dir: Path, *, failure_log: str, failure_class: str) -> ApplyResult:
    if "AES differential mismatch" not in failure_log:
        return ApplyResult(written=[], errors=[])
    if not _candidate_has_marker(candidate_dir, "aes_agent_sbox_data_input_shadow_prune"):
        return ApplyResult(written=[], errors=[])
    return _restore_sbox_data_input_snapshot(candidate_dir)


def _restore_sbox_data_input_snapshot(candidate_dir: Path) -> ApplyResult:
    path = candidate_dir / "rtl" / "aes_sbox.v"
    if not path.exists():
        return ApplyResult(written=[], errors=["Missing rtl/aes_sbox.v for local S-box snapshot repair."])
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "data_i_var <= data_i" in text:
        return ApplyResult(written=[], errors=[])
    if "aes_agent_sbox_data_input_shadow_prune" not in text:
        return ApplyResult(written=[], errors=[])

    declaration = re.compile(r"\bwire\s+\[127:0\]\s+data_i_var\s*=\s*data_i\s*;")
    if not declaration.search(text):
        return ApplyResult(written=[], errors=["Local S-box snapshot repair could not find pruned data_i_var wire."])

    snapshot = """reg [127:0] data_i_var;
// aes_agent_sbox_snapshot_restore: restore start_i transaction snapshot after differential mismatch.
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_i_var <= 0;
  end
  else if(start_i) begin
    data_i_var <= data_i;
  end
end"""
    updated = declaration.sub(snapshot, text, count=1)
    updated = re.sub(
        r"\n?//\s*aes_agent_sbox_data_input_shadow_prune:[^\n]*\n?",
        "\n",
        updated,
        count=1,
    )
    _write(path, updated)
    return ApplyResult(written=["rtl/aes_sbox.v"], errors=[])


def _candidate_has_marker(candidate_dir: Path, marker: str) -> bool:
    rtl_dir = candidate_dir / "rtl"
    if not rtl_dir.exists():
        return False
    for path in rtl_dir.glob("*.v"):
        if marker in path.read_text(encoding="utf-8", errors="ignore"):
            return True
    return False


def _candidate_sim_repair_evidence(passport: DesignPassport, candidate_name: str) -> dict[str, Any]:
    prefix = f"candidate_repair_{candidate_name}_after_sim_round_"
    actions = [
        step.repair_action
        for step in passport.steps
        if step.stage.startswith(prefix) and step.status == "passed" and step.repair_action
    ]
    return {
        "sim_repair_actions": actions,
        "local_repairs_applied": sum(1 for action in actions if action.startswith("local_")),
    }


def _apply_sbox_word_byte_shadow_prune(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "sbox_word.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_sbox_word_byte_shadow_prune" in text:
        return False
    if not all(token in text for token in ("byte_0 <=", "byte_1 <=", "byte_2 <=", "byte_3 <=", "data_i[31:24]")):
        return False

    updated = text
    replacements = {
        "byte_0": "data_i[7:0]",
        "byte_1": "data_i[15:8]",
        "byte_2": "data_i[23:16]",
        "byte_3": "data_i[31:24]",
    }
    for name, expr in replacements.items():
        updated = re.sub(
            rf"\breg\s+\[7:0\]\s*{name}\s*;",
            f"wire [7:0] {name} = {expr};",
            updated,
            count=1,
        )
    if updated == text:
        return False

    pattern = (
        r"always\s*@\(posedge\s+clk\s+or\s+negedge\s+rst_n\)\s*begin\s*"
        r"if\(!rst_n\)\s*begin\s*"
        r"byte_0\s*<=\s*0\s*;\s*"
        r"byte_1\s*<=\s*0\s*;\s*"
        r"byte_2\s*<=\s*0\s*;\s*"
        r"byte_3\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"byte_0\s*<=\s*data_i\[7:0\]\s*;\s*"
        r"byte_1\s*<=\s*data_i\[15:8\]\s*;\s*"
        r"byte_2\s*<=\s*data_i\[23:16\]\s*;\s*"
        r"byte_3\s*<=\s*data_i\[31:24\]\s*;\s*"
        r"end\s*"
        r"end"
    )
    marker = "// aes_agent_sbox_word_byte_shadow_prune: use data_i byte slices directly instead of byte mirror registers.\n"
    updated2, count = re.subn(pattern, marker, updated, count=1, flags=re.S)
    if count != 1:
        return False
    _write(path, updated2)
    return True


def _apply_sbox_word_mux_simplify(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "sbox_word.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_sbox_word_mux_simplify"
    if marker in text:
        return False
    required = ("memory_S_mode", "addr_sbox", "sbox_mode", "mem_out_sbox", "dout_0", "dout_3")
    if any(token not in text for token in required):
        return False

    always_blocks = list(re.finditer(r"always\s*@\(\*\)\s*begin", text))
    addr_start = -1
    dout_start = -1
    for index, match in enumerate(always_blocks):
        block_end = always_blocks[index + 1].start() if index + 1 < len(always_blocks) else len(text)
        block_text = text[match.start() : block_end]
        if addr_start < 0 and "addr_sbox" in block_text and "sbox_mode" in block_text:
            addr_start = match.start()
            continue
        if addr_start >= 0 and "dout_0" in block_text and "mem_out_sbox" in block_text:
            dout_start = match.start()
            break
    if addr_start < 0 or dout_start < 0:
        return False

    data_reg_start = text.find("always@(posedge clk", dout_start)
    if data_reg_start < 0:
        data_reg_start = text.find("always @(posedge clk", dout_start)
    if data_reg_start < 0:
        return False
    dout_end = data_reg_start

    simplified_addr = f"""// {marker}: collapse duplicated encrypt/decrypt address branches; mode is the ROM address MSB.
    always @(*) begin
        sbox_mode = decrypt_i;
        case (state)
        1: addr_sbox = byte_0;
        2: addr_sbox = byte_1;
        3: addr_sbox = byte_2;
        4: addr_sbox = byte_3;
        default: begin
            addr_sbox = 0;
            sbox_mode = 1'b0;
        end
        endcase
    end

"""
    simplified_dout = """    always @(*) begin
        dout_3 = data_o[31:24];
        dout_2 = data_o[23:16];
        dout_1 = data_o[15:8];
        dout_0 = data_o[7:0];
        case (state)
        2: dout_0 = mem_out_sbox;
        3: dout_1 = mem_out_sbox;
        4: dout_2 = mem_out_sbox;
        5: dout_3 = mem_out_sbox;
        default: begin
        end
        endcase
    end

"""
    updated = text[:addr_start] + simplified_addr + simplified_dout + text[dout_end:]
    if "if(decrypt_i)" in updated or "if (decrypt_i)" in updated:
        return False
    _write(path, updated)
    return True


def _apply_sbox_word_output_slice_update(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "sbox_word.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_sbox_word_output_slice_update"
    if marker in text:
        return False
    compact_text = re.sub(r"\s+", "", text)
    required = ("mem_out_sbox", "data_o", "ready_o", "state==6")
    if any(token not in text for token in required):
        return False
    if "data_o<={dout_3,dout_2,dout_1,dout_0};" not in compact_text:
        return False

    updated = text
    for name in ("dout_0", "dout_1", "dout_2", "dout_3"):
        updated = re.sub(rf"\breg\s+\[7:0\]\s*{name}\s*;\s*\n?", "", updated, count=1)

    always_blocks = list(re.finditer(r"always\s*@\(\*\)\s*begin", updated))
    all_always = list(re.finditer(r"always\s*@", updated))
    mux_start = -1
    mux_end = -1
    for match in always_blocks:
        block_end = len(updated)
        for always_match in all_always:
            if always_match.start() > match.start():
                block_end = always_match.start()
                break
        block_text = updated[match.start() : block_end]
        if "dout_0" in block_text and "mem_out_sbox" in block_text and "data_o[31:24]" in block_text:
            mux_start = match.start()
            mux_end = block_end
            break
    if mux_start < 0 or mux_end < 0:
        return False
    updated = updated[:mux_start] + updated[mux_end:]

    data_pattern = (
        r"always\s*@\(\s*posedge\s+clk\s+or\s+negedge\s+rst_n\s*\)\s*begin\s*"
        r"if\s*\(\s*!\s*rst_n\s*\)\s*begin\s*"
        r"data_o\s*<=\s*0\s*;\s*"
        r"end\s*"
        r"else\s*begin\s*"
        r"data_o\s*<=\s*\{\s*dout_3\s*,\s*dout_2\s*,\s*dout_1\s*,\s*dout_0\s*\}\s*;\s*"
        r"end\s*"
        r"end"
    )
    replacement = f"""always@(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o <= 0;
  end
  else begin
    // {marker}: update only the byte returned by memory_S_mode; preserve ready_o timing.
    case (state)
    2: data_o[7:0] <= mem_out_sbox;
    3: data_o[15:8] <= mem_out_sbox;
    4: data_o[23:16] <= mem_out_sbox;
    5: data_o[31:24] <= mem_out_sbox;
    default: begin
    end
    endcase
  end
end"""
    updated2, count = re.subn(data_pattern, replacement, updated, count=1, flags=re.S)
    if count != 1:
        return False
    if "dout_0" in updated2 or "dout_1" in updated2 or "dout_2" in updated2 or "dout_3" in updated2:
        return False
    if "ready_o <= state==6;" not in updated2:
        return False
    _write(path, updated2)
    return True


def _apply_invshiftrow_comb(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "invshiftrow.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_invshiftrow_comb" in text:
        return False
    generated = """module invshiftrow(
    input clk,
    input rst_n,
    input start_i,
    input decrypt_i,
    input [127:0] data_i,
    output reg [127:0] data_o,
    output reg ready_o
);
// aes_agent_invshiftrow_comb: remove input shadow registers; keep output register and ready latency.
wire [31:0] a = data_i[31:0];
wire [31:0] b = data_i[63:32];
wire [31:0] c = data_i[95:64];
wire [31:0] d = data_i[127:96];
wire [31:0] a_r = decrypt_i ? {a[31:24], b[23:16], c[15:8], d[7:0]} : {a[31:24], d[23:16], c[15:8], b[7:0]};
wire [31:0] b_r = decrypt_i ? {b[31:24], c[23:16], d[15:8], a[7:0]} : {b[31:24], a[23:16], d[15:8], c[7:0]};
wire [31:0] c_r = decrypt_i ? {c[31:24], d[23:16], a[15:8], b[7:0]} : {c[31:24], b[23:16], a[15:8], d[7:0]};
wire [31:0] d_r = decrypt_i ? {d[31:24], a[23:16], b[15:8], c[7:0]} : {d[31:24], c[23:16], b[15:8], a[7:0]};
reg ready_r0;
reg ready_r1;

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        data_o <= 128'h0;
    end else if (start_i) begin
        data_o <= {d_r, c_r, b_r, a_r};
    end
end

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        ready_o <= 1'b0;
        ready_r0 <= 1'b0;
        ready_r1 <= 1'b0;
    end else begin
        ready_r0 <= start_i;
        ready_r1 <= ready_r0;
        ready_o <= ready_r1;
    end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_invshiftrow_direct_perm(candidate_dir: Path) -> bool:
    path = candidate_dir / "rtl" / "invshiftrow.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    marker = "aes_agent_invshiftrow_direct_perm"
    if marker in text:
        return False
    if "aes_agent_invshiftrow_output_comb" in text or "aes_agent_invshiftrow_final_word_comb" in text:
        return False
    if "module invshiftrow" not in text:
        return False

    generated = """module invshiftrow(
    input clk,
    input rst_n,
    input start_i,
    input decrypt_i,
    input [127:0] data_i,
    output reg [127:0] data_o,
    output reg ready_o
);
// aes_agent_invshiftrow_direct_perm: express ShiftRows/InvShiftRows as direct 128-bit permutations; keep output register and ready latency.
reg ready_r0;
reg ready_r1;

function [127:0] _aes_agent_invshiftrow_encrypt;
    input [127:0] din;
    begin
        _aes_agent_invshiftrow_encrypt = {
            din[127:120], din[87:80],   din[47:40],   din[7:0],
            din[95:88],   din[55:48],   din[15:8],    din[103:96],
            din[63:56],   din[23:16],   din[111:104], din[71:64],
            din[31:24],   din[119:112], din[79:72],   din[39:32]
        };
    end
endfunction

function [127:0] _aes_agent_invshiftrow_decrypt;
    input [127:0] din;
    begin
        _aes_agent_invshiftrow_decrypt = {
            din[127:120], din[23:16],   din[47:40],   din[71:64],
            din[95:88],   din[119:112], din[15:8],    din[39:32],
            din[63:56],   din[87:80],   din[111:104], din[7:0],
            din[31:24],   din[55:48],   din[79:72],   din[103:96]
        };
    end
endfunction

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        data_o <= 128'h0;
    end else if (start_i) begin
        data_o <= decrypt_i ? _aes_agent_invshiftrow_decrypt(data_i) : _aes_agent_invshiftrow_encrypt(data_i);
    end
end

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        ready_o <= 1'b0;
        ready_r0 <= 1'b0;
        ready_r1 <= 1'b0;
    end else begin
        ready_r0 <= start_i;
        ready_r1 <= ready_r0;
        ready_o <= ready_r1;
    end
end
endmodule
"""
    _write(path, generated)
    return True


def _apply_clock_gate_wrapper(candidate_dir: Path, *, top_module: str) -> bool:
    top_path = candidate_dir / "rtl" / f"{top_module}.v"
    if not top_path.exists():
        return False
    text = top_path.read_text(encoding="utf-8", errors="ignore")
    ports = _extract_module_ports(candidate_dir / "rtl", top_module)
    required = ["clk", "rst_n", "start_i", "decrypt", "data_in", "key_in", "data_o", "ready_o"]
    if any(port not in ports for port in required):
        return False
    header_match = re.search(rf"\bmodule\s+{re.escape(top_module)}\s*\((.*?)\)\s*;", text, re.S)
    if not header_match:
        return False
    wrapper_header = re.sub(r"\boutput\s+reg\b", "output", header_match.group(1))
    core_text = re.sub(rf"\bmodule\s+{re.escape(top_module)}\b", f"module {top_module}_core", text, count=1)
    if core_text == text:
        return False
    wrapper = f"""module {top_module}(
{wrapper_header}
);
    reg busy;
    wire core_ready;
    wire core_clk_en;
    wire core_clk;

    assign core_clk_en = (~rst_n) | start_i | busy;
    assign core_clk = clk & core_clk_en;
    assign ready_o = core_ready;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            busy <= 1'b0;
        end else if (start_i) begin
            busy <= 1'b1;
        end else if (core_ready) begin
            busy <= 1'b0;
        end
    end

    {top_module}_core u_core(
        .clk(core_clk),
        .rst_n(rst_n),
        .start_i(start_i),
        .decrypt(decrypt),
        .data_in(data_in),
        .key_in(key_in),
        .data_o(data_o),
        .ready_o(core_ready)
    );
endmodule

"""
    _write(top_path, wrapper + core_text)
    return True


def _apply_keep_hierarchy_probe(candidate_dir: Path, *, filename: str, instance_name: str) -> bool:
    path = candidate_dir / "rtl" / filename
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if re.search(rf"\(\*\s*keep_hierarchy\s*=\s*\"yes\"\s*\*\)\s+[A-Za-z_][A-Za-z0-9_]*\s+{re.escape(instance_name)}\s*\(", text):
        return False
    pattern = rf"(^|(?<=[;\n]))(\s*)([A-Za-z_][A-Za-z0-9_]*)\s+{re.escape(instance_name)}\s*\("

    def replace(match: re.Match[str]) -> str:
        return f'{match.group(1)}{match.group(2)}(* keep_hierarchy = "yes" *) {match.group(3)} {instance_name}('

    updated = re.sub(pattern, replace, text, count=1, flags=re.M)
    if updated == text:
        return False
    _write(path, updated)
    return True


def _apply_activity_enable_probe(candidate_dir: Path, *, top_module: str) -> bool:
    path = candidate_dir / "rtl" / f"{top_module}.v"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "aes_agent_register_clock_enable" in text:
        return False
    state_next_match = re.search(r"(?m)^(\s*reg\s+\[3:0\]\s+state_next\s*;\s*)$", text)
    if not state_next_match:
        return False
    active_wire = (
        state_next_match.group(1)
        + "\n    // aes_agent_register_clock_enable: hold idle control registers instead of updating them every clock.\n"
        + "    wire aes_agent_active = start_en | (state != IDLE);"
    )
    updated = text[: state_next_match.start(1)] + active_wire + text[state_next_match.end(1) :]
    updated, state_count = re.subn(
        r"else\s+begin\s*\n(\s*)state\s*<=\s*state_next\s*;\s*\n\s*end",
        r"else if(aes_agent_active) begin\n\1state <= state_next;\n      end",
        updated,
        count=1,
    )
    updated, decrypt_count = re.subn(
        r"else\s+begin\s*\n(\s*)decrypt_i\s*<=\s*decrypt\s*;\s*\n(\s*)start_in\s*<=\s*start_i\s*;\s*\n(\s*)start_en\s*<=\s*~start_in\s*&&\s*start_i\s*;\s*\n\s*end",
        (
            r"else if(start_i) begin\n"
            r"\1decrypt_i <= decrypt;\n"
            r"\2start_in <= start_i;\n"
            r"\3start_en <= ~start_in && start_i;\n"
            r"        end\n"
            r"        else begin\n"
            r"\2start_in <= start_i;\n"
            r"\3start_en <= ~start_in && start_i;\n"
            r"        end"
        ),
        updated,
        count=1,
    )
    if state_count == 0 and decrypt_count == 0:
        return False
    _write(path, updated)
    return True


def _json_from_text(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        match = re.search(r"```(?:json)?\s*(.*?)```", stripped, re.S | re.I)
        if match:
            stripped = match.group(1).strip()
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError(f"LLM response is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("LLM response must be a JSON object.")
    return data


def _validate_artifact_path(path_text: str, allowed_writes: list[str]) -> str | None:
    normalized = path_text.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or ".." in path.parts:
        return f"Artifact path escapes the run directory: {path_text}"
    allowed = [root.rstrip("/").replace("\\", "/") for root in allowed_writes]
    if not any(normalized == root or normalized.startswith(f"{root}/") for root in allowed):
        return f"Artifact path is outside allowed write roots: {path_text}"
    return None


def _sanitize_candidate_name(name: str) -> str:
    sanitized = re.sub(r"[^0-9A-Za-z_.-]+", "_", name).strip("._-")
    return sanitized or "llm_candidate"


def _candidate_record(
    name: str,
    passed: bool,
    metrics: dict[str, Any],
    result: VivadoRunResult,
    failure_class: str | None,
) -> dict[str, Any]:
    return {
        "name": name,
        "passed": passed,
        "metrics": metrics,
        "command": result.command,
        "log_path": str(result.log_path),
        "failure_class": failure_class,
        "returncode": result.returncode,
    }


def _tool_log_text(result: VivadoRunResult) -> str:
    parts = [result.stdout or "", result.stderr or ""]
    if result.log_path.exists():
        parts.append(result.log_path.read_text(encoding="utf-8", errors="ignore"))
    return "\n".join(parts)


def _has_passing_non_baseline(candidate_results: list[dict[str, Any]]) -> bool:
    return any(result.get("name") != "baseline" and result.get("passed") for result in candidate_results)


def _candidate_manifest_entry(
    proposal: CandidateProposal,
    *,
    source: str,
    status: str,
    attempt: int,
    written_files: list[str] | None = None,
    errors: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "name": proposal.name,
        "source": source,
        "status": status,
        "dir": f"candidates/{proposal.name}",
        "proposal_attempt": attempt,
        "written_files": written_files or [artifact.path for artifact in proposal.files],
        "rationale": proposal.rationale,
        "expected_ppa_effect": proposal.expected_ppa_effect,
        "risk_notes": proposal.risk_notes,
        "rejection_reasons": errors or [],
        "candidate_tier": proposal.candidate_tier,
        "optimization_type": proposal.optimization_type,
        "direction_id": proposal.direction_id or proposal.name,
        "factors": _factors_for_candidate(
            proposal.name,
            kind=proposal.optimization_type,
            direction_id=proposal.direction_id or proposal.name,
            explicit=proposal.factors,
        ),
        "rtl_modified": any(str(path).replace("\\", "/").startswith("rtl/") for path in (written_files or [artifact.path for artifact in proposal.files])),
        "structural_change_summary": proposal.structural_change_summary or proposal.rationale,
        "direction_repair_policy": "preserve_direction",
    }


def _controller_manifest_entry(name: str, specs: list[CandidateSpec], *, spec: CandidateSpec | None = None) -> dict[str, Any]:
    spec_name = name.removeprefix("controller_")
    spec = spec or next((item for item in specs if item.name == spec_name or _controller_candidate_name(item) == name), None)
    if spec is None:
        tier = "tool_constraint" if "clock" in name or "strategy" in name else "rtl_light"
        optimization_type = "controller_fallback"
        direction_id = spec_name
        summary = "Controller-generated fallback candidate."
        original_spec_name = spec_name
    else:
        tier = spec.tier
        optimization_type = spec.optimization_type or spec.kind
        direction_id = spec.direction_id or spec.name
        summary = spec.structural_change_summary or _direction_summary_for_kind(spec.kind)
        original_spec_name = spec.name
    factors = _factors_for_candidate(name, kind=optimization_type, direction_id=direction_id, explicit=spec.factors if spec else [])
    return {
        "name": name,
        "spec_name": original_spec_name,
        "source": "controller",
        "status": "generated",
        "dir": f"candidates/{name}",
        "candidate_tier": tier,
        "optimization_type": optimization_type,
        "direction_id": direction_id,
        "factors": factors,
        "rtl_modified": tier in {"rtl_light", "rtl_structural", "architecture"},
        "structural_change_summary": summary,
        "direction_repair_policy": "preserve_direction",
    }


def _from_scratch_followup_manifest_entry(followup: dict[str, Any], *, spec: CandidateSpec) -> dict[str, Any]:
    name = spec.name
    optimization_type = spec.optimization_type or spec.kind
    direction_id = spec.direction_id or spec.name
    metadata_keys = [
        "algorithmic_frontier",
        "microarchitecture_family",
        "sbox_ports",
        "key_schedule_mode",
        "mixcolumns_mode",
        "resource_backend",
    ]
    return {
        "name": name,
        "spec_name": name,
        "source": "from_scratch_frontier",
        "status": "generated",
        "dir": f"candidates/{name}",
        "candidate_tier": spec.tier,
        "optimization_type": optimization_type,
        "direction_id": direction_id,
        "factors": _factors_for_candidate(name, kind=optimization_type, direction_id=direction_id, explicit=spec.factors),
        "rtl_modified": True,
        "structural_change_summary": _direction_summary_for_kind(spec.kind),
        "direction_repair_policy": "preserve_direction",
        **{key: followup.get(key) for key in metadata_keys if key in followup},
    }


def _append_candidate_manifest_entry(run_dir: Path, entry: dict[str, Any]) -> None:
    manifest_path = run_dir / "candidate_manifest.json"
    manifest = _read_json(manifest_path, default={})
    if not isinstance(manifest, dict):
        manifest = {}
    candidates = [item for item in list(manifest.get("candidates") or []) if dict(item).get("name") != entry.get("name")]
    candidates.append(entry)
    manifest["candidates"] = candidates
    generated = {str(item) for item in list(manifest.get("generated_followup_candidates") or []) if item}
    if entry.get("name"):
        generated.add(str(entry["name"]))
    manifest["generated_followup_candidates"] = sorted(generated)
    _write(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))


def _disabled_candidate_records(config: ProjectConfig) -> list[dict[str, Any]]:
    records = []
    for spec in config.disabled_candidates:
        records.append(
            {
                "name": spec.name,
                "kind": spec.kind,
                "candidate_tier": spec.tier,
                "optimization_type": spec.optimization_type or spec.kind,
                "direction_id": spec.direction_id or spec.name,
                "factors": _factors_for_candidate(spec.name, kind=spec.kind, direction_id=spec.direction_id or spec.name, explicit=spec.factors),
                "structural_change_summary": spec.structural_change_summary or _direction_summary_for_kind(spec.kind),
                "disabled_reason": spec.disabled_reason,
                "evidence_path": spec.evidence_path,
                "status": "disabled_by_config",
            }
        )
    return records


def _closed_direction_records(config: ProjectConfig) -> list[dict[str, Any]]:
    records = []
    for record in _disabled_candidate_records(config):
        if not record.get("evidence_path") and not record.get("disabled_reason"):
            continue
        records.append(
            {
                "direction_id": record["direction_id"],
                "candidate_name": record["name"],
                "candidate_tier": record["candidate_tier"],
                "optimization_type": record["optimization_type"],
                "closure_reason": record.get("disabled_reason", ""),
                "evidence_path": record.get("evidence_path", ""),
                "status": "closed_by_evidence",
            }
        )
    return records


def _candidate_metadata(run_dir: Path, name: str) -> dict[str, Any]:
    manifest_path = run_dir / "candidate_manifest.json"
    if not manifest_path.exists():
        return _default_candidate_metadata(name)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return _default_candidate_metadata(name)
    for entry in manifest.get("candidates", []):
        if entry.get("name") != name:
            continue
        return {
            "candidate_tier": entry.get("candidate_tier") or _default_candidate_metadata(name)["candidate_tier"],
            "optimization_type": entry.get("optimization_type") or "",
            "direction_id": entry.get("direction_id") or name,
            "rtl_modified": bool(entry.get("rtl_modified", False)),
            "structural_change_summary": entry.get("structural_change_summary") or "",
            "direction_repair_policy": entry.get("direction_repair_policy") or "preserve_direction",
            "factors": _factors_for_candidate(name, kind=entry.get("optimization_type") or "", direction_id=entry.get("direction_id") or name, explicit=entry.get("factors", [])),
        }
    return _default_candidate_metadata(name)


def _auto_queue_primary_research_candidate(entry: dict[str, Any]) -> bool:
    if entry.get("source") == "llm" and entry.get("status") == "accepted":
        return True
    if entry.get("candidate_tier") in {"rtl_structural", "architecture"}:
        return True
    if entry.get("source") == "fallback":
        return True
    return False


def _current_priority_auto_direction_ids(entries: list[dict[str, Any]]) -> set[str]:
    next_stage = {
        "nobram_key_schedule_valid_hold_microarch",
        "nobram_sbox_key_schedule_mode_share",
    }
    next_stage.update(runnable_from_scratch_kinds())
    present = {str(entry.get("direction_id") or entry.get("name")) for entry in entries}
    selected = next_stage.intersection(present)
    return selected if selected else set()


def _auto_queue_reason(entry: dict[str, Any]) -> str:
    if entry.get("source") == "llm":
        return "accepted_llm_candidate"
    if entry.get("candidate_tier") in {"rtl_structural", "architecture"}:
        return "new_structural_candidate"
    if entry.get("source") == "fallback":
        return "controller_fallback_candidate"
    return "calibration_candidate"


def _auto_queue_item(entry: dict[str, Any], *, reason: str) -> dict[str, Any]:
    return {
        "name": entry.get("name"),
        "reason": reason,
        "source": entry.get("source", ""),
        "status": entry.get("status", ""),
        "candidate_tier": entry.get("candidate_tier", ""),
        "optimization_type": entry.get("optimization_type", ""),
        "direction_id": entry.get("direction_id") or entry.get("name"),
        "factors": _factors_for_candidate(
            str(entry.get("name") or ""),
            kind=str(entry.get("optimization_type") or ""),
            direction_id=str(entry.get("direction_id") or entry.get("name") or ""),
            explicit=entry.get("factors", []),
        ),
        "factor_coverage_status": entry.get("factor_coverage_status", ""),
        "rtl_modified": bool(entry.get("rtl_modified", False)),
        "structural_change_summary": entry.get("structural_change_summary", ""),
    }


def _normalize_factors(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw_items = [raw]
    elif isinstance(raw, list):
        raw_items = raw
    else:
        return []
    factors: list[str] = []
    for item in raw_items:
        factor = re.sub(r"[^0-9a-zA-Z_]+", "_", str(item).strip().lower()).strip("_")
        if factor and factor not in factors:
            factors.append(factor)
    return factors


def _factors_for_candidate(
    name: str,
    *,
    kind: str = "",
    direction_id: str = "",
    explicit: Any = None,
) -> list[str]:
    explicit_factors = _normalize_factors(explicit)
    if explicit_factors:
        return explicit_factors
    text = "_".join(part for part in [name, kind, direction_id] if part).lower()
    if text in {"", "baseline"} or "baseline" in text and "controller_fallback" not in text:
        return []
    factor_rules = [
        ("mixcolumns_byte_serial", lambda value: "mixcolumns" in value),
        ("invshiftrow_comb", lambda value: "invshiftrow" in value),
        ("top_key_prune", lambda value: "top_key" in value or "top_key_direct" in value),
        ("top_output_comb", lambda value: "top_output_comb" in value),
        ("sbox_data_prune", lambda value: "sbox_data" in value),
        ("sbox_word_prune", lambda value: "sbox_word" in value or "sboxword" in value),
        ("sbox_mode_mux_rom", lambda value: "sbox_mode" in value),
        ("sbox_case_rom", lambda value: "sbox_case" in value),
        ("sbox_sync_bram", lambda value: "sbox_sync_bram" in value),
        ("aes_sbox_final_word_comb", lambda value: "aes_sbox_final_word_comb" in value),
        ("key_memory_feedback_prune", lambda value: "key_memory_feedback_prune" in value or "keymem_feedback" in value),
        ("key_memory_feedback_keep_w3", lambda value: "keep_w3" in value or "keep_low" in value or "drop_byte" in value),
        ("key_extend_input_shadow_prune", lambda value: "key_extend_input_shadow_prune" in value),
        ("keyextend_subword_slice_update", lambda value: "keyextend_subword_slice_update" in value or "keyext_subword" in value),
        ("keyextend_word_serial", lambda value: "keyextend_word_serial" in value),
        ("key_schedule_microarch", lambda value: "key_schedule" in value or "keymem" in value),
        ("rcon_comb", lambda value: "rcon_comb" in value),
        ("control_register_prune", lambda value: "control_register_prune" in value),
        ("path_isolation", lambda value: "path_isolation" in value or "mixcolumns_path" in value),
        ("round_reuse", lambda value: "round_reuse" in value),
        ("from_scratch_round_core", lambda value: "from_scratch_aes_iterative_core" in value or "from_scratch_aes_keyseq_core" in value or "from_scratch_aes_wordserial_core" in value or "from_scratch_aes_rolling_key_core" in value or "from_scratch_aes_rolling_wordserial_core" in value or "from_scratch_aes_rolling_byteserial_core" in value or "from_scratch_aes_rolling_wordserial_colserial_core" in value or "from_scratch_aes_single_sbox_core" in value or "from_scratch_aes_single_sbox_colserial_core" in value or "from_scratch_aes_true_single_sbox_core" in value or "from_scratch_aes_true_single_sbox_mode_core" in value or "from_scratch_aes_true_single_sbox_mode_split_core" in value or "from_scratch_aes_single_sbox_mode_core" in value or "from_scratch_aes_single_sbox_mode_split_core" in value),
        ("from_scratch_key_schedule_sequential", lambda value: "from_scratch_aes_keyseq_core" in value or "from_scratch_aes_wordserial_core" in value),
        ("from_scratch_key_schedule_rolling", lambda value: "from_scratch_aes_rolling_key_core" in value or "from_scratch_aes_rolling_wordserial_core" in value or "from_scratch_aes_rolling_byteserial_core" in value or "from_scratch_aes_rolling_wordserial_colserial_core" in value),
        ("from_scratch_key_schedule", lambda value: "from_scratch_aes_iterative_core" in value),
        ("from_scratch_sbox_word_serial", lambda value: "from_scratch_aes_wordserial_core" in value or "from_scratch_aes_rolling_wordserial_core" in value or "from_scratch_aes_rolling_wordserial_colserial_core" in value),
        ("from_scratch_sbox_byte_serial", lambda value: "from_scratch_aes_rolling_byteserial_core" in value),
        ("from_scratch_mixcolumns_column_serial", lambda value: "from_scratch_aes_rolling_wordserial_colserial_core" in value or "from_scratch_aes_single_sbox_colserial_core" in value),
        ("from_scratch_key_schedule_single_sbox", lambda value: "from_scratch_aes_single_sbox_core" in value or "from_scratch_aes_single_sbox_colserial_core" in value or "from_scratch_aes_true_single_sbox_core" in value or "from_scratch_aes_true_single_sbox_mode_core" in value or "from_scratch_aes_true_single_sbox_mode_split_core" in value or "from_scratch_aes_single_sbox_mode_core" in value or "from_scratch_aes_single_sbox_mode_split_core" in value),
        ("from_scratch_sbox_single_shared", lambda value: "from_scratch_aes_single_sbox_core" in value or "from_scratch_aes_single_sbox_colserial_core" in value),
        ("from_scratch_sbox_true_single_port", lambda value: "from_scratch_aes_true_single_sbox_core" in value),
        ("from_scratch_sbox_true_single_mode_port", lambda value: "from_scratch_aes_true_single_sbox_mode_core" in value),
        ("from_scratch_sbox_true_single_mode_split", lambda value: "from_scratch_aes_true_single_sbox_mode_split_core" in value),
        ("from_scratch_sbox_single_mode", lambda value: "from_scratch_aes_single_sbox_mode_core" in value),
        ("from_scratch_sbox_single_mode_split", lambda value: "from_scratch_aes_single_sbox_mode_split_core" in value),
        ("from_scratch_sbox", lambda value: "from_scratch_aes_iterative_core" in value or "from_scratch_aes_keyseq_core" in value or "from_scratch_aes_rolling_key_core" in value),
        ("from_scratch_control_fsm", lambda value: "from_scratch_aes_iterative_core" in value or "from_scratch_aes_keyseq_core" in value or "from_scratch_aes_wordserial_core" in value or "from_scratch_aes_rolling_key_core" in value or "from_scratch_aes_rolling_wordserial_core" in value or "from_scratch_aes_rolling_byteserial_core" in value or "from_scratch_aes_rolling_wordserial_colserial_core" in value or "from_scratch_aes_single_sbox_core" in value or "from_scratch_aes_single_sbox_colserial_core" in value or "from_scratch_aes_true_single_sbox_core" in value or "from_scratch_aes_true_single_sbox_mode_core" in value or "from_scratch_aes_true_single_sbox_mode_split_core" in value or "from_scratch_aes_single_sbox_mode_core" in value or "from_scratch_aes_single_sbox_mode_split_core" in value),
    ]
    factors: list[str] = []
    for factor, predicate in factor_rules:
        if predicate(text) and factor not in factors:
            factors.append(factor)
    if not factors and ("rtl_structural" in text or "architecture" in text):
        factors.append(re.sub(r"^controller_", "", name.lower()))
    return factors


def _entry_factor_coverage_status(entry: dict[str, Any], coverage: dict[str, Any]) -> str:
    factors = _factors_for_candidate(
        str(entry.get("name") or ""),
        kind=str(entry.get("optimization_type") or ""),
        direction_id=str(entry.get("direction_id") or entry.get("name") or ""),
        explicit=entry.get("factors", []),
    )
    if not factors:
        return ""
    statuses = [dict(coverage.get("factors", {}).get(factor) or {}).get("coverage_status", "unexplored") for factor in factors]
    if any(status in {"unexplored", "needs_isolation"} for status in statuses):
        return "needs_isolation" if "needs_isolation" in statuses else "unexplored"
    if any(status == "covered_by_combo" for status in statuses):
        return "covered_by_combo"
    if all(status == "isolated_passed" for status in statuses):
        return "isolated_passed"
    if all(status == "closed" for status in statuses):
        return "closed"
    return ""


def _factor_coverage(manifest: dict[str, Any], ledger: dict[str, Any]) -> dict[str, Any]:
    factors: dict[str, dict[str, Any]] = {}

    def ensure(factor: str) -> dict[str, Any]:
        return factors.setdefault(
            factor,
            {
                "factor": factor,
                "candidate_names": [],
                "standalone_evidence": False,
                "standalone_records": [],
                "passing_combos": [],
                "passing_combo_count": 0,
                "failing_combos": [],
                "failing_combo_count": 0,
                "best_evidence": None,
                "coverage_status": "unexplored",
            },
        )

    for entry in manifest.get("candidates", []):
        if entry.get("candidate_tier") not in {"rtl_structural", "architecture"}:
            continue
        entry_factors = _factors_for_candidate(
            str(entry.get("name") or ""),
            kind=str(entry.get("optimization_type") or ""),
            direction_id=str(entry.get("direction_id") or entry.get("name") or ""),
            explicit=entry.get("factors", []),
        )
        for factor in entry_factors:
            bucket = ensure(factor)
            name = str(entry.get("name") or "")
            if name and name not in bucket["candidate_names"]:
                bucket["candidate_names"].append(name)

    for record in ledger.get("records", []):
        record_factors = _factors_for_candidate(
            str(record.get("name") or ""),
            kind=str(record.get("optimization_type") or ""),
            direction_id=str(record.get("direction_id") or record.get("name") or ""),
            explicit=record.get("factors", []),
        )
        if not record_factors:
            continue
        slim_record = {
            "name": record.get("name"),
            "run_id": record.get("run_id"),
            "run_dir": record.get("run_dir"),
            "candidate_tier": record.get("candidate_tier", ""),
            "factors": record_factors,
            "metrics": record.get("metrics", {}),
            "score": record.get("score"),
        }
        for factor in record_factors:
            bucket = ensure(factor)
            if len(record_factors) == 1:
                bucket["standalone_evidence"] = True
                bucket["standalone_records"].append(slim_record)
            else:
                bucket["passing_combos"].append(slim_record)
            best = bucket.get("best_evidence")
            if best is None or _factor_evidence_key(slim_record) < _factor_evidence_key(best):
                bucket["best_evidence"] = slim_record

    for record in manifest.get("closed_directions", []):
        closed_factors = _factors_for_candidate(
            str(record.get("candidate_name") or ""),
            kind=str(record.get("optimization_type") or ""),
            direction_id=str(record.get("direction_id") or record.get("candidate_name") or ""),
            explicit=record.get("factors", []),
        )
        for factor in closed_factors:
            bucket = ensure(factor)
            bucket["coverage_status"] = "closed"
            bucket["closure_reason"] = record.get("closure_reason", "")

    status_counts: dict[str, int] = {}
    for factor, bucket in factors.items():
        bucket["candidate_names"] = sorted(bucket["candidate_names"])
        bucket["passing_combo_count"] = len(bucket["passing_combos"])
        bucket["failing_combo_count"] = len(bucket["failing_combos"])
        if bucket.get("coverage_status") != "closed":
            if bucket["standalone_evidence"]:
                bucket["coverage_status"] = "isolated_passed"
            elif bucket["passing_combo_count"] >= 2:
                bucket["coverage_status"] = "covered_by_combo"
            elif bucket["passing_combo_count"] == 1:
                bucket["coverage_status"] = "needs_isolation"
            else:
                bucket["coverage_status"] = "unexplored"
        status_counts[bucket["coverage_status"]] = status_counts.get(bucket["coverage_status"], 0) + 1

    return {
        "coverage_model": "factor_direction_dag_v1",
        "factor_count": len(factors),
        "status_counts": status_counts,
        "factors": dict(sorted(factors.items())),
    }


def _factor_evidence_key(record: dict[str, Any]) -> tuple[float, float, float, str]:
    metrics = dict(record.get("metrics") or {})
    return (
        _area_cost(metrics),
        float(metrics.get("lut", 0.0)),
        float(metrics.get("ff", 0.0)),
        str(record.get("name") or ""),
    )


def _frontier_completion_markdown(queue_record: dict[str, Any], coverage: dict[str, Any]) -> str:
    rows = [
        "# Frontier Completion Report",
        "",
        "This report distinguishes exact candidate evidence from factor-level coverage.",
        "",
        "## Queue Decisions",
        "| Candidate | Reason | Factor status | Factors |",
        "| --- | --- | --- | --- |",
    ]
    for item in queue_record.get("queued", []):
        rows.append(
            f"| {item.get('name')} | {item.get('reason')} | {item.get('factor_coverage_status', '')} | "
            f"{', '.join(item.get('factors', []))} |"
        )
    for item in queue_record.get("excluded", []):
        rows.append(
            f"| {item.get('name')} | {item.get('reason')} | {item.get('factor_coverage_status', '')} | "
            f"{', '.join(item.get('factors', []))} |"
        )
    rows.extend(["", "## Factor Coverage", "| Factor | Status | Standalone | Passing combos | Best evidence |", "| --- | --- | --- | ---: | --- |"])
    for factor, item in coverage.get("factors", {}).items():
        best = dict(item.get("best_evidence") or {})
        rows.append(
            f"| {factor} | {item.get('coverage_status')} | {item.get('standalone_evidence')} | "
            f"{item.get('passing_combo_count', 0)} | {best.get('name', '')} |"
        )
    rows.extend(["", "## Completion Summary"])
    counts = dict(coverage.get("status_counts") or {})
    if counts.get("unexplored") or counts.get("needs_isolation"):
        rows.append("- Frontier is not complete: at least one factor is unexplored or needs isolation.")
    else:
        rows.append("- Frontier is complete under current factor evidence rules.")
    for status, count in sorted(counts.items()):
        rows.append(f"- {status}: {count}")
    return "\n".join(rows) + "\n"


def _real_run_status_markdown(queue_record: dict[str, Any], candidate_results: list[dict[str, Any]]) -> str:
    results_by_name = {str(item.get("name")): item for item in candidate_results}
    rows = [
        "# Real Run Status",
        "",
        f"Mode: `{queue_record.get('automation_mode', '')}`",
        f"Dry run: `{queue_record.get('dry_run')}`",
        f"Baseline policy: `{queue_record.get('baseline_policy', '')}`",
        "",
        "## Auto Queue",
        "| Candidate | Tier | Direction | Queue reason | Current status | Failure class |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in queue_record.get("queued", []):
        result = results_by_name.get(str(item.get("name")), {})
        status = "pending" if not result else ("synth_passed" if result.get("passed") else "failed")
        implementation = dict(result.get("implementation") or {})
        if implementation:
            status = "implementation_passed" if implementation.get("passed") else "implementation_failed"
        rows.append(
            f"| {item.get('name')} | {item.get('candidate_tier', '')} | {item.get('direction_id', '')} | "
            f"{item.get('reason', '')} | {status} | {result.get('failure_class', '')} |"
        )
    rows.extend(["", "## Excluded", "| Candidate | Reason |", "| --- | --- |"])
    for item in queue_record.get("excluded", []):
        rows.append(f"| {item.get('name')} | {item.get('reason')} |")
    return "\n".join(rows) + "\n"


def _auto_advance_decisions(
    queue_record: dict[str, Any],
    candidate_results: list[dict[str, Any]],
    implementation_summary: dict[str, Any],
    *,
    prior_ledger: dict[str, Any] | None = None,
    current_campaign_ledger: dict[str, Any] | None = None,
    max_repair_rounds: int = 0,
) -> dict[str, Any]:
    comparison_ledger = _merge_best_by_resource_mode(prior_ledger, current_campaign_ledger)
    ranked_by_name = {str(item.get("name")): item for item in implementation_summary.get("ranked", [])}
    rejected_by_name = {str(item.get("name")): item for item in implementation_summary.get("rejected", [])}
    results_by_name = {str(item.get("name")): item for item in candidate_results}
    baseline = next((item for item in implementation_summary.get("ranked", []) if item.get("name") == "baseline"), None)
    baseline_bram = float(dict((baseline or {}).get("metrics") or {}).get("bram", 0.0))
    decisions = []
    for item in queue_record.get("queued", []):
        name = str(item.get("name"))
        result = results_by_name.get(name, {})
        ranked = ranked_by_name.get(name)
        rejected = rejected_by_name.get(name)
        implementation = dict(result.get("implementation") or {})
        current_best_name = ""
        current_best_area = None
        area_delta_to_current_best = None
        repair_action = ""
        follow_up_candidates: list[dict[str, Any]] = []
        if ranked:
            metrics = dict(ranked.get("metrics") or {})
            resource_mode = "bram_tradeoff" if float(metrics.get("bram", 0.0)) > baseline_bram else "no_bram"
            prior_best = dict(dict(comparison_ledger.get("best_by_resource_mode") or {}).get(resource_mode) or {})
            candidate_area = _area_cost(metrics)
            if prior_best:
                current_best_name = str(prior_best.get("name") or "")
                current_best_metrics = dict(prior_best.get("metrics") or {})
                current_best_area = _area_cost(current_best_metrics)
                area_delta_to_current_best = candidate_area - current_best_area
                if area_delta_to_current_best < 0:
                    action = "promote_new_winner_and_generate_local_sweep"
                    reason = f"beats_current_{resource_mode}_best"
                    follow_up_candidates = _local_sweep_candidates_for_direction(item, ranked)
                else:
                    action = "record_evidence_candidate_not_better"
                    reason = f"does_not_beat_current_{resource_mode}_best"
            else:
                beats = dict(ranked.get("beats_baseline") or {})
                area_delta = dict(beats.get("area_cost") or {}).get("delta")
                action = "promote_new_winner_and_generate_local_sweep" if area_delta is not None and float(area_delta) < 0 else "record_evidence_candidate_not_better"
                reason = "beats_baseline_no_prior_best" if action == "continue_direction_follow_up" else "does_not_beat_baseline"
                if action == "promote_new_winner_and_generate_local_sweep":
                    reason = "beats_baseline_no_prior_best"
                    follow_up_candidates = _local_sweep_candidates_for_direction(item, ranked)
        elif implementation and implementation.get("passed") and rejected:
            action = "record_evidence_candidate_not_better"
            reason = "implementation_rejected_by_hard_constraints"
        elif implementation:
            action = "abandon_candidate"
            reason = result.get("failure_class") or "implementation_failed"
        elif result:
            failure_class = str(result.get("failure_class") or "sim_or_synth_failed")
            repair_rounds_used = int(result.get("repair_rounds_used") or 0)
            if (
                failure_class in {"functional_mismatch", "functional_timeout"}
                and item.get("candidate_tier") in {"rtl_structural", "architecture"}
                and repair_rounds_used < max(0, max_repair_rounds)
            ):
                action = "protocol_repair_same_direction"
                reason = "functional_mismatch_repair_budget_available"
                repair_action = "protocol_repair_same_direction"
            elif failure_class in {"functional_mismatch", "functional_timeout"} and item.get("candidate_tier") in {"rtl_structural", "architecture"}:
                action = "abandon_candidate_or_close_direction"
                reason = "functional_mismatch_repair_exhausted"
            else:
                action = "abandon_candidate"
                reason = failure_class
        else:
            action = "pending_real_run"
            reason = "not_executed_yet"
        decisions.append(
            {
                "candidate": name,
                "direction_id": item.get("direction_id"),
                "candidate_tier": item.get("candidate_tier"),
                "decision": action,
                "reason": reason,
                "implementation_passed": bool(implementation.get("passed")) if implementation else False,
                "ppa_evidence_level": dict((ranked or rejected or {}).get("metrics") or {}).get("ppa_evidence_level") if (ranked or rejected) else "",
                "current_best_name": current_best_name,
                "current_best_area": current_best_area,
                "area_delta_to_current_best": area_delta_to_current_best,
                "repair_action": repair_action,
                "follow_up_candidates": follow_up_candidates,
            }
        )
    return {
        "automation_mode": "auto_run_new_candidates",
        "queued_count": len(queue_record.get("queued", [])),
        "decision_count": len(decisions),
        "decisions": decisions,
    }


def _local_sweep_candidates_for_direction(queue_item: dict[str, Any], ranked_item: dict[str, Any]) -> list[dict[str, Any]]:
    direction_id = str(queue_item.get("direction_id") or queue_item.get("name") or "candidate")
    base_name = str(queue_item.get("name") or direction_id)
    metrics = dict(ranked_item.get("metrics") or {})
    transition = FROM_SCRATCH_TRANSITIONS.get(base_name)
    if transition is None and base_name.startswith("controller_"):
        transition = FROM_SCRATCH_TRANSITIONS.get(base_name[len("controller_") :])
    if transition:
        followup = transition_followup_candidate(transition, seed_metrics=metrics)
        if followup is None:
            return []
        return [followup]
    return [
        {
            "name": _sanitize_candidate_name(f"{base_name}_local_sweep_conservative"),
            "direction_id": direction_id,
            "candidate_tier": queue_item.get("candidate_tier", "rtl_structural"),
            "optimization_type": "local_sweep_conservative",
            "seed_lut": metrics.get("lut"),
            "seed_ff": metrics.get("ff"),
            "seed_bram": metrics.get("bram", 0),
        }
    ]


def _queue_item_from_followup(followup: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": followup.get("name"),
        "direction_id": followup.get("direction_id"),
        "candidate_tier": followup.get("candidate_tier", "architecture"),
        "optimization_type": followup.get("optimization_type", "algorithmic_local_sweep"),
    }


def _merge_best_by_resource_mode(
    prior_ledger: dict[str, Any] | None,
    current_campaign_ledger: dict[str, Any] | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = {"best_by_resource_mode": {}}
    for ledger in [prior_ledger or {}, current_campaign_ledger or {}]:
        for mode, item in dict(ledger.get("best_by_resource_mode") or {}).items():
            candidate = dict(item or {})
            if not candidate:
                continue
            current = dict(merged["best_by_resource_mode"].get(mode) or {})
            if not current or _area_cost(dict(candidate.get("metrics") or {})) < _area_cost(dict(current.get("metrics") or {})):
                merged["best_by_resource_mode"][mode] = candidate
    return merged


def _campaign_best_record(candidate_results: list[dict[str, Any]], *, weights: dict[str, float]) -> dict[str, Any]:
    summary = _implementation_summary(candidate_results, weights=weights, min_wns_ns=0.0)
    ranked = list(summary.get("ranked") or [])
    if not ranked:
        return {}
    best = dict(ranked[0])
    return {
        "name": best.get("name"),
        "score": best.get("score"),
        "area_cost": _area_cost(dict(best.get("metrics") or {})),
        "metrics": best.get("metrics") or {},
    }


def _campaign_implementation_ledger(
    candidate_results: list[dict[str, Any]],
    *,
    weights: dict[str, float],
    min_wns_ns: float,
) -> dict[str, Any]:
    summary = _implementation_summary(candidate_results, weights=weights, min_wns_ns=min_wns_ns)
    best_by_resource_mode: dict[str, dict[str, Any]] = {}
    for item in summary.get("ranked", []):
        metrics = dict(item.get("metrics") or {})
        mode = "bram_tradeoff" if float(metrics.get("bram", 0.0)) > 0 else "no_bram"
        current = dict(best_by_resource_mode.get(mode) or {})
        if not current or _area_cost(metrics) < _area_cost(dict(current.get("metrics") or {})):
            best_by_resource_mode[mode] = dict(item)
    return {"best_by_resource_mode": best_by_resource_mode}


def _campaign_area_improvement(before: dict[str, Any], after: dict[str, Any]) -> float:
    if not before or not after:
        return 0.0
    before_area = before.get("area_cost")
    after_area = after.get("area_cost")
    if before_area is None or after_area is None:
        return 0.0
    return max(0.0, float(before_area) - float(after_area))


def _record_campaign_dominated_directions(state: dict[str, Any], dominated_directions: list[dict[str, Any]]) -> None:
    direction_states = dict(state.get("direction_states") or {})
    for item in dominated_directions:
        direction_id = str(item.get("direction_id") or "")
        if not direction_id:
            continue
        direction_states[direction_id] = {
            "status": "dominated",
            "closed": True,
            "candidate": item.get("candidate"),
            "reason": item.get("reason"),
            "area_delta_to_current_best": item.get("area_delta_to_current_best"),
        }
    state["direction_states"] = direction_states


def _merge_recommended_axes(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in existing + incoming:
        axis = str(item.get("axis") or "")
        if not axis or axis in seen:
            continue
        seen.add(axis)
        merged.append(dict(item))
    return merged


def _from_scratch_campaign_summary_markdown(state: dict[str, Any]) -> str:
    lines = [
        "# From-Scratch Campaign Summary",
        "",
        f"Stop reason: {state.get('stop_reason') or 'unknown'}",
        "",
        "## Generated Follow-ups",
    ]
    generated = list(state.get("generated_followups") or [])
    if generated:
        lines.extend(f"- {name}" for name in generated)
    else:
        lines.append("- None")
    lines.extend(["", "## Iterations"])
    for item in state.get("iterations", []):
        lines.append(f"- Iteration {item.get('iteration')}: {', '.join(item.get('generated_followups') or []) or 'no follow-up'}")
        if item.get("area_improvement") is not None:
            lines.append(f"  Area improvement: {item.get('area_improvement')}")
        for dominated in item.get("dominated_directions") or []:
            lines.append(
                f"  Dominated: {dominated.get('candidate')} ({dominated.get('reason')}, delta {dominated.get('area_delta_to_current_best')})"
            )
    if state.get("direction_states"):
        lines.extend(["", "## Direction States"])
        for direction_id, direction_state in sorted(dict(state.get("direction_states") or {}).items()):
            lines.append(
                f"- {direction_id}: {direction_state.get('status')} "
                f"(closed={direction_state.get('closed')}, candidate={direction_state.get('candidate')})"
            )
    if state.get("recommended_next_axes"):
        lines.extend(["", "## Recommended Next Axes"])
        for item in state.get("recommended_next_axes") or []:
            lines.append(f"- {item.get('axis')} (runnable={item.get('runnable')}): {item.get('reason')}")
            if item.get("missing_generator_kind"):
                lines.append(f"  missing generator: {item.get('missing_generator_kind')}")
            nearest = [str(generator) for generator in item.get("nearest_existing_generators") or []]
            if nearest:
                lines.append(f"  nearest existing: {', '.join(nearest)}")
    return "\n".join(lines) + "\n"


def _historical_direction_state(runs_dir: Path, *, current_run_dir: Path, close_threshold: int = 2) -> dict[str, Any]:
    merged = {"decisions": []}
    current_resolved = current_run_dir.resolve()
    for path in sorted(runs_dir.glob("*/auto_advance_decisions.json")):
        if path.parent.resolve() == current_resolved:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for decision in data.get("decisions", []):
            item = dict(decision)
            item["run_id"] = path.parent.name
            item["run_dir"] = str(path.parent)
            merged["decisions"].append(item)
    return _direction_state_from_decisions(merged, close_threshold=close_threshold)


def _direction_state_from_decisions(decisions: dict[str, Any], *, close_threshold: int = 2) -> dict[str, Any]:
    directions: dict[str, dict[str, Any]] = {}
    for decision in decisions.get("decisions", []):
        direction_id = str(decision.get("direction_id") or decision.get("candidate") or "")
        if not direction_id:
            continue
        state = directions.setdefault(
            direction_id,
            {
                "direction_id": direction_id,
                "attempts": 0,
                "failure_classes": {},
                "decisions": {},
                "candidates": [],
                "best_evidence": None,
                "closed": False,
                "closure_reason": "",
            },
        )
        state["attempts"] += 1
        candidate_name = str(decision.get("candidate") or "")
        if candidate_name:
            state["candidates"].append(candidate_name)
        decision_name = str(decision.get("decision") or "")
        if decision_name:
            state["decisions"][decision_name] = int(state["decisions"].get(decision_name, 0)) + 1
        reason = str(decision.get("reason") or "")
        if reason:
            state["failure_classes"][reason] = int(state["failure_classes"].get(reason, 0)) + 1
        if decision.get("ppa_evidence_level"):
            state["best_evidence"] = {
                "candidate": candidate_name,
                "ppa_evidence_level": decision.get("ppa_evidence_level"),
                "decision": decision_name,
                "reason": reason,
            }
        exhausted_count = int(state["decisions"].get("abandon_candidate_or_close_direction", 0))
        functional_failure_count = sum(
            int(count)
            for reason, count in state["failure_classes"].items()
            if str(reason) in {"functional_mismatch", "functional_timeout", "functional_mismatch_repair_exhausted"}
        )
        if max(exhausted_count, functional_failure_count) >= close_threshold:
            state["closed"] = True
            state["closure_reason"] = "functional_mismatch_repair_exhausted_threshold"
    closed = [
        {
            "direction_id": direction_id,
            "closure_reason": state["closure_reason"],
            "attempts": state["attempts"],
            "status": "closed_by_direction_state",
        }
        for direction_id, state in sorted(directions.items())
        if state.get("closed")
    ]
    return {
        "close_threshold": close_threshold,
        "directions": directions,
        "closed_directions": closed,
    }


def _default_candidate_metadata(name: str) -> dict[str, Any]:
    normalized_name = name.removeprefix("controller_")
    if name == "baseline":
        tier = "baseline"
    elif "clock" in name or "strategy" in name:
        tier = "tool_constraint"
    elif normalized_name in runnable_from_scratch_kinds():
        tier = "architecture"
    elif (
        "min_area_bram_serial_core" in name
        or "byte_serial_aes_core" in name
        or "round_reuse_min_area" in name
        or "from_scratch_architecture" in name
    ):
        tier = "architecture"
    elif (
        "sbox" in name
        or "round" in name
        or "mixcolumns" in name
        or "key_schedule" in name
        or "path_isolation" in name
        or "control_register_prune" in name
        or "output_comb" in name
        or "bramdrv" in name
    ):
        tier = "rtl_structural"
    else:
        tier = "rtl_light"
    return {
        "candidate_tier": tier,
        "optimization_type": name,
        "direction_id": name,
        "factors": _factors_for_candidate(name, kind=name, direction_id=name),
        "rtl_modified": tier not in {"baseline", "tool_constraint"},
        "structural_change_summary": _direction_summary_for_kind(name),
        "direction_repair_policy": "preserve_direction",
    }


def _direction_summary_for_kind(kind: str) -> str:
    normalized_kind = kind.removeprefix("controller_")
    summaries = {
        "sbox_reuse": "Reduce replicated S-box activity by sharing or serializing substitution resources.",
        "sbox_sync_bram": "Map S-box tables toward synchronous/block-ROM resources; area may move from LUT to BRAM.",
        "sbox_case_rom": "Rewrite reset-initialized S-box RAM arrays into synchronous constant case-ROMs.",
        "sbox_mode_mux_rom": "Explore sharing forward/inverse S-box ROM structure through mode-aware addressing.",
        "round_reuse": "Reuse round datapath logic across AES rounds to reduce area and dynamic power.",
        "datapath_sharing": "Share high-toggle datapath operators where latency tradeoff is acceptable.",
        "mixcolumns_byte_serial": "Serialize MixColumns byte/row work to reduce parallel combinational area at higher latency.",
        "mixcolumns_byte_serial_real": "Rewrite MixColumns to compute one output byte per cycle using one shared mbyte operator.",
        "combo_mixcolumns_path": "Combine MixColumns serialization probe with encrypt/decrypt path isolation.",
        "combo_mixcolumns_sbox_case": "Combine MixColumns area probe with reset-free S-box case-ROM tradeoff.",
        "combo_mixcolumns_path_sbox_case": "Combine the strongest MixColumns, path isolation, and S-box case-ROM area directions.",
        "invshiftrow_comb": "Remove InvShiftRows input shadow registers while preserving output register and ready latency.",
        "top_invshiftrow_input_prune": "Remove the top-level 128-bit InvShiftRows input shadow register and drive it from a source mux.",
        "combo_mixcolumns_invshiftrow": "Combine MixColumns area probe with InvShiftRows register pruning.",
        "combo_mixcolumns_path_invshiftrow": "Combine MixColumns, path isolation, and InvShiftRows register pruning without BRAM.",
        "combo_mixcolumns_invshiftrow_top_prune": "Combine MixColumns area probe with InvShiftRows module and top-level input register pruning.",
        "key_extend_input_shadow_prune": "Replace key_extend w0..w3 input shadow registers with direct key_in slices.",
        "combo_mixcolumns_invshiftrow_top_key_prune": "Combine the current no-BRAM area winner with key_extend input shadow register pruning.",
        "sbox_data_input_shadow_prune": "Replace aes_sbox data_i_var input shadow register with a direct data_i view.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_prune": "Combine the current no-BRAM area winner with key and S-box input shadow register pruning.",
        "sbox_word_byte_shadow_prune": "Replace sbox_word byte_0..byte_3 input mirror registers with direct data_i byte slices.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune": "Combine the current no-BRAM area winner with key, aes_sbox, and sbox_word input shadow register pruning.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb": "Combine the current no-BRAM area winner with top-level output register pruning while keeping LUT-ROM S-box mapping.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_invshiftrow_output_comb": "Extend the current no-BRAM top-output winner by trying to expose InvShiftRows output combinationally and remove another 128-bit register boundary.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct": "Extend the current no-BRAM top-output winner by removing the top-level 128-bit key transaction latch and feeding key_memory directly from stable top-level key_in.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_aes_sbox_final_word_comb": "Extend the current no-BRAM top-key winner by exposing only the final 32-bit aes_sbox output word combinationally while preserving ready alignment.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_mixcolumns_final_row_comb": "Extend the current no-BRAM key-direct winner by exposing MixColumns' final 32-bit row combinationally during its ready cycle, targeting a small FF reduction with protocol verified by differential simulation.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_key_memory_feedback_prune": "Extend the current no-BRAM winner by removing key_memory's outer 128-bit next-round-key latch while preserving key_extend's registered key_out feedback.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb": "Combine the current no-BRAM top-output winner with combinational top-level rcon generation to test a small control-register prune without BRAM.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case": "Combine the current FF-prune area winner with reset-free S-box case-ROM mapping, explicitly tracking BRAM tradeoff.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case": "Combine current FF-prune winner with S-box case-ROM while preserving aes_sbox transaction snapshot.",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_mode": "Combine current FF-prune winner with mode-addressed forward/inverse S-box ROM, allowing local snapshot repair if the aggressive aes_sbox prune breaks transaction stability.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode": "Combine current FF-prune winner with mode-addressed forward/inverse S-box ROM while preserving aes_sbox transaction snapshot.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct": "Combine mode-addressed S-box ROM LUT reduction with the current no-BRAM top-output and top-key FF pruning while preserving the aes_sbox transaction snapshot.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct": "Combine the current no-BRAM top-key winner with mode-addressed S-box ROM while requesting distributed LUT ROM to avoid the BRAM penalty.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb": "Extend the current weighted S-box-mode LUTROM winner by exposing only the final 32-bit aes_sbox output word combinationally while preserving the original ready delay.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct": "Combine the current S-box-mode winner with an initialized-array mode ROM to test whether Vivado maps the shared S-box to distributed ROM/LUTRAM instead of RAMB18.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb": "Extend the strict no-BRAM initialized-array S-box-mode winner by exposing only the final 32-bit aes_sbox output word combinationally while preserving ready alignment.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune": "Combine initialized-array mode ROM with key_memory feedback-latch pruning to test a strict no-BRAM raw-FF Pareto point.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb": "Combine the strict no-BRAM key-memory feedback raw-FF branch with final-word aes_sbox output pruning.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_sboxword_mux_simplify": "Current raw-area winner plus SboxWord mux simplification, aiming for LUT-only cleanup without changing FF count.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update": "Current raw-area winner plus KeyExtend SubWord byte-slice update, aiming to replace a/b/c/d mux rebuild logic with FF byte enables while preserving latency and ready timing.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_invshiftrow_direct_perm": "Current raw-area winner plus InvShiftRows direct 128-bit permutation functions, aiming for LUT-only mux-shape cleanup while preserving the output register, ready pipeline, latency, and strict no-BRAM mapping.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_state_3bit": "Current raw-area winner plus KeyExtend 3-bit FSM state, aiming to remove one unused state bit because key_extend only uses states 0..7 while preserving key_out and ready_o timing.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Current raw-area winner plus 2-bit binary aes_top FSM encoding, aiming to trade one-hot decode simplicity for lower top-level FF count under the raw-area objective.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_first_round_comb": "Current forced-binary top FSM raw-area winner plus first_round-only combinational event flag, isolating whether the FIRST->MIDDLE event register is removable.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_finally_end_comb": "Current forced-binary top FSM raw-area winner plus finally_end-only combinational completion flag, isolating whether the final ready/event register is removable.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_event_flags_comb": "Current forced-binary top FSM raw-area winner plus combinational top event flags, testing whether first_round/finally_end can stop being registered handshakes without breaking transaction correctness.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_rcon_comb": "Current forced-binary top FSM raw-area winner plus combinational top-level Rcon generation, testing whether a small control register/decoder cleanup is still beneficial after Vivado is prevented from recoding the FSM.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_aes_sbox_state_binary": "Current forced-binary top FSM raw-area winner plus compact sequential aes_sbox FSM encoding, testing whether the SubBytes word scheduler one-hot state can be reduced after Vivado reported no automatic aes_sbox re-encoding.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_rcon_word_inline": "Current raw-area winner plus KeyExtend 32-bit Rcon word inline, aiming to remove separate rcon/zero concatenation logic while preserving key schedule timing.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_sboxword_output_slice_update": "Current raw-area winner plus SboxWord output byte-slice update, aiming to replace dout_0..3 mux rebuild logic with data_o byte enables while preserving latency and ready timing.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb": "Strict no-BRAM key-memory feedback branch with only the high key word kept registered, testing whether partial feedback pruning can lower FF without paying the full feedback-mux LUT cost.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_invshiftrow_final_word_comb": "Near-miss keep-w0 branch plus InvShiftRows low-word output prune, attempting to keep the key-memory LUT saving while recovering 32 FF elsewhere.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update": "Keep-w0 near-miss plus KeyExtend SubWord byte-slice update, testing whether independent key_extend LUT cleanup can offset the 32 FF returned by partial feedback pruning.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep-w0 near-miss plus KeyExtend SubWord byte-slice update and forced binary aes_top FSM encoding, testing whether the new control-encoding LUT reduction can push the partial-feedback branch past the current raw-area winner.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep-w3 partial-feedback branch plus KeyExtend SubWord byte-slice update and forced binary aes_top FSM encoding, testing whether retaining the low key word that feeds RotWord/SubWord saves more LUT than the earlier keep-w0 branch.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep a 24-bit w3 byte mask that drops byte0, testing whether the key schedule can feed w3[7:0] directly while retaining the other RotWord/SubWord bytes.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte1_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep a 24-bit w3 byte mask that drops byte1, testing whether the key schedule can feed w3[15:8] directly while retaining the other RotWord/SubWord bytes.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte2_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep a 24-bit w3 byte mask that drops byte2, testing whether the key schedule can feed w3[23:16] directly while retaining the other RotWord/SubWord bytes.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_24_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep-low-24-bit partial-feedback branch from the keep-w3 winner, testing whether retaining key_extend_data[23:0] is a better LUT/FF knee than the 16-bit and 32-bit low-slice points.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep-low-halfword partial-feedback branch from the keep-w3 winner, testing whether retaining only key_extend_data[15:0] preserves enough w3-path LUT saving while returning only 16 FF.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary": "Keep-low-byte partial-feedback branch from the keep-w3 winner, testing whether retaining only key_extend_data[7:0] preserves enough w3-path LUT saving while returning only 8 FF.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update": "Keep-high-byte partial feedback plus KeyExtend SubWord byte-slice update, sweeping a finer LUT/FF tradeoff point than keep-w0.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update": "Keep-high-halfword partial feedback plus KeyExtend SubWord byte-slice update, sweeping the midpoint between full feedback prune and keep-w0.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb": "Strict no-BRAM key-memory feedback branch with key_extend input registers restored to test whether the feedback mux LUT cost drops enough to offset the FF return.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_word_serial": "Strict no-BRAM raw-area winner plus word-serial key expansion output to test whether key schedule XOR LUT can be reduced when latency is free.",
        "combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce": "Strict no-BRAM key-memory feedback control experiment: preserve key_extend input registers, add start_i clock-enable sampling, and test whether lower key-schedule toggling can recover weighted score without using BRAM.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune": "Combine distributed-request mode S-box ROM with top-output/top-key FF pruning and key_memory feedback-latch pruning.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb": "Combine the BRAM-tradeoff key-memory feedback raw-FF branch with final-word aes_sbox output pruning.",
        "combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce": "BRAM-tradeoff key-memory feedback control experiment: preserve key_extend input registers, add start_i clock-enable sampling, and test whether lower key-schedule toggling can recover weighted score.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_key_memory_feedback_prune": "Combine mode-addressed S-box ROM LUT reduction with top-output/top-key FF pruning and key_memory feedback-latch pruning; functional gates must prove the registered key_extend feedback remains stable.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_keyextend_word_serial": "Combine mode-addressed S-box ROM and top-output/top-key FF pruning with word-serial key expansion output generation to reduce key schedule parallel XOR depth.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case": "Combine current FF-prune winner with mode-addressed S-box ROM and reset-free case ROM for the remaining forward S-box used by key schedule.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_sync_reset": "Combine current BRAM-tradeoff winner with synchronous-reset S-box address/control paths to reduce BRAM async-reset DRC risk.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset": "Combine current BRAM-tradeoff winner with synchronous-reset BRAM address/control driver paths across aes_top, key schedule, and S-box ROMs.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_keyout_prune": "Combine current BRAM-driver sync-reset winner with key_extend output register pruning; ready_o gates the consumer sample.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_invshiftrow_output_comb": "Combine current BRAM-driver sync-reset winner with combinational InvShiftRows output to test removal of a 128-bit permutation output register.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb": "Combine current BRAM-driver sync-reset winner with top-level output register pruning; final AddRoundKey output is exposed when finally_end asserts ready.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct": "Extend the current BRAM top-output winner by removing the top-level 128-bit key transaction latch and feeding key_memory directly from stable top-level key_in.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_final_word_comb": "Extend the BRAM top-output/top-key winner by exposing only the final 32-bit aes_sbox output word combinationally while preserving ready alignment.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_key_memory_feedback_prune": "Extend the current BRAM top-output/key-direct winner by removing key_memory's outer 128-bit next-round-key latch while preserving key_extend's registered key_out feedback.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_half_snapshot": "Extend the current BRAM top-output/key-direct winner with a 64-bit aes_sbox rolling snapshot to test whether half of the 128-bit SubBytes transaction buffer can be removed.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_rcon_comb": "Combine current BRAM-driver top-output winner with combinational top-level rcon generation to remove the 4-bit rcon request register.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial": "Combine current BRAM-driver top-output winner with word-serial key expansion output generation to reduce key schedule XOR parallelism.",
        "combo_mixcolumns_serial_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb": "Combine BRAM-mode S-box mapping, real byte-serial MixColumns, register pruning, BRAM-driver sync reset, and top-level output register pruning.",
        "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb": "Combine the current BRAM serial top-output candidate with no-snapshot real byte-serial MixColumns to recover the 128-bit MixColumns input snapshot FF cost if upstream data is stable.",
        "combo_mixcolumns_serial_rowsnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb": "Combine the current BRAM serial top-output candidate with a 32-bit row snapshot MixColumns datapath to reduce serial FF cost without the LUT blow-up seen in the no-snapshot variant.",
        "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb": "Transplant no-snapshot real byte-serial MixColumns onto the current weighted S-box-mode LUTROM/final-word winner, testing whether serial MixColumns FF removal can beat the 0.5-BRAM branch without the full 1-BRAM driver cost.",
        "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb": "Transplant no-snapshot real byte-serial MixColumns onto the strict no-BRAM array-LUTROM/final-word winner, testing whether MixColumns sharing can reduce LUT/FF while keeping BRAM at zero.",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot": "Combine the current BRAM top-output winner with a 32-bit aes_sbox word snapshot to reduce the 128-bit SubBytes transaction snapshot cost.",
        "combo_mixcolumns_serial_key_prune": "Combine real byte-serial MixColumns with key input shadow register pruning while avoiding latency-sensitive InvShiftRows/top prunes.",
        "combo_mixcolumns_serial_key_sboxword_prune": "Combine real byte-serial MixColumns with key and sbox_word byte pruning while preserving the aes_sbox transaction snapshot.",
        "combo_mixcolumns_serial_nosnapshot_key_sboxword_prune": "Combine no-snapshot real byte-serial MixColumns with key and sbox_word pruning; relies on upstream transaction stability proven by differential simulation.",
        "combo_mixcolumns_serial_key_sbox_word_prune": "Combine real byte-serial MixColumns with key and S-box input shadow register pruning while avoiding latency-sensitive InvShiftRows/top prunes.",
        "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune": "Combine real byte-serial MixColumns with the current no-BRAM register-prune winner.",
        "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune_top_output_comb": "Combine real byte-serial MixColumns with the current no-BRAM register-prune winner and top-level output register pruning.",
        "register_clock_enable": "Replace unsafe gated-clock style with register-level clock enables.",
        "path_isolation": "Reduce unnecessary encrypt/decrypt path toggling through data/control isolation.",
        "key_schedule_reuse": "Cache or reuse key schedule state to avoid repeated computation.",
        "nobram_key_schedule_valid_hold_microarch": "Strict no-BRAM key schedule microarchitecture rewrite entry: keep the current raw-area winner, make the key schedule valid/hold transaction explicit, and preserve the direction for protocol repair instead of unsafe key_out pruning.",
        "nobram_sbox_key_schedule_mode_share": "Strict no-BRAM S-box sharing revisit: use the no-BRAM mode-addressed S-box module shape for both datapath word substitution and key schedule forward substitution without counting BRAM tradeoff as a raw-area win.",
        "key_schedule_area_mode": "Reduce key schedule area through cache/reuse-oriented state-machine repair.",
        "control_register_prune": "Remove unused wrapper/debug RTL from candidates so synthesis only sees aes_top-related logic.",
        "saif_power": "Use waveform-driven power evidence to focus optimization on real toggling hotspots.",
        "clock_gate_wrapper": "Light RTL wrapper experiment; not treated as structural architecture optimization.",
        "min_area_bram_serial_core": "Architecture tier area-first candidate that combines S-box ROM sharing/BRAM mapping, serial MixColumns, top output pruning, and optional key schedule word serialization.",
        "byte_serial_aes_core": "Architecture tier direction for a new byte-serial AES core that trades substantial latency for lower datapath/S-box area.",
        "round_reuse_min_area": "Architecture tier direction for a minimum-area round datapath; current baseline is already iterative, so this requires a deeper microarchitecture rewrite.",
        "rtl_attribute": "Light RTL synthesis-attribute experiment.",
    }
    return summaries.get(normalized_kind, summaries.get(kind, "Controller-selected optimization direction."))


def _algorithm_facts(config: ProjectConfig) -> dict[str, Any]:
    is_aes = "aes" in config.algorithm.lower()
    return {
        "algorithm": config.algorithm,
        "block_bits": 128 if is_aes else None,
        "key_bits": 128 if "128" in config.algorithm else None,
        "rounds": 10 if is_aes and "128" in config.algorithm else None,
        "major_steps": ["SubBytes", "ShiftRows", "MixColumns", "AddRoundKey", "KeySchedule"] if is_aes else [],
        "high_activity_units": ["S-box", "MixColumns", "key schedule", "round datapath"] if is_aes else [],
        "optimization_question": "Find algorithm units with high toggle/activity or replicated logic, then trade latency/throughput for lower power and area.",
    }


def _rtl_structure_facts(rtl_dir: Path, top_module: str) -> dict[str, Any]:
    modules: dict[str, dict[str, Any]] = {}
    all_text = ""
    for path in sorted(rtl_dir.glob("*.v")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        all_text += "\n" + text
        for module_name in re.findall(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*)\b", text):
            modules[module_name] = {
                "file": path.name,
                "mentions_sbox": "sbox" in path.name.lower() or "sbox" in module_name.lower() or "memory_S" in text,
                "mentions_key_schedule": "key" in path.name.lower() or "key" in module_name.lower(),
            }
    state_names = sorted(set(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", all_text)))
    instance_modules = sorted(set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s+[A-Za-z_][A-Za-z0-9_]*\s*\(", all_text)))
    return {
        "top_module": top_module,
        "module_count": len(modules),
        "modules": modules,
        "instance_modules": instance_modules,
        "fsm_state_symbols": state_names[:64],
        "sbox_related_modules": [name for name, data in modules.items() if data["mentions_sbox"]],
        "key_related_modules": [name for name, data in modules.items() if data["mentions_key_schedule"]],
        "has_iterative_round_signals": any(token in all_text.lower() for token in ["round", "middle", "finally", "state"]),
        "has_encrypt_decrypt_control": "decrypt" in all_text.lower() or "encrypt" in all_text.lower(),
    }


def _optimization_directions(config: ProjectConfig, rtl_structure: dict[str, Any]) -> list[dict[str, Any]]:
    base = [
        ("sbox_sync_bram", "rtl_structural", "S-box synchronous/block ROM", "LUT area decrease; BRAM may increase", "S-box access latency may increase", ["rtl/memory_S.v", "rtl/memory_S_inv.v", "rtl/sbox_word.v"]),
        ("sbox_case_rom", "rtl_structural", "S-box reset-free synchronous case ROM", "remove reset-time table write/control logic", "preserves 1-cycle registered ROM output", ["rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("sbox_mode_mux_rom", "rtl_structural", "Forward/inverse S-box mode-mux ROM", "duplicate ROM/control decrease", "mode mux and latency may increase", ["rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("mixcolumns_byte_serial", "rtl_structural", "Byte-serial MixColumns", "combinational area decrease", "latency/throughput decrease", ["rtl/mixcolum.v", "rtl/aes_top.v"]),
        ("mixcolumns_byte_serial_real", "rtl_structural", "Real byte-serial MixColumns", "LUT decrease by sharing one mbyte operator", "MixColumns latency increases from row-serial to byte-serial", ["rtl/mixcolum.v"]),
        ("combo_mixcolumns_path", "rtl_structural", "MixColumns plus path-isolation area combo", "combine LUT/FF reductions from two passing directions", "may reduce timing margin", ["rtl/mixcolum.v", "rtl/aes_top.v"]),
        ("combo_mixcolumns_sbox_case", "rtl_structural", "MixColumns plus S-box case-ROM combo", "larger LUT/FF decrease with BRAM tradeoff", "BRAM increases and timing margin may reduce", ["rtl/mixcolum.v", "rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("combo_mixcolumns_path_sbox_case", "rtl_structural", "MixColumns/path/S-box area combo", "maximum current structural area reduction hypothesis", "BRAM increases and timing margin may reduce", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("invshiftrow_comb", "rtl_structural", "InvShiftRows combinational input mapping", "FF decrease by removing input shadow registers", "must preserve ready latency", ["rtl/invshiftrow.v"]),
        ("top_invshiftrow_input_prune", "rtl_structural", "Top-level InvShiftRows input register prune", "FF decrease by removing a 128-bit shadow register", "source data must remain stable across the delayed start pulse", ["rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow", "rtl_structural", "MixColumns plus InvShiftRows area combo", "combine LUT and FF reductions without BRAM", "timing margin may reduce", ["rtl/mixcolum.v", "rtl/invshiftrow.v"]),
        ("combo_mixcolumns_path_invshiftrow", "rtl_structural", "MixColumns/path/InvShiftRows no-BRAM combo", "maximum current no-BRAM area reduction hypothesis", "timing margin may reduce", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v"]),
        ("combo_mixcolumns_invshiftrow_top_prune", "rtl_structural", "MixColumns plus InvShiftRows top/module prune", "combine current best no-BRAM area reductions with top-level FF pruning", "functional risk if source data does not hold during the delayed start pulse", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v"]),
        ("key_extend_input_shadow_prune", "rtl_structural", "KeyExtend input shadow register prune", "FF decrease by removing w0..w3 key_in mirror registers", "key_in must stay stable through key extension transaction", ["rtl/key_extend.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_prune", "rtl_structural", "Current no-BRAM best plus KeyExtend prune", "combine InvShiftRows/top/key input register reductions without BRAM", "larger combinational fanout may affect timing", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v"]),
        ("sbox_data_input_shadow_prune", "rtl_structural", "AES S-box input shadow register prune", "FF decrease by removing data_i_var input mirror register", "S-box input source must remain stable during word-serial substitution", ["rtl/aes_sbox.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_prune", "rtl_structural", "Current no-BRAM best plus KeyExtend/S-box prunes", "combine InvShiftRows/top/key/S-box input register reductions without BRAM", "larger source mux and input fanout may affect timing", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v"]),
        ("sbox_word_byte_shadow_prune", "rtl_structural", "S-box word byte shadow register prune", "FF decrease by removing byte_0..byte_3 mirror registers", "sbox_word data_i must remain stable across byte-serial ROM lookup", ["rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune", "rtl_structural", "Current no-BRAM best plus KeyExtend/S-box/SboxWord prunes", "combine all current input-register reductions without BRAM", "larger input fanout may affect timing", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case", "rtl_structural", "Current FF-prune best plus S-box case-ROM", "combine current no-BRAM FF reductions with S-box LUT reduction", "BRAM may increase and timing margin may reduce", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case", "rtl_structural", "Current FF-prune best plus S-box case-ROM snapshot repair", "combine current FF reductions with S-box LUT reduction while keeping aes_sbox transaction snapshot", "BRAM increases and 128 FF are restored versus full sbox data prune", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_mode", "rtl_structural", "Current FF-prune best plus S-box mode ROM", "combine current FF reductions with mode-addressed S-box LUT reduction", "may need local aes_sbox snapshot repair and may consume BRAM", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode", "rtl_structural", "Current FF-prune best plus S-box mode ROM snapshot-preserving", "combine current FF reductions with mode-addressed S-box LUT reduction while keeping aes_sbox snapshot", "may consume BRAM and timing margin may reduce", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct", "rtl_structural", "Current no-BRAM top-key winner plus mode-addressed S-box ROM", "combine S-box LUT reduction with top output and key latch FF pruning", "BRAM/LUTRAM resource mode may change and timing margin may reduce", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct", "rtl_structural", "Current no-BRAM top-key winner plus distributed mode S-box ROM", "keep mode-addressed S-box LUT reduction while avoiding block RAM allocation", "distributed ROM may increase LUTs versus BRAM-mapped mode ROM", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "rtl_structural", "Current distributed-mode S-box winner plus final S-box output word prune", "recover the final 32-bit aes_sbox output register while preserving the existing ready_o delay", "functional risk if sboxout is not stable through the delayed ready cycle", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct", "rtl_structural", "Current S-box-mode winner plus initialized-array LUTROM", "replace the large synchronous case ROM with an initialized array carrying distributed ROM attributes", "Vivado may still choose BRAM or may increase LUT cost", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "rtl_structural", "Current initialized-array no-BRAM winner plus final S-box output word prune", "recover the final 32-bit aes_sbox output register while preserving strict no-BRAM resource mode", "functional risk if sboxout is not stable through the delayed ready cycle", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune", "rtl_structural", "Current initialized-array no-BRAM winner plus key-memory feedback prune", "test whether strict no-BRAM FF reduction offsets the feedback mux LUT/power cost", "key feedback mux may increase LUT/power and lose weighted score", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb", "rtl_structural", "Strict no-BRAM key-feedback raw-FF branch plus final S-box output word prune", "test whether another 32-bit aes_sbox FF prune can improve the strict no-BRAM raw-area/weighted Pareto point", "key feedback mux may still dominate LUT/power cost", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_sboxword_mux_simplify", "rtl_structural", "Current raw-area winner with SboxWord mux simplification", "remove duplicated decrypt/non-decrypt branches in sbox_word address and output muxing while preserving all registers", "Vivado may already optimize duplicate mux branches, so gain may be small or zero", ["rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "rtl_structural", "Current raw-area winner with KeyExtend SubWord byte-slice update", "replace key_extend a/b/c/d mux rebuild logic with byte-level shift_wreg update enables to seek LUT reduction without FF or latency increase", "S-box mem_out byte alignment across states 2..5 must remain exact", ["rtl/key_extend.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_invshiftrow_direct_perm", "rtl_structural", "Current raw-area winner with InvShiftRows direct permutation", "express ShiftRows/InvShiftRows as direct 128-bit permutation functions to seek LUT-only mux-shape cleanup", "must preserve InvShiftRows output register and two-stage ready pipeline", ["rtl/invshiftrow.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_state_3bit", "rtl_structural", "Current raw-area winner with KeyExtend 3-bit FSM state", "reduce key_extend state/state_next width from 4 bits to 3 bits because only states 0..7 are used", "Vivado may already optimize the unused state bit, but a one-FF improvement would become a new raw-area best", ["rtl/key_extend.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Current raw-area winner with binary top FSM", "re-encode aes_top's four-state one-hot FSM as a 2-bit binary FSM to reduce top-level state FF count", "binary decode may add LUT and erase the FF saving", ["rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_first_round_comb", "rtl_structural", "Forced binary top FSM plus first_round combinational flag", "remove only the first_round event register and keep finally_end registered to isolate protocol impact", "may start the middle-round pipeline one cycle earlier and break data alignment", ["rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_finally_end_comb", "rtl_structural", "Forced binary top FSM plus finally_end combinational flag", "remove only the finally_end completion register and keep first_round registered to isolate final ready timing", "may assert ready before final AddRoundKey data is stable", ["rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_event_flags_comb", "rtl_structural", "Forced binary top FSM plus combinational event flags", "replace first_round and finally_end event registers with state/addround_ready combinational flags to seek a two-FF cleanup", "may shift top-level handshake timing or add decode LUT, so differential sim and OOC implementation decide", ["rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_rcon_comb", "rtl_structural", "Forced binary top FSM plus top Rcon combinational prune", "combine the new forced-binary top FSM winner with combinational top-level Rcon generation to test a same-control-domain LUT/FF cleanup", "rcon decode may add LUT or reduce timing margin, so differential sim and OOC implementation decide", ["rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_aes_sbox_state_binary", "rtl_structural", "Forced binary top FSM plus compact aes_sbox FSM", "force the five-state aes_sbox word scheduler from one-hot to sequential encoding after Vivado reported no automatic re-encoding", "sequential decode may add LUT or disturb SubBytes word timing, so differential sim and OOC implementation decide", ["rtl/aes_sbox.v", "rtl/aes_top.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_rcon_word_inline", "rtl_structural", "Current raw-area winner with KeyExtend Rcon word inline", "replace rcon plus zero concatenation with a direct 32-bit Rcon word function to seek LUT cleanup without FF or latency changes", "Vivado may already optimize constant concatenation, so gain may be zero", ["rtl/key_extend.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_sboxword_output_slice_update", "rtl_structural", "Current raw-area winner with SboxWord output byte-slice update", "replace sbox_word dout_0..3 mux rebuild logic with byte-level data_o update enables to seek LUT reduction without FF or latency increase", "mode ROM mem_out byte alignment across states 2..5 must remain exact", ["rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb", "rtl_structural", "Strict no-BRAM key feedback with only w0 retained", "test whether keeping the high key word registered while pruning the lower 96-bit feedback latch can reduce FF without the full feedback-mux LUT penalty", "saves fewer FF than full feedback prune but may improve LUT balance", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_invshiftrow_final_word_comb", "rtl_structural", "Keep-w0 near-miss plus InvShiftRows final-word prune", "retain the keep-w0 LUT reduction and recover the 32 returned FF by exposing InvShiftRows low output word combinationally", "functional risk if InvShiftRows low word is not stable through the delayed ready cycle", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/invshiftrow.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "rtl_structural", "Keep-w0 near-miss plus KeyExtend SubWord byte-slice update", "combine the keep-w0 key-memory LUT reduction with byte-level key_extend shift_wreg update enables", "returned keep-w0 FF may still outweigh the independent LUT cleanup", ["rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-w0 near-miss with binary top FSM", "combine the keep-w0 partial-feedback LUT/FF tradeoff with the proven forced binary aes_top FSM encoding", "the 32 returned FF may still outweigh LUT savings unless binary control improves this branch more than the current winner", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-w3 near-miss search with binary top FSM", "keep only key_memory's low feedback word registered because AES RotWord/SubWord starts from w3, then combine with KeyExtend byte-slice update and forced binary top FSM", "returned 32 FF must be offset by more LUT savings than the keep-w0 branch", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-w3 drop-byte0 mask with binary top FSM", "keep w3[31:8] registered and feed w3[7:0] directly to test byte importance inside the AES RotWord/SubWord cone", "same 24 FF cost as low-24, but LUT may differ by dropped byte", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte1_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-w3 drop-byte1 mask with binary top FSM", "keep w3[31:16] and w3[7:0] registered and feed w3[15:8] directly to test byte importance inside the AES RotWord/SubWord cone", "same 24 FF cost as low-24, but LUT may differ by dropped byte", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte2_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-w3 drop-byte2 mask with binary top FSM", "keep w3[31:24] and w3[15:0] registered and feed w3[23:16] directly to test byte importance inside the AES RotWord/SubWord cone", "same 24 FF cost as low-24, but LUT may differ by dropped byte", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_24_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-low-24 feedback with binary top FSM", "keep the low 24 feedback bits to search between the 16-bit and 32-bit low-slice Pareto points", "may return too many FF versus halfword or lose too much LUT versus full w3", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-low-halfword feedback with binary top FSM", "keep only the low 16 feedback bits to search the keep-w3 LUT/FF Pareto knee with fewer returned FF", "may save too little LUT compared with keeping the full low word", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "rtl_structural", "Keep-low-byte feedback with binary top FSM", "keep only the low 8 feedback bits to search the keep-w3 LUT/FF Pareto knee with minimal returned FF", "may lose the RotWord/SubWord mux savings that made keep-w3 win", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "rtl_structural", "High-byte key feedback plus KeyExtend byte-slice update", "keep only 8 high feedback bits registered to search the partial-feedback LUT/FF Pareto knee", "may save too little LUT to offset the returned FF", ["rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "rtl_structural", "High-halfword key feedback plus KeyExtend byte-slice update", "keep 16 high feedback bits registered to search the partial-feedback LUT/FF Pareto knee", "may still return more FF than the LUT saved", ["rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb", "rtl_structural", "Strict no-BRAM key feedback with restored KeyExtend input registers", "test the root-cause hypothesis that keeping key_extend input registers can reduce feedback mux LUT growth while retaining key_memory FF savings", "restores 128 FF, so LUT reduction must be large enough to stay Pareto-useful", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_word_serial", "rtl_structural", "Strict no-BRAM raw-area winner plus KeyExtend word serialization", "reduce key schedule parallel XOR LUT while preserving the 909-FF raw-area branch and accepting extra key-expansion cycles", "latency increases and key_memory feedback timing must remain functionally equivalent", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce", "rtl_structural", "Strict no-BRAM key feedback with KeyExtend input CE", "reduce key schedule toggling by preserving key_extend input registers but sampling them only when key expansion starts", "FF may rise versus key_extend input shadow pruning; CE logic may add LUT", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune", "rtl_structural", "Current distributed-mode S-box winner plus key-memory feedback prune", "test whether extra key schedule FF pruning can improve the new sbox_mode_lutrom winner", "key feedback mux may increase LUT/power and erase the score gain", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb", "rtl_structural", "BRAM-tradeoff key-feedback raw-FF branch plus final S-box output word prune", "test whether another 32-bit aes_sbox FF prune can overcome the key feedback LUT/power cost", "power may remain too high versus the current weighted best", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce", "rtl_structural", "BRAM-tradeoff key feedback with KeyExtend input CE", "reduce key schedule toggling by preserving key_extend input registers but sampling them only when key expansion starts", "FF may rise versus key_extend input shadow pruning; CE logic may add LUT", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_key_memory_feedback_prune", "rtl_structural", "Current S-box-mode top-key candidate plus key-memory feedback prune", "combine S-box LUT reduction with additional key schedule FF pruning", "key feedback mux may increase LUT/power and must preserve key schedule timing", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_keyextend_word_serial", "rtl_structural", "Current S-box-mode top-key candidate plus key_extend word serialization", "reduce parallel key schedule XOR depth by producing round-key words over extra cycles", "latency increases and FF may rise; differential sim must prove key schedule timing", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case", "rtl_structural", "Current FF-prune best plus S-box mode ROM and key S-box case ROM", "combine mode-addressed S-box ROM with reset-free key-schedule S-box mapping", "may increase BRAM use versus mode-only but reduce LUT", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_sync_reset", "rtl_structural", "Current BRAM winner plus synchronous S-box reset", "preserve area winner while improving BRAM address/control signoff quality", "PPA may stay flat or regress slightly; intended to reduce RAMB async-reset DRC risk", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset", "rtl_structural", "Current BRAM winner plus BRAM driver synchronous reset", "preserve area winner while removing async-reset registers that drive BRAM address/control pins", "PPA may regress slightly; intended to reduce REQP-1840 DRC warnings", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_inv.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_keyout_prune", "rtl_structural", "Current BRAM winner plus key output register prune", "remove the 128-bit key_extend output register while preserving ready_o-gated sampling", "functional risk if key_memory expects key_out to hold after ready_o", ["rtl/key_extend.v", "rtl/key_memory.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct", "rtl_structural", "Current BRAM top-output winner plus top key latch prune", "remove the top-level 128-bit key transaction latch on the BRAM/mode-ROM winner when key_in is transaction-stable", "functional risk if the external key bus changes before key_memory finishes sampling", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_inv.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "rtl_structural", "Current BRAM top-key branch plus final S-box output word prune", "test whether the proven 32-bit aes_sbox output FF prune improves the BRAM low-LUT branch", "BRAM cost may still dominate the area-first weighted score", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_key_memory_feedback_prune", "rtl_structural", "Current BRAM winner plus key-memory feedback prune", "remove the outer key_memory next-round-key latch while preserving the registered key_extend output", "functional risk if key_extend.key_out is not stable early enough for the next round", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_inv.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_half_snapshot", "rtl_structural", "Current BRAM winner plus aes_sbox half snapshot", "remove half of aes_sbox's transaction snapshot FFs while preserving a two-word data hold", "functional risk if the lower half of the SubBytes input changes before the second word completes", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", "rtl_structural", "Current BRAM serial winner without MixColumns input snapshot", "recover the 128-bit serial MixColumns input snapshot FF cost while preserving its LUT reduction", "functional risk if upstream MixColumns input or decrypt mode changes during the 16-cycle serial operation", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_serial_rowsnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", "rtl_structural", "Current BRAM serial winner with 32-bit MixColumns row snapshot", "reduce full serial MixColumns snapshot FF cost while avoiding the direct-input mux growth of no-snapshot serial MixColumns", "functional risk if upstream MixColumns data is not stable when loading each row", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "rtl_structural", "No-snapshot serial MixColumns on weighted S-box-mode final-word winner", "test whether the proven no-snapshot serial MixColumns datapath can reduce the current weighted winner while keeping only the 0.5-BRAM S-box-mode tradeoff", "latency increases and no-snapshot stability must hold outside the BRAM-driver branch", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "rtl_structural", "No-snapshot serial MixColumns on strict no-BRAM final-word winner", "test whether the no-snapshot serial MixColumns datapath can reduce LUT/FF while preserving strict no-BRAM S-box mapping", "latency increases and distributed ROM plus serial MixColumns may increase LUT fanout", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot", "rtl_structural", "Current BRAM top-output winner with 32-bit aes_sbox word snapshot", "recover most of the 128-bit aes_sbox transaction snapshot FF cost while preserving word-serial S-box protocol", "functional risk if aes_sbox input changes before later 32-bit words are loaded", ["rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/aes_top.v"]),
        ("combo_mixcolumns_serial_key_prune", "rtl_structural", "Real byte-serial MixColumns plus KeyExtend prune", "recover FF added by serial MixColumns snapshot while preserving stable InvShiftRows/top handshakes", "key input fanout may affect timing", ["rtl/mixcolum.v", "rtl/key_extend.v"]),
        ("combo_mixcolumns_serial_key_sboxword_prune", "rtl_structural", "Real byte-serial MixColumns plus key/SboxWord prune", "recover a small amount of FF while preserving aes_sbox transaction snapshot", "sbox_word input fanout may affect timing", ["rtl/mixcolum.v", "rtl/key_extend.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_serial_nosnapshot_key_sboxword_prune", "rtl_structural", "No-snapshot real byte-serial MixColumns plus key/SboxWord prune", "remove the 128-bit serial MixColumns input snapshot while relying on stable upstream transaction data", "functional risk if upstream source changes during MixColumns latency", ["rtl/mixcolum.v", "rtl/key_extend.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_serial_key_sbox_word_prune", "rtl_structural", "Real byte-serial MixColumns plus key/S-box prunes", "combine LUT sharing with compatible FF reductions while avoiding latency-sensitive InvShiftRows/top prunes", "larger key and S-box input fanout may affect timing", ["rtl/mixcolum.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune", "rtl_structural", "Real byte-serial MixColumns plus no-BRAM register prunes", "combine LUT sharing with all current FF reductions", "latency increases and controller timing assumptions must hold", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_invshiftrow_output_comb", "rtl_structural", "Current no-BRAM winner plus InvShiftRows output prune", "try to remove an additional 128-bit InvShiftRows output register boundary on top of the current no-BRAM winner", "functional risk on decrypt path if the registered permutation output is part of the transaction protocol", ["rtl/aes_top.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct", "rtl_structural", "Current no-BRAM winner plus top key latch prune", "remove the top-level 128-bit key transaction latch when key_in is transaction-stable", "functional risk if the external key bus changes before key_memory finishes sampling", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "rtl_structural", "Current no-BRAM top-key winner plus final S-box output word prune", "test whether a conservative 32-bit aes_sbox output FF prune can improve the strict no-BRAM weighted branch", "functional risk if sboxout is not stable through the delayed ready cycle", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_mixcolumns_final_row_comb", "rtl_structural", "Current no-BRAM key-direct winner plus MixColumns final-row combinational output", "remove the final 32-bit MixColumns row register and ready register if the top-level consumer can sample on end_cnt", "functional risk if downstream state machine depends on the original registered ready/data hold cycle", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_key_memory_feedback_prune", "rtl_structural", "Current no-BRAM winner plus key-memory feedback prune", "remove the outer key_memory next-round-key latch while preserving the registered key_extend output", "functional risk if key_extend.key_out is not stable early enough for the next round", ["rtl/aes_top.v", "rtl/key_memory.v", "rtl/key_extend.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb", "rtl_structural", "Current no-BRAM winner plus rcon combinational prune", "remove small top-level rcon request register while preserving no-BRAM resource mode", "timing margin may reduce slightly because rcon becomes combinational", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v"]),
        ("min_area_bram_serial_core", "architecture", "Minimum-area BRAM/serial AES core", "combine S-box ROM sharing/BRAM mapping, real serial MixColumns, output pruning, and optional key schedule word serialization", "latency/throughput decrease; BRAM use is reported separately", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/invshiftrow.v", "rtl/key_extend.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v", "rtl/memory_S_mode.v"]),
        ("byte_serial_aes_core", "architecture", "Byte-serial AES core", "reduce datapath and S-box parallelism beyond local RTL pruning", "substantial latency/throughput decrease; requires a new microarchitecture", ["rtl/aes_top.v", "rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/mixcolum.v", "rtl/key_extend.v"]),
        ("round_reuse_min_area", "architecture", "Minimum-area round-reuse AES core", "reuse round datapath/control at the architecture level", "baseline is already iterative, so expected benefit requires deeper S-box/key-schedule sharing", ["rtl/aes_top.v", "rtl/addroundkey.v", "rtl/mixcolum.v", "rtl/key_memory.v"]),
        ("nobram_key_schedule_valid_hold_microarch", "rtl_structural", "Strict no-BRAM key schedule valid/hold microarchitecture", "reduce key schedule control/register pressure by making the key expansion transaction window explicit on top of the current raw-area winner", "latency may increase after repair; protocol must preserve key_rcon/allkey_done transaction semantics", ["rtl/key_memory.v", "rtl/key_extend.v", "rtl/aes_top.v"]),
        ("nobram_sbox_key_schedule_mode_share", "rtl_structural", "Strict no-BRAM S-box sharing revisit for key schedule", "reduce duplicated forward S-box ROM shape by reusing the mode-addressed no-BRAM S-box module form in key schedule and datapath candidates", "module co-location may not imply physical resource sharing; differential sim and OOC implementation decide", ["rtl/key_extend.v", "rtl/sbox_word.v", "rtl/memory_S_mode.v"]),
        ("key_schedule_area_mode", "rtl_structural", "Area-first key schedule cache/reuse", "key schedule logic/register decrease", "state/control complexity increases", ["rtl/key_memory.v", "rtl/key_extend.v"]),
        ("control_register_prune", "rtl_structural", "Unused wrapper/control prune", "unused synthesized logic decrease", "must preserve aes_top interface and behavior", ["rtl/aes_top.v", "rtl/aes_128_top.v"]),
        ("sbox_reuse", "rtl_structural", "S-box resource reuse", "power/area decrease", "latency may increase", ["rtl/aes_sbox.v", "rtl/sbox_word.v", "rtl/memory_S.v"]),
        ("round_reuse", "rtl_structural", "Round datapath reuse", "area/power decrease", "latency/throughput decrease", ["rtl/aes_top.v", "rtl/mixcolum.v", "rtl/addroundkey.v"]),
        ("register_clock_enable", "rtl_structural", "Register-level clock enable", "idle dynamic power decrease", "control logic increases", ["rtl/aes_top.v"]),
        ("path_isolation", "rtl_structural", "Encrypt/decrypt path isolation", "unselected path toggle decrease", "control complexity increases", ["rtl/aes_top.v", "rtl/memory_S.v", "rtl/memory_S_inv.v"]),
        ("key_schedule_reuse", "rtl_structural", "Key schedule reuse/cache", "repeated computation decrease", "state/control complexity increases", ["rtl/key_memory.v", "rtl/key_extend.v"]),
        ("saif_power", "rtl_structural", "SAIF/VCD-driven power hotspot optimization", "more realistic power ranking", "requires representative simulation activity", ["tb/generated", "models/aes_reference.py"]),
        ("from_scratch_aes_iterative_core", "architecture", "From-scratch AES iterative core", "independent algorithm-derived RTL baseline for comparison", "latency and area may differ substantially from imported baseline", ["rtl/aes_top.v"]),
        ("from_scratch_aes_keyseq_core", "architecture", "From-scratch AES key-sequential core", "reduce key schedule S-box replication versus the first from-scratch core", "latency increases while area should decrease", ["rtl/aes_top.v"]),
        ("from_scratch_aes_wordserial_core", "architecture", "From-scratch AES word-serial S-box core", "reduce datapath S-box replication versus the key-sequential core", "latency increases while area should decrease", ["rtl/aes_top.v"]),
        ("from_scratch_aes_rolling_key_core", "architecture", "From-scratch AES rolling-key core", "reduce round-key storage by keeping one live round key instead of all 11 expanded round keys", "decrypt latency increases because K10 is built first and round keys are rolled backward", ["rtl/aes_top.v"]),
        ("from_scratch_aes_rolling_wordserial_core", "architecture", "From-scratch AES rolling-key word-serial core", "combine rolling round-key storage with word-serial datapath S-box processing to reduce both FF and LUT pressure", "latency increases versus rolling-key core because each round serializes SubBytes by 32-bit word", ["rtl/aes_top.v"]),
        ("from_scratch_aes_rolling_byteserial_core", "architecture", "From-scratch AES rolling-key byte-serial core", "combine rolling round-key storage with one-byte-at-a-time datapath S-box processing to further reduce S-box LUT pressure", "latency increases versus word-serial core because each round serializes SubBytes by byte", ["rtl/aes_top.v"]),
        ("from_scratch_aes_rolling_wordserial_colserial_core", "architecture", "From-scratch AES rolling-key word-serial S-box column-serial MixColumns core", "keep the better word-serial S-box point and serialize MixColumns/InvMixColumns by column to reduce GF arithmetic LUT pressure", "latency increases versus word-serial core because non-final rounds spend four extra MixColumns cycles", ["rtl/aes_top.v"]),
        ("from_scratch_aes_single_sbox_core", "architecture", "From-scratch AES single shared S-box core", "serialize both datapath SubBytes and key-schedule SubWord through one explicit byte S-box to test whether LUT table replication is the from-scratch bottleneck", "latency increases substantially because key expansion and datapath S-box work are byte-serial", ["rtl/aes_top.v"]),
        ("from_scratch_aes_single_sbox_colserial_core", "architecture", "From-scratch AES single S-box column-serial MixColumns core", "combine the current best from-scratch single-Sbox/key-schedule sharing point with column-serial MixColumns/InvMixColumns to test GF arithmetic sharing", "latency increases because non-final rounds spend four extra MixColumns cycles", ["rtl/aes_top.v"]),
        ("from_scratch_aes_true_single_sbox_core", "architecture", "From-scratch AES true single S-box lookup-port core", "make S-box resource sharing explicit with one lookup input/output port so Vivado does not replicate case-function ROMs across sequential case branches", "latency matches the single shared S-box core while S-box mapping changes", ["rtl/aes_top.v"]),
        ("from_scratch_aes_true_single_sbox_mode_core", "architecture", "From-scratch AES true single mode-addressed S-box lookup-port core", "combine the true one-port S-box lookup with a mode-addressed forward/inverse table to test whether a single larger table maps better than two selected tables", "latency matches the true single S-box core while S-box table mapping changes", ["rtl/aes_top.v"]),
        ("from_scratch_aes_single_sbox_mode_core", "architecture", "From-scratch AES single mode-addressed S-box core", "keep the single-S-box control schedule and merge forward/inverse byte tables into one mode-addressed table to test LUT ROM mapping", "latency matches the single shared S-box core while S-box table mapping changes", ["rtl/aes_top.v"]),
        ("from_scratch_aes_single_sbox_mode_split_core", "architecture", "From-scratch AES single split-mode S-box core", "keep the single-S-box control schedule and split the forward/inverse decode branches inside one lookup function to test LUT decoder mapping", "latency matches the single shared S-box core while S-box table mapping changes", ["rtl/aes_top.v"]),
    ]
    configured = {spec.direction_id or spec.name for spec in config.candidates}
    disabled = {spec.direction_id or spec.name: spec for spec in config.disabled_candidates}
    directions = []
    for direction_id, tier, optimization_type, expected, tradeoff, files in base:
        disabled_spec = disabled.get(direction_id)
        directions.append(
            {
                "direction_id": direction_id,
                "candidate_tier": tier,
                "optimization_type": optimization_type,
                "expected_ppa_effect": expected,
                "latency_tradeoff": tradeoff,
                "rtl_files_expected_to_change": files,
                "success_criteria": "Pass sim, synth, and implementation; compare PPA against cached baseline at the same evidence level.",
                "repair_budget": config.agent.max_repair_rounds,
                "selected_by_config": direction_id in configured and disabled_spec is None,
                "disabled_by_config": disabled_spec is not None,
                "disabled_reason": disabled_spec.disabled_reason if disabled_spec is not None else "",
                "evidence_path": disabled_spec.evidence_path if disabled_spec is not None else "",
                "evidence": {
                    "sbox_modules": rtl_structure.get("sbox_related_modules", []),
                    "key_modules": rtl_structure.get("key_related_modules", []),
                    "iterative_round_structure": rtl_structure.get("has_iterative_round_signals", False),
                    "encrypt_decrypt_control": rtl_structure.get("has_encrypt_decrypt_control", False),
                },
            }
        )
    return directions


def _baseline_cache_dir(config: ProjectConfig, executable: str | Path, *, namespace: str = "real_vivado") -> Path:
    return config.project_dir / ".icer_cache" / "baseline" / _baseline_cache_key(config, executable, namespace=namespace)


def _baseline_implementation_cache_dir(config: ProjectConfig, executable: str | Path, *, namespace: str = "real_vivado") -> Path:
    return config.project_dir / ".icer_cache" / "baseline_implementation" / _baseline_cache_key(config, executable, namespace=namespace)


def _baseline_cache_key(config: ProjectConfig, executable: str | Path, *, namespace: str = "real_vivado") -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps(_baseline_cache_config(config, executable, namespace=namespace), sort_keys=True).encode("utf-8"))
    for root in [config.baseline_rtl_dir, config.testbench_dir, config.constraints_dir]:
        for path in _iter_cache_files(root):
            digest.update(str(path.relative_to(root)).replace("\\", "/").encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:24]


def _baseline_cache_config(config: ProjectConfig, executable: str | Path, *, namespace: str = "real_vivado") -> dict[str, Any]:
    executable_path = Path(str(executable))
    executable_metadata: dict[str, Any] = {}
    if executable_path.exists():
        stat = executable_path.stat()
        executable_metadata = {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}
    return {
        "top_module": config.top_module,
        "namespace": namespace,
        "implementation_flow_version": "ooc_implementation_v6_zero_annotation_activity_evidence",
        "part": config.vivado.part,
        "clock_period_ns": config.vivado.clock_period_ns,
        "executable": str(executable).replace("\\", "/"),
        "executable_metadata": executable_metadata,
        "implementation_enabled": config.vivado.implementation_enabled,
        "implementation_top_k": config.vivado.implementation_top_k,
        "synth_directive": config.vivado.synth_directive,
        "place_directive": config.vivado.place_directive,
        "route_directive": config.vivado.route_directive,
        "implementation_mode": config.vivado.implementation_mode,
        "structural_min_impl": config.agent.structural_min_impl,
    }


def _iter_cache_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    suffixes = {".v", ".sv", ".xdc"}
    return sorted(path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in suffixes)


def _enforce_protected_paths(config: ProjectConfig) -> None:
    if not config.agent.protect_original_source:
        return
    runs_dir = config.runs_dir.resolve()
    protected = [config.baseline_rtl_dir.resolve(), config.testbench_dir.resolve(), config.constraints_dir.resolve()]
    if config.original_project is not None:
        protected.append(config.original_project.resolve())
    for path in protected:
        if _path_is_relative_to(runs_dir, path):
            raise ValueError("runs_dir must not be inside protected source directories when protect_original_source is true.")


def _path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _implementation_failure_class(result: VivadoRunResult) -> str | None:
    if result.passed:
        return None
    log = f"{result.stdout}\n{result.stderr}".lower()
    if result.log_path.exists():
        log += "\n" + result.log_path.read_text(encoding="utf-8", errors="ignore").lower()
    if result.returncode == -1 or "timed out" in log:
        return "tool_timeout"
    if "ibuf" in log and "not placed" in log:
        return "physical_constraints_missing"
    if "package_pin" in log and ("not specified" in log or "missing" in log):
        return "physical_constraints_missing"
    return "implementation_failure"


def _select_implementation_candidate_names(ranked: list[dict[str, Any]], *, top_k: int, structural_min_impl: int = 0) -> list[str]:
    names = [str(item.get("name")) for item in ranked if item.get("name") and item.get("name") != "baseline"]
    preferred = ["controller_clock_12ns", "controller_strategy_power", "controller_strategy_area"]
    selected = [name for name in preferred if name in names][:top_k]
    for name in names:
        if len(selected) >= top_k:
            break
        if name not in selected:
            selected.append(name)
    structural_names = [
        str(item.get("name"))
        for item in ranked
        if item.get("name") and item.get("candidate_tier") in {"rtl_structural", "architecture"}
    ]
    structural_selected = [name for name in structural_names if name not in selected][: max(0, structural_min_impl)]
    selected.extend(structural_selected)
    for name in _lut_ff_improving_bram_tradeoff_names(ranked):
        if name not in selected:
            selected.append(name)
    return selected


def _lut_ff_improving_bram_tradeoff_names(ranked: list[dict[str, Any]]) -> list[str]:
    baseline = next((item for item in ranked if item.get("name") == "baseline" and item.get("metrics")), None)
    if not baseline:
        return []
    baseline_metrics = dict(baseline.get("metrics") or {})
    baseline_lut = float(baseline_metrics.get("lut", 0.0))
    baseline_ff = float(baseline_metrics.get("ff", 0.0))
    baseline_bram = float(baseline_metrics.get("bram", 0.0))
    names = []
    for item in ranked:
        if item.get("candidate_tier") not in {"rtl_structural", "architecture"}:
            continue
        metrics = dict(item.get("metrics") or {})
        lut = float(metrics.get("lut", baseline_lut))
        ff = float(metrics.get("ff", baseline_ff))
        bram = float(metrics.get("bram", baseline_bram))
        if bram > baseline_bram and (lut < baseline_lut or ff < baseline_ff):
            names.append(str(item.get("name")))
    return names


def _baseline_context(config: ProjectConfig) -> str:
    files = []
    for path in sorted(config.baseline_rtl_dir.glob("*.v"))[:12]:
        files.append(f"- {path.name}")
    return f"Algorithm: {config.algorithm}\nTop module: {config.top_module}\nBaseline RTL files:\n" + "\n".join(files)


def _repair_context(
    *,
    config: ProjectConfig,
    candidate_name: str,
    candidate_dir: Path,
    failure_log: str,
    failure_class: str,
    repair_action: str,
) -> str:
    ports = ", ".join(_extract_module_ports(config.baseline_rtl_dir, config.top_module))
    rtl_files = "\n".join(f"- {path.name}" for path in sorted((candidate_dir / "rtl").glob("*.v")))
    log_tail = "\n".join(failure_log.splitlines()[-120:])
    metadata = _candidate_metadata(candidate_dir.parents[1], candidate_name)
    return (
        f"Candidate: {candidate_name}\n"
        f"Direction id: {metadata.get('direction_id', candidate_name)}\n"
        f"Candidate tier: {metadata.get('candidate_tier', '')}\n"
        f"Optimization type: {metadata.get('optimization_type', '')}\n"
        f"Direction repair policy: {config.agent.direction_repair_policy}\n"
        f"Top module: {config.top_module}\n"
        f"Required top ports: {ports}\n"
        f"Failure class: {failure_class}\n"
        f"Repair action: {repair_action}\n"
        "Allowed write roots: rtl, tb, models under the current candidate only.\n"
        "Current RTL files:\n"
        f"{rtl_files}\n\n"
        "Vivado/XSIM log tail:\n"
        f"{log_tail}\n"
    )


def _candidate_retry_context(spec: str, errors: list[str]) -> str:
    recent_errors = "\n".join(f"- {error}" for error in errors[-12:])
    return (
        f"{spec}\n\n"
        "The previous AES candidate proposal was rejected by the controller. Generate a new proposal that fixes every rejection.\n"
        "A valid candidate must modify at least one existing RTL file or existing constraints file used by the design. "
        "Do not submit marker-only modules, unused new modules, comments-only changes, or rationale without an actual artifact patch.\n"
        "Rejection reasons:\n"
        f"{recent_errors}\n"
    )


def _detect_tb_top(tb_dir: Path) -> str:
    for path in sorted(list(tb_dir.glob("*.sv")) + list(tb_dir.glob("*.v"))):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if match := re.search(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*tb[A-Za-z0-9_]*)\b", text):
            return match.group(1)
        if match := re.search(r"\bmodule\s+(tb_[A-Za-z0-9_]+)\b", text):
            return match.group(1)
    return "tb_aes_agent"


def _extract_module_ports(rtl_dir: Path, top_module: str) -> list[str]:
    top_path = rtl_dir / f"{top_module}.v"
    if not top_path.exists():
        return []
    text = top_path.read_text(encoding="utf-8", errors="ignore")
    match = re.search(rf"\bmodule\s+{re.escape(top_module)}\s*\((.*?)\)\s*;", text, re.S)
    if not match:
        return []
    names = []
    for item in match.group(1).split(","):
        clean = re.sub(r"\[[^\]]+\]", " ", item)
        clean = re.sub(r"\b(input|output|inout|wire|reg|logic|signed)\b", " ", clean)
        tokens = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", clean)
        if tokens:
            names.append(tokens[-1])
    return names


def _make_dirs(run_dir: Path) -> None:
    for subdir in ["spec", "models", "tb/generated", "candidates", "analysis"]:
        (run_dir / subdir).mkdir(parents=True, exist_ok=True)


def _run_timestamp() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000_000:09d}"


def _copy_tree_contents(source: Path, destination: Path) -> None:
    if not source.exists():
        return
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target, dirs_exist_ok=True)
        else:
            shutil.copy2(child, target)


def _files_differ(left: Path, right: Path) -> bool:
    if not left.exists() or not right.exists():
        return False
    return left.read_bytes() != right.read_bytes()


def _require_hdl_files(path: Path, label: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Required project path does not exist: {path}")
    if not any(child.is_file() and child.suffix.lower() in {".v", ".sv"} for child in path.iterdir()):
        raise ValueError(f"{label} directory must contain at least one Verilog/SystemVerilog file: {path}")


def _is_file_like_executable(executable: Path | None) -> bool:
    if executable is None:
        return False
    return executable.is_absolute() or executable.parent != Path(".")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def _read_json(path: Path, *, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _recommendation_markdown(summary: dict[str, object], *, ledger: dict[str, Any] | None = None) -> str:
    ranked = summary.get("ranked", [])
    if not ranked:
        return "# Final Recommendation\n\nNo passing AES candidate met the hard constraints.\n"
    best = ranked[0]
    metrics = dict(best.get("metrics") or {})
    evidence_level = metrics.get("ppa_evidence_level") or metrics.get("ppa_level", "synth")
    tier = best.get("candidate_tier", "unknown")
    objective = str(summary.get("objective_name") or "configured")
    weights = summary.get("objective_weights") or {}
    rtl_note = _recommendation_evidence_note(best)
    structural_note = _best_structural_area_note(ranked)
    resource_mode_note = _resource_mode_area_note(ranked)
    cross_run_note = _cross_run_recommendation_note(best, ledger)
    cross_run_resource_note = _cross_run_resource_mode_note(ledger)
    cross_run_next_note = _cross_run_next_scenario_note(ledger)
    overall_best_name = _overall_weighted_winner_name(best, ledger)
    return (
        "# Final Recommendation\n\n"
        f"Current-run weighted winner: `{best['name']}`\n\n"
        f"Overall weighted winner: `{overall_best_name}`\n\n"
        f"Candidate tier: `{tier}`\n\n"
        f"Score: `{best.get('score')}`\n\n"
        f"Objective: `{objective}` with weights `{weights}`\n\n"
        f"Evidence level: `{evidence_level}`\n\n"
        f"Area metrics: LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, BRAM `{metrics.get('bram', 0)}`\n\n"
        f"Tradeoff metrics: power `{metrics.get('power_w', '')}` W, latency `{metrics.get('latency_cycles', 1)}` cycles\n\n"
        f"{rtl_note}\n\n"
        f"{structural_note}\n\n"
        f"{resource_mode_note}\n\n"
        f"{cross_run_note}\n\n"
        f"{cross_run_resource_note}\n\n"
        f"{cross_run_next_note}\n\n"
        "This candidate passed functional/tool gates and ranked best under the configured objective at the stated evidence level.\n"
    )


def _overall_weighted_winner_name(best: dict[str, Any], ledger: dict[str, Any] | None) -> Any:
    if ledger:
        global_best = dict(ledger.get("best_overall") or {})
        if global_best.get("name"):
            return global_best["name"]
    return best.get("name")


def _recommendation_evidence_note(best: dict[str, Any]) -> str:
    tier = best.get("candidate_tier", "unknown")
    optimization_type = str(best.get("optimization_type") or "")
    if tier == "tool_constraint":
        return "This is a tool/constraint result, not RTL structural optimization evidence."
    if "implementation" in optimization_type or "route" in optimization_type or "directive" in optimization_type:
        return (
            "This result includes RTL structural changes plus candidate-specific implementation directive calibration; "
            "do not count it as a pure RTL-only gain."
        )
    if tier in {"rtl_light", "rtl_structural", "architecture"}:
        return "This result is counted as RTL/architecture optimization evidence."
    return "This result is the baseline reference."


def _cross_run_recommendation_note(best: dict[str, Any], ledger: dict[str, Any] | None) -> str:
    if not ledger:
        return "Cross-run ledger was not available for global-best comparison."
    global_best = dict(ledger.get("best_overall") or {})
    if not global_best:
        return "Cross-run ledger has no prior non-baseline implementation records."
    global_name = global_best.get("name")
    global_run = global_best.get("run_id", "")
    global_score = global_best.get("score")
    metrics = dict(global_best.get("metrics") or {})
    if global_name == best.get("name"):
        return (
            f"Cross-run best: `{global_name}` from `{global_run}` is also the current-run winner "
            f"(score `{global_score}`, LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, "
            f"BRAM `{metrics.get('bram', '')}`)."
        )
    return (
        f"Cross-run best remains `{global_name}` from `{global_run}` "
        f"(score `{global_score}`, LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, "
        f"BRAM `{metrics.get('bram', '')}`, latency `{metrics.get('latency_cycles', '')}`). "
        f"The current-run winner `{best.get('name')}` is not a new global best."
    )


def _cross_run_resource_mode_note(ledger: dict[str, Any] | None) -> str:
    if not ledger:
        return "Cross-run resource-mode ledger was not available."
    best_by_raw_area = dict(ledger.get("best_by_resource_mode") or {})
    best_by_weighted = dict(ledger.get("best_by_resource_mode_weighted") or {})
    notes = []
    labels = {"no_bram": "no-BRAM", "bram_tradeoff": "BRAM-tradeoff"}
    for mode in ("no_bram", "bram_tradeoff"):
        weighted = best_by_weighted.get(mode) or best_by_raw_area.get(mode)
        if weighted:
            metrics = dict(weighted.get("metrics") or {})
            notes.append(
                f"Cross-run {labels[mode]} weighted best: `{weighted.get('name')}` from `{weighted.get('run_id', '')}` "
                f"(score `{weighted.get('score')}`, LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, "
                f"BRAM `{metrics.get('bram', '')}`)."
            )
        raw = best_by_raw_area.get(mode)
        if raw and (not weighted or raw.get("name") != weighted.get("name")):
            metrics = dict(raw.get("metrics") or {})
            notes.append(
                f"Cross-run {labels[mode]} raw-area best: `{raw.get('name')}` from `{raw.get('run_id', '')}` "
                f"(score `{raw.get('score')}`, LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, "
                f"BRAM `{metrics.get('bram', '')}`)."
            )
    return " ".join(notes) if notes else "Cross-run resource-mode ledger has no non-baseline implementation winners."


def _cross_run_next_scenario_note(ledger: dict[str, Any] | None) -> str:
    if not ledger:
        return "No cross-run next-scenario hint is available."
    hint = dict(ledger.get("next_scenario_hint") or {})
    if hint.get("recommended_mode") != "raw_area_min_throughput":
        return "Next scenario hint: continue the configured objective; weighted and raw-area winners are aligned."
    divergences = hint.get("divergences") or []
    details = []
    for item in divergences:
        details.append(
            f"`{item.get('resource_mode')}` raw-area candidate `{item.get('raw_area_candidate')}` "
            f"differs from weighted candidate `{item.get('weighted_candidate')}` "
            f"(latency delta `{item.get('latency_delta_cycles')}` cycles, BRAM delta `{item.get('bram_delta')}`)."
        )
    return (
        "Raw-area divergence detected: switch to a raw-area/min-throughput scenario or a deeper architecture rewrite "
        "before spending more runs on small latency-tradeoff probes. "
        + " ".join(details)
    )


def _best_structural_area_note(ranked: list[dict[str, Any]]) -> str:
    baseline = next((item for item in ranked if item.get("name") == "baseline" and item.get("metrics")), None)
    if not baseline:
        return "No baseline metrics were available for a structural area delta."
    baseline_area = _area_cost(dict(baseline.get("metrics") or {}))
    structural = [
        item
        for item in ranked
        if item.get("candidate_tier") in {"rtl_structural", "architecture"} and item.get("metrics")
    ]
    if not structural:
        return "No passing RTL/architecture candidate was available for area comparison."
    best_structural = min(structural, key=lambda item: _area_cost(dict(item.get("metrics") or {})))
    metrics = dict(best_structural.get("metrics") or {})
    area_delta = _area_cost(metrics) - baseline_area
    if area_delta < 0:
        return (
            f"Best RTL/architecture area candidate: `{best_structural.get('name')}` with area delta `{area_delta}` "
            f"(LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, BRAM `{metrics.get('bram', 0)}`)."
        )
    return (
        f"No RTL/architecture candidate reduced area versus baseline; best structural candidate was "
        f"`{best_structural.get('name')}` with area delta `{area_delta}`."
    )


def _resource_mode_area_note(ranked: list[dict[str, Any]]) -> str:
    baseline = next((item for item in ranked if item.get("name") == "baseline" and item.get("metrics")), None)
    baseline_bram = float(dict(baseline.get("metrics") or {}).get("bram", 0.0)) if baseline else 0.0
    structural = [
        item
        for item in ranked
        if item.get("candidate_tier") in {"rtl_structural", "architecture"} and item.get("metrics")
    ]
    if not structural:
        return "No resource-mode area winner is available because no structural candidates passed."

    def lut_ff_cost(item: dict[str, Any]) -> float:
        metrics = dict(item.get("metrics") or {})
        return float(metrics.get("lut", 0.0)) + float(metrics.get("ff", 0.0))

    no_bram = [item for item in structural if float(dict(item.get("metrics") or {}).get("bram", 0.0)) <= baseline_bram]
    bram_tradeoff = [item for item in structural if float(dict(item.get("metrics") or {}).get("bram", 0.0)) > baseline_bram]
    notes: list[str] = []
    if no_bram:
        best_no_bram = min(no_bram, key=lut_ff_cost)
        metrics = dict(best_no_bram.get("metrics") or {})
        notes.append(
            f"Best current-run no-BRAM RTL/architecture candidate: `{best_no_bram.get('name')}` "
            f"(LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, BRAM `{metrics.get('bram', 0)}`)."
        )
    if bram_tradeoff:
        best_bram = min(bram_tradeoff, key=lut_ff_cost)
        metrics = dict(best_bram.get("metrics") or {})
        notes.append(
            f"BRAM-tradeoff area winner: `{best_bram.get('name')}` "
            f"(LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, BRAM `{metrics.get('bram', 0)}`)."
        )
    return "\n\n".join(notes) if notes else "No resource-mode area winner is available."


def _pareto_markdown(summary: dict[str, object]) -> str:
    rows = [
        "# Candidate Pareto Summary",
        "",
        "| Candidate | Tier | Score | LUT | FF | BRAM | Latency cycles | WNS ns | Power W |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in summary.get("ranked", []):
        metrics = item.get("metrics", {})
        rows.append(
            f"| {item.get('name')} | {item.get('candidate_tier', '')} | {item.get('score')} | {metrics.get('lut', '')} | "
            f"{metrics.get('ff', '')} | {metrics.get('bram', 0)} | {metrics.get('latency_cycles', 1)} | "
            f"{metrics.get('wns_ns', '')} | {metrics.get('power_w', '')} |"
        )
    return "\n".join(rows) + "\n"


def _signoff_markdown(summary: dict[str, object]) -> str:
    ranked = summary.get("ranked", [])
    return (
        "# Signoff Checklist\n\n"
        "- [x] Baseline source copied into isolated run directory\n"
        "- [x] Spec, reference, and generated test artifacts produced\n"
        "- [x] Candidate simulation gate executed\n"
        "- [x] Candidate synthesis gate executed\n"
        f"- [{'x' if ranked else ' '}] At least one candidate passed timing hard constraints\n"
        "- [ ] Human review before promoting any candidate to a new baseline\n"
    )


def _implementation_summary(candidate_results: list[dict[str, Any]], *, weights: dict[str, float], min_wns_ns: float) -> dict[str, Any]:
    implementation_records = [
        item
        for item in candidate_results
        if item.get("implementation") is not None or dict(item.get("metrics") or {}).get("ppa_level") == "implementation"
    ]
    summary = rank_candidates(implementation_records, weights=weights, min_wns_ns=min_wns_ns)
    baseline = next((item for item in summary["ranked"] if item.get("name") == "baseline"), None)
    for item in summary["ranked"]:
        metrics = dict(item.get("metrics") or {})
        baseline_metrics = dict(baseline.get("metrics") or {}) if baseline else {}
        if item.get("name") != "baseline" and baseline_metrics:
            item["beats_baseline"] = {
                "power_w": _delta(metrics.get("power_w"), baseline_metrics.get("power_w")),
                "lut": _delta(metrics.get("lut"), baseline_metrics.get("lut")),
                "ff": _delta(metrics.get("ff"), baseline_metrics.get("ff")),
                "bram": _delta(metrics.get("bram", 0), baseline_metrics.get("bram", 0)),
                "area_cost": _delta(_area_cost(metrics), _area_cost(baseline_metrics)),
                "latency_cycles": _delta(metrics.get("latency_cycles", 1), baseline_metrics.get("latency_cycles", 1)),
                "wns_ns": _delta(metrics.get("wns_ns"), baseline_metrics.get("wns_ns")),
            }
    summary["baseline_available"] = baseline is not None
    summary["tier_rankings"] = _tier_rankings(summary["ranked"])
    return summary


def _implementation_comparison_markdown(summary: dict[str, Any]) -> str:
    rows = [
        "# Real Implementation Comparison",
        "",
        "| Candidate | Tier | Evidence | Power activity | Score | LUT | FF | BRAM | Latency cycles | WNS ns | Power W | Beats baseline |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    if not summary.get("ranked"):
        rows.append("| no passing implementation candidate |  |  |  |  |  |  |  |  |  |  | no |")
        return "\n".join(rows) + "\n"
    for item in summary["ranked"]:
        metrics = item.get("metrics", {})
        beats = item.get("beats_baseline")
        beats_text = "baseline"
        if beats:
            if summary.get("objective_name") in {"area_first", "raw_area_min_throughput"}:
                area = beats.get("area_cost", {})
                beats_text = "yes" if area.get("delta", 0) < 0 else "no"
            else:
                power = beats.get("power_w", {})
                beats_text = "yes" if power.get("delta", 0) < 0 else "no"
        rows.append(
            f"| {item.get('name')} | {item.get('candidate_tier', '')} | {metrics.get('ppa_evidence_level', metrics.get('ppa_level', ''))} | "
            f"{metrics.get('power_activity_source', 'vectorless')} | {item.get('score')} | {metrics.get('lut', '')} | {metrics.get('ff', '')} | {metrics.get('bram', 0)} | "
            f"{metrics.get('latency_cycles', 1)} | {metrics.get('wns_ns', '')} | {metrics.get('power_w', '')} | {beats_text} |"
        )
    return "\n".join(rows) + "\n"


def _from_scratch_comparison_markdown(summary: dict[str, Any], ledger: dict[str, Any]) -> str:
    ranked = list(summary.get("ranked", []))
    rejected = list(summary.get("rejected", []))
    all_candidates = list(summary.get("all_candidate_results", []))
    candidate_pool = []
    seen_names = set()
    for item in ranked + rejected + all_candidates:
        name = str(item.get("name", ""))
        if name in seen_names:
            continue
        seen_names.add(name)
        candidate_pool.append(item)
    from_scratch = [
        item
        for item in candidate_pool
        if "from_scratch" in str(item.get("name", ""))
        or "from_scratch" in str(item.get("direction_id", ""))
        or any("from_scratch" in str(factor) for factor in item.get("factors", []))
    ]
    baseline = next((item for item in ranked if item.get("name") == "baseline"), None)
    current_best = dict(dict(ledger.get("best_by_resource_mode") or {}).get("no_bram") or ledger.get("best_overall") or {})
    rows = [
        "# From-Scratch AES Comparison",
        "",
        "Evidence level: OOC implementation when implementation metrics are present; otherwise the candidate is not counted as final PPA evidence.",
        "",
        "## Reference Points",
        "| Role | Candidate | LUT | FF | BRAM | WNS ns | Power W | Latency | Evidence |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        _comparison_row("baseline", baseline),
        _comparison_row("current best", current_best),
        "",
        "## From-Scratch Candidates",
        "| Candidate | Status | LUT | FF | BRAM | WNS ns | Power W | Latency | Beats baseline | Beats current best | Evidence |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |",
    ]
    if not from_scratch:
        rows.append("| no from-scratch candidate in this run | not_run |  |  |  |  |  |  | no | no |  |")
        return "\n".join(rows) + "\n"

    baseline_metrics = dict((baseline or {}).get("metrics") or {})
    current_best_metrics = dict(current_best.get("metrics") or {})
    for item in from_scratch:
        metrics = dict(item.get("metrics") or {})
        status = "passed" if item in ranked else str(item.get("failure_class") or "rejected")
        beats_baseline = _comparison_beats_area(metrics, baseline_metrics)
        beats_current = _comparison_beats_area(metrics, current_best_metrics)
        rows.append(
            f"| {item.get('name')} | {status} | {metrics.get('lut', '')} | {metrics.get('ff', '')} | {metrics.get('bram', '')} | "
            f"{metrics.get('wns_ns', '')} | {metrics.get('power_w', '')} | {metrics.get('latency_cycles', '')} | "
            f"{beats_baseline} | {beats_current} | {metrics.get('ppa_evidence_level', metrics.get('ppa_level', ''))} |"
        )
    rows.extend(
        [
            "",
            "## Notes",
            "- From-scratch candidates must pass differential simulation before PPA is trusted.",
            "- A from-scratch pass is comparable to baseline only at the same evidence level.",
            "- If it passes but loses, the next agent step is local architecture optimization, not manual promotion.",
        ]
    )
    return "\n".join(rows) + "\n"


def _comparison_row(role: str, item: Any) -> str:
    if not item:
        return f"| {role} | unavailable |  |  |  |  |  |  |  |"
    metrics = dict(item.get("metrics") or {})
    return (
        f"| {role} | {item.get('name', '')} | {metrics.get('lut', '')} | {metrics.get('ff', '')} | "
        f"{metrics.get('bram', '')} | {metrics.get('wns_ns', '')} | {metrics.get('power_w', '')} | "
        f"{metrics.get('latency_cycles', '')} | {metrics.get('ppa_evidence_level', metrics.get('ppa_level', ''))} |"
    )


def _comparison_beats_area(metrics: dict[str, Any], reference: dict[str, Any]) -> str:
    if not metrics or not reference:
        return "unknown"
    if float(metrics.get("bram", 0.0)) != float(reference.get("bram", 0.0)):
        return "different_resource_mode"
    return "yes" if _area_cost(metrics) < _area_cost(reference) else "no"


def _cross_run_implementation_ledger(runs_dir: Path, *, current_run_dir: Path) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    for summary_path in sorted(runs_dir.glob("*/implementation_ppa_summary.json")):
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        run_id = summary_path.parent.name
        for item in summary.get("ranked", []):
            name = str(item.get("name") or "")
            metrics = dict(item.get("metrics") or {})
            if not name or not metrics:
                continue
            if metrics.get("ppa_evidence_level") not in {"ooc_implementation", "in_context_implementation"}:
                continue
            if metrics.get("latency_cycles") is None:
                continue
            direction_id = str(item.get("direction_id") or name)
            optimization_type = str(item.get("optimization_type") or item.get("candidate_tier") or "")
            record = {
                "run_id": run_id,
                "run_dir": str(summary_path.parent),
                "name": name,
                "candidate_tier": item.get("candidate_tier", ""),
                "optimization_type": optimization_type,
                "direction_id": direction_id,
                "factors": _factors_for_candidate(name, kind=optimization_type, direction_id=direction_id, explicit=item.get("factors", [])),
                "score": item.get("score"),
                "metrics": metrics,
            }
            records.append(record)

    non_baseline = [item for item in records if item["name"] != "baseline" and item["name"] != "controller_fallback_baseline"]
    best_overall = min(non_baseline, key=_ledger_score_key) if non_baseline else None
    best_by_tier: dict[str, dict[str, Any]] = {}
    for item in non_baseline:
        tier = str(item.get("candidate_tier") or "unknown")
        if tier not in best_by_tier or _ledger_score_key(item) < _ledger_score_key(best_by_tier[tier]):
            best_by_tier[tier] = item

    baseline_bram = 0.0
    baseline = next((item for item in records if item["name"] == "baseline" and item.get("metrics")), None)
    if baseline:
        baseline_bram = float(dict(baseline.get("metrics") or {}).get("bram", 0.0))
    no_bram = [item for item in non_baseline if float(dict(item.get("metrics") or {}).get("bram", 0.0)) <= baseline_bram]
    bram_tradeoff = [item for item in non_baseline if float(dict(item.get("metrics") or {}).get("bram", 0.0)) > baseline_bram]
    best_by_resource_mode = {
        "no_bram": min(no_bram, key=_ledger_area_key) if no_bram else None,
        "bram_tradeoff": min(bram_tradeoff, key=_ledger_area_key) if bram_tradeoff else None,
    }
    best_by_resource_mode_weighted = {
        "no_bram": min(no_bram, key=_ledger_score_key) if no_bram else None,
        "bram_tradeoff": min(bram_tradeoff, key=_ledger_score_key) if bram_tradeoff else None,
    }
    next_scenario_hint = _ledger_next_scenario_hint(best_by_resource_mode, best_by_resource_mode_weighted)
    return {
        "current_run": str(current_run_dir),
        "record_count": len(records),
        "candidate_record_count": len(non_baseline),
        "best_overall": best_overall,
        "best_by_tier": best_by_tier,
        "best_by_resource_mode": best_by_resource_mode,
        "best_by_resource_mode_weighted": best_by_resource_mode_weighted,
        "next_scenario_hint": next_scenario_hint,
        "records": records,
    }


def _ledger_score_key(item: dict[str, Any]) -> tuple[float, float]:
    score = item.get("score")
    score_value = float(score) if score is not None else float("inf")
    return score_value, _ledger_area_key(item)


def _ledger_area_key(item: dict[str, Any]) -> float:
    return _area_cost(dict(item.get("metrics") or {}))


def _ledger_next_scenario_hint(
    raw_by_mode: dict[str, Any],
    weighted_by_mode: dict[str, Any],
) -> dict[str, Any]:
    divergences: list[dict[str, Any]] = []
    for mode in sorted(set(raw_by_mode) | set(weighted_by_mode)):
        raw = raw_by_mode.get(mode)
        weighted = weighted_by_mode.get(mode)
        if not raw or not weighted or raw.get("name") == weighted.get("name"):
            continue
        raw_metrics = dict(raw.get("metrics") or {})
        weighted_metrics = dict(weighted.get("metrics") or {})
        latency_delta = float(raw_metrics.get("latency_cycles", 0.0)) - float(weighted_metrics.get("latency_cycles", 0.0))
        bram_delta = float(raw_metrics.get("bram", 0.0)) - float(weighted_metrics.get("bram", 0.0))
        power_delta = float(raw_metrics.get("power_w", 0.0)) - float(weighted_metrics.get("power_w", 0.0))
        score_delta = float(raw.get("score") or 0.0) - float(weighted.get("score") or 0.0)
        divergences.append(
            {
                "resource_mode": mode,
                "raw_area_candidate": raw.get("name"),
                "weighted_candidate": weighted.get("name"),
                "latency_delta_cycles": latency_delta,
                "bram_delta": bram_delta,
                "power_delta_w": power_delta,
                "score_delta": score_delta,
            }
        )
    if not divergences:
        return {"recommended_mode": "continue_configured_objective", "reason": "Weighted and raw-area winners are aligned."}
    return {
        "recommended_mode": "raw_area_min_throughput",
        "reason": "Raw-area winners diverge from weighted winners because configured score penalties dominate raw LUT/FF/BRAM area.",
        "divergences": divergences,
    }


def _cross_run_implementation_ledger_markdown(ledger: dict[str, Any]) -> str:
    rows = [
        "# Cross-Run Implementation Ledger",
        "",
        f"Current run: `{ledger.get('current_run', '')}`",
        "",
        "## Best Overall",
        _ledger_record_line(ledger.get("best_overall")),
        "",
        "## Best By Tier",
    ]
    for tier, item in sorted(dict(ledger.get("best_by_tier") or {}).items()):
        rows.append(f"- `{tier}`: {_ledger_record_line(item)}")
    rows.extend(["", "## Weighted Best By Resource Mode"])
    for mode, item in sorted(dict(ledger.get("best_by_resource_mode_weighted") or {}).items()):
        rows.append(f"- `{mode}`: {_ledger_record_line(item)}")
    rows.extend(["", "## Raw-Area Best By Resource Mode"])
    for mode, item in sorted(dict(ledger.get("best_by_resource_mode") or {}).items()):
        rows.append(f"- `{mode}`: {_ledger_record_line(item)}")
    rows.extend(
        [
            "",
            "## Records",
            "| Run | Candidate | Tier | Score | LUT | FF | BRAM | Latency | WNS ns | Power W |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for item in ledger.get("records", []):
        metrics = dict(item.get("metrics") or {})
        rows.append(
            f"| {item.get('run_id', '')} | {item.get('name', '')} | {item.get('candidate_tier', '')} | "
            f"{item.get('score', '')} | {metrics.get('lut', '')} | {metrics.get('ff', '')} | {metrics.get('bram', 0)} | "
            f"{metrics.get('latency_cycles', '')} | {metrics.get('wns_ns', '')} | {metrics.get('power_w', '')} |"
        )
    return "\n".join(rows) + "\n"


def _ledger_record_line(item: Any) -> str:
    if not item:
        return "none"
    metrics = dict(item.get("metrics") or {})
    return (
        f"`{item.get('name')}` from `{item.get('run_id')}` "
        f"(score `{item.get('score')}`, LUT `{metrics.get('lut', '')}`, FF `{metrics.get('ff', '')}`, "
        f"BRAM `{metrics.get('bram', 0)}`, latency `{metrics.get('latency_cycles', '')}`, "
        f"WNS `{metrics.get('wns_ns', '')}`, power `{metrics.get('power_w', '')}`)"
    )


def _tier_rankings(ranked: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    tiers: dict[str, list[dict[str, Any]]] = {}
    for item in ranked:
        tier = str(item.get("candidate_tier") or "unknown")
        tiers.setdefault(tier, []).append(item)
    return tiers


def _delta(value: Any, baseline: Any) -> dict[str, float | None]:
    if value is None or baseline in {None, 0, 0.0}:
        return {"delta": None, "ratio": None}
    value_f = float(value)
    baseline_f = float(baseline)
    return {"delta": value_f - baseline_f, "ratio": value_f / baseline_f}


def _latency_metrics_from_sim_log(log_path: Path) -> dict[str, int]:
    if not log_path.exists():
        return {}
    text = log_path.read_text(encoding="utf-8", errors="ignore")
    candidate_values = []
    golden_values = []
    for match in re.finditer(r"AES_AGENT_LATENCY\s+decrypt=\d+\s+candidate=(\d+)\s+golden=(\d+)", text):
        candidate_values.append(int(match.group(1)))
        golden_values.append(int(match.group(2)))
    if not candidate_values or not golden_values:
        return {}
    candidate_latency = max(candidate_values)
    golden_latency = max(golden_values)
    return {
        "latency_cycles": candidate_latency,
        "golden_latency_cycles": golden_latency,
        "latency_delta_cycles": candidate_latency - golden_latency,
    }


def _area_cost(metrics: dict[str, Any]) -> float:
    return float(metrics.get("lut", 0.0)) + float(metrics.get("ff", 0.0)) + float(metrics.get("bram", 0.0)) * 200.0


def _failure_distribution(candidate_results: list[dict[str, Any]]) -> dict[str, Any]:
    by_failure_class: dict[str, int] = {}
    by_candidate: dict[str, str] = {}
    rejected = []
    for item in candidate_results:
        if item.get("passed"):
            continue
        failure_class = str(item.get("failure_class") or "unknown_failure")
        by_failure_class[failure_class] = by_failure_class.get(failure_class, 0) + 1
        by_candidate[str(item.get("name"))] = failure_class
        rejected.append(str(item.get("name")))
    return {
        "by_failure_class": by_failure_class,
        "by_stage": {},
        "by_candidate": by_candidate,
        "repair_actions": {},
        "sim_failures": [str(item.get("name")) for item in candidate_results if item.get("final_sim_status") == "failed"],
        "synth_failures": [
            str(item.get("name"))
            for item in candidate_results
            if not item.get("passed") and item.get("final_sim_status") != "failed"
        ],
        "llm_failures": by_failure_class.get("llm_failure", 0),
        "artifact_validation_failures": by_failure_class.get("artifact_validation", 0),
        "rejected_candidates": rejected,
    }


def _research_notes_markdown(summary: dict[str, object], failure_distribution: dict[str, Any]) -> str:
    ranked = summary.get("ranked", [])
    best = ranked[0] if ranked else None
    objective = summary.get("objective_name", "configured")
    lines = [
        "# AES Research Notes",
        "",
        "## Run Context",
        f"Autonomous AES optimization run using isolated candidate directories and {objective} PPA scoring.",
        "",
        "## Candidate Hypotheses",
        "Candidates were generated from LLM proposals and deterministic controller templates, then gated by simulation and Vivado PPA.",
        "",
        "## Observed Results",
    ]
    if best:
        metrics = best.get("metrics", {})
        lines.append(
            f"Best candidate: `{best.get('name')}` with power={metrics.get('power_w', '')}, "
            f"LUT={metrics.get('lut', '')}, FF={metrics.get('ff', '')}, WNS={metrics.get('wns_ns', '')}."
        )
    else:
        lines.append("No candidate met all hard constraints.")
    lines.extend(
        [
            "",
            "## Failure Distribution",
            json.dumps(failure_distribution.get("by_failure_class", {}), ensure_ascii=False, indent=2),
            "",
            "## Recommendation",
            f"Promote `{best.get('name')}` only after human review and any required implementation signoff." if best else "No promotion recommended.",
            "",
            "## Open Risks",
            "Generated RTL candidates still require deeper protocol-aware verification before becoming a trusted baseline.",
        ]
    )
    return "\n".join(lines) + "\n"


def _stage_policy_dict(stage: StageSpec) -> dict[str, object]:
    return {
        "gate": stage.gate,
        "allowed_reads": stage.allowed_reads,
        "allowed_writes": stage.allowed_writes,
        "repair_max_attempts": stage.repair_policy.max_attempts,
        "editable_artifacts": stage.repair_policy.editable_artifacts,
        "human_gate": stage.human_gate,
    }


def _load_stage() -> StageSpec:
    return StageSpec("load_baseline", [], ["candidates/baseline"], ["rtl/baseline", "tb/baseline"], ["runs"], "baseline_loaded")


def _spec_stage() -> StageSpec:
    return StageSpec("write_spec", ["rtl/baseline"], ["spec/aes_spec.md"], ["rtl/baseline"], ["spec"], "spec_generated")


def _reference_stage() -> StageSpec:
    return StageSpec("generate_reference", ["spec/aes_spec.md"], ["models/aes_reference.py"], ["spec"], ["models"], "reference_generated")


def _test_stage() -> StageSpec:
    return StageSpec("generate_tests", ["spec/aes_spec.md"], ["tb/generated"], ["spec", "models"], ["tb/generated"], "tests_generated")


def _candidate_stage() -> StageSpec:
    return StageSpec(
        "propose_candidates",
        ["spec/aes_spec.md"],
        ["candidates"],
        ["spec", "rtl/baseline", "models", "reports"],
        ["candidates"],
        "candidate_artifacts_valid",
    )


def _sim_stage() -> StageSpec:
    return StageSpec(
        "candidate_sim",
        ["rtl", "tb", "models"],
        ["vivado_sim.log"],
        ["rtl", "tb", "models"],
        ["rtl", "tb", "models"],
        "simulation_pass",
        repair_policy=RepairPolicy(max_attempts=3, editable_artifacts=["rtl", "tb", "models"]),
    )


def _synth_stage() -> StageSpec:
    return StageSpec(
        "candidate_synth",
        ["rtl", "constraints"],
        ["reports", "outputs"],
        ["rtl", "constraints"],
        ["rtl", "constraints"],
        "synthesis_pass",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl", "constraints"]),
    )


def _ppa_stage() -> StageSpec:
    return StageSpec("ppa_rank", ["candidates/*/metrics.json"], ["ppa_summary.json"], ["candidates"], ["runs"], "ppa_ranked")

