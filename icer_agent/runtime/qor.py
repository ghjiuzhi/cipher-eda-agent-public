from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class QorTargets:
    min_slack_ns: float | None = None
    max_area: float | None = None
    max_power_mw: float | None = None


def evaluate_qor(metrics: dict[str, Any], targets: QorTargets) -> dict[str, Any]:
    violations: list[str] = []
    if targets.min_slack_ns is not None and metrics.get("wns_ns") is not None:
        if float(metrics["wns_ns"]) < targets.min_slack_ns:
            violations.append("wns_ns below target")
    if targets.max_area is not None and metrics.get("cell_area") is not None:
        if float(metrics["cell_area"]) > targets.max_area:
            violations.append("cell_area above target")
    if targets.max_power_mw is not None and metrics.get("power_mw") is not None:
        if float(metrics["power_mw"]) > targets.max_power_mw:
            violations.append("power_mw above target")
    return {"passed": not violations, "violations": violations}
