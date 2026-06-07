from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class RunContext:
    run_dir: Path
    flow_id: str
    top_module: str
    metrics: dict[str, dict[str, Any]] = field(default_factory=dict)

    def artifact_path(self, relative_path: str) -> Path:
        return self.run_dir / Path(relative_path)

    def record_metric(self, stage: str, name: str, value: Any) -> None:
        self.metrics.setdefault(stage, {})[name] = value

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_dir": str(self.run_dir),
            "flow_id": self.flow_id,
            "top_module": self.top_module,
            "metrics": self.metrics,
        }
