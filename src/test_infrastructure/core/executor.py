from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from test_infrastructure.core.agents import AgentBinary, get_agent
from test_infrastructure.core.loop import ConvergenceLoop
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    TestGenRunResult,
)
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.core.registry import build_strategy
from test_infrastructure.core.workspace import WorkspaceManager

logger = logging.getLogger(__name__)


def execute_setup(
    config: TestGenConfig,
    workspace_dir: Path,
    strategy: TestGenStrategy | None = None,
    overwrite: bool = False,
) -> None:
    """Sets up the test harness and test vectors in the target workspace."""
    strat = strategy or build_strategy(config)
    setup_kwargs: dict[str, Any] = {
        "initial_assets": config.vectors,
        "timeout_s": config.build_timeout_s,
        "overwrite": overwrite,
    }
    if config.target_kind is not None:
        setup_kwargs["target_kind"] = config.target_kind

    logger.info(
        "Setting up test harness in %s using strategy '%s'",
        workspace_dir,
        config.strategy,
    )
    strat.setup_workspace(workspace_dir, **setup_kwargs)

    if config.complete_vectors:
        WorkspaceManager.write_runner_script(workspace_dir, auto_complete=True)


def execute_run(
    config: TestGenConfig,
    workspace_dir: Path,
    strategy: TestGenStrategy | None = None,
) -> tuple[EvaluationResult, bool]:
    """Ensures harness setup, optionally completes vectors, and evaluates tests."""
    strat = strategy or build_strategy(config)

    run_setup_kwargs: dict[str, Any] = {
        "initial_assets": config.vectors,
        "timeout_s": config.build_timeout_s,
        "overwrite": False,
        "seed_agent_assets": False,
    }
    if config.target_kind is not None:
        run_setup_kwargs["target_kind"] = config.target_kind
    strat.setup_workspace(workspace_dir, **run_setup_kwargs)

    if config.complete_vectors:
        logger.info(
            "Completing test vectors in %s before running tests",
            workspace_dir,
        )
        ok, msg = strat.complete_test_vectors(
            workspace_dir, timeout_s=config.build_timeout_s
        )
        if not ok:
            logger.warning("Vector completion encountered issues: %s", msg)

    logger.info(
        "Running tests in %s using strategy '%s'",
        workspace_dir,
        config.strategy,
    )
    collect_cov = config.collect_coverage or config.min_coverage is not None
    eval_res = strat.evaluate(
        workspace_dir,
        timeout_s=config.build_timeout_s,
        collect_coverage=collect_cov,
    )
    if eval_res.status not in ("build_failed", "harness_error"):
        extra = strat.extra_verifications(
            workspace_dir, timeout_s=config.build_timeout_s
        )
        if extra:
            eval_res = eval_res.model_copy(
                update={"verifications": [*eval_res.verifications, *extra]}
            )
    converged = strat.is_converged(eval_res, min_coverage=config.min_coverage)
    return eval_res, converged


def execute_generate(
    config: TestGenConfig,
    workspace_dir: Path,
    strategy: TestGenStrategy | None = None,
    agent: AgentBinary | None = None,
    artifacts_dir: Path | None = None,
) -> TestGenRunResult:
    """Executes the iterative test generation convergence loop."""
    strat = strategy or build_strategy(config)
    agt = agent or get_agent(config.agent, model=config.model)

    loop = ConvergenceLoop(
        strategy=strat,
        agent=agt,
        config=config,
        artifacts_dir=artifacts_dir,
    )
    return loop.run(
        workspace_dir=workspace_dir,
        initial_assets=config.vectors,
        artifacts_dir=artifacts_dir,
    )


def execute_teardown(
    config: TestGenConfig,
    workspace_dir: Path,
    strategy: TestGenStrategy | None = None,
) -> None:
    """Purges scaffolded test harnesses and strategy artifacts."""
    strat = strategy or build_strategy(config)
    logger.info("Tearing down test artifacts in %s", workspace_dir)
    strat.teardown(workspace_dir)


def execute_command(
    config: TestGenConfig,
    workspace_dir: Path,
    strategy: TestGenStrategy | None = None,
    agent: AgentBinary | None = None,
    artifacts_dir: Path | None = None,
    overwrite: bool = False,
) -> tuple[EvaluationResult | TestGenRunResult | None, bool]:
    """Dispatches execution based on config.command."""
    if config.command == "setup":
        execute_setup(config, workspace_dir, strategy=strategy, overwrite=overwrite)
        return None, True
    if config.command == "run":
        eval_res, converged = execute_run(config, workspace_dir, strategy=strategy)
        return eval_res, converged
    if config.command == "generate":
        run_res = execute_generate(
            config,
            workspace_dir,
            strategy=strategy,
            agent=agent,
            artifacts_dir=artifacts_dir,
        )
        return run_res, run_res.success
    if config.command == "teardown":
        execute_teardown(config, workspace_dir, strategy=strategy)
        return None, True
    raise ValueError(f"Unknown command: {config.command}")


def build_evaluation_metrics(
    eval_res: EvaluationResult,
    min_coverage: float | None = None,
    converged: bool | None = None,
    extra_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extracts unified metrics dictionary from an EvaluationResult."""
    metrics: dict[str, Any] = {
        "tests_count": eval_res.tests_count,
        "successes_count": eval_res.successes_count,
        "failures_count": eval_res.failures_count,
        "errors_count": eval_res.errors_count,
        "passed": eval_res.passed,
    }
    if converged is not None:
        metrics["converged"] = converged
    if extra_metrics:
        metrics.update(extra_metrics)
    if eval_res.coverage_percent is not None:
        metrics["coverage_percent"] = eval_res.coverage_percent
    if eval_res.coverage_summary is not None:
        metrics["coverage_summary"] = eval_res.coverage_summary
    if min_coverage is not None and eval_res.coverage_percent is not None:
        metrics["coverage_threshold_met"] = eval_res.coverage_percent >= min_coverage
    return metrics


def format_evaluation_error(
    eval_res: EvaluationResult,
    min_coverage: float | None = None,
    operation: str = "Test execution",
) -> str | None:
    """Formats a human-readable failure summary from an EvaluationResult."""
    if eval_res.execution_error:
        return eval_res.execution_error
    if min_coverage is not None and (
        eval_res.coverage_percent is None or eval_res.coverage_percent < min_coverage
    ):
        return (
            f"Coverage threshold not met: {eval_res.coverage_percent}% < "
            f"{min_coverage}%"
        )
    if (
        not eval_res.passed
        or eval_res.failures_count > 0
        or eval_res.errors_count > 0
        or eval_res.compiler_errors
    ):
        return (
            f"{operation} failed: "
            f"{eval_res.failures_count} failure(s), "
            f"{eval_res.errors_count} error(s), "
            f"{len(eval_res.compiler_errors)} compiler error(s)"
        )
    return None
