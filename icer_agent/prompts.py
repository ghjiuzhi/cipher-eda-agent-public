from __future__ import annotations

from .llm import Message
from .task import TaskConfig


GENERATOR_SYSTEM = """You are a digital IC RTL generator.
Return only synthesizable Verilog code for the requested module.
Do not include a testbench, markdown, prose, or explanations.
The module signature must match exactly."""


REPAIR_SYSTEM = """You are a digital IC RTL repair agent.
Fix only the RTL module so it satisfies the specification and passes the fixed testbench.
Return the full corrected Verilog module only.
Do not modify, assume changes to, or include the testbench."""


def build_generate_messages(task: TaskConfig) -> list[Message]:
    return [
        {"role": "system", "content": GENERATOR_SYSTEM},
        {
            "role": "user",
            "content": (
                f"Specification:\n{task.natural_language_spec}\n\n"
                f"Required module signature:\n{task.module_signature}\n"
            ),
        },
    ]


def build_repair_messages(task: TaskConfig, rtl: str, tool_log: str) -> list[Message]:
    return [
        {"role": "system", "content": REPAIR_SYSTEM},
        {
            "role": "user",
            "content": (
                f"Specification:\n{task.natural_language_spec}\n\n"
                f"Required module signature:\n{task.module_signature}\n\n"
                f"Current RTL:\n```verilog\n{rtl}\n```\n\n"
                f"Tool log:\n```\n{tool_log[-12000:]}\n```\n"
            ),
        },
    ]

