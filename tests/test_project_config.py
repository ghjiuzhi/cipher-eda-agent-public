from pathlib import Path

import pytest

from icer_agent.project_config import load_project_config


def test_project_config_resolves_paths_relative_to_yaml(tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    project_dir.mkdir()
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: aes-optimize
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  original_project: D:/FPGA/AES128
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: low_power
  hard_constraints:
    functional_correctness: true
    timing_wns_min_ns: 0.0
  objective_weights:
    power: 0.50
    area: 0.30
    latency: 0.20
agent:
  max_candidates: 12
  max_repair_rounds: 3
  protect_original_source: true
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
    - name: strategy_power
      kind: strategy
      strategy: Flow_PerfOptimized_high
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert config.project_dir == project_dir
    assert config.name == "aes-optimize"
    assert config.top_module == "aes_top"
    assert config.source_mode == "baseline_rtl"
    assert config.baseline_rtl_dir == project_dir / "rtl" / "baseline"
    assert config.testbench_dir == project_dir / "tb" / "baseline"
    assert config.runs_dir == project_dir / "runs"
    assert config.vivado.part == "xc7s50csga324-1"
    assert config.scenario.objective_weights["power"] == pytest.approx(0.50)
    assert config.agent.protect_original_source is True
    assert config.automation_mode == "full_auto"
    assert [candidate.name for candidate in config.candidates] == ["baseline", "strategy_power"]


def test_project_config_supports_scenario_overlay_extends(tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    project_dir.mkdir()
    base_path = project_dir / "project.yaml"
    base_path.write_text(
        """
project:
  name: aes-optimize
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.60
    power: 0.25
    latency: 0.15
agent:
  max_candidates: 2
automation:
  mode: full_auto
  candidates:
    - name: baseline
      kind: baseline
""".strip(),
        encoding="utf-8",
    )
    overlay_path = project_dir / "project.raw_area_min_throughput.yaml"
    overlay_path.write_text(
        """
extends: project.yaml
scenario:
  name: raw_area_min_throughput
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 1.0
    power: 0.0
    latency: 0.0
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(overlay_path)

    assert config.config_path == overlay_path.resolve()
    assert config.name == "aes-optimize"
    assert config.baseline_rtl_dir == project_dir / "rtl" / "baseline"
    assert config.scenario.name == "raw_area_min_throughput"
    assert config.scenario.objective_weights == {"area": 1.0, "power": 0.0, "latency": 0.0}
    assert [candidate.name for candidate in config.candidates] == ["baseline"]


def test_project_config_requires_vivado_primary(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: quartus
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: low_power
agent: {}
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="toolchain.primary"):
        load_project_config(config_path)


def test_project_config_loads_vivado_executable(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: vivado
  vivado:
    executable: C:/Programs/Xilinx2023/Vivado/2023.2/bin/vivado.bat
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: low_power
agent: {}
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert config.vivado.executable == Path("C:/Programs/Xilinx2023/Vivado/2023.2/bin/vivado.bat")


def test_project_config_loads_vivado_implementation_options(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: vivado
  vivado:
    executable: C:/Programs/Xilinx2023/Vivado/2023.2/bin/vivado.bat
    part: xc7s50csga324-1
    clock_period_ns: 10.0
    implementation:
      enabled: true
      top_k: 2
      place_directive: ExtraNetDelay_high
      route_directive: PowerOpt
scenario:
  name: low_power
agent: {}
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert config.vivado.implementation_enabled is True
    assert config.vivado.implementation_top_k == 2
    assert config.vivado.place_directive == "ExtraNetDelay_high"
    assert config.vivado.route_directive == "PowerOpt"


def test_project_config_defaults_to_evidence_converged_campaign(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent: {}
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert config.agent.autonomy_mode == "evidence_converged"
    assert config.agent.max_campaign_iterations == 8
    assert config.agent.max_followups_per_iteration == 2
    assert config.agent.convergence_patience == 3
    assert config.agent.min_area_improvement == pytest.approx(1.0)


def test_project_config_loads_campaign_autonomy_options(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent:
  autonomy_mode: manual
  max_campaign_iterations: 5
  max_followups_per_iteration: 1
  convergence_patience: 2
  min_area_improvement: 4.5
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert config.agent.autonomy_mode == "manual"
    assert config.agent.max_campaign_iterations == 5
    assert config.agent.max_followups_per_iteration == 1
    assert config.agent.convergence_patience == 2
    assert config.agent.min_area_improvement == pytest.approx(4.5)


def test_project_config_loads_autonomous_agent_contract(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: aes-optimize
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: low_power
agent:
  max_candidates: 4
  max_repair_rounds: 2
flow:
  mode: autonomous_agent
llm:
  provider: deepseek
  model: deepseek-chat
  timeout_sec: 12.5
eda:
  simulator: vivado_xsim
  synthesizer: vivado
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert config.flow_mode == "autonomous_agent"
    assert config.llm.provider == "deepseek"
    assert config.llm.model == "deepseek-chat"
    assert config.llm.timeout_sec == 12.5
    assert config.eda.simulator == "vivado_xsim"
    assert config.eda.synthesizer == "vivado"


def test_project_config_keeps_disabled_candidate_evidence_out_of_active_schedule(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent: {}
automation:
  candidates:
    - name: baseline
      kind: baseline
    - name: nobram_top_output_rcon_comb
      kind: combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb
      enabled: false
      direction_id: combo_mixcolumns_invshiftrow_top_key_sbox_word_prune_top_output_comb_rcon_comb
      disabled_reason: Real OOC implementation was worse than current no-BRAM winner.
      evidence_path: runs/20260605-001736-675398800/nobram_rcon_prune_focused_results.md
    - name: clock_12ns
      kind: clock
      clock_period_ns: 12.0
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    assert [candidate.name for candidate in config.candidates] == ["baseline", "clock_12ns"]
    assert [candidate.name for candidate in config.disabled_candidates] == ["nobram_top_output_rcon_comb"]
    assert config.disabled_candidates[0].disabled_reason == "Real OOC implementation was worse than current no-BRAM winner."


def test_project_config_parses_candidate_implementation_directives(tmp_path):
    config_path = tmp_path / "project.yaml"
    config_path.write_text(
        """
project:
  name: demo
  algorithm: AES-128
  top_module: aes_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl
  testbench_dir: tb
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent: {}
automation:
  candidates:
    - name: array_lutrom_power_route
      kind: combo_mixcolumns_invshiftrow_top_key_sboxword_prune_sbox_mode_array_lutrom_top_output_comb_top_key_direct
      synth_directive: AreaOptimized_high
      place_directive: ExtraNetDelay_high
      route_directive: PowerOpt
""".strip(),
        encoding="utf-8",
    )

    config = load_project_config(config_path)

    candidate = config.candidates[0]
    assert candidate.synth_directive == "AreaOptimized_high"
    assert candidate.place_directive == "ExtraNetDelay_high"
    assert candidate.route_directive == "PowerOpt"
