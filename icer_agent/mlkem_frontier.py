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

MLKEM_RESOURCE_MAPPING_FOLLOWUPS: tuple[dict[str, Any], ...] = (
    {
        "name": "mlkem_resource_distributed_rom_lutram",
        "kind": "mlkem_vivado_resource_mapping",
        "algorithmic_frontier": "mlkem_resource_mapping",
        "direction_id": "mlkem_resource_storage_mapping",
        "candidate_tier": "resource_mapping",
        "optimization_type": "area_first_storage_mapping",
        "synth_options": ["-resource_sharing", "on", "-shreg_min_size", "5"],
        "tcl_marker": "ML-KEM resource mapping candidate: distributed ROM/LUTRAM/storage sharing bias.",
        "runnable": True,
    },
    {
        "name": "mlkem_resource_bram_preserve_large_memory",
        "kind": "mlkem_vivado_resource_mapping",
        "algorithmic_frontier": "mlkem_resource_mapping",
        "direction_id": "mlkem_resource_storage_mapping",
        "candidate_tier": "resource_mapping",
        "optimization_type": "area_first_large_memory_preserve",
        "synth_options": ["-resource_sharing", "on", "-flatten_hierarchy", "rebuilt"],
        "tcl_marker": "ML-KEM resource mapping candidate: preserve large memory sharing before algorithm rewrite.",
        "runnable": True,
    },
)

MLKEM_ALGORITHM_STRUCTURE_FOLLOWUPS: tuple[dict[str, Any], ...] = (
    {
        "name": "mlkem_algorithm_mult_no_dsp",
        "kind": "mlkem_vivado_algorithm_binding",
        "algorithmic_frontier": "mlkem_algorithm_structure",
        "direction_id": "mlkem_algorithm_multiplier_backend",
        "candidate_tier": "algorithm_implementation",
        "optimization_type": "area_first_multiplier_backend",
        "target_structures": ["NTT_core_Client", "butterfly_Client", "mult_gen_0", "modular_reduction"],
        "synth_options": ["-max_dsp", "0", "-resource_sharing", "on"],
        "tcl_marker": "ML-KEM algorithm implementation candidate: bind multiplier-heavy NTT axis away from DSP.",
        "functional_promotion_requires_kat": True,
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

    for template in _frontier_phase_templates(closed_directions):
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


def _frontier_phase_templates(closed_directions: set[str]) -> tuple[dict[str, Any], ...]:
    if "vivado_synth_area_directive" not in closed_directions:
        return MLKEM_BASELINE_PPA_FOLLOWUPS
    if "mlkem_resource_storage_mapping" not in closed_directions:
        return MLKEM_RESOURCE_MAPPING_FOLLOWUPS
    if "mlkem_algorithm_multiplier_backend" not in closed_directions:
        return MLKEM_ALGORITHM_STRUCTURE_FOLLOWUPS
    return ()
