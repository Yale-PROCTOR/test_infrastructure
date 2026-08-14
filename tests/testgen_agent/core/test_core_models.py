from __future__ import annotations

from testgen_agent.core.models import (
    EvaluationResult,
    LoopConfig,
    TestGenRunResult,
)


def test_evaluation_result() -> None:
    res = EvaluationResult(
        passed=True,
        tests_count=5,
        successes_count=5,
        failures_count=0,
        errors_count=0,
        skipped_count=0,
        coverage_percent=100.0,
    )
    assert res.passed is True
    assert res.tests_count == 5


def test_loop_config() -> None:
    cfg = LoopConfig(max_attempts=5, timeout_s=150.0)
    assert cfg.max_attempts == 5
    assert cfg.timeout_s == 150.0


def test_test_gen_run_result() -> None:
    eval_res = EvaluationResult(passed=True, tests_count=3, successes_count=3)
    run_res = TestGenRunResult(
        success=True,
        strategy_name="rstest",
        iterations=1,
        final_evaluation=eval_res,
    )
    assert run_res.success is True
    assert run_res.strategy_name == "rstest"
