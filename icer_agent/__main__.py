from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import get_settings
from .controller import RunController
from .cic_flow import CicFlowController
from .eda_runner import RemoteEdaRunner
from .llm import DeepSeekProvider, MockAesProvider, MockCicProvider, MockProvider
from .project_flow import ProjectFlowController
from .task import load_task
from .verifier import RemoteDockerVerifier


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m icer_agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify_parser = subparsers.add_parser("verify", help="Verify one RTL file against one testbench.")
    verify_parser.add_argument("--rtl", required=True, type=Path)
    verify_parser.add_argument("--tb", required=True, type=Path)
    verify_parser.add_argument("--timeout", type=int, default=30)
    verify_parser.add_argument("--remote")
    verify_parser.add_argument("--image")

    run_parser = subparsers.add_parser("run", help="Run generate/verify/repair loop for one task.")
    run_parser.add_argument("task", type=Path)
    run_parser.add_argument("--provider", choices=["deepseek", "mock"], default="deepseek")
    run_parser.add_argument("--seed-bug", action="store_true")
    run_parser.add_argument("--run-root", type=Path, default=Path("runs"))
    run_parser.add_argument("--remote")
    run_parser.add_argument("--image")

    cic_parser = subparsers.add_parser("cic-flow", help="Run the CIC document-to-EDA agent flow.")
    cic_parser.add_argument("--pdf", required=True, type=Path)
    cic_parser.add_argument("--provider", choices=["deepseek", "mock"], default="deepseek")
    cic_parser.add_argument("--skip-eda", action="store_true")
    cic_parser.add_argument("--run-root", type=Path, default=Path("runs"))
    cic_parser.add_argument("--remote", default="autumn@192.168.146.129")

    project_parser = subparsers.add_parser("run-project", help="Run an external ICer project from project.yaml.")
    project_parser.add_argument("config", type=Path)
    project_parser.add_argument("--provider", choices=["deepseek", "mock"], default="deepseek")
    project_parser.add_argument("--dry-run", action="store_true")
    project_parser.add_argument(
        "--focus-candidate",
        action="append",
        default=None,
        help="Run only the named configured candidate direction. Can be repeated.",
    )

    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "verify":
        remote = args.remote or settings.remote
        image = args.image or settings.docker_image
        verifier = RemoteDockerVerifier(remote=remote, image=image)
        result = verifier.verify(
            rtl_path=args.rtl.resolve(),
            tb_path=args.tb.resolve(),
            run_label=f"verify_{args.rtl.stem}",
            timeout_sec=args.timeout,
        )
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.passed else 1

    if args.command == "run":
        remote = args.remote or settings.remote
        image = args.image or settings.docker_image
        verifier = RemoteDockerVerifier(remote=remote, image=image)
        task = load_task(args.task.resolve())
        provider = (
            MockProvider()
            if args.provider == "mock"
            else DeepSeekProvider(
                api_key=settings.deepseek_api_key,
                base_url=settings.deepseek_base_url,
                model=settings.deepseek_model,
            )
        )
        record = RunController(
            task=task,
            provider=provider,
            verifier=verifier,
            run_root=args.run_root,
        ).run(seed_bug=args.seed_bug)
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0 if record["final_passed"] else 1

    if args.command == "cic-flow":
        provider = (
            MockCicProvider()
            if args.provider == "mock"
            else DeepSeekProvider(
                api_key=settings.deepseek_api_key,
                base_url=settings.deepseek_base_url,
                model=settings.deepseek_model,
            )
        )
        record = CicFlowController(
            provider=provider,
            run_root=args.run_root,
            eda_runner=RemoteEdaRunner(remote=args.remote),
        ).run(pdf_path=args.pdf, run_eda=not args.skip_eda)
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0 if record["final_status"] in {"artifacts_generated", "dc_synth_passed"} else 1

    if args.command == "run-project":
        provider = (
            MockAesProvider()
            if args.provider == "mock"
            else DeepSeekProvider(
                api_key=settings.deepseek_api_key,
                base_url=settings.deepseek_base_url,
                model=settings.deepseek_model,
            )
        )
        record = ProjectFlowController(
            config_path=args.config,
            provider=provider,
            focus_candidates=args.focus_candidate,
        ).run(dry_run=args.dry_run)
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0 if record["final_status"] in {"dry_run_ready", "vivado_not_run", "vivado_passed", "completed"} else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
