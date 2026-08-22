from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from test_infrastructure.core.agent import get_agent
from test_infrastructure.core.loop import ConvergenceLoop
from test_infrastructure.core.models import TestGenConfig
from test_infrastructure.core.registry import get_strategy
from test_infrastructure.core.workspace import (
    WorkspaceManager,
    redirect_streams,
    setup_logging,
)
from test_infrastructure.stage import run_stage

logger = logging.getLogger(__name__)


def resolve_cli_path(p: Path | str | None) -> Path | None:
    """Resolves CLI path arguments respecting caller PWD for uv / subprocesses."""
    if p is None:
        return None
    path = Path(p)
    if path.is_absolute():
        return path
    pwd = os.environ.get("PWD")
    if pwd:
        pwd_path = Path(pwd)
        if pwd_path.is_dir():
            return (pwd_path / path).resolve()
    return path.resolve()


def build_parser() -> argparse.ArgumentParser:
    """Constructs the unified CLI argument parser for test_infrastructure."""
    parser = argparse.ArgumentParser(
        prog="testinfra",
        description="Proctor Testing Infrastructure & Harness Platform",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    # Common parent parser for workspace commands
    base_parser = argparse.ArgumentParser(
        add_help=False,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    base_parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    base_parser.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to Rust project",
    )
    base_parser.add_argument(
        "--strategy",
        type=str,
        default=TestGenConfig.model_fields["strategy"].default,
        help="Test generation strategy",
    )
    base_parser.add_argument(
        "--vectors",
        type=Path,
        default=TestGenConfig.model_fields["vectors"].default,
        help="Directory with initial test vector JSONs",
    )
    base_parser.add_argument(
        "--bin-override",
        type=Path,
        default=TestGenConfig.model_fields["bin_override"].default,
        help="Path to pre-compiled or instrumented binary override",
    )
    base_parser.add_argument(
        "--lib-override",
        type=Path,
        default=TestGenConfig.model_fields["lib_override"].default,
        help="Path to pre-compiled or instrumented library override (.rlib)",
    )
    base_parser.add_argument(
        "--timeout",
        type=float,
        default=TestGenConfig.model_fields["timeout_s"].default,
        help="Timeout in seconds for operations",
    )
    base_parser.add_argument(
        "--coverage",
        action="store_true",
        default=TestGenConfig.model_fields["collect_coverage"].default,
        help="Collect LLVM code coverage via cargo-llvm-cov",
    )
    base_parser.add_argument(
        "--min-coverage",
        type=float,
        default=TestGenConfig.model_fields["min_coverage"].default,
        help="Minimum line coverage percentage required for convergence",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # setup subcommand
    setup_p = subparsers.add_parser(
        "setup",
        parents=[base_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Scaffold test harness and dev-dependencies",
    )
    setup_p.add_argument(
        "--overwrite",
        "--force",
        dest="overwrite",
        action="store_true",
        help="Overwrite existing test harness files",
    )

    # run subcommand
    run_p = subparsers.add_parser(
        "run",
        parents=[base_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Run tests and parse results (auto-scaffolding harness if missing)",
    )
    run_p.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output test evaluation results as serialized JSON to stdout",
    )

    # generate subcommand (full convergence loop)
    gen_p = subparsers.add_parser(
        "generate",
        parents=[base_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Run autonomous iterative test generation loop with a coding agent",
    )
    mode_group = gen_p.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--run-dir",
        type=Path,
        default=None,
        help="Base run directory mapping to canonical out/rust, out/artifacts, work",
    )
    mode_group.add_argument(
        "--in-place",
        action="store_true",
        default=False,
        help="Run test generation directly in-place on the target project directory",
    )
    gen_p.add_argument(
        "--agent",
        type=str,
        default=TestGenConfig.model_fields["agent"].default,
        help="Agent binary to use",
    )
    gen_p.add_argument(
        "--model",
        type=str,
        default=TestGenConfig.model_fields["model"].default,
        help="Model identifier for agent binary",
    )
    gen_p.add_argument(
        "--attempts",
        type=int,
        default=TestGenConfig.model_fields["attempts"].default,
        help="Maximum loop iteration attempts",
    )

    # teardown subcommand
    subparsers.add_parser(
        "teardown",
        parents=[base_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Teardown test harness, vectors, nextest config, and dev-dependencies",
    )

    # stage subcommand (Proctor envelope)
    stage_p = subparsers.add_parser(
        "stage",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Run test generation stage via Proctor envelope (stage_input.json)",
    )
    stage_p.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    stage_p.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Path to stage_input.json",
    )
    stage_p.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Path to stage_output.json",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = logging.DEBUG if args.debug else logging.INFO
    setup_logging(level=log_level)

    if args.command == "stage":
        input_path = resolve_cli_path(args.input)
        output_path = resolve_cli_path(args.output)
        if not input_path or not output_path:
            logger.error("Invalid input or output path for stage")
            return 1
        return run_stage(input_path, output_path)

    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    vectors_path = resolve_cli_path(getattr(args, "vectors", None))
    bin_override_path = resolve_cli_path(getattr(args, "bin_override", None))
    lib_override_path = resolve_cli_path(getattr(args, "lib_override", None))
    run_dir_path = resolve_cli_path(getattr(args, "run_dir", None))

    config = TestGenConfig(
        strategy=args.strategy,
        agent=getattr(args, "agent", TestGenConfig.model_fields["agent"].default),
        model=getattr(args, "model", None),
        attempts=getattr(
            args,
            "attempts",
            TestGenConfig.model_fields["attempts"].default,
        ),
        timeout_s=args.timeout,
        bin_override=bin_override_path,
        lib_override=lib_override_path,
        vectors=vectors_path,
        collect_coverage=getattr(args, "coverage", False),
        min_coverage=getattr(args, "min_coverage", None),
    )

    if args.command == "teardown":
        logger.info("Tearing down test artifacts in %s", project_dir)
        try:
            strategy = get_strategy(config.strategy)
            strategy.teardown(project_dir)
            logger.info("Teardown completed successfully.")
            return 0
        except Exception as e:
            logger.error("Teardown failed: %s", e, exc_info=args.debug)
            return 1

    if args.command == "setup":
        try:
            logger.info(
                "Setting up test harness in %s using strategy '%s'",
                project_dir,
                config.strategy,
            )
            strategy = get_strategy(
                config.strategy,
                bin_override=config.bin_override,
                lib_override=config.lib_override,
            )
            strategy.setup_workspace(
                project_dir=project_dir,
                initial_assets=config.vectors,
                timeout_s=config.timeout_s,
                overwrite=getattr(args, "overwrite", False),
            )
            logger.info("Successfully set up test harness.")
            return 0
        except Exception as e:
            logger.error("Setup failed: %s", e, exc_info=args.debug)
            return 1

    if args.command == "run":
        try:
            strategy = get_strategy(
                config.strategy,
                bin_override=config.bin_override,
                lib_override=config.lib_override,
            )
            # Ensure harness and dev-dependencies are set up non-destructively
            strategy.setup_workspace(
                project_dir=project_dir,
                initial_assets=config.vectors,
                timeout_s=config.timeout_s,
                overwrite=False,
            )

            logger.info(
                "Running tests in %s using strategy '%s'",
                project_dir,
                config.strategy,
            )
            collect_cov = config.collect_coverage or config.min_coverage is not None
            eval_res = strategy.evaluate(
                project_dir,
                timeout_s=config.timeout_s,
                collect_coverage=collect_cov,
            )

            if getattr(args, "json", False):
                print(eval_res.model_dump_json(indent=2))
            else:
                print(eval_res.summary)

            if not strategy.is_converged(eval_res, min_coverage=config.min_coverage):
                return 1
            return 0
        except Exception as e:
            logger.error("Test execution failed: %s", e, exc_info=args.debug)
            return 1

    if args.command == "generate":
        if run_dir_path is not None:
            out_rust = run_dir_path / "out" / "rust"
            out_artifacts = run_dir_path / "out" / "artifacts"
            work_dir = run_dir_path / "work"
            out_rust.parent.mkdir(parents=True, exist_ok=True)
            out_artifacts.mkdir(parents=True, exist_ok=True)
            work_dir.mkdir(parents=True, exist_ok=True)
            target_workspace = WorkspaceManager.stage_project(project_dir, out_rust)
            target_artifacts = out_artifacts
        else:
            target_workspace = project_dir
            target_artifacts = None

        def _do_generate() -> int:
            logger.info(
                "Running test generation loop on %s with strategy '%s' and agent '%s'",
                target_workspace,
                config.strategy,
                config.agent,
            )
            try:
                agent = get_agent(config.agent, model=config.model)
            except Exception as e:
                logger.error(
                    "Failed to initialize agent '%s': %s",
                    config.agent,
                    e,
                    exc_info=args.debug,
                )
                return 1

            try:
                strategy = get_strategy(
                    config.strategy,
                    bin_override=config.bin_override,
                    lib_override=config.lib_override,
                )
            except Exception as e:
                logger.error(
                    "Failed to initialize strategy: %s", e, exc_info=args.debug
                )
                return 1

            loop = ConvergenceLoop(strategy=strategy, agent=agent, config=config)
            res = loop.run(
                workspace_dir=target_workspace,
                initial_assets=config.vectors,
                artifacts_dir=target_artifacts,
            )
            print(res.final_evaluation.summary)
            if not res.success:
                logger.error("Test generation did not converge.")
                return 1
            logger.info(
                "Test generation successfully converged in %d iteration(s)!",
                res.iterations,
            )
            return 0

        if target_artifacts is not None:
            with redirect_streams(target_artifacts / "testinfra.log"):
                return _do_generate()
        return _do_generate()

    return 0


if __name__ == "__main__":
    sys.exit(main())
