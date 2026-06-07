from __future__ import annotations

from dataclasses import dataclass

from .classifier import FailureClass
from .stage import StageSpec


@dataclass(frozen=True)
class RepairAction:
    kind: str
    editable_artifacts: list[str]


def choose_repair_action(stage: StageSpec, failure: FailureClass) -> RepairAction:
    if failure in {FailureClass.LICENSE_FAILURE, FailureClass.INFRASTRUCTURE_FAILURE, FailureClass.TOOL_TIMEOUT}:
        return RepairAction(kind="stop_infrastructure", editable_artifacts=[])
    editable = stage.repair_policy.editable_artifacts
    if failure in {FailureClass.SYNTAX_ERROR, FailureClass.ELABORATION_ERROR, FailureClass.INTERFACE_ERROR}:
        return RepairAction(kind="repair_rtl", editable_artifacts=[item for item in editable if item == "rtl"])
    if failure in {FailureClass.FUNCTIONAL_MISMATCH, FailureClass.FUNCTIONAL_TIMEOUT}:
        return RepairAction(
            kind="protocol_repair_same_direction",
            editable_artifacts=[item for item in editable if item in {"rtl", "tb", "models"}],
        )
    if failure == FailureClass.LINT_ERROR:
        return RepairAction(kind="repair_rtl", editable_artifacts=[item for item in editable if item == "rtl"])
    if failure == FailureClass.CONSTRAINT_ERROR:
        return RepairAction(kind="repair_constraints", editable_artifacts=[item for item in editable if item == "constraints"])
    if failure == FailureClass.TIMING_VIOLATION:
        return RepairAction(kind="qor_repair_rtl_or_constraints", editable_artifacts=[item for item in editable if item in {"rtl", "constraints"}])
    return RepairAction(kind="manual_review", editable_artifacts=editable)
