from __future__ import annotations

from .llm import Message


CIC_SYSTEM = """You are an ASIC design agent.
Use only the provided design principles and generated specifications.
Do not copy or rely on any PDF Verilog/testbench code.
Return only the requested artifact, with no unrelated prose."""


def build_spec_messages(principle_text: str) -> list[Message]:
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Generate a CIC design specification from the allowed principle excerpt only.\n"
                "Required fixed design target: N=3 stages, R=64 decimation, 1-bit input stream, "
                "19-bit output, clk, active-low rst_n, top module cic_filter.\n"
                "Include functionality, interface, reset behavior, width rationale, and pass/fail criteria.\n"
                "Return plain Markdown. Do not wrap the spec in a code fence.\n\n"
                f"Allowed PDF principle excerpt:\n{principle_text}"
            ),
        },
    ]


def build_microarch_messages(spec: str) -> list[Message]:
    spec_excerpt = _ascii_excerpt(spec, limit=1800)
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Write CIC microarchitecture notes. N=3, R=64, one-bit input, "
                "19-bit output, clk and rst_n. ASCII only.\n"
                "Cover integrator registers, mod-64 counter, comb registers, output timing, and reset.\n\n"
                f"Approved spec excerpt for traceability:\n{spec_excerpt}"
            ),
        },
    ]


def build_rtl_messages(spec: str, microarch: str) -> list[Message]:
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Generate synthesizable Verilog RTL for module cic_filter only.\n"
                "Use this exact interface: module cic_filter(input clk, input rst_n, input in, output [18:0] out);\n"
                "Do not include a testbench. Do not include markdown outside the code fence.\n\n"
                f"Spec:\n{spec}\n\nMicroarchitecture:\n{microarch}"
            ),
        },
    ]


def build_testbench_messages(spec: str, microarch: str) -> list[Message]:
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Generate a SystemVerilog testbench for cic_filter.\n"
                "The testbench must generate deterministic input bits, compute expected CIC outputs internally, "
                "compare DUT output at decimated output times, call $fatal on mismatch, and print PASS on success.\n"
                "Do not read external files. Keep it under 180 lines.\n\n"
                f"Spec:\n{spec}\n\nMicroarchitecture:\n{microarch}"
            ),
        },
    ]


def build_reference_messages(spec: str, microarch: str) -> list[Message]:
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Generate a Python reference model for the CIC filter.\n"
                "It should be deterministic, match the microarchitecture update order, and stay under 80 lines.\n\n"
                f"Spec:\n{spec}\n\nMicroarchitecture:\n{microarch}"
            ),
        },
    ]


def build_sdc_messages(spec: str) -> list[Message]:
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Generate an SDC for DC synthesis of cic_filter.\n"
                "Use clk as the primary clock with 10ns period and basic input/output delay constraints. Return only SDC text.\n\n"
                f"Spec:\n{spec}"
            ),
        },
    ]


def build_rtl_repair_messages(spec: str, microarch: str, rtl: str, tool_log: str) -> list[Message]:
    return [
        {"role": "system", "content": CIC_SYSTEM},
        {
            "role": "user",
            "content": (
                "Repair the synthesizable Verilog RTL for module cic_filter only.\n"
                "Keep this exact interface: module cic_filter(input clk, input rst_n, input in, output [18:0] out);\n"
                "Do not include a testbench. Return the full corrected Verilog module only.\n"
                "Use Verilog-2001 compatible syntax: declare wires/regs at module scope, not inside procedural blocks.\n\n"
                f"Spec:\n{spec}\n\nMicroarchitecture:\n{microarch}\n\nCurrent RTL:\n```verilog\n{rtl}\n```\n\n"
                f"VCS log:\n```\n{tool_log[-8000:]}\n```"
            ),
        },
    ]


def _ascii_excerpt(text: str, *, limit: int) -> str:
    clean = text.encode("ascii", "ignore").decode("ascii")
    clean = "\n".join(line.rstrip() for line in clean.splitlines() if line.strip())
    return clean[:limit]
