from __future__ import annotations

import re
from enum import StrEnum


class FailureClass(StrEnum):
    SYNTAX_ERROR = "syntax_error"
    FUNCTIONAL_MISMATCH = "functional_mismatch"
    LINT_ERROR = "lint_error"
    TIMING_VIOLATION = "timing_violation"
    CONSTRAINT_ERROR = "constraint_error"
    FUNCTIONAL_TIMEOUT = "functional_timeout"
    ELABORATION_ERROR = "elaboration_error"
    INTERFACE_ERROR = "interface_error"
    LICENSE_FAILURE = "license_failure"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"
    TOOL_TIMEOUT = "tool_timeout"
    UNKNOWN_FAILURE = "unknown_failure"


def classify_failure(stage: str, log: str) -> FailureClass:
    lowered = log.lower()
    if "failed to obtain license" in lowered or "vendor daemon is down" in lowered:
        return FailureClass.LICENSE_FAILURE
    if "timed out" in lowered and stage == "front_sim" and "run all" in lowered and ("xsim" in lowered or "simulate" in lowered):
        return FailureClass.FUNCTIONAL_TIMEOUT
    if "timed out" in lowered:
        return FailureClass.TOOL_TIMEOUT
    if "cannot find port" in lowered:
        return FailureClass.INTERFACE_ERROR
    if (
        "mismatch" in lowered
        or "$fatal" in lowered
        or "$error" in lowered
        or "fail " in lowered
        or "timeout waiting" in lowered
        or "contains x/z" in lowered
    ):
        return FailureClass.FUNCTIONAL_MISMATCH
    if (
        re.search(r"module\s+(<[^>]+>|'[^']+'|\"[^\"]+\"|\S+)\s+not found", log, re.I)
        or "static elaboration" in lowered
        or "launch_simulation' failed due to earlier errors" in lowered
    ):
        return FailureClass.ELABORATION_ERROR
    if "syntax error" in lowered or "token is" in lowered:
        return FailureClass.SYNTAX_ERROR
    if stage == "lint" and re.search(r"\b[1-9]\d*\s+errors?\b|\berrors?,\s*[1-9]\d*\b", lowered):
        return FailureClass.LINT_ERROR
    if "slack (violated)" in lowered or re.search(r"\bwns\b.*-\d", lowered):
        return FailureClass.TIMING_VIOLATION
    if stage == "dc_synth" and re.search(r"(^|\n)\s*error:", log, re.I):
        return FailureClass.CONSTRAINT_ERROR
    if "permission denied" in lowered or "command not found" in lowered or "current project is in-memory" in lowered:
        return FailureClass.INFRASTRUCTURE_FAILURE
    return FailureClass.UNKNOWN_FAILURE
