from __future__ import annotations

from typing import Any


FROM_SCRATCH_TRANSITIONS: dict[str, dict[str, Any]] = {
    "from_scratch_aes_true_single_sbox_mode_core": {
        "name": "from_scratch_aes_true_single_sbox_mode_split_core",
        "kind": "from_scratch_aes_true_single_sbox_mode_split_core",
        "direction_id": "from_scratch_sbox_true_single_mode",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_local_sweep",
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "true_single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "state_hold_policy": "minimal_required",
        "resource_backend": "split_decode_lutrom",
    }
}


def generate_from_scratch_followups(
    decisions: dict[str, Any],
    *,
    existing_candidates: set[str],
    already_run: set[str],
    direction_state: dict[str, Any],
    max_followups: int,
) -> dict[str, Any]:
    followups: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    closed = _closed_directions(direction_state)

    for decision in decisions.get("decisions", []):
        if len(followups) >= max(0, max_followups):
            break
        if decision.get("decision") != "promote_new_winner_and_generate_local_sweep":
            continue
        candidate = str(decision.get("candidate") or "")
        transition = _transition_for_candidate(candidate)
        if not transition:
            skipped.append({"candidate": candidate, "reason": "no_known_from_scratch_transition"})
            continue
        direction_id = str(transition.get("direction_id") or decision.get("direction_id") or "")
        if direction_id in closed:
            skipped.append({"candidate": candidate, "reason": "direction_closed"})
            continue
        followup_name = str(transition["name"])
        if followup_name in existing_candidates or followup_name in already_run:
            skipped.append({"candidate": candidate, "reason": "followup_already_exists"})
            continue
        followups.append(dict(transition))

    return {
        "followups": followups,
        "skipped": skipped,
        "stop_reason": "generated_followups" if followups else "no_runnable_followups",
    }


def _closed_directions(direction_state: dict[str, Any]) -> set[str]:
    directions = direction_state.get("directions") or {}
    if isinstance(directions, dict):
        return {str(direction_id) for direction_id, state in directions.items() if dict(state).get("closed")}
    return {
        str(item.get("direction_id"))
        for item in directions
        if isinstance(item, dict) and item.get("closed") and item.get("direction_id")
    }


def _transition_for_candidate(candidate: str) -> dict[str, Any] | None:
    if candidate in FROM_SCRATCH_TRANSITIONS:
        return FROM_SCRATCH_TRANSITIONS[candidate]
    if candidate.startswith("controller_"):
        return FROM_SCRATCH_TRANSITIONS.get(candidate[len("controller_") :])
    return None
