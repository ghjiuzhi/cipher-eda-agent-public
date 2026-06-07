from __future__ import annotations

import json
import time
from pathlib import Path

from .llm import LLMProvider, extract_verilog
from .prompts import build_generate_messages, build_repair_messages
from .task import TaskConfig
from .verifier import RemoteDockerVerifier, VerificationResult


class RunController:
    def __init__(
        self,
        *,
        task: TaskConfig,
        provider: LLMProvider,
        verifier: RemoteDockerVerifier,
        run_root: Path = Path("runs"),
    ) -> None:
        self.task = task
        self.provider = provider
        self.verifier = verifier
        self.run_root = run_root

    def run(self, *, seed_bug: bool = False) -> dict[str, object]:
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        run_dir = self.run_root / self.task.task_id / timestamp
        run_dir.mkdir(parents=True, exist_ok=True)

        if seed_bug:
            if not self.task.seed_bug_path:
                raise ValueError("Task has no seed_bug_path.")
            current_rtl = self.task.seed_bug_path.read_text(encoding="utf-8")
            initial_source = str(self.task.seed_bug_path)
        else:
            current_rtl = extract_verilog(self.provider.complete(build_generate_messages(self.task)))
            initial_source = "llm"

        rounds: list[dict[str, object]] = []
        final_passed = False
        max_rounds = self.task.max_repair_rounds

        for round_idx in range(max_rounds + 1):
            rtl_path = run_dir / f"round_{round_idx}.v"
            log_path = run_dir / f"round_{round_idx}.log"
            rtl_path.write_text(current_rtl, encoding="utf-8")

            result = self.verifier.verify(
                rtl_path=rtl_path,
                tb_path=self.task.testbench_path,
                run_label=f"{self.task.task_id}_{timestamp}_round_{round_idx}",
                timeout_sec=self.task.timeout_sec,
            )
            log_path.write_text(result.log, encoding="utf-8")
            round_record = _round_record(round_idx, rtl_path, log_path, result)
            rounds.append(round_record)
            self._write_record(run_dir, initial_source, rounds, result.passed)

            if result.passed:
                final_passed = True
                break

            if round_idx >= max_rounds:
                break

            current_rtl = extract_verilog(
                self.provider.complete(
                    build_repair_messages(self.task, current_rtl, result.log),
                    temperature=0.1,
                )
            )

        return self._write_record(run_dir, initial_source, rounds, final_passed)

    def _write_record(
        self,
        run_dir: Path,
        initial_source: str,
        rounds: list[dict[str, object]],
        final_passed: bool,
    ) -> dict[str, object]:
        record: dict[str, object] = {
            "task_id": self.task.task_id,
            "run_dir": str(run_dir),
            "initial_source": initial_source,
            "max_repair_rounds": self.task.max_repair_rounds,
            "final_passed": final_passed,
            "rounds": rounds,
        }
        (run_dir / "run_record.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return record


def _round_record(
    round_idx: int,
    rtl_path: Path,
    log_path: Path,
    result: VerificationResult,
) -> dict[str, object]:
    return {
        "round": round_idx,
        "rtl_path": str(rtl_path),
        "log_path": str(log_path),
        "compile_status": result.compile_pass,
        "simulation_status": result.sim_pass,
        "lint_status": result.lint_pass,
        "synthesis_status": result.synth_pass,
        "passed": result.passed,
        "elapsed_sec": result.elapsed_sec,
        "remote_dir": result.remote_dir,
    }

