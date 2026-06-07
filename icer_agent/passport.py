from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class PassportStep:
    stage: str
    status: str
    inputs: list[str]
    outputs: list[str]
    command: str | None
    log_path: str | None
    summary: str
    metrics: dict[str, Any] = field(default_factory=dict)
    failure_class: str | None = None
    repair_action: str | None = None
    stage_policy: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))


class DesignPassport:
    def __init__(self, *, run_dir: Path, flow: str) -> None:
        self.run_dir = run_dir
        self.flow = flow
        self.steps: list[PassportStep] = []

    def record_step(
        self,
        *,
        stage: str,
        status: str,
        inputs: list[str],
        outputs: list[str],
        command: str | None,
        log_path: str | None,
        summary: str,
        metrics: dict[str, Any] | None = None,
        failure_class: str | None = None,
        repair_action: str | None = None,
        stage_policy: dict[str, Any] | None = None,
    ) -> None:
        self.steps.append(
            PassportStep(
                stage=stage,
                status=status,
                inputs=inputs,
                outputs=outputs,
                command=command,
                log_path=log_path,
                summary=summary,
                metrics=metrics or {},
                failure_class=failure_class,
                repair_action=repair_action,
                stage_policy=stage_policy or {},
            )
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "flow": self.flow,
            "run_dir": str(self.run_dir),
            "steps": [asdict(step) for step in self.steps],
        }

    def write(self) -> Path:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        path = self.run_dir / "design_passport.json"
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path
