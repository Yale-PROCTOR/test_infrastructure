from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from test_infrastructure.core.agents import AgentBinary, get_agent
from test_infrastructure.core.loop import ConvergenceLoop
from test_infrastructure.core.models import TestGenConfig
from test_infrastructure.core.registry import get_strategy
from test_infrastructure.core.workspace import WorkspaceManager, setup_logging
from test_infrastructure.envelope import (
    ModelInfo,
    OutputDestinations,
    StageInput,
    StageOutput,
    UsageSummary,
)

logger = logging.getLogger(__name__)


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
        error_output = StageOutput(
            status="failure",
            stage_id="test_generation",
            error=f"Invalid stage_input.json: {e}",
        )
        error_output.write(output_path)
        return 1

    src_rust = stage_input.inputs.rust_project
    if src_rust is None or not src_rust.exists():
        logger.error("Input rust_project is missing: %s", src_rust)
        error_output = StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Input rust_project does not exist: {src_rust}",
        )
        error_output.write(output_path)
        return 1

    raw_config = dict(stage_input.config)
    if stage_input.framework.timeout_s is not None:
        raw_config["timeout_s"] = float(stage_input.framework.timeout_s)

    try:
        config = TestGenConfig.model_validate(raw_config)
    except Exception as e:
        logger.error("Failed to validate stage configuration: %s", e)
        error_output = StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Invalid stage configuration: {e}",
        )
        error_output.write(output_path)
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
        error_output = StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Failed to stage project workspace: {e}",
        )
        error_output.write(output_path)
        return 1

    # Select agent binary
    if agent_override is not None:
        agent = agent_override
    else:
        try:
            agent = get_agent(config.agent, model=config.model)
        except Exception as e:
            logger.error("Failed to initialize agent '%s': %s", config.agent, e)
            error_output = StageOutput(
                status="failure",
                stage_id=stage_input.stage_id,
                error=f"Invalid agent '{config.agent}': {e}",
            )
            error_output.write(output_path)
            return 1

    try:
        strategy_kwargs: dict[str, Any] = {
            "bin_override": config.bin_override,
            "lib_override": config.lib_override,
        }
        if "vector_timeout_s" in raw_config:
            strategy_kwargs["vector_timeout_s"] = float(raw_config["vector_timeout_s"])
        elif "vector_timeout" in raw_config:
            strategy_kwargs["vector_timeout_s"] = float(raw_config["vector_timeout"])
        if stage_input.inputs.test_package is not None:
            strategy_kwargs["runner"] = stage_input.inputs.test_package
        if "runner" in raw_config:
            strategy_kwargs["runner"] = Path(raw_config["runner"])
        if "cando2_path" in raw_config:
            strategy_kwargs["cando2_path"] = Path(raw_config["cando2_path"])

        strategy = get_strategy(
            config.strategy,
            **strategy_kwargs,
        )
    except Exception as e:
        logger.error("Failed to initialize strategy '%s': %s", config.strategy, e)
        error_output = StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Invalid strategy '{config.strategy}': {e}",
        )
        error_output.write(output_path)
        return 1

    loop = ConvergenceLoop(
        strategy=strategy,
        agent=agent,
        config=config,
    )

    artifacts_dir = stage_input.outputs.artifacts_dir
    if artifacts_dir is None and stage_input.framework.workdir is not None:
        artifacts_dir = stage_input.framework.workdir / "artifacts"

    run_result = loop.run(
        workspace_dir=workspace_dir,
        initial_assets=stage_input.inputs.test_vectors,
        artifacts_dir=artifacts_dir,
    )

    status = "success" if run_result.success else "failure"
    metrics: dict[str, Any] = {
        "iterations": run_result.iterations,
        "tests_count": run_result.final_evaluation.tests_count,
        "successes_count": run_result.final_evaluation.successes_count,
        "failures_count": run_result.final_evaluation.failures_count,
        "errors_count": run_result.final_evaluation.errors_count,
        "passed": run_result.final_evaluation.passed,
        **run_result.metrics,
    }
    if run_result.final_evaluation.coverage_percent is not None:
        metrics["coverage_percent"] = run_result.final_evaluation.coverage_percent
    if run_result.final_evaluation.coverage_summary is not None:
        metrics["coverage_summary"] = run_result.final_evaluation.coverage_summary
    if (
        config.min_coverage is not None
        and run_result.final_evaluation.coverage_percent is not None
    ):
        metrics["coverage_threshold_met"] = (
            run_result.final_evaluation.coverage_percent >= config.min_coverage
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
        (ModelInfo(provider=config.agent, model=config.model or config.agent),)
        if config.agent != "fake"
        else ()
    )

    stage_out = StageOutput(
        status=status,
        stage_id=stage_input.stage_id,
        outputs=OutputDestinations(
            rust_project=workspace_dir,
            artifacts_dir=stage_input.outputs.artifacts_dir,
        ),
        config_used=stage_input.config,
        models=models_info,
        usage=usage_summary,
        metrics=metrics,
        error=err_msg,
    )
    stage_out.write(output_path)
    logger.info(
        "Stage finished with status '%s'. Output written to %s",
        status,
        output_path,
    )
    return 0 if run_result.success else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = logging.DEBUG if args.debug else logging.INFO
    setup_logging(level=log_level)

    return run_stage(args.input, args.output)


if __name__ == "__main__":
    sys.exit(main())
