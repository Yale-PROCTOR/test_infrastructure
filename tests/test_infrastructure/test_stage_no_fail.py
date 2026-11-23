from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure import main as cli
from test_infrastructure import stage
from test_infrastructure.core.models import EvaluationResult, TestGenRunResult
from test_infrastructure.core.skeleton import SkeletonExtractor
from test_infrastructure.core.workspace import WorkspaceManager
from test_infrastructure.envelope import (
    FrameworkSettings,
    InputArtifacts,
    OutputDestinations,
    StageInput,
    StageOutput,
)


@pytest.fixture
def stage_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageInput:
    source = tmp_path / "input"
    (source / "src").mkdir(parents=True)
    (source / "Cargo.toml").write_text('[package]\nname="example"\nversion="0.1.0"\n')
    (source / "src/lib.rs").write_text("pub fn example() {}\n")
    monkeypatch.setattr(SkeletonExtractor, "write_skeleton", lambda *_a, **_k: None)
    monkeypatch.setattr(
        stage,
        "execute_command",
        lambda **_kwargs: (EvaluationResult(successes_count=1), True),
    )
    return StageInput(
        run_id="run-no-fail",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=source),
        outputs=OutputDestinations(
            rust_project=tmp_path / "output", artifacts_dir=tmp_path / "artifacts"
        ),
        framework=FrameworkSettings(workdir=tmp_path / "work"),
        config={"command": "run", "strategy": "rstest"},
    )


def invoke(
    stage_input: StageInput, tmp_path: Path, *, no_fail: bool
) -> tuple[int, StageOutput]:
    stage_input = stage_input.model_copy(
        update={
            "framework": stage_input.framework.model_copy(update={"no_fail": no_fail})
        }
    )
    input_path, output_path = (
        tmp_path / "stage_input.json",
        tmp_path / "stage_output.json",
    )
    stage_input.write(input_path)
    code = stage.run_stage(input_path, output_path)
    return code, StageOutput.read(output_path)


@pytest.mark.parametrize("no_fail", [False, True])
@pytest.mark.parametrize("command", ["generate", "run"])
@pytest.mark.parametrize(
    "evaluation",
    [
        EvaluationResult(),
        EvaluationResult(failures_count=2),
        EvaluationResult(compiler_errors=["candidate did not compile"]),
        EvaluationResult(execution_error="runner crashed"),
        EvaluationResult(successes_count=1, coverage_percent=0.0),
    ],
)
def test_failed_results_keep_diagnostics_and_metrics(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_fail: bool,
    command: str,
    evaluation: EvaluationResult,
) -> None:
    stage_input = stage_input.model_copy(
        update={"config": {"command": command, "strategy": "rstest", "agent": "fake"}}
    )
    result = (
        TestGenRunResult(
            success=False,
            strategy_name="rstest",
            iterations=3,
            final_evaluation=evaluation,
            metrics={"tool_calls_count": 3, "input_tokens": 100},
        )
        if command == "generate"
        else evaluation
    )
    monkeypatch.setattr(stage, "execute_command", lambda **_kwargs: (result, False))

    code, output = invoke(stage_input, tmp_path, no_fail=no_fail)

    assert code == (0 if no_fail else 1)
    assert output.status == ("skipped" if no_fail else "failure")
    assert output.outputs.rust_project is None
    assert output.metrics["tests_count"] == evaluation.tests_count
    assert output.metrics["failures_count"] == evaluation.failures_count
    reason = output.metadata["skip_reason"] if no_fail else output.error
    assert reason
    if no_fail:
        assert output.error is None
        assert output.metadata["no_fail"] is True
    if command == "generate":
        assert output.metrics["iterations"] == 3
        assert output.usage is not None
        assert output.usage.calls == 3
        assert output.usage.input_tokens == 100


@pytest.mark.parametrize("existing_tests", [False, True])
def test_failed_generation_keeps_input_and_discards_generated_tests(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_tests: bool,
) -> None:
    source = stage_input.inputs.rust_project
    assert source is not None
    if existing_tests:
        (source / "tests").mkdir()
        (source / "tests/original.rs").write_text("// original tests\n")
    before = {
        p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()
    }

    def fail(**kwargs: Any) -> tuple[TestGenRunResult, bool]:
        workspace = kwargs["workspace_dir"]
        (workspace / "tests").mkdir(exist_ok=True)
        (workspace / "tests/generated.rs").write_text("// generated tests\n")
        return TestGenRunResult(
            success=False,
            strategy_name="rstest",
            iterations=3,
            final_evaluation=EvaluationResult(failures_count=1),
        ), False

    stage_input = stage_input.model_copy(
        update={
            "config": {"command": "generate", "strategy": "rstest", "agent": "fake"}
        }
    )
    monkeypatch.setattr(stage, "execute_command", fail)
    code, output = invoke(stage_input, tmp_path, no_fail=True)
    assert code == 0 and output.status == "skipped"
    assert output.outputs.rust_project is None
    assert not (tmp_path / "output").exists()
    assert not (tmp_path / "work/rust").exists()
    assert before == {
        p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()
    }


@pytest.mark.parametrize("no_fail", [False, True])
@pytest.mark.parametrize("converged", [False, True])
def test_successful_and_partial_generation_still_publish_tests(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_fail: bool,
    converged: bool,
) -> None:
    def succeed(**kwargs: Any) -> tuple[TestGenRunResult, bool]:
        workspace = kwargs["workspace_dir"]
        (workspace / "tests").mkdir()
        (workspace / "tests/generated.rs").write_text("// accepted tests\n")
        return TestGenRunResult(
            success=True,
            converged=converged,
            strategy_name="rstest",
            iterations=3,
            final_evaluation=EvaluationResult(successes_count=1),
        ), True

    stage_input = stage_input.model_copy(
        update={
            "config": {"command": "generate", "strategy": "rstest", "agent": "fake"}
        }
    )
    monkeypatch.setattr(stage, "execute_command", succeed)
    code, output = invoke(stage_input, tmp_path, no_fail=no_fail)
    assert code == 0 and output.status == "success"
    assert output.metrics["converged"] is converged
    assert output.outputs.rust_project is not None
    assert (
        output.outputs.rust_project / "tests/generated.rs"
    ).read_text() == "// accepted tests\n"


@pytest.mark.parametrize("no_fail", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        "config",
        "workspace",
        "strategy",
        "agent",
        "execute",
        "deliver",
        "workdir",
        "artifacts",
        "destination",
    ],
)
def test_stage_errors_honor_no_fail(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_fail: bool,
    failure: str,
) -> None:
    def unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(f"{failure} unavailable")

    blocked = None
    if failure == "config":
        stage_input = stage_input.model_copy(update={"config": {"strategy": "unknown"}})
    elif failure == "workspace":
        monkeypatch.setattr(WorkspaceManager, "stage_project", unavailable)
    elif failure == "strategy":
        monkeypatch.setattr(stage, "build_strategy", unavailable)
    elif failure == "agent":
        stage_input = stage_input.model_copy(
            update={"config": {"command": "generate", "agent": "fake"}}
        )
        monkeypatch.setattr(stage, "get_agent", unavailable)
    elif failure == "execute":
        monkeypatch.setattr(stage, "execute_command", unavailable)
    elif failure == "deliver":
        monkeypatch.setattr(WorkspaceManager, "deliver_project", unavailable)
    else:
        name = {"workdir": "work", "artifacts": "artifacts", "destination": "output"}[
            failure
        ]
        blocked = tmp_path / name
        blocked.write_text("preexisting file\n")
    code, output = invoke(stage_input, tmp_path, no_fail=no_fail)
    assert code == (0 if no_fail else 1)
    assert output.status == ("skipped" if no_fail else "failure")
    assert output.outputs.rust_project is None
    assert output.metadata.get("skip_reason") if no_fail else output.error
    if blocked is not None:
        assert blocked.read_text() == "preexisting file\n"


@pytest.mark.parametrize("missing", [None, "missing", "file"])
def test_unavailable_input_still_fails(
    stage_input: StageInput, tmp_path: Path, missing: str | None
) -> None:
    source = tmp_path / missing if missing else None
    if missing == "file":
        assert source is not None
        source.write_text("not a project")
    stage_input = stage_input.model_copy(
        update={"inputs": InputArtifacts(rust_project=source)}
    )
    code, output = invoke(stage_input, tmp_path, no_fail=True)
    assert code == 1 and output.status == "failure"


@pytest.mark.parametrize("during", ["execute", "deliver"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_cancellation_is_preserved_even_when_cleanup_fails(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    during: str,
    cleanup_fails: bool,
    interruption: type[BaseException],
) -> None:
    def stop(*_args: Any, **_kwargs: Any) -> Any:
        raise interruption()

    def cleanup(*_args: Any, **_kwargs: Any) -> None:
        if cleanup_fails:
            raise OSError("cleanup failed")

    if during == "execute":
        monkeypatch.setattr(stage, "execute_command", stop)
    else:
        monkeypatch.setattr(WorkspaceManager, "deliver_project", stop)
    monkeypatch.setattr(WorkspaceManager, "clean_directory", cleanup)
    with pytest.raises(interruption):
        invoke(stage_input, tmp_path, no_fail=True)
    assert not (tmp_path / "stage_output.json").exists()


@pytest.mark.parametrize("no_fail", [False, True])
@pytest.mark.parametrize("delivery_fails", [False, True])
def test_cleanup_does_not_replace_an_existing_failure(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_fail: bool,
    delivery_fails: bool,
) -> None:
    def unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("delivery failed")

    def cleanup(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("cleanup failed")

    if delivery_fails:
        monkeypatch.setattr(WorkspaceManager, "deliver_project", unavailable)
    else:
        monkeypatch.setattr(
            stage,
            "execute_command",
            lambda **_kwargs: (EvaluationResult(failures_count=1), False),
        )
    monkeypatch.setattr(WorkspaceManager, "clean_directory", cleanup)
    code, output = invoke(stage_input, tmp_path, no_fail=no_fail)
    assert code == (0 if no_fail else 1)
    reason = output.metadata["skip_reason"] if no_fail else output.error
    assert reason is not None and "cleanup failed" not in reason
    if delivery_fails:
        assert "delivery failed" in reason
    else:
        assert output.metrics["failures_count"] == 1


@pytest.mark.parametrize("no_fail", [False, True])
def test_cleanup_failure_after_success_honors_no_fail(
    stage_input: StageInput,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_fail: bool,
) -> None:
    def cleanup(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("cleanup failed")

    monkeypatch.setattr(WorkspaceManager, "clean_directory", cleanup)
    code, output = invoke(stage_input, tmp_path, no_fail=no_fail)
    assert code == (0 if no_fail else 1)
    assert output.status == ("skipped" if no_fail else "failure")
    assert output.outputs.rust_project is None
    reason = output.metadata["skip_reason"] if no_fail else output.error
    assert reason == "OSError: cleanup failed"


def test_standalone_run_keeps_failure_exit_status(
    stage_input: StageInput,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli,
        "execute_command",
        lambda **_kwargs: (EvaluationResult(failures_count=1), False),
    )
    assert (
        cli.main(
            [
                "run",
                "rstest",
                "--project-dir",
                str(stage_input.inputs.rust_project),
                "--json",
            ]
        )
        == 1
    )
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
