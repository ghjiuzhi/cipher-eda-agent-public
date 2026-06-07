from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RepairPolicy:
    max_attempts: int = 0
    editable_artifacts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StageSpec:
    name: str
    inputs: list[str]
    outputs: list[str]
    allowed_reads: list[str]
    allowed_writes: list[str]
    gate: str
    repair_policy: RepairPolicy = field(default_factory=RepairPolicy)
    human_gate: bool = False

    def can_write(self, artifact: str) -> bool:
        normalized = artifact.replace("\\", "/")
        return any(normalized == root or normalized.startswith(f"{root.rstrip('/')}/") for root in self.allowed_writes)

