from __future__ import annotations

from pathlib import Path
from typing import override

from testgen_agent.core.agent import FakeAgentBinary
from testgen_agent.core.loop import ConvergenceLoop
from testgen_agent.core.models import EvaluationResult, TestGenConfig
from testgen_agent.core.protocols import TestGenStrategy


class MockStrategy(TestGenStrategy):
    def __init__(self, outcomes: list[EvaluationResult]) -> None:
        self.outcomes = outcomes
        self.call_count = 0
        self.setup_called = False

    @property
    @override
    def name(self) -> str:
        return "mock"

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
    ) -> None:
        self.setup_called = True
        (project_dir / "setup_done.txt").write_text("done", encoding="utf-8")

    @override
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        res = self.outcomes[min(self.call_count, len(self.outcomes) - 1)]
        self.call_count += 1
        return res

    @override
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
    ) -> str:
        return f"Fix errors in attempt {attempt}"

    @override
    def is_converged(
        self,
        evaluation: EvaluationResult,
        min_coverage: float | None = None,
    ) -> bool:
        return evaluation.passed and evaluation.tests_count > 0


def test_convergence_loop_immediate_pass(tmp_path: Path) -> None:
    eval_pass = EvaluationResult(passed=True, tests_count=5, successes_count=5)
    strategy = MockStrategy([eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(strategy, agent, TestGenConfig(attempts=3, timeout_s=300.0))

    res = loop.run(tmp_path)

    assert res.success is True
    assert res.iterations == 0
    assert strategy.setup_called is True
    assert len(agent.invocations) == 0


def test_convergence_loop_passes_on_attempt_2(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(passed=False, tests_count=1, failures_count=1)
    eval_pass = EvaluationResult(passed=True, tests_count=2, successes_count=2)
    # initial -> attempt 1 fail -> attempt 2 pass
    strategy = MockStrategy([eval_fail, eval_fail, eval_pass])

    def fix_action(ws: Path, prompt: str) -> None:
        (ws / "fixed.txt").write_text("fixed", encoding="utf-8")

    agent = FakeAgentBinary(action=fix_action)
    loop = ConvergenceLoop(strategy, agent, TestGenConfig(attempts=3, timeout_s=300.0))

    res = loop.run(tmp_path)

    assert res.success is True
    assert res.iterations == 2
    assert len(agent.invocations) == 2


def test_convergence_loop_fails_after_max_attempts(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(passed=False, tests_count=1, failures_count=1)
    strategy = MockStrategy([eval_fail])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(strategy, agent, TestGenConfig(attempts=2, timeout_s=300.0))

    res = loop.run(tmp_path)

    assert res.success is False
    assert res.iterations == 2
    assert len(agent.invocations) == 2
