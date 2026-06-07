from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class VerificationResult:
    passed: bool
    compile_pass: bool
    sim_pass: bool
    lint_pass: bool
    synth_pass: bool
    elapsed_sec: float
    log: str
    remote_dir: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class RemoteDockerVerifier:
    def __init__(self, *, remote: str, image: str) -> None:
        self.remote = remote
        self.image = image

    def verify(self, *, rtl_path: Path, tb_path: Path, run_label: str, timeout_sec: int) -> VerificationResult:
        start = time.monotonic()
        safe_label = re.sub(r"[^A-Za-z0-9_.-]", "_", run_label)
        remote_dir = f"~/icer_runs/{safe_label}"
        rtl_name = rtl_path.name
        tb_name = tb_path.name

        self._run(["ssh", self.remote, f"rm -rf {remote_dir} && mkdir -p {remote_dir}"], timeout=timeout_sec)
        self._run(["scp", str(rtl_path), str(tb_path), f"{self.remote}:{remote_dir}/"], timeout=timeout_sec)

        container_script = _container_script(rtl_name, tb_name)
        remote_command = (
            f"cd {remote_dir} && "
            f"timeout {int(timeout_sec)}s docker run --rm -v \"$PWD:/workspace\" "
            f"{shlex.quote(self.image)} bash -lc {shlex.quote(container_script)}"
        )
        completed = subprocess.run(
            ["ssh", self.remote, remote_command],
            text=True,
            capture_output=True,
            timeout=timeout_sec + 10,
        )
        log = completed.stdout + completed.stderr
        statuses = _parse_statuses(log)
        elapsed = round(time.monotonic() - start, 3)
        return VerificationResult(
            passed=all(statuses.values()),
            compile_pass=statuses["compile"],
            sim_pass=statuses["simulate"],
            lint_pass=statuses["lint"],
            synth_pass=statuses["synth"],
            elapsed_sec=elapsed,
            log=log,
            remote_dir=remote_dir,
        )

    @staticmethod
    def _run(args: list[str], *, timeout: int) -> None:
        completed = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
        if completed.returncode != 0:
            raise RuntimeError(
                json.dumps(
                    {
                        "command": args,
                        "returncode": completed.returncode,
                        "stdout": completed.stdout,
                        "stderr": completed.stderr,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )


def _container_script(rtl_name: str, tb_name: str) -> str:
    rtl = shlex.quote(rtl_name)
    tb = shlex.quote(tb_name)
    return f"""
set +e
cd /workspace

echo "__ICER_STEP__ compile"
iverilog -g2012 -o sim.out {rtl} {tb}
compile=$?
echo "__ICER_STATUS__ compile=$compile"

if [ "$compile" -eq 0 ]; then
  echo "__ICER_STEP__ simulate"
  vvp sim.out
  simulate=$?
else
  echo "Simulation skipped because compile failed."
  simulate=99
fi
echo "__ICER_STATUS__ simulate=$simulate"

echo "__ICER_STEP__ lint"
verilator --lint-only {rtl}
lint=$?
echo "__ICER_STATUS__ lint=$lint"

echo "__ICER_STEP__ synth"
yosys -q -p "read_verilog {rtl}; synth; stat"
synth=$?
echo "__ICER_STATUS__ synth=$synth"

exit 0
"""


def _parse_statuses(log: str) -> dict[str, bool]:
    result = {"compile": False, "simulate": False, "lint": False, "synth": False}
    for name, code in re.findall(r"__ICER_STATUS__\s+(\w+)=(\d+)", log):
        if name in result:
            result[name] = code == "0"
    if re.search(r"(?m)^FAIL\b", log):
        result["simulate"] = False
    return result
