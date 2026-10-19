from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from test_infrastructure.core.agents import get_agent
from test_infrastructure.core.executor import execute_command
from test_infrastructure.core.manifest import (
    read_proctor_target_kind,
    read_project_runner,
    read_project_strategy,
    read_testinfra_target_kind,
)
from test_infrastructure.core.models import (
    EvaluationResult,
    StrategyName,
    TestGenConfig,
    TestGenRunResult,
)
from test_infrastructure.core.registry import get_strategy_factories
from test_infrastructure.core.workspace import (
    WorkspaceManager,
    redirect_streams,
    setup_logging,
)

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

    # 5. skeleton subcommand (extract symbolic project skeleton)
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
    return read_project_runner(project_dir)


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
    proctor_kind = read_proctor_target_kind(project_dir)
    if proctor_kind in ("lib", "bin"):
        return proctor_kind  # type: ignore[return-value]
    manifest_kind = read_testinfra_target_kind(project_dir)
    if manifest_kind in ("lib", "bin"):
        return manifest_kind
    return None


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


def build_cli_config(args: argparse.Namespace) -> tuple[Path, TestGenConfig] | None:
    """Validates CLI paths, resolves manifest defaults, and constructs TestGenConfig."""
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return None

    strategy_name = resolve_strategy_name(
        project_dir, getattr(args, "strategy", None), args.command
    )
    if not strategy_name:
        return None

    target_kind = resolve_target_kind(project_dir, getattr(args, "target_kind", None))
    runner_path = resolve_runner(project_dir, getattr(args, "runner", None))

    try:
        config = TestGenConfig(
            command=args.command,
            strategy=strategy_name,
            target_kind=target_kind,
            skeleton_format=getattr(args, "skeleton_format", "json"),
            agent=getattr(args, "agent", "opencode"),
            model=getattr(args, "model", None),
            attempts=getattr(args, "attempts", 3),
            timeout_s=getattr(args, "timeout", 900.0),
            collect_coverage=getattr(args, "coverage", False),
            min_coverage=getattr(args, "min_coverage", None),
            complete_vectors=bool(getattr(args, "auto_complete", False)),
            bin_override=resolve_cli_path(getattr(args, "bin_override", None)),
            lib_override=resolve_cli_path(getattr(args, "lib_override", None)),
            vectors=resolve_cli_path(getattr(args, "vectors", None)),
            runner=runner_path,
            cando2_path=resolve_cli_path(getattr(args, "cando_path", None)),
            vector_timeout_s=getattr(args, "vector_timeout", 30.0),
        )
    except Exception as e:
        logger.error("Configuration error: %s", e)
        return None
    return project_dir, config


def render_cli_output(
    config: TestGenConfig,
    result: EvaluationResult | TestGenRunResult | None,
    success: bool,
    args: argparse.Namespace,
) -> int:
    """Renders execution results to terminal/logs and returns the process exit code."""
    if config.command == "setup":
        logger.info("Successfully set up test harness.")
        return 0

    if config.command == "teardown":
        logger.info("Teardown completed successfully.")
        return 0

    if config.command == "run":
        assert isinstance(result, EvaluationResult)
        if getattr(args, "json", False):
            print(result.model_dump_json())
        else:
            print(result.summary)
        return 0 if success else 1

    if config.command == "generate":
        assert isinstance(result, TestGenRunResult)
        print(result.final_evaluation.summary)
        if not success:
            logger.error("Test generation did not converge.")
            return 1
        logger.info(
            "Test generation successfully converged in %d iteration(s)!",
            result.iterations,
        )
        return 0

    return 0 if success else 1


def run_cli_command(args: argparse.Namespace) -> int:
    """Executes a command (setup, run, generate, teardown) via execute_command."""
    resolved = build_cli_config(args)
    if not resolved:
        return 1
    project_dir, config = resolved

    run_dir_path = resolve_cli_path(getattr(args, "run_dir", None))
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

    def _execute() -> int:
        target_workspace = (
            WorkspaceManager.stage_project(
                project_dir, out_rust, skeleton_format=config.skeleton_format
            )
            if out_rust is not None
            else project_dir
        )

        agent = None
        if config.command == "generate":
            logger.info(
                "Running test generation loop on %s with strategy '%s' and agent '%s'",
                target_workspace,
                config.strategy,
                config.agent,
            )
            agent = get_agent(config.agent, model=config.model)

        try:
            overwrite = bool(getattr(args, "overwrite", False))
            result, success = execute_command(
                config=config,
                workspace_dir=target_workspace,
                agent=agent,
                artifacts_dir=target_artifacts,
                overwrite=overwrite,
            )
            return render_cli_output(config, result, success, args)
        except Exception as e:
            action_name = {
                "setup": "Setup",
                "run": "Test execution",
                "generate": "Test generation",
                "teardown": "Teardown",
            }.get(config.command, config.command.capitalize())
            logger.error(
                "%s failed: %s",
                action_name,
                e,
                exc_info=args.debug,
            )
            return 1

    if target_artifacts is not None:
        with redirect_streams(target_artifacts / "testinfra.log"):
            return _execute()
    return _execute()


COMMAND_HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "skeleton": handle_skeleton,
    "setup": run_cli_command,
    "run": run_cli_command,
    "generate": run_cli_command,
    "teardown": run_cli_command,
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
