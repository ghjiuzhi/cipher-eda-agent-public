from pathlib import Path

from icer_agent.runtime.evidence import collect_dc_evidence, parse_spyglass_summary, parse_vcs_run
from icer_agent.runtime.qor import QorTargets, evaluate_qor


def test_parse_vcs_run_extracts_pass_checks_and_final_output():
    metrics = parse_vcs_run("PASS checks=1280 final_out=125371\n$finish at simulation time 12836000\n")

    assert metrics["passed"] is True
    assert metrics["checks"] == 1280
    assert metrics["final_out"] == 125371


def test_parse_spyglass_summary_extracts_message_counts():
    log = "Reported Messages:         0 Fatals,    0 Errors,      1 Warnings,      2 Infos"

    metrics = parse_spyglass_summary(log)

    assert metrics == {"fatals": 0, "errors": 0, "warnings": 1, "infos": 2}


def test_collect_dc_evidence_extracts_qor_and_outputs(tmp_path):
    reports = tmp_path / "reports"
    outputs = tmp_path / "outputs"
    reports.mkdir()
    outputs.mkdir()
    (reports / "area.rpt").write_text("Number of cells: 379\nTotal cell area: 14909.798240\n", encoding="utf-8")
    (reports / "timing.rpt").write_text("slack (MET) 4.19\n", encoding="utf-8")
    (outputs / "cic_filter_mapped.v").write_text("module cic_filter; endmodule\n", encoding="utf-8")
    (outputs / "cic_filter.sdf").write_text("(DELAYFILE)\n", encoding="utf-8")
    (outputs / "cic_filter.sdc").write_text("create_clock\n", encoding="utf-8")

    evidence = collect_dc_evidence(tmp_path, top="cic_filter")

    assert evidence["cell_count"] == 379
    assert evidence["cell_area"] == 14909.798240
    assert evidence["wns_ns"] == 4.19
    assert evidence["outputs"]["netlist"] == "outputs/cic_filter_mapped.v"
    assert evidence["outputs"]["sdf"] == "outputs/cic_filter.sdf"


def test_qor_evaluation_reports_target_pass_and_fail():
    passing = evaluate_qor({"wns_ns": 4.19, "cell_area": 100.0}, QorTargets(min_slack_ns=0.0, max_area=200.0))
    failing = evaluate_qor({"wns_ns": -0.1, "cell_area": 300.0}, QorTargets(min_slack_ns=0.0, max_area=200.0))

    assert passing["passed"] is True
    assert failing["passed"] is False
    assert "wns_ns below target" in failing["violations"]
    assert "cell_area above target" in failing["violations"]
