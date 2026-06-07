from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class VivadoRunResult:
    passed: bool
    command: str
    log_path: Path
    stdout: str
    stderr: str
    returncode: int

    @dataclass(frozen=True)
    class Completed:
        stdout: str
        stderr: str
        returncode: int


def build_vivado_batch_command(script_path: Path, *, executable: str | Path = "vivado") -> list[str]:
    executable_text = executable.as_posix() if isinstance(executable, Path) else str(executable).replace("\\", "/")
    return [executable_text, "-mode", "batch", "-source", script_path.as_posix()]


def classify_xdc_constraints(constraints_dir: Path) -> str:
    if not constraints_dir.exists():
        return "missing_or_partial"
    text = "\n".join(path.read_text(encoding="utf-8", errors="ignore") for path in sorted(constraints_dir.glob("*.xdc")))
    if not text.strip():
        return "missing_or_partial"
    has_clock = bool(re.search(r"\bcreate_clock\b", text))
    has_package_pin = bool(re.search(r"\bPACKAGE_PIN\b", text))
    has_iostandard = bool(re.search(r"\bIOSTANDARD\b", text))
    if has_package_pin and has_iostandard:
        return "pin_complete"
    if has_clock and not has_package_pin and not has_iostandard:
        return "clock_only"
    return "missing_or_partial"


def choose_implementation_mode(constraint_completeness: str, *, configured_mode: str | None = None) -> str:
    if configured_mode in {None, "", "auto"}:
        return "in_context" if constraint_completeness == "pin_complete" else "out_of_context"
    if configured_mode not in {"in_context", "out_of_context"}:
        raise ValueError(f"Unknown implementation mode: {configured_mode}")
    if configured_mode == "in_context" and constraint_completeness != "pin_complete":
        raise ValueError(f"physical_constraints_missing: in_context implementation requires pin_complete XDC, got {constraint_completeness}.")
    return configured_mode


def run_vivado_batch(
    *,
    run_dir: Path,
    script_path: Path,
    executable: str | Path = "vivado",
    timeout_sec: int = 1800,
    runner: Callable[..., VivadoRunResult.Completed] | None = None,
    process_tree_killer: Callable[[int], None] | None = None,
    log_name: str = "vivado.log",
) -> VivadoRunResult:
    command = build_vivado_batch_command(script_path, executable=executable)
    killer = process_tree_killer or _kill_process_tree
    try:
        if runner is None:
            completed = _run_with_popen(command, cwd=run_dir, timeout_sec=timeout_sec, process_tree_killer=killer)
        else:
            completed = runner(command, cwd=run_dir, text=True, capture_output=True, timeout=timeout_sec)
    except subprocess.TimeoutExpired as exc:
        pid = getattr(exc, "pid", None)
        if isinstance(pid, int):
            killer(pid)
        completed = VivadoRunResult.Completed(
            stdout=str(exc.output or ""),
            stderr=str(exc.stderr or "") + f"\nVivado batch timed out after {timeout_sec}s; attempted process-tree cleanup.\n",
            returncode=-1,
        )
    log_path = run_dir / log_name
    log_path.write_text((completed.stdout or "") + (completed.stderr or ""), encoding="utf-8")
    return VivadoRunResult(
        passed=completed.returncode == 0,
        command=" ".join(command),
        log_path=log_path,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
        returncode=completed.returncode,
    )


def _run_with_popen(
    command: list[str],
    *,
    cwd: Path,
    timeout_sec: int,
    process_tree_killer: Callable[[int], None],
) -> VivadoRunResult.Completed:
    process = subprocess.Popen(command, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = process.communicate(timeout=timeout_sec)
        return VivadoRunResult.Completed(stdout=stdout or "", stderr=stderr or "", returncode=process.returncode)
    except subprocess.TimeoutExpired:
        process_tree_killer(process.pid)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
        return VivadoRunResult.Completed(
            stdout=stdout or "",
            stderr=(stderr or "") + f"\nVivado batch timed out after {timeout_sec}s; attempted process-tree cleanup.\n",
            returncode=-1,
        )


def _kill_process_tree(pid: int) -> None:
    if pid <= 0:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], text=True, capture_output=True, timeout=30)
    except Exception:
        try:
            subprocess.run(["kill", "-TERM", f"-{pid}"], text=True, capture_output=True, timeout=30)
        except Exception:
            pass


def parse_vivado_metrics(reports_dir: Path) -> dict[str, Any]:
    utilization = _read_if_exists(reports_dir / "implementation_utilization.rpt") or _read_if_exists(reports_dir / "utilization.rpt")
    timing = _read_if_exists(reports_dir / "implementation_timing_summary.rpt") or _read_if_exists(reports_dir / "timing_summary.rpt")
    power = _read_if_exists(reports_dir / "implementation_power.rpt") or _read_if_exists(reports_dir / "power.rpt")
    metrics: dict[str, Any] = {}

    if value := _parse_table_value(utilization, "Slice LUTs"):
        metrics["lut"] = int(float(value))
    if value := _parse_table_value(utilization, "Slice Registers"):
        metrics["ff"] = int(float(value))
    if value := _parse_table_value(utilization, "Block RAM Tile"):
        metrics["bram"] = float(value)
    if value := _parse_table_value(utilization, "DSPs"):
        metrics["dsp"] = int(float(value))
    if match := re.search(r"\bWNS\(ns\)\s+(-?\d+(?:\.\d+)?)", timing):
        metrics["wns_ns"] = float(match.group(1))
    elif match := re.search(r"Worst Slack\s+(-?\d+(?:\.\d+)?)ns", timing, re.I):
        metrics["wns_ns"] = float(match.group(1))
    if match := re.search(r"Total On-Chip Power \(W\)\s+\|?\s*(\d+(?:\.\d+)?)", power):
        metrics["power_w"] = float(match.group(1))
    if metrics.get("power_w") is not None:
        metrics["power_activity_source"] = "vectorless"
    metrics.update(_read_activity_power_status(reports_dir / "activity_power_status.json"))
    return metrics


def refine_power_activity_evidence(metrics: dict[str, Any], log_text: str) -> dict[str, Any]:
    refined = dict(metrics)
    match = re.search(r"\b(\d+)%\s+of\s+nets\s+annotated\b", log_text, re.I)
    if not match:
        return refined
    percent = int(match.group(1))
    refined["activity_annotation_percent"] = percent
    if (
        percent == 0
        and refined.get("power_activity_source") in {"vcd", "saif"}
        and refined.get("activity_import_status") == "imported"
    ):
        refined["power_activity_source"] = "activity_import_zero_annotated"
        refined["activity_import_status"] = "zero_annotated"
    return refined


def build_vivado_tcl(*, top_module: str, part: str, clock_period_ns: float, strategy: str | None = None) -> str:
    strategy_line = f"synth_design -top $top_module -part $part_name -directive {strategy}" if strategy else "synth_design -top $top_module -part $part_name"
    return f"""set top_module {top_module}
set part_name {part}
set report_dir reports
set output_dir outputs
file mkdir $report_dir
file mkdir $output_dir
create_project -in_memory -part $part_name
read_verilog [glob candidates/baseline/rtl/*.v]
if {{[llength [glob -nocomplain candidates/baseline/constraints/*.xdc]] > 0}} {{
  read_xdc [glob -nocomplain candidates/baseline/constraints/*.xdc]
}} else {{
  create_clock -period {clock_period_ns} [get_ports clk]
}}
{strategy_line}
report_utilization -file $report_dir/utilization.rpt
report_timing_summary -file $report_dir/timing_summary.rpt
report_power -file $report_dir/power.rpt
write_checkpoint -force $output_dir/${{top_module}}_synth.dcp
"""


def build_vivado_implementation_tcl(
    *,
    top_module: str,
    part: str,
    clock_period_ns: float,
    synth_directive: str | None = None,
    place_directive: str | None = None,
    route_directive: str | None = None,
    out_of_context: bool = True,
    activity_file: str | None = None,
    activity_strip_path: str = "aes_area_diff_tb/candidate_dut",
) -> str:
    mode_part = " -mode out_of_context" if out_of_context else ""
    synth_line = (
        f"synth_design -top $top_module -part $part_name{mode_part} -directive {synth_directive}"
        if synth_directive
        else f"synth_design -top $top_module -part $part_name{mode_part}"
    )
    place_line = f"place_design -directive {place_directive}" if place_directive else "place_design"
    route_line = f"route_design -directive {route_directive}" if route_directive else "route_design"
    return f"""set top_module {top_module}
set part_name {part}
set report_dir reports
set output_dir outputs
file mkdir $report_dir
file mkdir $output_dir
create_project -in_memory -part $part_name
read_verilog [glob rtl/*.v]
if {{[llength [glob -nocomplain constraints/*.xdc]] > 0}} {{
  read_xdc [glob -nocomplain constraints/*.xdc]
}} else {{
  create_clock -period {clock_period_ns} [get_ports clk]
}}
{synth_line}
opt_design
{place_line}
{route_line}
{_activity_import_tcl(activity_file, activity_strip_path=activity_strip_path)}
report_utilization -file $report_dir/implementation_utilization.rpt
report_utilization -hierarchical -file $report_dir/implementation_utilization_hierarchical.rpt
report_timing_summary -file $report_dir/implementation_timing_summary.rpt
report_power -file $report_dir/implementation_power.rpt
{_activity_status_tcl(activity_file)}
report_route_status -file $report_dir/route_status.rpt
report_drc -file $report_dir/drc.rpt
write_checkpoint -force $output_dir/${{top_module}}_impl.dcp
"""


def build_vivado_sim_tcl(*, part: str, tb_top: str, activity_dump: bool = False) -> str:
    return f"""set part_name {part}
set report_dir reports
set run_root [pwd]
file mkdir $report_dir
create_project sim .sim -force -part $part_name
read_verilog [glob rtl/*.v]
if {{[llength [glob -nocomplain tb/*.v tb/*.sv]] > 0}} {{
  read_verilog -sv [glob -nocomplain tb/*.v tb/*.sv]
}}
set_property top {tb_top} [get_filesets sim_1]
update_compile_order -fileset sources_1
update_compile_order -fileset sim_1
launch_simulation
{_activity_dump_tcl(activity_dump, tb_top=tb_top)}
run all
{_activity_close_tcl(activity_dump)}
close_sim
close_project
"""


def _parse_table_value(text: str, label: str) -> str | None:
    optional_star = r"\*?" if label == "Slice LUTs" else ""
    pattern = rf"\|\s*{re.escape(label)}{optional_star}\s*\|\s*([0-9.]+)\s*\|"
    match = re.search(pattern, text)
    return match.group(1) if match else None


def _read_if_exists(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore")


def _activity_dump_tcl(activity_dump: bool, *, tb_top: str) -> str:
    if not activity_dump:
        return ""
    return """set activity_dir [file join $run_root activity]
file mkdir $activity_dir
set activity_vcd_path [file join $activity_dir aes_activity.vcd]
set activity_status_path [file join $activity_dir sim_activity_status.txt]
set activity_log_scope /__TB_TOP__/candidate_dut/*
set power_activity_source activity_dump_failed
set activity_dump_status not_started
if {[catch {open_vcd $activity_vcd_path} activity_msg]} {
  set activity_dump_status open_failed
} else {
  if {[catch {log_vcd [get_objects $activity_log_scope]} activity_log_msg]} {
    set activity_dump_status log_failed
  } else {
    set activity_dump_status dumping
  }
}""".replace("__TB_TOP__", tb_top)


def _activity_close_tcl(activity_dump: bool) -> str:
    if not activity_dump:
        return ""
    return """catch {close_vcd}
if {[file exists $activity_vcd_path] && [file size $activity_vcd_path] > 0} {
  set power_activity_source vcd
  set activity_dump_status dumped
} elseif {$activity_dump_status eq "dumping"} {
  set power_activity_source activity_dump_failed
  set activity_dump_status missing_after_dump
}
set activity_status_fh [open $activity_status_path w]
puts $activity_status_fh "power_activity_source=$power_activity_source"
puts $activity_status_fh "activity_file=$activity_vcd_path"
puts $activity_status_fh "activity_dump_status=$activity_dump_status"
close $activity_status_fh"""


def _activity_import_tcl(activity_file: str | None, *, activity_strip_path: str) -> str:
    if not activity_file:
        return """set power_activity_source vectorless
set activity_import_status not_requested
set activity_file none"""
    if activity_file.lower().endswith(".saif"):
        read_command = "read_saif -strip_path $activity_strip_path -out_file $report_dir/activity_unmatched.rpt $activity_file"
        source = "saif"
    else:
        read_command = "read_vcd -strip_path $activity_strip_path -out_file $report_dir/activity_unmatched.rpt $activity_file"
        source = "vcd"
    return f"""set power_activity_source vectorless
set activity_import_status missing
set activity_file {activity_file}
set activity_strip_path {activity_strip_path}
if {{[file exists $activity_file]}} {{
  if {{[catch {{{read_command}}} activity_import_msg]}} {{
    set power_activity_source activity_import_failed
    set activity_import_status failed
  }} else {{
    set power_activity_source {source}
    set activity_import_status imported
  }}
}}"""


def _activity_status_tcl(activity_file: str | None) -> str:
    if activity_file is None:
        activity_file = "none"
    return """set activity_status_path "$report_dir/activity_power_status.json"
set activity_status_fh [open $activity_status_path w]
puts $activity_status_fh "{"
puts $activity_status_fh "  \\"power_activity_source\\": \\"$power_activity_source\\","
puts $activity_status_fh "  \\"activity_file\\": \\"$activity_file\\","
puts $activity_status_fh "  \\"activity_import_status\\": \\"$activity_import_status\\""
puts $activity_status_fh "}"
close $activity_status_fh"""


def _read_activity_power_status(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except json.JSONDecodeError:
        return {"power_activity_source": "activity_import_failed", "activity_import_status": "status_parse_failed"}
    if not isinstance(data, dict):
        return {"power_activity_source": "activity_import_failed", "activity_import_status": "status_parse_failed"}
    allowed = {"power_activity_source", "activity_file", "activity_import_status"}
    return {key: value for key, value in data.items() if key in allowed}
