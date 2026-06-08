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


def test_mlkem_frontier_advances_to_resource_mapping_after_tool_directives_close():
    summary = {"ranked": [{"name": "baseline", "metrics": {"lut": 6862, "bram": 4.5, "dsp": 2, "wns_ns": 0.38}}]}

    frontier = generate_mlkem_followups(
        summary,
        already_run={"baseline", "mlkem_synth_area_optimized_high", "mlkem_synth_area_optimized_medium"},
        existing_candidates={"baseline", "mlkem_synth_area_optimized_high", "mlkem_synth_area_optimized_medium"},
        closed_directions={"vivado_synth_area_directive", "vivado_synth_explore_directive"},
        max_followups=2,
    )

    assert [candidate["name"] for candidate in frontier["followups"]] == [
        "mlkem_resource_distributed_rom_lutram",
        "mlkem_resource_bram_preserve_large_memory",
    ]
    assert frontier["followups"][0]["candidate_tier"] == "resource_mapping"
    assert frontier["followups"][0]["algorithmic_frontier"] == "mlkem_resource_mapping"
    assert frontier["followups"][0]["runnable"] is True


def test_mlkem_frontier_advances_to_algorithm_axis_after_resource_mapping_closes():
    summary = {"ranked": [{"name": "baseline", "metrics": {"lut": 6862, "bram": 4.5, "dsp": 2, "wns_ns": 0.38}}]}

    frontier = generate_mlkem_followups(
        summary,
        already_run={
            "baseline",
            "mlkem_synth_area_optimized_high",
            "mlkem_synth_area_optimized_medium",
            "mlkem_resource_distributed_rom_lutram",
            "mlkem_resource_bram_preserve_large_memory",
        },
        existing_candidates={
            "baseline",
            "mlkem_synth_area_optimized_high",
            "mlkem_synth_area_optimized_medium",
            "mlkem_resource_distributed_rom_lutram",
            "mlkem_resource_bram_preserve_large_memory",
        },
        closed_directions={
            "vivado_synth_area_directive",
            "vivado_synth_explore_directive",
            "mlkem_resource_storage_mapping",
        },
        max_followups=2,
    )

    assert [candidate["name"] for candidate in frontier["followups"]] == ["mlkem_algorithm_mult_no_dsp"]
    assert frontier["followups"][0]["candidate_tier"] == "algorithm_implementation"
    assert frontier["followups"][0]["algorithmic_frontier"] == "mlkem_algorithm_structure"
    assert frontier["followups"][0]["functional_promotion_requires_kat"] is True
