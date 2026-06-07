from pathlib import Path

from icer_agent.runtime.stage import RepairPolicy, StageSpec
from icer_agent.runtime.context import RunContext


def test_stage_spec_describes_portable_stage_contract():
    stage = StageSpec(
        name="front_sim",
        inputs=["rtl/cic_filter.v", "tb/tb_cic_filter.sv"],
        outputs=["reports/vcs_run.log"],
        allowed_reads=["rtl", "tb", "models"],
        allowed_writes=["rtl", "tb"],
        gate="vcs_pass",
        repair_policy=RepairPolicy(max_attempts=3, editable_artifacts=["rtl"]),
        human_gate=False,
    )

    assert stage.name == "front_sim"
    assert stage.can_write("rtl/cic_filter.v")
    assert not stage.can_write("constraints/cic_filter.sdc")
    assert stage.repair_policy.max_attempts == 3


def test_run_context_resolves_artifacts_and_records_metrics(tmp_path):
    context = RunContext(run_dir=tmp_path, flow_id="cic", top_module="cic_filter")

    assert context.artifact_path("rtl/cic_filter.v") == tmp_path / "rtl" / "cic_filter.v"

    context.record_metric("dc_synth", "wns_ns", 4.19)
    context.record_metric("spyglass", "warnings", 0)

    assert context.metrics["dc_synth"]["wns_ns"] == 4.19
    assert context.metrics["spyglass"]["warnings"] == 0
    assert context.to_dict()["top_module"] == "cic_filter"
