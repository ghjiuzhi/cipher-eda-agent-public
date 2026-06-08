from __future__ import annotations

from typing import Any

from .from_scratch_capabilities import candidate_capability, recommended_axis_capability


FROM_SCRATCH_TRANSITIONS: dict[str, dict[str, Any]] = {
    "from_scratch_aes_true_single_sbox_mode_core": {
        "name": "from_scratch_aes_true_single_sbox_mode_split_core",
        "kind": "from_scratch_aes_true_single_sbox_mode_split_core",
        "direction_id": "from_scratch_sbox_true_single_mode_split",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_local_sweep",
    },
    "from_scratch_aes_true_single_sbox_mode_split_core": {
        "name": "from_scratch_aes_composite_field_sbox_core",
        "kind": "from_scratch_aes_composite_field_sbox_core",
        "direction_id": "from_scratch_composite_field_sbox",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_architecture_axis",
    },
    "from_scratch_aes_composite_field_sbox_core": {
        "name": "from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
        "kind": "from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
        "direction_id": "from_scratch_key_schedule_register_prune",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_architecture_axis",
    },
    "from_scratch_aes_true_single_sbox_mode_rolling_prune_core": {
        "name": "from_scratch_aes_rolling_wordserial_core",
        "kind": "from_scratch_aes_rolling_wordserial_core",
        "direction_id": "from_scratch_datapath_word_serial_sbox",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_architecture_axis",
    },
    "from_scratch_aes_rolling_wordserial_core": {
        "name": "from_scratch_aes_rolling_byteserial_core",
        "kind": "from_scratch_aes_rolling_byteserial_core",
        "direction_id": "from_scratch_datapath_byte_serial_sbox",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_architecture_axis",
    },
    "from_scratch_aes_rolling_byteserial_core": {
        "name": "from_scratch_aes_rolling_wordserial_colserial_core",
        "kind": "from_scratch_aes_rolling_wordserial_colserial_core",
        "direction_id": "from_scratch_mixcolumns_column_serial",
        "candidate_tier": "architecture",
        "optimization_type": "algorithmic_architecture_axis",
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
    dominated_directions: list[dict[str, Any]] = []
    closed = _closed_directions(direction_state)

    for decision in decisions.get("decisions", []):
        dominated = _dominated_direction_record(decision)
        if dominated:
            dominated_directions.append(dominated)
        if _is_dominated_mode_split(decision):
            if len(followups) < max(0, max_followups):
                _append_transition_followup(
                    followups,
                    skipped,
                    candidate=str(decision.get("candidate") or ""),
                    decision=decision,
                    existing_candidates=existing_candidates,
                    already_run=already_run,
                    closed=closed,
                )
            continue
        if _is_rejected_composite_field(decision):
            if len(followups) < max(0, max_followups):
                _append_transition_followup(
                    followups,
                    skipped,
                    candidate=str(decision.get("candidate") or ""),
                    decision=decision,
                    existing_candidates=existing_candidates,
                    already_run=already_run,
                    closed=closed,
                )
            continue
        if _is_rejected_rolling_prune(decision):
            if len(followups) < max(0, max_followups):
                _append_transition_followup(
                    followups,
                    skipped,
                    candidate=str(decision.get("candidate") or ""),
                    decision=decision,
                    existing_candidates=existing_candidates,
                    already_run=already_run,
                    closed=closed,
                )
            continue
        if _is_rejected_serial_datapath_candidate(decision):
            if len(followups) < max(0, max_followups):
                _append_transition_followup(
                    followups,
                    skipped,
                    candidate=str(decision.get("candidate") or ""),
                    decision=decision,
                    existing_candidates=existing_candidates,
                    already_run=already_run,
                    closed=closed,
                )
            continue
        if len(followups) >= max(0, max_followups):
            break
        if decision.get("decision") != "promote_new_winner_and_generate_local_sweep":
            continue
        candidate = str(decision.get("candidate") or "")
        if _is_composite_field_candidate(candidate):
            skipped.append({"candidate": candidate, "reason": "composite_field_promoted_no_register_prune_followup"})
            continue
        _append_transition_followup(
            followups,
            skipped,
            candidate=candidate,
            decision=decision,
            existing_candidates=existing_candidates,
            already_run=already_run,
            closed=closed,
        )

    return {
        "followups": followups,
        "skipped": skipped,
        "dominated_directions": dominated_directions,
        "recommended_next_axes": _recommended_next_axes(dominated_directions),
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


def _append_transition_followup(
    followups: list[dict[str, Any]],
    skipped: list[dict[str, str]],
    *,
    candidate: str,
    decision: dict[str, Any],
    existing_candidates: set[str],
    already_run: set[str],
    closed: set[str],
) -> None:
    transition = _transition_for_candidate(candidate)
    if not transition:
        skipped.append({"candidate": candidate, "reason": "no_known_from_scratch_transition"})
        return
    followup = transition_followup_candidate(transition)
    if followup is None:
        skipped.append({"candidate": candidate, "reason": "missing_rtl_generator"})
        return
    direction_id = str(transition.get("direction_id") or decision.get("direction_id") or "")
    parent_direction_id = str(decision.get("direction_id") or "")
    if direction_id in closed or parent_direction_id in closed:
        skipped.append({"candidate": candidate, "reason": "direction_closed"})
        return
    followup_name = str(transition["name"])
    if followup_name in existing_candidates or followup_name in already_run:
        skipped.append({"candidate": candidate, "reason": "followup_already_exists"})
        return
    followups.append(followup)


def transition_followup_candidate(
    transition: dict[str, Any],
    *,
    seed_metrics: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    followup = dict(candidate_capability(str(transition.get("kind") or transition.get("name") or "")))
    if not followup.get("runnable"):
        return None
    followup.update(dict(transition))
    if seed_metrics is not None:
        followup["seed_lut"] = seed_metrics.get("lut")
        followup["seed_ff"] = seed_metrics.get("ff")
        followup["seed_bram"] = seed_metrics.get("bram", 0)
    return followup


def _is_dominated_mode_split(decision: dict[str, Any]) -> bool:
    return (
        str(decision.get("candidate") or "").endswith("from_scratch_aes_true_single_sbox_mode_split_core")
        and decision.get("decision") == "record_evidence_candidate_not_better"
    )


def _dominated_direction_record(decision: dict[str, Any]) -> dict[str, Any] | None:
    candidate = str(decision.get("candidate") or "")
    if "from_scratch" not in candidate:
        return None
    if decision.get("decision") != "record_evidence_candidate_not_better":
        return None
    direction_id = str(decision.get("direction_id") or candidate)
    if not direction_id:
        return None
    return {
        "direction_id": direction_id,
        "candidate": candidate,
        "reason": str(decision.get("reason") or ""),
        "area_delta_to_current_best": decision.get("area_delta_to_current_best"),
    }


def _is_rejected_composite_field(decision: dict[str, Any]) -> bool:
    if not _is_composite_field_candidate(str(decision.get("candidate") or "")):
        return False
    reason = str(decision.get("reason") or "")
    if decision.get("decision") == "record_evidence_candidate_not_better":
        return reason in {"implementation_rejected_by_hard_constraints", "does_not_beat_current_no_bram_best"}
    return decision.get("decision") == "abandon_candidate" and reason == "tool_timeout"


def _is_composite_field_candidate(candidate: str) -> bool:
    return candidate.endswith("from_scratch_aes_composite_field_sbox_core")


def _is_rejected_rolling_prune(decision: dict[str, Any]) -> bool:
    return (
        str(decision.get("candidate") or "").endswith("from_scratch_aes_true_single_sbox_mode_rolling_prune_core")
        and decision.get("decision") == "record_evidence_candidate_not_better"
        and str(decision.get("reason") or "") == "does_not_beat_current_no_bram_best"
    )


def _is_rejected_serial_datapath_candidate(decision: dict[str, Any]) -> bool:
    candidate = str(decision.get("candidate") or "")
    return (
        candidate.endswith("from_scratch_aes_rolling_wordserial_core")
        or candidate.endswith("from_scratch_aes_rolling_byteserial_core")
    ) and decision.get("decision") == "record_evidence_candidate_not_better" and str(
        decision.get("reason") or ""
    ) == "does_not_beat_current_no_bram_best"


def _recommended_next_axes(dominated_directions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not any(item.get("direction_id") == "from_scratch_sbox_true_single_mode_split" for item in dominated_directions):
        return []
    return []
