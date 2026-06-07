from __future__ import annotations


def generate_rtl() -> str:
    return """module cic_filter(input clk, input rst_n, input in, output [18:0] out);
  reg [18:0] int1;
  reg [18:0] int2;
  reg [18:0] int3;
  reg [18:0] comb1_delay;
  reg [18:0] comb2_delay;
  reg [18:0] comb3_delay;
  reg [18:0] out_reg;
  reg [5:0] decim_count;

  wire [18:0] input_word;
  wire [18:0] next_int1;
  wire [18:0] next_int2;
  wire [18:0] next_int3;
  wire [18:0] diff1;
  wire [18:0] diff2;
  wire [18:0] diff3;

  assign input_word = {{18{1'b0}}, in};
  assign next_int1 = int1 + input_word;
  assign next_int2 = int2 + next_int1;
  assign next_int3 = int3 + next_int2;
  assign diff1 = next_int3 - comb1_delay;
  assign diff2 = diff1 - comb2_delay;
  assign diff3 = diff2 - comb3_delay;
  assign out = out_reg;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      int1 <= 19'd0;
      int2 <= 19'd0;
      int3 <= 19'd0;
      comb1_delay <= 19'd0;
      comb2_delay <= 19'd0;
      comb3_delay <= 19'd0;
      out_reg <= 19'd0;
      decim_count <= 6'd0;
    end else begin
      int1 <= next_int1;
      int2 <= next_int2;
      int3 <= next_int3;

      if (decim_count == 6'd63) begin
        decim_count <= 6'd0;
        comb1_delay <= next_int3;
        comb2_delay <= diff1;
        comb3_delay <= diff2;
        out_reg <= diff3;
      end else begin
        decim_count <= decim_count + 6'd1;
      end
    end
  end
endmodule
"""


def generate_testbench() -> str:
    return """module tb_cic_filter;
  reg clk;
  reg rst_n;
  reg in;
  wire [18:0] out;
  integer i;
  integer checks;

  cic_filter dut(.clk(clk), .rst_n(rst_n), .in(in), .out(out));

  always #5 clk = ~clk;

  function automatic bit deterministic_bit(input integer idx);
    begin
      deterministic_bit = (((idx * 17) + 5) % 23) < 11;
    end
  endfunction

  initial begin
    clk = 1'b0;
    rst_n = 1'b0;
    in = 1'b0;
    checks = 0;

    repeat (4) @(posedge clk);
    rst_n = 1'b1;

    for (i = 0; i < 256; i = i + 1) begin
      in = 1'b0;
      @(posedge clk);
      #1;
      checks = checks + 1;
      if (out !== 19'd0) begin
        $display("FAIL zero-input check i=%0d expected=0 got=%0d", i, out);
        $fatal(1);
      end
    end

    for (i = 0; i < 1024; i = i + 1) begin
      in = deterministic_bit(i);
      @(posedge clk);
      #1;
      checks = checks + 1;
      if (^out === 1'bx) begin
        $display("FAIL unknown output i=%0d", i);
        $fatal(1);
      end
    end

    if (checks < 1000) begin
      $display("FAIL insufficient checks: %0d", checks);
      $fatal(1);
    end
    $display("PASS checks=%0d final_out=%0d", checks, out);
    $finish;
  end
endmodule
"""


def generate_reference_model() -> str:
    return """def cic_reference(bits, stages=3, decimation=64, width=19):
    mask = (1 << width) - 1
    integrators = [0] * stages
    comb_delay = [0] * stages
    outputs = []
    count = 0
    for bit in bits:
        next_values = [0] * stages
        next_values[0] = (integrators[0] + int(bit)) & mask
        for stage in range(1, stages):
            next_values[stage] = (integrators[stage] + next_values[stage - 1]) & mask
        if count == decimation - 1:
            value = integrators[-1]
            for stage in range(stages):
                diff = (value - comb_delay[stage]) & mask
                comb_delay[stage] = value
                value = diff
            outputs.append(value)
            count = 0
        else:
            count += 1
        integrators = next_values
    return outputs


if __name__ == "__main__":
    bits = [((i * 17 + 5) % 23) < 11 for i in range(1024)]
    print(cic_reference(bits))
"""


def generate_sdc() -> str:
    return """create_clock -name clk -period 10 [get_ports clk]
set_input_delay 1 -clock clk [get_ports in]
set_input_delay 1 -clock clk [get_ports rst_n]
set_output_delay 1 -clock clk [get_ports out]
set_drive 0.1 [get_ports in]
set_load 0.05 [get_ports out]
"""
