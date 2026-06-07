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
