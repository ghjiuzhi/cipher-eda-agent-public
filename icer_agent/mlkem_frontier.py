from __future__ import annotations

from typing import Any


MLKEM_BASELINE_PPA_FOLLOWUPS: tuple[dict[str, Any], ...] = (
    {
        "name": "mlkem_synth_area_optimized_high",
        "kind": "mlkem_vivado_synth_directive",
        "algorithmic_frontier": "mlkem_baseline_ppa",
        "direction_id": "vivado_synth_area_directive",
        "candidate_tier": "tool_directive",
        "optimization_type": "area_first_synth_directive",
        "synth_directive": "AreaOptimized_high",
        "runnable": True,
    },
    {
        "name": "mlkem_synth_area_optimized_medium",
        "kind": "mlkem_vivado_synth_directive",
        "algorithmic_frontier": "mlkem_baseline_ppa",
        "direction_id": "vivado_synth_area_directive",
        "candidate_tier": "tool_directive",
        "optimization_type": "area_first_synth_directive",
        "synth_directive": "AreaOptimized_medium",
        "runnable": True,
    },
    {
        "name": "mlkem_synth_runtime_optimized",
        "kind": "mlkem_vivado_synth_directive",
        "algorithmic_frontier": "mlkem_baseline_ppa",
        "direction_id": "vivado_synth_explore_directive",
        "candidate_tier": "tool_directive",
        "optimization_type": "timing_recovery_synth_directive",
        "synth_directive": "RuntimeOptimized",
        "runnable": True,
    },
)


def generate_mlkem_followups(
    summary: dict[str, Any],
    *,
    already_run: set[str],
    existing_candidates: set[str],
    closed_directions: set[str],
    max_followups: int,
) -> dict[str, Any]:
    followups: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    ranked = list(summary.get("ranked") or [])
    if not ranked:
        return {"followups": [], "skipped": [], "stop_reason": "no_ranked_baseline", "closed_directions": []}
    if str(dict(ranked[0]).get("name") or "") != "baseline":
        return {"followups": [], "skipped": [], "stop_reason": "best_candidate_not_baseline", "closed_directions": []}

    for template in MLKEM_BASELINE_PPA_FOLLOWUPS:
        candidate = str(template["name"])
        direction = str(template["direction_id"])
        if direction in closed_directions:
            skipped.append({"candidate": candidate, "reason": "direction_closed"})
            continue
        if candidate in existing_candidates or candidate in already_run:
            skipped.append({"candidate": candidate, "reason": "followup_already_exists"})
            continue
        followups.append(dict(template))
        if len(followups) >= max(0, max_followups):
            break

    return {
        "followups": followups,
        "skipped": skipped,
        "stop_reason": "generated_followups" if followups else "no_runnable_followups",
        "closed_directions": [],
    }
