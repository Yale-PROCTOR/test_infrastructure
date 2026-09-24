from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from test_infrastructure.core.agents import AgentBinary, get_agent
from test_infrastructure.core.executor import (
    execute_generate,
    execute_run,
    execute_setup,
    execute_teardown,
)
from test_infrastructure.core.models import (
    CommandKind,
    EvaluationResult,
    TestGenConfig,
)
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.core.registry import build_strategy
from test_infrastructure.core.workspace import WorkspaceManager, setup_logging
from test_infrastructure.envelope import (
    ModelInfo,
    OutputDestinations,
    StageInput,
    StageOutput,
    UsageSummary,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StageContext:
    """Execution context passed to stage command handlers."""

    stage_input: StageInput
    config: TestGenConfig
    workspace_dir: Path
    strategy: TestGenStrategy
    output_path: Path
    artifacts_dir: Path | None = None
    raw_config: dict[str, Any] = field(default_factory=dict)
    agent_override: AgentBinary | None = None


def _emit_stage_output(ctx: StageContext, stage_out: StageOutput) -> int:
    """Serializes StageOutput, logs status, and returns the exit code."""
    stage_out.write(ctx.output_path)
    logger.info(
        "Stage finished with status '%s'. Output written to %s",
        stage_out.status,
        ctx.output_path,
    )
    return 0 if stage_out.status == "success" else 1


def _emit_stage_error(ctx: StageContext, error_message: str) -> int:
    """Emits a failure StageOutput with error message and returns 1."""
    stage_out = StageOutput(
        status="failure",
        stage_id=ctx.stage_input.stage_id,
        outputs=OutputDestinations(
            rust_project=ctx.workspace_dir,
            artifacts_dir=ctx.stage_input.outputs.artifacts_dir,
        ),
        config_used=ctx.stage_input.config,
        error=error_message,
    )
    return _emit_stage_output(ctx, stage_out)


def _build_evaluation_metrics(
    eval_res: EvaluationResult,
    config: TestGenConfig,
    converged: bool | None = None,
    extra_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extracts unified metrics from an EvaluationResult for StageOutput."""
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
    if config.min_coverage is not None and eval_res.coverage_percent is not None:
        metrics["coverage_threshold_met"] = (
            eval_res.coverage_percent >= config.min_coverage
        )
    return metrics


def handle_stage_setup(ctx: StageContext) -> int:
    """Handles the 'setup' stage command to scaffold test harnesses."""
    try:
        overwrite = bool(ctx.raw_config.get("overwrite", False))
        execute_setup(
            ctx.config, ctx.workspace_dir, strategy=ctx.strategy, overwrite=overwrite
        )
        stage_out = StageOutput(
            status="success",
            stage_id=ctx.stage_input.stage_id,
            outputs=OutputDestinations(
                rust_project=ctx.workspace_dir,
                artifacts_dir=ctx.stage_input.outputs.artifacts_dir,
            ),
            config_used=ctx.stage_input.config,
            metrics={"command": "setup"},
        )
        return _emit_stage_output(ctx, stage_out)
    except Exception as e:
        logger.error("Setup failed: %s", e)
        return _emit_stage_error(ctx, f"Setup failed: {e}")


def handle_stage_teardown(ctx: StageContext) -> int:
    """Handles the 'teardown' stage command to purge harness artifacts."""
    try:
        execute_teardown(ctx.config, ctx.workspace_dir, strategy=ctx.strategy)
        stage_out = StageOutput(
            status="success",
            stage_id=ctx.stage_input.stage_id,
            outputs=OutputDestinations(
                rust_project=ctx.workspace_dir,
                artifacts_dir=ctx.stage_input.outputs.artifacts_dir,
            ),
            config_used=ctx.stage_input.config,
            metrics={"command": "teardown"},
        )
        return _emit_stage_output(ctx, stage_out)
    except Exception as e:
        logger.error("Teardown failed: %s", e)
        return _emit_stage_error(ctx, f"Teardown failed: {e}")


def handle_stage_run(ctx: StageContext) -> int:
    """Handles the 'run' stage command to execute test suites and check convergence."""
    try:
        eval_res, converged = execute_run(
            ctx.config, ctx.workspace_dir, strategy=ctx.strategy
        )
    except Exception as e:
        logger.error("Test execution failed: %s", e)
        return _emit_stage_error(ctx, f"Test execution failed: {e}")

    metrics = _build_evaluation_metrics(
        eval_res=eval_res,
        config=ctx.config,
        converged=converged,
    )

    status = "success" if converged else "failure"
    err_msg = None
    if not converged:
        if eval_res.execution_error:
            err_msg = eval_res.execution_error
        elif ctx.config.min_coverage is not None and (
            eval_res.coverage_percent is None
            or eval_res.coverage_percent < ctx.config.min_coverage
        ):
            err_msg = (
                f"Coverage threshold not met: {eval_res.coverage_percent}% < "
                f"{ctx.config.min_coverage}%"
            )
        else:
            err_msg = (
                f"Test execution failed: "
                f"{eval_res.failures_count} failure(s), "
                f"{eval_res.errors_count} error(s), "
                f"{len(eval_res.compiler_errors)} compiler error(s)"
            )

    stage_out = StageOutput(
        status=status,
        stage_id=ctx.stage_input.stage_id,
        outputs=OutputDestinations(
            rust_project=ctx.workspace_dir,
            artifacts_dir=ctx.stage_input.outputs.artifacts_dir,
        ),
        config_used=ctx.stage_input.config,
        metrics=metrics,
        error=err_msg,
    )
    return _emit_stage_output(ctx, stage_out)


def handle_stage_generate(ctx: StageContext) -> int:
    """Handles the 'generate' stage command to run the autonomous agent loop."""
    if ctx.agent_override is not None:
        agent = ctx.agent_override
    else:
        try:
            agent = get_agent(ctx.config.agent, model=ctx.config.model)
        except Exception as e:
            logger.error("Failed to initialize agent '%s': %s", ctx.config.agent, e)
            return _emit_stage_error(ctx, f"Invalid agent '{ctx.config.agent}': {e}")

    try:
        run_result = execute_generate(
            ctx.config,
            ctx.workspace_dir,
            strategy=ctx.strategy,
            agent=agent,
            artifacts_dir=ctx.artifacts_dir,
        )
    except Exception as e:
        logger.error("Test generation failed: %s", e)
        return _emit_stage_error(ctx, f"Test generation failed: {e}")

    status = "success" if run_result.success else "failure"
    metrics = _build_evaluation_metrics(
        eval_res=run_result.final_evaluation,
        config=ctx.config,
        extra_metrics={
            "iterations": run_result.iterations,
            **run_result.metrics,
        },
    )

    err_msg = None
    if not run_result.success:
        err_msg = run_result.final_evaluation.execution_error or (
            f"Test generation failed: "
            f"{run_result.final_evaluation.failures_count} failure(s), "
            f"{run_result.final_evaluation.errors_count} error(s), "
            f"{len(run_result.final_evaluation.compiler_errors)} compiler error(s)"
        )

    usage_summary = UsageSummary(
        calls=run_result.metrics.get("agent_steps_count")
        or run_result.metrics.get("tool_calls_count", 0),
        input_tokens=run_result.metrics.get("input_tokens", 0),
        cached_input_tokens=run_result.metrics.get("cached_read_tokens", 0),
        output_tokens=run_result.metrics.get("output_tokens", 0),
        reasoning_tokens=run_result.metrics.get("reasoning_tokens"),
        cost_usd=run_result.metrics.get("cost_usd"),
    )
    models_info = (
        (
            ModelInfo(
                provider=ctx.config.agent,
                model=ctx.config.model or ctx.config.agent,
            ),
        )
        if ctx.config.agent != "fake"
        else ()
    )

    stage_out = StageOutput(
        status=status,
        stage_id=ctx.stage_input.stage_id,
        outputs=OutputDestinations(
            rust_project=ctx.workspace_dir,
            artifacts_dir=ctx.stage_input.outputs.artifacts_dir,
        ),
        config_used=ctx.stage_input.config,
        models=models_info,
        usage=usage_summary,
        metrics=metrics,
        error=err_msg,
    )
    return _emit_stage_output(ctx, stage_out)


STAGE_HANDLERS: dict[CommandKind, Callable[[StageContext], int]] = {
    "setup": handle_stage_setup,
    "teardown": handle_stage_teardown,
    "run": handle_stage_run,
    "generate": handle_stage_generate,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="testinfra-stage",
        description="Proctor stage runner for testing infrastructure",
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Path to stage_input.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Path to stage_output.json",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    return parser


def run_stage(
    input_path: Path,
    output_path: Path,
    agent_override: AgentBinary | None = None,
) -> int:
    """Executes the test generation stage as defined by a Proctor StageInput."""
    input_path = input_path.resolve()
    output_path = output_path.resolve()

    try:
        stage_input = StageInput.read(input_path)
    except Exception as e:
        logger.error("Failed to read stage input from %s: %s", input_path, e)
        StageOutput(
            status="failure",
            stage_id="test_generation",
            error=f"Invalid stage_input.json: {e}",
        ).write(output_path)
        return 1

    src_rust = stage_input.inputs.rust_project
    if src_rust is None or not src_rust.exists():
        logger.error("Input rust_project is missing: %s", src_rust)
        StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Input rust_project does not exist: {src_rust}",
        ).write(output_path)
        return 1

    raw_config = dict(stage_input.config)
    if stage_input.framework.timeout_s is not None:
        raw_config["timeout_s"] = float(stage_input.framework.timeout_s)
    if stage_input.inputs.test_package is not None and "runner" not in raw_config:
        raw_config["runner"] = stage_input.inputs.test_package
    if stage_input.inputs.test_vectors is not None and "vectors" not in raw_config:
        raw_config["vectors"] = stage_input.inputs.test_vectors

    try:
        config = TestGenConfig.model_validate(raw_config)
    except Exception as e:
        logger.error("Failed to validate stage configuration: %s", e)
        StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Invalid stage configuration: {e}",
        ).write(output_path)
        return 1

    # Determine destination workspace directory
    dst_rust = stage_input.outputs.rust_project
    if dst_rust is None:
        if stage_input.framework.workdir is not None:
            dst_rust = stage_input.framework.workdir / "rust_project"
        else:
            dst_rust = input_path.parent / "rust_project"

    try:
        workspace_dir = WorkspaceManager.stage_project(
            src_rust,
            dst_rust,
            skeleton_format=config.skeleton_format,
        )
    except Exception as e:
        logger.error("Failed to stage project workspace: %s", e)
        StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Failed to stage project workspace: {e}",
        ).write(output_path)
        return 1

    try:
        strategy = build_strategy(config)
    except Exception as e:
        logger.error("Failed to initialize strategy '%s': %s", config.strategy, e)
        StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Invalid strategy '{config.strategy}': {e}",
        ).write(output_path)
        return 1

    artifacts_dir = stage_input.outputs.artifacts_dir
    if artifacts_dir is None and stage_input.framework.workdir is not None:
        artifacts_dir = stage_input.framework.workdir / "artifacts"

    handler = STAGE_HANDLERS.get(config.command)
    if handler is None:
        StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            outputs=OutputDestinations(
                rust_project=workspace_dir,
                artifacts_dir=stage_input.outputs.artifacts_dir,
            ),
            config_used=stage_input.config,
            error=f"Unsupported command '{config.command}'",
        ).write(output_path)
        return 1

    ctx = StageContext(
        stage_input=stage_input,
        config=config,
        workspace_dir=workspace_dir,
        strategy=strategy,
        output_path=output_path,
        artifacts_dir=artifacts_dir,
        raw_config=raw_config,
        agent_override=agent_override,
    )
    return handler(ctx)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = logging.DEBUG if args.debug else logging.INFO
    setup_logging(level=log_level)

    return run_stage(args.input, args.output)


if __name__ == "__main__":
    sys.exit(main())
