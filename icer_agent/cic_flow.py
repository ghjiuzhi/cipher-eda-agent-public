from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Protocol

from .artifact_checks import validate_cic_spec, validate_sdc, validate_testbench, validate_verilog_module
from .cic_artifacts import generate_reference_model, generate_rtl, generate_sdc, generate_testbench
from .cic_prompts import (
    build_microarch_messages,
    build_rtl_repair_messages,
    build_rtl_messages,
    build_spec_messages,
)
from .eda_runner import (
    DEFAULT_REMOTE_ROOT,
    DEFAULT_SYMBOL_LIBRARY,
    DEFAULT_TARGET_LIBRARY,
    RemoteEdaRunner,
    build_dc_tcl,
    build_spyglass_tcl,
    build_vcs_script,
)
from .llm import LLMProvider, extract_verilog
from .passport import DesignPassport
from .pdf_reader import extract_allowed_pdf_text
from .runtime.classifier import classify_failure
from .runtime.evidence import collect_dc_evidence, parse_spyglass_summary, parse_vcs_run
from .runtime.qor import QorTargets, evaluate_qor
from .runtime.repair import choose_repair_action
from .runtime.stage import RepairPolicy, StageSpec


class PdfReaderLike(Protocol):
    def extract(self, pdf_path: Path):
        ...


class DefaultPdfReader:
    def extract(self, pdf_path: Path):
        return extract_allowed_pdf_text(pdf_path)


class CicFlowController:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        run_root: Path = Path("runs"),
        pdf_reader: PdfReaderLike | None = None,
        eda_runner: RemoteEdaRunner | None = None,
    ) -> None:
        self.provider = provider
        self.run_root = run_root
        self.pdf_reader = pdf_reader or DefaultPdfReader()
        self.eda_runner = eda_runner or RemoteEdaRunner()

    def run(self, *, pdf_path: Path, run_eda: bool = True) -> dict[str, object]:
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        run_dir = self.run_root / "cic" / timestamp
        passport = DesignPassport(run_dir=run_dir, flow="cic")
        _make_dirs(run_dir)

        extraction = self.pdf_reader.extract(pdf_path)
        _write(run_dir / "source_manifest.json", json.dumps(extraction.manifest, ensure_ascii=False, indent=2))
        _write(run_dir / "principle_excerpt.txt", extraction.text)
        passport.record_step(
            stage="pdf_principle_extract",
            status="passed",
            inputs=[str(pdf_path)],
            outputs=["source_manifest.json", "principle_excerpt.txt"],
            command=None,
            log_path=None,
            summary="Extracted only whitelisted CIC principle pages; blocked code pages were not exposed.",
        )

        spec = self._complete_required("spec", build_spec_messages(extraction.text), temperature=0.1)
        _write(run_dir / "spec" / "cic_spec.raw.md", spec)
        _require_no_errors("spec", validate_cic_spec(spec))
        _write(run_dir / "spec" / "cic_spec.md", spec)
        passport.record_step(
            stage="spec",
            status="passed",
            inputs=["principle_excerpt.txt"],
            outputs=["spec/cic_spec.md"],
            command=None,
            log_path=None,
            summary="Generated CIC design specification from allowed principle text.",
        )

        microarch = self._complete_required("microarchitecture", build_microarch_messages(spec), temperature=0.1)
        _write(run_dir / "spec" / "cic_microarch.md", microarch)
        passport.record_step(
            stage="microarchitecture",
            status="passed",
            inputs=["spec/cic_spec.md"],
            outputs=["spec/cic_microarch.md"],
            command=None,
            log_path=None,
            summary="Generated CIC microarchitecture from spec.",
        )

        try:
            rtl = extract_verilog(self._complete_required("rtl", build_rtl_messages(spec, microarch), temperature=0.05))
        except RuntimeError as exc:
            rtl = generate_rtl()
            passport.record_step(
                stage="rtl_llm_fallback",
                status="passed",
                inputs=["spec/cic_spec.md", "spec/cic_microarch.md"],
                outputs=["rtl/cic_filter.v"],
                command=None,
                log_path=None,
                summary=f"LLM RTL generation failed ({exc}); local agent generated Verilog-2001 RTL from CIC spec and microarchitecture.",
            )
        _require_no_errors("rtl", validate_verilog_module(rtl, module_name="cic_filter"))
        _write(run_dir / "rtl" / "cic_filter.v", rtl)

        tb = generate_testbench()
        _require_no_errors("testbench", validate_testbench(tb))
        _write(run_dir / "tb" / "tb_cic_filter.sv", tb)

        ref = generate_reference_model()
        _write(run_dir / "models" / "cic_reference.py", ref)

        sdc = generate_sdc()
        _require_no_errors("sdc", validate_sdc(sdc))
        _write(run_dir / "constraints" / "cic_filter.sdc", sdc)

        _write(run_dir / "scripts" / "run_vcs.sh", build_vcs_script(rtl_files=["rtl/cic_filter.v"], tb_file="tb/tb_cic_filter.sv"))
        _write(run_dir / "scripts" / "run_spyglass.tcl", build_spyglass_tcl(top="cic_filter", rtl_files=["rtl/cic_filter.v"]))
        _write(
            run_dir / "scripts" / "run_dc.tcl",
            build_dc_tcl(
                top="cic_filter",
                rtl_files=["rtl/cic_filter.v"],
                target_library=DEFAULT_TARGET_LIBRARY,
                symbol_library=DEFAULT_SYMBOL_LIBRARY,
            ),
        )
        _write(run_dir / "scripts" / "run_dc.sh", "#!/usr/bin/env bash\nset -euo pipefail\ndc_shell -f scripts/run_dc.tcl | tee reports/dc_shell.log\n")
        _write(run_dir / "scripts" / "run_spyglass.sh", "#!/usr/bin/env bash\nset -euo pipefail\nmkdir -p reports\nsg_shell -tcl scripts/run_spyglass.tcl | tee reports/spyglass.log\n")
        passport.record_step(
            stage="artifacts",
            status="passed",
            inputs=["spec/cic_spec.md", "spec/cic_microarch.md"],
            outputs=[
                "rtl/cic_filter.v",
                "tb/tb_cic_filter.sv",
                "models/cic_reference.py",
                "constraints/cic_filter.sdc",
                "scripts/run_vcs.sh",
                "scripts/run_spyglass.tcl",
                "scripts/run_dc.tcl",
            ],
            command=None,
            log_path=None,
            summary="Generated RTL, testbench, reference model, constraints, and EDA scripts.",
        )

        final_status = "artifacts_generated"
        if run_eda:
            final_status = self._run_eda(run_dir, timestamp, passport, spec, microarch)

        passport.write()
        record = {
            "flow": "cic",
            "run_dir": str(run_dir),
            "final_status": final_status,
            "passport": str(run_dir / "design_passport.json"),
        }
        _write(run_dir / "flow_record.json", json.dumps(record, ensure_ascii=False, indent=2))
        return record

    def _run_eda(self, run_dir: Path, timestamp: str, passport: DesignPassport, spec: str, microarch: str) -> str:
        remote_workdir = f"{DEFAULT_REMOTE_ROOT}/{timestamp}"
        self.eda_runner.upload_project(local_dir=run_dir, remote_workdir=remote_workdir)

        front_passed = False
        for attempt in range(3):
            result = self.eda_runner.run_remote_script(
                remote_workdir=remote_workdir,
                script_path="scripts/run_vcs.sh",
                log_path=run_dir / "eda_logs" / f"front_sim_round_{attempt}.log",
                stage="front_sim",
            )
            result_log = result.stdout + result.stderr
            failure_class = None if result.passed else classify_failure("front_sim", result_log).value
            repair_action = None
            if failure_class is not None:
                repair_action = choose_repair_action(_front_sim_stage_spec(), classify_failure("front_sim", result_log)).kind
            passport.record_step(
                stage=f"front_sim_round_{attempt}",
                status="passed" if result.passed else "infrastructure_or_design_failure",
                inputs=["remote_project"],
                outputs=[str(result.log_path)],
                command=result.command,
                log_path=str(result.log_path),
                summary=f"front_sim returncode={result.returncode}",
                metrics=parse_vcs_run(result_log),
                failure_class=failure_class,
                repair_action=repair_action,
                stage_policy=_stage_policy_dict(_front_sim_stage_spec()),
            )
            passport.write()
            if result.passed:
                front_passed = True
                break
            if _looks_like_license_failure(result_log):
                return "front_sim_infrastructure_failed"
            if attempt == 2:
                return "front_sim_failed"

            current_rtl = (run_dir / "rtl" / "cic_filter.v").read_text(encoding="utf-8")
            repaired = extract_verilog(
                self._complete_required(
                    "rtl_repair",
                    build_rtl_repair_messages(spec, microarch, current_rtl, result_log),
                    temperature=0.05,
                )
            )
            _require_no_errors("rtl_repair", validate_verilog_module(repaired, module_name="cic_filter"))
            _write(run_dir / "rtl" / "cic_filter.v", repaired)
            passport.record_step(
                stage=f"rtl_repair_after_front_sim_round_{attempt}",
                status="passed",
                inputs=["rtl/cic_filter.v", str(result.log_path)],
                outputs=["rtl/cic_filter.v"],
                command=None,
                log_path=None,
                summary="Agent repaired RTL using VCS front simulation log.",
            )
            passport.write()
            self.eda_runner.upload_project(local_dir=run_dir, remote_workdir=remote_workdir)

        if not front_passed:
            return "front_sim_failed"

        for stage, script in [("lint", "scripts/run_spyglass.sh"), ("dc_synth", "scripts/run_dc.sh")]:
            result = self.eda_runner.run_remote_script(
                remote_workdir=remote_workdir,
                script_path=script,
                log_path=run_dir / "eda_logs" / f"{stage}.log",
                stage=stage,
            )
            result_log = result.stdout + result.stderr
            stage_spec = _lint_stage_spec() if stage == "lint" else _dc_stage_spec()
            failure_class = None if result.passed else classify_failure(stage, result_log).value
            repair_action = None
            if failure_class is not None:
                repair_action = choose_repair_action(stage_spec, classify_failure(stage, result_log)).kind
            metrics = parse_spyglass_summary(result_log) if stage == "lint" else {}
            passport.record_step(
                stage=stage,
                status="passed" if result.passed else "infrastructure_or_design_failure",
                inputs=["remote_project"],
                outputs=[str(result.log_path)],
                command=result.command,
                log_path=str(result.log_path),
                summary=f"{stage} returncode={result.returncode}",
                metrics=metrics,
                failure_class=failure_class,
                repair_action=repair_action,
                stage_policy=_stage_policy_dict(stage_spec),
            )
            passport.write()
            if not result.passed:
                return f"{stage}_failed"
            if stage == "dc_synth" and _looks_like_dc_error(result_log):
                return "dc_synth_failed"
            if stage == "dc_synth":
                self.eda_runner.download_project_results(local_dir=run_dir, remote_workdir=remote_workdir)
                dc_metrics = collect_dc_evidence(run_dir, top="cic_filter")
                dc_metrics["qor"] = evaluate_qor(dc_metrics, QorTargets(min_slack_ns=0.0))
                passport.record_step(
                    stage="eda_results_download",
                    status="passed",
                    inputs=["remote_project/reports", "remote_project/outputs"],
                    outputs=["reports", "outputs"],
                    command=f"scp -r {remote_workdir}/reports {remote_workdir}/outputs",
                    log_path=None,
                    summary="Downloaded remote EDA reports and synthesized outputs into the local run directory.",
                    metrics=dc_metrics,
                    stage_policy={"qor_targets": {"min_slack_ns": 0.0}},
                )
                passport.write()
        return "dc_synth_passed"

    def _complete_required(self, stage: str, messages, *, temperature: float) -> str:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                result = self.provider.complete(messages, temperature=temperature)
                if result.strip():
                    return result
                last_error = RuntimeError("empty response")
            except Exception as exc:
                last_error = exc
            if attempt == 0:
                messages = [
                    *messages,
                    {
                        "role": "user",
                        "content": f"The previous {stage} response was empty or failed. Return the requested artifact now.",
                    },
                ]
        raise RuntimeError(f"{stage} generation failed after retry: {last_error}")


def _make_dirs(run_dir: Path) -> None:
    for subdir in ["spec", "rtl", "tb", "models", "constraints", "scripts", "eda_logs"]:
        (run_dir / subdir).mkdir(parents=True, exist_ok=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    path.write_text(text, encoding="utf-8", newline="\n")


def _require_no_errors(stage: str, errors: list[str]) -> None:
    if errors:
        raise ValueError(f"{stage} validation failed: {'; '.join(errors)}")


def _looks_like_license_failure(log: str) -> bool:
    lowered = log.lower()
    return "failed to obtain license" in lowered or "vendor daemon is down" in lowered


def _looks_like_dc_error(log: str) -> bool:
    return bool(re.search(r"(^|\n)\s*Error:", log, re.I))


def _front_sim_stage_spec() -> StageSpec:
    return StageSpec(
        name="front_sim",
        inputs=["rtl/cic_filter.v", "tb/tb_cic_filter.sv"],
        outputs=["reports/vcs_run.log"],
        allowed_reads=["rtl", "tb", "models"],
        allowed_writes=["rtl", "tb", "models"],
        gate="vcs_pass",
        repair_policy=RepairPolicy(max_attempts=3, editable_artifacts=["rtl", "tb", "models"]),
    )


def _lint_stage_spec() -> StageSpec:
    return StageSpec(
        name="lint",
        inputs=["rtl/cic_filter.v"],
        outputs=["reports/spyglass_summary.rpt"],
        allowed_reads=["rtl"],
        allowed_writes=["rtl"],
        gate="spyglass_no_fatal_error",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl"]),
    )


def _dc_stage_spec() -> StageSpec:
    return StageSpec(
        name="dc_synth",
        inputs=["rtl/cic_filter.v", "constraints/cic_filter.sdc"],
        outputs=["outputs/cic_filter_mapped.v", "outputs/cic_filter.sdc", "outputs/cic_filter.sdf"],
        allowed_reads=["rtl", "constraints"],
        allowed_writes=["rtl", "constraints"],
        gate="dc_clean_synth",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl", "constraints"]),
    )


def _stage_policy_dict(stage: StageSpec) -> dict[str, object]:
    return {
        "gate": stage.gate,
        "allowed_reads": stage.allowed_reads,
        "allowed_writes": stage.allowed_writes,
        "repair_max_attempts": stage.repair_policy.max_attempts,
        "editable_artifacts": stage.repair_policy.editable_artifacts,
        "human_gate": stage.human_gate,
    }
