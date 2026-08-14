from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from testgen_agent.rstest.models import ProjectKind
from testgen_agent.rstest.preparer import ProjectPreparer
from testgen_agent.rstest.runner import TestRunner

logger = logging.getLogger("testgen_agent")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="testgen",
        description="Autonomous and template-driven test generation agent harness",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # setup subcommand
    setup_p = subparsers.add_parser(
        "setup",
        help="Scaffold test harness and dev dependencies",
    )
    setup_p.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to Rust project",
    )
    setup_p.add_argument(
        "--vectors",
        type=Path,
        default=None,
        help="Directory with initial test vector JSONs",
    )
    setup_p.add_argument(
        "--kind",
        type=str,
        choices=["bin", "lib"],
        default=None,
        help="Explicitly override project kind (bin or lib)",
    )
    setup_p.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Timeout in seconds for cargo operations",
    )

    # run subcommand
    run_p = subparsers.add_parser("run", help="Run tests and parse results")
    run_p.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to Rust project",
    )
    run_p.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Timeout in seconds for test execution",
    )

    # auto subcommand (setup + run)
    auto_p = subparsers.add_parser(
        "auto",
        help="Set up test harness and immediately run tests",
    )
    auto_p.add_argument(
        "--project-dir",
        type=Path,
        required=True,
        help="Path to Rust project",
    )
    auto_p.add_argument(
        "--vectors",
        type=Path,
        default=None,
        help="Directory with initial test vector JSONs",
    )
    auto_p.add_argument(
        "--kind",
        type=str,
        choices=["bin", "lib"],
        default=None,
        help="Explicitly override project kind (bin or lib)",
    )
    auto_p.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Timeout in seconds",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = logging.DEBUG if args.debug else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="[%(levelname)s] %(name)s: %(message)s",
    )

    project_dir = args.project_dir.resolve()
    if not project_dir.exists():
        logger.error("Project directory does not exist: %s", project_dir)
        return 1

    if args.command in ("setup", "auto"):
        kind_override: ProjectKind | None = args.kind
        vectors_dir: Path | None = args.vectors.resolve() if args.vectors else None
        try:
            logger.info("Setting up test harness in %s", project_dir)
            preparer = ProjectPreparer(project_dir)
            detected_kind = preparer.setup(
                kind=kind_override,
                initial_test_vectors=vectors_dir,
                timeout_s=args.timeout,
            )
            logger.info(
                "Successfully set up test harness (kind: %s)",
                detected_kind,
            )
        except Exception as e:
            logger.error("Setup failed: %s", e, exc_info=args.debug)
            return 1

    if args.command in ("run", "auto"):
        logger.info("Running tests in %s", project_dir)
        runner = TestRunner(timeout_s=args.timeout)
        result = runner.run_tests(project_dir)
        print(result.format_readable())

        if not result.ok:
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
