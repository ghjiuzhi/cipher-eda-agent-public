from icer_agent.cic_prompts import build_microarch_messages


def test_microarch_prompt_uses_robust_ascii_stage_wording():
    messages = build_microarch_messages("N=3 R=64 1-bit input 19-bit output clk rst_n")
    prompt = "\n".join(message["content"] for message in messages)

    assert "Generate a CIC microarchitecture from this spec" not in prompt
    assert "N=3" in prompt
    assert "R=64" in prompt
    assert "ASCII" in prompt
