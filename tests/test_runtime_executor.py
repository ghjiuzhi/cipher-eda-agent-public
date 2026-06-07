from pathlib import Path

from icer_agent.passport import DesignPassport
from icer_agent.runtime.context import RunContext
from icer_agent.runtime.executor import EdaRuntimeExecutor, StageRunResult
from icer_agent.runtime.stage import RepairPolicy, StageSpec


def test_runtime_executor_runs_stages_and_records_passport(tmp_path):
    context = RunContext(run_dir=tmp_path, flow_id="demo", top_module="demo_top")
    passport = DesignPassport(run_dir=tmp_path, flow="demo")
    stage = StageSpec(
        name="front_sim",
        inputs=["rtl/demo.v"],
        outputs=["reports/vcs_run.log"],
        allowed_reads=["rtl", "tb"],
        allowed_writes=["rtl"],
        gate="vcs_pass",
        repair_policy=RepairPolicy(max_attempts=1, editable_artifacts=["rtl"]),
    )

    def run_stage(stage_spec: StageSpec, run_context: RunContext) -> StageRunResult:
        assert stage_spec.name == "front_sim"
        assert run_context.top_module == "demo_top"
        return StageRunResult(
            passed=True,
            command="run front_sim",
            log_path=tmp_path / "reports" / "vcs_run.log",
            log="PASS checks=7 final_out=3\n",
            metrics={"checks": 7},
        )

    executor = EdaRuntimeExecutor(context=context, passport=passport, stage_runner=run_stage)
    final_status = executor.run([stage])

    data = passport.to_dict()
    assert final_status == "passed"
    assert data["steps"][0]["stage"] == "front_sim"
    assert data["steps"][0]["metrics"]["checks"] == 7
    assert data["steps"][0]["stage_policy"]["gate"] == "vcs_pass"


def test_runtime_executor_classifies_failed_stage_and_stops(tmp_path):
    context = RunContext(run_dir=tmp_path, flow_id="demo", top_module="demo_top")
    passport = DesignPassport(run_dir=tmp_path, flow="demo")
    stage = StageSpec(
        name="dc_synth",
        inputs=[],
        outputs=[],
        allowed_reads=["rtl", "constraints"],
        allowed_writes=["rtl", "constraints"],
        gate="dc_clean_synth",
        repair_policy=RepairPolicy(max_attempts=1, editable_artifacts=["constraints"]),
    )

    def run_stage(stage_spec: StageSpec, run_context: RunContext) -> StageRunResult:
        return StageRunResult(
            passed=False,
            command="run dc",
            log_path=tmp_path / "dc.log",
            log="Error: Cannot find the specified driving cell",
            metrics={},
        )

    executor = EdaRuntimeExecutor(context=context, passport=passport, stage_runner=run_stage)
    final_status = executor.run([stage])

    step = passport.to_dict()["steps"][0]
    assert final_status == "dc_synth_failed"
    assert step["failure_class"] == "constraint_error"
    assert step["repair_action"] == "repair_constraints"
