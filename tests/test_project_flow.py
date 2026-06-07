import json
from pathlib import Path

import pytest

from icer_agent.project_flow import ProjectFlowController
from icer_agent.vivado import VivadoRunResult


def test_project_flow_dry_run_copies_baseline_and_records_passport(tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "aes_top.v").write_text("module aes_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "aes_top_tb.v").write_text("module aes_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "aes_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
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
""".strip(),
        encoding="utf-8",
    )

    record = ProjectFlowController(config_path=config_path).run(dry_run=True)
    run_dir = Path(record["run_dir"])

    assert record["final_status"] == "dry_run_ready"
    assert (run_dir / "candidates" / "baseline" / "rtl" / "aes_top.v").exists()
    assert (run_dir / "candidates" / "baseline" / "tb" / "aes_top_tb.v").exists()
    assert (run_dir / "design_passport.json").exists()
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    assert passport["flow"] == "aes-optimize"
    assert passport["steps"][0]["stage"] == "project_load"


def test_project_flow_rejects_empty_baseline_rtl_dir(tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline" / "aes_top_tb.v").write_text("module aes_top_tb; endmodule\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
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
agent: {}
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="baseline RTL"):
        ProjectFlowController(config_path=config_path).run(dry_run=True)


def test_project_flow_passes_project_llm_timeout_to_autonomous_agent(monkeypatch, tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "aes_top.v").write_text("module aes_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "aes_top_tb.v").write_text("module aes_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "aes_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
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
  constraints_dir: constraints
toolchain:
  primary: vivado
  vivado:
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent:
  max_candidates: 2
flow:
  mode: autonomous_agent
llm:
  provider: deepseek
  model: deepseek-chat
  timeout_sec: 7.5
""".strip(),
        encoding="utf-8",
    )
    calls = {}

    class FakeAesAgentController:
        def __init__(self, *, config, provider, synth_runner=None, llm_timeout_sec=180.0, focus_candidates=None):
            calls["config"] = config
            calls["provider"] = provider
            calls["synth_runner"] = synth_runner
            calls["llm_timeout_sec"] = llm_timeout_sec
            calls["focus_candidates"] = focus_candidates

        def run(self, *, dry_run):
            calls["dry_run"] = dry_run
            return {"final_status": "dry_run_ready", "run_dir": "runs/aes/test"}

    class FakeProvider:
        pass

    monkeypatch.setattr("icer_agent.project_flow.AESAgentController", FakeAesAgentController)

    record = ProjectFlowController(
        config_path=config_path,
        provider=FakeProvider(),
        focus_candidates=["bramdrv_top_output_keyext_serial"],
    ).run(dry_run=True)

    assert record["final_status"] == "dry_run_ready"
    assert calls["llm_timeout_sec"] == 7.5
    assert calls["focus_candidates"] == ["bramdrv_top_output_keyext_serial"]
    assert calls["dry_run"] is True


def test_project_flow_full_auto_runs_candidates_and_writes_summary(tmp_path):
    project_dir = tmp_path / "AES-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "aes_top.v").write_text("module aes_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "aes_top_tb.v").write_text("module aes_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "aes_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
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
  constraints_dir: constraints
toolchain:
  primary: vivado
  vivado:
    executable: vivado
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: low_power
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    power: 0.50
    area: 0.30
    latency: 0.20
agent:
  max_candidates: 2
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

    def fake_vivado(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir()
        power = 0.10 if candidate_dir.name == "baseline" else 0.08
        (reports / "utilization.rpt").write_text(
            "| Slice LUTs | 100 | 0 |\n| Slice Registers | 80 | 0 |\n| Block RAM Tile | 0 | 0 |\n| DSPs | 0 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.123\n", encoding="utf-8")
        (reports / "power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        (candidate_dir / "vivado.log").write_text("ok\n", encoding="utf-8")
        return VivadoRunResult(
            passed=True,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=candidate_dir / "vivado.log",
            stdout="ok\n",
            stderr="",
            returncode=0,
        )

    record = ProjectFlowController(config_path=config_path, vivado_runner=fake_vivado).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))

    assert record["final_status"] == "completed"
    assert [item["name"] for item in summary["ranked"]] == ["strategy_power", "baseline"]
    assert (run_dir / "final_recommendation.md").exists()
    assert (run_dir / "signoff_checklist.md").exists()
