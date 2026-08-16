from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from test_infrastructure.envelope import (
    ContractError,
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
