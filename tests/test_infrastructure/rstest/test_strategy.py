from __future__ import annotations

from pathlib import Path

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.rstest.strategy import RstestStrategy


def test_rstest_strategy_interface(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "demo"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    strat = RstestStrategy()
    assert strat.name == "rstest"

    eval_pass = EvaluationResult(
        passed=True,
        tests_count=3,
        successes_count=3,
        coverage_percent=85.0,
    )
    assert strat.is_converged(eval_pass) is True
    assert strat.is_converged(eval_pass, min_coverage=80.0) is True
    assert strat.is_converged(eval_pass, min_coverage=90.0) is False

    eval_no_cov = EvaluationResult(passed=True, tests_count=3, successes_count=3)
    assert strat.is_converged(eval_no_cov) is True
    assert strat.is_converged(eval_no_cov, min_coverage=80.0) is False

    eval_fail = EvaluationResult(passed=False, tests_count=3, failures_count=1)
    assert strat.is_converged(eval_fail) is False

    prompt = strat.build_prompt(tmp_path, eval_fail, attempt=1)
    assert "Attempt 1" in prompt


def test_rstest_strategy_evaluate_failing_testcases(
    tmp_path: Path, monkeypatch
) -> None:
    from test_infrastructure.rstest.models import TestCaseFailure, TestRunResult

    strat = RstestStrategy()
    monkeypatch.setattr(
        strat._runner,
        "run_tests",
        lambda *args, **kwargs: TestRunResult(
            tests=2,
            failures=1,
            incorrect_testcases=[TestCaseFailure(name="test_1", message="mismatch")],
        ),
    )

    res = strat.evaluate(tmp_path, timeout_s=10.0)
    assert res.passed is False
    assert res.tests_count == 2
    assert res.failures_count == 1
    assert len(res.failing_testcases) == 1
    assert res.failing_testcases[0]["name"] == "test_1"
    assert res.failing_testcases[0]["message"] == "mismatch"
