from __future__ import annotations

from typing import Any


def score_candidate(metrics: dict[str, Any], baseline: dict[str, Any], weights: dict[str, float]) -> float:
    power = _ratio(metrics.get("power_w"), baseline.get("power_w"))
    area = _ratio(_area(metrics), _area(baseline))
    latency = _ratio(metrics.get("latency_cycles", 1.0), baseline.get("latency_cycles", 1.0))
    return (
        float(weights.get("power", 0.5)) * power
        + float(weights.get("area", 0.3)) * area
        + float(weights.get("latency", 0.2)) * latency
    )


def rank_candidates(candidates: list[dict[str, Any]], *, weights: dict[str, float], min_wns_ns: float = 0.0) -> dict[str, Any]:
    passed = [item for item in candidates if item.get("passed") and float(item.get("metrics", {}).get("wns_ns", -999.0)) >= min_wns_ns]
    rejected = [item for item in candidates if item not in passed]
    baseline_metrics = _baseline_metrics(candidates)
    ranked = []
    for item in passed:
        scored = dict(item)
        scored["score"] = score_candidate(dict(item.get("metrics") or {}), baseline_metrics, weights)
        ranked.append(scored)
    ranked.sort(key=lambda item: (float(item["score"]), str(item["name"])))
    return {"ranked": ranked, "rejected": rejected}


def _baseline_metrics(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    for item in candidates:
        if item.get("name") == "baseline" and item.get("metrics"):
            return dict(item["metrics"])
    for item in candidates:
        if item.get("metrics"):
            return dict(item["metrics"])
    return {}


def _area(metrics: dict[str, Any]) -> float:
    # Keep BRAM visible in area-first scoring. The weight is intentionally
    # conservative and report-only decisions should still show LUT/FF/BRAM
    # separately; this prevents "free" LUT reductions by moving logic into BRAM.
    bram_lut_equiv = float(metrics.get("bram_lut_equiv", 200.0))
    return float(metrics.get("lut", 0.0)) + float(metrics.get("ff", 0.0)) + float(metrics.get("bram", 0.0)) * bram_lut_equiv


def _ratio(value: Any, baseline: Any) -> float:
    if value is None or baseline in {None, 0, 0.0}:
        return 1.0
    return float(value) / float(baseline)
