from __future__ import annotations

import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


DEFAULT_REMOTE = "autumn@192.168.146.129"
DEFAULT_REMOTE_ROOT = "/home/autumn/icer_agent_runs/cic"
DEFAULT_TARGET_LIBRARY = "/home/autumn/Data/asic_source/lib/logic/scc018ug_hd_rvt_tt_v1p8_25c_basic.db"
DEFAULT_SYMBOL_LIBRARY = "/home/autumn/Data/asic_source/lib/logic/scc018ug_hd_rvt.sdb"


@dataclass
class EdaRunResult:
    stage: str
    passed: bool
    command: str
    log_path: Path
    stdout: str
    stderr: str
    returncode: int


def build_remote_run_command(remote_workdir: str, script_path: str) -> str:
    return f"cd {shlex.quote(remote_workdir)} && bash {shlex.quote(script_path)}"


def build_vcs_script(*, rtl_files: list[str], tb_file: str) -> str:
    rtl_args = " ".join(shlex.quote(path) for path in rtl_files)
    tb_arg = shlex.quote(tb_file)
    return f"""#!/usr/bin/env bash
set -euo pipefail
mkdir -p sim reports
vcs -full64 -sverilog -timescale=1ns/1ps -debug_access+all -l reports/vcs_compile.log {rtl_args} {tb_arg} -o simv
./simv -l reports/vcs_run.log
grep -q "PASS" reports/vcs_run.log
"""


def build_spyglass_tcl(*, top: str, rtl_files: list[str]) -> str:
    read_lines = "\n".join(f"read_file -type verilog {path}" for path in rtl_files)
    return f"""set_option enableSV yes
set_option top {top}
{read_lines}
current_goal lint/lint_rtl -top {top}
run_goal
write_report moresimple > reports/spyglass_summary.rpt
exit -force
"""


def build_dc_tcl(*, top: str, rtl_files: list[str], target_library: str, symbol_library: str) -> str:
    read_lines = "\n".join(f"read_verilog {path}" for path in rtl_files)
    return f"""set report_path "./reports"
set output_path "./outputs"
sh mkdir -p $report_path
sh mkdir -p $output_path
set target_library "{target_library}"
set link_library "* $target_library"
set symbol_library "{symbol_library}"
set access_internal_pins true
{read_lines}
set_design_top {top}
current_design {top}
link
uniquify
source constraints/cic_filter.sdc
check_design > $report_path/check_design_pre_compile.rpt
compile_ultra
write -format verilog -hierarchy -output $output_path/{top}_mapped.v
write_sdc $output_path/{top}.sdc
write_sdf $output_path/{top}.sdf
report_area > $report_path/area.rpt
report_power > $report_path/power.rpt
report_timing > $report_path/timing.rpt
check_design > $report_path/check_design.rpt
check_timing > $report_path/check_timing.rpt
exit
"""


class RemoteEdaRunner:
    def __init__(self, *, remote: str = DEFAULT_REMOTE, remote_root: str = DEFAULT_REMOTE_ROOT) -> None:
        self.remote = remote
        self.remote_root = remote_root

    def upload_project(self, *, local_dir: Path, remote_workdir: str) -> None:
        self._run(["ssh", self.remote, f"rm -rf {shlex.quote(remote_workdir)} && mkdir -p {shlex.quote(remote_workdir)}"])
        for child in local_dir.iterdir():
            self._run(["scp", "-r", str(child), f"{self.remote}:{remote_workdir}/"])

    def run_remote_script(self, *, remote_workdir: str, script_path: str, log_path: Path, stage: str) -> EdaRunResult:
        command = build_remote_run_command(remote_workdir, script_path)
        completed = subprocess.run(["ssh", self.remote, command], text=True, capture_output=True, timeout=600)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(completed.stdout + completed.stderr, encoding="utf-8")
        return EdaRunResult(
            stage=stage,
            passed=completed.returncode == 0,
            command=command,
            log_path=log_path,
            stdout=completed.stdout,
            stderr=completed.stderr,
            returncode=completed.returncode,
        )

    def download_project_results(self, *, local_dir: Path, remote_workdir: str) -> None:
        for name in ["reports", "outputs"]:
            target = local_dir / name
            if target.exists():
                shutil.rmtree(target)
            self._run(["scp", "-r", f"{self.remote}:{remote_workdir}/{name}", str(local_dir)])

    @staticmethod
    def _run(args: list[str]) -> None:
        completed = subprocess.run(args, text=True, capture_output=True, timeout=120)
        if completed.returncode != 0:
            raise RuntimeError(completed.stdout + completed.stderr)
