from icer_agent.verifier import _parse_statuses


def test_fail_text_overrides_zero_sim_exit():
    log = "\n".join(
        [
            "__ICER_STATUS__ compile=0",
            "FAIL a=0 b=1 expected=1 got=31",
            "__ICER_STATUS__ simulate=0",
            "__ICER_STATUS__ lint=0",
            "__ICER_STATUS__ synth=0",
        ]
    )

    statuses = _parse_statuses(log)

    assert statuses["compile"] is True
    assert statuses["simulate"] is False
    assert statuses["lint"] is True
    assert statuses["synth"] is True

