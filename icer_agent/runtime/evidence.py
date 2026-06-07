from __future__ import annotations

import re
from pathlib import Path
from typing import Any


def parse_vcs_run(log: str) -> dict[str, Any]:
    metrics: dict[str, Any] = {"passed": "PASS" in log}
    if match := re.search(r"PASS\s+checks=(\d+)\s+final_out=(\d+)", log):
        metrics["checks"] = int(match.group(1))
        metrics["final_out"] = int(match.group(2))
    elif match := re.search(r"PASS\s+golden_checks=(\d+)\s+final_out=(\d+)", log):
        metrics["checks"] = int(match.group(1))
        metrics["final_out"] = int(match.group(2))
    if match := re.search(r"\$finish at simulation time\s+(\d+)", log):
        metrics["finish_time_ps"] = int(match.group(1))
    return metrics


def parse_spyglass_summary(log: str) -> dict[str, int]:
    match = re.search(
        r"Reported Messages:\s*(\d+)\s+Fatals,\s*(\d+)\s+Errors,\s*(\d+)\s+Warnings,\s*(\d+)\s+Infos",
        log,
        re.I,
    )
    if match:
        return {
            "fatals": int(match.group(1)),
            "errors": int(match.group(2)),
            "warnings": int(match.group(3)),
            "infos": int(match.group(4)),
        }
    match = re.search(r"Total Number of Generated Messages\s*:\s*\d+\s*\((\d+) error,\s*(\d+) warning,\s*(\d+) Infos\)", log, re.I)
    if match:
        return {"fatals": 0, "errors": int(match.group(1)), "warnings": int(match.group(2)), "infos": int(match.group(3))}
    return {"fatals": 0, "errors": 0, "warnings": 0, "infos": 0}


def collect_dc_evidence(run_dir: Path, *, top: str) -> dict[str, Any]:
    reports = run_dir / "reports"
    outputs = run_dir / "outputs"
    evidence: dict[str, Any] = {"outputs": {}}
    area_text = _read_if_exists(reports / "area.rpt")
    timing_text = _read_if_exists(reports / "timing.rpt")
    if match := re.search(r"Number of cells:\s*(\d+)", area_text):
        evidence["cell_count"] = int(match.group(1))
    if match := re.search(r"Total cell area:\s*([0-9.]+)", area_text):
        evidence["cell_area"] = float(match.group(1))
    if match := re.search(r"slack \(MET\)\s*([-0-9.]+)", timing_text, re.I):
        evidence["wns_ns"] = float(match.group(1))
    elif match := re.search(r"slack \(VIOLATED\)\s*([-0-9.]+)", timing_text, re.I):
        evidence["wns_ns"] = float(match.group(1))
    output_map = {
        "netlist": outputs / f"{top}_mapped.v",
        "sdc": outputs / f"{top}.sdc",
        "sdf": outputs / f"{top}.sdf",
    }
    for key, path in output_map.items():
        if path.exists():
            evidence["outputs"][key] = str(path.relative_to(run_dir)).replace("\\", "/")
    return evidence


def _read_if_exists(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore")

