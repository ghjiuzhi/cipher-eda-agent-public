from icer_agent.mlkem_frontier import generate_mlkem_followups


def test_mlkem_frontier_generates_area_first_runnable_followups_from_baseline_evidence():
    summary = {
        "ranked": [
            {
                "name": "baseline",
                "metrics": {"lut": 6862, "ff": 3940, "bram": 4.5, "dsp": 2, "wns_ns": 0.38, "power_w": 0.326},
            }
        ],
        "rejected": [],
    }

    frontier = generate_mlkem_followups(
        summary,
        already_run={"baseline"},
        existing_candidates={"baseline"},
        closed_directions=set(),
        max_followups=2,
    )

    assert frontier["stop_reason"] == "generated_followups"
    assert [candidate["name"] for candidate in frontier["followups"]] == [
        "mlkem_synth_area_optimized_high",
        "mlkem_synth_area_optimized_medium",
    ]
    assert frontier["followups"][0]["algorithmic_frontier"] == "mlkem_baseline_ppa"
    assert frontier["followups"][0]["direction_id"] == "vivado_synth_area_directive"
    assert frontier["followups"][0]["runnable"] is True
    assert frontier["followups"][0]["synth_directive"] == "AreaOptimized_high"


def test_mlkem_frontier_skips_existing_and_closed_directions():
    summary = {"ranked": [{"name": "baseline", "metrics": {"lut": 1000, "wns_ns": 0.2}}], "rejected": []}

    frontier = generate_mlkem_followups(
        summary,
        already_run={"baseline"},
        existing_candidates={"baseline", "mlkem_synth_area_optimized_high"},
        closed_directions={"vivado_synth_explore_directive"},
        max_followups=4,
    )

    assert [candidate["name"] for candidate in frontier["followups"]] == ["mlkem_synth_area_optimized_medium"]
    assert {"candidate": "mlkem_synth_area_optimized_high", "reason": "followup_already_exists"} in frontier["skipped"]
    assert {"candidate": "mlkem_synth_runtime_optimized", "reason": "direction_closed"} in frontier["skipped"]
