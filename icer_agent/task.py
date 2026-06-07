from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TaskConfig:
    path: Path
    task_id: str
    natural_language_spec: str
    module_signature: str
    testbench_path: Path
    rtl_filename: str
    max_repair_rounds: int
    timeout_sec: int
    seed_bug_path: Path | None

    @property
    def task_dir(self) -> Path:
        return self.path.parent


def load_task(path: Path) -> TaskConfig:
    data = json.loads(path.read_text(encoding="utf-8"))
    task_dir = path.parent
    seed_bug = data.get("seed_bug_path")
    return TaskConfig(
        path=path,
        task_id=data["task_id"],
        natural_language_spec=data["natural_language_spec"],
        module_signature=data["module_signature"],
        testbench_path=(task_dir / data["testbench_path"]).resolve(),
        rtl_filename=data.get("rtl_filename", "rtl.v"),
        max_repair_rounds=int(data.get("max_repair_rounds", 3)),
        timeout_sec=int(data.get("timeout_sec", 30)),
        seed_bug_path=(task_dir / seed_bug).resolve() if seed_bug else None,
    )

