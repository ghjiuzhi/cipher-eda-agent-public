from __future__ import annotations

AES_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _gf_mul(a: int, b: int) -> int:
    result = 0
    for _ in range(8):
        if b & 1:
            result ^= a
        carry = a & 0x80
        a = (a << 1) & 0xFF
        if carry:
            a ^= 0x1B
        b >>= 1
    return result


def _gf_pow(a: int, exponent: int) -> int:
    result = 1
    base = a
    while exponent:
        if exponent & 1:
            result = _gf_mul(result, base)
        base = _gf_mul(base, base)
        exponent >>= 1
    return result


def _rotl8(value: int, amount: int) -> int:
    return ((value << amount) | (value >> (8 - amount))) & 0xFF


def _build_sbox() -> list[int]:
    table: list[int] = []
    for value in range(256):
        inv = 0 if value == 0 else _gf_pow(value, 254)
        table.append((inv ^ _rotl8(inv, 1) ^ _rotl8(inv, 2) ^ _rotl8(inv, 3) ^ _rotl8(inv, 4) ^ 0x63) & 0xFF)
    return table


AES_SBOX = _build_sbox()
AES_INV_SBOX = [0] * 256
for _index, _value in enumerate(AES_SBOX):
    AES_INV_SBOX[_value] = _index


def _int_to_bytes(value: int) -> list[int]:
    return [(value >> (8 * (15 - index))) & 0xFF for index in range(16)]


def _bytes_to_int(values: list[int]) -> int:
    result = 0
    for value in values:
        result = (result << 8) | (value & 0xFF)
    return result


def _xor_state(left: list[int], right: list[int]) -> list[int]:
    return [(a ^ b) & 0xFF for a, b in zip(left, right)]


def _shift_rows(state: list[int]) -> list[int]:
    return [
        state[0],
        state[5],
        state[10],
        state[15],
        state[4],
        state[9],
        state[14],
        state[3],
        state[8],
        state[13],
        state[2],
        state[7],
        state[12],
        state[1],
        state[6],
        state[11],
    ]


def _inv_shift_rows(state: list[int]) -> list[int]:
    return [
        state[0],
        state[13],
        state[10],
        state[7],
        state[4],
        state[1],
        state[14],
        state[11],
        state[8],
        state[5],
        state[2],
        state[15],
        state[12],
        state[9],
        state[6],
        state[3],
    ]


def _mix_columns(state: list[int]) -> list[int]:
    out = [0] * 16
    for col in range(4):
        base = col * 4
        a0, a1, a2, a3 = state[base : base + 4]
        out[base + 0] = _gf_mul(a0, 2) ^ _gf_mul(a1, 3) ^ a2 ^ a3
        out[base + 1] = a0 ^ _gf_mul(a1, 2) ^ _gf_mul(a2, 3) ^ a3
        out[base + 2] = a0 ^ a1 ^ _gf_mul(a2, 2) ^ _gf_mul(a3, 3)
        out[base + 3] = _gf_mul(a0, 3) ^ a1 ^ a2 ^ _gf_mul(a3, 2)
    return [value & 0xFF for value in out]


def _inv_mix_columns(state: list[int]) -> list[int]:
    out = [0] * 16
    for col in range(4):
        base = col * 4
        a0, a1, a2, a3 = state[base : base + 4]
        out[base + 0] = _gf_mul(a0, 14) ^ _gf_mul(a1, 11) ^ _gf_mul(a2, 13) ^ _gf_mul(a3, 9)
        out[base + 1] = _gf_mul(a0, 9) ^ _gf_mul(a1, 14) ^ _gf_mul(a2, 11) ^ _gf_mul(a3, 13)
        out[base + 2] = _gf_mul(a0, 13) ^ _gf_mul(a1, 9) ^ _gf_mul(a2, 14) ^ _gf_mul(a3, 11)
        out[base + 3] = _gf_mul(a0, 11) ^ _gf_mul(a1, 13) ^ _gf_mul(a2, 9) ^ _gf_mul(a3, 14)
    return [value & 0xFF for value in out]


def _expand_key(key: int) -> list[list[int]]:
    key_bytes = _int_to_bytes(key)
    words = [key_bytes[index * 4 : index * 4 + 4] for index in range(4)]
    for index in range(4, 44):
        temp = list(words[index - 1])
        if index % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [AES_SBOX[value] for value in temp]
            temp[0] ^= AES_RCON[index // 4 - 1]
        words.append([a ^ b for a, b in zip(words[index - 4], temp)])
    return [sum(words[index * 4 : index * 4 + 4], []) for index in range(11)]


def aes128_encrypt_block(block: int, key: int) -> int:
    round_keys = _expand_key(key)
    state = _xor_state(_int_to_bytes(block), round_keys[0])
    for round_index in range(1, 10):
        state = [AES_SBOX[value] for value in state]
        state = _shift_rows(state)
        state = _mix_columns(state)
        state = _xor_state(state, round_keys[round_index])
    state = [AES_SBOX[value] for value in state]
    state = _shift_rows(state)
    state = _xor_state(state, round_keys[10])
    return _bytes_to_int(state)


def aes128_decrypt_block(block: int, key: int) -> int:
    round_keys = _expand_key(key)
    state = _xor_state(_int_to_bytes(block), round_keys[10])
    for round_index in range(9, 0, -1):
        state = _inv_shift_rows(state)
        state = [AES_INV_SBOX[value] for value in state]
        state = _xor_state(state, round_keys[round_index])
        state = _inv_mix_columns(state)
    state = _inv_shift_rows(state)
    state = [AES_INV_SBOX[value] for value in state]
    state = _xor_state(state, round_keys[0])
    return _bytes_to_int(state)


def render_from_scratch_aes_top(*, top_module: str = "aes_top") -> str:
    rks = [_round_key_expression(index) for index in range(11)]
    round_key_assignments = "\n".join(f"          round_key[{index}] <= {expr};" for index, expr in enumerate(rks))
    return f"""// Deterministic from-scratch AES-128 iterative core generated by ICer.
// It preserves the aes_top transaction interface and does not instantiate baseline RTL modules.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  reg [127:0] state_reg;
  reg [127:0] round_key [0:10];
  reg [3:0] round_idx;
  reg busy;
  reg decrypt_reg;
  reg start_in;
  reg start_en;

{_verilog_common_functions()}

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      busy <= 1'b0;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      if (!busy) begin
        if (start_en) begin
{round_key_assignments}
          decrypt_reg <= decrypt;
          busy <= 1'b1;
          if (decrypt) begin
            state_reg <= data_in ^ {rks[10]};
            round_idx <= 4'd9;
          end else begin
            state_reg <= data_in ^ key_in;
            round_idx <= 4'd1;
          end
        end
      end else if (decrypt_reg) begin
        if (round_idx != 4'd0) begin
          state_reg <= aes_decrypt_round(state_reg, round_key[round_idx]);
          round_idx <= round_idx - 4'd1;
        end else begin
          data_o <= aes_decrypt_final(state_reg, round_key[0]);
          ready_o <= 1'b1;
          busy <= 1'b0;
        end
      end else begin
        if (round_idx < 4'd10) begin
          state_reg <= aes_encrypt_round(state_reg, round_key[round_idx]);
          round_idx <= round_idx + 4'd1;
        end else begin
          data_o <= aes_encrypt_final(state_reg, round_key[10]);
          ready_o <= 1'b1;
          busy <= 1'b0;
        end
      end
    end
  end
endmodule
"""


def render_from_scratch_aes_keyseq_top(*, top_module: str = "aes_top") -> str:
    return f"""// Deterministic from-scratch AES-128 key-sequential iterative core generated by ICer.
// It preserves the aes_top transaction interface and builds round keys sequentially to reduce key schedule S-box replication.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 2'd0;
  localparam PHASE_KEYGEN = 2'd1;
  localparam PHASE_RUN = 2'd2;

  reg [127:0] state_reg;
  reg [127:0] round_key [0:10];
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [1:0] phase;
  reg decrypt_reg;
  reg start_in;
  reg start_en;

{_verilog_common_functions()}
{_verilog_keyseq_functions()}

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      phase <= PHASE_IDLE;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            round_key[0] <= key_in;
            state_reg <= data_in;
            key_build_idx <= 4'd0;
            decrypt_reg <= decrypt;
            phase <= PHASE_KEYGEN;
          end
        end
        PHASE_KEYGEN: begin
          round_key[key_build_idx + 4'd1] <= key_next(round_key[key_build_idx], key_rcon_for_index(key_build_idx));
          if (key_build_idx == 4'd9) begin
            phase <= PHASE_RUN;
            if (decrypt_reg) begin
              state_reg <= state_reg ^ key_next(round_key[key_build_idx], key_rcon_for_index(key_build_idx));
              round_idx <= 4'd9;
            end else begin
              state_reg <= state_reg ^ round_key[0];
              round_idx <= 4'd1;
            end
          end else begin
            key_build_idx <= key_build_idx + 4'd1;
          end
        end
        PHASE_RUN: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_decrypt_round(state_reg, round_key[round_idx]);
              round_idx <= round_idx - 4'd1;
            end else begin
              data_o <= aes_decrypt_final(state_reg, round_key[0]);
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_encrypt_round(state_reg, round_key[round_idx]);
              round_idx <= round_idx + 4'd1;
            end else begin
              data_o <= aes_encrypt_final(state_reg, round_key[10]);
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_wordserial_top(*, top_module: str = "aes_top") -> str:
    return f"""// Deterministic from-scratch AES-128 word-serial S-box core generated by ICer.
// It preserves the aes_top transaction interface, builds round keys sequentially, and serializes datapath SubBytes by 32-bit word.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 3'd0;
  localparam PHASE_KEYGEN = 3'd1;
  localparam PHASE_SUBBYTES = 3'd2;
  localparam PHASE_ROUND = 3'd3;

  reg [127:0] state_reg;
  reg [127:0] sub_state;
  reg [127:0] round_key [0:10];
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [2:0] phase;
  reg [1:0] sub_word_idx;
  reg decrypt_reg;
  reg start_in;
  reg start_en;
  wire [127:0] sub_input;

{_verilog_common_functions()}
{_verilog_keyseq_functions()}
{_verilog_wordserial_functions()}

  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      sub_state <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      phase <= PHASE_IDLE;
      sub_word_idx <= 2'd0;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            round_key[0] <= key_in;
            state_reg <= data_in;
            key_build_idx <= 4'd0;
            decrypt_reg <= decrypt;
            phase <= PHASE_KEYGEN;
          end
        end
        PHASE_KEYGEN: begin
          round_key[key_build_idx + 4'd1] <= key_next(round_key[key_build_idx], key_rcon_for_index(key_build_idx));
          if (key_build_idx == 4'd9) begin
            if (decrypt_reg) begin
              state_reg <= state_reg ^ key_next(round_key[key_build_idx], key_rcon_for_index(key_build_idx));
              round_idx <= 4'd9;
            end else begin
              state_reg <= state_reg ^ round_key[0];
              round_idx <= 4'd1;
            end
            sub_word_idx <= 2'd0;
            phase <= PHASE_SUBBYTES;
          end else begin
            key_build_idx <= key_build_idx + 4'd1;
          end
        end
        PHASE_SUBBYTES: begin
          case (sub_word_idx)
            2'd0: sub_state[127:96] <= sbox_word32(sub_input[127:96], decrypt_reg);
            2'd1: sub_state[95:64] <= sbox_word32(sub_input[95:64], decrypt_reg);
            2'd2: sub_state[63:32] <= sbox_word32(sub_input[63:32], decrypt_reg);
            2'd3: sub_state[31:0] <= sbox_word32(sub_input[31:0], decrypt_reg);
          endcase
          if (sub_word_idx == 2'd3) begin
            sub_word_idx <= 2'd0;
            phase <= PHASE_ROUND;
          end else begin
            sub_word_idx <= sub_word_idx + 2'd1;
          end
        end
        PHASE_ROUND: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_inv_mix_columns(sub_state ^ round_key[round_idx]);
              round_idx <= round_idx - 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              data_o <= sub_state ^ round_key[0];
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_mix_columns(aes_shift_rows(sub_state)) ^ round_key[round_idx];
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ round_key[10];
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_rolling_key_top(*, top_module: str = "aes_top") -> str:
    return f"""// Deterministic from-scratch AES-128 rolling-key iterative core generated by ICer.
// It preserves the aes_top transaction interface and keeps only one 128-bit round key live at a time.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 2'd0;
  localparam PHASE_DEC_INIT = 2'd1;
  localparam PHASE_DEC_KEY = 2'd2;
  localparam PHASE_RUN = 2'd3;

  reg [127:0] state_reg;
  reg [127:0] current_key;
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [1:0] phase;
  reg decrypt_reg;
  reg start_in;
  reg start_en;

{_verilog_common_functions()}
{_verilog_keyseq_functions()}
{_verilog_keyprev_function()}

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      current_key <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      phase <= PHASE_IDLE;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            current_key <= key_in;
            decrypt_reg <= decrypt;
            if (decrypt) begin
              state_reg <= data_in;
              key_build_idx <= 4'd0;
              phase <= PHASE_DEC_INIT;
            end else begin
              state_reg <= data_in ^ key_in;
              round_idx <= 4'd1;
              phase <= PHASE_RUN;
            end
          end
        end
        PHASE_DEC_INIT: begin
          current_key <= key_next(current_key, key_rcon_for_index(key_build_idx));
          if (key_build_idx == 4'd9) begin
            state_reg <= state_reg ^ key_next(current_key, key_rcon_for_index(key_build_idx));
            round_idx <= 4'd9;
            phase <= PHASE_DEC_KEY;
          end else begin
            key_build_idx <= key_build_idx + 4'd1;
          end
        end
        PHASE_DEC_KEY: begin
          current_key <= key_prev(current_key, key_rcon_for_index(round_idx));
          phase <= PHASE_RUN;
        end
        PHASE_RUN: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_decrypt_round(state_reg, current_key);
              round_idx <= round_idx - 4'd1;
              phase <= PHASE_DEC_KEY;
            end else begin
              data_o <= aes_decrypt_final(state_reg, current_key);
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_encrypt_round(state_reg, key_next(current_key, key_rcon_for_index(round_idx - 4'd1)));
              current_key <= key_next(current_key, key_rcon_for_index(round_idx - 4'd1));
              round_idx <= round_idx + 4'd1;
            end else begin
              data_o <= aes_encrypt_final(state_reg, key_next(current_key, key_rcon_for_index(4'd9)));
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_rolling_wordserial_top(*, top_module: str = "aes_top") -> str:
    return f"""// Deterministic from-scratch AES-128 rolling-key word-serial S-box core generated by ICer.
// It preserves the aes_top transaction interface, keeps one live round key, and serializes datapath SubBytes by 32-bit word.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 3'd0;
  localparam PHASE_DEC_INIT = 3'd1;
  localparam PHASE_DEC_KEY = 3'd2;
  localparam PHASE_SUBBYTES = 3'd3;
  localparam PHASE_ROUND = 3'd4;

  reg [127:0] state_reg;
  reg [127:0] current_key;
  reg [127:0] sub_state;
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [2:0] phase;
  reg [1:0] sub_word_idx;
  reg decrypt_reg;
  reg start_in;
  reg start_en;
  wire [127:0] sub_input;

{_verilog_common_functions()}
{_verilog_keyseq_functions()}
{_verilog_wordserial_functions()}
{_verilog_keyprev_function()}

  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      current_key <= 128'h0;
      sub_state <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      phase <= PHASE_IDLE;
      sub_word_idx <= 2'd0;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            current_key <= key_in;
            decrypt_reg <= decrypt;
            sub_word_idx <= 2'd0;
            if (decrypt) begin
              state_reg <= data_in;
              key_build_idx <= 4'd0;
              phase <= PHASE_DEC_INIT;
            end else begin
              state_reg <= data_in ^ key_in;
              round_idx <= 4'd1;
              phase <= PHASE_SUBBYTES;
            end
          end
        end
        PHASE_DEC_INIT: begin
          current_key <= key_next(current_key, key_rcon_for_index(key_build_idx));
          if (key_build_idx == 4'd9) begin
            state_reg <= state_reg ^ key_next(current_key, key_rcon_for_index(key_build_idx));
            round_idx <= 4'd9;
            phase <= PHASE_DEC_KEY;
          end else begin
            key_build_idx <= key_build_idx + 4'd1;
          end
        end
        PHASE_DEC_KEY: begin
          current_key <= key_prev(current_key, key_rcon_for_index(round_idx));
          sub_word_idx <= 2'd0;
          phase <= PHASE_SUBBYTES;
        end
        PHASE_SUBBYTES: begin
          case (sub_word_idx)
            2'd0: sub_state[127:96] <= sbox_word32(sub_input[127:96], decrypt_reg);
            2'd1: sub_state[95:64] <= sbox_word32(sub_input[95:64], decrypt_reg);
            2'd2: sub_state[63:32] <= sbox_word32(sub_input[63:32], decrypt_reg);
            2'd3: sub_state[31:0] <= sbox_word32(sub_input[31:0], decrypt_reg);
          endcase
          if (sub_word_idx == 2'd3) begin
            sub_word_idx <= 2'd0;
            phase <= PHASE_ROUND;
          end else begin
            sub_word_idx <= sub_word_idx + 2'd1;
          end
        end
        PHASE_ROUND: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_inv_mix_columns(sub_state ^ current_key);
              round_idx <= round_idx - 4'd1;
              phase <= PHASE_DEC_KEY;
            end else begin
              data_o <= sub_state ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_mix_columns(aes_shift_rows(sub_state)) ^ key_next(current_key, key_rcon_for_index(round_idx - 4'd1));
              current_key <= key_next(current_key, key_rcon_for_index(round_idx - 4'd1));
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ key_next(current_key, key_rcon_for_index(4'd9));
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_rolling_byteserial_top(*, top_module: str = "aes_top") -> str:
    byte_cases = "\n".join(
        f"            4'd{index}: sub_state[{127 - index * 8}:{120 - index * 8}] <= sbox_byte8(getb(sub_input, 5'd{index}), decrypt_reg);"
        for index in range(16)
    )
    return f"""// Deterministic from-scratch AES-128 rolling-key byte-serial S-box core generated by ICer.
// It preserves the aes_top transaction interface, keeps one live round key, and serializes datapath SubBytes by one byte per cycle.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 3'd0;
  localparam PHASE_DEC_INIT = 3'd1;
  localparam PHASE_DEC_KEY = 3'd2;
  localparam PHASE_SUBBYTES = 3'd3;
  localparam PHASE_ROUND = 3'd4;

  reg [127:0] state_reg;
  reg [127:0] current_key;
  reg [127:0] sub_state;
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [2:0] phase;
  reg [3:0] sub_byte_idx;
  reg decrypt_reg;
  reg start_in;
  reg start_en;
  wire [127:0] sub_input;

{_verilog_common_functions()}
{_verilog_keyseq_functions()}
{_verilog_byteserial_functions()}
{_verilog_keyprev_function()}

  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      current_key <= 128'h0;
      sub_state <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      phase <= PHASE_IDLE;
      sub_byte_idx <= 4'd0;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            current_key <= key_in;
            decrypt_reg <= decrypt;
            sub_byte_idx <= 4'd0;
            if (decrypt) begin
              state_reg <= data_in;
              key_build_idx <= 4'd0;
              phase <= PHASE_DEC_INIT;
            end else begin
              state_reg <= data_in ^ key_in;
              round_idx <= 4'd1;
              phase <= PHASE_SUBBYTES;
            end
          end
        end
        PHASE_DEC_INIT: begin
          current_key <= key_next(current_key, key_rcon_for_index(key_build_idx));
          if (key_build_idx == 4'd9) begin
            state_reg <= state_reg ^ key_next(current_key, key_rcon_for_index(key_build_idx));
            round_idx <= 4'd9;
            phase <= PHASE_DEC_KEY;
          end else begin
            key_build_idx <= key_build_idx + 4'd1;
          end
        end
        PHASE_DEC_KEY: begin
          current_key <= key_prev(current_key, key_rcon_for_index(round_idx));
          sub_byte_idx <= 4'd0;
          phase <= PHASE_SUBBYTES;
        end
        PHASE_SUBBYTES: begin
          case (sub_byte_idx)
{byte_cases}
          endcase
          if (sub_byte_idx == 4'd15) begin
            sub_byte_idx <= 4'd0;
            phase <= PHASE_ROUND;
          end else begin
            sub_byte_idx <= sub_byte_idx + 4'd1;
          end
        end
        PHASE_ROUND: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_inv_mix_columns(sub_state ^ current_key);
              round_idx <= round_idx - 4'd1;
              phase <= PHASE_DEC_KEY;
            end else begin
              data_o <= sub_state ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_mix_columns(aes_shift_rows(sub_state)) ^ key_next(current_key, key_rcon_for_index(round_idx - 4'd1));
              current_key <= key_next(current_key, key_rcon_for_index(round_idx - 4'd1));
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ key_next(current_key, key_rcon_for_index(4'd9));
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_rolling_wordserial_colserial_top(*, top_module: str = "aes_top") -> str:
    enc_mix_cases = "\n".join(
        f"            2'd{index}: state_reg[{127 - index * 32}:{96 - index * 32}] <= mix_column32(getw32(aes_shift_rows(sub_state), 2'd{index})) ^ getw32(enc_next_key, 2'd{index});"
        for index in range(4)
    )
    dec_mix_cases = "\n".join(
        f"            2'd{index}: state_reg[{127 - index * 32}:{96 - index * 32}] <= inv_mix_column32(getw32(sub_state ^ current_key, 2'd{index}));"
        for index in range(4)
    )
    return f"""// Deterministic from-scratch AES-128 rolling-key word-serial S-box and column-serial MixColumns core generated by ICer.
// It preserves the aes_top transaction interface, keeps one live round key, serializes datapath SubBytes by word, and serializes MixColumns by column.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 3'd0;
  localparam PHASE_DEC_INIT = 3'd1;
  localparam PHASE_DEC_KEY = 3'd2;
  localparam PHASE_SUBBYTES = 3'd3;
  localparam PHASE_ROUND = 3'd4;
  localparam PHASE_MIX = 3'd5;

  reg [127:0] state_reg;
  reg [127:0] current_key;
  reg [127:0] sub_state;
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [2:0] phase;
  reg [1:0] sub_word_idx;
  reg [1:0] mix_col_idx;
  reg decrypt_reg;
  reg start_in;
  reg start_en;
  wire [127:0] sub_input;
  wire [127:0] enc_next_key;

{_verilog_common_functions()}
{_verilog_keyseq_functions()}
{_verilog_wordserial_functions()}
{_verilog_colserial_functions()}
{_verilog_keyprev_function()}

  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;
  assign enc_next_key = key_next(current_key, key_rcon_for_index(round_idx - 4'd1));

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      current_key <= 128'h0;
      sub_state <= 128'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      phase <= PHASE_IDLE;
      sub_word_idx <= 2'd0;
      mix_col_idx <= 2'd0;
      decrypt_reg <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            current_key <= key_in;
            decrypt_reg <= decrypt;
            sub_word_idx <= 2'd0;
            mix_col_idx <= 2'd0;
            if (decrypt) begin
              state_reg <= data_in;
              key_build_idx <= 4'd0;
              phase <= PHASE_DEC_INIT;
            end else begin
              state_reg <= data_in ^ key_in;
              round_idx <= 4'd1;
              phase <= PHASE_SUBBYTES;
            end
          end
        end
        PHASE_DEC_INIT: begin
          current_key <= key_next(current_key, key_rcon_for_index(key_build_idx));
          if (key_build_idx == 4'd9) begin
            state_reg <= state_reg ^ key_next(current_key, key_rcon_for_index(key_build_idx));
            round_idx <= 4'd9;
            phase <= PHASE_DEC_KEY;
          end else begin
            key_build_idx <= key_build_idx + 4'd1;
          end
        end
        PHASE_DEC_KEY: begin
          current_key <= key_prev(current_key, key_rcon_for_index(round_idx));
          sub_word_idx <= 2'd0;
          phase <= PHASE_SUBBYTES;
        end
        PHASE_SUBBYTES: begin
          case (sub_word_idx)
            2'd0: sub_state[127:96] <= sbox_word32(sub_input[127:96], decrypt_reg);
            2'd1: sub_state[95:64] <= sbox_word32(sub_input[95:64], decrypt_reg);
            2'd2: sub_state[63:32] <= sbox_word32(sub_input[63:32], decrypt_reg);
            2'd3: sub_state[31:0] <= sbox_word32(sub_input[31:0], decrypt_reg);
          endcase
          if (sub_word_idx == 2'd3) begin
            sub_word_idx <= 2'd0;
            phase <= PHASE_ROUND;
          end else begin
            sub_word_idx <= sub_word_idx + 2'd1;
          end
        end
        PHASE_ROUND: begin
          mix_col_idx <= 2'd0;
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              phase <= PHASE_MIX;
            end else begin
              data_o <= sub_state ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              phase <= PHASE_MIX;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ key_next(current_key, key_rcon_for_index(4'd9));
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        PHASE_MIX: begin
          if (decrypt_reg) begin
            case (mix_col_idx)
{dec_mix_cases}
            endcase
            if (mix_col_idx == 2'd3) begin
              round_idx <= round_idx - 4'd1;
              phase <= PHASE_DEC_KEY;
            end else begin
              mix_col_idx <= mix_col_idx + 2'd1;
            end
          end else begin
            case (mix_col_idx)
{enc_mix_cases}
            endcase
            if (mix_col_idx == 2'd3) begin
              current_key <= enc_next_key;
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              mix_col_idx <= mix_col_idx + 2'd1;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_single_sbox_top(*, top_module: str = "aes_top") -> str:
    subbyte_cases = "\n".join(
        f"            4'd{index}: sub_state[{127 - index * 8}:{120 - index * 8}] <= sbox_byte8(getb(sub_input, 5'd{index}), decrypt_reg);"
        for index in range(16)
    )
    return f"""// Deterministic from-scratch AES-128 single-S-box core generated by ICer.
// It preserves the aes_top transaction interface and serializes both datapath SubBytes and key-schedule SubWord through one byte S-box phase.
module {top_module}(
  input clk,
  input rst_n,
  input start_i,
  input decrypt,
  input [127:0] data_in,
  input [127:0] key_in,
  output reg [127:0] data_o,
  output reg ready_o
);
  localparam PHASE_IDLE = 4'd0;
  localparam PHASE_KEY_INIT = 4'd1;
  localparam PHASE_KEY_SBOX = 4'd2;
  localparam PHASE_KEY_COMMIT = 4'd3;
  localparam PHASE_SUBBYTES = 4'd4;
  localparam PHASE_ROUND = 4'd5;

  reg [127:0] state_reg;
  reg [127:0] current_key;
  reg [127:0] next_key_build;
  reg [127:0] sub_state;
  reg [31:0] key_rot_word;
  reg [31:0] key_sub_word;
  reg [3:0] round_idx;
  reg [3:0] key_build_idx;
  reg [3:0] sub_byte_idx;
  reg [3:0] phase;
  reg [1:0] key_sbox_idx;
  reg decrypt_reg;
  reg key_backward;
  reg decrypt_building_final_key;
  reg start_in;
  reg start_en;
  wire [127:0] sub_input;

{_verilog_single_sbox_common_functions()}
{_verilog_keyseq_functions()}
{_verilog_byteserial_functions()}
{_verilog_single_key_helpers()}

  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_reg <= 128'h0;
      current_key <= 128'h0;
      next_key_build <= 128'h0;
      sub_state <= 128'h0;
      key_rot_word <= 32'h0;
      key_sub_word <= 32'h0;
      data_o <= 128'h0;
      ready_o <= 1'b0;
      round_idx <= 4'd0;
      key_build_idx <= 4'd0;
      sub_byte_idx <= 4'd0;
      phase <= PHASE_IDLE;
      key_sbox_idx <= 2'd0;
      decrypt_reg <= 1'b0;
      key_backward <= 1'b0;
      decrypt_building_final_key <= 1'b0;
      start_in <= 1'b0;
      start_en <= 1'b0;
    end else begin
      ready_o <= 1'b0;
      start_in <= start_i;
      start_en <= (~start_in) && start_i;
      case (phase)
        PHASE_IDLE: begin
          if (start_en) begin
            current_key <= key_in;
            decrypt_reg <= decrypt;
            key_backward <= 1'b0;
            decrypt_building_final_key <= decrypt;
            key_build_idx <= 4'd0;
            sub_byte_idx <= 4'd0;
            key_sbox_idx <= 2'd0;
            if (decrypt) begin
              state_reg <= data_in;
              phase <= PHASE_KEY_INIT;
            end else begin
              state_reg <= data_in ^ key_in;
              round_idx <= 4'd1;
              phase <= PHASE_SUBBYTES;
            end
          end
        end
        PHASE_KEY_INIT: begin
          key_sbox_idx <= 2'd0;
          key_sub_word <= 32'h0;
          if (key_backward) begin
            key_rot_word <= rot_word32(current_key[31:0] ^ current_key[63:32]);
          end else begin
            key_rot_word <= rot_word32(current_key[31:0]);
          end
          phase <= PHASE_KEY_SBOX;
        end
        PHASE_KEY_SBOX: begin
          case (key_sbox_idx)
            2'd0: key_sub_word[31:24] <= sbox_byte8(key_rot_word[31:24], 1'b0);
            2'd1: key_sub_word[23:16] <= sbox_byte8(key_rot_word[23:16], 1'b0);
            2'd2: key_sub_word[15:8] <= sbox_byte8(key_rot_word[15:8], 1'b0);
            2'd3: key_sub_word[7:0] <= sbox_byte8(key_rot_word[7:0], 1'b0);
          endcase
          if (key_sbox_idx == 2'd3) begin
            phase <= PHASE_KEY_COMMIT;
          end else begin
            key_sbox_idx <= key_sbox_idx + 2'd1;
          end
        end
        PHASE_KEY_COMMIT: begin
          if (key_backward) begin
            next_key_build[31:0] <= current_key[31:0] ^ current_key[63:32];
            next_key_build[63:32] <= current_key[63:32] ^ current_key[95:64];
            next_key_build[95:64] <= current_key[95:64] ^ current_key[127:96];
            next_key_build[127:96] <= current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(round_idx), 24'h000000}});
            current_key <= {{
              current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(round_idx), 24'h000000}}),
              current_key[95:64] ^ current_key[127:96],
              current_key[63:32] ^ current_key[95:64],
              current_key[31:0] ^ current_key[63:32]
            }};
            sub_byte_idx <= 4'd0;
            phase <= PHASE_SUBBYTES;
          end else begin
            next_key_build[127:96] <= current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}});
            next_key_build[95:64] <= current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}));
            next_key_build[63:32] <= current_key[63:32] ^ (current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}})));
            next_key_build[31:0] <= current_key[31:0] ^ (current_key[63:32] ^ (current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}))));
            current_key <= {{
              current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}),
              current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}})),
              current_key[63:32] ^ (current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}))),
              current_key[31:0] ^ (current_key[63:32] ^ (current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}))))
            }};
            if (decrypt_building_final_key) begin
              if (key_build_idx == 4'd9) begin
                state_reg <= state_reg ^ {{
                  current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}),
                  current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}})),
                  current_key[63:32] ^ (current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}))),
                  current_key[31:0] ^ (current_key[63:32] ^ (current_key[95:64] ^ (current_key[127:96] ^ (key_sub_word ^ {{key_rcon_for_index(key_build_idx), 24'h000000}}))))
                }};
                round_idx <= 4'd9;
                key_backward <= 1'b1;
                decrypt_building_final_key <= 1'b0;
                phase <= PHASE_KEY_INIT;
              end else begin
                key_build_idx <= key_build_idx + 4'd1;
                phase <= PHASE_KEY_INIT;
              end
            end else begin
              phase <= PHASE_ROUND;
            end
          end
        end
        PHASE_SUBBYTES: begin
          case (sub_byte_idx)
{subbyte_cases}
          endcase
          if (sub_byte_idx == 4'd15) begin
            sub_byte_idx <= 4'd0;
            if (decrypt_reg) begin
              phase <= PHASE_ROUND;
            end else begin
              key_build_idx <= round_idx - 4'd1;
              key_backward <= 1'b0;
              phase <= PHASE_KEY_INIT;
            end
          end else begin
            sub_byte_idx <= sub_byte_idx + 4'd1;
          end
        end
        PHASE_ROUND: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_inv_mix_columns(sub_state ^ current_key);
              round_idx <= round_idx - 4'd1;
              key_backward <= 1'b1;
              phase <= PHASE_KEY_INIT;
            end else begin
              data_o <= sub_state ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_mix_columns(aes_shift_rows(sub_state)) ^ current_key;
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        default: begin
          phase <= PHASE_IDLE;
        end
      endcase
    end
  end
endmodule
"""


def render_from_scratch_aes_single_sbox_colserial_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_single_sbox_top(top_module=top_module)
    enc_mix_cases = "\n".join(
        f"            2'd{index}: state_reg[{127 - index * 32}:{96 - index * 32}] <= mix_column32(getw32(aes_shift_rows(sub_state), 2'd{index})) ^ getw32(current_key, 2'd{index});"
        for index in range(4)
    )
    dec_mix_cases = "\n".join(
        f"            2'd{index}: state_reg[{127 - index * 32}:{96 - index * 32}] <= inv_mix_column32(getw32(sub_state ^ current_key, 2'd{index}));"
        for index in range(4)
    )
    colserial_round = f"""        PHASE_ROUND: begin
          mix_col_idx <= 2'd0;
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              phase <= PHASE_MIX;
            end else begin
              data_o <= sub_state ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              phase <= PHASE_MIX;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end
        PHASE_MIX: begin
          if (decrypt_reg) begin
            case (mix_col_idx)
{dec_mix_cases}
            endcase
            if (mix_col_idx == 2'd3) begin
              round_idx <= round_idx - 4'd1;
              key_backward <= 1'b1;
              phase <= PHASE_KEY_INIT;
            end else begin
              mix_col_idx <= mix_col_idx + 2'd1;
            end
          end else begin
            case (mix_col_idx)
{enc_mix_cases}
            endcase
            if (mix_col_idx == 2'd3) begin
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              mix_col_idx <= mix_col_idx + 2'd1;
            end
          end
        end"""
    original_round = """        PHASE_ROUND: begin
          if (decrypt_reg) begin
            if (round_idx != 4'd0) begin
              state_reg <= aes_inv_mix_columns(sub_state ^ current_key);
              round_idx <= round_idx - 4'd1;
              key_backward <= 1'b1;
              phase <= PHASE_KEY_INIT;
            end else begin
              data_o <= sub_state ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end else begin
            if (round_idx < 4'd10) begin
              state_reg <= aes_mix_columns(aes_shift_rows(sub_state)) ^ current_key;
              round_idx <= round_idx + 4'd1;
              phase <= PHASE_SUBBYTES;
            end else begin
              data_o <= aes_shift_rows(sub_state) ^ current_key;
              ready_o <= 1'b1;
              phase <= PHASE_IDLE;
            end
          end
        end"""
    replacements = [
        (
            "// Deterministic from-scratch AES-128 single-S-box core generated by ICer.\n"
            "// It preserves the aes_top transaction interface and serializes both datapath SubBytes and key-schedule SubWord through one byte S-box phase.",
            "// Deterministic from-scratch AES-128 single-S-box column-serial MixColumns core generated by ICer.\n"
            "// It preserves the aes_top transaction interface, serializes S-box use, and serializes MixColumns/InvMixColumns by 32-bit column.",
        ),
        ("  localparam PHASE_ROUND = 4'd5;", "  localparam PHASE_ROUND = 4'd5;\n  localparam PHASE_MIX = 4'd6;"),
        ("  reg [1:0] key_sbox_idx;", "  reg [1:0] key_sbox_idx;\n  reg [1:0] mix_col_idx;"),
        (_verilog_byteserial_functions(), _verilog_byteserial_functions() + "\n" + _verilog_colserial_functions()),
        ("      key_sbox_idx <= 2'd0;\n      decrypt_reg <= 1'b0;", "      key_sbox_idx <= 2'd0;\n      mix_col_idx <= 2'd0;\n      decrypt_reg <= 1'b0;"),
        ("            key_sbox_idx <= 2'd0;", "            key_sbox_idx <= 2'd0;\n            mix_col_idx <= 2'd0;"),
        (original_round, colserial_round),
    ]
    for old, new in replacements:
        if old not in rtl:
            raise ValueError(f"single-Sbox column-serial generator pattern not found: {old[:60]}")
        rtl = rtl.replace(old, new, 1)
    return rtl


def render_from_scratch_aes_true_single_sbox_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_single_sbox_top(top_module=top_module)
    key_cases_old = """          case (key_sbox_idx)
            2'd0: key_sub_word[31:24] <= sbox_byte8(key_rot_word[31:24], 1'b0);
            2'd1: key_sub_word[23:16] <= sbox_byte8(key_rot_word[23:16], 1'b0);
            2'd2: key_sub_word[15:8] <= sbox_byte8(key_rot_word[15:8], 1'b0);
            2'd3: key_sub_word[7:0] <= sbox_byte8(key_rot_word[7:0], 1'b0);
          endcase"""
    key_cases_new = """          case (key_sbox_idx)
            2'd0: key_sub_word[31:24] <= sbox_lookup_out;
            2'd1: key_sub_word[23:16] <= sbox_lookup_out;
            2'd2: key_sub_word[15:8] <= sbox_lookup_out;
            2'd3: key_sub_word[7:0] <= sbox_lookup_out;
          endcase"""
    sub_cases_old = "\n".join(
        f"            4'd{index}: sub_state[{127 - index * 8}:{120 - index * 8}] <= sbox_byte8(getb(sub_input, 5'd{index}), decrypt_reg);"
        for index in range(16)
    )
    sub_cases_new = "\n".join(
        f"            4'd{index}: sub_state[{127 - index * 8}:{120 - index * 8}] <= sbox_lookup_out;"
        for index in range(16)
    )
    lookup_wires = """  wire [127:0] sub_input;
  wire [7:0] key_sbox_source;
  wire [7:0] sub_sbox_source;
  wire [7:0] sbox_lookup_in;
  wire sbox_lookup_inv;
  wire [7:0] sbox_lookup_out;"""
    lookup_assigns = """  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;
  assign key_sbox_source = (key_sbox_idx == 2'd0) ? key_rot_word[31:24] :
                           (key_sbox_idx == 2'd1) ? key_rot_word[23:16] :
                           (key_sbox_idx == 2'd2) ? key_rot_word[15:8] :
                                                     key_rot_word[7:0];
  assign sub_sbox_source = getb(sub_input, {1'b0, sub_byte_idx});
  assign sbox_lookup_in = (phase == PHASE_KEY_SBOX) ? key_sbox_source : sub_sbox_source;
  assign sbox_lookup_inv = (phase == PHASE_KEY_SBOX) ? 1'b0 : decrypt_reg;
  assign sbox_lookup_out = sbox_byte8(sbox_lookup_in, sbox_lookup_inv);"""
    replacements = [
        (
            "// Deterministic from-scratch AES-128 single-S-box core generated by ICer.\n"
            "// It preserves the aes_top transaction interface and serializes both datapath SubBytes and key-schedule SubWord through one byte S-box phase.",
            "// Deterministic from-scratch AES-128 true single-S-box core generated by ICer.\n"
            "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit lookup port.",
        ),
        ("  wire [127:0] sub_input;", lookup_wires),
        ("  assign sub_input = decrypt_reg ? aes_inv_shift_rows(state_reg) : state_reg;", lookup_assigns),
        (key_cases_old, key_cases_new),
        (sub_cases_old, sub_cases_new),
    ]
    for old, new in replacements:
        if old not in rtl:
            raise ValueError(f"true single-Sbox generator pattern not found: {old[:60]}")
        rtl = rtl.replace(old, new, 1)
    return rtl


def render_from_scratch_aes_true_single_sbox_mode_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_true_single_sbox_top(top_module=top_module)
    rtl = rtl.replace(
        "// Deterministic from-scratch AES-128 true single-S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit lookup port.",
        "// Deterministic from-scratch AES-128 true single mode-addressed S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit mode-addressed lookup port.",
    )
    rtl = rtl.replace(_verilog_single_sbox_common_functions(), _verilog_single_sbox_mode_common_functions())
    rtl = rtl.replace(_verilog_byteserial_functions(), _verilog_mode_byteserial_functions())
    return rtl


def render_from_scratch_aes_true_single_sbox_mode_split_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_true_single_sbox_mode_top(top_module=top_module)
    rtl = rtl.replace(
        "// Deterministic from-scratch AES-128 true single mode-addressed S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit mode-addressed lookup port.",
        "// Deterministic from-scratch AES-128 true single split-mode S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit lookup port with split forward/inverse decode branches.",
    )
    rtl = rtl.replace(_case_mode_function("aes_mode_sbox"), _case_mode_split_function("aes_mode_sbox"))
    return rtl


def render_from_scratch_aes_true_single_sbox_mode_rolling_prune_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_true_single_sbox_mode_top(top_module=top_module)
    rtl = rtl.replace(
        "// Deterministic from-scratch AES-128 true single mode-addressed S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit mode-addressed lookup port.",
        "// Deterministic from-scratch AES-128 true single mode-addressed S-box rolling-key register-prune core generated by ICer.\n"
        "// It preserves the aes_top transaction interface, keeps one live key, and removes unused key schedule scratch storage.",
    )
    return "\n".join(line for line in rtl.splitlines() if "next_key_build" not in line) + "\n"


def render_from_scratch_aes_composite_field_sbox_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_true_single_sbox_mode_top(top_module=top_module)
    rtl = rtl.replace(
        "// Deterministic from-scratch AES-128 true single mode-addressed S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit mode-addressed lookup port.",
        "// Deterministic from-scratch AES-128 composite-field logic S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and drives all key/datapath S-box uses through one explicit logic S-box lookup port.",
    )
    rtl = rtl.replace(_verilog_single_sbox_mode_common_functions(), _verilog_composite_sbox_common_functions())
    rtl = rtl.replace(_verilog_mode_byteserial_functions(), _verilog_composite_byteserial_functions())
    return rtl


def render_from_scratch_aes_single_sbox_mode_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_single_sbox_top(top_module=top_module)
    rtl = rtl.replace(
        "// Deterministic from-scratch AES-128 single-S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and serializes both datapath SubBytes and key-schedule SubWord through one byte S-box phase.",
        "// Deterministic from-scratch AES-128 single mode-addressed S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and routes forward/inverse S-box lookups through one mode-addressed byte table.",
    )
    rtl = rtl.replace(_verilog_single_sbox_common_functions(), _verilog_single_sbox_mode_common_functions())
    rtl = rtl.replace(_verilog_byteserial_functions(), _verilog_mode_byteserial_functions())
    return rtl


def render_from_scratch_aes_single_sbox_mode_split_top(*, top_module: str = "aes_top") -> str:
    rtl = render_from_scratch_aes_single_sbox_mode_top(top_module=top_module)
    rtl = rtl.replace(
        "// Deterministic from-scratch AES-128 single mode-addressed S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and routes forward/inverse S-box lookups through one mode-addressed byte table.",
        "// Deterministic from-scratch AES-128 single split-mode S-box core generated by ICer.\n"
        "// It preserves the aes_top transaction interface and keeps one S-box lookup function with separate forward/inverse decode branches.",
    )
    rtl = rtl.replace(_case_mode_function("aes_mode_sbox"), _case_mode_split_function("aes_mode_sbox"))
    return rtl


def _round_key_expression(index: int) -> str:
    expr = "key_in"
    for rcon in AES_RCON[:index]:
        expr = f"key_next({expr}, 8'h{rcon:02x})"
    return expr


def _verilog_common_functions() -> str:
    return "\n".join(
        [
            _case_function("aes_sbox", AES_SBOX),
            _case_function("aes_inv_sbox", AES_INV_SBOX),
            _getb_function(),
            _pack16_function(),
            _verilog_gf_functions(),
            _verilog_transform_functions(),
            _verilog_key_functions(),
            _verilog_round_functions(),
        ]
    )


def _verilog_single_sbox_common_functions() -> str:
    return "\n".join(
        [
            _case_function("aes_sbox", AES_SBOX),
            _case_function("aes_inv_sbox", AES_INV_SBOX),
            _getb_function(),
            _pack16_function(),
            _verilog_gf_functions(),
            _verilog_transform_functions(),
        ]
    )


def _verilog_single_sbox_mode_common_functions() -> str:
    return "\n".join(
        [
            _case_mode_function("aes_mode_sbox"),
            _getb_function(),
            _pack16_function(),
            _verilog_gf_functions(),
            _verilog_transform_no_sbox_functions(),
        ]
    )


def _verilog_composite_sbox_common_functions() -> str:
    return "\n".join(
        [
            _verilog_composite_sbox_functions(),
            _getb_function(),
            _pack16_function(),
            _verilog_gf_functions(),
            _verilog_transform_no_sbox_functions(),
        ]
    )


def _case_function(name: str, table: list[int]) -> str:
    lines = [f"  function [7:0] {name};", "    input [7:0] a;", "    begin", "      case (a)"]
    lines.extend(f"        8'h{index:02x}: {name} = 8'h{value:02x};" for index, value in enumerate(table))
    lines.extend([f"        default: {name} = 8'h00;", "      endcase", "    end", "  endfunction"])
    return "\n".join(lines)


def _case_mode_function(name: str) -> str:
    lines = [
        f"  function [7:0] {name};",
        "    input inv;",
        "    input [7:0] b;",
        "    begin",
        "      case ({inv, b})",
    ]
    lines.extend(f"        9'h{index:03x}: {name} = 8'h{value:02x};" for index, value in enumerate(AES_SBOX))
    lines.extend(f"        9'h{0x100 + index:03x}: {name} = 8'h{value:02x};" for index, value in enumerate(AES_INV_SBOX))
    lines.extend([f"        default: {name} = 8'h00;", "      endcase", "    end", "  endfunction"])
    return "\n".join(lines)


def _case_mode_split_function(name: str) -> str:
    lines = [
        f"  function [7:0] {name};",
        "    input inv;",
        "    input [7:0] b;",
        "    begin",
        "      if (inv) begin",
        "        case (b)",
    ]
    lines.extend(f"          8'h{index:02x}: {name} = 8'h{value:02x};" for index, value in enumerate(AES_INV_SBOX))
    lines.extend(
        [
            f"          default: {name} = 8'h00;",
            "        endcase",
            "      end else begin",
            "        case (b)",
        ]
    )
    lines.extend(f"          8'h{index:02x}: {name} = 8'h{value:02x};" for index, value in enumerate(AES_SBOX))
    lines.extend([f"          default: {name} = 8'h00;", "        endcase", "      end", "    end", "  endfunction"])
    return "\n".join(lines)


def _verilog_composite_sbox_functions() -> str:
    return """  // aes_agent_composite_field_sbox: composite-field logic S-box backend with no lookup table case decode.
  function [7:0] aes_cf_xtime;
    input [7:0] a;
    begin
      aes_cf_xtime = {a[6:0], 1'b0} ^ (8'h1b & {8{a[7]}});
    end
  endfunction

  function [7:0] aes_cf_mul;
    input [7:0] a;
    input [7:0] b;
    integer i;
    reg [7:0] aa;
    reg [7:0] bb;
    reg [7:0] p;
    begin
      aa = a;
      bb = b;
      p = 8'h00;
      for (i = 0; i < 8; i = i + 1) begin
        if (bb[0]) begin
          p = p ^ aa;
        end
        aa = aes_cf_xtime(aa);
        bb = {1'b0, bb[7:1]};
      end
      aes_cf_mul = p;
    end
  endfunction

  function [7:0] aes_gf_square;
    input [7:0] a;
    begin
      aes_gf_square = aes_cf_mul(a, a);
    end
  endfunction

  function [7:0] aes_gf_inv8;
    input [7:0] a;
    reg [7:0] a2;
    reg [7:0] a4;
    reg [7:0] a8;
    reg [7:0] a16;
    reg [7:0] a32;
    reg [7:0] a64;
    reg [7:0] a128;
    reg [7:0] t;
    begin
      a2 = aes_gf_square(a);
      a4 = aes_gf_square(a2);
      a8 = aes_gf_square(a4);
      a16 = aes_gf_square(a8);
      a32 = aes_gf_square(a16);
      a64 = aes_gf_square(a32);
      a128 = aes_gf_square(a64);
      t = aes_cf_mul(a128, a64);
      t = aes_cf_mul(t, a32);
      t = aes_cf_mul(t, a16);
      t = aes_cf_mul(t, a8);
      t = aes_cf_mul(t, a4);
      aes_gf_inv8 = aes_cf_mul(t, a2);
    end
  endfunction

  function [7:0] aes_affine8;
    input [7:0] a;
    begin
      aes_affine8[0] = a[0] ^ a[4] ^ a[5] ^ a[6] ^ a[7] ^ 1'b1;
      aes_affine8[1] = a[1] ^ a[5] ^ a[6] ^ a[7] ^ a[0] ^ 1'b1;
      aes_affine8[2] = a[2] ^ a[6] ^ a[7] ^ a[0] ^ a[1];
      aes_affine8[3] = a[3] ^ a[7] ^ a[0] ^ a[1] ^ a[2];
      aes_affine8[4] = a[4] ^ a[0] ^ a[1] ^ a[2] ^ a[3];
      aes_affine8[5] = a[5] ^ a[1] ^ a[2] ^ a[3] ^ a[4] ^ 1'b1;
      aes_affine8[6] = a[6] ^ a[2] ^ a[3] ^ a[4] ^ a[5] ^ 1'b1;
      aes_affine8[7] = a[7] ^ a[3] ^ a[4] ^ a[5] ^ a[6];
    end
  endfunction

  function [7:0] aes_inv_affine8;
    input [7:0] a;
    begin
      aes_inv_affine8[0] = a[2] ^ a[5] ^ a[7] ^ 1'b1;
      aes_inv_affine8[1] = a[0] ^ a[3] ^ a[6];
      aes_inv_affine8[2] = a[1] ^ a[4] ^ a[7] ^ 1'b1;
      aes_inv_affine8[3] = a[0] ^ a[2] ^ a[5];
      aes_inv_affine8[4] = a[1] ^ a[3] ^ a[6];
      aes_inv_affine8[5] = a[2] ^ a[4] ^ a[7];
      aes_inv_affine8[6] = a[0] ^ a[3] ^ a[5];
      aes_inv_affine8[7] = a[1] ^ a[4] ^ a[6];
    end
  endfunction

  function [7:0] aes_composite_sbox;
    input inv;
    input [7:0] b;
    begin
      if (inv) begin
        aes_composite_sbox = aes_gf_inv8(aes_inv_affine8(b));
      end else begin
        aes_composite_sbox = aes_affine8(aes_gf_inv8(b));
      end
    end
  endfunction"""


def _getb_function() -> str:
    lines = ["  function [7:0] getb;", "    input [127:0] s;", "    input [4:0] idx;", "    begin", "      case (idx)"]
    for index in range(16):
        hi = 127 - index * 8
        lo = hi - 7
        lines.append(f"        5'd{index}: getb = s[{hi}:{lo}];")
    lines.extend(["        default: getb = 8'h00;", "      endcase", "    end", "  endfunction"])
    return "\n".join(lines)


def _pack16_function() -> str:
    lines = ["  function [127:0] pack16;"]
    lines.extend(f"    input [7:0] b{index};" for index in range(16))
    lines.extend(["    begin", "      pack16 = {" + ", ".join(f"b{index}" for index in range(16)) + "};", "    end", "  endfunction"])
    return "\n".join(lines)


def _verilog_gf_functions() -> str:
    return """  function [7:0] xtime;
    input [7:0] a;
    begin
      xtime = {a[6:0], 1'b0} ^ (a[7] ? 8'h1b : 8'h00);
    end
  endfunction

  function [7:0] gm2; input [7:0] a; begin gm2 = xtime(a); end endfunction
  function [7:0] gm3; input [7:0] a; begin gm3 = xtime(a) ^ a; end endfunction
  function [7:0] gm9; input [7:0] a; begin gm9 = xtime(xtime(xtime(a))) ^ a; end endfunction
  function [7:0] gm11; input [7:0] a; begin gm11 = xtime(xtime(xtime(a)) ^ a) ^ a; end endfunction
  function [7:0] gm13; input [7:0] a; begin gm13 = xtime(xtime(xtime(a) ^ a)) ^ a; end endfunction
  function [7:0] gm14; input [7:0] a; begin gm14 = xtime(xtime(xtime(a) ^ a) ^ a); end endfunction

  function [31:0] mix_col;
    input [7:0] a0; input [7:0] a1; input [7:0] a2; input [7:0] a3;
    begin
      mix_col = {gm2(a0) ^ gm3(a1) ^ a2 ^ a3,
                 a0 ^ gm2(a1) ^ gm3(a2) ^ a3,
                 a0 ^ a1 ^ gm2(a2) ^ gm3(a3),
                 gm3(a0) ^ a1 ^ a2 ^ gm2(a3)};
    end
  endfunction

  function [31:0] inv_mix_col;
    input [7:0] a0; input [7:0] a1; input [7:0] a2; input [7:0] a3;
    begin
      inv_mix_col = {gm14(a0) ^ gm11(a1) ^ gm13(a2) ^ gm9(a3),
                     gm9(a0) ^ gm14(a1) ^ gm11(a2) ^ gm13(a3),
                     gm13(a0) ^ gm9(a1) ^ gm14(a2) ^ gm11(a3),
                     gm11(a0) ^ gm13(a1) ^ gm9(a2) ^ gm14(a3)};
    end
  endfunction"""


def _verilog_transform_functions() -> str:
    return """  function [127:0] aes_sub_bytes;
    input [127:0] s;
    begin
      aes_sub_bytes = pack16(aes_sbox(getb(s, 0)), aes_sbox(getb(s, 1)), aes_sbox(getb(s, 2)), aes_sbox(getb(s, 3)),
                             aes_sbox(getb(s, 4)), aes_sbox(getb(s, 5)), aes_sbox(getb(s, 6)), aes_sbox(getb(s, 7)),
                             aes_sbox(getb(s, 8)), aes_sbox(getb(s, 9)), aes_sbox(getb(s, 10)), aes_sbox(getb(s, 11)),
                             aes_sbox(getb(s, 12)), aes_sbox(getb(s, 13)), aes_sbox(getb(s, 14)), aes_sbox(getb(s, 15)));
    end
  endfunction

  function [127:0] aes_inv_sub_bytes;
    input [127:0] s;
    begin
      aes_inv_sub_bytes = pack16(aes_inv_sbox(getb(s, 0)), aes_inv_sbox(getb(s, 1)), aes_inv_sbox(getb(s, 2)), aes_inv_sbox(getb(s, 3)),
                                 aes_inv_sbox(getb(s, 4)), aes_inv_sbox(getb(s, 5)), aes_inv_sbox(getb(s, 6)), aes_inv_sbox(getb(s, 7)),
                                 aes_inv_sbox(getb(s, 8)), aes_inv_sbox(getb(s, 9)), aes_inv_sbox(getb(s, 10)), aes_inv_sbox(getb(s, 11)),
                                 aes_inv_sbox(getb(s, 12)), aes_inv_sbox(getb(s, 13)), aes_inv_sbox(getb(s, 14)), aes_inv_sbox(getb(s, 15)));
    end
  endfunction

  function [127:0] aes_shift_rows;
    input [127:0] s;
    begin
      aes_shift_rows = pack16(getb(s, 0), getb(s, 5), getb(s, 10), getb(s, 15),
                              getb(s, 4), getb(s, 9), getb(s, 14), getb(s, 3),
                              getb(s, 8), getb(s, 13), getb(s, 2), getb(s, 7),
                              getb(s, 12), getb(s, 1), getb(s, 6), getb(s, 11));
    end
  endfunction

  function [127:0] aes_inv_shift_rows;
    input [127:0] s;
    begin
      aes_inv_shift_rows = pack16(getb(s, 0), getb(s, 13), getb(s, 10), getb(s, 7),
                                  getb(s, 4), getb(s, 1), getb(s, 14), getb(s, 11),
                                  getb(s, 8), getb(s, 5), getb(s, 2), getb(s, 15),
                                  getb(s, 12), getb(s, 9), getb(s, 6), getb(s, 3));
    end
  endfunction

  function [127:0] aes_mix_columns;
    input [127:0] s;
    reg [31:0] c0; reg [31:0] c1; reg [31:0] c2; reg [31:0] c3;
    begin
      c0 = mix_col(getb(s, 0), getb(s, 1), getb(s, 2), getb(s, 3));
      c1 = mix_col(getb(s, 4), getb(s, 5), getb(s, 6), getb(s, 7));
      c2 = mix_col(getb(s, 8), getb(s, 9), getb(s, 10), getb(s, 11));
      c3 = mix_col(getb(s, 12), getb(s, 13), getb(s, 14), getb(s, 15));
      aes_mix_columns = {c0, c1, c2, c3};
    end
  endfunction

  function [127:0] aes_inv_mix_columns;
    input [127:0] s;
    reg [31:0] c0; reg [31:0] c1; reg [31:0] c2; reg [31:0] c3;
    begin
      c0 = inv_mix_col(getb(s, 0), getb(s, 1), getb(s, 2), getb(s, 3));
      c1 = inv_mix_col(getb(s, 4), getb(s, 5), getb(s, 6), getb(s, 7));
      c2 = inv_mix_col(getb(s, 8), getb(s, 9), getb(s, 10), getb(s, 11));
      c3 = inv_mix_col(getb(s, 12), getb(s, 13), getb(s, 14), getb(s, 15));
      aes_inv_mix_columns = {c0, c1, c2, c3};
    end
  endfunction"""


def _verilog_transform_no_sbox_functions() -> str:
    return """  function [127:0] aes_shift_rows;
    input [127:0] s;
    begin
      aes_shift_rows = pack16(getb(s, 0), getb(s, 5), getb(s, 10), getb(s, 15),
                              getb(s, 4), getb(s, 9), getb(s, 14), getb(s, 3),
                              getb(s, 8), getb(s, 13), getb(s, 2), getb(s, 7),
                              getb(s, 12), getb(s, 1), getb(s, 6), getb(s, 11));
    end
  endfunction

  function [127:0] aes_inv_shift_rows;
    input [127:0] s;
    begin
      aes_inv_shift_rows = pack16(getb(s, 0), getb(s, 13), getb(s, 10), getb(s, 7),
                                  getb(s, 4), getb(s, 1), getb(s, 14), getb(s, 11),
                                  getb(s, 8), getb(s, 5), getb(s, 2), getb(s, 15),
                                  getb(s, 12), getb(s, 9), getb(s, 6), getb(s, 3));
    end
  endfunction

  function [127:0] aes_mix_columns;
    input [127:0] s;
    reg [31:0] c0; reg [31:0] c1; reg [31:0] c2; reg [31:0] c3;
    begin
      c0 = mix_col(getb(s, 0), getb(s, 1), getb(s, 2), getb(s, 3));
      c1 = mix_col(getb(s, 4), getb(s, 5), getb(s, 6), getb(s, 7));
      c2 = mix_col(getb(s, 8), getb(s, 9), getb(s, 10), getb(s, 11));
      c3 = mix_col(getb(s, 12), getb(s, 13), getb(s, 14), getb(s, 15));
      aes_mix_columns = {c0, c1, c2, c3};
    end
  endfunction

  function [127:0] aes_inv_mix_columns;
    input [127:0] s;
    reg [31:0] c0; reg [31:0] c1; reg [31:0] c2; reg [31:0] c3;
    begin
      c0 = inv_mix_col(getb(s, 0), getb(s, 1), getb(s, 2), getb(s, 3));
      c1 = inv_mix_col(getb(s, 4), getb(s, 5), getb(s, 6), getb(s, 7));
      c2 = inv_mix_col(getb(s, 8), getb(s, 9), getb(s, 10), getb(s, 11));
      c3 = inv_mix_col(getb(s, 12), getb(s, 13), getb(s, 14), getb(s, 15));
      aes_inv_mix_columns = {c0, c1, c2, c3};
    end
  endfunction"""


def _verilog_key_functions() -> str:
    return """  function [31:0] sub_word;
    input [31:0] w;
    begin
      sub_word = {aes_sbox(w[31:24]), aes_sbox(w[23:16]), aes_sbox(w[15:8]), aes_sbox(w[7:0])};
    end
  endfunction

  function [31:0] rot_word;
    input [31:0] w;
    begin
      rot_word = {w[23:0], w[31:24]};
    end
  endfunction

  function [127:0] key_next;
    input [127:0] key;
    input [7:0] rcon;
    reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3;
    reg [31:0] t; reg [31:0] n0; reg [31:0] n1; reg [31:0] n2; reg [31:0] n3;
    begin
      w0 = key[127:96]; w1 = key[95:64]; w2 = key[63:32]; w3 = key[31:0];
      t = sub_word(rot_word(w3)) ^ {rcon, 24'h000000};
      n0 = w0 ^ t;
      n1 = w1 ^ n0;
      n2 = w2 ^ n1;
      n3 = w3 ^ n2;
      key_next = {n0, n1, n2, n3};
    end
  endfunction"""


def _verilog_keyseq_functions() -> str:
    return """  function [7:0] key_rcon_for_index;
    input [3:0] idx;
    begin
      case (idx)
        4'd0: key_rcon_for_index = 8'h01;
        4'd1: key_rcon_for_index = 8'h02;
        4'd2: key_rcon_for_index = 8'h04;
        4'd3: key_rcon_for_index = 8'h08;
        4'd4: key_rcon_for_index = 8'h10;
        4'd5: key_rcon_for_index = 8'h20;
        4'd6: key_rcon_for_index = 8'h40;
        4'd7: key_rcon_for_index = 8'h80;
        4'd8: key_rcon_for_index = 8'h1b;
        4'd9: key_rcon_for_index = 8'h36;
        default: key_rcon_for_index = 8'h00;
      endcase
    end
  endfunction"""


def _verilog_wordserial_functions() -> str:
    return """  function [31:0] sbox_word32;
    input [31:0] w;
    input inv;
    begin
      if (inv) begin
        sbox_word32 = {aes_inv_sbox(w[31:24]), aes_inv_sbox(w[23:16]), aes_inv_sbox(w[15:8]), aes_inv_sbox(w[7:0])};
      end else begin
        sbox_word32 = {aes_sbox(w[31:24]), aes_sbox(w[23:16]), aes_sbox(w[15:8]), aes_sbox(w[7:0])};
      end
    end
  endfunction"""


def _verilog_byteserial_functions() -> str:
    return """  function [7:0] sbox_byte8;
    input [7:0] b;
    input inv;
    begin
      if (inv) begin
        sbox_byte8 = aes_inv_sbox(b);
      end else begin
        sbox_byte8 = aes_sbox(b);
      end
    end
  endfunction"""


def _verilog_mode_byteserial_functions() -> str:
    return """  function [7:0] sbox_byte8;
    input [7:0] b;
    input inv;
    begin
      sbox_byte8 = aes_mode_sbox(inv, b);
    end
  endfunction"""


def _verilog_composite_byteserial_functions() -> str:
    return """  function [7:0] sbox_byte8;
    input [7:0] b;
    input inv;
    begin
      sbox_byte8 = aes_composite_sbox(inv, b);
    end
  endfunction"""


def _verilog_single_key_helpers() -> str:
    return """  function [31:0] rot_word32;
    input [31:0] w;
    begin
      rot_word32 = {w[23:0], w[31:24]};
    end
  endfunction"""


def _verilog_colserial_functions() -> str:
    return """  function [31:0] getw32;
    input [127:0] s;
    input [1:0] idx;
    begin
      case (idx)
        2'd0: getw32 = s[127:96];
        2'd1: getw32 = s[95:64];
        2'd2: getw32 = s[63:32];
        2'd3: getw32 = s[31:0];
      endcase
    end
  endfunction

  function [31:0] mix_column32;
    input [31:0] c;
    reg [7:0] a0; reg [7:0] a1; reg [7:0] a2; reg [7:0] a3;
    begin
      a0 = c[31:24]; a1 = c[23:16]; a2 = c[15:8]; a3 = c[7:0];
      mix_column32 = {
        gm2(a0) ^ gm3(a1) ^ a2 ^ a3,
        a0 ^ gm2(a1) ^ gm3(a2) ^ a3,
        a0 ^ a1 ^ gm2(a2) ^ gm3(a3),
        gm3(a0) ^ a1 ^ a2 ^ gm2(a3)
      };
    end
  endfunction

  function [31:0] inv_mix_column32;
    input [31:0] c;
    reg [7:0] a0; reg [7:0] a1; reg [7:0] a2; reg [7:0] a3;
    begin
      a0 = c[31:24]; a1 = c[23:16]; a2 = c[15:8]; a3 = c[7:0];
      inv_mix_column32 = {
        gm14(a0) ^ gm11(a1) ^ gm13(a2) ^ gm9(a3),
        gm9(a0) ^ gm14(a1) ^ gm11(a2) ^ gm13(a3),
        gm13(a0) ^ gm9(a1) ^ gm14(a2) ^ gm11(a3),
        gm11(a0) ^ gm13(a1) ^ gm9(a2) ^ gm14(a3)
      };
    end
  endfunction"""


def _verilog_keyprev_function() -> str:
    return """  function [127:0] key_prev;
    input [127:0] key;
    input [7:0] rcon;
    reg [31:0] n0; reg [31:0] n1; reg [31:0] n2; reg [31:0] n3;
    reg [31:0] w0; reg [31:0] w1; reg [31:0] w2; reg [31:0] w3;
    reg [31:0] t;
    begin
      n0 = key[127:96]; n1 = key[95:64]; n2 = key[63:32]; n3 = key[31:0];
      w3 = n3 ^ n2;
      w2 = n2 ^ n1;
      w1 = n1 ^ n0;
      t = sub_word(rot_word(w3)) ^ {rcon, 24'h000000};
      w0 = n0 ^ t;
      key_prev = {w0, w1, w2, w3};
    end
  endfunction"""


def _verilog_round_functions() -> str:
    return """  function [127:0] aes_encrypt_round;
    input [127:0] s;
    input [127:0] rk;
    begin
      aes_encrypt_round = aes_mix_columns(aes_shift_rows(aes_sub_bytes(s))) ^ rk;
    end
  endfunction

  function [127:0] aes_encrypt_final;
    input [127:0] s;
    input [127:0] rk;
    begin
      aes_encrypt_final = aes_shift_rows(aes_sub_bytes(s)) ^ rk;
    end
  endfunction

  function [127:0] aes_decrypt_round;
    input [127:0] s;
    input [127:0] rk;
    begin
      aes_decrypt_round = aes_inv_mix_columns(aes_inv_sub_bytes(aes_inv_shift_rows(s)) ^ rk);
    end
  endfunction

  function [127:0] aes_decrypt_final;
    input [127:0] s;
    input [127:0] rk;
    begin
      aes_decrypt_final = aes_inv_sub_bytes(aes_inv_shift_rows(s)) ^ rk;
    end
  endfunction"""
