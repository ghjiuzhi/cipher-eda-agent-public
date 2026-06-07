from icer_agent.cic_artifacts import generate_reference_model, generate_rtl, generate_sdc, generate_testbench


def test_generate_rtl_defines_cic_filter_without_testbench():
    rtl = generate_rtl()

    assert "module cic_filter" in rtl
    assert "output [18:0] out" in rtl
    assert "decim_count == 6'd63" in rtl
    assert "module tb_" not in rtl
    assert "endmodule" in rtl


def test_generate_testbench_is_self_checking_and_file_independent():
    tb = generate_testbench()

    assert "module tb_cic_filter" in tb
    assert "cic_filter dut" in tb
    assert "$fatal" in tb
    assert "PASS" in tb
    assert "$readmemb" not in tb


def test_generate_reference_model_uses_cic_parameters():
    model = generate_reference_model()

    assert "decimation=64" in model
    assert "stages=3" in model
    assert "width=19" in model


def test_generate_sdc_has_clock_and_io_delays():
    sdc = generate_sdc()

    assert "create_clock" in sdc
    assert "set_input_delay" in sdc
    assert "set_output_delay" in sdc


def test_generate_sdc_avoids_hardcoded_missing_library_cells():
    sdc = generate_sdc()

    assert "set_driving_cell" not in sdc
    assert "set_drive" in sdc
