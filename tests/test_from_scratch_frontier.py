from icer_agent.candidates import _default_tier
from icer_agent.from_scratch_capabilities import candidate_capability, recommended_axis_capability, runnable_from_scratch_kinds
from icer_agent.from_scratch_frontier import (
    FROM_SCRATCH_TRANSITIONS,
    generate_from_scratch_followups,
    transition_followup_candidate,
)


CAPABILITY_METADATA_KEYS = {
    "algorithmic_frontier",
    "microarchitecture_family",
    "sbox_ports",
    "key_schedule_mode",
    "mixcolumns_mode",
    "state_hold_policy",
    "resource_backend",
}


def test_from_scratch_transitions_do_not_duplicate_capability_metadata():
    for transition in FROM_SCRATCH_TRANSITIONS.values():
        assert CAPABILITY_METADATA_KEYS.isdisjoint(transition)


def test_from_scratch_transition_followup_builder_enriches_from_registry():
    followup = transition_followup_candidate(
        FROM_SCRATCH_TRANSITIONS["from_scratch_aes_true_single_sbox_mode_core"],
        seed_metrics={"lut": 1299, "ff": 604, "bram": 0},
    )

    assert followup["name"] == "from_scratch_aes_true_single_sbox_mode_split_core"
    assert followup["kind"] == "from_scratch_aes_true_single_sbox_mode_split_core"
    assert followup["algorithmic_frontier"] == "from_scratch_aes"
    assert followup["resource_backend"] == "split_decode_lutrom"
    assert followup["seed_lut"] == 1299
    assert followup["seed_ff"] == 604
    assert followup["seed_bram"] == 0


def test_from_scratch_runnable_registry_is_candidate_tier_source_of_truth():
    runnable = runnable_from_scratch_kinds()

    assert "from_scratch_aes_true_single_sbox_mode_core" in runnable
    assert "from_scratch_aes_composite_field_sbox_core" in runnable
    assert all(_default_tier(kind) == "architecture" for kind in runnable)
    assert all(candidate_capability(kind)["runnable"] is True for kind in runnable)


def test_from_scratch_capability_registry_marks_existing_generators_runnable():
    capability = candidate_capability("from_scratch_aes_true_single_sbox_mode_core")

    assert capability["runnable"] is True
    assert capability["kind"] == "from_scratch_aes_true_single_sbox_mode_core"
    assert capability["algorithmic_frontier"] == "from_scratch_aes"
    assert capability["microarchitecture_family"] == "true_single_sbox"
    assert capability["sbox_ports"] == 1
    assert capability["key_schedule_mode"] == "shared_single_sbox"
    assert capability["mixcolumns_mode"] == "round_parallel"
    assert capability["resource_backend"] == "mode_addressed_lutrom"


def test_from_scratch_capability_registry_marks_key_schedule_register_prune_axis_runnable():
    axis = recommended_axis_capability("from_scratch_key_schedule_register_prune")
    candidate = candidate_capability("from_scratch_aes_true_single_sbox_mode_rolling_prune_core")

    assert axis["runnable"] is True
    assert axis["candidate_kind"] == "from_scratch_aes_true_single_sbox_mode_rolling_prune_core"
    assert candidate["runnable"] is True
    assert candidate["key_schedule_mode"] == "rolling_pruned_live_key"
    assert candidate["resource_backend"] == "mode_addressed_lutrom"


def test_from_scratch_capability_registry_marks_wordserial_axis_runnable():
    axis = recommended_axis_capability("from_scratch_datapath_word_serial_sbox")
    candidate = candidate_capability("from_scratch_aes_rolling_wordserial_core")

    assert axis["runnable"] is True
    assert axis["candidate_kind"] == "from_scratch_aes_rolling_wordserial_core"
    assert candidate["runnable"] is True
    assert candidate["microarchitecture_family"] == "rolling_key_word_serial_sbox"
    assert candidate["sbox_ports"] == 4


def test_from_scratch_capability_registry_marks_serial_followup_axes_runnable():
    byte_axis = recommended_axis_capability("from_scratch_datapath_byte_serial_sbox")
    col_axis = recommended_axis_capability("from_scratch_mixcolumns_column_serial")

    assert byte_axis["runnable"] is True
    assert byte_axis["candidate_kind"] == "from_scratch_aes_rolling_byteserial_core"
    assert candidate_capability("from_scratch_aes_rolling_byteserial_core")["sbox_ports"] == 1

    assert col_axis["runnable"] is True
    assert col_axis["candidate_kind"] == "from_scratch_aes_rolling_wordserial_colserial_core"
    col_candidate = candidate_capability("from_scratch_aes_rolling_wordserial_colserial_core")
    assert col_candidate["sbox_ports"] == 4
    assert col_candidate["mixcolumns_mode"] == "column_serial"


def test_from_scratch_capability_registry_marks_composite_field_axis_runnable():
    axis = recommended_axis_capability("from_scratch_composite_field_sbox")
    candidate = candidate_capability("from_scratch_aes_composite_field_sbox_core")

    assert axis["runnable"] is True
    assert axis["candidate_kind"] == "from_scratch_aes_composite_field_sbox_core"
    assert candidate["runnable"] is True
    assert candidate["resource_backend"] == "composite_field_logic"
    assert candidate["sbox_ports"] == 1


def test_from_scratch_frontier_generates_concrete_mode_split_followup():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_true_single_sbox_mode_core",
                "direction_id": "from_scratch_sbox_true_single_mode",
                "decision": "promote_new_winner_and_generate_local_sweep",
                "follow_up_candidates": [
                    {
                        "name": "from_scratch_aes_true_single_sbox_mode_core_local_sweep_conservative",
                        "optimization_type": "local_sweep_conservative",
                    }
                ],
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_true_single_sbox_mode_core"},
        already_run={"from_scratch_aes_true_single_sbox_mode_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == [
        "from_scratch_aes_true_single_sbox_mode_split_core"
    ]
    followup = result["followups"][0]
    assert followup["kind"] == "from_scratch_aes_true_single_sbox_mode_split_core"
    assert followup["algorithmic_frontier"] == "from_scratch_aes"
    assert result["stop_reason"] == "generated_followups"


def test_from_scratch_frontier_ignores_generic_local_sweeps():
    decisions = {
        "decisions": [
            {
                "candidate": "baseline_area_patch",
                "direction_id": "baseline_area",
                "decision": "promote_new_winner_and_generate_local_sweep",
                "follow_up_candidates": [
                    {
                        "name": "baseline_area_patch_local_sweep_conservative",
                        "optimization_type": "local_sweep_conservative",
                    }
                ],
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"baseline_area_patch"},
        already_run={"baseline_area_patch"},
        direction_state={},
        max_followups=2,
    )

    assert result["followups"] == []
    assert result["stop_reason"] == "no_runnable_followups"


def test_from_scratch_frontier_skips_duplicates_and_closed_directions():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_true_single_sbox_mode_core",
                "direction_id": "from_scratch_sbox_true_single_mode",
                "decision": "promote_new_winner_and_generate_local_sweep",
            }
        ]
    }
    direction_state = {
        "directions": {
            "from_scratch_sbox_true_single_mode": {
                "closed": True,
                "closure_reason": "functional_mismatch_repair_exhausted_threshold",
            }
        }
    }

    closed_result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_true_single_sbox_mode_core"},
        already_run={"from_scratch_aes_true_single_sbox_mode_core"},
        direction_state=direction_state,
        max_followups=2,
    )
    duplicate_result = generate_from_scratch_followups(
        decisions,
        existing_candidates={
            "from_scratch_aes_true_single_sbox_mode_core",
            "from_scratch_aes_true_single_sbox_mode_split_core",
        },
        already_run={"from_scratch_aes_true_single_sbox_mode_core"},
        direction_state={},
        max_followups=2,
    )

    assert closed_result["followups"] == []
    assert closed_result["stop_reason"] == "no_runnable_followups"
    assert duplicate_result["followups"] == []
    assert duplicate_result["stop_reason"] == "no_runnable_followups"


def test_from_scratch_frontier_recommends_next_axes_for_dominated_mode_split():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_true_single_sbox_mode_split_core",
                "direction_id": "from_scratch_sbox_true_single_mode_split",
                "decision": "record_evidence_candidate_not_better",
                "reason": "does_not_beat_current_no_bram_best",
                "area_delta_to_current_best": 15,
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_true_single_sbox_mode_split_core"},
        already_run={"from_scratch_aes_true_single_sbox_mode_split_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == ["from_scratch_aes_composite_field_sbox_core"]
    assert result["followups"][0]["kind"] == "from_scratch_aes_composite_field_sbox_core"
    assert result["followups"][0]["direction_id"] == "from_scratch_composite_field_sbox"
    assert result["followups"][0]["resource_backend"] == "composite_field_logic"
    assert result["stop_reason"] == "generated_followups"
    assert result["dominated_directions"] == [
        {
            "direction_id": "from_scratch_sbox_true_single_mode_split",
            "candidate": "from_scratch_aes_true_single_sbox_mode_split_core",
            "reason": "does_not_beat_current_no_bram_best",
            "area_delta_to_current_best": 15,
        }
    ]
    assert result["recommended_next_axes"] == [
    ]


def test_from_scratch_frontier_generates_rolling_prune_after_composite_field_rejected():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_composite_field_sbox_core",
                "direction_id": "from_scratch_composite_field_sbox",
                "decision": "record_evidence_candidate_not_better",
                "reason": "implementation_rejected_by_hard_constraints",
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_composite_field_sbox_core"},
        already_run={"from_scratch_aes_composite_field_sbox_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == [
        "from_scratch_aes_true_single_sbox_mode_rolling_prune_core"
    ]
    assert result["followups"][0]["direction_id"] == "from_scratch_key_schedule_register_prune"
    assert result["followups"][0]["key_schedule_mode"] == "rolling_pruned_live_key"
    assert result["stop_reason"] == "generated_followups"


def test_from_scratch_frontier_generates_rolling_prune_after_composite_field_timeout():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_composite_field_sbox_core",
                "direction_id": "from_scratch_composite_field_sbox",
                "decision": "abandon_candidate",
                "reason": "tool_timeout",
                "implementation_passed": False,
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_composite_field_sbox_core"},
        already_run={"from_scratch_aes_composite_field_sbox_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == [
        "from_scratch_aes_true_single_sbox_mode_rolling_prune_core"
    ]
    assert result["followups"][0]["direction_id"] == "from_scratch_key_schedule_register_prune"
    assert result["stop_reason"] == "generated_followups"


def test_from_scratch_frontier_generates_wordserial_after_rolling_prune_not_better():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
                "direction_id": "from_scratch_key_schedule_register_prune",
                "decision": "record_evidence_candidate_not_better",
                "reason": "does_not_beat_current_no_bram_best",
                "area_delta_to_current_best": 0,
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_true_single_sbox_mode_rolling_prune_core"},
        already_run={"from_scratch_aes_true_single_sbox_mode_rolling_prune_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == ["from_scratch_aes_rolling_wordserial_core"]
    assert result["followups"][0]["direction_id"] == "from_scratch_datapath_word_serial_sbox"
    assert result["followups"][0]["microarchitecture_family"] == "rolling_key_word_serial_sbox"
    assert result["followups"][0]["sbox_ports"] == 4
    assert result["stop_reason"] == "generated_followups"


def test_from_scratch_frontier_generates_byteserial_after_wordserial_not_better():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_rolling_wordserial_core",
                "direction_id": "from_scratch_datapath_word_serial_sbox",
                "decision": "record_evidence_candidate_not_better",
                "reason": "does_not_beat_current_no_bram_best",
                "area_delta_to_current_best": 754,
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_rolling_wordserial_core"},
        already_run={"from_scratch_aes_rolling_wordserial_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == ["from_scratch_aes_rolling_byteserial_core"]
    assert result["followups"][0]["direction_id"] == "from_scratch_datapath_byte_serial_sbox"
    assert result["followups"][0]["microarchitecture_family"] == "rolling_key_byte_serial_sbox"
    assert result["followups"][0]["sbox_ports"] == 1
    assert result["dominated_directions"] == [
        {
            "direction_id": "from_scratch_datapath_word_serial_sbox",
            "candidate": "from_scratch_aes_rolling_wordserial_core",
            "reason": "does_not_beat_current_no_bram_best",
            "area_delta_to_current_best": 754,
        }
    ]


def test_from_scratch_frontier_generates_colserial_after_byteserial_not_better():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_rolling_byteserial_core",
                "direction_id": "from_scratch_datapath_byte_serial_sbox",
                "decision": "record_evidence_candidate_not_better",
                "reason": "does_not_beat_current_no_bram_best",
                "area_delta_to_current_best": 767,
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_rolling_byteserial_core"},
        already_run={"from_scratch_aes_rolling_byteserial_core"},
        direction_state={},
        max_followups=2,
    )

    assert [item["name"] for item in result["followups"]] == ["from_scratch_aes_rolling_wordserial_colserial_core"]
    assert result["followups"][0]["direction_id"] == "from_scratch_mixcolumns_column_serial"
    assert result["followups"][0]["mixcolumns_mode"] == "column_serial"
    assert result["followups"][0]["sbox_ports"] == 4
    assert result["dominated_directions"] == [
        {
            "direction_id": "from_scratch_datapath_byte_serial_sbox",
            "candidate": "from_scratch_aes_rolling_byteserial_core",
            "reason": "does_not_beat_current_no_bram_best",
            "area_delta_to_current_best": 767,
        }
    ]


def test_from_scratch_frontier_closes_colserial_when_terminal_serial_candidate_not_better():
    decisions = {
        "decisions": [
            {
                "candidate": "from_scratch_aes_rolling_wordserial_colserial_core",
                "direction_id": "from_scratch_mixcolumns_column_serial",
                "decision": "record_evidence_candidate_not_better",
                "reason": "does_not_beat_current_no_bram_best",
                "area_delta_to_current_best": 791,
            }
        ]
    }

    result = generate_from_scratch_followups(
        decisions,
        existing_candidates={"from_scratch_aes_rolling_wordserial_colserial_core"},
        already_run={"from_scratch_aes_rolling_wordserial_colserial_core"},
        direction_state={},
        max_followups=2,
    )

    assert result["followups"] == []
    assert result["dominated_directions"] == [
        {
            "direction_id": "from_scratch_mixcolumns_column_serial",
            "candidate": "from_scratch_aes_rolling_wordserial_colserial_core",
            "reason": "does_not_beat_current_no_bram_best",
            "area_delta_to_current_best": 791,
        }
    ]
    assert result["stop_reason"] == "no_runnable_followups"
