# EDA Agent Runtime Migration Guide

This guide explains how to reuse the ICer EDA agent runtime in a new ASIC or EDA project. The goal is to move from a CIC-specific flow to a portable runtime that can drive other IP blocks such as FIR, FFT, NTT, UART, CORDIC, or project-specific accelerators.

The runtime is not a replacement for VCS, Spyglass, Design Compiler, or a language model. It is the orchestration layer that decides what each stage may read or modify, how tool results are classified, which repair path is allowed, and what evidence must be written into the Design Passport.

## Runtime Positioning

The original CIC flow proved a document-to-EDA loop:

```text
allowed source text -> spec -> microarchitecture -> RTL/artifacts -> VCS -> Spyglass -> DC -> passport
```

The reusable runtime extracts the flow-control parts from that CIC implementation:

- Stage contracts define inputs, outputs, gates, readable files, writable files, and repair policy.
- Tool logs are classified into design, constraint, QoR, license, or infrastructure failures.
- Repair actions are selected from the failure class and the current stage policy.
- Evidence parsers turn logs and reports into structured metrics.
- QoR evaluators compare synthesis results against explicit targets.
- Design Passport records decisions, metrics, failure classes, repair actions, commands, and artifact paths.

DeepSeek or another LLM is only one backend. The controller should treat model output as an artifact proposal that must pass stage gates.

## Core Runtime Modules

| Module | Responsibility |
| --- | --- |
| `icer_agent.runtime.stage` | Defines `StageSpec` and `RepairPolicy`, the portable contract for a flow stage. |
| `icer_agent.runtime.context` | Defines `RunContext`, including run directory, flow id, top module, and collected metrics. |
| `icer_agent.runtime.executor` | Provides `EdaRuntimeExecutor`, a generic sequential stage executor for portable flows. |
| `icer_agent.runtime.classifier` | Classifies failures such as syntax errors, functional mismatches, lint errors, timing violations, constraint errors, license failures, and infrastructure failures. |
| `icer_agent.runtime.repair` | Maps a failure class and stage policy to a repair action such as `repair_rtl`, `repair_constraints`, or `qor_repair_rtl_or_constraints`. |
| `icer_agent.runtime.evidence` | Extracts structured evidence from VCS, Spyglass, and DC logs/reports. |
| `icer_agent.runtime.qor` | Evaluates timing, area, and power metrics against `QorTargets`. |
| `icer_agent.passport` | Writes the Design Passport, including metrics, failure class, repair action, and stage policy. |

## Migration Steps For A New IP

1. Define the IP target.
   - Pick a `flow_id`, for example `fir`, `fft`, or `ntt`.
   - Pick the fixed top module name.
   - Decide the expected artifact layout: `spec/`, `rtl/`, `tb/`, `models/`, `constraints/`, `scripts/`, `reports/`, and `outputs/`.

2. Create artifact generators.
   - Generate or collect the spec and microarchitecture.
   - Generate RTL, testbench, reference model, constraints, and EDA scripts.
   - Keep project-specific code generation outside the runtime. The runtime should orchestrate artifacts, not know FIR or FFT math.

3. Define stage contracts.
   - Use `StageSpec` for each stage.
   - Set `allowed_reads` and `allowed_writes` carefully. For example, a DC constraint failure may allow editing `constraints`, while a VCS syntax failure should usually edit `rtl`.
   - Set `RepairPolicy.max_attempts` for stages that may be repaired automatically.

4. Implement a stage runner.
   - For local stages, generate or validate artifacts and return `StageRunResult`.
   - For EDA stages, run the remote tool script and return command, log path, raw log, pass/fail, and metrics.
   - Use `parse_vcs_run`, `parse_spyglass_summary`, and `collect_dc_evidence` where applicable.

5. Run through `EdaRuntimeExecutor`.
   - Create a `RunContext`.
   - Create a `DesignPassport`.
   - Pass the stage list and stage runner into `EdaRuntimeExecutor`.
   - Treat the returned status as the flow result.

## Minimal Runtime Template

```python
from pathlib import Path

from icer_agent.passport import DesignPassport
from icer_agent.runtime.context import RunContext
from icer_agent.runtime.executor import EdaRuntimeExecutor, StageRunResult
from icer_agent.runtime.stage import RepairPolicy, StageSpec


stages = [
    StageSpec(
        name="front_sim",
        inputs=["rtl/fir_filter.v", "tb/tb_fir_filter.sv"],
        outputs=["reports/vcs_run.log"],
        allowed_reads=["rtl", "tb", "models"],
        allowed_writes=["rtl", "tb", "models"],
        gate="vcs_pass",
        repair_policy=RepairPolicy(max_attempts=3, editable_artifacts=["rtl", "tb", "models"]),
    ),
    StageSpec(
        name="lint",
        inputs=["rtl/fir_filter.v"],
        outputs=["reports/spyglass_summary.rpt"],
        allowed_reads=["rtl"],
        allowed_writes=["rtl"],
        gate="spyglass_no_fatal_error",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl"]),
    ),
    StageSpec(
        name="dc_synth",
        inputs=["rtl/fir_filter.v", "constraints/fir_filter.sdc"],
        outputs=["outputs/fir_filter_mapped.v", "outputs/fir_filter.sdc", "outputs/fir_filter.sdf"],
        allowed_reads=["rtl", "constraints"],
        allowed_writes=["rtl", "constraints"],
        gate="dc_clean_synth",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl", "constraints"]),
    ),
]


def run_stage(stage: StageSpec, context: RunContext) -> StageRunResult:
    # Project code decides how to run each stage.
    # The runtime only needs a normalized StageRunResult.
    raise NotImplementedError


run_dir = Path("runs/fir/example")
context = RunContext(run_dir=run_dir, flow_id="fir", top_module="fir_filter")
passport = DesignPassport(run_dir=run_dir, flow="fir")
status = EdaRuntimeExecutor(context=context, passport=passport, stage_runner=run_stage).run(stages)
passport.write()
```

## Evidence And QoR

The runtime should write structured evidence into the passport instead of only saving raw logs.

Useful default metrics:

- VCS: pass flag, number of checks, final output value, finish simulation time.
- Spyglass: fatal, error, warning, and info counts.
- DC: cell count, cell area, WNS, mapped netlist path, generated SDC path, generated SDF path.

QoR targets should be explicit. A safe first target is `min_slack_ns=0.0`. Area and power limits should only be added when the project has real budgets.

## Failure Classification And Repair

The runtime separates infrastructure failures from design failures:

- License failures stop the flow and are recorded as infrastructure failures.
- Syntax and lint errors usually repair RTL.
- Functional mismatches require auditing RTL, testbench, and reference model consistency.
- DC constraint errors repair SDC or tool scripts.
- Timing violations trigger QoR repair, usually RTL pipelining or constraint review.

This policy is what makes the controller portable. A new project should not hard-code "if VCS fails, ask the model to rewrite everything." The stage contract decides what can be changed.

## CIC Reference Implementation

The current CIC flow remains a reference client of the runtime concepts:

- It extracts only allowed PDF pages and records the source manifest.
- It generates spec and microarchitecture with the model.
- It records `rtl_llm_fallback` if model RTL generation fails and a local agent-generated RTL is used.
- It runs VCS, Spyglass, and DC on the remote EDA VM.
- It now records runtime-style metrics, failure classification data, repair actions, stage policy, and QoR evidence in the Design Passport.

CIC is not the runtime boundary. Treat it as the first flow adapter. New IPs should reuse the runtime modules and provide their own artifact generation and stage runner.

## Migration Checklist

- Define `flow_id` and top module.
- Define artifact directories and generated files.
- Create `StageSpec` objects for spec, RTL, simulation, lint, synthesis, and optional QoR stages.
- Implement a stage runner that returns `StageRunResult`.
- Parse tool logs into metrics and record them in the Design Passport.
- Set repair policies per stage.
- Keep source isolation rules explicit for document-driven flows.
- Verify with local tests before running remote EDA tools.

