from icer_agent.llm import extract_verilog


def test_extract_verilog_from_fence():
    text = "```verilog\nmodule x; endmodule\n```"
    assert extract_verilog(text) == "module x; endmodule\n"


def test_extract_verilog_without_fence():
    assert extract_verilog("module x; endmodule") == "module x; endmodule\n"


def test_extract_verilog_accepts_non_verilog_fence_labels():
    text = "```tcl\ncreate_clock -period 10 [get_ports clk]\n```"
    assert extract_verilog(text) == "create_clock -period 10 [get_ports clk]\n"
