from icer_agent.artifact_checks import (
    validate_cic_spec,
    validate_sdc,
    validate_testbench,
    validate_verilog_module,
)


def test_validate_cic_spec_requires_core_parameters():
    spec = """
    CIC decimation filter.
    N=3 stages.
    R=64 decimation factor.
    Input is 1-bit sigma-delta stream.
    Output is 19-bit.
    Synchronous datapath with clk and active-low reset rst_n.
    """

    assert validate_cic_spec(spec) == []


def test_validate_cic_spec_accepts_space_bit_spelling():
    spec = "N = 3. R = 64. The input is 1 bit. The output is 19 bit. clk and rst_n reset."

    assert validate_cic_spec(spec) == []


def test_validate_cic_spec_accepts_bin_width_formula():
    spec = "N = 3. R = 64. B_in = 1. B_out = 3 * 6 + 1 = 19 bit. clk and rst_n reset."

    assert validate_cic_spec(spec) == []


def test_validate_cic_spec_accepts_bout_formula_without_bit_suffix():
    spec = """
    CIC design. N = 3. R = 64.
    Port din is a 1-bit input stream.
    Port dout has width 19.
    B_out = B_in + N * log2(R), B_in = 1, so B_out = 1 + 18 = 19.
    The datapath is clocked by clk and reset by rst_n.
    """

    assert validate_cic_spec(spec) == []


def test_validate_cic_spec_accepts_unicode_dash_bit_spelling():
    spec = "N=3 R=64 high鈥慴it 1鈥慴it input stream and 19 bits output with clk rst_n."

    assert validate_cic_spec(spec) == []


def test_validate_cic_spec_reports_missing_parameters():
    errors = validate_cic_spec("CIC filter")

    assert "N=3" in " ".join(errors)
    assert "R=64" in " ".join(errors)
    assert "19-bit" in " ".join(errors)


def test_validate_verilog_module_rejects_testbench_only_code():
    rtl = "module tb_cic_filter; endmodule"

    errors = validate_verilog_module(rtl, module_name="cic_filter")

    assert any("module cic_filter" in error for error in errors)


def test_validate_generated_testbench_requires_fatal_and_dut():
    tb = """
    module tb_cic_filter;
      cic_filter dut();
      initial begin
        $display("PASS");
      end
    endmodule
    """

    errors = validate_testbench(tb)

    assert any("$fatal" in error for error in errors)


def test_validate_sdc_requires_clock():
    assert validate_sdc("create_clock -period 10 [get_ports clk]\n") == []
    assert validate_sdc("set_input_delay 1 [all_inputs]\n")
