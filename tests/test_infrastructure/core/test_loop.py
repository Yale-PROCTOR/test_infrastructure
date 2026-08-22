from __future__ import annotations

from pathlib import Path
from typing import override

from test_infrastructure.core.agent import FakeAgentBinary
from test_infrastructure.core.loop import ConvergenceLoop
from test_infrastructure.core.models import EvaluationResult, TestGenConfig
from test_infrastructure.core.protocols import TestGenStrategy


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
        overwrite: bool = False,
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
        min_coverage: float | None = None,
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


def test_convergence_loop_records_artifacts(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(
        passed=False,
        tests_count=1,
        failures_count=1,
        summary="Test failed on 1 vector",
    )
    eval_pass = EvaluationResult(
        passed=True,
        tests_count=2,
        successes_count=2,
        summary="All tests passed",
        coverage_percent=100.0,
        coverage_summary={"lines": {"count": 10, "covered": 10, "percent": 100.0}},
    )
    strategy = MockStrategy([eval_fail, eval_fail, eval_pass])

    def fix_action(ws: Path, prompt: str) -> None:
        (ws / "fixed.txt").write_text("fixed content", encoding="utf-8")

    agent = FakeAgentBinary(action=fix_action)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )

    res = loop.run(workspace_dir)
    assert res.success is True

    attempt1_dir = artifacts_dir / "attempts" / "attempt_1"
    assert (attempt1_dir / "prompt.md").exists()
    assert (attempt1_dir / "agent.jsonl").exists()
    assert (attempt1_dir / "evaluation.txt").exists()
    assert (attempt1_dir / "patch.diff").exists()

    assert (artifacts_dir / "coverage.json").exists()
    assert (artifacts_dir / "summary.json").exists()


def test_convergence_loop_artifacts_isolation(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "custom_artifacts"

    eval_fail = EvaluationResult(passed=False, tests_count=1, failures_count=1)
    eval_pass = EvaluationResult(passed=True, tests_count=1, successes_count=1)
    strategy = MockStrategy([eval_fail, eval_pass])

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, timeout_s=300.0),
    )

    # 1. When artifacts_dir is None, no in-workspace artifact dump is created
    res = loop.run(workspace_dir)
    assert res.success is True
    assert not (workspace_dir / ".testinfra").exists()

    # 2. When artifacts_dir is provided, all telemetry is recorded there
    strategy2 = MockStrategy([eval_fail, eval_pass])
    loop2 = ConvergenceLoop(
        strategy2,
        agent,
        TestGenConfig(attempts=2, timeout_s=300.0),
    )
    res2 = loop2.run(workspace_dir, artifacts_dir=artifacts_dir)
    assert res2.success is True
    assert (artifacts_dir / "summary.json").exists()
    assert (artifacts_dir / "attempts" / "attempt_1" / "prompt.md").exists()
    assert (artifacts_dir / "attempts" / "attempt_1" / "agent.jsonl").exists()
