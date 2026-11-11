from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from test_infrastructure.core.agents import get_agent
from test_infrastructure.core.executor import execute_command
from test_infrastructure.core.manifest import (
    read_project_runner,
    read_project_strategy,
    resolve_declared_target_kind,
)
from test_infrastructure.core.models import (
    DEFAULT_VECTOR_TIMEOUT_S,
    EvaluationResult,
    StrategyName,
    TestGenConfig,
    TestGenRunResult,
)
from test_infrastructure.core.registry import get_strategy_factories
from test_infrastructure.core.render import render_evaluation
from test_infrastructure.core.workspace import (
    WorkspaceManager,
    redirect_streams,
    setup_logging,
)

logger = logging.getLogger(__name__)

# Process exit codes. `run --json` prints exactly one JSON object to stdout for
# every outcome except an unusable invocation before evaluation could start.
EXIT_OK = 0  # evaluated and passed (or the command succeeded)
EXIT_NOT_OK = 1  # evaluated but not ok, or the command failed while running
EXIT_USAGE = 2  # usage / configuration error; nothing was evaluated


class CliUsageError(Exception):
    """Invalid invocation or configuration, detected before any work started."""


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
        epilog=(
            "Exit codes: 0 success, 1 tests not ok or command failed while "
            "running, 2 usage/configuration error."
        ),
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
        "--build-timeout",
        type=float,
        default=TestGenConfig.model_fields["build_timeout_s"].default,
        help="Time limit in seconds for each build step (cargo builds, coverage)",
    )
    base_parser.add_argument(
        "--vector-timeout",
        type=float,
        default=TestGenConfig.model_fields["vector_timeout_s"].default,
        help=(
            "Time limit in seconds for each test vector; a vector run's limit is "
            "derived from it"
        ),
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
            default=None,
            help="Target project kind, which is auto-detected if omitted.",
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
        help=(
            "Run tests and parse results. Applies --runner/--test-vectors and the "
            "idempotent harness setup, but never writes a placeholder vector: a "
            "project without vectors reports harness_error/no_tests."
        ),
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
        help="Target project kind, which is auto-detected if omitted.",
    )
    run_p.add_argument(
        "--json",
        action="store_true",
        default=False,
        help=(
            "Print exactly one JSON object (the EvaluationResult, including "
            "'status') to stdout; logs go to stderr. Exit codes: 0 passed, "
            "1 evaluated but not ok, 2 usage/configuration error (the JSON then "
            "has status 'harness_error'). With --run-dir, stdout is redirected "
            "to <run-dir>/out/artifacts/testinfra.log."
        ),
    )
    run_p.add_argument(
        "--target-dir",
        type=Path,
        default=None,
        help=(
            "Cargo target directory for the candidate's build (cando2); default "
            "<project>/target. Concurrent runs of one project whose builds differ "
            "(e.g. an instrumented one) need different directories."
        ),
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
            default=None,
            help="Target project kind, which is auto-detected if omitted.",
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
            "--agent-timeout",
            type=float,
            default=TestGenConfig.model_fields["agent_timeout_s"].default,
            help="Time limit in seconds for each agent attempt",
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
) -> StrategyName:
    """Resolves strategy name from argument or project manifest."""
    strategy_name = requested_strategy or read_project_strategy(project_dir)
    if not strategy_name:
        raise CliUsageError(
            "No test strategy specified and 'testinfra.toml' was not found in "
            f"project: {project_dir}. Specify strategy explicitly via "
            f"'testinfra {command} <strategy>' or run 'testinfra setup <strategy>'."
        )
    if strategy_name not in ("cando2", "rstest"):
        raise CliUsageError(
            f"Unknown test generation strategy '{strategy_name}'. "
            "Supported: ('cando2', 'rstest')"
        )
    return strategy_name


def resolve_target_kind(
    project_dir: Path, requested_target_kind: str | None
) -> Literal["lib", "bin"] | None:
    """Resolves the project target kind: flag, stored decision, then proctor.toml."""
    kind = resolve_declared_target_kind(project_dir, requested_target_kind)
    return kind if kind in ("lib", "bin") else None  # type: ignore[return-value]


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


def build_cli_config(args: argparse.Namespace) -> tuple[Path, TestGenConfig]:
    """Validates CLI paths, resolves manifest defaults, and constructs TestGenConfig.

    Raises:
        CliUsageError: if the invocation or configuration is unusable.
    """
    project_dir = resolve_cli_path(args.project_dir)
    if not project_dir or not project_dir.exists():
        raise CliUsageError(f"Project directory does not exist: {project_dir}")

    strategy_name = resolve_strategy_name(
        project_dir, getattr(args, "strategy", None), args.command
    )

    vectors_path = resolve_cli_path(getattr(args, "vectors", None))
    if vectors_path is not None and not vectors_path.exists():
        raise CliUsageError(f"--test-vectors path does not exist: {vectors_path}")

    target_kind = resolve_target_kind(project_dir, getattr(args, "target_kind", None))
    runner_path = resolve_runner(project_dir, getattr(args, "runner", None))
    # Unset, these take the config's defaults (on for cando2's `generate`).
    optional: dict[str, Any] = {}
    sanitize_completion = getattr(args, "sanitize_completion", None)
    if sanitize_completion is not None:
        optional["sanitize_completion"] = sanitize_completion
    sanitize = getattr(args, "sanitize", None)
    if sanitize is not None:
        optional["sanitize"] = None if sanitize == "none" else sanitize

    try:
        config = TestGenConfig(
            command=args.command,
            strategy=strategy_name,
            target_kind=target_kind,
            skeleton_format=getattr(args, "skeleton_format", "json"),
            agent=getattr(args, "agent", "opencode"),
            model=getattr(args, "model", None),
            attempts=getattr(args, "attempts", 3),
            build_timeout_s=getattr(args, "build_timeout", 900.0),
            agent_timeout_s=getattr(args, "agent_timeout", 900.0),
            collect_coverage=getattr(args, "coverage", False),
            min_coverage=getattr(args, "min_coverage", None),
            complete_vectors=bool(getattr(args, "auto_complete", False)),
            bin_override=resolve_cli_path(getattr(args, "bin_override", None)),
            lib_override=resolve_cli_path(getattr(args, "lib_override", None)),
            vectors=vectors_path,
            runner=runner_path,
            cando2_path=resolve_cli_path(getattr(args, "cando_path", None)),
            target_dir=resolve_cli_path(getattr(args, "target_dir", None)),
            vector_timeout_s=getattr(args, "vector_timeout", DEFAULT_VECTOR_TIMEOUT_S),
            **optional,
        )
    except Exception as e:
        raise CliUsageError(f"Configuration error: {e}") from e
    return project_dir, config


def print_harness_error_json(message: str) -> None:
    """Prints the `run --json` document for a run that could not be evaluated."""
    result = EvaluationResult(execution_error=message)
    print(result.model_dump_json())


def render_cli_output(
    config: TestGenConfig,
    result: EvaluationResult | TestGenRunResult | None,
    success: bool,
    args: argparse.Namespace,
) -> int:
    """Renders execution results to terminal/logs and returns the process exit code."""
    if config.command == "setup":
        logger.info("Successfully set up test harness.")
        return EXIT_OK

    if config.command == "teardown":
        logger.info("Teardown completed successfully.")
        return EXIT_OK

    if config.command == "run":
        assert isinstance(result, EvaluationResult)
        if getattr(args, "json", False):
            print(result.model_dump_json())
        else:
            print(render_evaluation(result))
        return EXIT_OK if success else EXIT_NOT_OK

    if config.command == "generate":
        assert isinstance(result, TestGenRunResult)
        print(render_evaluation(result.final_evaluation))
        if not success:
            logger.error("Test generation did not converge.")
            return EXIT_NOT_OK
        if result.converged:
            logger.info(
                "Test generation converged in %d iteration(s)!", result.iterations
            )
        else:
            logger.warning(
                "Test generation finished after %d attempt(s): the tests pass but "
                "no attempt met the convergence criteria (see the final evaluation "
                "for coverage).",
                result.iterations,
            )
        return EXIT_OK

    return EXIT_OK if success else EXIT_NOT_OK


def run_cli_command(args: argparse.Namespace) -> int:
    """Executes a command (setup, run, generate, teardown) via execute_command."""
    json_output = args.command == "run" and bool(getattr(args, "json", False))
    try:
        project_dir, config = build_cli_config(args)
    except CliUsageError as e:
        logger.error("%s", e)
        if json_output:
            print_harness_error_json(str(e))
        return EXIT_USAGE

    run_dir_path = resolve_cli_path(getattr(args, "run_dir", None))
    if run_dir_path is not None:
        out_rust = run_dir_path / "out" / "rust"
        out_artifacts = run_dir_path / "out" / "artifacts"
        work_dir = run_dir_path / "work"
        out_rust.parent.mkdir(parents=True, exist_ok=True)
        out_artifacts.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        target_artifacts = out_artifacts
        scratch_workspace = work_dir / "rust"
    else:
        out_rust = None
        target_artifacts = None
        scratch_workspace = None
        work_dir = None

    def _execute() -> int:
        target_workspace = (
            WorkspaceManager.stage_project(
                project_dir,
                scratch_workspace,
                skeleton_format=config.skeleton_format,
            )
            if scratch_workspace is not None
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
            try:
                overwrite = bool(getattr(args, "overwrite", False))
                result, success = execute_command(
                    config=config,
                    workspace_dir=target_workspace,
                    agent=agent,
                    artifacts_dir=target_artifacts,
                    overwrite=overwrite,
                )
                if success and out_rust is not None:
                    WorkspaceManager.deliver_project(
                        target_workspace, out_rust, overwrite=True, clean_workspace=True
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
                if json_output:
                    print_harness_error_json(f"{action_name} failed: {e}")
                return EXIT_NOT_OK
        finally:
            if work_dir is not None and scratch_workspace is not None:
                preserve = [target_artifacts] if target_artifacts is not None else []
                WorkspaceManager.clean_directory(work_dir, preserve=preserve)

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
