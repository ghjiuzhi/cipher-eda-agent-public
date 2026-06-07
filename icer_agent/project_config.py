from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .candidates import CandidateSpec, DisabledCandidateSpec, candidates_from_config, disabled_candidates_from_config


@dataclass(frozen=True)
class VivadoConfig:
    part: str
    clock_period_ns: float
    executable: Path | None = None
    implementation_enabled: bool = False
    implementation_top_k: int = 0
    synth_directive: str | None = None
    place_directive: str | None = None
    route_directive: str | None = None
    implementation_mode: str | None = None


@dataclass(frozen=True)
class ScenarioConfig:
    name: str
    hard_constraints: dict[str, Any] = field(default_factory=dict)
    objective_weights: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentConfig:
    max_candidates: int = 1
    max_repair_rounds: int = 0
    protect_original_source: bool = True
    structural_min_impl: int = 0
    direction_repair_policy: str = "preserve_direction"
    autonomy_mode: str = "evidence_converged"
    max_campaign_iterations: int = 8
    max_followups_per_iteration: int = 2
    convergence_patience: int = 3
    min_area_improvement: float = 1.0


@dataclass(frozen=True)
class LlmConfig:
    provider: str = "deepseek"
    model: str | None = None
    timeout_sec: float = 30.0


@dataclass(frozen=True)
class EdaConfig:
    simulator: str = "vivado_xsim"
    synthesizer: str = "vivado"


@dataclass(frozen=True)
class ProjectConfig:
    config_path: Path
    project_dir: Path
    name: str
    algorithm: str
    top_module: str
    source_mode: str
    original_project: Path | None
    baseline_rtl_dir: Path
    testbench_dir: Path
    constraints_dir: Path
    runs_dir: Path
    vivado: VivadoConfig
    scenario: ScenarioConfig
    agent: AgentConfig
    automation_mode: str
    flow_mode: str
    llm: LlmConfig
    eda: EdaConfig
    candidates: list[CandidateSpec]
    disabled_candidates: list[DisabledCandidateSpec] = field(default_factory=list)


def load_project_config(path: Path) -> ProjectConfig:
    config_path = path.resolve()
    project_dir = config_path.parent
    data = _load_config_data(config_path)

    project = _section(data, "project")
    source = _section(data, "source")
    toolchain = _section(data, "toolchain")
    scenario = _section(data, "scenario")
    agent = data.get("agent") or {}
    automation = data.get("automation") or {}
    flow = data.get("flow") or {}
    llm = data.get("llm") or {}
    eda = data.get("eda") or {}

    primary = toolchain.get("primary")
    if primary != "vivado":
        raise ValueError("toolchain.primary must be 'vivado' for the first runtime project flow.")

    vivado = _section(toolchain, "vivado")
    source_mode = str(source.get("mode", ""))
    if source_mode != "baseline_rtl":
        raise ValueError("source.mode must be 'baseline_rtl' for the first runtime project flow.")

    implementation = vivado.get("implementation") or {}
    if isinstance(implementation, bool):
        implementation = {"enabled": implementation}

    return ProjectConfig(
        config_path=config_path,
        project_dir=project_dir,
        name=_required_str(project, "name", "project"),
        algorithm=_required_str(project, "algorithm", "project"),
        top_module=_required_str(project, "top_module", "project"),
        source_mode=source_mode,
        original_project=_optional_path(source.get("original_project")),
        baseline_rtl_dir=_project_path(project_dir, _required_str(source, "baseline_rtl_dir", "source")),
        testbench_dir=_project_path(project_dir, _required_str(source, "testbench_dir", "source")),
        constraints_dir=_project_path(project_dir, str(source.get("constraints_dir", "constraints"))),
        runs_dir=_project_path(project_dir, str(source.get("runs_dir", "runs"))),
        vivado=VivadoConfig(
            part=_required_str(vivado, "part", "toolchain.vivado"),
            clock_period_ns=float(vivado["clock_period_ns"]),
            executable=_optional_path(vivado.get("executable")),
            implementation_enabled=bool(implementation.get("enabled", False)),
            implementation_top_k=int(implementation.get("top_k", 0)),
            synth_directive=str(implementation["synth_directive"]) if implementation.get("synth_directive") is not None else None,
            place_directive=str(implementation["place_directive"]) if implementation.get("place_directive") is not None else None,
            route_directive=str(implementation["route_directive"]) if implementation.get("route_directive") is not None else None,
            implementation_mode=str(implementation["mode"]) if implementation.get("mode") is not None else None,
        ),
        scenario=ScenarioConfig(
            name=_required_str(scenario, "name", "scenario"),
            hard_constraints=dict(scenario.get("hard_constraints") or {}),
            objective_weights={key: float(value) for key, value in (scenario.get("objective_weights") or {}).items()},
        ),
        agent=AgentConfig(
            max_candidates=int(agent.get("max_candidates", 1)),
            max_repair_rounds=int(agent.get("max_repair_rounds", 0)),
            protect_original_source=bool(agent.get("protect_original_source", True)),
            structural_min_impl=int(agent.get("structural_min_impl", 0)),
            direction_repair_policy=str(agent.get("direction_repair_policy", "preserve_direction")),
            autonomy_mode=str(agent.get("autonomy_mode", "evidence_converged")),
            max_campaign_iterations=int(agent.get("max_campaign_iterations", 8)),
            max_followups_per_iteration=int(agent.get("max_followups_per_iteration", 2)),
            convergence_patience=int(agent.get("convergence_patience", 3)),
            min_area_improvement=float(agent.get("min_area_improvement", 1.0)),
        ),
        automation_mode=str(automation.get("mode", "dry_run")),
        flow_mode=str(flow.get("mode", automation.get("mode", "dry_run"))),
        llm=LlmConfig(
            provider=str(llm.get("provider", "deepseek")),
            model=str(llm["model"]) if llm.get("model") is not None else None,
            timeout_sec=float(llm.get("timeout_sec", 30.0)),
        ),
        eda=EdaConfig(
            simulator=str(eda.get("simulator", "vivado_xsim")),
            synthesizer=str(eda.get("synthesizer", "vivado")),
        ),
        candidates=candidates_from_config(automation.get("candidates")),
        disabled_candidates=disabled_candidates_from_config(automation.get("candidates")),
    )


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"Missing required section: {name}")
    return value


def _load_config_data(config_path: Path, seen: set[Path] | None = None) -> dict[str, Any]:
    seen = seen or set()
    config_path = config_path.resolve()
    if config_path in seen:
        raise ValueError(f"Config extends cycle detected at {config_path}")
    seen.add(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Project config must be a YAML object: {config_path}")
    extends = data.get("extends")
    if extends is None:
        return data
    base_path = Path(str(extends))
    if not base_path.is_absolute():
        base_path = config_path.parent / base_path
    base_data = _load_config_data(base_path, seen)
    overlay = dict(data)
    overlay.pop("extends", None)
    return _deep_merge(base_data, overlay)


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(dict(merged[key]), value)
        else:
            merged[key] = value
    return merged


def _required_str(section: dict[str, Any], key: str, section_name: str) -> str:
    value = section.get(key)
    if value is None or str(value).strip() == "":
        raise ValueError(f"Missing required key: {section_name}.{key}")
    return str(value)


def _project_path(project_dir: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return project_dir / path


def _optional_path(value: Any) -> Path | None:
    if value is None or str(value).strip() == "":
        return None
    return Path(str(value))
