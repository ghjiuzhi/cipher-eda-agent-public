from __future__ import annotations

import re


def validate_cic_spec(spec: str) -> list[str]:
    normalized = re.sub(r"[^0-9A-Za-z_=\s]+", "-", spec)
    searchable = f"{spec}\n{normalized}"
    checks = [
        ("N=3", r"\b(N\s*=\s*3|3\s*(stages|stage))\b"),
        ("R=64", r"\b(R\s*=\s*64|64\s*(x|decimation))\b|64.{0,20}(factor|cycles|clock)"),
        (
            "1-bit input",
            r"(1.{0,12}bits?|one.{0,12}bits?|B_in\s*=\s*1|din.{0,80}1|input.{0,80}width.{0,20}1)",
        ),
        (
            "19-bit output",
            r"(19.{0,12}bits?|B_out\s*=.{0,120}19|dout.{0,80}(width.{0,20})?19|output.{0,80}(width.{0,20})?19)",
        ),
        ("synchronous datapath", r"\b(clk|clock)\b.*\b(rst_n|reset)\b|\b(rst_n|reset)\b.*\b(clk|clock)\b"),
    ]
    return [
        f"Missing required CIC spec item: {label}"
        for label, pattern in checks
        if not re.search(pattern, searchable, re.I | re.S)
    ]


def validate_verilog_module(rtl: str, *, module_name: str) -> list[str]:
    errors: list[str] = []
    if not re.search(rf"\bmodule\s+{re.escape(module_name)}\b", rtl):
        errors.append(f"RTL must define module {module_name}.")
    if re.search(r"\bmodule\s+tb_", rtl):
        errors.append("RTL artifact must not contain a testbench module.")
    if not re.search(r"\bendmodule\b", rtl):
        errors.append("RTL must contain endmodule.")
    return errors


def validate_testbench(tb: str) -> list[str]:
    errors: list[str] = []
    if not re.search(r"\bmodule\s+tb_", tb):
        errors.append("Testbench must define a tb_* module.")
    if not re.search(r"\bcic_filter\s+\w+", tb):
        errors.append("Testbench must instantiate cic_filter DUT.")
    if "$fatal" not in tb:
        errors.append("Testbench must call $fatal on mismatch.")
    if "PASS" not in tb:
        errors.append("Testbench must print PASS on success.")
    return errors


def validate_sdc(sdc: str) -> list[str]:
    if re.search(r"\bcreate_clock\b", sdc):
        return []
    return ["SDC must define a create_clock constraint."]
