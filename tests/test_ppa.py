from icer_agent.ppa import rank_candidates, score_candidate


def test_score_candidate_prefers_lower_power_then_area():
    weights = {"power": 0.5, "area": 0.3, "latency": 0.2}
    baseline = {"power_w": 1.0, "lut": 100.0, "ff": 100.0}
    low_power = {"power_w": 0.5, "lut": 100.0, "ff": 100.0}
    low_area = {"power_w": 1.0, "lut": 50.0, "ff": 50.0}

    assert score_candidate(low_power, baseline, weights) < score_candidate(low_area, baseline, weights)


def test_rank_candidates_filters_timing_violations_and_orders_by_score():
    summary = rank_candidates(
        [
            {"name": "baseline", "passed": True, "metrics": {"power_w": 1.0, "lut": 100, "ff": 100, "wns_ns": 0.1}},
            {"name": "better", "passed": True, "metrics": {"power_w": 0.8, "lut": 90, "ff": 90, "wns_ns": 0.0}},
            {"name": "bad_timing", "passed": True, "metrics": {"power_w": 0.1, "lut": 10, "ff": 10, "wns_ns": -0.1}},
        ],
        weights={"power": 0.5, "area": 0.3, "latency": 0.2},
        min_wns_ns=0.0,
    )

    assert [item["name"] for item in summary["ranked"]] == ["better", "baseline"]
    assert summary["rejected"][0]["name"] == "bad_timing"


def test_area_first_score_counts_bram_as_area_tradeoff():
    weights = {"area": 0.6, "power": 0.25, "latency": 0.15}
    baseline = {"power_w": 1.0, "lut": 100.0, "ff": 100.0, "bram": 0.0, "latency_cycles": 10}
    bram_heavy = {"power_w": 0.9, "lut": 20.0, "ff": 80.0, "bram": 4.0, "latency_cycles": 20}
    lut_only = {"power_w": 0.95, "lut": 90.0, "ff": 90.0, "bram": 0.0, "latency_cycles": 10}

    assert score_candidate(bram_heavy, baseline, weights) > score_candidate(lut_only, baseline, weights)
