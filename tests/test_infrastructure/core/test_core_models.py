from __future__ import annotations

from test_infrastructure.core.models import (
    EvaluationResult,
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
        failing_testcases=[{"name": "tc1", "message": "assertion error"}],
    )
    assert res.passed is True
    assert res.tests_count == 5
    assert len(res.failing_testcases) == 1
    assert res.failing_testcases[0]["name"] == "tc1"


def test_test_gen_config_defaults() -> None:
    from test_infrastructure.core.models import TestGenConfig

    cfg = TestGenConfig()
    assert cfg.strategy == "rstest"
    assert cfg.agent == "opencode"
    assert cfg.attempts == 3
    assert cfg.timeout_s == 900.0


def test_test_gen_config_custom() -> None:
    from test_infrastructure.core.models import TestGenConfig

    cfg = TestGenConfig(
        strategy="custom",
        agent="claude-code",
        attempts=5,
        timeout_s=150.0,
    )
    assert cfg.strategy == "custom"
    assert cfg.agent == "claude-code"
    assert cfg.attempts == 5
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
