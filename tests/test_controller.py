from pathlib import Path

from icer_agent.controller import RunController
from icer_agent.llm import MockProvider
from icer_agent.task import TaskConfig
from icer_agent.verifier import VerificationResult


class FakeVerifier:
    def __init__(self):
        self.calls = 0

    def verify(self, *, rtl_path: Path, tb_path: Path, run_label: str, timeout_sec: int):
        del rtl_path, tb_path, run_label, timeout_sec
        self.calls += 1
        passed = self.calls >= 2
        return VerificationResult(
            passed=passed,
            compile_pass=True,
            sim_pass=passed,
            lint_pass=True,
            synth_pass=True,
            elapsed_sec=0.01,
            log="FAIL" if not passed else "PASS",
            remote_dir="fake",
        )


def test_controller_repairs_after_failed_round(tmp_path):
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    seed = task_dir / "buggy.v"
    tb = task_dir / "tb.v"
    seed.write_text("module adder; endmodule\n", encoding="utf-8")
    tb.write_text("module tb; endmodule\n", encoding="utf-8")
    task = TaskConfig(
        path=task_dir / "task.json",
        task_id="adder",
        natural_language_spec="adder",
        module_signature="module adder(input [3:0] a, input [3:0] b, output [4:0] y);",
        testbench_path=tb,
        rtl_filename="adder.v",
        max_repair_rounds=3,
        timeout_sec=30,
        seed_bug_path=seed,
    )
    verifier = FakeVerifier()
    record = RunController(
        task=task,
        provider=MockProvider(),
        verifier=verifier,  # type: ignore[arg-type]
        run_root=tmp_path / "runs",
    ).run(seed_bug=True)

    assert record["final_passed"] is True
    assert len(record["rounds"]) == 2
    assert verifier.calls == 2

