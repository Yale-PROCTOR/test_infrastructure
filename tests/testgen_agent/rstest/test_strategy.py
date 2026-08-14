from __future__ import annotations

from pathlib import Path

from testgen_agent.core.models import EvaluationResult
from testgen_agent.rstest.strategy import RstestStrategy


def test_rstest_strategy_interface(tmp_path: Path) -> None:
    strat = RstestStrategy()
    assert strat.name == "rstest"

    eval_pass = EvaluationResult(passed=True, tests_count=3, successes_count=3)
    assert strat.is_converged(eval_pass) is True

    eval_fail = EvaluationResult(passed=False, tests_count=3, failures_count=1)
    assert strat.is_converged(eval_fail) is False

    prompt = strat.build_prompt(tmp_path, eval_fail, attempt=1)
    assert "Attempt 1" in prompt
