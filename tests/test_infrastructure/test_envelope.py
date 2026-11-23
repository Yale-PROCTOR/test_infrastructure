from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from test_infrastructure.envelope import (
    ContractError,
    FrameworkSettings,
    InputArtifacts,
    OutputDestinations,
    StageInput,
    StageOutput,
)


def test_stage_input_round_trip(tmp_path: Path) -> None:
    input_file = tmp_path / "stage_input.json"
    stage_in = StageInput(
        run_id="run-123",
        stage_id="test_generation",
        inputs=InputArtifacts(rust_project=Path("/tmp/rust")),
        outputs=OutputDestinations(rust_project=Path("/tmp/out_rust")),
    )
    stage_in.write(input_file)

    loaded = StageInput.read(input_file)
    assert loaded.run_id == "run-123"
    assert loaded.stage_id == "test_generation"
    assert loaded.inputs.rust_project == Path("/tmp/rust")
    assert loaded.framework.no_fail is False


@pytest.mark.parametrize("no_fail", [False, True])
def test_stage_input_preserves_no_fail(tmp_path: Path, no_fail: bool) -> None:
    path = tmp_path / "stage_input.json"
    StageInput(
        run_id="run-no-fail",
        stage_id="test_generation",
        framework=FrameworkSettings(no_fail=no_fail),
    ).write(path)
    assert StageInput.read(path).framework.no_fail is no_fail


@pytest.mark.parametrize("value", ["true", 1, 0, None, [], {}])
def test_no_fail_requires_a_boolean(value: object) -> None:
    with pytest.raises(ValidationError, match="no_fail"):
        FrameworkSettings.model_validate({"no_fail": value})


def test_stage_input_refuses_newer_schema(tmp_path: Path) -> None:
    input_file = tmp_path / "stage_input.json"
    payload = '{"schema_version": 999, "run_id": "r1", "stage_id": "s1"}'
    input_file.write_text(payload, encoding="utf-8")

    with pytest.raises(ContractError):
        StageInput.read(input_file)


def test_stage_output_validation() -> None:
    # Success without error is valid
    out_ok = StageOutput(
        status="success",
        stage_id="test_generation",
    )
    assert out_ok.status == "success"

    # Failure without error raises ValidationError
    with pytest.raises(ValidationError):
        StageOutput(
            status="failure",
            stage_id="test_generation",
        )

    # Success with error raises ValidationError
    with pytest.raises(ValidationError):
        StageOutput(
            status="success",
            stage_id="test_generation",
            error="should not be here",
        )
