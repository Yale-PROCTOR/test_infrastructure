from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from test_infrastructure.core.agents import get_agent
from test_infrastructure.core.executor import (
    execute_generate,
    execute_run,
    execute_setup,
    execute_teardown,
)
from test_infrastructure.core.manifest import (
    read_manifest,
    read_project_strategy,
    read_project_target_kind,
)
from test_infrastructure.core.models import StrategyName, TestGenConfig
from test_infrastructure.core.registry import get_strategy_factories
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


def _add_strategy_options(parser: argparse.ArgumentParser) -> None:
    """Adds strategy-specific CLI arguments from all registered strategies.

    Avoids colliding option strings.
    """
    existing_opts = set(parser._option_string_actions.keys())
    for factory in get_strategy_factories().values():
        add_args_fn = getattr(factory, "add_cli_arguments", None)
        if callable(add_args_fn):
            temp_p = argparse.ArgumentParser(add_help=False)
            add_args_fn(temp_p)
            for action in temp_p._actions:
                if not any(opt in existing_opts for opt in action.option_strings):
                    for opt in action.option_strings:
                        existing_opts.add(opt)
                    parser._add_action(action)


def build_parser() -> argparse.ArgumentParser:
    """Constructs the unified CLI argument parser for test_infrastructure."""
    parser = argparse.ArgumentParser(
        prog="testinfra",
        description="Proctor Testing Infrastructure & Harness Platform",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    # Common parent parser for subcommands needing project-dir and debug
    project_parser = argparse.ArgumentParser(
        add_help=False,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    project_parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    project_parser.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to Rust project",
    )

    # Common parent parser for subcommands executing tests with timeout & coverage
    base_parser = argparse.ArgumentParser(
        parents=[project_parser],
        add_help=False,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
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

    # 1. setup subcommand
    setup_p = subparsers.add_parser(
        "setup",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Scaffold test harness and dev-dependencies",
    )
    setup_strategies = setup_p.add_subparsers(dest="strategy", required=True)
    for name, factory in get_strategy_factories().items():
        p = setup_strategies.add_parser(
            name,
            parents=[base_parser],
            formatter_class=argparse.ArgumentDefaultsHelpFormatter,
            help=f"Setup test harness via '{name}' strategy",
        )
        p.add_argument(
            "--target-kind",
            choices=["lib", "bin"],
            required=True,
            help="Target project kind ('lib' or 'bin')",
        )
        p.add_argument(
            "--overwrite",
            "--force",
            dest="overwrite",
            action="store_true",
            help="Overwrite existing test harness files",
        )
        add_args_fn = getattr(factory, "add_cli_arguments", None)
        if callable(add_args_fn):
            add_args_fn(p)

    # 2. run subcommand
    run_p = subparsers.add_parser(
        "run",
        parents=[base_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Run tests and parse results (auto-scaffolding harness if missing)",
    )
    run_p.add_argument(
        "strategy",
        nargs="?",
        default=None,
        choices=list(get_strategy_factories().keys()),
        help=(
            "Testing strategy (e.g. rstest, cando2). "
            "If omitted, resolved from testinfra.toml"
        ),
    )
    run_p.add_argument(
        "--target-kind",
        choices=["lib", "bin"],
        default=None,
        help=(
            "Target project kind ('lib' or 'bin'). "
            "If omitted, resolved from testinfra.toml"
        ),
    )
    run_p.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output test evaluation results as serialized JSON to stdout",
    )
    run_p.add_argument(
        "--auto-complete",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Automatically complete expected outputs for qualifying test vectors",
    )
    _add_strategy_options(run_p)

    # 3. generate subcommand (full convergence loop)
    gen_p = subparsers.add_parser(
        "generate",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Run autonomous iterative test generation loop with a coding agent",
    )
    gen_strategies = gen_p.add_subparsers(dest="strategy", required=True)
    for name, factory in get_strategy_factories().items():
        p = gen_strategies.add_parser(
            name,
            parents=[base_parser],
            formatter_class=argparse.ArgumentDefaultsHelpFormatter,
            help=f"Generate tests via '{name}' strategy",
        )
        p.add_argument(
            "--target-kind",
            choices=["lib", "bin"],
            required=True,
            help="Target project kind ('lib' or 'bin')",
        )
        mode_group = p.add_mutually_exclusive_group(required=True)
        mode_group.add_argument(
            "--run-dir",
            type=Path,
            default=None,
            help=(
                "Base run directory mapping to canonical out/rust, out/artifacts, work"
            ),
        )
        mode_group.add_argument(
            "--in-place",
            action="store_true",
            default=False,
            help=(
                "Run test generation directly in-place on the target project directory"
            ),
        )
        p.add_argument(
            "--agent",
            type=str,
            default=TestGenConfig.model_fields["agent"].default,
            help="Agent binary to use",
        )
        p.add_argument(
            "--model",
            type=str,
            default=TestGenConfig.model_fields["model"].default,
            help="Model identifier for agent binary",
        )
        p.add_argument(
            "--attempts",
            type=int,
            default=TestGenConfig.model_fields["attempts"].default,
            help="Maximum loop iteration attempts",
        )
        p.add_argument(
            "--skeleton-format",
            choices=["json", "markdown", "all"],
            default="json",
            help="Format of symbolic AST skeleton to generate (default: json)",
        )
        p.add_argument(
            "--auto-complete",
            action=argparse.BooleanOptionalAction,
            default=True,
            help="Automatically complete expected outputs for qualifying test vectors",
        )
        add_args_fn = getattr(factory, "add_cli_arguments", None)
        if callable(add_args_fn):
            add_args_fn(p)

    # 4. teardown subcommand
    teardown_p = subparsers.add_parser(
        "teardown",
        parents=[project_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Teardown test harness, vectors, and strategy artifacts",
    )
    teardown_p.add_argument(
        "strategy",
        nargs="?",
        default=None,
        choices=list(get_strategy_factories().keys()),
        help=(
            "Testing strategy (e.g. rstest, cando2). "
            "If omitted, resolved from testinfra.toml"
        ),
    )
    _add_strategy_options(teardown_p)

    # 5. stage subcommand (Proctor envelope)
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

    # 6. skeleton subcommand (extract symbolic project skeleton)
    skeleton_p = subparsers.add_parser(
        "skeleton",
        parents=[project_parser],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        help="Extract symbolic project AST skeleton (JSON or Markdown)",
    )
    skeleton_p.add_argument(
        "--format",
        choices=["json", "markdown", "all"],
        default="json",
        help="Output format for skeleton (json, markdown, or all)",
    )
    skeleton_p.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help=(
            "Output file path (for json/markdown) or directory/base path (for all). "
            "If omitted: <project-dir>/SKELETON.<ext>"
        ),
    )

    return parser


def resolve_runner(
    project_dir: Path, requested_runner: Path | str | None
) -> Path | None:
    """Resolves runner directory from argument or project manifest."""
    if requested_runner:
        return resolve_cli_path(requested_runner)
    manifest = read_manifest(project_dir)
    if manifest:
        runner_val = manifest.metadata.get("runner") or (
            manifest.metadata.get("cando2", {}).get("runner")
            if isinstance(manifest.metadata.get("cando2"), dict)
            else None
        )
        if runner_val:
            return resolve_cli_path(project_dir / str(runner_val))
    return None


def resolve_strategy_name(
    project_dir: Path, requested_strategy: str | None, command: str
) -> StrategyName | None:
    """Resolves strategy name from argument or project manifest."""
    strategy_name = requested_strategy or read_project_strategy(project_dir)
    if not strategy_name:
        logger.error(
            "No test strategy specified and 'testinfra.toml' was not found in "
            "project: %s. Specify strategy explicitly via "
            "'testinfra %s <strategy>' or run 'testinfra setup <strategy>'.",
            project_dir,
            command,
        )
        return None
    if strategy_name not in ("cando2", "rstest"):
        logger.error(
            "Unknown test generation strategy '%s'. Supported: ('cando2', 'rstest')",
            strategy_name,
        )
        return None
    return strategy_name


def resolve_target_kind(
    project_dir: Path, requested_target_kind: str | None
) -> Literal["lib", "bin"] | None:
    """Resolves project target kind (lib or bin) from argument or project manifest."""
    if requested_target_kind in ("lib", "bin"):
        return requested_target_kind
    manifest_kind = read_project_target_kind(project_dir)
    if manifest_kind in ("lib", "bin"):
        return manifest_kind
    return None


def handle_stage(args: argparse.Namespace) -> int:
    """Handles the 'stage' subcommand by delegating to run_stage()."""
    input_path = resolve_cli_path(args.input)
    output_path = resolve_cli_path(args.output)
    if not input_path or not output_path:
        logger.error("Invalid input or output path for stage")
        return 1
    return run_stage(input_path, output_path)


def handle_skeleton(args: argparse.Namespace) -> int:
    """Handles the 'skeleton' subcommand to extract symbolic project AST."""
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    from test_infrastructure.core.skeleton import SkeletonExtractor

    try:
        extractor = SkeletonExtractor()
        output_file = resolve_cli_path(args.output)
        out = extractor.write_skeleton(project_dir, output_file, format=args.format)
        out_str = ", ".join(str(p) for p in out) if isinstance(out, list) else str(out)
        logger.info("Skeleton generated successfully: %s", out_str)
        return 0
    except Exception as e:
        logger.error("Failed to generate skeleton: %s", e, exc_info=args.debug)
        return 1


def handle_setup(args: argparse.Namespace) -> int:
    """Handles the 'setup' subcommand to scaffold test harnesses."""
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    strategy_name = resolve_strategy_name(project_dir, args.strategy, "setup")
    if not strategy_name:
        return 1

    target_kind = resolve_target_kind(project_dir, args.target_kind)
    runner_path = resolve_runner(project_dir, getattr(args, "runner", None))

    config = TestGenConfig(
        command="setup",
        strategy=strategy_name,
        target_kind=target_kind,
        timeout_s=args.timeout,
        bin_override=resolve_cli_path(args.bin_override),
        lib_override=resolve_cli_path(args.lib_override),
        vectors=resolve_cli_path(args.vectors),
        runner=runner_path,
        cando2_path=resolve_cli_path(getattr(args, "cando_path", None)),
        vector_timeout_s=getattr(args, "vector_timeout", 30.0),
    )
    try:
        execute_setup(config, project_dir, overwrite=args.overwrite)
        logger.info("Successfully set up test harness.")
        return 0
    except Exception as e:
        logger.error("Setup failed: %s", e, exc_info=args.debug)
        return 1


def handle_run(args: argparse.Namespace) -> int:
    """Handles the 'run' subcommand to execute test suites and check convergence."""
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    strategy_name = resolve_strategy_name(project_dir, args.strategy, "run")
    if not strategy_name:
        return 1

    target_kind = resolve_target_kind(project_dir, args.target_kind)
    runner_path = resolve_runner(project_dir, getattr(args, "runner", None))

    config = TestGenConfig(
        command="run",
        strategy=strategy_name,
        target_kind=target_kind,
        timeout_s=args.timeout,
        collect_coverage=args.coverage,
        min_coverage=args.min_coverage,
        complete_vectors=bool(args.auto_complete),
        bin_override=resolve_cli_path(args.bin_override),
        lib_override=resolve_cli_path(args.lib_override),
        vectors=resolve_cli_path(args.vectors),
        runner=runner_path,
        cando2_path=resolve_cli_path(getattr(args, "cando_path", None)),
        vector_timeout_s=getattr(args, "vector_timeout", 30.0),
    )
    try:
        eval_res, converged = execute_run(config, project_dir)
        if args.json:
            print(eval_res.model_dump_json(indent=2))
        else:
            print(eval_res.summary)
        return 0 if converged else 1
    except Exception as e:
        logger.error("Test execution failed: %s", e, exc_info=args.debug)
        return 1


def handle_generate(args: argparse.Namespace) -> int:
    """Handles the 'generate' subcommand to run the autonomous test generation loop."""
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    strategy_name = resolve_strategy_name(project_dir, args.strategy, "generate")
    if not strategy_name:
        return 1

    target_kind = resolve_target_kind(project_dir, args.target_kind)
    runner_path = resolve_runner(project_dir, getattr(args, "runner", None))

    run_dir_path = resolve_cli_path(args.run_dir)
    if run_dir_path is not None:
        out_rust = run_dir_path / "out" / "rust"
        out_artifacts = run_dir_path / "out" / "artifacts"
        work_dir = run_dir_path / "work"
        out_rust.parent.mkdir(parents=True, exist_ok=True)
        out_artifacts.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        target_artifacts = out_artifacts
    else:
        out_rust = None
        target_artifacts = None

    config = TestGenConfig(
        command="generate",
        strategy=strategy_name,
        target_kind=target_kind,
        skeleton_format=args.skeleton_format,
        agent=args.agent,
        model=args.model,
        attempts=args.attempts,
        timeout_s=args.timeout,
        collect_coverage=args.coverage,
        min_coverage=args.min_coverage,
        complete_vectors=bool(args.auto_complete),
        bin_override=resolve_cli_path(args.bin_override),
        lib_override=resolve_cli_path(args.lib_override),
        vectors=resolve_cli_path(args.vectors),
        runner=runner_path,
        cando2_path=resolve_cli_path(getattr(args, "cando_path", None)),
        vector_timeout_s=getattr(args, "vector_timeout", 30.0),
    )

    def _do_generate() -> int:
        if out_rust is not None:
            target_workspace = WorkspaceManager.stage_project(
                project_dir, out_rust, skeleton_format=args.skeleton_format
            )
        else:
            target_workspace = project_dir

        logger.info(
            "Running test generation loop on %s with strategy '%s' and agent '%s'",
            target_workspace,
            config.strategy,
            config.agent,
        )
        try:
            agent = get_agent(config.agent, model=config.model)
            res = execute_generate(
                config,
                target_workspace,
                agent=agent,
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
        except Exception as e:
            logger.error("Test generation failed: %s", e, exc_info=args.debug)
            return 1

    if target_artifacts is not None:
        with redirect_streams(target_artifacts / "testinfra.log"):
            return _do_generate()
    return _do_generate()


def handle_teardown(args: argparse.Namespace) -> int:
    """Handles the 'teardown' subcommand to clean up test harness artifacts."""
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    strategy_name = resolve_strategy_name(project_dir, args.strategy, "teardown")
    if not strategy_name:
        return 1

    runner_path = resolve_runner(project_dir, getattr(args, "runner", None))

    config = TestGenConfig(
        command="teardown",
        strategy=strategy_name,
        runner=runner_path,
        cando2_path=resolve_cli_path(getattr(args, "cando_path", None)),
        vector_timeout_s=getattr(args, "vector_timeout", 30.0),
    )
    try:
        execute_teardown(config, project_dir)
        logger.info("Teardown completed successfully.")
        return 0
    except Exception as e:
        logger.error("Teardown failed: %s", e, exc_info=args.debug)
        return 1


COMMAND_HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "stage": handle_stage,
    "skeleton": handle_skeleton,
    "setup": handle_setup,
    "run": handle_run,
    "generate": handle_generate,
    "teardown": handle_teardown,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = logging.DEBUG if args.debug else logging.INFO
    setup_logging(level=log_level)

    handler = COMMAND_HANDLERS.get(args.command)
    if handler is None:
        logger.error("Unknown command: %s", args.command)
        return 1
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
