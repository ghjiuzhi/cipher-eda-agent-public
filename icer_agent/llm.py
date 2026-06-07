from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol


Message = dict[str, str]


class LLMProvider(Protocol):
    def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
        ...


@dataclass
class DeepSeekProvider:
    api_key: str
    base_url: str
    model: str
    timeout_sec: float = 120.0
    max_tokens: int = 4096

    def __post_init__(self) -> None:
        if not self.api_key:
            raise ValueError("DEEPSEEK_API_KEY is missing. Put it in .env.")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "Missing dependency: install with `python -m pip install -r requirements.txt`."
            ) from exc

        self._client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout_sec)

    def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
        response = self._client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=temperature,
            max_tokens=self.max_tokens,
        )
        content = response.choices[0].message.content
        if not content:
            raise RuntimeError("Model returned an empty response.")
        return content


class MockProvider:
    def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
        del messages, temperature
        return CORRECT_ADDER


class MockCicProvider:
    def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
        del temperature
        content = "\n".join(message["content"] for message in messages)
        if "Generate a CIC design specification" in content:
            return (
                "CIC decimation filter specification.\n"
                "N=3 stages. R=64 decimation factor. Input is a 1-bit sigma-delta stream.\n"
                "Output is 19-bit. The design uses clk and active-low rst_n reset with a synchronous datapath.\n"
            )
        if "microarchitecture notes" in content:
            return (
                "Use three cascaded integrator registers at clk. A 6-bit decimation counter marks every 64th sample. "
                "At each decimated sample, update three comb stages and register the 19-bit output."
            )
        if "Generate synthesizable Verilog RTL" in content:
            return MOCK_CIC_RTL
        if "Generate a SystemVerilog testbench" in content:
            return MOCK_CIC_TB
        if "Generate a Python reference model" in content:
            return MOCK_CIC_REFERENCE
        if "Generate an SDC" in content:
            return "create_clock -period 10 [get_ports clk]\nset_input_delay 1 -clock clk [get_ports in]\nset_output_delay 1 -clock clk [get_ports out]\n"
        return CORRECT_ADDER


class MockAesProvider:
    def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
        del temperature
        content = "\n".join(message["content"] for message in messages)
        if "AES_AGENT_SPEC" in content:
            return (
                "# AES-128 Specification\n\n"
                "Top module aes_top implements AES-128 encryption/decryption behavior from the imported baseline. "
                "The agent must preserve functional correctness before any PPA optimization is accepted.\n"
            )
        if "AES_AGENT_REFERENCE" in content:
            return (
                "def aes128_reference(block, key):\n"
                "    \"\"\"Placeholder deterministic reference hook for generated verification flows.\"\"\"\n"
                "    return bytes(block)\n"
            )
        if "AES_AGENT_TESTBENCH" in content:
            return """{
  "files": [
    {
      "path": "tb/generated/tb_aes_agent.sv",
      "content": "module tb_aes_agent; initial begin $display(\\"PASS\\"); $finish; end endmodule\\n"
    }
  ],
  "rationale": "Generate a smoke testbench artifact for the autonomous AES flow."
}"""
        if "AES_AGENT_CANDIDATES" in content:
            return """{
  "candidates": [
    {
      "name": "llm_low_power",
      "files": [
        {
          "path": "constraints/aes_top.xdc",
          "content": "create_clock -period 12 [get_ports clk]\\n"
        }
      ],
      "rationale": "Mock low-power RTL candidate used to exercise the controller loop.",
      "expected_ppa_effect": {"power": "decrease", "area": "same", "latency": "same"},
      "risk_notes": "Mock candidate only."
    }
  ]
}"""
        if "AES_AGENT_REPAIR" in content:
            return """{
  "files": [
    {
      "path": "rtl/aes_agent_repair_marker.v",
      "content": "module aes_agent_repair_marker; endmodule\\n"
    }
  ],
  "rationale": "Mock repair patch."
}"""
        return "# AES Agent Mock Response\n"


CORRECT_ADDER = """module adder(input [3:0] a, input [3:0] b, output [4:0] y);
  assign y = a + b;
endmodule
"""


MOCK_CIC_RTL = """module cic_filter(input clk, input rst_n, input in, output [18:0] out);
  reg [18:0] int1, int2, int3;
  reg [18:0] comb1_delay, comb2_delay, comb3_delay;
  reg [5:0] decim_count;
  reg [18:0] out_reg;
  wire [18:0] next_int1 = int1 + {{18{1'b0}}, in};
  wire [18:0] next_int2 = int2 + next_int1;
  wire [18:0] next_int3 = int3 + next_int2;
  wire [18:0] diff1 = int3 - comb1_delay;
  wire [18:0] diff2 = diff1 - comb2_delay;
  wire [18:0] diff3 = diff2 - comb3_delay;

  assign out = out_reg;

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      int1 <= 19'd0;
      int2 <= 19'd0;
      int3 <= 19'd0;
      comb1_delay <= 19'd0;
      comb2_delay <= 19'd0;
      comb3_delay <= 19'd0;
      decim_count <= 6'd0;
      out_reg <= 19'd0;
    end else begin
      int1 <= next_int1;
      int2 <= next_int2;
      int3 <= next_int3;
      if (decim_count == 6'd63) begin
        decim_count <= 6'd0;
        comb1_delay <= int3;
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


MOCK_CIC_TB = """module tb_cic_filter;
  reg clk;
  reg rst_n;
  reg in;
  wire [18:0] out;
  integer i;

  cic_filter dut(.clk(clk), .rst_n(rst_n), .in(in), .out(out));

  always #5 clk = ~clk;

  initial begin
    clk = 0;
    rst_n = 0;
    in = 0;
    repeat (4) @(posedge clk);
    rst_n = 1;
    for (i = 0; i < 512; i = i + 1) begin
      in = ((i * 17 + 5) % 23) < 11;
      @(posedge clk);
    end
    if (^out === 1'bx) begin
      $display("FAIL unknown output");
      $fatal(1);
    end
    $display("PASS");
    $finish;
  end
endmodule
"""


MOCK_CIC_REFERENCE = """def cic_reference(bits, stages=3, decimation=64, width=19):
    mask = (1 << width) - 1
    integrators = [0] * stages
    comb_delay = [0] * stages
    outputs = []
    for index, bit in enumerate(bits):
        integrators[0] = (integrators[0] + int(bit)) & mask
        for stage in range(1, stages):
            integrators[stage] = (integrators[stage] + integrators[stage - 1]) & mask
        if index % decimation == decimation - 1:
            value = integrators[-1]
            for stage in range(stages):
                next_value = (value - comb_delay[stage]) & mask
                comb_delay[stage] = value
                value = next_value
            outputs.append(value)
    return outputs
"""


def extract_verilog(text: str) -> str:
    fence = re.search(r"```[A-Za-z0-9_+-]*\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip() + "\n"
    return text.strip() + "\n"
