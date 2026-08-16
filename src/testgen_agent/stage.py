from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from testgen_agent.core.agent import AgentBinary, get_agent
from testgen_agent.core.loop import ConvergenceLoop
from testgen_agent.core.models import LoopConfig
from testgen_agent.core.registry import get_strategy
from testgen_agent.core.workspace import WorkspaceManager
from testgen_agent.envelope import (
    OutputDestinations,
    StageInput,
    StageOutput,
)

logger = logging.getLogger("testgen_agent.stage")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="testgen-stage",
        description="Proctor stage runner for test generation",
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

    # Determine destination workspace directory
    dst_rust = stage_input.outputs.rust_project
    if dst_rust is None:
        if stage_input.framework.workdir is not None:
            dst_rust = stage_input.framework.workdir / "rust_project"
        else:
            dst_rust = input_path.parent / "rust_project"

    try:
        workspace_dir = WorkspaceManager.stage_project(src_rust, dst_rust)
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
        agent_type = stage_input.config.get("agent_binary", "opencode")
        try:
            agent = get_agent(agent_type)
        except Exception as e:
            logger.error("Failed to initialize agent '%s': %s", agent_type, e)
            error_output = StageOutput(
                status="failure",
                stage_id=stage_input.stage_id,
                error=f"Invalid agent_binary '{agent_type}': {e}",
            )
            error_output.write(output_path)
            return 1

    max_attempts = int(stage_input.config.get("max_attempts", 3))
    timeout_s = float(
        stage_input.framework.timeout_s
        if stage_input.framework.timeout_s is not None
        else stage_input.config.get("timeout_s", 300.0)
    )

    loop_config = LoopConfig(
        max_attempts=max_attempts,
        timeout_s=timeout_s,
    )

    strategy_name = stage_input.config.get("strategy", "rstest")
    bin_override_str = stage_input.config.get("bin_override")
    lib_override_str = stage_input.config.get("lib_override")
    bin_override = Path(bin_override_str) if bin_override_str else None
    lib_override = Path(lib_override_str) if lib_override_str else None

    try:
        strategy = get_strategy(
            strategy_name,
            bin_override=bin_override,
            lib_override=lib_override,
        )
    except Exception as e:
        logger.error("Failed to initialize strategy '%s': %s", strategy_name, e)
        error_output = StageOutput(
            status="failure",
            stage_id=stage_input.stage_id,
            error=f"Invalid strategy '{strategy_name}': {e}",
        )
        error_output.write(output_path)
        return 1

    loop = ConvergenceLoop(
        strategy=strategy,
        agent=agent,
        config=loop_config,
    )

    run_result = loop.run(
        workspace_dir=workspace_dir,
        initial_assets=stage_input.inputs.test_vectors,
    )

    status = "success" if run_result.success else "failure"
    metrics = {
        "iterations": run_result.iterations,
        "tests_count": run_result.final_evaluation.tests_count,
        "successes_count": run_result.final_evaluation.successes_count,
        "failures_count": run_result.final_evaluation.failures_count,
        "errors_count": run_result.final_evaluation.errors_count,
        "passed": run_result.final_evaluation.passed,
    }

    err_msg = None
    if not run_result.success:
        err_msg = run_result.final_evaluation.execution_error or (
            f"Test generation failed to converge after {run_result.iterations} attempts"
        )

    stage_out = StageOutput(
        status=status,
        stage_id=stage_input.stage_id,
        outputs=OutputDestinations(
            rust_project=workspace_dir,
            artifacts_dir=stage_input.outputs.artifacts_dir,
        ),
        config_used=stage_input.config,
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
    logging.basicConfig(
        level=log_level,
        format="[%(levelname)s] %(name)s: %(message)s",
    )

    return run_stage(args.input, args.output)


if __name__ == "__main__":
    sys.exit(main())
