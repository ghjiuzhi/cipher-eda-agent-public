import json
import time
from pathlib import Path

from icer_agent import aes_agent
from icer_agent.aes_agent import AESAgentController, apply_artifact_proposal, parse_artifact_proposal
from icer_agent.candidates import CandidateSpec
from icer_agent.from_scratch_capabilities import runnable_from_scratch_kinds
from icer_agent.from_scratch_frontier import FROM_SCRATCH_TRANSITIONS, transition_followup_candidate
from icer_agent.from_scratch_aes import (
    aes128_decrypt_block,
    aes128_encrypt_block,
    render_from_scratch_aes_keyseq_top,
    render_from_scratch_aes_composite_field_sbox_top,
    render_from_scratch_aes_rolling_byteserial_top,
    render_from_scratch_aes_rolling_key_top,
    render_from_scratch_aes_single_sbox_colserial_top,
    render_from_scratch_aes_single_sbox_mode_top,
    render_from_scratch_aes_single_sbox_mode_split_top,
    render_from_scratch_aes_single_sbox_top,
    render_from_scratch_aes_true_single_sbox_top,
    render_from_scratch_aes_true_single_sbox_mode_top,
    render_from_scratch_aes_true_single_sbox_mode_split_top,
    render_from_scratch_aes_true_single_sbox_mode_rolling_prune_top,
    render_from_scratch_aes_rolling_wordserial_colserial_top,
    render_from_scratch_aes_rolling_wordserial_top,
    render_from_scratch_aes_top,
    render_from_scratch_aes_wordserial_top,
)
from icer_agent.llm import MockAesProvider
from icer_agent.passport import DesignPassport
from icer_agent.project_config import load_project_config
from icer_agent.vivado import VivadoRunResult


def test_artifact_proposal_rejects_paths_outside_allowed_root(tmp_path):
    proposal = parse_artifact_proposal(
        json.dumps(
            {
                "files": [
                    {"path": "../rtl/baseline/aes_top.v", "content": "module aes_top; endmodule\n"},
                ],
                "rationale": "bad path",
            }
        )
    )

    result = apply_artifact_proposal(
        proposal,
        root_dir=tmp_path / "candidate",
        allowed_writes=["rtl"],
        top_module="aes_top",
    )

    assert result.errors == ["Artifact path escapes the run directory: ../rtl/baseline/aes_top.v"]
    assert not (tmp_path / "rtl" / "baseline" / "aes_top.v").exists()


def test_artifact_proposal_rejects_top_rtl_that_drops_required_ports(tmp_path):
    proposal = parse_artifact_proposal(
        json.dumps(
            {
                "files": [
                    {"path": "rtl/aes_top.v", "content": "module aes_top; endmodule\n"},
                ],
                "rationale": "bad top",
            }
        )
    )

    result = apply_artifact_proposal(
        proposal,
        root_dir=tmp_path / "candidate",
        allowed_writes=["rtl"],
        top_module="aes_top",
        required_ports=["clk", "rst_n", "start_i", "decrypt", "data_in", "key_in", "data_o", "ready_o"],
    )

    assert "RTL top aes_top is missing required port clk." in result.errors
    assert not (tmp_path / "candidate" / "rtl" / "aes_top.v").exists()


def test_parse_artifact_proposal_rejects_files_without_path():
    try:
        parse_artifact_proposal('{"files":[{"content":"module x; endmodule\\n"}]}')
    except ValueError as exc:
        assert "files[0].path is required" in str(exc)
    else:
        raise AssertionError("parse_artifact_proposal should reject files without path")


def test_candidate_materiality_rejects_unreferenced_marker_only_files(tmp_path):
    candidate_dir = tmp_path / "candidate"
    (candidate_dir / "rtl").mkdir(parents=True)
    (candidate_dir / "rtl" / "aes_top.v").write_text("module aes_top; endmodule\n", encoding="utf-8")

    errors = aes_agent.validate_candidate_materiality(
        candidate_dir,
        written_files=["rtl/aes_agent_candidate_marker.v"],
        baseline_rtl_dir=tmp_path / "baseline",
        baseline_constraints_dir=tmp_path / "constraints",
    )

    assert errors == ["Candidate did not modify any existing RTL or constraint artifact used by the design."]


def test_candidate_materiality_accepts_existing_constraint_change(tmp_path):
    candidate_dir = tmp_path / "candidate"
    baseline_constraints = tmp_path / "constraints"
    (candidate_dir / "constraints").mkdir(parents=True)
    baseline_constraints.mkdir()
    (baseline_constraints / "aes_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    (candidate_dir / "constraints" / "aes_top.xdc").write_text("create_clock -period 12 [get_ports clk]\n", encoding="utf-8")

    errors = aes_agent.validate_candidate_materiality(
        candidate_dir,
        written_files=["constraints/aes_top.xdc"],
        baseline_rtl_dir=tmp_path / "baseline",
        baseline_constraints_dir=baseline_constraints,
    )

    assert errors == []


def test_candidate_integrity_rejects_placeholder_top_rewrite(tmp_path):
    candidate_dir = tmp_path / "candidate"
    (candidate_dir / "rtl").mkdir(parents=True)
    (candidate_dir / "rtl" / "aes_top.v").write_text(
        """
module aes_top(
  input clk, input rst_n, input start_i, input decrypt,
  input [127:0] data_in, input [127:0] key_in,
  output reg [127:0] data_o, output reg ready_o
);
  // Execute one round: ... (round function)
  always @(posedge clk) begin
    data_o <= data_in ^ key_in;
    ready_o <= start_i;
  end
endmodule
""",
        encoding="utf-8",
    )

    errors = aes_agent.validate_candidate_integrity(
        candidate_dir,
        written_files=["rtl/aes_top.v"],
        top_module="aes_top",
    )

    assert "RTL contains placeholder or unfinished logic: rtl/aes_top.v" in errors


def test_differential_testbench_uses_baseline_aes_top_ports():
    text = aes_agent._differential_testbench(top_module="aes_top", golden_top_module="golden_aes_top")

    assert ".start_i(start_i)" in text
    assert ".decrypt(decrypt)" in text
    assert ".key_in(key_in)" in text
    assert ".data_in(data_in)" in text
    assert ".data_o(candidate_data_o)" in text
    assert ".ready_o(candidate_ready_o)" in text
    assert ".start(" not in text
    assert ".mode(" not in text
    assert "$fatal" in text


def test_differential_testbench_poison_inputs_after_start_to_protect_top_protocol():
    text = aes_agent._differential_testbench(top_module="aes_top", golden_top_module="golden_aes_top")

    assert "data_in = din ^ 128'h" in text
    assert "key_in = key ^ 128'h" in text
    assert "poison external inputs after start" in text


def test_normalize_sim_result_accepts_xsim_finish_marker_despite_timeout(tmp_path):
    log_path = tmp_path / "vivado_sim.log"
    result = VivadoRunResult(
        False,
        "vivado sim",
        log_path,
        "AES differential tests passed\n$finish called at time : 47505 ns\n",
        "Vivado batch timed out after 1800s; attempted process-tree cleanup.\n",
        -1,
    )

    normalized = aes_agent._normalize_sim_result(result)

    assert normalized.passed
    assert normalized.returncode == 0
    assert "timed out" in normalized.stderr


def test_normalize_sim_result_rejects_xsim_fatal_even_with_zero_returncode(tmp_path):
    log_path = tmp_path / "vivado_sim.log"
    result = VivadoRunResult(
        True,
        "vivado sim",
        log_path,
        "Fatal: golden timeout waiting for ready_o\n$finish called at time : 59285 ns\n",
        "",
        0,
    )

    normalized = aes_agent._normalize_sim_result(result)

    assert not normalized.passed
    assert normalized.returncode == 1


def test_differential_testbench_captures_candidate_and_golden_ready_concurrently():
    text = aes_agent._differential_testbench(top_module="aes_top", golden_top_module="golden_aes_top")

    assert "candidate_seen" in text
    assert "golden_seen" in text
    assert "while (!(candidate_seen && golden_seen)" in text
    assert "if (candidate_ready_o && !candidate_seen)" in text
    assert "if (golden_ready_o && !golden_seen)" in text


def test_write_golden_baseline_rtl_prefixes_modules_and_instances(tmp_path):
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    baseline.mkdir()
    (baseline / "aes_top.v").write_text("module aes_top; key_memory u_key_memory(); endmodule\n", encoding="utf-8")
    (baseline / "key_memory.v").write_text("module key_memory; endmodule\n", encoding="utf-8")

    written = aes_agent._write_golden_baseline_rtl(
        baseline_rtl_dir=baseline,
        candidate_dir=candidate,
        top_module="aes_top",
    )

    golden_top = (candidate / "tb" / "golden_aes_top.v").read_text(encoding="utf-8")
    assert "module golden_aes_top" in golden_top
    assert "golden_key_memory u_key_memory" in golden_top
    assert "golden_key_memory.v" in written


def test_prepare_candidate_selects_differential_testbench(tmp_path):
    config = load_project_config(_make_project(tmp_path))
    controller = AESAgentController(config=config, provider=MockAesProvider())
    run_dir = tmp_path / "run"

    candidate_dir = controller._prepare_candidate(run_dir, "area_probe")

    assert (candidate_dir / "tb" / "aes_area_diff_tb.sv").exists()
    assert (candidate_dir / "tb" / "golden_aes_top.v").exists()
    sim_tcl = (candidate_dir / "scripts" / "run_sim.tcl").read_text(encoding="utf-8")
    assert "aes_area_diff_tb" in sim_tcl


def test_from_scratch_aes_python_reference_matches_known_vectors():
    key = int("000102030405060708090a0b0c0d0e0f", 16)
    plain = int("00112233445566778899aabbccddeeff", 16)
    cipher = int("69c4e0d86a7b0430d8cdb78070b4c55a", 16)

    assert aes128_encrypt_block(plain, key) == cipher
    assert aes128_decrypt_block(cipher, key) == plain


def test_from_scratch_aes_rtl_preserves_top_ports_and_is_not_placeholder():
    rtl = render_from_scratch_aes_top(top_module="aes_top")

    assert "module aes_top(" in rtl
    for port in ["clk", "rst_n", "start_i", "decrypt", "data_in", "key_in", "data_o", "ready_o"]:
        assert port in rtl
    assert "TODO" not in rtl
    assert "placeholder" not in rtl.lower()


def test_from_scratch_aes_rtl_uses_baseline_delayed_start_sampling():
    rtl = render_from_scratch_aes_top(top_module="aes_top")

    assert "reg start_in;" in rtl
    assert "reg start_en;" in rtl
    assert "start_en <= (~start_in) && start_i;" in rtl
    assert "if (start_en) begin" in rtl
    assert "golden_aes_top" not in rtl
    assert "function [127:0] aes_encrypt_round" in rtl


def test_from_scratch_keyseq_rtl_builds_round_keys_sequentially():
    rtl = render_from_scratch_aes_keyseq_top(top_module="aes_top")

    assert "reg [3:0] key_build_idx;" in rtl
    assert "localparam PHASE_KEYGEN" in rtl
    assert "round_key[key_build_idx + 4'd1] <= key_next(round_key[key_build_idx], key_rcon_for_index(key_build_idx));" in rtl
    assert "round_key[10] <= key_next(key_next" not in rtl


def test_from_scratch_wordserial_rtl_serializes_datapath_sboxes():
    rtl = render_from_scratch_aes_wordserial_top(top_module="aes_top")

    assert "localparam PHASE_SUBBYTES" in rtl
    assert "reg [1:0] sub_word_idx;" in rtl
    assert "sub_state[127:96] <= sbox_word32(sub_input[127:96], decrypt_reg);" in rtl
    assert "state_reg <= aes_mix_columns(aes_shift_rows(sub_state)) ^ round_key[round_idx];" in rtl
    assert "round_key[10] <= key_next(key_next" not in rtl


def test_from_scratch_rolling_key_rtl_does_not_store_all_round_keys():
    rtl = render_from_scratch_aes_rolling_key_top(top_module="aes_top")

    assert "reg [127:0] current_key;" in rtl
    assert "function [127:0] key_prev" in rtl
    assert "round_key [0:10]" not in rtl
    assert "PHASE_DEC_KEY" in rtl
    assert "current_key <= key_prev(current_key, key_rcon_for_index(round_idx));" in rtl


def test_from_scratch_rolling_wordserial_rtl_combines_key_rolling_and_sbox_serialization():
    rtl = render_from_scratch_aes_rolling_wordserial_top(top_module="aes_top")

    assert "reg [127:0] current_key;" in rtl
    assert "reg [127:0] sub_state;" in rtl
    assert "round_key [0:10]" not in rtl
    assert "PHASE_SUBBYTES" in rtl
    assert "sub_word_idx" in rtl
    assert "function [127:0] key_prev" in rtl
    assert "sbox_word32(sub_input[127:96], decrypt_reg)" in rtl


def test_from_scratch_rolling_byteserial_rtl_uses_one_byte_sbox_step():
    rtl = render_from_scratch_aes_rolling_byteserial_top(top_module="aes_top")

    assert "reg [127:0] current_key;" in rtl
    assert "reg [3:0] sub_byte_idx;" in rtl
    assert "round_key [0:10]" not in rtl
    assert "PHASE_SUBBYTES" in rtl
    assert "sub_state[127:120] <= sbox_byte8(getb(sub_input, 5'd0), decrypt_reg);" in rtl
    assert "if (sub_byte_idx == 4'd15)" in rtl
    assert "function [127:0] key_prev" in rtl


def test_from_scratch_rolling_wordserial_colserial_rtl_serializes_mixcolumns():
    rtl = render_from_scratch_aes_rolling_wordserial_colserial_top(top_module="aes_top")

    assert "reg [127:0] current_key;" in rtl
    assert "reg [1:0] sub_word_idx;" in rtl
    assert "reg [1:0] mix_col_idx;" in rtl
    assert "round_key [0:10]" not in rtl
    assert "PHASE_MIX" in rtl
    assert "mix_column32(getw32(aes_shift_rows(sub_state), 2'd0))" in rtl
    assert "inv_mix_column32(getw32(sub_state ^ current_key, 2'd0))" in rtl


def test_from_scratch_single_sbox_rtl_serializes_datapath_and_key_schedule_sboxes():
    rtl = render_from_scratch_aes_single_sbox_top(top_module="aes_top")

    assert "reg [127:0] current_key;" in rtl
    assert "reg [3:0] sub_byte_idx;" in rtl
    assert "reg [1:0] key_sbox_idx;" in rtl
    assert "PHASE_KEY_SBOX" in rtl
    assert "round_key [0:10]" not in rtl
    assert "key_next(" not in rtl
    assert "key_prev(" not in rtl
    assert "sbox_byte8(key_rot_word[31:24], 1'b0)" in rtl
    assert "sbox_byte8(getb(sub_input, 5'd0), decrypt_reg)" in rtl


def test_from_scratch_single_sbox_colserial_rtl_serializes_mixcolumns_by_column():
    rtl = render_from_scratch_aes_single_sbox_colserial_top(top_module="aes_top")

    assert "PHASE_MIX" in rtl
    assert "reg [1:0] mix_col_idx;" in rtl
    assert "mix_column32(getw32(aes_shift_rows(sub_state), 2'd0))" in rtl
    assert "inv_mix_column32(getw32(sub_state ^ current_key, 2'd0))" in rtl
    assert "sbox_byte8(key_rot_word[31:24], 1'b0)" in rtl
    assert "sbox_byte8(getb(sub_input, 5'd0), decrypt_reg)" in rtl
    assert "round_key [0:10]" not in rtl
    assert "key_next(" not in rtl
    assert "key_prev(" not in rtl


def test_from_scratch_true_single_sbox_rtl_uses_one_explicit_lookup_port():
    rtl = render_from_scratch_aes_true_single_sbox_top(top_module="aes_top")

    assert "wire [7:0] sbox_lookup_in;" in rtl
    assert "wire sbox_lookup_inv;" in rtl
    assert "wire [7:0] sbox_lookup_out;" in rtl
    assert "assign sbox_lookup_out = sbox_byte8(sbox_lookup_in, sbox_lookup_inv);" in rtl
    assert "key_sub_word[31:24] <= sbox_lookup_out;" in rtl
    assert "sub_state[127:120] <= sbox_lookup_out;" in rtl
    assert "sbox_byte8(key_rot_word[31:24], 1'b0)" not in rtl
    assert "sbox_byte8(getb(sub_input, 5'd0), decrypt_reg)" not in rtl
    assert rtl.count("sbox_byte8(") == 1
    assert "round_key [0:10]" not in rtl
    assert "key_next(" not in rtl
    assert "key_prev(" not in rtl


def test_from_scratch_true_single_sbox_mode_rtl_uses_one_mode_addressed_lookup_port():
    rtl = render_from_scratch_aes_true_single_sbox_mode_top(top_module="aes_top")

    assert "function [7:0] aes_mode_sbox" in rtl
    assert "case ({inv, b})" in rtl
    assert "function [7:0] aes_inv_sbox" not in rtl
    assert "function [7:0] aes_sbox" not in rtl
    assert "assign sbox_lookup_out = sbox_byte8(sbox_lookup_in, sbox_lookup_inv);" in rtl
    assert rtl.count("sbox_byte8(") == 1
    assert "sbox_byte8(key_rot_word[31:24], 1'b0)" not in rtl
    assert "sbox_byte8(getb(sub_input, 5'd0), decrypt_reg)" not in rtl
    assert "round_key [0:10]" not in rtl


def test_from_scratch_true_single_sbox_mode_split_rtl_uses_one_split_lookup_port():
    rtl = render_from_scratch_aes_true_single_sbox_mode_split_top(top_module="aes_top")

    assert "function [7:0] aes_mode_sbox" in rtl
    assert "wire [7:0] sbox_lookup_in;" in rtl
    assert "wire sbox_lookup_inv;" in rtl
    assert "assign sbox_lookup_out = sbox_byte8(sbox_lookup_in, sbox_lookup_inv);" in rtl
    assert "if (inv) begin" in rtl
    assert "case (b)" in rtl
    assert "case ({inv, b})" not in rtl
    assert "function [7:0] aes_inv_sbox" not in rtl
    assert "function [7:0] aes_sbox" not in rtl
    assert rtl.count("sbox_byte8(") == 1
    assert "round_key [0:10]" not in rtl


def test_from_scratch_composite_field_sbox_rtl_uses_logic_backend():
    rtl = render_from_scratch_aes_composite_field_sbox_top(top_module="aes_top")

    assert "composite-field logic S-box" in rtl
    assert "function [7:0] aes_composite_sbox" in rtl
    assert "function [7:0] aes_gf_inv8" in rtl
    assert "function [7:0] aes_mode_sbox" not in rtl
    assert "case ({inv, b})" not in rtl
    assert "function [7:0] aes_inv_sbox" not in rtl
    assert "function [7:0] aes_sbox" not in rtl
    assert "assign sbox_lookup_out = sbox_byte8(sbox_lookup_in, sbox_lookup_inv);" in rtl
    assert rtl.count("sbox_byte8(") == 1
    assert "round_key [0:10]" not in rtl


def test_from_scratch_true_single_sbox_mode_rolling_prune_rtl_removes_key_schedule_scratch_register():
    rtl = render_from_scratch_aes_true_single_sbox_mode_rolling_prune_top(top_module="aes_top")

    assert "rolling-key register-prune core" in rtl
    assert "reg [127:0] current_key;" in rtl
    assert "next_key_build" not in rtl
    assert "round_key [0:10]" not in rtl
    assert "function [7:0] aes_mode_sbox" in rtl
    assert "assign sbox_lookup_out = sbox_byte8(sbox_lookup_in, sbox_lookup_inv);" in rtl
    assert "function [7:0] aes_inv_sbox" not in rtl
    assert "function [7:0] aes_sbox" not in rtl


def test_from_scratch_single_sbox_mode_rtl_uses_one_mode_addressed_sbox_table():
    rtl = render_from_scratch_aes_single_sbox_mode_top(top_module="aes_top")

    assert "function [7:0] aes_mode_sbox" in rtl
    assert "case ({inv, b})" in rtl
    assert "function [7:0] aes_inv_sbox" not in rtl
    assert "function [7:0] aes_sbox" not in rtl
    assert "sbox_byte8(key_rot_word[31:24], 1'b0)" in rtl
    assert "sbox_byte8(getb(sub_input, 5'd0), decrypt_reg)" in rtl
    assert "round_key [0:10]" not in rtl
    assert "key_next(" not in rtl
    assert "key_prev(" not in rtl


def test_from_scratch_single_sbox_mode_split_rtl_uses_one_split_mode_sbox_function():
    rtl = render_from_scratch_aes_single_sbox_mode_split_top(top_module="aes_top")

    assert "function [7:0] aes_mode_sbox" in rtl
    assert "if (inv) begin" in rtl
    assert "case (b)" in rtl
    assert "case ({inv, b})" not in rtl
    assert "function [7:0] aes_inv_sbox" not in rtl
    assert "function [7:0] aes_sbox" not in rtl
    assert "sbox_byte8(key_rot_word[31:24], 1'b0)" in rtl
    assert "sbox_byte8(getb(sub_input, 5'd0), decrypt_reg)" in rtl
    assert "round_key [0:10]" not in rtl
    assert "key_next(" not in rtl
    assert "key_prev(" not in rtl


def test_from_scratch_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")
    (rtl_dir / "baseline_helper.v").write_text("module baseline_helper; endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_iterative_core",
        kind="from_scratch_aes_iterative_core",
        tier="architecture",
        direction_id="from_scratch_aes_iterative_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert not (rtl_dir / "baseline_helper.v").exists()
    assert (candidate_dir / "architecture_plan.md").exists()


def test_from_scratch_keyseq_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_keyseq_core",
        kind="from_scratch_aes_keyseq_core",
        tier="architecture",
        direction_id="from_scratch_aes_keyseq_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "key_build_idx" in generated
    assert "Candidate kind: from_scratch_aes_keyseq_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_wordserial_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_wordserial_core",
        kind="from_scratch_aes_wordserial_core",
        tier="architecture",
        direction_id="from_scratch_aes_wordserial_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "sub_word_idx" in generated
    assert "Candidate kind: from_scratch_aes_wordserial_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_rolling_key_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_rolling_key_core",
        kind="from_scratch_aes_rolling_key_core",
        tier="architecture",
        direction_id="from_scratch_aes_rolling_key_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "current_key" in generated
    assert "Candidate kind: from_scratch_aes_rolling_key_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_rolling_wordserial_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_rolling_wordserial_core",
        kind="from_scratch_aes_rolling_wordserial_core",
        tier="architecture",
        direction_id="from_scratch_aes_rolling_wordserial_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "round_key [0:10]" not in generated
    assert "sub_word_idx" in generated
    assert "Candidate kind: from_scratch_aes_rolling_wordserial_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_rolling_byteserial_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_rolling_byteserial_core",
        kind="from_scratch_aes_rolling_byteserial_core",
        tier="architecture",
        direction_id="from_scratch_aes_rolling_byteserial_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "round_key [0:10]" not in generated
    assert "sub_byte_idx" in generated
    assert "Candidate kind: from_scratch_aes_rolling_byteserial_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_rolling_wordserial_colserial_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_rolling_wordserial_colserial_core",
        kind="from_scratch_aes_rolling_wordserial_colserial_core",
        tier="architecture",
        direction_id="from_scratch_aes_rolling_wordserial_colserial_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "round_key [0:10]" not in generated
    assert "mix_col_idx" in generated
    assert "Candidate kind: from_scratch_aes_rolling_wordserial_colserial_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_single_sbox_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_single_sbox_core",
        kind="from_scratch_aes_single_sbox_core",
        tier="architecture",
        direction_id="from_scratch_aes_single_sbox_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "round_key [0:10]" not in generated
    assert "PHASE_KEY_SBOX" in generated
    assert "Candidate kind: from_scratch_aes_single_sbox_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_single_sbox_colserial_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_single_sbox_colserial_core",
        kind="from_scratch_aes_single_sbox_colserial_core",
        tier="architecture",
        direction_id="from_scratch_aes_single_sbox_colserial_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "PHASE_MIX" in generated
    assert "Candidate kind: from_scratch_aes_single_sbox_colserial_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_true_single_sbox_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_true_single_sbox_core",
        kind="from_scratch_aes_true_single_sbox_core",
        tier="architecture",
        direction_id="from_scratch_aes_true_single_sbox_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "sbox_lookup_out" in generated
    assert "Candidate kind: from_scratch_aes_true_single_sbox_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_true_single_sbox_mode_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_true_single_sbox_mode_core",
        kind="from_scratch_aes_true_single_sbox_mode_core",
        tier="architecture",
        direction_id="from_scratch_aes_true_single_sbox_mode_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "aes_mode_sbox" in generated
    assert "function [7:0] aes_inv_sbox" not in generated
    assert "Candidate kind: from_scratch_aes_true_single_sbox_mode_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_composite_field_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_composite_field_sbox_core",
        kind="from_scratch_aes_composite_field_sbox_core",
        tier="architecture",
        direction_id="from_scratch_composite_field_sbox",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "aes_composite_sbox" in generated
    assert "function [7:0] aes_mode_sbox" not in generated
    assert "Candidate kind: from_scratch_aes_composite_field_sbox_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_true_single_sbox_mode_rolling_prune_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
        kind="from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
        tier="architecture",
        direction_id="from_scratch_key_schedule_register_prune",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "aes_mode_sbox" in generated
    assert "next_key_build" not in generated
    assert "Candidate kind: from_scratch_aes_true_single_sbox_mode_rolling_prune_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_single_sbox_mode_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_single_sbox_mode_core",
        kind="from_scratch_aes_single_sbox_mode_core",
        tier="architecture",
        direction_id="from_scratch_aes_single_sbox_mode_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "aes_mode_sbox" in generated
    assert "function [7:0] aes_inv_sbox" not in generated
    assert "Candidate kind: from_scratch_aes_single_sbox_mode_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_from_scratch_single_sbox_mode_split_candidate_replaces_baseline_rtl_with_generated_core(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text("module aes_top; baseline_marker u(); endmodule\n", encoding="utf-8")

    spec = CandidateSpec(
        name="from_scratch_aes_single_sbox_mode_split_core",
        kind="from_scratch_aes_single_sbox_mode_split_core",
        tier="architecture",
        direction_id="from_scratch_aes_single_sbox_mode_split_core",
    )

    config = load_project_config(_make_project(tmp_path))
    assert aes_agent._apply_controller_candidate_strategy(candidate_dir, spec=spec, config=config)
    generated = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "baseline_marker" not in generated
    assert "aes_mode_sbox" in generated
    assert "case ({inv, b})" not in generated
    assert "Candidate kind: from_scratch_aes_single_sbox_mode_split_core" in (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")


def test_prepare_candidate_wires_activity_dump_into_implementation_power(tmp_path):
    config = load_project_config(_make_project(tmp_path))
    controller = AESAgentController(config=config, provider=MockAesProvider())
    run_dir = tmp_path / "run"

    candidate_dir = controller._prepare_candidate(run_dir, "area_probe")

    sim_tcl = (candidate_dir / "scripts" / "run_sim.tcl").read_text(encoding="utf-8")
    implementation_tcl = (candidate_dir / "scripts" / "run_implementation.tcl").read_text(encoding="utf-8")
    assert "set activity_vcd_path [file join $activity_dir aes_activity.vcd]" in sim_tcl
    assert "set activity_file activity/aes_activity.vcd" in implementation_tcl
    assert "activity_power_status.json" in implementation_tcl


def test_recommendation_mentions_area_first_objective():
    summary = {
        "objective_name": "area_first",
        "ranked": [
            {
                "name": "controller_sbox_sync_bram",
                "candidate_tier": "rtl_structural",
                "score": 0.92,
                "metrics": {
                    "ppa_evidence_level": "ooc_implementation",
                    "lut": 900,
                    "ff": 1700,
                    "bram": 2,
                    "power_w": 0.095,
                    "latency_cycles": 40,
                },
            }
        ],
    }

    text = aes_agent._recommendation_markdown(summary)

    assert "area_first" in text
    assert "LUT" in text
    assert "BRAM" in text
    assert "low-power objective" not in text


def test_recommendation_calls_out_best_structural_area_candidate_when_tool_wins():
    summary = {
        "objective_name": "area_first",
        "objective_weights": {"area": 0.6, "power": 0.25, "latency": 0.15},
        "ranked": [
            {
                "name": "controller_strategy_power",
                "candidate_tier": "tool_constraint",
                "score": 0.98,
                "metrics": {"lut": 100, "ff": 100, "bram": 0, "power_w": 0.08, "latency_cycles": 1},
            },
            {
                "name": "controller_mixcolumns_byte_serial",
                "candidate_tier": "rtl_structural",
                "score": 0.99,
                "metrics": {"lut": 90, "ff": 99, "bram": 0, "power_w": 0.10, "latency_cycles": 1},
            },
            {
                "name": "baseline",
                "candidate_tier": "baseline",
                "score": 1.0,
                "metrics": {"lut": 100, "ff": 100, "bram": 0, "power_w": 0.10, "latency_cycles": 1},
            },
        ],
    }

    text = aes_agent._recommendation_markdown(summary)

    assert "Overall weighted winner: `controller_strategy_power`" in text
    assert "Best RTL/architecture area candidate: `controller_mixcolumns_byte_serial`" in text
    assert "area delta `-11.0`" in text


def test_recommendation_marks_tool_calibrated_structural_candidate():
    summary = {
        "objective_name": "area_first",
        "ranked": [
            {
                "name": "controller_array_lutrom_power_route",
                "candidate_tier": "rtl_structural",
                "optimization_type": "no_bram_array_sbox_mode_implementation_power_route",
                "score": 0.84,
                "metrics": {"lut": 1179, "ff": 1070, "bram": 0, "power_w": 0.091, "latency_cycles": 1003},
            }
        ],
    }

    text = aes_agent._recommendation_markdown(summary)

    assert "candidate-specific implementation directive calibration" in text
    assert "pure RTL-only gain" in text


def test_recommendation_separates_no_bram_and_bram_tradeoff_winners():
    summary = {
        "objective_name": "area_first",
        "ranked": [
            {
                "name": "baseline",
                "candidate_tier": "baseline",
                "score": 1.0,
                "metrics": {"lut": 1213, "ff": 1751, "bram": 0, "power_w": 0.094, "latency_cycles": 1},
            },
            {
                "name": "controller_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune",
                "candidate_tier": "rtl_structural",
                "score": 0.82,
                "metrics": {"lut": 1166, "ff": 1207, "bram": 0, "power_w": 0.090, "latency_cycles": 1},
            },
            {
                "name": "controller_combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case",
                "candidate_tier": "rtl_structural",
                "score": 0.84,
                "metrics": {"lut": 1053, "ff": 1314, "bram": 1, "power_w": 0.089, "latency_cycles": 1},
            },
        ],
    }

    text = aes_agent._recommendation_markdown(summary)

    assert "Best current-run no-BRAM RTL/architecture candidate: `controller_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune`" in text
    assert "BRAM-tradeoff area winner: `controller_combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case`" in text
    assert "BRAM `1`" in text


def test_area_first_implementation_comparison_uses_area_for_beats_baseline():
    text = aes_agent._implementation_comparison_markdown(
        {
            "objective_name": "area_first",
            "ranked": [
                {
                    "name": "baseline",
                    "candidate_tier": "baseline",
                    "score": 1.0,
                    "metrics": {"lut": 100, "ff": 100, "bram": 0, "power_w": 0.10, "wns_ns": 1.0},
                },
                {
                    "name": "lower_power_bigger_area",
                    "candidate_tier": "rtl_structural",
                    "score": 0.9,
                    "metrics": {"lut": 150, "ff": 120, "bram": 0, "power_w": 0.08, "wns_ns": 1.0},
                    "beats_baseline": {"area_cost": {"delta": 70.0}, "power_w": {"delta": -0.02}},
                },
            ],
        }
    )

    assert "| lower_power_bigger_area | rtl_structural" in text
    assert "| lower_power_bigger_area | rtl_structural |  | vectorless | 0.9 | 150 | 120 | 0 | 1 | 1.0 | 0.08 | no |" in text


def test_raw_area_implementation_comparison_uses_area_for_beats_baseline():
    text = aes_agent._implementation_comparison_markdown(
        {
            "objective_name": "raw_area_min_throughput",
            "ranked": [
                {
                    "name": "baseline",
                    "candidate_tier": "baseline",
                    "score": 1.0,
                    "metrics": {"lut": 100, "ff": 100, "bram": 0, "power_w": 0.10, "wns_ns": 1.0},
                },
                {
                    "name": "raw_area_candidate",
                    "candidate_tier": "rtl_structural",
                    "score": 0.75,
                    "metrics": {"lut": 120, "ff": 30, "bram": 0, "power_w": 0.12, "wns_ns": 0.5},
                    "beats_baseline": {"area_cost": {"delta": -50.0}, "power_w": {"delta": 0.02}},
                },
            ],
        }
    )

    assert "| raw_area_candidate | rtl_structural |  | vectorless | 0.75 | 120 | 30 | 0 | 1 | 0.5 | 0.12 | yes |" in text


def test_auto_advance_decision_records_candidate_that_beats_baseline_but_not_current_no_bram_best():
    queue = {
        "queued": [
            {
                "name": "candidate",
                "direction_id": "sbox_share",
                "candidate_tier": "rtl_structural",
            }
        ]
    }
    candidate_results = [
        {
            "name": "candidate",
            "passed": True,
            "implementation": {"passed": True},
        }
    ]
    implementation_summary = {
        "ranked": [
            {
                "name": "candidate",
                "metrics": {"lut": 1201, "ff": 1485, "bram": 0, "ppa_evidence_level": "ooc_implementation"},
                "beats_baseline": {"area_cost": {"delta": -278}},
            }
        ]
    }
    prior_ledger = {
        "best_by_resource_mode": {
            "no_bram": {
                "name": "current_best",
                "metrics": {"lut": 1134, "ff": 933, "bram": 0},
            }
        }
    }

    decisions = aes_agent._auto_advance_decisions(queue, candidate_results, implementation_summary, prior_ledger=prior_ledger)

    assert decisions["decisions"][0]["decision"] == "record_evidence_candidate_not_better"
    assert decisions["decisions"][0]["reason"] == "does_not_beat_current_no_bram_best"
    assert decisions["decisions"][0]["current_best_name"] == "current_best"


def test_auto_advance_decision_repairs_functional_mismatch_when_structural_repair_budget_remains():
    queue = {"queued": [{"name": "candidate", "direction_id": "key_schedule", "candidate_tier": "rtl_structural"}]}
    candidate_results = [
        {
            "name": "candidate",
            "passed": False,
            "failure_class": "functional_mismatch",
            "repair_rounds_used": 1,
        }
    ]

    decisions = aes_agent._auto_advance_decisions(
        queue,
        candidate_results,
        {"ranked": []},
        max_repair_rounds=3,
    )

    decision = decisions["decisions"][0]
    assert decision["decision"] == "protocol_repair_same_direction"
    assert decision["reason"] == "functional_mismatch_repair_budget_available"
    assert decision["repair_action"] == "protocol_repair_same_direction"


def test_auto_advance_decision_abandons_functional_mismatch_when_repair_budget_exhausted():
    queue = {"queued": [{"name": "candidate", "direction_id": "key_schedule", "candidate_tier": "rtl_structural"}]}
    candidate_results = [
        {
            "name": "candidate",
            "passed": False,
            "failure_class": "functional_mismatch",
            "repair_rounds_used": 3,
        }
    ]

    decisions = aes_agent._auto_advance_decisions(
        queue,
        candidate_results,
        {"ranked": []},
        max_repair_rounds=3,
    )

    decision = decisions["decisions"][0]
    assert decision["decision"] == "abandon_candidate_or_close_direction"
    assert decision["reason"] == "functional_mismatch_repair_exhausted"


def test_auto_advance_decision_promotes_candidate_that_beats_current_no_bram_best():
    queue = {"queued": [{"name": "candidate", "direction_id": "sbox_share", "candidate_tier": "rtl_structural"}]}
    candidate_results = [{"name": "candidate", "passed": True, "implementation": {"passed": True}}]
    implementation_summary = {
        "ranked": [
            {
                "name": "candidate",
                "metrics": {"lut": 1000, "ff": 800, "bram": 0, "ppa_evidence_level": "ooc_implementation"},
                "beats_baseline": {"area_cost": {"delta": -900}},
            }
        ]
    }
    prior_ledger = {
        "best_by_resource_mode": {
            "no_bram": {"name": "current_best", "metrics": {"lut": 1134, "ff": 933, "bram": 0}}
        }
    }

    decisions = aes_agent._auto_advance_decisions(
        queue,
        candidate_results,
        implementation_summary,
        prior_ledger=prior_ledger,
    )

    decision = decisions["decisions"][0]
    assert decision["decision"] == "promote_new_winner_and_generate_local_sweep"
    assert decision["reason"] == "beats_current_no_bram_best"
    assert decision["follow_up_candidates"]


def test_auto_advance_decision_promotes_from_scratch_winner_to_concrete_followup():
    queue = {
        "queued": [
            {
                "name": "from_scratch_aes_true_single_sbox_mode_core",
                "direction_id": "from_scratch_sbox_true_single_mode",
                "candidate_tier": "architecture",
            }
        ]
    }
    candidate_results = [
        {
            "name": "from_scratch_aes_true_single_sbox_mode_core",
            "passed": True,
            "implementation": {"passed": True},
        }
    ]
    implementation_summary = {
        "ranked": [
            {
                "name": "from_scratch_aes_true_single_sbox_mode_core",
                "metrics": {"lut": 1299, "ff": 604, "bram": 0, "ppa_evidence_level": "ooc_implementation"},
                "beats_baseline": {"area_cost": {"delta": -1200}},
            }
        ]
    }
    prior_ledger = {
        "best_by_resource_mode": {
            "no_bram": {"name": "from_scratch_aes_true_single_sbox_core", "metrics": {"lut": 1314, "ff": 610, "bram": 0}}
        }
    }

    decisions = aes_agent._auto_advance_decisions(
        queue,
        candidate_results,
        implementation_summary,
        prior_ledger=prior_ledger,
    )

    decision = decisions["decisions"][0]
    followup = decision["follow_up_candidates"][0]
    assert followup["name"] == "from_scratch_aes_true_single_sbox_mode_split_core"
    assert followup["kind"] == "from_scratch_aes_true_single_sbox_mode_split_core"
    assert followup["algorithmic_frontier"] == "from_scratch_aes"
    assert followup["microarchitecture_family"] == "true_single_sbox"
    assert followup["sbox_ports"] == 1
    assert followup["key_schedule_mode"] == "shared_single_sbox"
    assert followup["mixcolumns_mode"] == "round_parallel"
    assert followup["resource_backend"] == "split_decode_lutrom"


def test_auto_advance_decision_uses_current_campaign_best_before_baseline():
    queue = {
        "queued": [
            {
                "name": "from_scratch_aes_true_single_sbox_mode_split_core",
                "direction_id": "from_scratch_sbox_true_single_mode",
                "candidate_tier": "architecture",
            }
        ]
    }
    candidate_results = [
        {
            "name": "from_scratch_aes_true_single_sbox_mode_split_core",
            "passed": True,
            "implementation": {"passed": True},
        }
    ]
    implementation_summary = {
        "ranked": [
            {
                "name": "from_scratch_aes_true_single_sbox_mode_split_core",
                "metrics": {"lut": 1314, "ff": 604, "bram": 0, "ppa_evidence_level": "ooc_implementation"},
                "beats_baseline": {"area_cost": {"delta": -1833}},
            }
        ]
    }
    current_campaign_ledger = {
        "best_by_resource_mode": {
            "no_bram": {
                "name": "controller_from_scratch_aes_true_single_sbox_mode_core",
                "metrics": {"lut": 1299, "ff": 604, "bram": 0, "ppa_evidence_level": "ooc_implementation"},
            }
        }
    }

    decisions = aes_agent._auto_advance_decisions(
        queue,
        candidate_results,
        implementation_summary,
        prior_ledger={},
        current_campaign_ledger=current_campaign_ledger,
    )

    decision = decisions["decisions"][0]
    assert decision["decision"] == "record_evidence_candidate_not_better"
    assert decision["reason"] == "does_not_beat_current_no_bram_best"
    assert decision["current_best_name"] == "controller_from_scratch_aes_true_single_sbox_mode_core"
    assert decision["area_delta_to_current_best"] == 15
    assert decision["follow_up_candidates"] == []


def test_auto_advance_decision_records_implementation_rejected_by_hard_constraints():
    queue = {
        "queued": [
            {
                "name": "from_scratch_aes_composite_field_sbox_core",
                "direction_id": "from_scratch_composite_field_sbox",
                "candidate_tier": "architecture",
            }
        ]
    }
    candidate_results = [
        {
            "name": "from_scratch_aes_composite_field_sbox_core",
            "passed": True,
            "implementation": {"passed": True},
        }
    ]
    implementation_summary = {
        "ranked": [],
        "rejected": [
            {
                "name": "from_scratch_aes_composite_field_sbox_core",
                "metrics": {
                    "lut": 2650,
                    "ff": 607,
                    "bram": 0,
                    "wns_ns": -19.886,
                    "ppa_evidence_level": "ooc_implementation",
                },
            }
        ],
    }

    decisions = aes_agent._auto_advance_decisions(queue, candidate_results, implementation_summary)

    decision = decisions["decisions"][0]
    assert decision["decision"] == "record_evidence_candidate_not_better"
    assert decision["reason"] == "implementation_rejected_by_hard_constraints"
    assert decision["implementation_passed"] is True
    assert decision["ppa_evidence_level"] == "ooc_implementation"


def test_direction_state_closes_direction_after_two_functional_mismatches():
    decisions = {
        "decisions": [
            {
                "candidate": "cand_a",
                "direction_id": "key_schedule",
                "candidate_tier": "rtl_structural",
                "decision": "abandon_candidate",
                "reason": "functional_mismatch",
            },
            {
                "candidate": "cand_b",
                "direction_id": "key_schedule",
                "candidate_tier": "rtl_structural",
                "decision": "abandon_candidate_or_close_direction",
                "reason": "functional_mismatch_repair_exhausted",
            },
        ]
    }

    state = aes_agent._direction_state_from_decisions(decisions, close_threshold=2)

    assert state["directions"]["key_schedule"]["closed"] is True
    assert state["directions"]["key_schedule"]["closure_reason"] == "functional_mismatch_repair_exhausted_threshold"
    assert state["closed_directions"][0]["direction_id"] == "key_schedule"


def test_implementation_comparison_reports_power_activity_source():
    text = aes_agent._implementation_comparison_markdown(
        {
            "objective_name": "area_first",
            "ranked": [
                {
                    "name": "candidate",
                    "candidate_tier": "rtl_structural",
                    "score": 0.8,
                    "metrics": {
                        "ppa_evidence_level": "ooc_implementation",
                        "lut": 90,
                        "ff": 80,
                        "bram": 0,
                        "latency_cycles": 1,
                        "wns_ns": 0.5,
                        "power_w": 0.11,
                        "power_activity_source": "vcd",
                    },
                }
            ],
        }
    )

    assert "Power activity" in text
    assert "| candidate | rtl_structural | ooc_implementation | vcd |" in text


def test_aes_agent_rejects_placeholder_top_rewrite_before_sim(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    sim_calls = []

    class PlaceholderProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return json.dumps(
                    {
                        "candidates": [
                            {
                                "name": "fake_area_win",
                                "files": [
                                    {
                                        "path": "rtl/aes_top.v",
                                        "content": """
module aes_top(
  input clk, input rst_n, input start_i, input decrypt,
  input [127:0] data_in, input [127:0] key_in,
  output reg [127:0] data_o, output reg ready_o
);
  // TODO: ... (round function)
  always @(posedge clk) begin
    data_o <= data_in;
    ready_o <= start_i;
  end
endmodule
""",
                                    }
                                ],
                                "rationale": "fake small RTL",
                            }
                        ]
                    }
                )
            return super().complete(messages, temperature=temperature)

    def fake_sim(candidate_dir, script_path, executable):
        sim_calls.append(candidate_dir.name)
        return VivadoRunResult(True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=PlaceholderProvider(),
        sim_runner=fake_sim,
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    rejected = [item for item in manifest["candidates"] if item["name"] == "fake_area_win"]

    assert rejected
    assert rejected[0]["status"] == "rejected"
    assert "RTL contains placeholder or unfinished logic: rtl/aes_top.v" in rejected[0]["rejection_reasons"]
    assert "fake_area_win" not in sim_calls


def test_aes_agent_run_timestamp_uses_subsecond_suffix(monkeypatch):
    class FakeTime:
        @staticmethod
        def strftime(fmt):
            assert fmt == "%Y%m%d-%H%M%S"
            return "20260602-003155"

        @staticmethod
        def time_ns():
            return 123456789

    monkeypatch.setattr(aes_agent, "time", FakeTime)

    assert aes_agent._run_timestamp() == "20260602-003155-123456789"


def test_aes_agent_mock_loop_generates_artifacts_candidates_and_signoff(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_calls = []
    sim_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        sim_calls.append(candidate_dir.name)
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("PASS\n", encoding="utf-8")
        return VivadoRunResult(
            passed=True,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=log_path,
            stdout="PASS\n",
            stderr="",
            returncode=0,
        )

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        power = 0.100 if candidate_dir.name == "baseline" else 0.080
        (reports / "utilization.rpt").write_text(
            "| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n| Block RAM Tile | 0 | 0 |\n| DSPs | 0 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(
            passed=True,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=log_path,
            stdout="synth ok\n",
            stderr="",
            returncode=0,
        )

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))

    assert record["final_status"] == "completed"
    assert (run_dir / "spec" / "aes_spec.md").exists()
    assert (run_dir / "models" / "aes_reference.py").exists()
    assert (run_dir / "tb" / "generated" / "tb_aes_agent.sv").exists()
    assert (run_dir / "candidates" / "llm_low_power" / "constraints" / "aes_top.xdc").exists()
    assert [item["name"] for item in summary["ranked"]] == ["llm_low_power", "baseline"]
    assert (run_dir / "candidate_pareto.md").exists()
    assert (run_dir / "final_recommendation.md").exists()
    assert (run_dir / "signoff_checklist.md").exists()
    assert sim_calls == ["baseline", "llm_low_power"]
    assert synth_calls == ["baseline", "llm_low_power"]


def test_aes_agent_reuses_cached_baseline_when_source_hash_is_unchanged(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    sim_calls = []
    synth_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        sim_calls.append(candidate_dir.name)
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("PASS\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, "PASS\n", "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        return _fake_success_synth(candidate_dir)

    for _ in range(2):
        AESAgentController(
            config=config,
            provider=MockAesProvider(),
            sim_runner=fake_sim,
            synth_runner=fake_synth,
        ).run(dry_run=False)

    assert sim_calls.count("baseline") == 1
    assert synth_calls.count("baseline") == 1
    assert sim_calls.count("llm_low_power") == 2
    assert synth_calls.count("llm_low_power") == 2
    assert (config.project_dir / ".icer_cache" / "baseline").exists()


def test_aes_agent_runs_implementation_on_top_k_candidates(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    config_text = config_text.replace(
        "  max_repair_rounds: 2",
        "  max_repair_rounds: 2\n  convergence_patience: 1",
    )
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)
    impl_calls = []

    def fake_synth(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        power = 0.100 if candidate_dir.name == "baseline" else 0.080
        (reports / "utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", log_path, "synth ok\n", "", 0)

    def fake_impl(candidate_dir, script_path, executable):
        impl_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut = 100 if candidate_dir.name == "baseline" else 90
        power = 0.100 if candidate_dir.name == "baseline" else 0.070
        (reports / "implementation_utilization.rpt").write_text(f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.500\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        (reports / "activity_power_status.json").write_text(
            '{"power_activity_source":"vcd","activity_file":"activity/aes_activity.vcd","activity_import_status":"imported"}',
            encoding="utf-8",
        )
        log_path = candidate_dir / "vivado_impl.log"
        stdout = "impl ok\n42% of nets annotated\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, stdout, "", 0)

    def fake_sim(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_sim.log"
        stdout = "PASS\nAES_AGENT_LATENCY decrypt=0 candidate=1004 golden=1004\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, stdout, "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))

    assert impl_calls == ["baseline", "llm_low_power"]
    assert (run_dir / "implementation_ppa_summary.json").exists()
    assert (run_dir / "real_implementation_comparison.md").exists()
    assert summary["ranked"][0]["name"] == "llm_low_power"
    assert summary["ranked"][0]["metrics"]["power_w"] == 0.070
    assert summary["ranked"][0]["metrics"]["ppa_level"] == "implementation"
    assert summary["ranked"][0]["metrics"]["implementation_mode"] == "out_of_context"
    assert summary["ranked"][0]["metrics"]["constraint_completeness"] == "clock_only"
    assert summary["ranked"][0]["metrics"]["ppa_evidence_level"] == "ooc_implementation"
    assert summary["ranked"][0]["metrics"]["power_activity_source"] == "vcd"
    assert summary["ranked"][0]["metrics"]["activity_annotation_percent"] == 42
    comparison = (run_dir / "real_implementation_comparison.md").read_text(encoding="utf-8")
    assert "| llm_low_power | tool_constraint | ooc_implementation | vcd |" in comparison
    ledger = json.loads((config.runs_dir / "cross_run_implementation_ledger.json").read_text(encoding="utf-8"))
    assert any(item["run_dir"] == str(run_dir) and item["name"] == "llm_low_power" for item in ledger["records"])


def test_aes_agent_rejects_candidate_when_required_implementation_fails(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)

    def fake_synth(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        power = 0.100 if candidate_dir.name == "baseline" else 0.080
        (reports / "utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", log_path, "synth ok\n", "", 0)

    def fake_impl(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_impl.log"
        if candidate_dir.name == "baseline":
            reports = candidate_dir / "reports"
            reports.mkdir(exist_ok=True)
            (reports / "implementation_utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
            (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.500\n", encoding="utf-8")
            (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.100\n", encoding="utf-8")
            log_path.write_text("impl ok\n", encoding="utf-8")
            return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)
        log_path.write_text("ERROR: [Route 35-1] route failed\n", encoding="utf-8")
        return VivadoRunResult(False, "vivado impl", log_path, log_path.read_text(encoding="utf-8"), "", 1)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))

    assert [item["name"] for item in summary["ranked"]] == ["baseline"]
    rejected = {item["name"]: item for item in summary["rejected"]}
    assert rejected["llm_low_power"]["passed"] is False
    assert rejected["llm_low_power"]["failure_class"] == "implementation_failure"


def test_aes_agent_reuses_cached_baseline_implementation_when_source_hash_is_unchanged(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)
    impl_calls = []

    def fake_impl(candidate_dir, script_path, executable):
        impl_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        power = 0.100 if candidate_dir.name == "baseline" else 0.070
        (reports / "implementation_utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.500\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        log_path = candidate_dir / "vivado_impl.log"
        log_path.write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)

    for _ in range(2):
        AESAgentController(
            config=config,
            provider=MockAesProvider(),
            sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
                True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
            ),
            synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
            implementation_runner=fake_impl,
        ).run(dry_run=False)

    assert impl_calls.count("baseline") == 1
    assert impl_calls.count("llm_low_power") == 2
    assert (config.project_dir / ".icer_cache" / "baseline_implementation").exists()


def test_aes_agent_prefers_fixed_real_implementation_candidates():
    ranked = [
        {"name": "controller_clock_12ns"},
        {"name": "controller_strategy_power"},
        {"name": "controller_sbox_block_style"},
        {"name": "controller_strategy_area"},
        {"name": "controller_clock_8ns"},
    ]

    selected = aes_agent._select_implementation_candidate_names(ranked, top_k=3)

    assert selected == ["controller_clock_12ns", "controller_strategy_power", "controller_strategy_area"]


def test_aes_agent_preserves_structural_implementation_quota():
    ranked = [
        {"name": "controller_clock_12ns", "candidate_tier": "tool_constraint"},
        {"name": "controller_strategy_power", "candidate_tier": "tool_constraint"},
        {"name": "controller_sbox_reuse", "candidate_tier": "rtl_structural"},
        {"name": "controller_round_reuse", "candidate_tier": "rtl_structural"},
    ]

    selected = aes_agent._select_implementation_candidate_names(ranked, top_k=1, structural_min_impl=2)

    assert selected == ["controller_clock_12ns", "controller_sbox_reuse", "controller_round_reuse"]


def test_aes_agent_forces_lut_ff_improving_bram_tradeoff_into_implementation():
    ranked = [
        {"name": "controller_strategy_power", "candidate_tier": "tool_constraint", "metrics": {"lut": 100, "ff": 100, "bram": 0}},
        {"name": "baseline", "candidate_tier": "baseline", "metrics": {"lut": 100, "ff": 100, "bram": 0}},
        {"name": "controller_mixcolumns_byte_serial", "candidate_tier": "rtl_structural", "metrics": {"lut": 98, "ff": 100, "bram": 0}},
        {"name": "controller_sbox_case_rom", "candidate_tier": "rtl_structural", "metrics": {"lut": 80, "ff": 90, "bram": 1}},
    ]

    selected = aes_agent._select_implementation_candidate_names(ranked, top_k=1, structural_min_impl=1)

    assert selected == ["controller_strategy_power", "controller_mixcolumns_byte_serial", "controller_sbox_case_rom"]


def test_keep_hierarchy_probe_can_mark_multiple_instances_in_one_file(tmp_path):
    rtl_dir = tmp_path / "candidate" / "rtl"
    rtl_dir.mkdir(parents=True)
    top = rtl_dir / "aes_top.v"
    top.write_text(
        "module aes_top;\n  mixcolum u_mixcolum();\n  addroundkey u_add();\nendmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_keep_hierarchy_probe(tmp_path / "candidate", filename="aes_top.v", instance_name="u_mixcolum")
    assert aes_agent._apply_keep_hierarchy_probe(tmp_path / "candidate", filename="aes_top.v", instance_name="u_add")

    text = top.read_text(encoding="utf-8")
    assert text.count('(* keep_hierarchy = "yes" *)') == 2


def test_activity_enable_probe_adds_real_top_level_clock_enables(tmp_path):
    rtl_dir = tmp_path / "candidate" / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(input clk, input rst_n, input start_i, input decrypt);
    localparam IDLE = 4'b0001;
    reg [3:0] state;
    reg  [3:0]  state_next;
    reg decrypt_i;
    reg start_in;
    reg start_en;
    always @(posedge clk or negedge rst_n)  begin
        if(!rst_n)  begin
        decrypt_i <= 0;
        start_in <= 0;
        start_en <= 0;
        end
        else   begin
        decrypt_i <= decrypt;
        start_in <= start_i;
        start_en <= ~start_in && start_i;
        end
    end
    always@(posedge clk or negedge rst_n)  begin
      if(!rst_n)  begin
        state <= IDLE;
      end
      else begin
        state <= state_next;
      end
    end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_activity_enable_probe(tmp_path / "candidate", top_module="aes_top")

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_register_clock_enable" in text
    assert "wire aes_agent_active = start_en | (state != IDLE);" in text
    assert "else if(aes_agent_active) begin\n        state <= state_next;" in text
    assert "else if(start_i) begin\n        decrypt_i <= decrypt;" in text
    assert "else   begin\n        decrypt_i <= decrypt;" not in text


def test_aes_agent_classifies_unplaced_iobuf_as_physical_constraints_missing(tmp_path):
    log_path = tmp_path / "vivado_impl.log"
    log_path.write_text("ERROR: [Place 30-68] Instance data_in_IBUF[0]_inst (IBUF) is not placed\n", encoding="utf-8")
    result = VivadoRunResult(False, "vivado impl", log_path, log_path.read_text(encoding="utf-8"), "", 1)

    assert aes_agent._implementation_failure_class(result) == "physical_constraints_missing"


def test_aes_agent_protects_baseline_from_misconfigured_runs_dir(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace("testbench_dir: tb/baseline", "testbench_dir: tb/baseline\n  runs_dir: rtl/baseline/runs_bad")
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)

    try:
        AESAgentController(config=config, provider=MockAesProvider()).run(dry_run=True)
    except ValueError as exc:
        assert "runs_dir must not be inside protected source directories" in str(exc)
    else:
        raise AssertionError("controller should reject runs_dir inside baseline RTL")

    assert not (config.baseline_rtl_dir / "runs_bad").exists()


def test_aes_agent_writes_research_records(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])

    assert (run_dir / "analysis" / "aes_facts.json").exists()
    assert (run_dir / "analysis" / "algorithm_facts.json").exists()
    assert (run_dir / "analysis" / "rtl_structure.json").exists()
    assert (run_dir / "analysis" / "optimization_directions.json").exists()
    assert (run_dir / "candidate_manifest.json").exists()
    assert (run_dir / "candidate_batch_plan.json").exists()
    assert (run_dir / "failure_distribution.json").exists()
    assert (run_dir / "research_notes.md").exists()
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    assert [item["name"] for item in manifest["candidates"]] == ["baseline", "llm_low_power"]
    llm_entry = manifest["candidates"][1]
    assert llm_entry["candidate_tier"] == "tool_constraint"
    assert llm_entry["direction_id"] == "llm_low_power"
    directions = json.loads((run_dir / "analysis" / "optimization_directions.json").read_text(encoding="utf-8"))
    assert {"sbox_reuse", "round_reuse", "register_clock_enable"}.issubset({item["direction_id"] for item in directions})


def test_aes_agent_writes_tier_rankings_and_tool_result_note(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    def fake_synth(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        power = 0.090 if candidate_dir.name == "llm_low_power" else 0.100
        (reports / "utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", log_path, "synth ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))
    recommendation = (run_dir / "final_recommendation.md").read_text(encoding="utf-8")

    assert "tier_rankings" in summary
    assert "tool_constraint" in summary["tier_rankings"]
    assert "not RTL structural optimization evidence" in recommendation


def test_recommendation_marks_when_current_run_winner_is_not_cross_run_best():
    summary = {
        "objective_name": "area_first",
        "objective_weights": {"area": 0.6, "power": 0.25, "latency": 0.15},
        "ranked": [
            {
                "name": "controller_new_candidate",
                "score": 0.92,
                "candidate_tier": "rtl_structural",
                "metrics": {"lut": 1084, "ff": 1189, "bram": 1.0, "power_w": 0.095, "latency_cycles": 1113, "ppa_evidence_level": "ooc_implementation"},
            },
            {
                "name": "baseline",
                "score": 1.0,
                "candidate_tier": "baseline",
                "metrics": {"lut": 1213, "ff": 1751, "bram": 0.0, "power_w": 0.094, "latency_cycles": 1004, "ppa_evidence_level": "ooc_implementation"},
            },
        ],
    }
    ledger = {
        "best_overall": {
            "name": "controller_nobram_top_output_comb",
            "run_id": "20260604-233204-097533600",
            "score": 0.8726,
            "metrics": {"lut": 1182, "ff": 1206, "bram": 0.0, "power_w": 0.090, "latency_cycles": 1003},
        }
    }

    recommendation = aes_agent._recommendation_markdown(summary, ledger=ledger)

    assert "Current-run weighted winner" in recommendation
    assert "Overall weighted winner: `controller_nobram_top_output_comb`" in recommendation
    assert "Overall weighted winner: `controller_new_candidate`" not in recommendation
    assert "Cross-run best remains" in recommendation
    assert "controller_nobram_top_output_comb" in recommendation
    assert "not a new global best" in recommendation


def test_recommendation_reports_cross_run_resource_mode_winners():
    summary = {
        "ranked": [
            {
                "name": "controller_current",
                "score": 0.9,
                "candidate_tier": "rtl_structural",
                "metrics": {"lut": 1100, "ff": 1100, "bram": 0.5, "power_w": 0.09, "latency_cycles": 1003},
            }
        ],
    }
    ledger = {
        "best_overall": {
            "name": "controller_bram_best",
            "run_id": "20260605-a",
            "score": 0.84,
            "metrics": {"lut": 1100, "ff": 1063, "bram": 0.5, "latency_cycles": 1003},
        },
        "best_by_resource_mode": {
            "no_bram": {
                "name": "controller_no_bram_raw_area_best",
                "run_id": "20260605-b",
                "score": 0.847,
                "metrics": {"lut": 1179, "ff": 1070, "bram": 0.0, "latency_cycles": 1003},
            },
            "bram_tradeoff": {
                "name": "controller_bram_best",
                "run_id": "20260605-a",
                "score": 0.84,
                "metrics": {"lut": 1100, "ff": 1063, "bram": 0.5, "latency_cycles": 1003},
            },
        },
        "best_by_resource_mode_weighted": {
            "no_bram": {
                "name": "controller_no_bram_weighted_best",
                "run_id": "20260605-c",
                "score": 0.846,
                "metrics": {"lut": 1185, "ff": 1078, "bram": 0.0, "latency_cycles": 1003},
            },
            "bram_tradeoff": {
                "name": "controller_bram_best",
                "run_id": "20260605-a",
                "score": 0.84,
                "metrics": {"lut": 1100, "ff": 1063, "bram": 0.5, "latency_cycles": 1003},
            },
        },
    }

    recommendation = aes_agent._recommendation_markdown(summary, ledger=ledger)

    assert "Cross-run no-BRAM weighted best: `controller_no_bram_weighted_best`" in recommendation
    assert "Cross-run no-BRAM raw-area best: `controller_no_bram_raw_area_best`" in recommendation
    assert "Cross-run BRAM-tradeoff weighted best: `controller_bram_best`" in recommendation


def test_project_config_parses_structural_agent_options_and_candidate_tier(tmp_path):
    config_path = _make_project(tmp_path)
    project_dir = config_path.parent
    (project_dir / "rtl" / "baseline" / "aes_sbox.v").write_text(
        "module aes_sbox(input clk);\n  sbox_word u_sbox_word(.clk(clk));\nendmodule\nmodule sbox_word(input clk); endmodule\n",
        encoding="utf-8",
    )
    text = config_path.read_text(encoding="utf-8")
    text = text.replace(
        "  max_repair_rounds: 2",
        "  max_repair_rounds: 2\n  structural_min_impl: 2\n  direction_repair_policy: preserve_direction",
    )
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
      tier: baseline
      optimization_type: baseline
      direction_id: baseline
    - name: sbox_reuse
      kind: sbox_reuse
      tier: rtl_structural
      optimization_type: sbox_resource_reuse
      direction_id: sbox_reuse
      structural_change_summary: Share S-box resources across bytes.
"""
    config_path.write_text(text, encoding="utf-8")

    config = load_project_config(config_path)

    assert config.agent.structural_min_impl == 2
    assert config.agent.direction_repair_policy == "preserve_direction"
    assert config.candidates[1].tier == "rtl_structural"
    assert config.candidates[1].direction_id == "sbox_reuse"


def test_aes_agent_generates_structural_portfolio_even_when_llm_candidate_is_accepted(tmp_path):
    config_path = _make_project(tmp_path)
    project_dir = config_path.parent
    (project_dir / "rtl" / "baseline" / "aes_sbox.v").write_text(
        "module aes_sbox(input clk);\n  sbox_word u_sbox_word(.clk(clk));\nendmodule\nmodule sbox_word(input clk); endmodule\n",
        encoding="utf-8",
    )
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 5")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
      tier: baseline
      optimization_type: baseline
      direction_id: baseline
    - name: sbox_reuse
      kind: sbox_reuse
      tier: rtl_structural
      optimization_type: sbox_resource_reuse
      direction_id: sbox_reuse
    - name: clock_12ns
      kind: clock
      tier: tool_constraint
      optimization_type: clock_sweep
      direction_id: clock_12ns
      clock_period_ns: 12.0
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    record = AESAgentController(config=config, provider=MockAesProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    names = [item["name"] for item in manifest["candidates"]]
    structural = [item for item in manifest["candidates"] if item.get("candidate_tier") == "rtl_structural"]

    assert "llm_low_power" in names
    assert "controller_sbox_reuse" in names
    assert "controller_clock_12ns" not in names
    assert structural[0]["direction_id"] == "sbox_reuse"


def test_aes_agent_records_disabled_candidate_evidence_without_generating_it(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 4")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: nobram_top_output_rcon_comb
      kind: combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb
      enabled: false
      tier: rtl_structural
      optimization_type: no_bram_winner_top_output_plus_rcon_register_prune
      direction_id: combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb
      disabled_reason: Real OOC implementation was worse than current no-BRAM winner.
      evidence_path: runs/20260605-001736-675398800/nobram_rcon_prune_focused_results.md
    - name: sbox_reuse
      kind: sbox_reuse
      tier: rtl_structural
      direction_id: sbox_reuse
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    record = AESAgentController(config=config, provider=MockAesProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    facts = json.loads((run_dir / "analysis" / "aes_facts.json").read_text(encoding="utf-8"))
    directions = json.loads((run_dir / "analysis" / "optimization_directions.json").read_text(encoding="utf-8"))

    generated_names = [item["name"] for item in manifest["candidates"]]
    assert "controller_nobram_top_output_rcon_comb" not in generated_names
    assert manifest["disabled_candidates"][0]["name"] == "nobram_top_output_rcon_comb"
    assert manifest["disabled_candidates"][0]["evidence_path"] == "runs/20260605-001736-675398800/nobram_rcon_prune_focused_results.md"
    assert manifest["closed_directions"][0]["direction_id"] == "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb"
    assert manifest["closed_directions"][0]["closure_reason"] == "Real OOC implementation was worse than current no-BRAM winner."
    assert facts["disabled_candidates"][0]["disabled_reason"] == "Real OOC implementation was worse than current no-BRAM winner."
    disabled_direction = [
        item
        for item in directions
        if item["direction_id"] == "combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb"
    ][0]
    assert disabled_direction["disabled_by_config"] is True
    assert disabled_direction["selected_by_config"] is False


def test_aes_agent_analysis_lists_next_stage_key_schedule_and_sbox_share_directions(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: nobram_key_schedule_valid_hold_microarch
      kind: nobram_key_schedule_valid_hold_microarch
      direction_id: nobram_key_schedule_valid_hold_microarch
    - name: nobram_sbox_key_schedule_mode_share
      kind: nobram_sbox_key_schedule_mode_share
      direction_id: nobram_sbox_key_schedule_mode_share
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    record = AESAgentController(config=config, provider=MockAesProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    directions = json.loads((run_dir / "analysis" / "optimization_directions.json").read_text(encoding="utf-8"))
    by_id = {item["direction_id"]: item for item in directions}

    assert by_id["nobram_key_schedule_valid_hold_microarch"]["selected_by_config"] is True
    assert by_id["nobram_key_schedule_valid_hold_microarch"]["candidate_tier"] == "rtl_structural"
    assert "key_memory.v" in " ".join(by_id["nobram_key_schedule_valid_hold_microarch"]["rtl_files_expected_to_change"])
    assert by_id["nobram_sbox_key_schedule_mode_share"]["selected_by_config"] is True
    assert by_id["nobram_sbox_key_schedule_mode_share"]["candidate_tier"] == "rtl_structural"
    assert "memory_S_mode.v" in " ".join(by_id["nobram_sbox_key_schedule_mode_share"]["rtl_files_expected_to_change"])


def test_aes_agent_dry_run_writes_auto_run_queue_without_launching_tools(tmp_path):
    config_path = _make_project(tmp_path)
    _prepare_next_stage_structural_baseline(config_path)
    config = load_project_config(config_path)

    def forbidden_runner(candidate_dir, script_path, executable):
        raise AssertionError(f"dry-run should not launch EDA for {candidate_dir.name}")

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=forbidden_runner,
        synth_runner=forbidden_runner,
        implementation_runner=forbidden_runner,
    ).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))

    assert record["final_status"] == "dry_run_ready"
    queued = {item["name"] for item in queue["queued"]}
    assert "controller_nobram_key_schedule_valid_hold_microarch" in queued
    assert "controller_nobram_sbox_key_schedule_mode_share" in queued
    assert queue["dry_run"] is True
    assert "differential_sim" in queue["stages"]
    assert (run_dir / "real_run_status.md").exists()


def test_from_scratch_candidate_enters_auto_queue_and_manifest(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 4")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: from_scratch_aes_iterative_core
      kind: from_scratch_aes_iterative_core
      tier: architecture
      optimization_type: from_scratch_aes128_iterative_core
      direction_id: from_scratch_aes_iterative_core
      factors:
        - from_scratch_round_core
        - from_scratch_key_schedule
        - from_scratch_sbox
        - from_scratch_control_fsm
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        focus_candidates=["from_scratch_aes_iterative_core"],
    ).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))
    candidate_dir = run_dir / "candidates" / "controller_from_scratch_aes_iterative_core"
    comparison = (run_dir / "from_scratch_comparison.md").read_text(encoding="utf-8")

    entry = [item for item in manifest["candidates"] if item["name"] == "controller_from_scratch_aes_iterative_core"][0]
    assert entry["candidate_tier"] == "architecture"
    assert entry["direction_id"] == "from_scratch_aes_iterative_core"
    assert entry["factors"] == [
        "from_scratch_round_core",
        "from_scratch_key_schedule",
        "from_scratch_sbox",
        "from_scratch_control_fsm",
    ]
    assert "controller_from_scratch_aes_iterative_core" in {item["name"] for item in queue["queued"]}
    assert (candidate_dir / "rtl" / "aes_top.v").exists()
    assert (candidate_dir / "architecture_plan.md").exists()
    assert "controller_from_scratch_aes_iterative_core" in comparison
    assert "dry-run" in comparison.lower()


def test_from_scratch_run_writes_comparison_report_with_mock_implementation(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 4")
    text = text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: from_scratch_aes_iterative_core
      kind: from_scratch_aes_iterative_core
      tier: architecture
      optimization_type: from_scratch_aes128_iterative_core
      direction_id: from_scratch_aes_iterative_core
      factors:
        - from_scratch_round_core
        - from_scratch_key_schedule
        - from_scratch_sbox
        - from_scratch_control_fsm
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    def fake_sim(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text(
            "AES differential tests passed\n$finish called\nAES_AGENT_LATENCY decrypt=0 candidate=11 golden=1004\n",
            encoding="utf-8",
        )
        return VivadoRunResult(True, "vivado sim", log_path, log_path.read_text(encoding="utf-8"), "", 0)

    def fake_impl(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "implementation_utilization.rpt").write_text("| Slice LUTs | 1400 | 0 |\n| Slice Registers | 500 | 0 |\n", encoding="utf-8")
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.400\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.120\n", encoding="utf-8")
        log_path = candidate_dir / "vivado_impl.log"
        log_path.write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
        implementation_runner=fake_impl,
        focus_candidates=["from_scratch_aes_iterative_core"],
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])

    comparison = (run_dir / "from_scratch_comparison.md").read_text(encoding="utf-8")
    assert "controller_from_scratch_aes_iterative_core" in comparison
    assert "baseline" in comparison
    assert "current best" in comparison.lower()
    assert "OOC implementation" in comparison or "ooc_implementation" in comparison


def test_from_scratch_sim_failure_appears_in_comparison_report(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 4")
    text = text.replace("  max_repair_rounds: 2", "  max_repair_rounds: 0")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: from_scratch_aes_iterative_core
      kind: from_scratch_aes_iterative_core
      tier: architecture
      optimization_type: from_scratch_aes128_iterative_core
      direction_id: from_scratch_aes_iterative_core
      factors:
        - from_scratch_round_core
        - from_scratch_key_schedule
        - from_scratch_sbox
        - from_scratch_control_fsm
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    def fake_sim(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_sim.log"
        stdout = "Fatal: AES differential mismatch decrypt=0 expected=0011 got=2233\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(False, "vivado sim", log_path, stdout, "", 1)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
        focus_candidates=["from_scratch_aes_iterative_core"],
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])

    comparison = (run_dir / "from_scratch_comparison.md").read_text(encoding="utf-8")
    assert "controller_from_scratch_aes_iterative_core" in comparison
    assert "functional_mismatch" in comparison
    assert "not counted as final PPA evidence" in comparison


def test_aes_agent_non_dry_run_auto_queue_executes_new_structural_candidates_through_implementation(tmp_path):
    config_path = _make_project(tmp_path)
    _prepare_next_stage_structural_baseline(config_path)
    config = load_project_config(config_path)
    sim_calls = []
    synth_calls = []
    impl_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        sim_calls.append(candidate_dir.name)
        log_path = candidate_dir / "vivado_sim.log"
        stdout = "AES differential tests passed\n$finish called at time : 100 ns\nAES_AGENT_LATENCY decrypt=0 candidate=1003 golden=1004\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, stdout, "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        return _fake_success_synth(candidate_dir)

    def fake_impl(candidate_dir, script_path, executable):
        impl_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut = 90 if candidate_dir.name == "controller_nobram_key_schedule_valid_hold_microarch" else 95
        ff = 70 if candidate_dir.name == "controller_nobram_key_schedule_valid_hold_microarch" else 75
        (reports / "implementation_utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | {ff} | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.500\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.100\n", encoding="utf-8")
        log_path = candidate_dir / "vivado_impl.log"
        log_path.write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))
    decisions = json.loads((run_dir / "auto_advance_decisions.json").read_text(encoding="utf-8"))

    queued = [item["name"] for item in queue["queued"]]
    assert "controller_nobram_key_schedule_valid_hold_microarch" in queued
    assert "controller_nobram_sbox_key_schedule_mode_share" in queued
    assert "controller_nobram_key_schedule_valid_hold_microarch" in sim_calls
    assert "controller_nobram_sbox_key_schedule_mode_share" in synth_calls
    assert "controller_nobram_key_schedule_valid_hold_microarch" in impl_calls
    assert "controller_nobram_sbox_key_schedule_mode_share" in impl_calls
    assert decisions["automation_mode"] == "auto_run_new_candidates"
    assert (run_dir / "real_run_status.md").read_text(encoding="utf-8").count("controller_nobram") >= 2


def test_from_scratch_campaign_runs_generated_followup_without_user_continue(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    config_text = config_text.replace(
        "  max_repair_rounds: 2",
        "  max_repair_rounds: 2\n  convergence_patience: 1",
    )
    config_text = config_text + """
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: from_scratch_aes_true_single_sbox_mode_core
      kind: from_scratch_aes_true_single_sbox_mode_core
      tier: architecture
      optimization_type: algorithmic_local_sweep
      direction_id: from_scratch_sbox_true_single_mode
"""
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)
    prior = config.runs_dir / "20260606-prior"
    prior.mkdir(parents=True)
    (prior / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "from_scratch_aes_true_single_sbox_core",
                        "candidate_tier": "architecture",
                        "metrics": {
                            "lut": 1314,
                            "ff": 610,
                            "bram": 0,
                            "wns_ns": 0.5,
                            "power_w": 0.09,
                            "latency_cycles": 291,
                            "ppa_evidence_level": "ooc_implementation",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sim_calls = []
    synth_calls = []
    impl_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        sim_calls.append(candidate_dir.name)
        log_path = candidate_dir / "vivado_sim.log"
        stdout = "AES differential tests passed\n$finish called at time : 100 ns\nAES_AGENT_LATENCY decrypt=0 candidate=291 golden=291\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, stdout, "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        return _fake_success_synth(candidate_dir)

    def fake_impl(candidate_dir, script_path, executable):
        impl_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut_by_name = {
            "baseline": 2500,
            "controller_from_scratch_aes_true_single_sbox_mode_core": 1299,
            "from_scratch_aes_true_single_sbox_mode_split_core": 1314,
            "from_scratch_aes_composite_field_sbox_core": 1260,
        }
        lut = lut_by_name[candidate_dir.name]
        ff = 604 if candidate_dir.name != "baseline" else 900
        (reports / "implementation_utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | {ff} | 0 |\n| Block RAM Tile | 0 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.500\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.090\n", encoding="utf-8")
        log_path = candidate_dir / "vivado_impl.log"
        log_path.write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
        focus_candidates=["from_scratch_aes_true_single_sbox_mode_core"],
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    campaign_state = json.loads((run_dir / "campaign_state.json").read_text(encoding="utf-8"))
    implementation_summary = json.loads((run_dir / "implementation_ppa_summary.json").read_text(encoding="utf-8"))

    assert "from_scratch_aes_true_single_sbox_mode_split_core" in sim_calls
    assert "from_scratch_aes_true_single_sbox_mode_split_core" in synth_calls
    assert "from_scratch_aes_true_single_sbox_mode_split_core" in impl_calls
    assert "from_scratch_aes_composite_field_sbox_core" in sim_calls
    assert "from_scratch_aes_composite_field_sbox_core" in synth_calls
    assert "from_scratch_aes_composite_field_sbox_core" in impl_calls
    assert (run_dir / "candidates" / "from_scratch_aes_true_single_sbox_mode_split_core" / "rtl" / "aes_top.v").exists()
    assert (run_dir / "candidates" / "from_scratch_aes_composite_field_sbox_core" / "rtl" / "aes_top.v").exists()
    assert campaign_state["generated_followups"] == [
        "from_scratch_aes_true_single_sbox_mode_split_core",
        "from_scratch_aes_composite_field_sbox_core",
    ]
    assert campaign_state["iterations"][0]["generated_followups"] == ["from_scratch_aes_true_single_sbox_mode_split_core"]
    assert campaign_state["iterations"][1]["generated_followups"] == ["from_scratch_aes_composite_field_sbox_core"]
    assert campaign_state["stop_reason"] == "no_runnable_followups"
    assert campaign_state["direction_states"]["from_scratch_sbox_true_single_mode_split"]["status"] == "dominated"
    assert campaign_state["direction_states"]["from_scratch_sbox_true_single_mode_split"]["closed"] is True
    assert campaign_state["recommended_next_axes"] == []
    assert any(item["name"] == "from_scratch_aes_true_single_sbox_mode_split_core" for item in implementation_summary["ranked"])
    assert any(item["name"] == "from_scratch_aes_composite_field_sbox_core" for item in implementation_summary["ranked"])
    decisions = json.loads((run_dir / "auto_advance_decisions.json").read_text(encoding="utf-8"))
    assert decisions["decisions"][0]["candidate"] == "from_scratch_aes_composite_field_sbox_core"
    assert decisions["decisions"][0]["decision"] == "promote_new_winner_and_generate_local_sweep"
    summary_text = (run_dir / "from_scratch_campaign_summary.md").read_text(encoding="utf-8")
    assert "from_scratch_aes_true_single_sbox_mode_split_core" in summary_text
    assert "from_scratch_aes_composite_field_sbox_core" in summary_text
    assert "dominated" in summary_text
    assert "from_scratch_key_schedule_register_prune" not in summary_text
    assert "Stop reason" in summary_text


def test_from_scratch_campaign_preserves_followup_direction_metadata(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    config_text = config_text.replace(
        "  max_repair_rounds: 2",
        "  max_repair_rounds: 2\n  max_campaign_iterations: 6\n  convergence_patience: 1",
    )
    config_text = config_text + """
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: from_scratch_aes_true_single_sbox_mode_core
      kind: from_scratch_aes_true_single_sbox_mode_core
      tier: architecture
      optimization_type: algorithmic_local_sweep
      direction_id: from_scratch_sbox_true_single_mode
"""
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)

    def fake_sim(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_sim.log"
        stdout = "AES differential tests passed\n$finish called at time : 100 ns\nAES_AGENT_LATENCY decrypt=0 candidate=291 golden=291\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, stdout, "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        return _fake_success_synth(candidate_dir)

    def fake_impl(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        metrics_by_name = {
            "baseline": (2500, 900, 0.5),
            "controller_from_scratch_aes_true_single_sbox_mode_core": (1299, 604, 0.5),
            "from_scratch_aes_true_single_sbox_mode_split_core": (1314, 604, 0.5),
            "from_scratch_aes_composite_field_sbox_core": (2650, 607, -1.0),
            "from_scratch_aes_true_single_sbox_mode_rolling_prune_core": (1299, 604, 0.5),
            "from_scratch_aes_rolling_wordserial_core": (2657, 541, 0.5),
            "from_scratch_aes_rolling_byteserial_core": (2670, 543, 0.5),
            "from_scratch_aes_rolling_wordserial_colserial_core": (2694, 542, 0.5),
        }
        lut, ff, wns = metrics_by_name[candidate_dir.name]
        (reports / "implementation_utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | {ff} | 0 |\n| Block RAM Tile | 0 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text(f"WNS(ns) {wns:.3f}\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.090\n", encoding="utf-8")
        log_path = candidate_dir / "vivado_impl.log"
        log_path.write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
        focus_candidates=["from_scratch_aes_true_single_sbox_mode_core"],
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    campaign_state = json.loads((run_dir / "campaign_state.json").read_text(encoding="utf-8"))
    summary = json.loads((run_dir / "implementation_ppa_summary.json").read_text(encoding="utf-8"))
    by_name = {item["name"]: item for item in summary["all_candidate_results"]}

    assert campaign_state["generated_followups"] == [
        "from_scratch_aes_true_single_sbox_mode_split_core",
        "from_scratch_aes_composite_field_sbox_core",
        "from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
        "from_scratch_aes_rolling_wordserial_core",
        "from_scratch_aes_rolling_byteserial_core",
        "from_scratch_aes_rolling_wordserial_colserial_core",
    ]
    assert by_name["from_scratch_aes_true_single_sbox_mode_split_core"]["direction_id"] == "from_scratch_sbox_true_single_mode_split"
    assert by_name["from_scratch_aes_composite_field_sbox_core"]["direction_id"] == "from_scratch_composite_field_sbox"
    assert by_name["from_scratch_aes_true_single_sbox_mode_rolling_prune_core"]["direction_id"] == "from_scratch_key_schedule_register_prune"
    assert by_name["from_scratch_aes_rolling_wordserial_core"]["direction_id"] == "from_scratch_datapath_word_serial_sbox"
    assert by_name["from_scratch_aes_rolling_byteserial_core"]["direction_id"] == "from_scratch_datapath_byte_serial_sbox"
    assert by_name["from_scratch_aes_rolling_wordserial_colserial_core"]["direction_id"] == "from_scratch_mixcolumns_column_serial"
    assert campaign_state["direction_states"]["from_scratch_datapath_word_serial_sbox"]["status"] == "dominated"
    assert campaign_state["direction_states"]["from_scratch_datapath_word_serial_sbox"]["closed"] is True
    assert campaign_state["direction_states"]["from_scratch_datapath_byte_serial_sbox"]["status"] == "dominated"
    assert campaign_state["direction_states"]["from_scratch_datapath_byte_serial_sbox"]["closed"] is True
    assert campaign_state["direction_states"]["from_scratch_mixcolumns_column_serial"]["status"] == "dominated"
    assert campaign_state["direction_states"]["from_scratch_mixcolumns_column_serial"]["closed"] is True


def test_from_scratch_campaign_continues_after_composite_field_timeout(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    config_text = config_text.replace(
        "  max_repair_rounds: 2",
        "  max_repair_rounds: 2\n  max_campaign_iterations: 3\n  convergence_patience: 1",
    )
    config_text = config_text + """
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: from_scratch_aes_true_single_sbox_mode_core
      kind: from_scratch_aes_true_single_sbox_mode_core
      tier: architecture
      optimization_type: algorithmic_local_sweep
      direction_id: from_scratch_sbox_true_single_mode
"""
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)
    impl_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_sim.log"
        stdout = "AES differential tests passed\n$finish called at time : 100 ns\nAES_AGENT_LATENCY decrypt=0 candidate=291 golden=291\n"
        log_path.write_text(stdout, encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, stdout, "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        return _fake_success_synth(candidate_dir)

    def fake_impl(candidate_dir, script_path, executable):
        impl_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        if candidate_dir.name == "from_scratch_aes_composite_field_sbox_core":
            log_path = candidate_dir / "vivado_impl.log"
            log_path.write_text("Vivado batch timed out after 2700s\n", encoding="utf-8")
            return VivadoRunResult(False, "vivado impl", log_path, log_path.read_text(encoding="utf-8"), "", -1)
        metrics_by_name = {
            "baseline": (2500, 900, 0.5),
            "controller_from_scratch_aes_true_single_sbox_mode_core": (1299, 604, 0.5),
            "from_scratch_aes_true_single_sbox_mode_split_core": (1314, 604, 0.5),
            "from_scratch_aes_true_single_sbox_mode_rolling_prune_core": (1299, 604, 0.5),
        }
        lut, ff, wns = metrics_by_name[candidate_dir.name]
        (reports / "implementation_utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | {ff} | 0 |\n| Block RAM Tile | 0 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text(f"WNS(ns) {wns:.3f}\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.090\n", encoding="utf-8")
        log_path = candidate_dir / "vivado_impl.log"
        log_path.write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", log_path, "impl ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
        focus_candidates=["from_scratch_aes_true_single_sbox_mode_core"],
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    campaign_state = json.loads((run_dir / "campaign_state.json").read_text(encoding="utf-8"))
    decisions = json.loads((run_dir / "auto_advance_decisions.json").read_text(encoding="utf-8"))

    assert "from_scratch_aes_composite_field_sbox_core" in impl_calls
    assert "from_scratch_aes_true_single_sbox_mode_rolling_prune_core" in impl_calls
    assert campaign_state["generated_followups"] == [
        "from_scratch_aes_true_single_sbox_mode_split_core",
        "from_scratch_aes_composite_field_sbox_core",
        "from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
    ]
    assert decisions["decisions"][0]["candidate"] == "from_scratch_aes_true_single_sbox_mode_rolling_prune_core"


def test_from_scratch_priority_auto_directions_follow_runnable_registry():
    runnable = runnable_from_scratch_kinds()
    entries = [
        {"name": kind, "direction_id": kind}
        for kind in runnable
    ]
    entries.append(
        {
            "name": "from_scratch_aes_composite_field_sbox_core",
            "direction_id": "from_scratch_aes_composite_field_sbox_core",
        }
    )

    selected = aes_agent._current_priority_auto_direction_ids(entries)

    assert selected == runnable


def test_from_scratch_generator_map_matches_runnable_registry():
    assert aes_agent.implemented_from_scratch_candidate_kinds() == runnable_from_scratch_kinds()


def test_default_candidate_metadata_keeps_runnable_from_scratch_as_architecture():
    metadata = aes_agent._default_candidate_metadata("from_scratch_aes_composite_field_sbox_core")

    assert metadata["candidate_tier"] == "architecture"


def test_from_scratch_decision_followup_uses_shared_transition_builder():
    queue_item = {
        "name": "from_scratch_aes_true_single_sbox_mode_core",
        "direction_id": "from_scratch_sbox_true_single_mode",
        "candidate_tier": "architecture",
    }
    ranked_item = {"metrics": {"lut": 1299, "ff": 604, "bram": 0}}

    local_followup = aes_agent._local_sweep_candidates_for_direction(queue_item, ranked_item)[0]
    shared_followup = transition_followup_candidate(
        FROM_SCRATCH_TRANSITIONS["from_scratch_aes_true_single_sbox_mode_core"],
        seed_metrics=ranked_item["metrics"],
    )

    assert local_followup == shared_followup


def test_auto_run_queue_excludes_closed_and_previously_evidenced_candidates(tmp_path):
    config_path = _make_project(tmp_path)
    _prepare_next_stage_structural_baseline(config_path)
    config = load_project_config(config_path)
    prior = config.runs_dir / "20260606-prior"
    prior.mkdir(parents=True)
    (prior / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "controller_nobram_sbox_key_schedule_mode_share",
                        "candidate_tier": "rtl_structural",
                        "score": 0.8,
                        "metrics": {
                            "ppa_evidence_level": "ooc_implementation",
                            "latency_cycles": 1003,
                            "lut": 100,
                            "ff": 80,
                            "bram": 0,
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    record = AESAgentController(config=config, provider=MockAesProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))

    queued = {item["name"] for item in queue["queued"]}
    excluded = {item["name"]: item["reason"] for item in queue["excluded"]}
    assert "controller_nobram_key_schedule_valid_hold_microarch" in queued
    assert "controller_nobram_sbox_key_schedule_mode_share" not in queued
    assert excluded["controller_nobram_sbox_key_schedule_mode_share"] == "existing_implementation_evidence"


def test_auto_run_queue_excludes_direction_closed_by_historical_direction_state(tmp_path):
    config_path = _make_project(tmp_path)
    _prepare_next_stage_structural_baseline(config_path)
    config = load_project_config(config_path)
    for index in range(2):
        prior = config.runs_dir / f"direction-fail-{index}"
        prior.mkdir(parents=True)
        (prior / "auto_advance_decisions.json").write_text(
            json.dumps(
                {
                    "decisions": [
                        {
                            "candidate": f"failed_candidate_{index}",
                            "direction_id": "nobram_key_schedule_valid_hold_microarch",
                            "candidate_tier": "rtl_structural",
                            "decision": "abandon_candidate_or_close_direction",
                            "reason": "functional_mismatch_repair_exhausted",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    record = AESAgentController(config=config, provider=MockAesProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))
    state = json.loads((run_dir / "direction_state.json").read_text(encoding="utf-8"))

    queued = {item["name"] for item in queue["queued"]}
    excluded = {item["name"]: item["reason"] for item in queue["excluded"]}
    assert "controller_nobram_key_schedule_valid_hold_microarch" not in queued
    assert excluded["controller_nobram_key_schedule_valid_hold_microarch"] == "closed_direction_state"
    assert state["directions"]["nobram_key_schedule_valid_hold_microarch"]["closed"] is True


def test_controller_manifest_entry_infers_factor_list_for_combo_candidates():
    spec = CandidateSpec(
        name="combo",
        kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune",
        tier="rtl_structural",
        direction_id="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune",
    )

    entry = aes_agent._controller_manifest_entry("controller_combo", [spec], spec=spec)

    assert entry["factors"] == [
        "mixcolumns_byte_serial",
        "invshiftrow_comb",
        "top_key_prune",
        "sbox_word_prune",
    ]


def test_controller_manifest_entry_infers_key_extend_shadow_factor():
    spec = CandidateSpec(
        name="key_extend_input_shadow_prune",
        kind="key_extend_input_shadow_prune",
        tier="rtl_structural",
        direction_id="key_extend_input_shadow_prune",
    )

    entry = aes_agent._controller_manifest_entry("controller_key_extend_input_shadow_prune", [spec], spec=spec)

    assert entry["factors"] == ["key_extend_input_shadow_prune"]


def test_factor_coverage_marks_base_direction_covered_by_combo_descendants():
    manifest = {
        "candidates": [
            {
                "name": "controller_sbox_word_byte_shadow_prune",
                "candidate_tier": "rtl_structural",
                "direction_id": "sbox_word_byte_shadow_prune",
                "factors": ["sbox_word_prune"],
            }
        ]
    }
    ledger = {
        "records": [
            {
                "name": "controller_combo_a",
                "candidate_tier": "rtl_structural",
                "factors": ["mixcolumns_byte_serial", "sbox_word_prune"],
                "metrics": {"lut": 1100, "ff": 900, "bram": 0, "latency_cycles": 1003},
            },
            {
                "name": "controller_combo_b",
                "candidate_tier": "rtl_structural",
                "factors": ["invshiftrow_comb", "sbox_word_prune"],
                "metrics": {"lut": 1090, "ff": 910, "bram": 0, "latency_cycles": 1003},
            },
        ]
    }

    coverage = aes_agent._factor_coverage(manifest, ledger)

    factor = coverage["factors"]["sbox_word_prune"]
    assert factor["coverage_status"] == "covered_by_combo"
    assert factor["standalone_evidence"] is False
    assert factor["passing_combo_count"] == 2
    assert factor["best_evidence"]["name"] == "controller_combo_b"


def test_auto_queue_excludes_base_candidate_when_factor_is_covered_by_combo(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: sbox_word_byte_shadow_prune
      kind: sbox_word_byte_shadow_prune
      tier: rtl_structural
      direction_id: sbox_word_byte_shadow_prune
      factors:
        - sbox_word_prune
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)
    for index in range(2):
        prior = config.runs_dir / f"combo-evidence-{index}"
        prior.mkdir(parents=True)
        (prior / "implementation_ppa_summary.json").write_text(
            json.dumps(
                {
                    "ranked": [
                        {
                            "name": f"controller_combo_{index}",
                            "candidate_tier": "rtl_structural",
                            "factors": ["mixcolumns_byte_serial", "sbox_word_prune"],
                            "score": 0.8,
                            "metrics": {
                                "ppa_evidence_level": "ooc_implementation",
                                "latency_cycles": 1003,
                                "lut": 1100 - index,
                                "ff": 900,
                                "bram": 0,
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    run_dir = config.runs_dir / "current"
    run_dir.mkdir(parents=True)
    (run_dir / "candidate_manifest.json").write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "name": "controller_sbox_word_byte_shadow_prune",
                        "source": "controller",
                        "status": "generated",
                        "candidate_tier": "rtl_structural",
                        "optimization_type": "sbox_word_byte_shadow_prune",
                        "direction_id": "sbox_word_byte_shadow_prune",
                        "factors": ["sbox_word_prune"],
                        "rtl_modified": True,
                    }
                ],
                "closed_directions": [],
            }
        ),
        encoding="utf-8",
    )
    AESAgentController(config=config, provider=MockAesProvider())._build_auto_run_queue(
        run_dir,
        ["controller_sbox_word_byte_shadow_prune"],
        dry_run=True,
    )
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))
    coverage = json.loads((run_dir / "factor_coverage.json").read_text(encoding="utf-8"))
    report = (run_dir / "frontier_completion_report.md").read_text(encoding="utf-8")

    excluded = {item["name"]: item["reason"] for item in queue["excluded"]}
    assert excluded["controller_sbox_word_byte_shadow_prune"] == "factor_covered_by_combo"
    assert coverage["factors"]["sbox_word_prune"]["coverage_status"] == "covered_by_combo"
    assert "factor_covered_by_combo" in report


def test_auto_queue_reports_factor_coverage_before_outside_priority_batch(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    for index in range(2):
        prior = config.runs_dir / f"combo-evidence-{index}"
        prior.mkdir(parents=True)
        (prior / "implementation_ppa_summary.json").write_text(
            json.dumps(
                {
                    "ranked": [
                        {
                            "name": f"controller_combo_{index}",
                            "candidate_tier": "rtl_structural",
                            "factors": ["mixcolumns_byte_serial", "sbox_word_prune"],
                            "score": 0.8,
                            "metrics": {
                                "ppa_evidence_level": "ooc_implementation",
                                "latency_cycles": 1003,
                                "lut": 1100,
                                "ff": 900,
                                "bram": 0,
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
    run_dir = config.runs_dir / "current"
    run_dir.mkdir(parents=True)
    (run_dir / "candidate_manifest.json").write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "name": "controller_nobram_key_schedule_valid_hold_microarch",
                        "source": "controller",
                        "status": "generated",
                        "candidate_tier": "rtl_structural",
                        "direction_id": "nobram_key_schedule_valid_hold_microarch",
                        "factors": ["key_schedule_microarch"],
                    },
                    {
                        "name": "controller_sbox_word_byte_shadow_prune",
                        "source": "controller",
                        "status": "generated",
                        "candidate_tier": "rtl_structural",
                        "direction_id": "sbox_word_byte_shadow_prune",
                        "factors": ["sbox_word_prune"],
                    },
                ],
                "closed_directions": [],
            }
        ),
        encoding="utf-8",
    )

    AESAgentController(config=config, provider=MockAesProvider())._build_auto_run_queue(
        run_dir,
        ["controller_nobram_key_schedule_valid_hold_microarch", "controller_sbox_word_byte_shadow_prune"],
        dry_run=True,
    )
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))

    excluded = {item["name"]: item["reason"] for item in queue["excluded"]}
    assert excluded["controller_sbox_word_byte_shadow_prune"] == "factor_covered_by_combo"


def test_factor_coverage_marks_single_combo_descendant_as_needing_isolation():
    manifest = {
        "candidates": [
            {
                "name": "controller_invshiftrow_comb",
                "candidate_tier": "rtl_structural",
                "direction_id": "invshiftrow_comb",
                "factors": ["invshiftrow_comb"],
            }
        ]
    }
    ledger = {
        "records": [
            {
                "name": "controller_combo_mixcolumns_invshiftrow",
                "candidate_tier": "rtl_structural",
                "factors": ["mixcolumns_byte_serial", "invshiftrow_comb"],
                "metrics": {"lut": 1100, "ff": 900, "bram": 0, "latency_cycles": 1003},
            }
        ]
    }

    coverage = aes_agent._factor_coverage(manifest, ledger)

    assert coverage["factors"]["invshiftrow_comb"]["coverage_status"] == "needs_isolation"


def test_aes_agent_focus_candidates_generates_only_requested_controller_candidate(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 8")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: sbox_reuse
      kind: sbox_reuse
      tier: rtl_structural
      direction_id: sbox_reuse
    - name: bramdrv_top_output_keyext_serial
      kind: combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial
      tier: rtl_structural
      direction_id: combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        focus_candidates=["bramdrv_top_output_keyext_serial"],
    ).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    plan = json.loads((run_dir / "candidate_batch_plan.json").read_text(encoding="utf-8"))

    names = [item["name"] for item in manifest["candidates"]]
    assert names == ["baseline", "controller_bramdrv_top_output_keyext_serial"]
    assert plan["batches"][1]["candidates"] == ["controller_bramdrv_top_output_keyext_serial"]
    assert not (run_dir / "candidates" / "controller_sbox_reuse").exists()



def test_aes_agent_uses_fallback_spec_and_reference_when_llm_infrastructure_fails(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    class SpecReferenceFailureProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_SPEC" in content or "AES_AGENT_REFERENCE" in content:
                raise RuntimeError("Connection error.")
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=SpecReferenceFailureProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    spec_step = [step for step in passport["steps"] if step["stage"] == "write_spec"][0]
    reference_step = [step for step in passport["steps"] if step["stage"] == "generate_reference"][0]

    assert record["final_status"] == "completed"
    assert spec_step["status"] == "passed_with_fallback"
    assert spec_step["failure_class"] == "llm_failure"
    assert reference_step["status"] == "passed_with_fallback"
    assert reference_step["failure_class"] == "llm_failure"
    assert "Controller fallback AES-128 spec" in (run_dir / "spec" / "aes_spec.md").read_text(encoding="utf-8")
    assert "def aes128_reference" in (run_dir / "models" / "aes_reference.py").read_text(encoding="utf-8")


def test_aes_agent_repairs_and_reruns_candidate_when_simulation_fails(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_calls = []
    sim_attempts = {}

    def fake_sim(candidate_dir, script_path, executable):
        attempt = sim_attempts.get(candidate_dir.name, 0)
        sim_attempts[candidate_dir.name] = attempt + 1
        passed = candidate_dir.name == "baseline" or attempt > 0
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("ERROR: [VRFC 10-2063] Module <aes_state_reg> not found\n" if not passed else "PASS\n", encoding="utf-8")
        return VivadoRunResult(
            passed=passed,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=log_path,
            stdout=log_path.read_text(encoding="utf-8"),
            stderr="",
            returncode=0 if passed else 1,
        )

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.100\n", encoding="utf-8")
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado", log_path, "synth ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))

    assert synth_calls == ["baseline", "llm_low_power"]
    assert sim_attempts["llm_low_power"] == 2
    failed_sim = [step for step in passport["steps"] if step["stage"] == "candidate_sim_llm_low_power_round_0"][0]
    repair = [step for step in passport["steps"] if step["stage"] == "candidate_repair_llm_low_power_after_sim_round_0"][0]
    passed_sim = [step for step in passport["steps"] if step["stage"] == "candidate_sim_llm_low_power_round_1"][0]
    assert failed_sim["failure_class"] == "elaboration_error"
    assert failed_sim["repair_action"] == "repair_rtl"
    assert repair["status"] == "passed"
    assert "llm_outputs/repairs/llm_low_power/sim_round_0.raw.txt" in repair["outputs"]
    assert passed_sim["status"] == "passed"


def test_aes_agent_uses_local_sbox_snapshot_repair_before_llm_on_known_mismatch(tmp_path):
    config = load_project_config(_make_project(tmp_path))
    run_dir = config.runs_dir / "repair-probe"
    candidate_dir = run_dir / "candidates" / "controller_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i);
wire [127:0]  data_i_var = data_i;
// aes_agent_sbox_data_input_shadow_prune: use data_i directly instead of a 128-bit input mirror register.
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S.v").write_text("// aes_agent_sbox_case_rom\nmodule memory_S; endmodule\n", encoding="utf-8")
    (rtl_dir / "memory_S_inv.v").write_text("// aes_agent_sbox_case_rom\nmodule memory_S_inv; endmodule\n", encoding="utf-8")
    (candidate_dir / "tb").mkdir()

    sim_attempts = []

    def fake_sim(candidate_dir, script_path, executable):
        sim_attempts.append(candidate_dir.name)
        sbox_text = (candidate_dir / "rtl" / "aes_sbox.v").read_text(encoding="utf-8")
        passed = "reg [127:0] data_i_var" in sbox_text and "data_i_var <= data_i" in sbox_text
        log_path = candidate_dir / f"vivado_sim_{len(sim_attempts)}.log"
        log_path.write_text(
            "INFO: [USF-XSim-69] 'elaborate' step finished in '12' seconds\n"
            "Static elaboration completed before simulation\n"
            "AES differential mismatch decrypt=0 expected=30deb17a4ebdea593daf103e3bd310ce got=bc51710bc46c17563919bc8746ae9fe6\n"
            if not passed
            else "AES differential tests passed\n$finish called at time : 47505 ns\n",
            encoding="utf-8",
        )
        return VivadoRunResult(passed, "vivado sim", log_path, log_path.read_text(encoding="utf-8"), "", 0 if passed else 1)

    class NoRepairProvider(MockAesProvider):
        repair_calls = 0

        def complete(self, messages, *, temperature=0.0):
            if any(message.content == "AES_AGENT_REPAIR" for message in messages):
                self.repair_calls += 1
                raise RuntimeError("LLM repair should not be needed for known local repair")
            return super().complete(messages, temperature=temperature)

    provider = NoRepairProvider()
    controller = AESAgentController(config=config, provider=provider, sim_runner=fake_sim)
    passport = DesignPassport(run_dir=run_dir, flow=config.name)

    result, failure, rounds_used = controller._run_sim_with_repair("controller_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case", candidate_dir, "vivado", passport)

    repaired_text = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    repair_steps = [step for step in passport.steps if step.stage == "candidate_repair_controller_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case_after_sim_round_0"]
    assert result.passed
    assert failure is None
    assert rounds_used == 1
    assert provider.repair_calls == 0
    assert len(sim_attempts) == 2
    assert "reg [127:0] data_i_var" in repaired_text
    assert "data_i_var <= data_i" in repaired_text
    assert repair_steps[0].status == "passed"
    assert repair_steps[0].repair_action == "local_sbox_snapshot_restore"


def test_local_sbox_snapshot_repair_applies_to_aggressive_prune_without_rom_marker(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i);
wire [127:0]  data_i_var = data_i;
// aes_agent_sbox_data_input_shadow_prune: use data_i directly instead of a 128-bit input mirror register.
endmodule
""",
        encoding="utf-8",
    )

    result = aes_agent._try_local_sim_repair(
        candidate_dir,
        failure_log="AES differential mismatch decrypt=0 expected=30deb17a4ebdea593daf103e3bd310ce got=bc51710bc46c17563919bc8746ae9fe6",
        failure_class="functional_mismatch",
    )

    repaired_text = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert result.errors == []
    assert result.written == ["rtl/aes_sbox.v"]
    assert "reg [127:0] data_i_var" in repaired_text
    assert "data_i_var <= data_i" in repaired_text
    assert "aes_agent_sbox_data_input_shadow_prune" not in repaired_text


def test_candidate_record_lists_sim_repair_actions(tmp_path):
    config = load_project_config(_make_project(tmp_path))
    run_dir = config.runs_dir / "record-probe"
    candidate_name = "controller_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case"
    candidate_dir = run_dir / "candidates" / candidate_name
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i);
wire [127:0]  data_i_var = data_i;
// aes_agent_sbox_data_input_shadow_prune: use data_i directly instead of a 128-bit input mirror register.
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S.v").write_text("// aes_agent_sbox_case_rom\nmodule memory_S; endmodule\n", encoding="utf-8")
    (rtl_dir / "memory_S_inv.v").write_text("// aes_agent_sbox_case_rom\nmodule memory_S_inv; endmodule\n", encoding="utf-8")

    def fake_sim(candidate_dir, script_path, executable):
        sbox_text = (candidate_dir / "rtl" / "aes_sbox.v").read_text(encoding="utf-8")
        passed = "data_i_var <= data_i" in sbox_text
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text(
            "AES differential mismatch decrypt=0 expected=30deb17a4ebdea593daf103e3bd310ce got=bc51710bc46c17563919bc8746ae9fe6\n"
            if not passed
            else "AES differential tests passed\n$finish called at time : 47505 ns\n",
            encoding="utf-8",
        )
        return VivadoRunResult(passed, "vivado sim", log_path, log_path.read_text(encoding="utf-8"), "", 0 if passed else 1)

    controller = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    )
    passport = DesignPassport(run_dir=run_dir, flow=config.name)

    record = controller._run_candidate(candidate_name, candidate_dir, "vivado", passport)

    metrics = json.loads((candidate_dir / "metrics.json").read_text(encoding="utf-8"))
    assert record["passed"]
    assert record["sim_repair_actions"] == ["local_sbox_snapshot_restore"]
    assert record["local_repairs_applied"] == 1
    assert metrics["sim_repair_actions"] == ["local_sbox_snapshot_restore"]
    assert metrics["local_repairs_applied"] == 1


def test_aes_agent_stops_repair_after_max_sim_rounds(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        passed = candidate_dir.name == "baseline"
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("ERROR: [VRFC 10-2063] Module <aes_state_reg> not found\n" if not passed else "PASS\n", encoding="utf-8")
        return VivadoRunResult(
            passed=passed,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=log_path,
            stdout=log_path.read_text(encoding="utf-8"),
            stderr="",
            returncode=0 if passed else 1,
        )

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=lambda candidate_dir, script_path, executable: _recording_success_synth(candidate_dir, synth_calls),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    failed_rounds = [step for step in passport["steps"] if step["stage"].startswith("candidate_sim_llm_low_power_round_")]

    assert synth_calls == ["baseline"]
    assert len(failed_rounds) == 3
    assert all(step["status"] == "failed" for step in failed_rounds)
    rejected = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))["rejected"]
    assert rejected[0]["failure_class"] == "elaboration_error"


def test_aes_agent_runs_controller_candidates_when_llm_candidate_cannot_be_repaired(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        passed = candidate_dir.name != "llm_low_power"
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("ERROR: [VRFC 10-2063] Module <aes_state_reg> not found\n" if not passed else "PASS\n", encoding="utf-8")
        return VivadoRunResult(
            passed=passed,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=log_path,
            stdout=log_path.read_text(encoding="utf-8"),
            stderr="",
            returncode=0 if passed else 1,
        )

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        return _fake_success_synth(candidate_dir)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    portfolio = [step for step in passport["steps"] if step["stage"] == "controller_portfolio_after_primary_failures"][0]

    assert record["final_status"] == "completed"
    assert "llm_low_power" not in synth_calls
    assert "controller_strategy_power" in synth_calls
    assert portfolio["status"] == "passed"
    assert portfolio["metrics"]["controller_candidates"] == 1


def test_aes_agent_focus_failure_does_not_expand_full_controller_portfolio(tmp_path):
    config_path = _make_project(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 8")
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: sbox_reuse
      kind: sbox_reuse
      tier: rtl_structural
      direction_id: sbox_reuse
    - name: bramdrv_top_output_aes_sbox_word_snapshot
      kind: combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot
      tier: rtl_structural
      direction_id: combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot
"""
    config_path.write_text(text, encoding="utf-8")
    config = load_project_config(config_path)
    synth_calls = []

    def fake_sim(candidate_dir, script_path, executable):
        passed = candidate_dir.name == "baseline"
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("AES differential mismatch\n" if not passed else "PASS\n", encoding="utf-8")
        return VivadoRunResult(passed, "vivado sim", log_path, log_path.read_text(encoding="utf-8"), "", 0 if passed else 1)

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        return _fake_success_synth(candidate_dir)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
        focus_candidates=["bramdrv_top_output_aes_sbox_word_snapshot"],
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))

    assert record["final_status"] == "completed"
    assert "controller_sbox_reuse" not in synth_calls
    assert "controller_bramdrv_top_output_aes_sbox_word_snapshot" not in synth_calls
    assert not [step for step in passport["steps"] if step["stage"] == "controller_portfolio_after_primary_failures"]
    assert [item["name"] for item in manifest["candidates"]] == [
        "baseline",
        "controller_bramdrv_top_output_aes_sbox_word_snapshot",
    ]


def test_aes_agent_records_repair_llm_failure_without_crashing(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    class EmptyRepairProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_REPAIR" in content:
                raise RuntimeError("Model returned an empty response.")
            return super().complete(messages, temperature=temperature)

    def fake_sim(candidate_dir, script_path, executable):
        passed = candidate_dir.name == "baseline"
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("ERROR: [VRFC 10-2063] Module <aes_state_reg> not found\n" if not passed else "PASS\n", encoding="utf-8")
        return VivadoRunResult(passed, "vivado sim", log_path, log_path.read_text(encoding="utf-8"), "", 0 if passed else 1)

    record = AESAgentController(
        config=config,
        provider=EmptyRepairProvider(),
        sim_runner=fake_sim,
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    repair = [step for step in passport["steps"] if step["stage"] == "candidate_repair_llm_low_power_after_sim_round_0"][0]

    assert record["final_status"] == "completed"
    assert repair["status"] == "failed"
    assert repair["failure_class"] == "llm_failure"
    assert (run_dir / "llm_outputs" / "repairs" / "llm_low_power" / "sim_round_0.raw.txt").exists()


def test_aes_agent_repairs_and_reruns_candidate_when_synthesis_fails(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_attempts = {}

    def fake_synth(candidate_dir, script_path, executable):
        attempt = synth_attempts.get(candidate_dir.name, 0)
        synth_attempts[candidate_dir.name] = attempt + 1
        if candidate_dir.name != "baseline" and attempt == 0:
            log_path = candidate_dir / "vivado.log"
            log_path.write_text("ERROR: [Synth 8-439] module 'aes_top' not found\n", encoding="utf-8")
            return VivadoRunResult(False, "vivado synth", log_path, log_path.read_text(encoding="utf-8"), "", 1)
        return _fake_success_synth(candidate_dir)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))

    assert synth_attempts["llm_low_power"] == 2
    failed_synth = [step for step in passport["steps"] if step["stage"] == "candidate_synth_llm_low_power_round_0"][0]
    repair = [step for step in passport["steps"] if step["stage"] == "candidate_repair_llm_low_power_after_synth_round_0"][0]
    passed_synth = [step for step in passport["steps"] if step["stage"] == "candidate_synth_llm_low_power_round_1"][0]
    assert failed_synth["failure_class"] == "elaboration_error"
    assert failed_synth["repair_action"] == "repair_rtl"
    assert repair["status"] == "passed"
    assert "llm_outputs/repairs/llm_low_power/synth_round_0.raw.txt" in repair["outputs"]
    assert passed_synth["status"] == "passed"


def test_aes_agent_stops_synthesis_repair_after_max_rounds(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    def fake_synth(candidate_dir, script_path, executable):
        if candidate_dir.name == "baseline":
            return _fake_success_synth(candidate_dir)
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("ERROR: [Synth 8-439] module 'aes_top' not found\n", encoding="utf-8")
        return VivadoRunResult(False, "vivado synth", log_path, log_path.read_text(encoding="utf-8"), "", 1)

    record = AESAgentController(
        config=config,
        provider=MockAesProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    failed_rounds = [step for step in passport["steps"] if step["stage"].startswith("candidate_synth_llm_low_power_round_")]
    rejected = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))["rejected"]

    assert len(failed_rounds) == 3
    assert all(step["status"] == "failed" for step in failed_rounds)
    assert rejected[0]["failure_class"] == "elaboration_error"


def test_aes_agent_records_llm_candidate_errors_and_adds_controller_candidates(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_calls = []

    class BadCandidateProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"bad_top","files":[{"path":"rtl/aes_top.v","content":"module aes_top; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    def fake_sim(candidate_dir, script_path, executable):
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("PASS\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, "PASS\n", "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.100\n", encoding="utf-8")
        log_path = candidate_dir / "vivado.log"
        log_path.write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", log_path, "synth ok\n", "", 0)

    record = AESAgentController(
        config=config,
        provider=BadCandidateProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    propose = [step for step in passport["steps"] if step["stage"] == "propose_candidates"][0]

    assert (run_dir / "llm_outputs" / "candidate_proposals.raw.txt").exists()
    assert propose["status"] == "passed_with_controller_fallback"
    assert propose["failure_class"] == "artifact_validation"
    assert "controller_strategy_power" in synth_calls


def test_aes_agent_rejects_marker_only_candidate_and_uses_controller_fallback(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    class MarkerOnlyProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=MarkerOnlyProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    propose = [step for step in passport["steps"] if step["stage"] == "propose_candidates"][0]

    assert propose["status"] == "passed_with_controller_fallback"
    assert propose["failure_class"] == "artifact_validation"
    assert "candidates/controller_strategy_power" in propose["outputs"]


def test_aes_agent_generates_controller_candidates_when_llm_candidates_are_invalid(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    sim_calls = []
    synth_calls = []

    class MarkerOnlyProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    def fake_sim(candidate_dir, script_path, executable):
        sim_calls.append(candidate_dir.name)
        log_path = candidate_dir / "vivado_sim.log"
        log_path.write_text("PASS\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado sim", log_path, "PASS\n", "", 0)

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        return _fake_success_synth(candidate_dir)

    record = AESAgentController(
        config=config,
        provider=MarkerOnlyProvider(),
        sim_runner=fake_sim,
        synth_runner=fake_synth,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    propose = [step for step in passport["steps"] if step["stage"] == "propose_candidates"][0]

    assert "controller_fallback_baseline" not in synth_calls
    assert "controller_strategy_power" in synth_calls
    assert "controller_strategy_area" in synth_calls
    assert (run_dir / "candidates" / "controller_strategy_power" / "constraints" / "aes_top.xdc").exists()
    assert "synth_design -top $top_module -part $part_name -directive" in (
        run_dir / "candidates" / "controller_strategy_power" / "scripts" / "run_vivado.tcl"
    ).read_text(encoding="utf-8")
    assert propose["status"] == "passed_with_controller_fallback"
    assert propose["metrics"]["controller_candidates"] == 2
    assert "candidates/controller_strategy_power" in propose["outputs"]
    assert sim_calls == synth_calls


def test_aes_agent_writes_candidate_specific_implementation_directives(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace("max_candidates: 3", "max_candidates: 2")
    config_text += """
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: array_lutrom_power_route
      kind: strategy
      strategy: AreaOptimized_high
      synth_directive: AreaOptimized_high
      place_directive: ExtraNetDelay_high
      route_directive: PowerOpt
"""
    config_path.write_text(config_text, encoding="utf-8")
    config = load_project_config(config_path)

    class MarkerOnlyProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=MarkerOnlyProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])

    impl_tcl = (
        run_dir
        / "candidates"
        / "controller_array_lutrom_power_route"
        / "scripts"
        / "run_implementation.tcl"
    ).read_text(encoding="utf-8")
    assert "synth_design -top $top_module -part $part_name -mode out_of_context -directive AreaOptimized_high" in impl_tcl
    assert "place_design -directive ExtraNetDelay_high" in impl_tcl
    assert "route_design -directive PowerOpt" in impl_tcl


def test_aes_agent_does_not_leave_unmaterialized_controller_candidate_dirs(tmp_path):
    config_path = _make_project(tmp_path)
    config_path.write_text(config_path.read_text(encoding="utf-8").replace("max_candidates: 3", "max_candidates: 6"), encoding="utf-8")
    config = load_project_config(config_path)

    class MarkerOnlyProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=MarkerOnlyProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])

    assert not (run_dir / "candidates" / "controller_clock_10ns").exists()
    assert not (run_dir / "candidates" / "marker_only").exists()


def test_aes_agent_generates_structural_clock_gate_wrapper_candidate(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace("max_candidates: 3", "max_candidates: 4")
    config_text += """
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: clock_gate_wrapper
      kind: clock_gate_wrapper
"""
    config_path.write_text(config_text, encoding="utf-8")
    baseline = config_path.parent / "rtl" / "baseline"
    (baseline / "memory_S.v").write_text('module memory_S; (* ramstyle = "M9K" *) reg [7:0] int_mem_i [255:0]; endmodule\n', encoding="utf-8")
    (baseline / "memory_S_inv.v").write_text('module memory_S_inv; (* ramstyle = "M9K" *) reg [7:0] int_mem_o [255:0]; endmodule\n', encoding="utf-8")
    (baseline / "mixcolum.v").write_text("module mixcolum; endmodule\n", encoding="utf-8")
    (baseline / "key_memory.v").write_text("module key_memory; key_extend u_key_extend(); endmodule\n", encoding="utf-8")
    config = load_project_config(config_path)
    baseline_top = (config.baseline_rtl_dir / "aes_top.v").read_text(encoding="utf-8")

    class MarkerOnlyProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(config=config, provider=MarkerOnlyProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    candidate_top = run_dir / "candidates" / "controller_clock_gate_wrapper" / "rtl" / "aes_top.v"
    text = candidate_top.read_text(encoding="utf-8")

    assert "module aes_top_core" in text
    assert "module aes_top(" in text
    assert "wire core_clk" in text
    assert "aes_top_core u_core" in text
    assert (config.baseline_rtl_dir / "aes_top.v").read_text(encoding="utf-8") == baseline_top


def test_aes_agent_generates_area_structural_controller_candidates(tmp_path):
    config_path = _make_project(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    config_text = config_text.replace("max_candidates: 3", "max_candidates: 6")
    config_text += """
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: sbox_sync_bram
      kind: sbox_sync_bram
    - name: mixcolumns_byte_serial
      kind: mixcolumns_byte_serial
    - name: key_schedule_area_mode
      kind: key_schedule_area_mode
"""
    config_path.write_text(config_text, encoding="utf-8")
    baseline = config_path.parent / "rtl" / "baseline"
    (baseline / "memory_S.v").write_text('module memory_S; (* ramstyle = "M9K" *) reg [7:0] int_mem_i [255:0]; endmodule\n', encoding="utf-8")
    (baseline / "memory_S_inv.v").write_text('module memory_S_inv; (* ramstyle = "M9K" *) reg [7:0] int_mem_o [255:0]; endmodule\n', encoding="utf-8")
    (baseline / "mixcolum.v").write_text("module  mixcolum(); endmodule\n", encoding="utf-8")
    (baseline / "key_memory.v").write_text("module key_memory; key_extend u_key_extend(); endmodule\n", encoding="utf-8")
    config = load_project_config(config_path)

    class MarkerOnlyProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(config=config, provider=MarkerOnlyProvider()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    names = {item["name"] for item in manifest["candidates"]}

    assert "controller_sbox_sync_bram" in names
    assert "controller_mixcolumns_byte_serial" in names
    assert "controller_key_schedule_area_mode" in names
    sbox_text = (run_dir / "candidates" / "controller_sbox_sync_bram" / "rtl" / "memory_S.v").read_text(encoding="utf-8")
    assert "rom_style = \"block\"" in sbox_text


def test_sbox_case_rom_rewrites_reset_initialized_table(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "memory_S.v").write_text(
        """
module memory_S(
    input clk,
    input rst_n,
    input [7:0] addr,
    output reg [7:0] mem_out
);
(* ramstyle = "M9K" *) reg [7:0] int_mem_i [255:0];
always@(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    int_mem_i [8'h00] <= 8'h63;
    int_mem_i [8'h01] <= 8'h7c;
  end else begin
    mem_out <= int_mem_i[addr];
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_sbox_case_rom(candidate_dir)

    text = (rtl_dir / "memory_S.v").read_text(encoding="utf-8")
    assert "int_mem_i" not in text
    assert "case (addr)" in text
    assert "8'h00: mem_out <= 8'h63;" in text
    assert "8'h01: mem_out <= 8'h7c;" in text
    assert "output reg [7:0] mem_out" in text


def test_sbox_mode_mux_rom_replaces_dual_forward_inverse_roms(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "memory_S.v").write_text(
        "module memory_S(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h63; int_mem_i[8'h01] <= 8'h7c; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S_inv.v").write_text(
        "module memory_S_inv(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h52; int_mem_i[8'h01] <= 8'h09; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        """
module sbox_word(input clk, input rst_n, input start_i, input decrypt_i, input [31:0] data_i, output reg [31:0] data_o, output reg ready_o);
reg [2:0] state;
reg [7:0] byte_0;
reg [7:0] addr_s;
reg [7:0] addr_sinv;
wire [7:0] mem_out_s;
wire [7:0] mem_out_sinv;
memory_S_inv   u_Sinv(.clk(clk),.rst_n(rst_n), .addr(addr_sinv) , .mem_out(mem_out_sinv));
memory_S   u_S(.clk(clk),.rst_n(rst_n), .addr(addr_s) , .mem_out(mem_out_s));
always @(*) begin
  case (state)
  1: begin
    if(decrypt_i) begin addr_sinv=byte_0; addr_s=0; end
    else begin addr_s=byte_0; addr_sinv=0; end
  end
  default: begin addr_s=0; addr_sinv=0; end
  endcase
end
always @(*) begin
  case (state)
  2: begin
    if(decrypt_i) begin data_o[7:0]=mem_out_sinv; end
    else begin data_o[7:0]=mem_out_s; end
  end
  default: data_o = data_o;
  endcase
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_sbox_mode_mux_rom_probe(candidate_dir)

    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
    assert "memory_S_mode u_Smode" in sbox_word
    assert "memory_S_inv   u_Sinv" not in sbox_word
    assert "memory_S   u_S" not in sbox_word
    assert "mem_out_sbox" in sbox_word
    assert "mem_out_sboxbox" not in sbox_word
    assert "aes_agent_sbox_mode_mux_rom" in sbox_word
    assert "module memory_S_mode" in mode_rom
    assert "9'h000: mem_out <= 8'h63;" in mode_rom
    assert "9'h100: mem_out <= 8'h52;" in mode_rom


def test_combo_area_candidate_applies_multiple_structural_transforms(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        "module aes_top; aes_sbox u_aes_sbox(); invshiftrow u_invshiftrow(); endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S.v").write_text(
        """
module memory_S(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out);
reg [7:0] int_mem_i [255:0];
always@(posedge clk or negedge rst_n) begin
 if(!rst_n) begin
  int_mem_i [8'h00] <= 8'h63;
  int_mem_i [8'h01] <= 8'h7c;
 end else mem_out <= int_mem_i[addr];
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_path_sbox_case", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "keep_hierarchy" in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S.v").read_text(encoding="utf-8")


def test_invshiftrow_comb_removes_input_shadow_registers(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")

    assert aes_agent._apply_invshiftrow_comb(candidate_dir)

    text = (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_comb" in text
    assert "reg [31:0] a;" not in text
    assert "ready_r0 <= start_i;" in text
    assert "else if (start_i)" in text


def test_invshiftrow_direct_perm_simplifies_mux_shape_without_protocol_change(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")

    assert aes_agent._apply_invshiftrow_comb(candidate_dir)
    assert aes_agent._apply_invshiftrow_direct_perm(candidate_dir)

    text = (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_direct_perm" in text
    assert "function [127:0] _aes_agent_invshiftrow_encrypt" in text
    assert "function [127:0] _aes_agent_invshiftrow_decrypt" in text
    assert "wire [31:0] a_r" not in text
    assert "wire [31:0] b_r" not in text
    assert "output reg [127:0] data_o" in text
    assert "data_o <= decrypt_i ? _aes_agent_invshiftrow_decrypt(data_i) : _aes_agent_invshiftrow_encrypt(data_i);" in text
    assert "else if (start_i)" in text
    assert "ready_r0 <= start_i;" in text
    assert "ready_r1 <= ready_r0;" in text
    assert "ready_o <= ready_r1;" in text


def test_top_invshiftrow_input_prune_replaces_shadow_register_with_mux(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n)  begin
  if(!rst_n)  begin
        invshiftrow_en   <= 0;
        invshiftrow_data <= 0;
  end
  else if( ~decrypt_i )begin
        invshiftrow_en   <= sbox_ready ;
        invshiftrow_data <= sbox_dout ;
  end
  else if(decrypt_i) begin
      if(state==FIRST ) begin
        invshiftrow_en   <= addround_ready  ;
        invshiftrow_data <= addround_dout  ;
      end
      else if(state==MIDDLE ||state==FINALLY) begin
        invshiftrow_en   <= mixcolum_ready  ;
        invshiftrow_data <= mixcolum_dout  ;
      end
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_top_invshiftrow_input_prune(candidate_dir, top_module="aes_top")

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in text
    assert "reg   [127:0]   invshiftrow_data" not in text
    assert "wire   [127:0]   invshiftrow_data" in text
    assert "assign invshiftrow_data =" in text
    assert "invshiftrow_data <=" not in text
    assert "invshiftrow_en   <= sbox_ready ;" in text
    assert "invshiftrow_en   <= addround_ready  ;" in text
    assert "invshiftrow_en   <= mixcolum_ready  ;" in text


def test_top_state_binary_reencodes_onehot_main_fsm_without_renaming_states(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
    localparam  IDLE   =4'b0001,
                FIRST  =4'b0010,
                MIDDLE =4'b0100,
                FINALLY=4'b1000;
    reg  [3:0]  state;
    reg  [3:0]  state_next;
    wire idle_first;
    wire first_middle;
    wire middle_finally;
    wire finally_idle;
    always@(*) begin
      case (state)
      IDLE: state_next = idle_first ? FIRST : IDLE;
      FIRST: state_next = first_middle ? MIDDLE : FIRST;
      MIDDLE: state_next = middle_finally ? FINALLY : MIDDLE;
      FINALLY: state_next = finally_idle ? IDLE : FINALLY;
      default: state_next = IDLE;
      endcase
    end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_top_state_binary(candidate_dir, top_module="aes_top")

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_state_binary" in text
    assert "IDLE   =2'd0" in text
    assert "FIRST  =2'd1" in text
    assert "MIDDLE =2'd2" in text
    assert "FINALLY=2'd3" in text
    assert '(* fsm_encoding = "sequential" *) reg  [1:0]  state;' in text
    assert "reg  [1:0]  state_next;" in text
    assert "reg  [3:0]  state;" not in text
    assert "IDLE: state_next = idle_first ? FIRST : IDLE;" in text


def test_aes_sbox_state_binary_reencodes_onehot_subbytes_fsm_without_changing_flow(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox;
reg [4:0]     state;
reg [4:0]     next_state;
localparam    STATE0=5'b0000_1 ,
              STATE1=5'b0001_0 ,
              STATE2=5'b0010_0 ,
              STATE3=5'b0100_0 ,
              STATE4=5'b1000_0 ;
wire s0_s1;
wire s1_s2;
wire s2_s3;
wire s3_s4;
wire s4_s0;
always @(*) begin
  case(state)
  STATE0: next_state = s0_s1 ? STATE1 : STATE0;
  STATE1: next_state = s1_s2 ? STATE2 : STATE1;
  STATE2: next_state = s2_s3 ? STATE3 : STATE2;
  STATE3: next_state = s3_s4 ? STATE4 : STATE3;
  STATE4: next_state = s4_s0 ? STATE0 : STATE4;
  default: next_state = STATE0;
  endcase
end
assign s4_s0= state==STATE4 && done;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_aes_sbox_state_binary(candidate_dir)

    text = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_aes_sbox_state_binary" in text
    assert "STATE0=3'd0" in text
    assert "STATE4=3'd4" in text
    assert '(* fsm_encoding = "sequential" *) reg [2:0]     state;' in text
    assert "reg [2:0]     next_state;" in text
    assert "reg [4:0]     state;" not in text
    assert "STATE4: next_state = s4_s0 ? STATE0 : STATE4;" in text
    assert "assign s4_s0= state==STATE4 && done;" in text


def test_top_state_binary_aes_sbox_state_binary_combo_applies_both_fsm_transforms(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
    localparam  IDLE   =4'b0001,
                FIRST  =4'b0010,
                MIDDLE =4'b0100,
                FINALLY=4'b1000;
    reg  [3:0]  state;
    reg  [3:0]  state_next;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox;
reg [4:0]     state;
reg [4:0]     next_state;
localparam    STATE0=5'b0000_1 ,
              STATE1=5'b0001_0 ,
              STATE2=5'b0010_0 ,
              STATE3=5'b0100_0 ,
              STATE4=5'b1000_0 ;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_aes_sbox_state_binary",
        top_module="aes_top",
    )

    top_text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    sbox_text = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_top_state_binary" in top_text
    assert "aes_agent_aes_sbox_state_binary" in sbox_text


def test_top_state_binary_rcon_comb_combo_applies_both_control_transforms(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
    localparam  IDLE   =4'b0001,
                FIRST  =4'b0010,
                MIDDLE =4'b0100,
                FINALLY=4'b1000;
    reg  [3:0]  state;
    reg  [3:0]  state_next;
    reg    [3:0]    rcon        ;
    reg decrypt_i;
    reg [3:0] cnt;
    wire idle_first;
    wire first_middle;
    wire middle_finally;
    wire finally_idle;
    //rcon
    always @(posedge clk or negedge rst_n) begin
      if(!rst_n) begin
        rcon <= 4'd0;
      end
      else begin
        rcon <= cnt;
      end
    end
    //key_en
    always@(*) begin
      case (state)
      IDLE: state_next = idle_first ? FIRST : IDLE;
      FIRST: state_next = first_middle ? MIDDLE : FIRST;
      MIDDLE: state_next = middle_finally ? FINALLY : MIDDLE;
      FINALLY: state_next = finally_idle ? IDLE : FINALLY;
      default: state_next = IDLE;
      endcase
    end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary_rcon_comb",
        top_module="aes_top",
    )

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_state_binary" in text
    assert "aes_agent_top_rcon_comb" in text
    assert '(* fsm_encoding = "sequential" *) reg  [1:0]  state;' in text
    assert "wire [3:0] rcon = _aes_agent_rcon_value(decrypt_i, state, cnt);" in text
    assert "rcon <=" not in text


def test_top_event_flags_comb_replaces_first_and_finally_event_registers(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
    reg [1:0] state;
    localparam FIRST=2'd1, FINALLY=2'd3;
    reg             first_round;
    reg             finally_end;
    wire addround_ready;
    always@(posedge clk  or negedge rst_n) begin
        if(!rst_n) begin
            first_round <= 0;
        end
        else if(state==FIRST) begin
            first_round <= addround_ready ;
        end
        else begin
           first_round <= 0;
        end
    end
    // first_round comment without a blank separator
    always@(posedge clk  or negedge rst_n) begin
        if(!rst_n) begin
            finally_end <= 0;
        end
        else if(state==FINALLY) begin
            finally_end <=  addround_ready ;
        end
        else begin
            finally_end <= 0;
        end
    end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_top_event_flags_comb(candidate_dir, top_module="aes_top")

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_event_flags_comb" in text
    assert "wire            first_round;" in text
    assert "wire            finally_end;" in text
    assert "assign first_round = (state==FIRST) && addround_ready;" in text
    assert "assign finally_end = (state==FINALLY) && addround_ready;" in text
    assert "aes_agent_top_finally_end_comb" in text
    assert "\nassign finally_end = (state==FINALLY) && addround_ready;" in text
    assert "first_round <=" not in text
    assert "finally_end <=" not in text


def test_top_first_round_comb_only_replaces_first_event_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
    reg [1:0] state;
    localparam FIRST=2'd1, FINALLY=2'd3;
    reg             first_round;
    reg             finally_end;
    wire addround_ready;
    always@(posedge clk  or negedge rst_n) begin
        if(!rst_n) begin first_round <= 0; end
        else if(state==FIRST) begin first_round <= addround_ready ; end
        else begin first_round <= 0; end
    end
    always@(posedge clk  or negedge rst_n) begin
        if(!rst_n) begin finally_end <= 0; end
        else if(state==FINALLY) begin finally_end <=  addround_ready ; end
        else begin finally_end <= 0; end
    end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_top_first_round_comb(candidate_dir, top_module="aes_top")

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_first_round_comb" in text
    assert "wire            first_round;" in text
    assert "reg             finally_end;" in text
    assert "assign first_round = (state==FIRST) && addround_ready;" in text
    assert "first_round <=" not in text
    assert "finally_end <=" in text


def test_top_finally_end_comb_only_replaces_finally_event_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
    reg [1:0] state;
    localparam FIRST=2'd1, FINALLY=2'd3;
    reg             first_round;
    reg             finally_end;
    wire addround_ready;
    always@(posedge clk  or negedge rst_n) begin
        if(!rst_n) begin first_round <= 0; end
        else if(state==FIRST) begin first_round <= addround_ready ; end
        else begin first_round <= 0; end
    end
    // first_round comment without a blank separator
    always@(posedge clk  or negedge rst_n) begin
        if(!rst_n) begin finally_end <= 0; end
        else if(state==FINALLY) begin finally_end <=  addround_ready ; end
        else begin finally_end <= 0; end
    end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_top_finally_end_comb(candidate_dir, top_module="aes_top")

    text = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_finally_end_comb" in text
    assert "reg             first_round;" in text
    assert "wire            finally_end;" in text
    assert "assign finally_end = (state==FINALLY) && addround_ready;" in text
    assert "first_round <=" in text
    assert "finally_end <=" not in text
    assert "aes_agent_top_finally_end_comb" in text
    assert "\nassign finally_end = (state==FINALLY) && addround_ready;" in text


def test_combo_mixcolumns_invshiftrow_top_prune_applies_three_transforms(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
aes_sbox u_aes_sbox();
invshiftrow u_invshiftrow();
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
        invshiftrow_en   <= 0;
        invshiftrow_data <= 0;
  end
  else if( ~decrypt_i )begin
        invshiftrow_en   <= sbox_ready ;
        invshiftrow_data <= sbox_dout ;
  end
  else if(decrypt_i) begin
      if(state==FIRST ) begin
        invshiftrow_en   <= addround_ready  ;
        invshiftrow_data <= addround_dout  ;
      end
      else if(state==MIDDLE ||state==FINALLY) begin
        invshiftrow_en   <= mixcolum_ready  ;
        invshiftrow_data <= mixcolum_dout  ;
      end
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_prune", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_comb" in (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")


def test_key_extend_input_shadow_prune_replaces_w_registers_with_key_slices(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input [127:0] key_in);
reg [31:0]  w0;
reg [31:0]  w1;
reg [31:0]  w2;
reg [31:0]  w3;
always @(posedge clk or negedge rst_n)  begin
  if(!rst_n)  begin
    w0 <= 0;
    w1 <= 0;
    w2 <= 0;
    w3 <= 0;
  end
  else begin
    w3 <= key_in[31:0];
    w2 <= key_in[63:32];
    w1 <= key_in[95:64];
    w0 <= key_in[127:96];
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_extend_input_shadow_prune(candidate_dir)

    text = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in text
    assert "reg [31:0]  w0" not in text
    assert "wire [31:0]  w0 = key_in[127:96];" in text
    assert "wire [31:0]  w3 = key_in[31:0];" in text
    assert "w0 <=" not in text
    assert "w3 <=" not in text


def test_combo_mixcolumns_invshiftrow_top_key_prune_applies_key_transform(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
        invshiftrow_en   <= 0;
        invshiftrow_data <= 0;
  end
  else if( ~decrypt_i )begin
        invshiftrow_en   <= sbox_ready ;
        invshiftrow_data <= sbox_dout ;
  end
  else if(decrypt_i) begin
      if(state==FIRST ) begin
        invshiftrow_en   <= addround_ready  ;
        invshiftrow_data <= addround_dout  ;
      end
      else if(state==MIDDLE ||state==FINALLY) begin
        invshiftrow_en   <= mixcolum_ready  ;
        invshiftrow_data <= mixcolum_dout  ;
      end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input [127:0] key_in);
reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3;
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end
 else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_prune", top_module="aes_top")

    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_comb" in (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")


def test_sbox_data_input_shadow_prune_replaces_data_register_with_wire(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i);
reg  [127:0]  data_i_var;
reg [31:0]    sbox_word;
always @(posedge clk or negedge rst_n)  begin
  if(!rst_n)  begin
    data_i_var <= 0;
  end
  else  if(start_i) begin
    data_i_var <= data_i;
  end
end
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) sbox_word <= 0;
 else sbox_word <= data_i_var[127:96];
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_sbox_data_input_shadow_prune(candidate_dir)

    text = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" in text
    assert "reg  [127:0]  data_i_var" not in text
    assert "wire [127:0]  data_i_var = data_i;" in text
    assert "data_i_var <=" not in text
    assert "sbox_word <= data_i_var[127:96];" in text


def test_combo_mixcolumns_invshiftrow_top_key_sbox_prune_applies_sbox_transform(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
        invshiftrow_en   <= 0;
        invshiftrow_data <= 0;
  end
  else if( ~decrypt_i )begin
        invshiftrow_en   <= sbox_ready ;
        invshiftrow_data <= sbox_dout ;
  end
  else if(decrypt_i) begin
      if(state==FIRST ) begin
        invshiftrow_en   <= addround_ready  ;
        invshiftrow_data <= addround_dout  ;
      end
      else if(state==MIDDLE ||state==FINALLY) begin
        invshiftrow_en   <= mixcolum_ready  ;
        invshiftrow_data <= mixcolum_dout  ;
      end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input [127:0] key_in);
reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3;
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end
 else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i);
reg [127:0] data_i_var;
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) begin data_i_var <= 0; end
 else if(start_i) begin data_i_var <= data_i; end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sbox_prune", top_module="aes_top")

    assert "aes_agent_sbox_data_input_shadow_prune" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")


def test_sbox_word_byte_shadow_prune_replaces_byte_registers_with_wires(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "sbox_word.v").write_text(
        """
module sbox_word(input clk, input rst_n, input [31:0] data_i);
reg [7:0] byte_0;
reg [7:0] byte_1;
reg [7:0] byte_2;
reg [7:0] byte_3;
always@(posedge clk  or negedge rst_n) begin
    if(!rst_n) begin
        byte_0 <= 0;
        byte_1 <= 0;
        byte_2 <= 0;
        byte_3 <= 0;
    end
    else begin
        byte_0 <= data_i[7:0];
        byte_1 <= data_i[15:8];
        byte_2 <= data_i[23:16];
        byte_3 <= data_i[31:24];
    end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_sbox_word_byte_shadow_prune(candidate_dir)

    text = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in text
    assert "reg [7:0] byte_0" not in text
    assert "wire [7:0] byte_0 = data_i[7:0];" in text
    assert "wire [7:0] byte_3 = data_i[31:24];" in text
    assert "byte_0 <=" not in text
    assert "byte_3 <=" not in text


def test_combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_applies_word_transform(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
        invshiftrow_en   <= 0;
        invshiftrow_data <= 0;
  end
  else if( ~decrypt_i )begin
        invshiftrow_en   <= sbox_ready ;
        invshiftrow_data <= sbox_dout ;
  end
  else if(decrypt_i) begin
      if(state==FIRST ) begin
        invshiftrow_en   <= addround_ready  ;
        invshiftrow_data <= addround_dout  ;
      end
      else if(state==MIDDLE ||state==FINALLY) begin
        invshiftrow_en   <= mixcolum_ready  ;
        invshiftrow_data <= mixcolum_dout  ;
      end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input [127:0] key_in);
reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3;
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end
 else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i);
reg [127:0] data_i_var;
always @(posedge clk or negedge rst_n) begin
 if(!rst_n) begin data_i_var <= 0; end
 else if(start_i) begin data_i_var <= data_i; end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        """
module sbox_word(input clk, input rst_n, input [31:0] data_i);
reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3;
always@(posedge clk or negedge rst_n) begin
 if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end
 else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune", top_module="aes_top")

    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")


def test_mixcolumns_byte_serial_real_rewrites_parallel_mbyte_logic(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text(
        """
module  mixcolum(input clk, input rst_n, input start_i, input decrypt_i, input [127:0] data_i, output reg [127:0] data_o, output reg ready_o);
wire [7:0] b0;
wire [7:0] b1;
wire [7:0] b2;
wire [7:0] b3;
assign b0 = mbyte(a,b,c,d);
assign b1 = mbyte(b,c,d,a);
assign b2 = mbyte(c,d,a,b);
assign b3 = mbyte(d,a,b,c);
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_mixcolumns_byte_serial_real(candidate_dir)

    text = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_mixcolumns_byte_serial_real" in text
    assert "reg [3:0] cnt" in text
    assert "serial_byte" in text
    assert "assign b0" not in text
    assert "cnt == 4'd15" in text


def test_mixcolumns_byte_serial_real_delays_ready_until_registered_output_is_stable(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text(
        "module mixcolum(input clk, input rst_n, input start_i, input decrypt_i, input [127:0] data_i, output reg [127:0] data_o, output reg ready_o); assign b0 = mbyte(a,b,c,d); endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_mixcolumns_byte_serial_real(candidate_dir)

    text = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "reg done_pending;" in text
    assert "ready_o <= done_pending;" in text
    assert "done_pending <= 1'b1;" in text
    assert "ready_o <= 1'b1;" not in text


def test_mixcolumns_byte_serial_real_snapshots_transaction_inputs(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text(
        "module mixcolum(input clk, input rst_n, input start_i, input decrypt_i, input [127:0] data_i, output reg [127:0] data_o, output reg ready_o); assign b0 = mbyte(a,b,c,d); endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_mixcolumns_byte_serial_real(candidate_dir)

    text = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "reg [127:0] data_hold;" in text
    assert "reg decrypt_hold;" in text
    assert "data_hold <= data_i;" in text
    assert "decrypt_hold <= decrypt_i;" in text
    assert "if (decrypt_hold)" in text
    assert "a = data_hold[127:120];" in text


def test_combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune_uses_real_serial_mixcolumns(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        "module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i); reg [127:0] data_i_var; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin data_i_var <= 0; end else if(start_i) begin data_i_var <= data_i; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        "module sbox_word(input clk, input rst_n, input [31:0] data_i); reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3; always@(posedge clk or negedge rst_n) begin if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_serial_invshiftrow_top_key_sbox_word_prune", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial_real" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")


def test_combo_mixcolumns_serial_key_sbox_word_prune_avoids_latency_sensitive_invshiftrow_top_prunes(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        "module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i); reg [127:0] data_i_var; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin data_i_var <= 0; end else if(start_i) begin data_i_var <= data_i; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        "module sbox_word(input clk, input rst_n, input [31:0] data_i); reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3; always@(posedge clk or negedge rst_n) begin if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_serial_key_sbox_word_prune", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial_real" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_comb" not in (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" not in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")


def test_combo_mixcolumns_serial_key_sboxword_prune_keeps_aes_sbox_transaction_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        "module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i); reg [127:0] data_i_var; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin data_i_var <= 0; end else if(start_i) begin data_i_var <= data_i; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        "module sbox_word(input clk, input rst_n, input [31:0] data_i); reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3; always@(posedge clk or negedge rst_n) begin if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_serial_key_sboxword_prune", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial_real" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" not in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "data_i_var" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")


def test_combo_mixcolumns_serial_nosnapshot_key_sboxword_prune_uses_ready_only_serial_mixcolumns(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        "module sbox_word(input clk, input rst_n, input [31:0] data_i); reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3; always@(posedge clk or negedge rst_n) begin if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_serial_nosnapshot_key_sboxword_prune", top_module="aes_top")

    mixcolum_text = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_mixcolumns_byte_serial_real_nosnapshot" in mixcolum_text
    assert "reg done_pending;" in mixcolum_text
    assert "data_hold" not in mixcolum_text
    assert "decrypt_hold" not in mixcolum_text
    assert "a = data_i[127:120];" in mixcolum_text
    assert "if (decrypt_i)" in mixcolum_text
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")


def test_combo_current_best_plus_sbox_case_applies_prunes_and_case_rom(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        "module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i); reg [127:0] data_i_var; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin data_i_var <= 0; end else if(start_i) begin data_i_var <= data_i; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        "module sbox_word(input clk, input rst_n, input [31:0] data_i); reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3; always@(posedge clk or negedge rst_n) begin if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S.v").write_text(
        "module memory_S(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h63; int_mem_i[8'h01] <= 8'h7c; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S_inv.v").write_text(
        "module memory_S_inv(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h52; int_mem_i[8'h01] <= 8'h09; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_case", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_comb" in (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S_inv.v").read_text(encoding="utf-8")


def test_combo_current_best_plus_sbox_case_snapshot_repair_keeps_aes_sbox_data_i_var(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        "module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i); reg [127:0] data_i_var; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin data_i_var <= 0; end else if(start_i) begin data_i_var <= data_i; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        "module sbox_word(input clk, input rst_n, input [31:0] data_i); reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3; always@(posedge clk or negedge rst_n) begin if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S.v").write_text(
        "module memory_S(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h63; int_mem_i[8'h01] <= 8'h7c; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S_inv.v").write_text(
        "module memory_S_inv(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h52; int_mem_i[8'h01] <= 8'h09; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_case", top_module="aes_top")

    assert "aes_agent_mixcolumns_byte_serial" in (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_comb" in (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" not in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "data_i_var" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S_inv.v").read_text(encoding="utf-8")


def test_combo_current_best_plus_sbox_mode_preserves_aes_sbox_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode", top_module="aes_top")

    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "memory_S_mode u_Smode" in sbox_word
    assert "mem_out_sboxbox" not in sbox_word
    assert "aes_agent_sbox_mode_mux_rom" in sbox_word
    assert "aes_agent_sbox_word_byte_shadow_prune" in sbox_word
    assert (rtl_dir / "memory_S_mode.v").exists()
    assert "aes_agent_sbox_data_input_shadow_prune" not in aes_sbox
    assert "data_i_var <= data_i" in aes_sbox


def test_combo_current_best_plus_sbox_mode_aggressive_prunes_aes_sbox_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_sbox_mode", top_module="aes_top")

    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "memory_S_mode u_Smode" in sbox_word
    assert "aes_agent_sbox_mode_mux_rom" in sbox_word
    assert "aes_agent_sbox_word_byte_shadow_prune" in sbox_word
    assert "aes_agent_sbox_data_input_shadow_prune" in aes_sbox
    assert "wire [127:0]  data_i_var = data_i;" in aes_sbox


def test_combo_current_best_plus_sbox_mode_and_keycase_preserves_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case", top_module="aes_top")

    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    memory_s = (rtl_dir / "memory_S.v").read_text(encoding="utf-8")
    mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
    assert "memory_S_mode u_Smode" in sbox_word
    assert "aes_agent_sbox_mode_mux_rom" in sbox_word
    assert "aes_agent_sbox_case_rom" in memory_s
    assert "case (addr)" in memory_s
    assert "module memory_S_mode" in mode_rom
    assert "aes_agent_sbox_data_input_shadow_prune" not in aes_sbox
    assert "data_i_var <= data_i" in aes_sbox


def test_combo_current_best_plus_sbox_mode_keycase_sync_reset_rewrites_bram_address_path(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_sync_reset", top_module="aes_top")

    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_bram_sync_reset" in aes_sbox
    assert "aes_agent_sbox_bram_sync_reset" in sbox_word
    assert "posedge clk or negedge rst_n" not in aes_sbox
    assert "posedge clk or negedge rst_n" not in sbox_word
    assert "memory_S_mode u_Smode" in sbox_word
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S.v").read_text(encoding="utf-8")


def test_combo_current_best_plus_sbox_mode_keycase_bram_driver_sync_reset_rewrites_upstream_drivers(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        "module key_memory(input clk, input rst_n, input [127:0] key_in); reg [127:0] key_extend_data; always @(posedge clk or negedge rst_n) begin if(!rst_n) key_extend_data <= 0; else key_extend_data <= key_in; end endmodule\n",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset", top_module="aes_top")

    for filename in ("aes_top.v", "key_memory.v", "key_extend.v", "aes_sbox.v", "sbox_word.v", "memory_S.v", "memory_S_inv.v", "memory_S_mode.v"):
        text = (rtl_dir / filename).read_text(encoding="utf-8")
        assert "posedge clk or negedge rst_n" not in text
        assert "posedge clk  or negedge rst_n" not in text
        assert "aes_agent_bram_driver_sync_reset" in text
    assert "memory_S_mode u_Smode" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S.v").read_text(encoding="utf-8")


def test_combo_bram_driver_sync_reset_keyout_prune_removes_key_extend_output_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        "module key_memory(input clk, input rst_n, input [127:0] key_in); wire [127:0] key_extend_in; key_extend u_key_extend(.clk(clk), .rst_n(rst_n), .key_in(key_in), .key_out(key_extend_in)); endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input [127:0] key_in,
    output reg ready_o,
    output reg[127:0] key_out
);
wire [31:0]  w0 = key_in[127:96];
wire [31:0]  w1 = key_in[95:64];
wire [31:0]  w2 = key_in[63:32];
wire [31:0]  w3 = key_in[31:0];
wire [31:0]  wreg0 = w0;
wire [31:0]  wreg1 = w1;
wire [31:0]  wreg2 = w2;
wire [31:0]  wreg3 = w3;
wire [31:0]  norshift_wreg = wreg0;
reg [3:0] state;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_out <= 0;
  end
else if(state==7) begin
    key_out <= {wreg0,wreg1,wreg2,wreg3};
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= state==7;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_keyout_prune", top_module="aes_top")

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_output_register_prune" in key_extend
    assert "output wire[127:0]   key_out" in key_extend or "output wire [127:0]   key_out" in key_extend
    assert "output reg ready_o" in key_extend or "output reg          ready_o" in key_extend
    assert "reg [31:0] key_seed_hold;" in key_extend
    assert "key_out <=" not in key_extend
    assert "ready_o <= state==7;" in key_extend
    assert "key_seed_hold <= norshift_wreg;" in key_extend
    assert "assign key_out = _keyout_from_seed(key_seed_hold, key_in);" in key_extend
    assert "aes_agent_bram_driver_sync_reset" in key_extend


def test_combo_bram_driver_sync_reset_invshiftrow_output_comb_removes_output_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "invshiftrow.v").write_text(
        """
module invshiftrow(
    input clk,
    input rst_n,
    input start_i,
    input decrypt_i,
    input [127:0] data_i,
    output reg  [127:0]  data_o,
    output reg           ready_o
);
wire [31:0] a = data_i[31:0];
wire [31:0] b = data_i[63:32];
wire [31:0] c = data_i[95:64];
wire [31:0] d = data_i[127:96];
wire [31:0] a_r = decrypt_i ? {a[31:24], b[23:16], c[15:8], d[7:0]} : {a[31:24], d[23:16], c[15:8], b[7:0]};
wire [31:0] b_r = decrypt_i ? {b[31:24], c[23:16], d[15:8], a[7:0]} : {b[31:24], a[23:16], d[15:8], c[7:0]};
wire [31:0] c_r = decrypt_i ? {c[31:24], d[23:16], a[15:8], b[7:0]} : {c[31:24], b[23:16], a[15:8], d[7:0]};
wire [31:0] d_r = decrypt_i ? {d[31:24], a[23:16], b[15:8], c[7:0]} : {d[31:24], c[23:16], b[15:8], a[7:0]};
reg ready_r0;
reg ready_r1;
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        data_o <= 128'h0;
    end else if (start_i) begin
        data_o <= {d_r, c_r, b_r, a_r};
    end
end
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        ready_o <= 1'b0;
        ready_r0 <= 1'b0;
        ready_r1 <= 1'b0;
    end else begin
        ready_r0 <= start_i;
        ready_r1 <= ready_r0;
        ready_o <= ready_r1;
    end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_invshiftrow_output_comb", top_module="aes_top")

    invshiftrow = (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_output_comb" in invshiftrow
    assert "output wire [127:0] data_o" in invshiftrow
    assert "assign data_o = {d_r, c_r, b_r, a_r};" in invshiftrow
    assert "data_o <=" not in invshiftrow
    assert "ready_r0 <= start_i;" in invshiftrow
    assert "ready_o <= ready_r1;" in invshiftrow


def test_combo_bram_driver_sync_reset_top_output_comb_removes_top_output_registers(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb", top_module="aes_top")

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_output_comb" in aes_top
    assert "output wire [127:0] data_o" in aes_top
    assert "output wire ready_o" in aes_top
    assert "assign data_o = addround_dout;" in aes_top
    assert "assign ready_o = finally_end;" in aes_top
    assert "data_o <=" not in aes_top
    assert "ready_o <=" not in aes_top


def test_combo_bram_driver_sync_reset_top_output_top_key_direct_removes_key_latch(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
reg [127:0] key_orginal;
wire            start_en;
key_memory u_key_memory(
  .clk(clk),
  .rst_n(rst_n),
  .start_i(start_en),
  .key_in(key_orginal)
);
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_orginal <= 0;
  end
  else if(start_en) begin
    key_orginal <= key_in;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct",
        top_module="aes_top",
    )

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_key_direct" in aes_top
    assert "aes_agent_top_output_comb" in aes_top
    assert "aes_agent_bram_driver_sync_reset" in aes_top
    assert ".key_in(key_in)" in aes_top
    assert "key_orginal" not in aes_top
    assert "memory_S_mode u_Smode" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_case_rom" in (rtl_dir / "memory_S.v").read_text(encoding="utf-8")


def test_key_memory_feedback_prune_removes_outer_key_extend_data_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg [127:0] key_out
);
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) key_out <= 0;
  else if(start_i) key_out <= key_in;
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_key_memory_feedback_prune",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_prune" in key_memory
    assert "wire [127:0] key_extend_data;" in key_memory
    assert "assign key_extend_data = (cnt==0) ? key_in : key_extend_in;" in key_memory
    assert "key_extend_data <=" not in key_memory
    assert ".key_in(key_extend_data)" in key_memory
    assert "output reg [127:0] key_out" in key_extend
    assert "key_out <=" in key_extend


def _key_memory_feedback_fixture() -> str:
    return """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
"""


def test_key_memory_feedback_keep_high_byte_prune_keeps_only_eight_feedback_bits(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_memory.v").write_text(_key_memory_feedback_fixture(), encoding="utf-8")

    assert aes_agent._apply_key_memory_feedback_keep_high_byte_prune(candidate_dir)

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_high_byte_prune" in key_memory
    assert "reg [7:0] key_extend_data_hi;" in key_memory
    assert "wire [127:0] key_extend_data;" in key_memory
    assert "assign key_extend_data = {key_extend_data_hi, (cnt==0) ? key_in[119:0] : key_extend_in[119:0]};" in key_memory
    assert "key_extend_data_hi <= key_extend_in[127:120];" in key_memory
    assert "key_extend_data_hi <= key_in[127:120];" in key_memory
    assert "key_extend_data <=" not in key_memory


def test_key_memory_feedback_keep_high_halfword_prune_keeps_only_sixteen_feedback_bits(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_memory.v").write_text(_key_memory_feedback_fixture(), encoding="utf-8")

    assert aes_agent._apply_key_memory_feedback_keep_high_halfword_prune(candidate_dir)

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_high_halfword_prune" in key_memory
    assert "reg [15:0] key_extend_data_hi;" in key_memory
    assert "wire [127:0] key_extend_data;" in key_memory
    assert "assign key_extend_data = {key_extend_data_hi, (cnt==0) ? key_in[111:0] : key_extend_in[111:0]};" in key_memory
    assert "key_extend_data_hi <= key_extend_in[127:112];" in key_memory
    assert "key_extend_data_hi <= key_in[127:112];" in key_memory
    assert "key_extend_data <=" not in key_memory


def test_key_extend_input_clock_enable_holds_w_registers_until_start(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in
);
reg [31:0] w0;
reg [31:0] w1;
reg [31:0] w2;
reg [31:0] w3;
always @(posedge clk or negedge rst_n)  begin
  if(!rst_n)  begin
    w0 <= 0;
    w1 <= 0;
    w2 <= 0;
    w3 <= 0;
  end
  else begin
    w3 <= key_in[31:0];
    w2 <= key_in[63:32];
    w1 <= key_in[95:64];
    w0 <= key_in[127:96];
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_extend_input_clock_enable(candidate_dir)

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_input_clock_enable" in key_extend
    assert "else if(start_i) begin" in key_extend
    assert "else begin\n    w3 <= key_in[31:0];" not in key_extend


def test_keymem_feedback_final_word_combo_can_add_keyextend_input_ce(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg [127:0] key_out
);
reg [31:0] w0;
reg [31:0] w1;
reg [31:0] w2;
reg [31:0] w3;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    w0 <= 0;
    w1 <= 0;
    w2 <= 0;
    w3 <= 0;
  end
  else begin
    w3 <= key_in[31:0];
    w2 <= key_in[63:32];
    w1 <= key_in[95:64];
    w0 <= key_in[127:96];
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) key_out <= 0;
  else if(start_i) key_out <= {w0,w1,w2,w3};
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) ready_o <= 0;
  else ready_o <= start_i;
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_prune_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_input_ce",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_prune" in key_memory
    assert "aes_agent_key_extend_input_clock_enable" in key_extend
    assert "aes_agent_key_extend_input_shadow_prune" not in key_extend
    assert "else if(start_i) begin" in key_extend


def test_keymem_feedback_keep_keyext_regs_combo_restores_keyextend_input_registers(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg [127:0] key_out
);
reg [31:0] w0;
reg [31:0] w1;
reg [31:0] w2;
reg [31:0] w3;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    w0 <= 0;
    w1 <= 0;
    w2 <= 0;
    w3 <= 0;
  end
  else begin
    w3 <= key_in[31:0];
    w2 <= key_in[63:32];
    w1 <= key_in[95:64];
    w0 <= key_in[127:96];
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) key_out <= 0;
  else if(start_i) key_out <= {w0,w1,w2,w3};
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) ready_o <= 0;
  else ready_o <= start_i;
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_prune" in key_memory
    assert "aes_agent_key_extend_input_register_restore" in key_extend
    assert "aes_agent_key_extend_input_shadow_prune" not in key_extend
    assert "wire [31:0]  w0 = key_in[127:96];" not in key_extend
    assert "reg [31:0] w0;" in key_extend
    assert "w3 <= key_in[31:0];" in key_extend
    assert "aes_agent_key_extend_input_clock_enable" not in key_extend


def test_keymem_feedback_keep_w0_combo_keeps_only_high_key_word_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_w0_prune" in key_memory
    assert "reg [31:0] key_extend_data_w0;" in key_memory
    assert "wire [127:0] key_extend_data;" in key_memory
    assert "assign key_extend_data = {key_extend_data_w0, (cnt==0) ? key_in[95:0] : key_extend_in[95:0]};" in key_memory
    assert "key_extend_data_w0 <= key_extend_in[127:96];" in key_memory
    assert "key_extend_data_w0 <= key_in[127:96];" in key_memory
    assert "key_extend_data <=" not in key_memory
    assert ".key_in(key_extend_data)" in key_memory


def test_keymem_feedback_keep_w3_combo_keeps_only_low_key_word_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w3_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update_top_state_binary",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_w3_prune" in key_memory
    assert "reg [31:0] key_extend_data_w3;" in key_memory
    assert "wire [127:0] key_extend_data;" in key_memory
    assert "assign key_extend_data = {(cnt==0) ? key_in[127:32] : key_extend_in[127:32], key_extend_data_w3};" in key_memory
    assert "key_extend_data_w3 <= key_extend_in[31:0];" in key_memory
    assert "key_extend_data_w3 <= key_in[31:0];" in key_memory
    assert "key_extend_data <=" not in key_memory
    assert ".key_in(key_extend_data)" in key_memory


def test_key_memory_feedback_keep_low_halfword_prune_keeps_only_low_sixteen_bits(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(input clk, input rst_n, input [127:0] key_in, output [127:0] key_rcon);
reg [3:0] cnt;
wire add_cnt;
reg [127:0] key_extend_data;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(.clk(clk), .rst_n(rst_n), .key_in(key_extend_data), .ready_o(key_extend_ready), .key_out(key_extend_in));
assign add_cnt = key_extend_ready;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
assign key_rcon = key_extend_in;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_memory_feedback_keep_low_halfword_prune(candidate_dir)

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_low_halfword_prune" in key_memory
    assert "reg [15:0] key_extend_data_lo;" in key_memory
    assert "assign key_extend_data = {(cnt==0) ? key_in[127:16] : key_extend_in[127:16], key_extend_data_lo};" in key_memory
    assert "key_extend_data_lo <= key_extend_in[15:0];" in key_memory
    assert "key_extend_data_lo <= key_in[15:0];" in key_memory
    assert "key_extend_data <=" not in key_memory


def test_key_memory_feedback_keep_low_24_prune_keeps_only_low_twenty_four_bits(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(input clk, input rst_n, input [127:0] key_in, output [127:0] key_rcon);
reg [3:0] cnt;
wire add_cnt;
reg [127:0] key_extend_data;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(.clk(clk), .rst_n(rst_n), .key_in(key_extend_data), .ready_o(key_extend_ready), .key_out(key_extend_in));
assign add_cnt = key_extend_ready;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
assign key_rcon = key_extend_in;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_memory_feedback_keep_low_24_prune(candidate_dir)

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_low_24_prune" in key_memory
    assert "reg [23:0] key_extend_data_lo;" in key_memory
    assert "assign key_extend_data = {(cnt==0) ? key_in[127:24] : key_extend_in[127:24], key_extend_data_lo};" in key_memory
    assert "key_extend_data_lo <= key_extend_in[23:0];" in key_memory
    assert "key_extend_data_lo <= key_in[23:0];" in key_memory
    assert "key_extend_data <=" not in key_memory


def test_key_memory_feedback_keep_w3_byte_mask_prunes_each_single_byte(tmp_path):
    cases = [
        (
            aes_agent._apply_key_memory_feedback_keep_w3_drop_byte0_prune,
            "aes_agent_key_memory_feedback_keep_w3_drop_byte0_prune",
            "assign key_extend_data = {(cnt==0) ? key_in[127:32] : key_extend_in[127:32], key_extend_data_w3_mask, (cnt==0) ? key_in[7:0] : key_extend_in[7:0]};",
            "key_extend_data_w3_mask <= key_extend_in[31:8];",
            "key_extend_data_w3_mask <= key_in[31:8];",
        ),
        (
            aes_agent._apply_key_memory_feedback_keep_w3_drop_byte1_prune,
            "aes_agent_key_memory_feedback_keep_w3_drop_byte1_prune",
            "assign key_extend_data = {(cnt==0) ? key_in[127:32] : key_extend_in[127:32], key_extend_data_w3_mask[23:8], (cnt==0) ? key_in[15:8] : key_extend_in[15:8], key_extend_data_w3_mask[7:0]};",
            "key_extend_data_w3_mask <= {key_extend_in[31:16], key_extend_in[7:0]};",
            "key_extend_data_w3_mask <= {key_in[31:16], key_in[7:0]};",
        ),
        (
            aes_agent._apply_key_memory_feedback_keep_w3_drop_byte2_prune,
            "aes_agent_key_memory_feedback_keep_w3_drop_byte2_prune",
            "assign key_extend_data = {(cnt==0) ? key_in[127:32] : key_extend_in[127:32], key_extend_data_w3_mask[23:16], (cnt==0) ? key_in[23:16] : key_extend_in[23:16], key_extend_data_w3_mask[15:0]};",
            "key_extend_data_w3_mask <= {key_extend_in[31:24], key_extend_in[15:0]};",
            "key_extend_data_w3_mask <= {key_in[31:24], key_in[15:0]};",
        ),
    ]
    for apply_fn, marker, assign_line, update_line, seed_line in cases:
        candidate_dir = tmp_path / marker
        rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
        (rtl_dir / "key_memory.v").write_text(
            """
module key_memory(input clk, input rst_n, input [127:0] key_in, output [127:0] key_rcon);
reg [3:0] cnt;
wire add_cnt;
reg [127:0] key_extend_data;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(.clk(clk), .rst_n(rst_n), .key_in(key_extend_data), .ready_o(key_extend_ready), .key_out(key_extend_in));
assign add_cnt = key_extend_ready;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
assign key_rcon = key_extend_in;
endmodule
""",
            encoding="utf-8",
        )

        assert apply_fn(candidate_dir)

        key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
        assert marker in key_memory
        assert "reg [23:0] key_extend_data_w3_mask;" in key_memory
        assert assign_line in key_memory
        assert update_line in key_memory
        assert seed_line in key_memory
        assert "key_extend_data <=" not in key_memory


def test_next_stage_key_schedule_valid_hold_candidate_extends_current_raw_area_winner(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    _write_key_schedule_candidate_fixture(rtl_dir)

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="nobram_key_schedule_valid_hold_microarch",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_schedule_valid_hold_microarch" in key_memory
    assert "key_schedule_active" in key_memory
    assert "key_schedule_hold" in key_memory
    assert "aes_agent_key_memory_feedback_keep_low_24_prune" in key_memory
    assert "aes_agent_key_extend_subword_slice_update" in key_extend


def test_next_stage_nobram_sbox_key_schedule_mode_share_reuses_mode_rom_module(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    _write_key_schedule_candidate_fixture(rtl_dir)

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="nobram_sbox_key_schedule_mode_share",
        top_module="aes_top",
    )

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
    assert "aes_agent_nobram_sbox_key_schedule_mode_share" in key_extend
    assert "memory_S_mode u_S_key_schedule_shared" in key_extend
    assert ".decrypt_i(1'b0)" in key_extend
    assert "memory_S_mode u_Smode" in sbox_word
    assert "aes_agent_sbox_mode_array_lutrom" in mode_rom


def _write_key_schedule_candidate_fixture(rtl_dir):
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(input clk, input rst_n, input start_i, input [127:0] key_in, input [3:0] rcon, output [127:0] key_rcon, output reg allkey_done);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(.clk(clk), .rst_n(rst_n), .start_i(key_extend_en), .rd_num(rd_num), .key_in(key_extend_data), .ready_o(key_extend_ready), .key_out(key_extend_in));
assign add_cnt= key_extend_ready;
assign end_cnt= add_cnt && cnt==(rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end
  else if(start_i && rcon) begin
    key_extend_en <= 1'b1;
  end
  else if(end_cnt==0) begin
    key_extend_en <= add_cnt;
  end
  else begin
    key_extend_en <= 1'b0;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input start_i, input [3:0] rd_num, input [127:0] key_in, output reg ready_o, output reg [127:0] key_out);
reg [3:0] state;
reg [31:0] w0;
reg [31:0] w1;
reg [31:0] w2;
reg [31:0] w3;
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
reg [31:0] shift_wreg;
wire [31:0] norshift_wreg;
reg [7:0] addr;
wire [7:0] mem_out;
reg [7:0] a;
reg [7:0] b;
reg [7:0] c;
reg [7:0] d;
wire [31:0] rcon_word;
memory_S u_S(.clk(clk), .rst_n(rst_n), .addr(addr), .mem_out(mem_out));
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end
  else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end
end
always @(*) begin
  case (state)
  2: begin a=mem_out; d= shift_wreg[7:0]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; end
  3: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; c= shift_wreg[31:24]; b=mem_out; end
  4: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; b= shift_wreg[23:16]; c=mem_out; end
  5: begin a= shift_wreg[15:8]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; d=mem_out; end
  default: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; end
  endcase
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    shift_wreg <= 0;
  end
  else begin
    shift_wreg <= {c,b,a,d};
  end
end
assign norshift_wreg = shift_wreg ^ rcon_word;
assign wreg0 = w0 ^ norshift_wreg;
assign wreg1 = w1 ^ wreg0;
assign wreg2 = w2 ^ wreg1;
assign wreg3 = w3 ^ wreg2;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_out <= 0;
  end
  else if(state==7) begin
    key_out <= {wreg0,wreg1,wreg2,wreg3};
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= state==7;
  end
end
endmodule
""",
        encoding="utf-8",
    )


def test_invshiftrow_final_word_comb_removes_only_low_output_word_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "invshiftrow.v").write_text(
        """
module invshiftrow(
    input clk,
    input rst_n,
    input start_i,
    input decrypt_i,
    input [127:0] data_i,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [31:0] a = data_i[31:0];
wire [31:0] b = data_i[63:32];
wire [31:0] c = data_i[95:64];
wire [31:0] d = data_i[127:96];
wire [31:0] a_r = decrypt_i ? {a[31:24], b[23:16], c[15:8], d[7:0]} : {a[31:24], d[23:16], c[15:8], b[7:0]};
wire [31:0] b_r = decrypt_i ? {b[31:24], c[23:16], d[15:8], a[7:0]} : {b[31:24], a[23:16], d[15:8], c[7:0]};
wire [31:0] c_r = decrypt_i ? {c[31:24], d[23:16], a[15:8], b[7:0]} : {c[31:24], b[23:16], a[15:8], d[7:0]};
wire [31:0] d_r = decrypt_i ? {d[31:24], a[23:16], b[15:8], c[7:0]} : {d[31:24], c[23:16], b[15:8], a[7:0]};
reg ready_r0;
reg ready_r1;
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        data_o <= 128'h0;
    end else if (start_i) begin
        data_o <= {d_r, c_r, b_r, a_r};
    end
end
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        ready_o <= 1'b0;
        ready_r0 <= 1'b0;
        ready_r1 <= 1'b0;
    end else begin
        ready_r0 <= start_i;
        ready_r1 <= ready_r0;
        ready_o <= ready_r1;
    end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_invshiftrow_final_word_comb(candidate_dir)

    invshiftrow = (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_invshiftrow_final_word_comb" in invshiftrow
    assert "output wire [127:0] data_o" in invshiftrow
    assert "reg [127:32] data_o_upper;" in invshiftrow
    assert "assign data_o = {data_o_upper, a_r};" in invshiftrow
    assert "data_o_upper <= {d_r, c_r, b_r};" in invshiftrow
    assert "data_o <= {d_r, c_r, b_r, a_r};" not in invshiftrow
    assert "ready_r0 <= start_i;" in invshiftrow


def test_sbox_word_mux_simplify_removes_duplicate_decrypt_branches(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "sbox_word.v").write_text(
        """
module sbox_word(input clk, input rst_n, input start_i, input decrypt_i, input [31:0] data_i, output reg [31:0] data_o, output reg ready_o);
reg [2:0] state;
wire [7:0] byte_0 = data_i[7:0];
wire [7:0] byte_1 = data_i[15:8];
wire [7:0] byte_2 = data_i[23:16];
wire [7:0] byte_3 = data_i[31:24];
reg [7:0] dout_0;
reg [7:0] dout_1;
reg [7:0] dout_2;
reg [7:0] dout_3;
reg [7:0] addr_sbox;
reg sbox_mode;
wire [7:0] mem_out_sbox;
memory_S_mode u_Smode(.clk(clk), .rst_n(rst_n), .decrypt_i(sbox_mode), .addr(addr_sbox), .mem_out(mem_out_sbox));
always @(*) begin
  case (state)
  0: if(start_i) begin state_next = 1; end else begin state_next = 0; end
  1: state_next = 2;
  2: state_next = 3;
  3: state_next = 4;
  4: state_next = 5;
  5: state_next = 6;
  6: state_next = 0;
  default: state_next = 0;
  endcase
end
always @(*) begin
  case (state)
  1: begin if(decrypt_i) begin addr_sbox = byte_0; sbox_mode = 1'b1; end else begin addr_sbox = byte_0; sbox_mode = 1'b0; end end
  2: begin if(decrypt_i) begin addr_sbox = byte_1; sbox_mode = 1'b1; end else begin addr_sbox = byte_1; sbox_mode = 1'b0; end end
  3: begin if(decrypt_i) begin addr_sbox = byte_2; sbox_mode = 1'b1; end else begin addr_sbox = byte_2; sbox_mode = 1'b0; end end
  4: begin if(decrypt_i) begin addr_sbox = byte_3; sbox_mode = 1'b1; end else begin addr_sbox = byte_3; sbox_mode = 1'b0; end end
  default: begin addr_sbox = 0; sbox_mode = 1'b0; end
  endcase
end
always @(*) begin
  case (state)
  2: begin if(decrypt_i) begin dout_0=mem_out_sbox; dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_1=data_o[15:8]; end else begin dout_0=mem_out_sbox; dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_1=data_o[15:8]; end end
  3: begin if(decrypt_i) begin dout_1=mem_out_sbox; dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_0=data_o[7:0]; end else begin dout_1=mem_out_sbox; dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_0=data_o[7:0]; end end
  4: begin if(decrypt_i) begin dout_2=mem_out_sbox; dout_3=data_o[31:24]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end else begin dout_2=mem_out_sbox; dout_3=data_o[31:24]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end end
  5: begin if(decrypt_i) begin dout_3=mem_out_sbox; dout_2=data_o[23:16]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end else begin dout_3=mem_out_sbox; dout_2=data_o[23:16]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end end
  default: begin dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end
  endcase
end
always@(posedge clk or negedge rst_n) begin
  if(!rst_n) begin data_o <= 0; end
  else begin data_o <= {dout_3,dout_2,dout_1,dout_0}; end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_sbox_word_mux_simplify(candidate_dir)

    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_mux_simplify" in sbox_word
    assert "state_next = 6;" in sbox_word
    assert "sbox_mode = decrypt_i;" in sbox_word
    assert "case (state)" in sbox_word
    assert "2: dout_0 = mem_out_sbox;" in sbox_word
    assert "3: dout_1 = mem_out_sbox;" in sbox_word
    assert "4: dout_2 = mem_out_sbox;" in sbox_word
    assert "5: dout_3 = mem_out_sbox;" in sbox_word
    assert "if(decrypt_i)" not in sbox_word
    assert "if (decrypt_i)" not in sbox_word


def test_sbox_word_output_slice_update_removes_dout_mux_without_protocol_change(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "sbox_word.v").write_text(
        """
module sbox_word(input clk, input rst_n, input start_i, input decrypt_i, input [31:0] data_i, output reg [31:0] data_o, output reg ready_o);
reg [2:0] state;
reg [2:0] state_next;
wire [7:0] byte_0 = data_i[7:0];
wire [7:0] byte_1 = data_i[15:8];
wire [7:0] byte_2 = data_i[23:16];
wire [7:0] byte_3 = data_i[31:24];
reg [7:0] dout_0;
reg [7:0] dout_1;
reg [7:0] dout_2;
reg [7:0] dout_3;
reg [7:0] addr_sbox;
reg sbox_mode;
wire [7:0] mem_out_sbox;
memory_S_mode u_Smode(.clk(clk), .rst_n(rst_n), .decrypt_i(sbox_mode), .addr(addr_sbox), .mem_out(mem_out_sbox));
always @(*) begin
  case (state)
  0: if(start_i) begin state_next = 1; end else begin state_next = 0; end
  1: state_next = 2;
  2: state_next = 3;
  3: state_next = 4;
  4: state_next = 5;
  5: state_next = 6;
  6: state_next = 0;
  default: state_next = 0;
  endcase
end
always @(*) begin
  case (state)
  1: begin addr_sbox = byte_0; sbox_mode = decrypt_i; end
  2: begin addr_sbox = byte_1; sbox_mode = decrypt_i; end
  3: begin addr_sbox = byte_2; sbox_mode = decrypt_i; end
  4: begin addr_sbox = byte_3; sbox_mode = decrypt_i; end
  default: begin addr_sbox = 0; sbox_mode = 1'b0; end
  endcase
end
always @(*) begin
  case (state)
  2: begin dout_0=mem_out_sbox; dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_1=data_o[15:8]; end
  3: begin dout_1=mem_out_sbox; dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_0=data_o[7:0]; end
  4: begin dout_2=mem_out_sbox; dout_3=data_o[31:24]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end
  5: begin dout_3=mem_out_sbox; dout_2=data_o[23:16]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end
  default: begin dout_3=data_o[31:24]; dout_2=data_o[23:16]; dout_1=data_o[15:8]; dout_0=data_o[7:0]; end
  endcase
end
always@(posedge clk or negedge rst_n) begin
  if(!rst_n) begin data_o <= 0; end
  else begin data_o <= {dout_3,dout_2,dout_1,dout_0}; end
end
always@(posedge clk or negedge rst_n) begin
  if(!rst_n) begin ready_o <= 0; end
  else begin ready_o <= state==6; end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_sbox_word_output_slice_update(candidate_dir)

    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_output_slice_update" in sbox_word
    assert "reg [7:0] dout_0;" not in sbox_word
    assert "reg [7:0] dout_1;" not in sbox_word
    assert "reg [7:0] dout_2;" not in sbox_word
    assert "reg [7:0] dout_3;" not in sbox_word
    assert "data_o <= {dout_3,dout_2,dout_1,dout_0};" not in sbox_word
    assert "2: data_o[7:0] <= mem_out_sbox;" in sbox_word
    assert "3: data_o[15:8] <= mem_out_sbox;" in sbox_word
    assert "4: data_o[23:16] <= mem_out_sbox;" in sbox_word
    assert "5: data_o[31:24] <= mem_out_sbox;" in sbox_word
    assert "ready_o <= state==6;" in sbox_word
    assert "state_next = 6;" in sbox_word


def test_keep_w0_combo_can_add_invshiftrow_final_word_comb(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_w0_prune_aes_sbox_final_word_comb_invshiftrow_final_word_comb",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    invshiftrow = (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_keep_w0_prune" in key_memory
    assert "aes_agent_invshiftrow_final_word_comb" in invshiftrow
    assert "reg [127:32] data_o_upper;" in invshiftrow


def test_controller_candidate_name_is_short_enough_for_windows_xsim_paths():
    spec = CandidateSpec(
        name="nobram_top_output_top_key_direct_sbox_mode_array_lutrom_keymem_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        tier="rtl_structural",
        optimization_type="strict_no_bram_keymem_feedback_keep_keyextend_input_registers",
        direction_id="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
    )

    name = aes_agent._controller_candidate_name(spec)

    assert name.startswith("controller_")
    assert len(name) <= 96


def test_controller_manifest_entry_preserves_metadata_for_shortened_name():
    spec = CandidateSpec(
        name="nobram_top_output_top_key_direct_sbox_mode_array_lutrom_keymem_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        tier="rtl_structural",
        optimization_type="strict_no_bram_keymem_feedback_keep_keyextend_input_registers",
        direction_id="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_keep_keyext_regs_aes_sbox_final_word_comb",
        structural_change_summary="Restore key_extend input registers while preserving key_memory feedback prune.",
    )
    name = aes_agent._controller_candidate_name(spec)

    entry = aes_agent._controller_manifest_entry(name, [spec], spec=spec)

    assert entry["name"] == name
    assert entry["spec_name"] == spec.name
    assert entry["candidate_tier"] == "rtl_structural"
    assert entry["optimization_type"] == "strict_no_bram_keymem_feedback_keep_keyextend_input_registers"
    assert entry["direction_id"] == spec.direction_id
    assert entry["structural_change_summary"] == "Restore key_extend input registers while preserving key_memory feedback prune."


def test_keymem_feedback_final_word_combo_can_add_keyextend_word_serial(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_memory.v").write_text(
        """
module key_memory(
    input clk,
    input rst_n,
    input start_i,
    input [127:0] key_in,
    input [3:0] rcon,
    output [127:0] key_rcon,
    output reg allkey_done
);
reg [3:0] cnt;
wire add_cnt;
wire end_cnt;
reg [127:0] key_extend_data;
reg key_extend_en;
wire [3:0] rd_num;
wire [127:0] key_extend_in;
wire key_extend_ready;
key_extend u_key_extend(
    .clk(clk),
    .rst_n(rst_n),
    .start_i(key_extend_en),
    .rd_num(rd_num),
    .key_in(key_extend_data),
    .ready_o(key_extend_ready),
    .key_out(key_extend_in)
);
assign add_cnt = key_extend_ready;
assign end_cnt = add_cnt && cnt == (rcon-1);
assign rd_num = cnt;
//key_extend_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_data <= 0;
  end
  else if(add_cnt) begin
    key_extend_data <= key_extend_in;
  end
  else if(cnt==0) begin
    key_extend_data <= key_in;
  end
end
//key_strat_i
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_extend_en <= 1'b0;
  end else begin
    key_extend_en <= start_i;
  end
end
assign key_rcon = (rcon==0) ? key_in : key_extend_in;
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg [127:0] key_out
);
reg [3:0] state;
reg [3:0] state_next;
reg [31:0] w0;
reg [31:0] w1;
reg [31:0] w2;
reg [31:0] w3;
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
wire [31:0] norshift_wreg;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    w0 <= 0;
    w1 <= 0;
    w2 <= 0;
    w3 <= 0;
  end
  else begin
    w3 <= key_in[31:0];
    w2 <= key_in[63:32];
    w1 <= key_in[95:64];
    w0 <= key_in[127:96];
  end
end
always @(*) begin
  case (state)
  7:  begin
        state_next = 0;
    end
  default: state_next = state + 1'b1;
  endcase
end
assign norshift_wreg = 32'h0;
assign wreg0 = w0 ^ norshift_wreg;
assign wreg1 = w1 ^ wreg0;
assign wreg2 = w2 ^ wreg1;
assign wreg3 = w3 ^ wreg2;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_out <= 0;
  end
  else if(state==7) begin
    key_out <= {wreg0,wreg1,wreg2,wreg3};
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= state==7;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_word_serial",
        top_module="aes_top",
    )

    key_memory = (rtl_dir / "key_memory.v").read_text(encoding="utf-8")
    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_memory_feedback_prune" in key_memory
    assert "aes_agent_key_extend_word_serial" in key_extend
    assert "ready_o <= state==9;" in key_extend
    assert "{wreg0,wreg1,wreg2,wreg3}" not in key_extend


def test_combo_nobram_top_output_invshiftrow_output_comb_extends_current_winner(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "invshiftrow.v").write_text(
        """
module invshiftrow(
    input clk,
    input rst_n,
    input start_i,
    input decrypt_i,
    input [127:0] data_i,
    output reg  [127:0]  data_o,
    output reg           ready_o
);
wire [31:0] a = data_i[31:0];
wire [31:0] b = data_i[63:32];
wire [31:0] c = data_i[95:64];
wire [31:0] d = data_i[127:96];
wire [31:0] a_r = decrypt_i ? {a[31:24], b[23:16], c[15:8], d[7:0]} : {a[31:24], d[23:16], c[15:8], b[7:0]};
wire [31:0] b_r = decrypt_i ? {b[31:24], c[23:16], d[15:8], a[7:0]} : {b[31:24], a[23:16], d[15:8], c[7:0]};
wire [31:0] c_r = decrypt_i ? {c[31:24], d[23:16], a[15:8], b[7:0]} : {c[31:24], b[23:16], a[15:8], d[7:0]};
wire [31:0] d_r = decrypt_i ? {d[31:24], a[23:16], b[15:8], c[7:0]} : {d[31:24], c[23:16], b[15:8], a[7:0]};
reg ready_r0;
reg ready_r1;
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        data_o <= 128'h0;
    end else if (start_i) begin
        data_o <= {d_r, c_r, b_r, a_r};
    end
end
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        ready_o <= 1'b0;
        ready_r0 <= 1'b0;
        ready_r1 <= 1'b0;
    end else begin
        ready_r0 <= start_i;
        ready_r1 <= ready_r0;
        ready_o <= ready_r1;
    end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_invshiftrow_output_comb",
        top_module="aes_top",
    )

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    invshiftrow = (rtl_dir / "invshiftrow.v").read_text(encoding="utf-8")
    assert "aes_agent_top_invshiftrow_input_prune" in aes_top
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_data_input_shadow_prune" in (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_top_output_comb" in aes_top
    assert "aes_agent_invshiftrow_output_comb" in invshiftrow
    assert "assign data_o = {d_r, c_r, b_r, a_r};" in invshiftrow


def test_combo_nobram_top_output_top_key_direct_removes_top_key_latch(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
reg [127:0] key_orginal;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            start_en;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
key_memory u_key_memory(
  .clk(clk),
  .rst_n(rst_n),
  .start_i(start_en),
  .key_in(key_orginal)
);
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_orginal <= 0;
  end
  else if(start_en) begin
    key_orginal <= key_in;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct",
        top_module="aes_top",
    )

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_key_direct" in aes_top
    assert ".key_in(key_in)" in aes_top
    assert "key_orginal" not in aes_top
    assert "aes_agent_top_invshiftrow_input_prune" in aes_top
    assert "aes_agent_top_output_comb" in aes_top
    assert "aes_agent_key_extend_input_shadow_prune" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_word_byte_shadow_prune" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")


def test_combo_nobram_top_key_direct_mixcolumns_final_row_comb_removes_low_row_registers(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "mixcolum.v").write_text(
        """
module mixcolum(
  input clk,
  input rst_n,
  input start_i,
  input decrypt_i,
  input [127:0] data_i,
  output reg[127:0] data_o,
  output reg ready_o
);
reg [2:0] cnt;
wire add_cnt;
wire end_cnt;
reg flag;
reg [7:0] a;
reg [7:0] b;
reg [7:0] c;
reg [7:0] d;
wire [7:0] b0;
wire [7:0] b1;
wire [7:0] b2;
wire [7:0] b3;
assign end_cnt=add_cnt && cnt==4;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o <= 0;
  end
  else if(cnt==0)begin
    data_o[127:120] <= b0;
    data_o[119:112] <= b1;
    data_o[111:104] <= b2;
    data_o[103:96] <= b3;
  end
  else if(cnt==1)begin
    data_o[95:88] <= b0;
    data_o[87:80] <= b1;
    data_o[79:72] <= b2;
    data_o[71:64] <= b3;
  end
  else if(cnt==2)begin
    data_o[63:56] <= b0;
    data_o[55:48] <= b1;
    data_o[47:40] <= b2;
    data_o[39:32] <= b3;
  end
  else if(cnt==3)begin
    data_o[31:24] <= b0;
    data_o[23:16] <= b1;
    data_o[15:8] <= b2;
    data_o[7:0] <= b3;
  end
end
always @(*) begin
  if(cnt==3)begin
    a = data_i[31:24];
    b = data_i[23:16];
    c = data_i[15:8];
    d = data_i[7:0];
  end
  else begin
    a = 0;
    b = 0;
    c = 0;
    d = 0;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= end_cnt;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_top_key_direct_mixcolumns_final_row_comb",
        top_module="aes_top",
    )

    mixcolum = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    assert "aes_agent_mixcolumns_final_row_comb" in mixcolum
    assert "output wire[127:0] data_o" in mixcolum
    assert "assign data_o = {data_o_hi, data_o_lo_comb};" in mixcolum
    assert "assign ready_o = end_cnt;" in mixcolum
    assert "data_o[31:24] <=" not in mixcolum
    assert "reg [95:0] data_o_hi;" in mixcolum


def test_combo_sbox_mode_top_output_top_key_direct_combines_lut_and_ff_prunes(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
reg [127:0] key_orginal;
wire [127:0] addround_dout;
reg finally_end;
wire start_en;
reg             invshiftrow_en;
reg   [127:0]   invshiftrow_data;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout_first;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
key_memory u_key_memory(
  .clk(clk),
  .rst_n(rst_n),
  .start_i(start_en),
  .key_in(key_orginal)
);
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_orginal <= 0;
  end
  else if(start_en) begin
    key_orginal <= key_in;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout_first; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_top_output_comb_top_key_direct",
        top_module="aes_top",
    )

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "memory_S_mode u_Smode" in sbox_word
    assert (rtl_dir / "memory_S_mode.v").exists()
    assert "aes_agent_top_output_comb" in aes_top
    assert "aes_agent_top_key_direct" in aes_top
    assert "key_orginal" not in aes_top
    assert "aes_agent_sbox_data_input_shadow_prune" not in aes_sbox
    assert "aes_agent_sbox_word_byte_shadow_prune" in sbox_word


def test_combo_sbox_mode_lutrom_top_output_top_key_direct_forces_distributed_rom(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct",
        top_module="aes_top",
    )

    mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "memory_S_mode u_Smode" in sbox_word
    assert "aes_agent_sbox_mode_lutrom" in mode_rom
    assert "rom_style = \"distributed\"" in mode_rom
    assert "ram_style = \"distributed\"" in mode_rom


def test_combo_sbox_mode_lutrom_top_output_top_key_direct_can_add_register_clock_enable(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(input clk, input rst_n, input start_i, input decrypt, input [127:0] key_in, output wire [127:0] data_o, output wire ready_o);
localparam IDLE=4'b0001, FIRST=4'b0010;
reg [3:0] state;
reg  [3:0]  state_next;
reg decrypt_i;
reg start_in;
reg start_en;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    decrypt_i <= 0;
    start_in <= 0;
    start_en <= 0;
  end
  else begin
    decrypt_i <= decrypt;
    start_in <= start_i;
    start_en <= ~start_in && start_i;
  end
end
always@(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    state <= IDLE;
  end
  else begin
    state <= state_next;
  end
end
wire [127:0] addround_dout;
assign data_o = addround_dout;
assign ready_o = start_en;
key_memory u_key_memory(.key_in(key_in));
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_register_clock_enable",
        top_module="aes_top",
    )

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
    assert "aes_agent_register_clock_enable" in aes_top
    assert "else if(aes_agent_active) begin" in aes_top
    assert "aes_agent_sbox_mode_lutrom" in mode_rom


def test_combo_sbox_mode_lutrom_can_expose_final_sbox_word_combinationally(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_sbox.v").write_text(
        """
module aes_sbox(
  input clk,
  input rst_n,
  input start_i,
  input decrypt_i,
  input [127:0] data_i,
  output reg[127:0]data_o,
  output reg ready_o
);
wire [31:0] sboxout;
reg ready_o_r0;
always @(posedge clk or negedge rst_n)  begin
  if(!rst_n)  begin
    data_o <= 0;
  end
  else if(s1_s2) begin
    data_o[127:96] <= sboxout;
  end
  else if(s2_s3) begin
    data_o[95:64] <= sboxout;
  end
  else if(s3_s4) begin
    data_o[63:32] <= sboxout;
  end
  else if(s4_s0) begin
    data_o[31:0] <= sboxout;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin ready_o <= 0; ready_o_r0 <= 0; end
  else begin ready_o_r0 <= s4_s0; ready_o <= ready_o_r0; end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
        top_module="aes_top",
    )

    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_aes_sbox_final_word_comb" in aes_sbox
    assert "output wire[127:0]data_o" in aes_sbox
    assert "reg [95:0] data_o_hi;" in aes_sbox
    assert "assign data_o = {data_o_hi, sboxout};" in aes_sbox
    assert "data_o[31:0] <=" not in aes_sbox
    assert "ready_o <= ready_o_r0;" in aes_sbox


def test_combo_sbox_mode_array_lutrom_rewrites_mode_rom_as_initialized_array(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct",
        top_module="aes_top",
    )

    mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
    assert "aes_agent_sbox_mode_array_lutrom" in mode_rom
    assert "reg [7:0] rom [0:511];" in mode_rom
    assert "initial begin" in mode_rom
    assert "rom[9'h000] = 8'h63;" in mode_rom
    assert "rom[9'h100] = 8'h52;" in mode_rom
    assert "mem_out <= rom[mode_addr];" in mode_rom


def test_combo_bram_driver_sync_reset_serial_nosnapshot_top_output_comb_reuses_current_bram_winner_without_mixcolumns_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
wire start_en;
reg [127:0] key_orginal;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout_first;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
key_memory u_key_memory(
  .clk(clk),
  .rst_n(rst_n),
  .start_i(start_en),
  .key_in(key_orginal)
);
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_orginal <= 0;
  end
  else if(start_en) begin
    key_orginal <= key_in;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout_first; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb",
        top_module="aes_top",
    )

    mixcolum = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    assert "aes_agent_mixcolumns_byte_serial_real_nosnapshot" in mixcolum
    assert "data_hold" not in mixcolum
    assert "decrypt_hold" not in mixcolum
    assert "memory_S_mode" in sbox_word
    assert "aes_agent_bram_driver_sync_reset" in aes_top
    assert "aes_agent_top_output_comb" in aes_top
    assert "output wire [127:0] data_o" in aes_top
    assert "assign ready_o = finally_end;" in aes_top


def test_serial_nosnapshot_can_transplant_to_sbox_mode_final_word_winners(tmp_path):
    cases = [
        (
            "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
            "aes_agent_sbox_mode_lutrom",
        ),
        (
            "combo_mixcolumns_serial_nosnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_aes_sbox_final_word_comb",
            "aes_agent_sbox_mode_array_lutrom",
        ),
    ]
    for index, (kind, mode_marker) in enumerate(cases):
        candidate_dir = tmp_path / f"case_{index}"
        rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
        (rtl_dir / "aes_top.v").write_text(
            """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
wire start_en;
reg [127:0] key_orginal;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout_first;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
key_memory u_key_memory(
  .clk(clk),
  .rst_n(rst_n),
  .start_i(start_en),
  .key_in(key_orginal)
);
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_orginal <= 0;
  end
  else if(start_en) begin
    key_orginal <= key_in;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout_first; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
            encoding="utf-8",
        )
        (rtl_dir / "aes_sbox.v").write_text(
            """
module aes_sbox(
  input clk,
  input rst_n,
  input start_i,
  input decrypt_i,
  input [127:0] data_i,
  output reg[127:0]data_o,
  output reg ready_o
);
wire [31:0] sboxout;
reg ready_o_r0;
always @(posedge clk or negedge rst_n)  begin
  if(!rst_n)  begin
    data_o <= 0;
  end
  else if(s1_s2) begin
    data_o[127:96] <= sboxout;
  end
  else if(s2_s3) begin
    data_o[95:64] <= sboxout;
  end
  else if(s3_s4) begin
    data_o[63:32] <= sboxout;
  end
  else if(s4_s0) begin
    data_o[31:0] <= sboxout;
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin ready_o <= 0; ready_o_r0 <= 0; end
  else begin ready_o_r0 <= s4_s0; ready_o <= ready_o_r0; end
end
endmodule
""",
            encoding="utf-8",
        )

        assert aes_agent._apply_combo_area_candidate(candidate_dir, kind=kind, top_module="aes_top")

        mixcolum = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
        aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
        aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
        sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
        mode_rom = (rtl_dir / "memory_S_mode.v").read_text(encoding="utf-8")
        assert "aes_agent_mixcolumns_byte_serial_real_nosnapshot" in mixcolum
        assert "data_hold" not in mixcolum
        assert "decrypt_hold" not in mixcolum
        assert mode_marker in mode_rom
        assert "memory_S_mode" in sbox_word
        assert "aes_agent_top_output_comb" in aes_top
        assert "aes_agent_top_key_direct" in aes_top
        assert "aes_agent_aes_sbox_final_word_comb" in aes_sbox


def test_combo_bram_driver_sync_reset_serial_rowsnapshot_top_output_comb_uses_32_bit_mixcolumns_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_serial_rowsnapshot_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb",
        top_module="aes_top",
    )

    mixcolum = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_mixcolumns_byte_serial_real_row_snapshot" in mixcolum
    assert "reg [31:0] row_hold;" in mixcolum
    assert "reg [127:0] data_hold;" not in mixcolum
    assert "row_hold <= data_i[127:96];" in mixcolum
    assert "row_hold <= data_i[95:64];" in mixcolum
    assert "row_hold <= data_i[63:32];" in mixcolum
    assert "row_hold <= data_i[31:0];" in mixcolum
    assert "aes_agent_top_output_comb" in aes_top
    assert "output wire [127:0] data_o" in aes_top


def test_combo_bram_top_output_aes_sbox_word_snapshot_replaces_128_bit_sbox_transaction_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_aes_sbox_word_snapshot",
        top_module="aes_top",
    )

    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_aes_sbox_word_snapshot" in aes_sbox
    assert "reg [31:0]    sbox_word;" in aes_sbox
    assert "reg  [127:0]  data_i_var;" not in aes_sbox
    assert "sbox_word <= data_i[127:96];" in aes_sbox
    assert "sbox_word <= data_i[95:64];" in aes_sbox
    assert "sbox_word <= data_i[63:32];" in aes_sbox
    assert "sbox_word <= data_i[31:0];" in aes_sbox


def test_combo_bram_top_output_aes_sbox_half_snapshot_replaces_128_bit_sbox_transaction_snapshot(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_top_key_direct_aes_sbox_half_snapshot",
        top_module="aes_top",
    )

    aes_sbox = (rtl_dir / "aes_sbox.v").read_text(encoding="utf-8")
    assert "aes_agent_aes_sbox_half_snapshot" in aes_sbox
    assert "reg [63:0]    data_half_var;" in aes_sbox
    assert "reg  [127:0]  data_i_var;" not in aes_sbox
    assert "data_i_var" not in aes_sbox
    assert "data_half_var <= data_i[127:64];" in aes_sbox
    assert "data_half_var <= data_i[63:0];" in aes_sbox
    assert "sbox_word <= data_half_var[31:0];" in aes_sbox
    assert "memory_S_mode u_Smode" in (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")


def test_combo_bram_top_output_rcon_comb_replaces_top_rcon_register(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg  [127:0]  data_o,
    output reg           ready_o
);
localparam IDLE=4'b0001, FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
reg [3:0] state;
reg [3:0] cnt;
reg decrypt_i;
reg [3:0] rcon;
wire [127:0] addround_dout;
reg finally_end;
//rcon (round constant)
always @(posedge clk) begin
  if(!rst_n) begin
    rcon <= 0;
  end
  else if( ~decrypt_i ) begin
    case(state)
      IDLE : rcon <= 0;
      FIRST: rcon <= 0;
      MIDDLE: begin
        case(cnt)
          0: rcon <= 1;
          1: rcon <= 2;
          default:rcon <= 0;
        endcase
      end
      FINALLY : rcon <= 10;
      default:;
    endcase
  end
  else if( decrypt_i ) begin
    case(state)
      IDLE : rcon <= 10;
      FIRST: rcon <= 10;
      MIDDLE: begin
        case(cnt)
          0: rcon <= 9;
          1: rcon <= 8;
          default:rcon <= 0;
        endcase
      end
      FINALLY : rcon <= 0;
      default:;
    endcase
  end
end
//key_en needs to start key schedule
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_rcon_comb", top_module="aes_top")

    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    assert "aes_agent_top_rcon_comb" in aes_top
    assert "wire [3:0] rcon = _aes_agent_rcon_value(decrypt_i, state, cnt);" in aes_top
    assert "function [3:0] _aes_agent_rcon_value;" in aes_top
    assert "reg [3:0] rcon" not in aes_top
    assert "rcon <=" not in aes_top
    assert "aes_agent_top_output_comb" in aes_top


def test_combo_bram_top_output_keyextend_word_serial_rewrites_key_output_chain(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg[127:0] key_out
);
reg [3:0] state;
reg [3:0] state_next;
wire [31:0] w0 = key_in[127:96];
wire [31:0] w1 = key_in[95:64];
wire [31:0] w2 = key_in[63:32];
wire [31:0] w3 = key_in[31:0];
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
reg [31:0] shift_wreg;
wire[31:0] norshift_wreg;
always @(*) begin
  case (state)
    6: begin state_next = 7; end
    7: begin state_next = 0; end
    default: state_next = 0;
  endcase
end
assign   norshift_wreg = shift_wreg ^ {rcon,zero} ;
assign   wreg0 = w0 ^ norshift_wreg;
assign   wreg1 = w1 ^ wreg0;
assign   wreg2 = w2 ^ wreg1;
assign   wreg3 = w3 ^ wreg2;
always @(posedge clk) begin
  if(!rst_n) begin
    key_out <= 0;
  end
  else if(state==7) begin
    key_out <= {wreg0,wreg1,wreg2,wreg3};
  end
end
always @(posedge clk) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= state==7;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(candidate_dir, kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_sbox_case_bram_driver_sync_reset_top_output_comb_keyextend_word_serial", top_module="aes_top")

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_word_serial" in key_extend
    assert "{wreg0,wreg1,wreg2,wreg3}" not in key_extend
    assert "wreg0 =" not in key_extend
    assert "key_out[127:96] <= w0 ^ norshift_wreg;" in key_extend
    assert "key_out[95:64] <= w1 ^ key_out[127:96];" in key_extend
    assert "key_out[63:32] <= w2 ^ key_out[95:64];" in key_extend
    assert "key_out[31:0] <= w3 ^ key_out[63:32];" in key_extend
    assert "8: begin" in key_extend
    assert "9: begin" in key_extend
    assert "ready_o <= state==9;" in key_extend


def test_key_extend_subword_slice_update_removes_abcd_mux_without_protocol_change(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg[127:0] key_out
);
reg [3:0] state;
reg [3:0] state_next;
reg [7:0] rcon;
wire [31:0] w0 = key_in[127:96];
wire [31:0] w1 = key_in[95:64];
wire [31:0] w2 = key_in[63:32];
wire [31:0] w3 = key_in[31:0];
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
reg [31:0] shift_wreg;
wire[31:0] norshift_wreg;
reg [7:0] addr;
wire [7:0] mem_out;
reg [7:0] a;
reg [7:0] b;
reg [7:0] c;
reg [7:0] d;
reg [23:0] zero=24'b0;
always @(*) begin
  case (state)
    6: begin state_next = 7; end
    7: begin state_next = 0; end
    default: state_next = 0;
  endcase
end
always @(*) begin
  case (state)
    2: begin a=mem_out; d= shift_wreg[7:0]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; end
    3: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; c= shift_wreg[31:24]; b=mem_out; end
    4: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; b= shift_wreg[23:16]; c=mem_out; end
    5: begin a= shift_wreg[15:8]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; d=mem_out; end
    default: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; end
  endcase
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    shift_wreg <= 0;
  end
  else begin
    shift_wreg <={c,b,a,d};
  end
end
assign   norshift_wreg = shift_wreg ^ {rcon,zero} ;
assign   wreg0 = w0 ^ norshift_wreg;
assign   wreg1 = w1 ^ wreg0;
assign   wreg2 = w2 ^ wreg1;
assign   wreg3 = w3 ^ wreg2;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_out <= 0;
  end
  else if(state==7) begin
    key_out <= {wreg0,wreg1,wreg2,wreg3};
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= state==7;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_extend_subword_slice_update(candidate_dir)

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_subword_slice_update" in key_extend
    assert "reg [7:0] a;" not in key_extend
    assert "reg [7:0] b;" not in key_extend
    assert "reg [7:0] c;" not in key_extend
    assert "reg [7:0] d;" not in key_extend
    assert "shift_wreg <={c,b,a,d};" not in key_extend
    assert "2: shift_wreg[15:8] <= mem_out;" in key_extend
    assert "3: shift_wreg[23:16] <= mem_out;" in key_extend
    assert "4: shift_wreg[31:24] <= mem_out;" in key_extend
    assert "5: shift_wreg[7:0] <= mem_out;" in key_extend
    assert "state_next = 7;" in key_extend
    assert "key_out <= {wreg0,wreg1,wreg2,wreg3};" in key_extend
    assert "ready_o <= state==7;" in key_extend


def test_key_extend_rcon_word_inline_removes_zero_concat_without_protocol_change(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(
    input clk,
    input rst_n,
    input start_i,
    input [3:0] rd_num,
    input [127:0] key_in,
    output reg ready_o,
    output reg[127:0] key_out
);
reg [3:0] state;
reg [3:0] state_next;
reg [7:0] rcon;
wire [31:0] w0 = key_in[127:96];
wire [31:0] w1 = key_in[95:64];
wire [31:0] w2 = key_in[63:32];
wire [31:0] w3 = key_in[31:0];
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
reg [31:0] shift_wreg;
wire[31:0] norshift_wreg;
reg [23:0] zero=24'b0;
always @(rd_num) begin
  case(rd_num)
    0: rcon = 8'h01;
    1: rcon = 8'h02;
    2: rcon = 8'h04;
    3: rcon = 8'h08;
    4: rcon = 8'h10;
    5: rcon = 8'h20;
    6: rcon = 8'h40;
    7: rcon = 8'h80;
    8: rcon = 8'h1b;
    9: rcon = 8'h36;
    default: rcon = 0;
  endcase
end
assign   norshift_wreg = shift_wreg ^ {rcon,zero} ;
assign   wreg0 = w0 ^ norshift_wreg;
assign   wreg1 = w1 ^ wreg0;
assign   wreg2 = w2 ^ wreg1;
assign   wreg3 = w3 ^ wreg2;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    key_out <= 0;
  end
  else if(state==7) begin
    key_out <= {wreg0,wreg1,wreg2,wreg3};
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    ready_o <= 0;
  end
  else begin
    ready_o <= state==7;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_extend_rcon_word_inline(candidate_dir)

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_rcon_word_inline" in key_extend
    assert "wire [31:0] rcon_word;" in key_extend
    assert "function [31:0] _aes_agent_rcon_word;" in key_extend
    assert "assign rcon_word = _aes_agent_rcon_word(rd_num);" in key_extend
    assert "assign   norshift_wreg = shift_wreg ^ rcon_word;" in key_extend
    assert "reg [7:0] rcon;" not in key_extend
    assert "zero=24'b0" not in key_extend
    assert "{rcon,zero}" not in key_extend
    assert "key_out <= {wreg0,wreg1,wreg2,wreg3};" in key_extend
    assert "ready_o <= state==7;" in key_extend


def test_key_extend_state_3bit_reduces_state_width_without_protocol_change(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input start_i, input [3:0] rd_num, input [127:0] key_in, output reg ready_o, output reg[127:0] key_out);
reg [3:0]   state;
reg [3:0]   state_next;
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
always @(*) begin
  case (state)
  0: state_next = start_i ? 1 : 0;
  1: state_next = 2;
  2: state_next = 3;
  3: state_next = 4;
  4: state_next = 5;
  5: state_next = 6;
  6: state_next = 7;
  7: state_next = 0;
  default: state_next = 0;
  endcase
end
always @(posedge clk or negedge rst_n) begin if(!rst_n) state <= 0; else state <= state_next; end
always @(posedge clk or negedge rst_n) begin if(!rst_n) key_out <= 0; else if(state==7) key_out <= {wreg0,wreg1,wreg2,wreg3}; end
always @(posedge clk or negedge rst_n) begin if(!rst_n) ready_o <= 0; else ready_o <= state==7; end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_key_extend_state_3bit(candidate_dir)

    key_extend = (rtl_dir / "key_extend.v").read_text(encoding="utf-8")
    assert "aes_agent_key_extend_state_3bit" in key_extend
    assert "reg [2:0]   state;" in key_extend
    assert "reg [2:0]   state_next;" in key_extend
    assert "reg [3:0]   state;" not in key_extend
    assert "reg [3:0]   state_next;" not in key_extend
    assert "key_out <= {wreg0,wreg1,wreg2,wreg3};" in key_extend
    assert "ready_o <= state==7;" in key_extend


def test_raw_area_winner_combo_can_add_keyextend_subword_slice_update(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "key_extend.v").write_text(
        """
module key_extend(input clk, input rst_n, input start_i, input [3:0] rd_num, input [127:0] key_in, output reg ready_o, output reg[127:0] key_out);
reg [3:0] state;
reg [3:0] state_next;
reg [7:0] rcon;
wire [31:0] w0 = key_in[127:96];
wire [31:0] w1 = key_in[95:64];
wire [31:0] w2 = key_in[63:32];
wire [31:0] w3 = key_in[31:0];
wire [31:0] wreg0;
wire [31:0] wreg1;
wire [31:0] wreg2;
wire [31:0] wreg3;
reg [31:0] shift_wreg;
wire[31:0] norshift_wreg;
reg [7:0] addr;
wire [7:0] mem_out;
reg [7:0] a;
reg [7:0] b;
reg [7:0] c;
reg [7:0] d;
reg [23:0] zero=24'b0;
always @(*) begin case (state) 6: begin state_next = 7; end 7: begin state_next = 0; end default: state_next = 0; endcase end
always @(*) begin case (state) 2: begin a=mem_out; d= shift_wreg[7:0]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; end 3: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; c= shift_wreg[31:24]; b=mem_out; end 4: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; b= shift_wreg[23:16]; c=mem_out; end 5: begin a= shift_wreg[15:8]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; d=mem_out; end default: begin d= shift_wreg[7:0]; a= shift_wreg[15:8]; b= shift_wreg[23:16]; c= shift_wreg[31:24]; end endcase end
always @(posedge clk or negedge rst_n) begin if(!rst_n) begin shift_wreg <= 0; end else begin shift_wreg <={c,b,a,d}; end end
assign norshift_wreg = shift_wreg ^ {rcon,zero};
assign wreg0 = w0 ^ norshift_wreg;
assign wreg1 = w1 ^ wreg0;
assign wreg2 = w2 ^ wreg1;
assign wreg3 = w3 ^ wreg2;
always @(posedge clk or negedge rst_n) begin if(!rst_n) begin key_out <= 0; end else if(state==7) begin key_out <= {wreg0,wreg1,wreg2,wreg3}; end end
always @(posedge clk or negedge rst_n) begin if(!rst_n) begin ready_o <= 0; end else begin ready_o <= state==7; end end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_combo_area_candidate(
        candidate_dir,
        kind="combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct_key_memory_feedback_prune_aes_sbox_final_word_comb_keyextend_subword_slice_update",
        top_module="aes_top",
    )

    assert "aes_agent_key_extend_subword_slice_update" in (rtl_dir / "key_extend.v").read_text(encoding="utf-8")


def test_architecture_min_area_bram_serial_core_applies_high_latency_structural_combo(tmp_path):
    candidate_dir = tmp_path / "candidate"
    rtl_dir = _write_sbox_mode_combo_fixture(candidate_dir)
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top(
    input clk,
    input rst_n,
    input start_i,
    input decrypt,
    input [127:0] data_in,
    input [127:0] key_in,
    output reg [127:0] data_o,
    output reg ready_o
);
wire [127:0] addround_dout;
reg finally_end;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin
    data_o  <= 0;
    ready_o <= 0;
  end
  else if(finally_end) begin
    data_o  <= addround_dout ;
    ready_o <= finally_end;
  end
  else begin
    ready_o <= 0;
  end
end
endmodule
""",
        encoding="utf-8",
    )

    assert aes_agent._apply_architecture_area_candidate(
        candidate_dir,
        kind="min_area_bram_serial_core",
        top_module="aes_top",
    )

    mixcolum = (rtl_dir / "mixcolum.v").read_text(encoding="utf-8")
    aes_top = (rtl_dir / "aes_top.v").read_text(encoding="utf-8")
    sbox_word = (rtl_dir / "sbox_word.v").read_text(encoding="utf-8")
    architecture_note = (candidate_dir / "architecture_plan.md").read_text(encoding="utf-8")
    assert "aes_agent_mixcolumns_byte_serial_real" in mixcolum
    assert "memory_S_mode" in sbox_word
    assert "aes_agent_top_output_comb" in aes_top
    assert "architecture tier" in architecture_note
    assert "latency" in architecture_note


def test_latency_metrics_are_extracted_from_differential_sim_log(tmp_path):
    log_path = tmp_path / "vivado_sim.log"
    log_path.write_text(
        "\n".join(
            [
                "AES_AGENT_LATENCY decrypt=0 candidate=42 golden=31",
                "AES_AGENT_LATENCY decrypt=1 candidate=45 golden=33",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    metrics = aes_agent._latency_metrics_from_sim_log(log_path)

    assert metrics == {
        "latency_cycles": 45,
        "golden_latency_cycles": 33,
        "latency_delta_cycles": 12,
    }


def test_cross_run_implementation_ledger_collects_historical_pareto(tmp_path):
    runs_dir = tmp_path / "runs"
    first = runs_dir / "20260101-000000"
    second = runs_dir / "20260102-000000"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "baseline",
                        "candidate_tier": "baseline",
                        "metrics": {"lut": 1213, "ff": 1751, "bram": 0, "latency_cycles": 1004, "wns_ns": 1.254, "power_w": 0.094, "ppa_evidence_level": "ooc_implementation"},
                        "score": 1.0,
                    },
                    {
                        "name": "controller_old_best",
                        "candidate_tier": "rtl_structural",
                        "metrics": {"lut": 1033, "ff": 1182, "bram": 1, "latency_cycles": 1003, "wns_ns": 0.55, "power_w": 0.089, "ppa_evidence_level": "ooc_implementation"},
                        "score": 0.875,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (second / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "controller_architecture",
                        "candidate_tier": "architecture",
                        "metrics": {"lut": 1058, "ff": 1314, "bram": 1, "latency_cycles": 1221, "wns_ns": 2.845, "power_w": 0.087, "ppa_evidence_level": "ooc_implementation"},
                        "score": 0.934,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    ledger = aes_agent._cross_run_implementation_ledger(runs_dir, current_run_dir=second)

    assert ledger["best_overall"]["name"] == "controller_old_best"
    assert ledger["best_by_tier"]["architecture"]["name"] == "controller_architecture"
    assert ledger["best_by_resource_mode"]["bram_tradeoff"]["name"] == "controller_old_best"
    assert ledger["best_by_resource_mode_weighted"]["bram_tradeoff"]["name"] == "controller_old_best"
    assert ledger["current_run"] == str(second)


def test_cross_run_implementation_ledger_preserves_candidate_factors(tmp_path):
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "20260101-000000"
    run_dir.mkdir(parents=True)
    (run_dir / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "controller_combo_mixcolumns_invshiftrow",
                        "candidate_tier": "rtl_structural",
                        "direction_id": "combo_mixcolumns_invshiftrow",
                        "optimization_type": "combo",
                        "factors": ["mixcolumns_byte_serial", "invshiftrow_comb"],
                        "score": 0.82,
                        "metrics": {
                            "lut": 1100,
                            "ff": 900,
                            "bram": 0,
                            "latency_cycles": 1003,
                            "wns_ns": 0.4,
                            "power_w": 0.091,
                            "ppa_evidence_level": "ooc_implementation",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    ledger = aes_agent._cross_run_implementation_ledger(runs_dir, current_run_dir=run_dir)

    assert ledger["records"][0]["factors"] == ["mixcolumns_byte_serial", "invshiftrow_comb"]
    assert ledger["records"][0]["direction_id"] == "combo_mixcolumns_invshiftrow"


def test_cross_run_implementation_ledger_separates_weighted_and_raw_resource_mode_winners(tmp_path):
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "20260101-000000"
    run_dir.mkdir(parents=True)
    (run_dir / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "controller_weighted_no_bram",
                        "candidate_tier": "rtl_structural",
                        "score": 0.84,
                        "metrics": {"lut": 1179, "ff": 1070, "bram": 0.0, "latency_cycles": 1003, "wns_ns": 0.4, "power_w": 0.091, "ppa_evidence_level": "ooc_implementation"},
                    },
                    {
                        "name": "controller_raw_area_no_bram",
                        "candidate_tier": "rtl_structural",
                        "score": 0.85,
                        "metrics": {"lut": 1239, "ff": 941, "bram": 0.0, "latency_cycles": 1003, "wns_ns": 0.7, "power_w": 0.097, "ppa_evidence_level": "ooc_implementation"},
                    },
                    {
                        "name": "baseline",
                        "candidate_tier": "baseline",
                        "score": 1.0,
                        "metrics": {"lut": 1213, "ff": 1751, "bram": 0.0, "latency_cycles": 1004, "wns_ns": 1.2, "power_w": 0.094, "ppa_evidence_level": "ooc_implementation"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    ledger = aes_agent._cross_run_implementation_ledger(runs_dir, current_run_dir=run_dir)

    assert ledger["best_by_resource_mode_weighted"]["no_bram"]["name"] == "controller_weighted_no_bram"
    assert ledger["best_by_resource_mode"]["no_bram"]["name"] == "controller_raw_area_no_bram"


def test_cross_run_implementation_ledger_reports_raw_area_scenario_hint(tmp_path):
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "20260101-000000"
    run_dir.mkdir(parents=True)
    (run_dir / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "controller_weighted_no_bram",
                        "candidate_tier": "rtl_structural",
                        "score": 0.838,
                        "metrics": {"lut": 1169, "ff": 1038, "bram": 0.0, "latency_cycles": 1003, "wns_ns": 0.7, "power_w": 0.091, "ppa_evidence_level": "ooc_implementation"},
                    },
                    {
                        "name": "controller_serial_raw_area_no_bram",
                        "candidate_tier": "rtl_structural",
                        "score": 0.849,
                        "metrics": {"lut": 1167, "ff": 1035, "bram": 0.0, "latency_cycles": 1111, "wns_ns": 1.2, "power_w": 0.089, "ppa_evidence_level": "ooc_implementation"},
                    },
                    {
                        "name": "baseline",
                        "candidate_tier": "baseline",
                        "score": 1.0,
                        "metrics": {"lut": 1213, "ff": 1751, "bram": 0.0, "latency_cycles": 1004, "wns_ns": 1.2, "power_w": 0.094, "ppa_evidence_level": "ooc_implementation"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    ledger = aes_agent._cross_run_implementation_ledger(runs_dir, current_run_dir=run_dir)
    recommendation = aes_agent._recommendation_markdown(
        {
            "ranked": [
                {
                    "name": "controller_weighted_no_bram",
                    "score": 0.838,
                    "candidate_tier": "rtl_structural",
                    "metrics": {"lut": 1169, "ff": 1038, "bram": 0.0, "latency_cycles": 1003, "power_w": 0.091},
                }
            ]
        },
        ledger=ledger,
    )

    assert ledger["next_scenario_hint"]["recommended_mode"] == "raw_area_min_throughput"
    assert "Raw-area divergence" in recommendation
    assert "raw-area/min-throughput" in recommendation


def test_cross_run_implementation_ledger_rejects_fake_implementation_without_evidence_level(tmp_path):
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "20260101-000000"
    run_dir.mkdir(parents=True)
    (run_dir / "implementation_ppa_summary.json").write_text(
        json.dumps(
            {
                "ranked": [
                    {
                        "name": "llm_low_power",
                        "candidate_tier": "rtl_structural",
                        "metrics": {"lut": 90, "ff": 80, "bram": 0, "latency_cycles": 1, "wns_ns": 0.5, "power_w": 0.07, "ppa_level": "implementation"},
                        "score": 0.1,
                    },
                    {
                        "name": "controller_real",
                        "candidate_tier": "rtl_structural",
                        "metrics": {"lut": 1033, "ff": 1182, "bram": 1, "latency_cycles": 1003, "wns_ns": 0.55, "power_w": 0.089, "ppa_evidence_level": "ooc_implementation"},
                        "score": 0.9,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    ledger = aes_agent._cross_run_implementation_ledger(runs_dir, current_run_dir=run_dir)

    assert ledger["best_overall"]["name"] == "controller_real"
    assert all(item["name"] != "llm_low_power" for item in ledger["records"])


def test_default_candidate_metadata_marks_output_prune_candidates_structural():
    assert aes_agent._default_candidate_metadata("controller_bramdrv_top_output_comb")["candidate_tier"] == "rtl_structural"
    assert aes_agent._default_candidate_metadata("controller_bramdrv_invshiftrow_out_comb")["candidate_tier"] == "rtl_structural"


def test_default_candidate_metadata_marks_min_area_serial_core_architecture():
    metadata = aes_agent._default_candidate_metadata("controller_min_area_bram_serial_core")

    assert metadata["candidate_tier"] == "architecture"
    assert "architecture" in metadata["structural_change_summary"].lower()


def test_aes_agent_retries_candidate_proposal_after_materiality_rejection(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    proposal_prompts = []

    class RetryCandidateProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                proposal_prompts.append(content)
                if len(proposal_prompts) == 1:
                    return '{"candidates":[{"name":"marker_only","files":[{"path":"rtl/new_marker.v","content":"module new_marker; endmodule\\n"}]}]}'
                return '{"candidates":[{"name":"xdc_low_power","files":[{"path":"constraints/aes_top.xdc","content":"create_clock -period 12 [get_ports clk]\\n"}],"rationale":"Relax clock for low-power implementation strategy.","expected_ppa_effect":{"power":"decrease","area":"same","latency":"same"},"risk_notes":"Lower Fmax target."}]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=RetryCandidateProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    propose = [step for step in passport["steps"] if step["stage"] == "propose_candidates"][0]

    assert len(proposal_prompts) == 2
    assert "Candidate did not modify any existing RTL or constraint artifact used by the design." in proposal_prompts[1]
    assert propose["status"] == "passed_with_retries"
    assert propose["metrics"]["proposal_attempts"] == 2
    assert propose["metrics"]["accepted_candidates"] == 1
    assert "candidates/xdc_low_power" in propose["outputs"]
    assert (run_dir / "llm_outputs" / "candidate_proposals_attempt_0.raw.txt").exists()
    assert (run_dir / "llm_outputs" / "candidate_proposals_attempt_1.raw.txt").exists()


def test_aes_agent_falls_back_when_candidate_proposal_llm_is_empty(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    class EmptyCandidateProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                raise RuntimeError("Model returned an empty response.")
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=EmptyCandidateProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    propose = [step for step in passport["steps"] if step["stage"] == "propose_candidates"][0]

    assert record["final_status"] == "completed"
    assert propose["status"] == "passed_with_controller_fallback"
    assert propose["failure_class"] == "artifact_validation"
    assert propose["metrics"]["proposal_attempts"] == 3
    assert propose["metrics"]["controller_candidates"] == 2
    assert (run_dir / "llm_outputs" / "candidate_proposals_attempt_0.raw.txt").exists()


def test_aes_agent_times_out_hung_candidate_llm_and_uses_controller_candidates(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)
    synth_calls = []

    class HungCandidateProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_CANDIDATES" in content:
                time.sleep(60)
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=HungCandidateProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _recording_success_synth(candidate_dir, synth_calls),
        llm_timeout_sec=0.01,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    propose = [step for step in passport["steps"] if step["stage"] == "propose_candidates"][0]

    assert record["final_status"] == "completed"
    assert propose["status"] == "passed_with_controller_fallback"
    assert "timed out" in (run_dir / "llm_outputs" / "candidate_proposals_attempt_0.raw.txt").read_text(encoding="utf-8")
    assert "controller_strategy_power" in synth_calls


def test_aes_agent_uses_fallback_testbench_when_llm_returns_invalid_json(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    class BadTestProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_TESTBENCH" in content:
                return '{"files":[{"path":"tb/generated/tb_aes_agent.sv","content":"unterminated]}'
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=BadTestProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    generate_tests = [step for step in passport["steps"] if step["stage"] == "generate_tests"][0]

    assert record["final_status"] == "completed"
    assert (run_dir / "llm_outputs" / "testbench.raw.txt").exists()
    assert (run_dir / "tb" / "generated" / "tb_aes_agent.sv").exists()
    assert generate_tests["status"] == "passed_with_fallback"
    assert generate_tests["failure_class"] == "artifact_validation"


def test_aes_agent_uses_fallback_testbench_when_llm_response_is_empty(tmp_path):
    config_path = _make_project(tmp_path)
    config = load_project_config(config_path)

    class EmptyTestProvider(MockAesProvider):
        def complete(self, messages, *, temperature=0.1):
            content = "\n".join(message["content"] for message in messages)
            if "AES_AGENT_TESTBENCH" in content:
                raise RuntimeError("Model returned an empty response.")
            return super().complete(messages, temperature=temperature)

    record = AESAgentController(
        config=config,
        provider=EmptyTestProvider(),
        sim_runner=lambda candidate_dir, script_path, executable: VivadoRunResult(
            True, "vivado sim", candidate_dir / "vivado_sim.log", "PASS\n", "", 0
        ),
        synth_runner=lambda candidate_dir, script_path, executable: _fake_success_synth(candidate_dir),
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    generate_tests = [step for step in passport["steps"] if step["stage"] == "generate_tests"][0]

    assert record["final_status"] == "completed"
    assert (run_dir / "llm_outputs" / "testbench.raw.txt").read_text(encoding="utf-8").startswith("LLM testbench failed")
    assert generate_tests["status"] == "passed_with_fallback"
    assert generate_tests["failure_class"] == "artifact_validation"


def _write_sbox_mode_combo_fixture(candidate_dir):
    rtl_dir = candidate_dir / "rtl"
    rtl_dir.mkdir(parents=True)
    (rtl_dir / "mixcolum.v").write_text("module  mixcolum(); assign b0 = mbyte(a,b,c,d); endmodule\n", encoding="utf-8")
    (rtl_dir / "invshiftrow.v").write_text("module invshiftrow; endmodule\n", encoding="utf-8")
    (rtl_dir / "aes_top.v").write_text(
        """
module aes_top;
reg             invshiftrow_en    ;
reg   [127:0]   invshiftrow_data  ;
wire [127:0]    sbox_dout;
wire [127:0]    addround_dout;
wire [127:0]    mixcolum_dout;
reg             decrypt_i;
reg [3:0]       state;
localparam FIRST=4'b0010, MIDDLE=4'b0100, FINALLY=4'b1000;
wire            sbox_ready;
wire            addround_ready;
wire            mixcolum_ready;
always @(posedge clk or negedge rst_n) begin
  if(!rst_n) begin invshiftrow_en <= 0; invshiftrow_data <= 0; end
  else if( ~decrypt_i )begin invshiftrow_en <= sbox_ready ; invshiftrow_data <= sbox_dout ; end
  else if(decrypt_i) begin
      if(state==FIRST ) begin invshiftrow_en <= addround_ready; invshiftrow_data <= addround_dout; end
      else if(state==MIDDLE ||state==FINALLY) begin invshiftrow_en <= mixcolum_ready; invshiftrow_data <= mixcolum_dout; end
  end
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "key_extend.v").write_text(
        "module key_extend(input clk, input rst_n, input [127:0] key_in); reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin w0 <= 0; w1 <= 0; w2 <= 0; w3 <= 0; end else begin w3 <= key_in[31:0]; w2 <= key_in[63:32]; w1 <= key_in[95:64]; w0 <= key_in[127:96]; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "aes_sbox.v").write_text(
        "module aes_sbox(input clk, input rst_n, input start_i, input [127:0] data_i); reg [127:0] data_i_var; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin data_i_var <= 0; end else if(start_i) begin data_i_var <= data_i; end end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "sbox_word.v").write_text(
        """
module sbox_word(input clk, input rst_n, input start_i, input decrypt_i, input [31:0] data_i, output reg [31:0] data_o, output reg ready_o);
reg [2:0] state;
reg [7:0] byte_0; reg [7:0] byte_1; reg [7:0] byte_2; reg [7:0] byte_3;
reg [7:0] addr_s;
reg [7:0] addr_sinv;
wire [7:0] mem_out_s;
wire [7:0] mem_out_sinv;
memory_S_inv   u_Sinv(.clk(clk),.rst_n(rst_n), .addr(addr_sinv) , .mem_out(mem_out_sinv));
memory_S   u_S(.clk(clk),.rst_n(rst_n), .addr(addr_s) , .mem_out(mem_out_s));
always@(posedge clk or negedge rst_n) begin
 if(!rst_n) begin byte_0 <= 0; byte_1 <= 0; byte_2 <= 0; byte_3 <= 0; end
 else begin byte_0 <= data_i[7:0]; byte_1 <= data_i[15:8]; byte_2 <= data_i[23:16]; byte_3 <= data_i[31:24]; end
end
always @(*) begin
  case (state)
  1: begin
    if(decrypt_i) begin addr_sinv=byte_0; addr_s=0; end
    else begin addr_s=byte_0; addr_sinv=0; end
  end
  default: begin addr_s=0; addr_sinv=0; end
  endcase
end
always @(*) begin
  case (state)
  2: begin
    if(decrypt_i) begin data_o[7:0]=mem_out_sinv; end
    else begin data_o[7:0]=mem_out_s; end
  end
  default: data_o = data_o;
  endcase
end
endmodule
""",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S.v").write_text(
        "module memory_S(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h63; int_mem_i[8'h01] <= 8'h7c; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )
    (rtl_dir / "memory_S_inv.v").write_text(
        "module memory_S_inv(input clk, input rst_n, input [7:0] addr, output reg [7:0] mem_out); reg [7:0] int_mem_i [255:0]; always @(posedge clk or negedge rst_n) begin if(!rst_n) begin int_mem_i[8'h00] <= 8'h52; int_mem_i[8'h01] <= 8'h09; end else mem_out <= int_mem_i[addr]; end endmodule\n",
        encoding="utf-8",
    )
    return rtl_dir


def _make_project(tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "aes_top.v").write_text(
        """
module aes_top(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output [127:0] data_o,
  output ready_o
);
endmodule
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (project_dir / "tb" / "baseline" / "aes_top_tb.v").write_text("module aes_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "aes_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: aes-optimize
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
  constraints_dir: constraints
toolchain:
  primary: vivado
  vivado:
    executable: vivado
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: low_power
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    power: 0.50
    area: 0.30
    latency: 0.20
agent:
  max_candidates: 3
  max_repair_rounds: 2
flow:
  mode: autonomous_agent
llm:
  provider: mock
eda:
  simulator: vivado_xsim
  synthesizer: vivado
""".strip(),
        encoding="utf-8",
    )
    return config_path


def _prepare_next_stage_structural_baseline(config_path):
    project_dir = config_path.parent
    fixture_dir = project_dir / "_next_stage_fixture"
    fixture_rtl = _write_sbox_mode_combo_fixture(fixture_dir)
    _write_key_schedule_candidate_fixture(fixture_rtl)
    baseline = project_dir / "rtl" / "baseline"
    for path in fixture_rtl.iterdir():
        if path.is_file():
            (baseline / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  max_candidates: 3", "  max_candidates: 4")
    text = text.replace(
        "clock_period_ns: 10.0",
        "clock_period_ns: 10.0\n    implementation:\n      enabled: true\n      top_k: 1",
    )
    text += """
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: nobram_key_schedule_valid_hold_microarch
      kind: nobram_key_schedule_valid_hold_microarch
      tier: rtl_structural
      optimization_type: key_schedule_valid_hold_microarchitecture
      direction_id: nobram_key_schedule_valid_hold_microarch
    - name: nobram_sbox_key_schedule_mode_share
      kind: nobram_sbox_key_schedule_mode_share
      tier: rtl_structural
      optimization_type: sbox_key_schedule_mode_share
      direction_id: nobram_sbox_key_schedule_mode_share
"""
    config_path.write_text(text, encoding="utf-8")


def _fake_success_synth(candidate_dir):
    reports = candidate_dir / "reports"
    reports.mkdir(exist_ok=True)
    (reports / "utilization.rpt").write_text("| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n", encoding="utf-8")
    (reports / "timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
    (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.100\n", encoding="utf-8")
    log_path = candidate_dir / "vivado.log"
    log_path.write_text("synth ok\n", encoding="utf-8")
    return VivadoRunResult(True, "vivado synth", log_path, "synth ok\n", "", 0)


def _recording_success_synth(candidate_dir, calls):
    calls.append(candidate_dir.name)
    return _fake_success_synth(candidate_dir)
