from __future__ import annotations

import json
from pathlib import Path

from test_infrastructure.rstest.models import (
    OutputConfig,
    TestCaseFailure,
    TestRunResult,
    TestVector,
)


def test_test_vector_serialization() -> None:
    vec = TestVector(
        argv=["--flag", "val"],
        stdin="hello\n",
        rc=0,
        stdout=OutputConfig(pattern="hello\n", is_regex=False),
        stderr=OutputConfig(pattern="", is_regex=False),
    )
    raw = vec.model_dump_json()
    data = json.loads(raw)
    assert data["argv"] == ["--flag", "val"]
    assert data["stdin"] == "hello\n"
    assert data["stdout"]["pattern"] == "hello\n"

    parsed = TestVector.model_validate_json(raw)
    assert parsed == vec


def test_test_run_result_ok() -> None:
    res = TestRunResult(successes=5, failures=0, errors=0, skipped=0)
    assert res.ok is True

    res_fail = TestRunResult(
        successes=4,
        failures=1,
        errors=0,
        skipped=0,
        incorrect_testcases=[
            TestCaseFailure(
                name="test_1",
                message="assertion failed",
                test_vector_path=Path("/tmp/test1.json"),
            )
        ],
    )
    assert res_fail.ok is False
    readable = res_fail.format_readable()
    assert "Failures:    1" in readable
    assert "test_1: assertion failed" in readable


def test_test_run_result_tests_is_the_sum_of_the_outcomes() -> None:
    res = TestRunResult(successes=2, failures=1, errors=1, skipped=3)
    assert res.tests == 7
    assert "tests" not in TestRunResult.model_fields
