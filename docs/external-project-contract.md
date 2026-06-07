# External Project Contract

ICer should be called by concrete IP projects instead of containing every IP
project itself. Each external project provides a `project.yaml` file that tells
ICer where the RTL, testbench, constraints, run directory, target toolchain, and
optimization scenario live.

## Example

```yaml
project:
  name: aes-optimize
  algorithm: AES-128
  top_module: aes_top

source:
  mode: baseline_rtl
  original_project: D:/FPGA/AES128
  baseline_rtl_dir: rtl/baseline
  testbench_dir: tb/baseline
  constraints_dir: constraints
  runs_dir: runs

toolchain:
  primary: vivado
  vivado:
    executable: C:/Programs/Xilinx2023/Vivado/2023.2/bin/vivado.bat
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
```

Run:

```bash
python -m icer_agent run-project E:\Project\AES-Optimize\project.yaml
```

Dry run:

```bash
python -m icer_agent run-project E:\Project\AES-Optimize\project.yaml --dry-run
```

The runtime copies baseline artifacts into `runs/<timestamp>/candidates/baseline`
and writes `design_passport.json`. It does not modify the original source
project. Non-dry-run execution launches Vivado for each generated candidate and
emits PPA ranking plus signoff reports.
