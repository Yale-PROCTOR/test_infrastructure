from __future__ import annotations

import argparse
import logging
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from test_infrastructure.core.agents import AgentBinary, get_agent
from test_infrastructure.core.executor import (
    build_evaluation_metrics,
    execute_command,
    format_evaluation_error,
)
from test_infrastructure.core.manifest import (
    read_project_runner,
    resolve_declared_target_kind,
)
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    TestGenRunResult,
)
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


def build_stage_config(stage_input: StageInput) -> TestGenConfig:
    """Builds and validates TestGenConfig from StageInput and project manifest."""
    raw_config = dict(stage_input.config)
    # `inputs.test_package` is proctor's own test interface (run_test.sh + test_data/),
    # which this stage does not consume. A cando2 runner or external vectors are
    # selected explicitly via the `runner` / `vectors` config keys.

    # Project metadata for runner and target_kind
    src_rust = stage_input.inputs.rust_project
    if src_rust and src_rust.exists():
        if "runner" not in raw_config:
            runner_from_manifest = read_project_runner(src_rust)
            if runner_from_manifest:
                raw_config["runner"] = runner_from_manifest
        proctor_manifest = src_rust / "proctor.toml"
        if proctor_manifest.exists():
            project_kind = tomllib.loads(
                proctor_manifest.read_text(encoding="utf-8")
            ).get("target_kind")
            if project_kind not in ("library", "executable"):
                raise ValueError(
                    "proctor.toml target_kind must be 'library' or 'executable', "
                    f"got {project_kind!r}"
                )
            raw_config["target_kind"] = "lib" if project_kind == "library" else "bin"
        elif "target_kind" not in raw_config:
            declared_kind = resolve_declared_target_kind(src_rust)
            if declared_kind:
                raw_config["target_kind"] = declared_kind

    return TestGenConfig.model_validate(raw_config)


def build_stage_output(
    stage_input: StageInput,
    config: TestGenConfig,
    delivered_rust: Path | None,
    result: EvaluationResult | TestGenRunResult | None,
    success: bool,
) -> StageOutput:
    """Constructs the standard Proctor StageOutput envelope from execution results."""
    status = "success" if success else "failure"
    metrics: dict[str, Any] = {}
    err_msg: str | None = None
    models: tuple[ModelInfo, ...] = ()
    usage: UsageSummary | None = None

    if config.command in ("setup", "teardown"):
        metrics = {"command": config.command}

    elif config.command == "run":
        assert isinstance(result, EvaluationResult)
        metrics = build_evaluation_metrics(
            result, min_coverage=config.min_coverage, converged=success
        )
        if not success:
            err_msg = format_evaluation_error(
                result, min_coverage=config.min_coverage, operation="Test execution"
            )

    elif config.command == "generate":
        assert isinstance(result, TestGenRunResult)
        metrics = build_evaluation_metrics(
            result.final_evaluation,
            min_coverage=config.min_coverage,
            converged=result.converged,
            extra_metrics={"iterations": result.iterations, **result.metrics},
        )
        if not success:
            err_msg = format_evaluation_error(
                result.final_evaluation,
                min_coverage=config.min_coverage,
                operation="Test generation",
            )
        usage = UsageSummary(
            calls=result.metrics.get("agent_steps_count")
            or result.metrics.get("tool_calls_count", 0),
            input_tokens=result.metrics.get("input_tokens", 0),
            cached_input_tokens=result.metrics.get("cached_read_tokens", 0),
            output_tokens=result.metrics.get("output_tokens", 0),
            reasoning_tokens=result.metrics.get("reasoning_tokens"),
            cost_usd=result.metrics.get("cost_usd"),
        )
        if config.agent != "fake":
            models = (
                ModelInfo(
                    provider=config.agent,
                    model=config.model or config.agent,
                ),
            )

    config_used = dict(stage_input.config)
    if not success and not err_msg:
        err_msg = f"Command '{config.command}' did not meet success criteria"
    if config.target_kind is not None:
        config_used["target_kind"] = config.target_kind

    return StageOutput(
        status=status,
        stage_id=stage_input.stage_id,
        outputs=OutputDestinations(
            rust_project=delivered_rust if success else None,
            artifacts_dir=stage_input.outputs.artifacts_dir,
        ),
        config_used=config_used,
        models=models,
        usage=usage,
        metrics=metrics,
        error=err_msg,
    )


def _emit_stage_output(
    output_path: Path, stage_out: StageOutput, *, no_fail: bool = False
) -> int:
    """Serializes StageOutput, logs status, and returns the exit code."""
    if no_fail and stage_out.status == "failure":
        stage_out = stage_out.model_copy(
            update={
                "status": "skipped",
                "error": None,
                "metadata": {
                    **stage_out.metadata,
                    "no_fail": True,
                    "skip_reason": stage_out.error,
                },
            }
        )
    stage_out.write(output_path)
    logger.info(
        "Stage finished with status '%s'. Output written to %s",
        stage_out.status,
        output_path,
    )
    return 1 if stage_out.status == "failure" else 0


def _stage_error(
    stage_id: str,
    error: str,
    artifacts_dir: Path | None = None,
    config_used: dict[str, Any] | None = None,
) -> StageOutput:
    """Describes a stage failure without publishing a project."""
    return StageOutput(
        status="failure",
        stage_id=stage_id,
        outputs=OutputDestinations(
            rust_project=None,
            artifacts_dir=artifacts_dir,
        ),
        config_used=config_used or {},
        error=error,
    )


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
        return _emit_stage_output(
            output_path,
            _stage_error("test_generation", f"Invalid stage_input.json: {e}"),
        )

    no_fail = False
    try:
        src_rust = stage_input.inputs.rust_project
        no_fail = (
            stage_input.framework.no_fail and src_rust is not None and src_rust.is_dir()
        )
        stage_out = _run_stage(stage_input, input_path, agent_override)
    except Exception as e:
        logger.exception("Stage execution failed")
        stage_out = _stage_error(
            stage_input.stage_id,
            f"{type(e).__name__}: {e}",
            artifacts_dir=stage_input.outputs.artifacts_dir,
            config_used=stage_input.config,
        )
    return _emit_stage_output(output_path, stage_out, no_fail=no_fail)


def _run_stage(
    stage_input: StageInput,
    input_path: Path,
    agent_override: AgentBinary | None,
) -> StageOutput:
    src_rust = stage_input.inputs.rust_project
    if src_rust is None or not src_rust.exists():
        logger.error("Input rust_project is missing: %s", src_rust)
        return _stage_error(
            stage_input.stage_id,
            f"Input rust_project does not exist: {src_rust}",
        )

    try:
        config = build_stage_config(stage_input)
    except Exception as e:
        logger.error("Failed to validate stage configuration: %s", e)
        return _stage_error(
            stage_input.stage_id,
            f"Invalid stage configuration: {e}",
        )

    dst_rust = stage_input.outputs.rust_project
    overwrite = bool(stage_input.config.get("overwrite", False))

    if (
        dst_rust is not None
        and not overwrite
        and dst_rust.exists()
        and any(dst_rust.iterdir())
    ):
        logger.error("Destination output already exists and is not empty: %s", dst_rust)
        return _stage_error(
            stage_input.stage_id,
            f"Destination directory already exists and is not empty: {dst_rust}",
        )

    if stage_input.framework.workdir is not None:
        work_dir = stage_input.framework.workdir
    else:
        work_dir = input_path.parent / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir = work_dir / "rust"

    artifacts_dir = stage_input.outputs.artifacts_dir
    if artifacts_dir is None:
        artifacts_dir = work_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    success = False
    delivered_rust: Path | None = None
    try:
        try:
            WorkspaceManager.stage_project(
                src_rust,
                workspace_dir,
                skeleton_format=config.skeleton_format,
            )
        except Exception as e:
            logger.error("Failed to stage project workspace: %s", e)
            return _stage_error(
                stage_input.stage_id,
                f"Failed to stage project workspace: {e}",
            )

        try:
            strategy = build_strategy(config)
        except Exception as e:
            logger.error("Failed to initialize strategy '%s': %s", config.strategy, e)
            return _stage_error(
                stage_input.stage_id,
                f"Invalid strategy '{config.strategy}': {e}",
            )

        agent = None
        if config.command == "generate":
            if agent_override is not None:
                agent = agent_override
            else:
                try:
                    agent = get_agent(config.agent, model=config.model)
                except Exception as e:
                    logger.error("Failed to initialize agent '%s': %s", config.agent, e)
                    return _stage_error(
                        stage_input.stage_id,
                        f"Invalid agent '{config.agent}': {e}",
                        artifacts_dir=artifacts_dir,
                        config_used=stage_input.config,
                    )

        try:
            result, success = execute_command(
                config=config,
                workspace_dir=workspace_dir,
                strategy=strategy,
                agent=agent,
                artifacts_dir=artifacts_dir,
                overwrite=overwrite,
            )
        except Exception as e:
            logger.error("%s failed: %s", config.command.capitalize(), e)
            return _stage_error(
                stage_input.stage_id,
                f"{config.command.capitalize()} failed: {e}",
                artifacts_dir=artifacts_dir,
                config_used=stage_input.config,
            )

        if success:
            if dst_rust is not None:
                try:
                    delivered_rust = WorkspaceManager.deliver_project(
                        workspace_dir,
                        dst_rust,
                        overwrite=overwrite,
                        clean_workspace=True,
                    )
                except Exception as e:
                    logger.error("Failed to deliver project to %s: %s", dst_rust, e)
                    success = False
                    return _stage_error(
                        stage_input.stage_id,
                        f"Failed to deliver project to {dst_rust}: {e}",
                        artifacts_dir=artifacts_dir,
                        config_used=stage_input.config,
                    )
            else:
                delivered_rust = workspace_dir

        return build_stage_output(
            stage_input=stage_input,
            config=config,
            delivered_rust=delivered_rust,
            result=result,
            success=success,
        )
    finally:
        preserve = [artifacts_dir] if artifacts_dir is not None else []
        if dst_rust is None and success:
            preserve.append(workspace_dir)
        unwinding = sys.exc_info()[0] is not None
        try:
            WorkspaceManager.clean_directory(work_dir, preserve=preserve)
        except Exception:
            if not unwinding and success:
                raise
            logger.warning("Failed to clean stage workspace", exc_info=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = logging.DEBUG if args.debug else logging.INFO
    setup_logging(level=log_level)

    return run_stage(args.input, args.output)


if __name__ == "__main__":
    sys.exit(main())
