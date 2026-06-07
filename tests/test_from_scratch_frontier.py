from icer_agent.from_scratch_frontier import generate_from_scratch_followups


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

    assert result["followups"] == []
    assert result["stop_reason"] == "no_runnable_followups"
    assert result["dominated_directions"] == [
        {
            "direction_id": "from_scratch_sbox_true_single_mode_split",
            "candidate": "from_scratch_aes_true_single_sbox_mode_split_core",
            "reason": "does_not_beat_current_no_bram_best",
            "area_delta_to_current_best": 15,
        }
    ]
    assert result["recommended_next_axes"] == [
        {
            "axis": "from_scratch_composite_field_sbox",
            "reason": "mode-split LUT decode was dominated; try algorithmic S-box logic instead of table-shape sweeps",
            "runnable": False,
        },
        {
            "axis": "from_scratch_key_schedule_register_prune",
            "reason": "mode-split did not reduce LUT; migrate proven register-prune pressure to the from-scratch key schedule",
            "runnable": False,
        },
    ]
