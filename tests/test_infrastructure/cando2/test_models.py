from __future__ import annotations

from pathlib import Path

from test_infrastructure.cando2.models import Cando2RunResult, Cando2TestCaseFailure


def test_cando2_test_case_failure_model() -> None:
    failure = Cando2TestCaseFailure(
        name="test_1",
        outcome="VectorComparisonFailed",
        message="State mismatch",
        diff="Expected 10, got 20",
        test_vector_path=Path("/tmp/1.json"),
    )
    assert failure.name == "test_1"
    assert failure.outcome == "VectorComparisonFailed"
    assert failure.message == "State mismatch"
    assert failure.diff == "Expected 10, got 20"
    assert failure.test_vector_path == Path("/tmp/1.json")
    # The vector content is not duplicated into the result; read test_vector_path.
    assert "test_vector_data" not in Cando2TestCaseFailure.model_fields
    assert "test_vector_data" not in failure.model_dump()


def test_cando2_run_result_ok_property() -> None:
    # Passing result
    res_pass = Cando2RunResult(
        successes=3,
        failures=0,
        errors=0,
        skipped=0,
    )
    assert res_pass.ok is True

    # Result with failures
    res_fail = Cando2RunResult(
        successes=2,
        failures=1,
        errors=0,
    )
    assert res_fail.ok is False

    # Result with errors
    res_err = Cando2RunResult(
        successes=2,
        errors=1,
    )
    assert res_err.ok is False

    # Result with compiler errors
    res_comp_err = Cando2RunResult(
        successes=3,
        compiler_errors=["mismatched types"],
    )
    assert res_comp_err.ok is False

    # Result with execution error
    res_exec_err = Cando2RunResult(
        execution_error="binary not found",
    )
    assert res_exec_err.ok is False


def test_cando2_run_result_tests_is_the_sum_of_the_outcomes() -> None:
    res = Cando2RunResult(successes=2, failures=1, errors=1, skipped=3)
    assert res.tests == 7
    assert "tests" not in Cando2RunResult.model_fields
