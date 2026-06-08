import json
from pathlib import Path

import pytest

from icer_agent.mlkem_agent import MLKEMAgentController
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


def test_project_flow_routes_mlkem_autonomous_agent_to_mlkem_controller(monkeypatch, tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
  max_candidates: 1
flow:
  mode: autonomous_agent
llm:
  provider: deepseek
  timeout_sec: 6.0
""".strip(),
        encoding="utf-8",
    )
    calls = {}

    class FailingAesAgentController:
        def __init__(self, **_kwargs):
            raise AssertionError("ML-KEM autonomous projects must not instantiate AESAgentController")

    class FakeMlkemAgentController:
        def __init__(self, *, config, provider, synth_runner=None, implementation_runner=None, llm_timeout_sec=180.0, focus_candidates=None):
            calls["config"] = config
            calls["provider"] = provider
            calls["synth_runner"] = synth_runner
            calls["implementation_runner"] = implementation_runner
            calls["llm_timeout_sec"] = llm_timeout_sec
            calls["focus_candidates"] = focus_candidates

        def run(self, *, dry_run):
            calls["dry_run"] = dry_run
            return {"final_status": "dry_run_ready", "run_dir": "runs/mlkem/test"}

    class FakeProvider:
        pass

    monkeypatch.setattr("icer_agent.project_flow.AESAgentController", FailingAesAgentController)
    monkeypatch.setattr("icer_agent.project_flow.MLKEMAgentController", FakeMlkemAgentController)

    record = ProjectFlowController(config_path=config_path, provider=FakeProvider()).run(dry_run=True)

    assert record["final_status"] == "dry_run_ready"
    assert calls["config"].algorithm == "ML-KEM-512"
    assert calls["llm_timeout_sec"] == 6.0
    assert calls["dry_run"] is True


def test_mlkem_agent_dry_run_writes_algorithm_facts_without_touching_baseline(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    baseline_dir = project_dir / "rtl" / "baseline"
    tb_dir = project_dir / "tb" / "baseline"
    constraints_dir = project_dir / "constraints"
    baseline_dir.mkdir(parents=True)
    tb_dir.mkdir(parents=True)
    constraints_dir.mkdir()
    rtl_path = baseline_dir / "mlkem_top.v"
    original_rtl = "module mlkem_top; endmodule\n"
    rtl_path.write_text(original_rtl, encoding="utf-8")
    (tb_dir / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (constraints_dir / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
  constraints_dir: constraints
  runs_dir: runs
toolchain:
  primary: vivado
  vivado:
    executable: vivado
    part: xc7s50csga324-1
    clock_period_ns: 10.0
    implementation:
      enabled: true
scenario:
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  autonomy_mode: baseline_only
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    config = load_project_config(config_path)
    record = MLKEMAgentController(config=config, provider=object()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    facts = json.loads((run_dir / "analysis" / "algorithm_facts.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "candidate_manifest.json").read_text(encoding="utf-8"))
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    combined_text = (
        (run_dir / "analysis" / "algorithm_facts.json").read_text(encoding="utf-8")
        + "\n"
        + (run_dir / "auto_run_queue.json").read_text(encoding="utf-8")
        + "\n"
        + (run_dir / "mlkem_migration_report.md").read_text(encoding="utf-8")
    ).lower()

    assert record["final_status"] == "dry_run_ready"
    assert rtl_path.read_text(encoding="utf-8") == original_rtl
    assert (run_dir / "candidates" / "baseline" / "rtl" / "mlkem_top.v").exists()
    assert manifest["candidates"][0]["name"] == "baseline"
    assert manifest["candidates"][0]["algorithm"] == "ML-KEM-512"
    assert passport["steps"][0]["stage"] == "mlkem_project_load"
    assert facts["family"] == "post_quantum_kem"
    for token in ["kem", "ml-kem-512", "keygen", "encaps", "decaps", "ntt", "shake"]:
        assert token in combined_text
    for aes_marker in ["aesagentcontroller", "aes prompt", "aes repair", "aes latency"]:
        assert aes_marker not in combined_text


def test_mlkem_agent_dry_run_supports_mixed_verilog_and_vhdl_baseline(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    baseline_dir = project_dir / "rtl" / "baseline"
    tb_dir = project_dir / "tb" / "baseline"
    baseline_dir.mkdir(parents=True)
    tb_dir.mkdir(parents=True)
    (baseline_dir / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (baseline_dir / "Keccak1600.vhd").write_text("entity Keccak1600 is end entity;\n", encoding="utf-8")
    (tb_dir / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
toolchain:
  primary: vivado
  vivado:
    executable: vivado
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent: {}
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    config = load_project_config(config_path)
    record = MLKEMAgentController(config=config, provider=object()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    synth_tcl = (run_dir / "candidates" / "baseline" / "scripts" / "run_synth.tcl").read_text(encoding="utf-8")

    assert (run_dir / "candidates" / "baseline" / "rtl" / "Keccak1600.vhd").exists()
    assert "read_vhdl" in synth_tcl
    assert "*.vhd" in synth_tcl


def test_mlkem_agent_dry_run_copies_external_ip_and_reads_xci(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    baseline_dir = project_dir / "rtl" / "baseline"
    tb_dir = project_dir / "tb" / "baseline"
    ip_dir = project_dir / "ip" / "baseline" / "mult_gen_0"
    baseline_dir.mkdir(parents=True)
    tb_dir.mkdir(parents=True)
    ip_dir.mkdir(parents=True)
    (baseline_dir / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (tb_dir / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (ip_dir / "mult_gen_0.xci").write_text("<spirit:component />\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
toolchain:
  primary: vivado
  vivado:
    executable: vivado
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent: {}
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    config = load_project_config(config_path)
    record = MLKEMAgentController(config=config, provider=object()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    synth_tcl = (run_dir / "candidates" / "baseline" / "scripts" / "run_synth.tcl").read_text(encoding="utf-8")

    assert (run_dir / "candidates" / "baseline" / "ip" / "baseline" / "mult_gen_0" / "mult_gen_0.xci").exists()
    assert "read_ip" in synth_tcl
    assert "ip/*/*.xci" in synth_tcl
    assert "upgrade_ip" in synth_tcl
    assert "generate_target synthesis" in synth_tcl
    assert "synth_ip [get_ips]" in synth_tcl
    assert "synth_ip [get_ips] -force" not in synth_tcl
    assert "ip_dcp_files" in synth_tcl
    assert "Skipping synth_ip because generated IP DCP files are present" in synth_tcl
    assert "ip/*/*/hdl/*.vhd" not in synth_tcl
    assert "ip/*/*/synth/*.vhd" in synth_tcl


def test_mlkem_followup_candidate_reuses_generated_baseline_ip_cache(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    baseline_dir = project_dir / "rtl" / "baseline"
    tb_dir = project_dir / "tb" / "baseline"
    source_ip_dir = project_dir / "ip" / "baseline" / "mult_gen_0"
    baseline_dir.mkdir(parents=True)
    tb_dir.mkdir(parents=True)
    source_ip_dir.mkdir(parents=True)
    (baseline_dir / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (tb_dir / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (source_ip_dir / "mult_gen_0.xci").write_text("<spirit:component />\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
source:
  mode: baseline_rtl
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
toolchain:
  primary: vivado
  vivado:
    executable: vivado
    part: xc7s50csga324-1
    clock_period_ns: 10.0
scenario:
  name: area_first
agent: {}
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    run_dir = project_dir / "runs" / "manual"
    controller = MLKEMAgentController(config=load_project_config(config_path), provider=object())
    baseline_candidate = controller._prepare_candidate(run_dir, name="baseline")
    generated_ip = baseline_candidate / "ip" / "baseline" / "mult_gen_0" / "mult_gen_0.dcp"
    generated_ip.write_text("generated baseline dcp\n", encoding="utf-8")

    followup_candidate = controller._prepare_candidate(run_dir, name="mlkem_synth_area_optimized_high")

    assert (followup_candidate / "ip" / "baseline" / "mult_gen_0" / "mult_gen_0.dcp").read_text(encoding="utf-8") == (
        "generated baseline dcp\n"
    )


def test_mlkem_agent_full_run_writes_ppa_summary_from_fake_vivado(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  autonomy_mode: baseline_only
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    def fake_vivado(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir()
        (reports / "utilization.rpt").write_text(
            "| Slice LUTs | 4200 | 0 |\n| Slice Registers | 1300 | 0 |\n| Block RAM Tile | 0 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.234\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.42\n", encoding="utf-8")
        (candidate_dir / "vivado.log").write_text("mlkem synth ok\n", encoding="utf-8")
        return VivadoRunResult(
            passed=True,
            command=f"{executable} -mode batch -source {script_path.as_posix()}",
            log_path=candidate_dir / "vivado.log",
            stdout="ok\n",
            stderr="",
            returncode=0,
        )

    class FakeProvider:
        pass

    record = ProjectFlowController(config_path=config_path, provider=FakeProvider(), vivado_runner=fake_vivado).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))

    assert record["final_status"] == "completed"
    assert summary["ranked"][0]["name"] == "baseline"
    assert summary["ranked"][0]["metrics"]["lut"] == 4200
    assert any(step["stage"] == "mlkem_ppa_ranking" for step in passport["steps"])


def test_mlkem_agent_runs_optional_implementation_when_enabled(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
    implementation:
      enabled: true
      top_k: 1
scenario:
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  autonomy_mode: baseline_only
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    calls = []

    def fake_synth(candidate_dir, script_path, executable):
        calls.append(("synth", script_path.as_posix()))
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "utilization.rpt").write_text(
            "| Slice LUTs | 4200 | 0 |\n| Slice Registers | 1300 | 0 |\n| Block RAM Tile | 0 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.234\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.42\n", encoding="utf-8")
        (candidate_dir / "vivado_synth.log").write_text("synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", candidate_dir / "vivado_synth.log", "ok\n", "", 0)

    def fake_impl(candidate_dir, script_path, executable):
        calls.append(("implementation", script_path.as_posix()))
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "implementation_utilization.rpt").write_text(
            "| Slice LUTs | 4300 | 0 |\n| Slice Registers | 1320 | 0 |\n| Block RAM Tile | 1 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.111\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.45\n", encoding="utf-8")
        (candidate_dir / "vivado_impl.log").write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", candidate_dir / "vivado_impl.log", "ok\n", "", 0)

    config = load_project_config(config_path)
    record = MLKEMAgentController(
        config=config,
        provider=object(),
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    implementation = json.loads((run_dir / "candidates" / "baseline" / "implementation_metrics.json").read_text(encoding="utf-8"))

    assert record["final_status"] == "completed"
    assert calls == [("synth", "scripts/run_synth.tcl"), ("implementation", "scripts/run_implementation.tcl")]
    assert implementation["metrics"]["lut"] == 4300
    assert any(step["stage"] == "mlkem_implementation_baseline" for step in passport["steps"])


def test_mlkem_agent_autonomous_ppa_campaign_runs_generated_followup(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  max_campaign_iterations: 1
  max_followups_per_iteration: 2
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    calls = []
    lut_by_candidate = {
        "baseline": 6862,
        "mlkem_synth_area_optimized_high": 6400,
        "mlkem_synth_area_optimized_medium": 7000,
    }

    def fake_synth(candidate_dir, script_path, executable):
        calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut = lut_by_candidate[candidate_dir.name]
        (reports / "utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | 3900 | 0 |\n| Block RAM Tile | 4.5 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.300\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.33\n", encoding="utf-8")
        (candidate_dir / "vivado.log").write_text("mlkem synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, f"{executable} -mode batch -source {script_path.as_posix()}", candidate_dir / "vivado.log", "ok\n", "", 0)

    config = load_project_config(config_path)
    record = MLKEMAgentController(config=config, provider=object(), synth_runner=fake_synth).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))
    campaign_state = json.loads((run_dir / "mlkem_campaign_state.json").read_text(encoding="utf-8"))
    passport = json.loads((run_dir / "design_passport.json").read_text(encoding="utf-8"))
    followup_tcl = (run_dir / "candidates" / "mlkem_synth_area_optimized_high" / "scripts" / "run_synth.tcl").read_text(encoding="utf-8")

    assert record["final_status"] == "completed"
    assert calls == ["baseline", "mlkem_synth_area_optimized_high", "mlkem_synth_area_optimized_medium"]
    assert summary["ranked"][0]["name"] == "mlkem_synth_area_optimized_high"
    assert summary["ranked"][0]["metrics"]["lut"] == 6400
    assert "AreaOptimized_high" in followup_tcl
    assert campaign_state["iterations"][0]["generated_followups"] == [
        "mlkem_synth_area_optimized_high",
        "mlkem_synth_area_optimized_medium",
    ]
    assert campaign_state["best_by_iteration"][0]["name"] == "mlkem_synth_area_optimized_high"
    assert any(step["stage"] == "mlkem_ppa_campaign_iteration" for step in passport["steps"])
    assert (run_dir / "mlkem_campaign_summary.md").exists()


def test_mlkem_campaign_closes_worse_directives_and_advances_to_resource_mapping(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  max_campaign_iterations: 2
  max_followups_per_iteration: 2
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    calls = []
    lut_by_candidate = {
        "baseline": 6862,
        "mlkem_synth_area_optimized_high": 7000,
        "mlkem_synth_area_optimized_medium": 7100,
        "mlkem_resource_distributed_rom_lutram": 6500,
        "mlkem_resource_bram_preserve_large_memory": 6800,
    }

    def fake_synth(candidate_dir, script_path, executable):
        calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut = lut_by_candidate[candidate_dir.name]
        (reports / "utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | 3900 | 0 |\n| Block RAM Tile | 4.5 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.300\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.33\n", encoding="utf-8")
        (candidate_dir / "vivado.log").write_text("mlkem synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, f"{executable} -mode batch -source {script_path.as_posix()}", candidate_dir / "vivado.log", "ok\n", "", 0)

    config = load_project_config(config_path)
    record = MLKEMAgentController(config=config, provider=object(), synth_runner=fake_synth).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    decisions = json.loads((run_dir / "mlkem_auto_advance_decisions.json").read_text(encoding="utf-8"))
    campaign_state = json.loads((run_dir / "mlkem_campaign_state.json").read_text(encoding="utf-8"))
    summary_text = (run_dir / "mlkem_campaign_summary.md").read_text(encoding="utf-8")
    resource_tcl = (run_dir / "candidates" / "mlkem_resource_distributed_rom_lutram" / "scripts" / "run_synth.tcl").read_text(
        encoding="utf-8"
    )

    assert calls == [
        "baseline",
        "mlkem_synth_area_optimized_high",
        "mlkem_synth_area_optimized_medium",
        "mlkem_resource_distributed_rom_lutram",
        "mlkem_resource_bram_preserve_large_memory",
    ]
    assert decisions["evidence_level"] == "synth_only_pre_kat"
    assert decisions["decisions"]["mlkem_synth_area_optimized_high"]["action"] == "record_evidence_candidate_not_better"
    assert decisions["decisions"]["mlkem_resource_distributed_rom_lutram"]["action"] == "record_evidence_candidate_better_pre_kat"
    assert campaign_state["direction_states"]["vivado_synth_area_directive"]["status"] == "dominated"
    assert campaign_state["direction_states"]["vivado_synth_area_directive"]["closed"] is True
    assert campaign_state["direction_states"]["mlkem_resource_storage_mapping"]["status"] == "promoted"
    assert "mlkem_resource_distributed_rom_lutram" in campaign_state["generated_followups"]
    assert "ML-KEM resource mapping candidate" in resource_tcl
    assert "synth_only_pre_kat" in summary_text


def test_mlkem_campaign_runs_implementation_for_generated_followup_when_enabled(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
    implementation:
      enabled: true
scenario:
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  max_campaign_iterations: 1
  max_followups_per_iteration: 1
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    synth_calls = []
    implementation_calls = []

    def fake_synth(candidate_dir, script_path, executable):
        synth_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "utilization.rpt").write_text(
            "| Slice LUTs | 9000 | 0 |\n| Slice Registers | 3900 | 0 |\n| Block RAM Tile | 4.5 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.300\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.33\n", encoding="utf-8")
        (candidate_dir / "vivado.log").write_text("mlkem synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", candidate_dir / "vivado.log", "ok\n", "", 0)

    def fake_impl(candidate_dir, script_path, executable):
        implementation_calls.append(candidate_dir.name)
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut = 6862 if candidate_dir.name == "baseline" else 6400
        (reports / "implementation_utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | 3900 | 0 |\n| Block RAM Tile | 4.5 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.250\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text("Total On-Chip Power (W) 0.31\n", encoding="utf-8")
        (candidate_dir / "vivado_impl.log").write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", candidate_dir / "vivado_impl.log", "ok\n", "", 0)

    record = MLKEMAgentController(
        config=load_project_config(config_path),
        provider=object(),
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    summary = json.loads((run_dir / "ppa_summary.json").read_text(encoding="utf-8"))
    followup_impl = json.loads(
        (run_dir / "candidates" / "mlkem_synth_area_optimized_high" / "implementation_metrics.json").read_text(encoding="utf-8")
    )

    assert synth_calls == ["baseline", "mlkem_synth_area_optimized_high"]
    assert implementation_calls == ["baseline", "mlkem_synth_area_optimized_high"]
    assert followup_impl["metrics"]["lut"] == 6400
    assert summary["ranked"][0]["name"] == "mlkem_synth_area_optimized_high"
    assert summary["ranked"][0]["metrics"]["lut"] == 6400


def test_mlkem_campaign_records_area_improvement_even_when_weighted_power_tradeoff_loses(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
    implementation:
      enabled: true
scenario:
  name: area_first
  hard_constraints:
    timing_wns_min_ns: 0.0
  objective_weights:
    area: 0.70
    power: 0.20
    latency: 0.10
agent:
  max_candidates: 1
  max_campaign_iterations: 1
  max_followups_per_iteration: 1
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    def fake_synth(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        (reports / "utilization.rpt").write_text(
            "| Slice LUTs | 7000 | 0 |\n| Slice Registers | 3900 | 0 |\n| Block RAM Tile | 4.5 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "timing_summary.rpt").write_text("WNS(ns) 0.300\n", encoding="utf-8")
        (reports / "power.rpt").write_text("Total On-Chip Power (W) 0.33\n", encoding="utf-8")
        (candidate_dir / "vivado.log").write_text("mlkem synth ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado synth", candidate_dir / "vivado.log", "ok\n", "", 0)

    def fake_impl(candidate_dir, script_path, executable):
        reports = candidate_dir / "reports"
        reports.mkdir(exist_ok=True)
        lut = 6675 if candidate_dir.name == "baseline" else 6591
        power = 0.414 if candidate_dir.name == "baseline" else 0.545
        (reports / "implementation_utilization.rpt").write_text(
            f"| Slice LUTs | {lut} | 0 |\n| Slice Registers | 3934 | 0 |\n| Block RAM Tile | 4.5 | 0 |\n| DSPs | 2 | 0 |\n",
            encoding="utf-8",
        )
        (reports / "implementation_timing_summary.rpt").write_text("WNS(ns) 0.190\n", encoding="utf-8")
        (reports / "implementation_power.rpt").write_text(f"Total On-Chip Power (W) {power}\n", encoding="utf-8")
        (candidate_dir / "vivado_impl.log").write_text("impl ok\n", encoding="utf-8")
        return VivadoRunResult(True, "vivado impl", candidate_dir / "vivado_impl.log", "ok\n", "", 0)

    record = MLKEMAgentController(
        config=load_project_config(config_path),
        provider=object(),
        synth_runner=fake_synth,
        implementation_runner=fake_impl,
    ).run(dry_run=False)
    run_dir = Path(record["run_dir"])
    decisions = json.loads((run_dir / "mlkem_auto_advance_decisions.json").read_text(encoding="utf-8"))
    state = json.loads((run_dir / "mlkem_campaign_state.json").read_text(encoding="utf-8"))

    decision = decisions["decisions"]["mlkem_synth_area_optimized_high"]
    assert decision["action"] == "record_evidence_area_better_weighted_tradeoff_pre_kat"
    assert decision["lut_delta_vs_prior_best"] == -84.0
    assert state["direction_states"]["vivado_synth_area_directive"]["status"] == "area_tradeoff"
    assert state["direction_states"]["vivado_synth_area_directive"]["closed"] is False


def test_mlkem_dry_run_queue_includes_autonomous_campaign_followups(tmp_path):
    project_dir = tmp_path / "MLKEM-Optimize"
    (project_dir / "rtl" / "baseline").mkdir(parents=True)
    (project_dir / "tb" / "baseline").mkdir(parents=True)
    (project_dir / "constraints").mkdir()
    (project_dir / "rtl" / "baseline" / "mlkem_top.v").write_text("module mlkem_top; endmodule\n", encoding="utf-8")
    (project_dir / "tb" / "baseline" / "mlkem_top_tb.v").write_text("module mlkem_top_tb; endmodule\n", encoding="utf-8")
    (project_dir / "constraints" / "mlkem_top.xdc").write_text("create_clock -period 10 [get_ports clk]\n", encoding="utf-8")
    config_path = project_dir / "project.yaml"
    config_path.write_text(
        """
project:
  name: mlkem-optimize
  algorithm: ML-KEM-512
  top_module: mlkem_top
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
    implementation:
      enabled: true
scenario:
  name: area_first
agent:
  max_followups_per_iteration: 2
flow:
  mode: autonomous_agent
""".strip(),
        encoding="utf-8",
    )

    from icer_agent.project_config import load_project_config

    record = MLKEMAgentController(config=load_project_config(config_path), provider=object()).run(dry_run=True)
    run_dir = Path(record["run_dir"])
    queue = json.loads((run_dir / "auto_run_queue.json").read_text(encoding="utf-8"))

    assert [item["candidate"] for item in queue["queue"]] == [
        "baseline",
        "mlkem_synth_area_optimized_high",
        "mlkem_synth_area_optimized_medium",
    ]
    assert queue["queue"][1]["reason"] == "autonomous_campaign_followup"
    assert queue["queue"][1]["stages"] == ["synth", "ooc_implementation"]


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
