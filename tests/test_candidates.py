from icer_agent.candidates import (
    CandidateSpec,
    candidates_from_config,
    default_candidates,
    disabled_candidates_from_config,
)


def test_default_candidates_include_baseline_strategies_and_clock_sweep():
    candidates = default_candidates()

    assert [candidate.name for candidate in candidates] == [
        "baseline",
        "strategy_power",
        "strategy_area",
        "clock_8ns",
        "clock_10ns",
        "clock_12ns",
    ]
    assert candidates[0] == CandidateSpec(
        name="baseline",
        kind="baseline",
        tier="baseline",
        optimization_type="baseline",
        direction_id="baseline",
    )
    assert candidates[1].tier == "tool_constraint"
    assert candidates[1].direction_id == "vivado_power_strategy"
    assert candidates[3].clock_period_ns == 8.0


def test_area_structural_candidate_kinds_default_to_rtl_structural():
    candidates = candidates_from_config(
        [
            {"name": "sbox_sync_bram", "kind": "sbox_sync_bram"},
            {"name": "sbox_case_rom", "kind": "sbox_case_rom"},
            {"name": "sbox_mode_mux_rom", "kind": "sbox_mode_mux_rom"},
            {"name": "mixcolumns_byte_serial", "kind": "mixcolumns_byte_serial"},
            {"name": "mixcolumns_byte_serial_real", "kind": "mixcolumns_byte_serial_real"},
            {"name": "combo_mixcolumns_path", "kind": "combo_mixcolumns_path"},
            {"name": "combo_mixcolumns_sbox_case", "kind": "combo_mixcolumns_sbox_case"},
            {"name": "combo_mixcolumns_path_sbox_case", "kind": "combo_mixcolumns_path_sbox_case"},
            {"name": "invshiftrow_comb", "kind": "invshiftrow_comb"},
            {"name": "top_invshiftrow_input_prune", "kind": "top_invshiftrow_input_prune"},
            {"name": "combo_mixcolumns_invshiftrow", "kind": "combo_mixcolumns_invshiftrow"},
            {"name": "combo_mixcolumns_path_invshiftrow", "kind": "combo_mixcolumns_path_invshiftrow"},
            {"name": "combo_mixcolumns_invshiftrow_top_prune", "kind": "combo_mixcolumns_invshiftrow_top_prune"},
            {"name": "key_extend_input_shadow_prune", "kind": "key_extend_input_shadow_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_prune"},
            {"name": "sbox_data_input_shadow_prune", "kind": "sbox_data_input_shadow_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_prune"},
            {"name": "sbox_word_byte_shadow_prune", "kind": "sbox_word_byte_shadow_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_invshiftrow_output_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_invshiftrow_output_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_mixcolumns_final_row_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_mixcolumns_final_row_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_key_memory_feedback_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_key_memory_feedback_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_mode", "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_mode"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_sboxword_mux_simplify", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_sboxword_mux_simplify"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_invshiftrow_direct_perm", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_invshiftrow_direct_perm"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_state_3bit", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_state_3bit"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_first_round_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_first_round_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_finally_end_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_finally_end_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_event_flags_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_event_flags_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_rcon_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_rcon_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_aes_sbox_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_aes_sbox_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_rcon_word_inline", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_rcon_word_inline"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_sboxword_output_slice_update", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_sboxword_output_slice_update"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_invshiftrow_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_invshiftrow_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte1_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte1_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte2_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte2_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_24_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_24_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_word_serial", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_word_serial"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_key_memory_feedback_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_key_memory_feedback_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_keyextend_word_serial", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_keyextend_word_serial"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_sync_reset", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_sync_reset"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_keyout_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_keyout_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_invshiftrow_output_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_invshiftrow_output_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_key_memory_feedback_prune", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_key_memory_feedback_prune"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_half_snapshot", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_half_snapshot"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_rcon_comb", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_rcon_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial"},
            {"name": "combo_mixcolumns_serial_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", "kind": "combo_mixcolumns_serial_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb"},
            {"name": "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", "kind": "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb"},
            {"name": "combo_mixcolumns_serial_rowsnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", "kind": "combo_mixcolumns_serial_rowsnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb"},
            {"name": "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb", "kind": "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb"},
            {"name": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot", "kind": "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot"},
            {"name": "combo_mixcolumns_serial_key_prune", "kind": "combo_mixcolumns_serial_key_prune"},
            {"name": "combo_mixcolumns_serial_key_sboxword_prune", "kind": "combo_mixcolumns_serial_key_sboxword_prune"},
            {"name": "combo_mixcolumns_serial_nosnapshot_key_sboxword_prune", "kind": "combo_mixcolumns_serial_nosnapshot_key_sboxword_prune"},
            {"name": "combo_mixcolumns_serial_key_sbox_word_prune", "kind": "combo_mixcolumns_serial_key_sbox_word_prune"},
            {"name": "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune", "kind": "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune"},
            {"name": "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune_top_output_comb", "kind": "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune_top_output_comb"},
            {"name": "key_schedule_area_mode", "kind": "key_schedule_area_mode"},
            {"name": "control_register_prune", "kind": "control_register_prune"},
        ]
    )

    assert {candidate.tier for candidate in candidates} == {"rtl_structural"}


def test_architecture_candidate_kinds_default_to_architecture():
    candidates = candidates_from_config(
        [
            {"name": "round_reuse_min_area", "kind": "round_reuse_min_area"},
            {"name": "byte_serial_aes_core", "kind": "byte_serial_aes_core"},
            {"name": "min_area_bram_serial_core", "kind": "min_area_bram_serial_core"},
            {"name": "from_scratch_aes_iterative_core", "kind": "from_scratch_aes_iterative_core"},
            {"name": "from_scratch_aes_keyseq_core", "kind": "from_scratch_aes_keyseq_core"},
            {"name": "from_scratch_aes_wordserial_core", "kind": "from_scratch_aes_wordserial_core"},
            {"name": "from_scratch_aes_rolling_key_core", "kind": "from_scratch_aes_rolling_key_core"},
            {"name": "from_scratch_aes_rolling_wordserial_core", "kind": "from_scratch_aes_rolling_wordserial_core"},
            {"name": "from_scratch_aes_rolling_byteserial_core", "kind": "from_scratch_aes_rolling_byteserial_core"},
            {"name": "from_scratch_aes_rolling_wordserial_colserial_core", "kind": "from_scratch_aes_rolling_wordserial_colserial_core"},
            {"name": "from_scratch_aes_single_sbox_core", "kind": "from_scratch_aes_single_sbox_core"},
            {"name": "from_scratch_aes_single_sbox_colserial_core", "kind": "from_scratch_aes_single_sbox_colserial_core"},
            {"name": "from_scratch_aes_true_single_sbox_core", "kind": "from_scratch_aes_true_single_sbox_core"},
            {"name": "from_scratch_aes_true_single_sbox_mode_core", "kind": "from_scratch_aes_true_single_sbox_mode_core"},
            {"name": "from_scratch_aes_single_sbox_mode_core", "kind": "from_scratch_aes_single_sbox_mode_core"},
            {"name": "from_scratch_aes_single_sbox_mode_split_core", "kind": "from_scratch_aes_single_sbox_mode_split_core"},
        ]
    )

    assert {candidate.tier for candidate in candidates} == {"architecture"}


def test_disabled_candidates_are_skipped_but_preserve_evidence_notes():
    raw_candidates = [
        {"name": "baseline", "kind": "baseline"},
        {
            "name": "nobram_top_output_rcon_comb",
            "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb",
            "enabled": False,
            "tier": "rtl_structural",
            "optimization_type": "no_bram_winner_top_output_plus_rcon_register_prune",
            "direction_id": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb",
            "disabled_reason": "Real OOC implementation was worse than current no-BRAM winner.",
            "evidence_path": "runs/20260605-001736-675398800/nobram_rcon_prune_focused_results.md",
        },
        {"name": "clock_12ns", "kind": "clock", "clock_period_ns": 12.0},
    ]

    enabled = candidates_from_config(raw_candidates)
    disabled = disabled_candidates_from_config(raw_candidates)

    assert [candidate.name for candidate in enabled] == ["baseline", "clock_12ns"]
    assert disabled[0].name == "nobram_top_output_rcon_comb"
    assert disabled[0].direction_id == "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb"
    assert disabled[0].disabled_reason == "Real OOC implementation was worse than current no-BRAM winner."
    assert disabled[0].evidence_path == "runs/20260605-001736-675398800/nobram_rcon_prune_focused_results.md"


def test_next_stage_area_candidates_default_to_structural_tier():
    raw_candidates = [
        {
            "name": "nobram_key_schedule_valid_hold_microarch",
            "kind": "nobram_key_schedule_valid_hold_microarch",
        },
        {
            "name": "nobram_sbox_key_schedule_mode_share",
            "kind": "nobram_sbox_key_schedule_mode_share",
        },
    ]

    candidates = candidates_from_config(raw_candidates)

    assert [candidate.tier for candidate in candidates] == ["rtl_structural", "rtl_structural"]


def test_candidates_parse_explicit_factor_list():
    candidates = candidates_from_config(
        [
            {
                "name": "combo",
                "kind": "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune",
                "factors": ["mixcolumns_byte_serial", "invshiftrow_comb", "sbox_word_prune"],
            }
        ]
    )

    assert candidates[0].factors == ["mixcolumns_byte_serial", "invshiftrow_comb", "sbox_word_prune"]
