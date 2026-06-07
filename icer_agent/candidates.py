from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CandidateSpec:
    name: str
    kind: str
    strategy: str | None = None
    clock_period_ns: float | None = None
    synth_directive: str | None = None
    place_directive: str | None = None
    route_directive: str | None = None
    tier: str = "tool_constraint"
    optimization_type: str = ""
    direction_id: str = ""
    structural_change_summary: str = ""
    factors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DisabledCandidateSpec(CandidateSpec):
    disabled_reason: str = ""
    evidence_path: str = ""


def default_candidates() -> list[CandidateSpec]:
    return [
        CandidateSpec(name="baseline", kind="baseline", tier="baseline", optimization_type="baseline", direction_id="baseline"),
        CandidateSpec(name="strategy_power", kind="strategy", clock_period_ns=12.0, tier="tool_constraint", optimization_type="vivado_strategy", direction_id="vivado_power_strategy"),
        CandidateSpec(name="strategy_area", kind="strategy", clock_period_ns=10.0, tier="tool_constraint", optimization_type="vivado_strategy", direction_id="vivado_area_strategy"),
        CandidateSpec(name="clock_8ns", kind="clock", clock_period_ns=8.0, tier="tool_constraint", optimization_type="clock_sweep", direction_id="clock_8ns"),
        CandidateSpec(name="clock_10ns", kind="clock", clock_period_ns=10.0, tier="tool_constraint", optimization_type="clock_sweep", direction_id="clock_10ns"),
        CandidateSpec(name="clock_12ns", kind="clock", clock_period_ns=12.0, tier="tool_constraint", optimization_type="clock_sweep", direction_id="clock_12ns"),
    ]


def candidates_from_config(raw_items: list[dict[str, Any]] | None) -> list[CandidateSpec]:
    if not raw_items:
        return default_candidates()
    candidates: list[CandidateSpec] = []
    for item in raw_items:
        if item.get("enabled", True) is False:
            continue
        candidates.append(_candidate_spec_from_item(item))
    return candidates


def disabled_candidates_from_config(raw_items: list[dict[str, Any]] | None) -> list[DisabledCandidateSpec]:
    if not raw_items:
        return []
    disabled: list[DisabledCandidateSpec] = []
    for item in raw_items:
        if item.get("enabled", True) is not False:
            continue
        spec = _candidate_spec_from_item(item)
        disabled.append(
            DisabledCandidateSpec(
                name=spec.name,
                kind=spec.kind,
                strategy=spec.strategy,
                clock_period_ns=spec.clock_period_ns,
                synth_directive=spec.synth_directive,
                place_directive=spec.place_directive,
                route_directive=spec.route_directive,
                tier=spec.tier,
                optimization_type=spec.optimization_type,
                direction_id=spec.direction_id,
                structural_change_summary=spec.structural_change_summary,
                factors=spec.factors,
                disabled_reason=str(item.get("disabled_reason") or item.get("skip_reason") or ""),
                evidence_path=str(item.get("evidence_path") or ""),
            )
        )
    return disabled


def _candidate_spec_from_item(item: dict[str, Any]) -> CandidateSpec:
    return CandidateSpec(
        name=str(item["name"]),
        kind=str(item["kind"]),
        strategy=str(item["strategy"]) if item.get("strategy") is not None else None,
        clock_period_ns=float(item["clock_period_ns"]) if item.get("clock_period_ns") is not None else None,
        synth_directive=str(item["synth_directive"]) if item.get("synth_directive") is not None else None,
        place_directive=str(item["place_directive"]) if item.get("place_directive") is not None else None,
        route_directive=str(item["route_directive"]) if item.get("route_directive") is not None else None,
        tier=str(item.get("tier") or _default_tier(str(item["kind"]))),
        optimization_type=str(item.get("optimization_type") or str(item["kind"])),
        direction_id=str(item.get("direction_id") or str(item["name"])),
        structural_change_summary=str(item.get("structural_change_summary") or ""),
        factors=[str(factor) for factor in item.get("factors", [])],
    )


def _default_tier(kind: str) -> str:
    if kind == "baseline":
        return "baseline"
    if kind in {"clock", "strategy"}:
        return "tool_constraint"
    if kind in {"rtl_attribute", "clock_gate_wrapper"}:
        return "rtl_light"
    if kind in {
        "sbox_reuse",
        "round_reuse",
        "datapath_sharing",
        "register_clock_enable",
        "path_isolation",
        "key_schedule_reuse",
        "saif_power",
        "sbox_sync_bram",
        "sbox_case_rom",
        "sbox_mode_mux_rom",
        "mixcolumns_byte_serial",
        "mixcolumns_byte_serial_real",
        "combo_mixcolumns_path",
        "combo_mixcolumns_sbox_case",
        "combo_mixcolumns_path_sbox_case",
        "invshiftrow_comb",
        "top_invshiftrow_input_prune",
        "combo_mixcolumns_invshiftrow",
        "combo_mixcolumns_path_invshiftrow",
        "combo_mixcolumns_invshiftrow_top_prune",
        "key_extend_input_shadow_prune",
        "combo_mixcolumns_invshiftrow_top_key_prune",
        "sbox_data_input_shadow_prune",
        "combo_mixcolumns_invshiftrow_top_key_sbox_prune",
        "sbox_word_byte_shadow_prune",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_invshiftrow_output_comb",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_mixcolumns_final_row_comb",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_key_memory_feedback_prune",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case",
        "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_mode",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_sboxword_mux_simplify",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_invshiftrow_direct_perm",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_state_3bit",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_first_round_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_finally_end_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_top_event_flags_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_rcon_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_aes_sbox_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_keyextend_rcon_word_inline",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_sboxword_output_slice_update",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_invshiftrow_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte0_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte1_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_drop_byte2_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_24_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_low_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_byte_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_high_halfword_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_word_serial",
        "combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_key_memory_feedback_prune",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct_keyextend_word_serial",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_sync_reset",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_keyout_prune",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_invshiftrow_output_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_key_memory_feedback_prune",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_half_snapshot",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_rcon_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial",
        "combo_mixcolumns_serial_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb",
        "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb",
        "combo_mixcolumns_serial_rowsnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb",
        "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        "combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot",
        "nobram_key_schedule_valid_hold_microarch",
        "nobram_sbox_key_schedule_mode_share",
        "combo_mixcolumns_serial_key_prune",
        "combo_mixcolumns_serial_key_sboxword_prune",
        "combo_mixcolumns_serial_nosnapshot_key_sboxword_prune",
        "combo_mixcolumns_serial_key_sbox_word_prune",
        "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune",
        "combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune_top_output_comb",
        "key_schedule_area_mode",
        "control_register_prune",
    }:
        return "rtl_structural"
    if kind in {
        "from_scratch_architecture",
        "from_scratch_aes_iterative_core",
        "architecture",
        "round_reuse_min_area",
        "byte_serial_aes_core",
        "min_area_bram_serial_core",
        "from_scratch_aes_keyseq_core",
        "from_scratch_aes_wordserial_core",
        "from_scratch_aes_rolling_key_core",
        "from_scratch_aes_rolling_wordserial_core",
        "from_scratch_aes_rolling_byteserial_core",
        "from_scratch_aes_rolling_wordserial_colserial_core",
        "from_scratch_aes_single_sbox_core",
        "from_scratch_aes_single_sbox_colserial_core",
        "from_scratch_aes_true_single_sbox_core",
        "from_scratch_aes_true_single_sbox_mode_core",
        "from_scratch_aes_true_single_sbox_mode_split_core",
        "from_scratch_aes_single_sbox_mode_core",
        "from_scratch_aes_single_sbox_mode_split_core",
    }:
        return "architecture"
    return "rtl_light"
