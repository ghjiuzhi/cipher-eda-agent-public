from pathlib import Path

from icer_agent.eda_runner import (
    RemoteEdaRunner,
    build_dc_tcl,
    build_remote_run_command,
    build_spyglass_tcl,
    build_vcs_script,
)


def test_build_remote_run_command_uses_remote_workdir():
    command = build_remote_run_command("/home/autumn/run", "scripts/run_vcs.sh")

    assert "cd /home/autumn/run" in command
    assert "bash scripts/run_vcs.sh" in command


def test_build_vcs_script_compiles_rtl_and_testbench():
    script = build_vcs_script(rtl_files=["rtl/cic_filter.v"], tb_file="tb/tb_cic_filter.sv")

    assert "vcs -full64 -sverilog" in script
    assert "rtl/cic_filter.v" in script
    assert "tb/tb_cic_filter.sv" in script
    assert "./simv" in script


def test_build_spyglass_tcl_sets_top_and_reads_rtl():
    tcl = build_spyglass_tcl(top="cic_filter", rtl_files=["rtl/cic_filter.v"])

    assert "current_goal lint/lint_rtl" in tcl
    assert "cic_filter" in tcl
    assert "rtl/cic_filter.v" in tcl


def test_build_dc_tcl_writes_reports_and_netlist():
    tcl = build_dc_tcl(
        top="cic_filter",
        rtl_files=["rtl/cic_filter.v"],
        target_library="/lib/std.db",
        symbol_library="/lib/std.sdb",
    )

    assert "set_design_top cic_filter" in tcl
    assert "compile_ultra" in tcl
    assert "write -format verilog" in tcl
    assert "report_area" in tcl
    assert "/lib/std.db" in tcl


def test_download_project_results_fetches_reports_and_outputs(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(RemoteEdaRunner, "_run", staticmethod(lambda args: calls.append(args)))
    runner = RemoteEdaRunner(remote="autumn@vm")

    runner.download_project_results(local_dir=tmp_path, remote_workdir="/remote/run")

    assert ["scp", "-r", "autumn@vm:/remote/run/reports", str(tmp_path)] in calls
    assert ["scp", "-r", "autumn@vm:/remote/run/outputs", str(tmp_path)] in calls
