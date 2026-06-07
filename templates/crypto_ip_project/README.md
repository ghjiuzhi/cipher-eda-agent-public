# Crypto IP Optimization Project

This template is for an external project that calls ICer through `project.yaml`.
Keep the baseline RTL and generated runs in this project, not inside the ICer
runtime repository.

Suggested layout:

- `docs/`: roadmap and experiment notes.
- `third_party/`: original imported source snapshots.
- `rtl/baseline/`: clean synthesizable baseline RTL.
- `tb/baseline/`: baseline testbench.
- `models/`: golden references.
- `constraints/`: Vivado XDC files.
- `runs/`: ICer-generated candidates, reports, passports, and checklists.
