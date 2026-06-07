from pathlib import Path
import subprocess

from icer_agent.vivado import (
    VivadoRunResult,
    build_vivado_batch_command,
    build_vivado_implementation_tcl,
    build_vivado_sim_tcl,
    build_vivado_tcl,
    choose_implementation_mode,
    classify_xdc_constraints,
    parse_vivado_metrics,
    refine_power_activity_evidence,
    run_vivado_batch,
)


def test_build_vivado_batch_command_uses_project_script():
    command = build_vivado_batch_command(Path("scripts/run_vivado.tcl"))

    assert command == ["vivado", "-mode", "batch", "-source", "scripts/run_vivado.tcl"]


def test_build_vivado_batch_command_uses_configured_executable():
    command = build_vivado_batch_command(
        Path("scripts/run_vivado.tcl"),
        executable=Path("C:/Programs/Xilinx2023/Vivado/2023.2/bin/vivado.bat"),
    )

    assert command[0] == "C:/Programs/Xilinx2023/Vivado/2023.2/bin/vivado.bat"


def test_parse_vivado_metrics_extracts_utilization_timing_and_power(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "utilization.rpt").write_text(
        """
| Slice LUTs              | 123 | 0 |
| Slice Registers         | 456 | 0 |
| Block RAM Tile          | 2.5 | 0 |
| DSPs                    | 1 | 0 |
""".strip(),
        encoding="utf-8",
    )
    (reports / "timing_summary.rpt").write_text("Design Timing Summary\nWNS(ns)  0.237\n", encoding="utf-8")
    (reports / "power.rpt").write_text("Total On-Chip Power (W)  0.084\n", encoding="utf-8")

    metrics = parse_vivado_metrics(reports)

    assert metrics["lut"] == 123
    assert metrics["ff"] == 456
    assert metrics["bram"] == 2.5
    assert metrics["dsp"] == 1
    assert metrics["wns_ns"] == 0.237
    assert metrics["power_w"] == 0.084


def test_parse_vivado_metrics_extracts_real_vivado_table_format(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "utilization.rpt").write_text(
        """
| Slice LUTs*             | 1222 |     0 |          0 |     32600 |  3.75 |
| Slice Registers         | 1751 |     0 |          0 |     65200 |  2.69 |
| Block RAM Tile |    0 |     0 |          0 |        75 |  0.00 |
| DSPs      |    0 |     0 |          0 |       120 |  0.00 |
""".strip(),
        encoding="utf-8",
    )
    (reports / "timing_summary.rpt").write_text(
        "Setup :            0  Failing Endpoints,  Worst Slack        3.297ns,  Total Violation        0.000ns\n",
        encoding="utf-8",
    )
    (reports / "power.rpt").write_text("| Total On-Chip Power (W)  | 0.102        |\n", encoding="utf-8")

    metrics = parse_vivado_metrics(reports)

    assert metrics["lut"] == 1222
    assert metrics["ff"] == 1751
    assert metrics["bram"] == 0.0
    assert metrics["dsp"] == 0
    assert metrics["wns_ns"] == 3.297
    assert metrics["power_w"] == 0.102


def test_run_vivado_batch_writes_log_from_runner(tmp_path):
    def fake_runner(args, cwd, text, capture_output, timeout):
        assert args == ["vivado", "-mode", "batch", "-source", "scripts/run_vivado.tcl"]
        assert cwd == tmp_path
        return VivadoRunResult.Completed(stdout="ok", stderr="", returncode=0)

    result = run_vivado_batch(
        run_dir=tmp_path,
        script_path=Path("scripts/run_vivado.tcl"),
        executable="vivado",
        runner=fake_runner,
    )

    assert result.passed is True
    assert result.log_path == tmp_path / "vivado.log"
    assert result.log_path.read_text(encoding="utf-8") == "ok"


def test_run_vivado_batch_records_timeout_and_kills_process_tree(tmp_path):
    cleanup_calls = []

    def fake_runner(args, cwd, text, capture_output, timeout):
        exc = subprocess.TimeoutExpired(args, timeout, output="partial stdout", stderr="partial stderr")
        exc.pid = 12345
        raise exc

    result = run_vivado_batch(
        run_dir=tmp_path,
        script_path=Path("scripts/run_vivado.tcl"),
        executable="vivado",
        timeout_sec=7,
        runner=fake_runner,
        process_tree_killer=lambda pid: cleanup_calls.append(pid),
    )

    assert result.passed is False
    assert result.returncode == -1
    assert cleanup_calls == [12345]
    assert "timed out after 7s" in result.log_path.read_text(encoding="utf-8")


def test_build_vivado_sim_tcl_uses_disk_project_for_xsim():
    script = build_vivado_sim_tcl(part="xc7s50csga324-1", tb_top="aes_top_tb")

    assert "create_project sim .sim -force -part $part_name" in script
    assert "launch_simulation" in script
    assert "set_property top aes_top_tb [get_filesets sim_1]" in script


def test_build_vivado_sim_tcl_can_dump_vcd_activity_without_making_sim_fail():
    script = build_vivado_sim_tcl(part="xc7s50csga324-1", tb_top="aes_top_tb", activity_dump=True)

    assert "set activity_vcd_path" in script
    assert "catch {open_vcd $activity_vcd_path}" in script
    assert "catch {log_vcd [get_objects $activity_log_scope]}" in script
    assert "catch {close_vcd}" in script
    assert "run all" in script


def test_build_vivado_sim_tcl_uses_candidate_root_for_activity_after_xsim_changes_cwd():
    script = build_vivado_sim_tcl(part="xc7s50csga324-1", tb_top="aes_top_tb", activity_dump=True)

    assert "set run_root [pwd]" in script
    assert "set activity_dir [file join $run_root activity]" in script
    assert "set activity_vcd_path [file join $activity_dir aes_activity.vcd]" in script
    assert "set activity_log_scope /aes_top_tb/candidate_dut/*" in script
    assert "get_objects $activity_log_scope" in script
    assert "get_objects -r /*" not in script
    assert "file size $activity_vcd_path" in script
    assert "set activity_dump_status dumped" in script


def test_build_vivado_synth_tcl_does_not_read_testbench_sources():
    script = build_vivado_tcl(top_module="aes_top", part="xc7s50csga324-1", clock_period_ns=10.0)

    assert "read_verilog [glob candidates/baseline/rtl/*.v]" in script
    assert "candidates/baseline/tb" not in script


def test_build_vivado_implementation_tcl_runs_place_and_route_reports():
    script = build_vivado_implementation_tcl(
        top_module="aes_top",
        part="xc7s50csga324-1",
        clock_period_ns=10.0,
        synth_directive="AreaOptimized_high",
        place_directive="ExtraNetDelay_high",
        route_directive="PowerOpt",
    )

    assert "synth_design -top $top_module -part $part_name -mode out_of_context -directive AreaOptimized_high" in script
    assert "opt_design" in script
    assert "place_design -directive ExtraNetDelay_high" in script
    assert "route_design -directive PowerOpt" in script
    assert "report_utilization -file $report_dir/implementation_utilization.rpt" in script
    assert "report_utilization -hierarchical -file $report_dir/implementation_utilization_hierarchical.rpt" in script
    assert "report_timing_summary -file $report_dir/implementation_timing_summary.rpt" in script
    assert "report_power -file $report_dir/implementation_power.rpt" in script


def test_build_vivado_implementation_tcl_imports_activity_file_when_present():
    script = build_vivado_implementation_tcl(
        top_module="aes_top",
        part="xc7s50csga324-1",
        clock_period_ns=10.0,
        activity_file="activity/aes_activity.vcd",
    )

    assert "set activity_file activity/aes_activity.vcd" in script
    assert "if {[file exists $activity_file]}" in script
    assert "set activity_strip_path aes_area_diff_tb/candidate_dut" in script
    assert "read_vcd -strip_path $activity_strip_path -out_file $report_dir/activity_unmatched.rpt $activity_file" in script
    assert "set power_activity_source vcd" in script
    assert "activity_power_status.json" in script
    assert "report_power -file $report_dir/implementation_power.rpt" in script


def test_parse_vivado_metrics_reads_power_activity_status(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.091\n", encoding="utf-8")
    (reports / "activity_power_status.json").write_text(
        '{"power_activity_source":"vcd","activity_file":"activity/aes_activity.vcd","activity_import_status":"imported"}',
        encoding="utf-8",
    )

    metrics = parse_vivado_metrics(reports)

    assert metrics["power_w"] == 0.091
    assert metrics["power_activity_source"] == "vcd"
    assert metrics["activity_file"] == "activity/aes_activity.vcd"
    assert metrics["activity_import_status"] == "imported"


def test_refine_power_activity_evidence_marks_zero_annotation_as_fallback():
    metrics = {
        "power_w": 0.097,
        "power_activity_source": "vcd",
        "activity_import_status": "imported",
    }

    refined = refine_power_activity_evidence(metrics, "Command: report_power\n0% of nets annotated\n")

    assert refined["power_activity_source"] == "activity_import_zero_annotated"
    assert refined["activity_import_status"] == "zero_annotated"
    assert refined["activity_annotation_percent"] == 0


def test_refine_power_activity_evidence_keeps_nonzero_annotation_as_vcd():
    metrics = {
        "power_w": 0.087,
        "power_activity_source": "vcd",
        "activity_import_status": "imported",
    }

    refined = refine_power_activity_evidence(metrics, "42% of nets annotated\n")

    assert refined["power_activity_source"] == "vcd"
    assert refined["activity_import_status"] == "imported"
    assert refined["activity_annotation_percent"] == 42


def test_classify_xdc_constraints_detects_clock_only_and_pin_complete(tmp_path):
    constraints = tmp_path / "constraints"
    constraints.mkdir()
    (constraints / "clock.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")

    assert classify_xdc_constraints(constraints) == "clock_only"

    (constraints / "pins.xdc").write_text(
        "set_property PACKAGE_PIN A1 [get_ports clk]\nset_property IOSTANDARD LVCMOS33 [get_ports clk]\n",
        encoding="utf-8",
    )

    assert classify_xdc_constraints(constraints) == "pin_complete"


def test_classify_xdc_constraints_detects_missing_or_partial(tmp_path):
    constraints = tmp_path / "constraints"
    constraints.mkdir()
    (constraints / "partial.xdc").write_text("set_property PACKAGE_PIN A1 [get_ports clk]\n", encoding="utf-8")

    assert classify_xdc_constraints(constraints) == "missing_or_partial"
    assert classify_xdc_constraints(tmp_path / "missing") == "missing_or_partial"


def test_choose_implementation_mode_defaults_to_ooc_without_pin_constraints():
    assert choose_implementation_mode("clock_only") == "out_of_context"
    assert choose_implementation_mode("missing_or_partial") == "out_of_context"
    assert choose_implementation_mode("pin_complete") == "in_context"
    assert choose_implementation_mode("clock_only", configured_mode="out_of_context") == "out_of_context"

    try:
        choose_implementation_mode("clock_only", configured_mode="in_context")
    except ValueError as exc:
        assert "physical_constraints_missing" in str(exc)
    else:
        raise AssertionError("in_context mode should reject clock-only constraints")
