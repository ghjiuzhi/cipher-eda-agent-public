# ICer Reusable EDA Agent Runtime

ICer is the reusable agent runtime for EDA-driven RTL projects. It owns the
orchestration code, tool adapters, report parsers, QoR evaluation, and Design
Passport records. Concrete IP projects such as AES or SM4 should live outside
this directory and call ICer through a `project.yaml` contract.

The original minimal demo still exists as an example:

1. Generate Verilog RTL from a task specification.
2. Verify it in the Ubuntu VM Docker image `rtl-agent-env:0.1`.
3. Feed tool logs back to the model.
4. Repair RTL until it passes or reaches the round limit.

## Setup

Create `.env` from `.env.example` and set `DEEPSEEK_API_KEY`.

Install Python dependency:

```bash
python -m pip install -r requirements.txt
```

Run a direct verifier check:

```bash
python -m icer_agent verify --rtl examples/adder/task/buggy_adder.v --tb examples/adder/task/tb_adder.v
```

Run the closed loop with a seeded buggy RTL:

```bash
python -m icer_agent run examples/adder/task/task.json --seed-bug
```

Run the closed loop from DeepSeek generation:

```bash
python -m icer_agent run examples/adder/task/task.json
```

Run an external project dry run:

```bash
python -m icer_agent run-project E:\Project\AES-Optimize\project.yaml --dry-run
```

For reusing the portable EDA agent runtime in another ASIC/IP project, see [docs/eda-agent-runtime-migration.md](docs/eda-agent-runtime-migration.md).
For the external `project.yaml` contract, see [docs/external-project-contract.md](docs/external-project-contract.md).

## Directory Roles

- `icer_agent/`: reusable runtime, tool adapters, LLM interfaces, and flow controllers.
- `tests/`: runtime tests.
- `docs/`: platform and external-project documentation.
- `templates/`: starter templates for external crypto IP projects.
- `examples/`: small runnable demos.
- `archive/`: historical runs, generated reports, and research documents.
