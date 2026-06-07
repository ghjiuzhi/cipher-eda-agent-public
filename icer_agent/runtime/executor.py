from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Any

from icer_agent.passport import DesignPassport

from .classifier import classify_failure
from .context import RunContext
from .repair import choose_repair_action
from .stage import StageSpec


@dataclass(frozen=True)
class StageRunResult:
    passed: bool
    command: str | None
    log_path: Path | None
    log: str
    metrics: dict[str, Any] = field(default_factory=dict)


StageRunner = Callable[[StageSpec, RunContext], StageRunResult]


class EdaRuntimeExecutor:
    def __init__(self, *, context: RunContext, passport: DesignPassport, stage_runner: StageRunner) -> None:
        self.context = context
        self.passport = passport
        self.stage_runner = stage_runner

    def run(self, stages: list[StageSpec]) -> str:
        for stage in stages:
            result = self.stage_runner(stage, self.context)
            failure = None if result.passed else classify_failure(stage.name, result.log)
            repair = None if failure is None else choose_repair_action(stage, failure)
            self.passport.record_step(
                stage=stage.name,
                status="passed" if result.passed else "failed",
                inputs=stage.inputs,
                outputs=stage.outputs,
                command=result.command,
                log_path=str(result.log_path) if result.log_path else None,
                summary=f"{stage.name} {'passed' if result.passed else 'failed'}",
                metrics=result.metrics,
                failure_class=failure.value if failure else None,
                repair_action=repair.kind if repair else None,
                stage_policy=_stage_policy_dict(stage),
            )
            self.passport.write()
            for key, value in result.metrics.items():
                self.context.record_metric(stage.name, key, value)
            if not result.passed:
                return f"{stage.name}_failed"
        return "passed"


def _stage_policy_dict(stage: StageSpec) -> dict[str, object]:
    return {
        "gate": stage.gate,
        "allowed_reads": stage.allowed_reads,
        "allowed_writes": stage.allowed_writes,
        "repair_max_attempts": stage.repair_policy.max_attempts,
        "editable_artifacts": stage.repair_policy.editable_artifacts,
        "human_gate": stage.human_gate,
    }
