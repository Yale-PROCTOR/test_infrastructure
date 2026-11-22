from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, override

import pytest

from test_infrastructure.core.agents import FakeAgentBinary
from test_infrastructure.core.agents.base import AgentExecutionResult
from test_infrastructure.core.loop import ConvergenceLoop
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    VerificationRun,
)
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.core.render import render_evaluation
from test_infrastructure.core.telemetry import (
    RunSummary,
)
from test_infrastructure.core.workspace import WorkspaceManager


class MockStrategy(TestGenStrategy):
    def __init__(self, outcomes: list[EvaluationResult]) -> None:
        self.outcomes = outcomes
        self.call_count = 0
        self.setup_called = False
        self.complete_called = False
        self.finalize_called = False
        self.prune_called = False

    @property
    @override
    def name(self) -> str:
        return "mock"

    @classmethod
    @override
    def add_cli_arguments(cls, parser: Any) -> None:
        pass

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
        seed_agent_assets: bool = True,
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
        if not evaluation.passed or evaluation.tests_count == 0:
            return False
        if min_coverage is not None:
            if evaluation.coverage_percent is None:
                return False
            return evaluation.coverage_percent >= min_coverage
        return True

    @override
    def complete_test_vectors(
        self,
        project_dir: Path,
        timeout_s: float,
    ) -> tuple[bool, str]:
        self.complete_called = True
        return True, ""

    @override
    def teardown(self, project_dir: Path) -> None:
        pass

    @override
    def finalize_workspace(self, project_dir: Path) -> None:
        self.finalize_called = True

    @override
    def prune_failing_tests(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
    ) -> int:
        self.prune_called = True
        return len(evaluation.failing_testcases)


def test_convergence_loop_immediate_pass(tmp_path: Path) -> None:
    eval_pass = EvaluationResult(successes_count=5)
    strategy = MockStrategy([eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy, agent, TestGenConfig(attempts=3, build_timeout_s=300.0)
    )

    res = loop.run(tmp_path)

    assert res.success is True
    assert res.iterations == 0
    assert strategy.setup_called is True
    assert len(agent.invocations) == 0


def test_convergence_loop_passes_on_attempt_2(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(successes_count=2)
    # initial -> attempt 1 fail -> attempt 2 pass
    strategy = MockStrategy([eval_fail, eval_fail, eval_pass])

    def fix_action(ws: Path, prompt: str) -> None:
        (ws / "fixed.txt").write_text("fixed", encoding="utf-8")

    agent = FakeAgentBinary(action=fix_action)
    loop = ConvergenceLoop(
        strategy, agent, TestGenConfig(attempts=3, build_timeout_s=300.0)
    )

    res = loop.run(tmp_path)

    assert res.success is True
    assert res.iterations == 2
    assert len(agent.invocations) == 2


def test_convergence_loop_fails_after_max_attempts(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(failures_count=1)
    strategy = MockStrategy([eval_fail])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy, agent, TestGenConfig(attempts=2, build_timeout_s=300.0)
    )

    res = loop.run(tmp_path)

    assert res.success is False
    assert res.iterations == 2
    assert len(agent.invocations) == 2


def test_convergence_loop_gives_each_step_its_own_limit(tmp_path: Path) -> None:
    """Agent attempts get `agent_timeout_s`; evaluations get `build_timeout_s`."""
    eval_fail = EvaluationResult(failures_count=1)
    seen: dict[str, list[float]] = {"agent": [], "evaluate": []}

    class RecordingStrategy(MockStrategy):
        @override
        def evaluate(
            self,
            project_dir: Path,
            timeout_s: float,
            collect_coverage: bool = False,
        ) -> EvaluationResult:
            seen["evaluate"].append(timeout_s)
            return super().evaluate(project_dir, timeout_s, collect_coverage)

    class RecordingAgent(FakeAgentBinary):
        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ) -> AgentExecutionResult:
            seen["agent"].append(timeout_s)
            return super().run(workspace_dir, prompt, timeout_s, transcript=transcript)

    config = TestGenConfig(attempts=1, build_timeout_s=111.0, agent_timeout_s=222.0)
    ConvergenceLoop(RecordingStrategy([eval_fail]), RecordingAgent(), config).run(
        tmp_path
    )

    assert seen == {"agent": [222.0], "evaluate": [111.0, 111.0]}


def test_convergence_loop_records_artifacts(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(
        failures_count=1,
    )
    eval_pass = EvaluationResult(
        successes_count=2,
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
        TestGenConfig(attempts=2, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )

    res = loop.run(workspace_dir)
    assert res.success is True

    attempt1_dir = artifacts_dir / "attempts" / "attempt_1"
    assert (attempt1_dir / "prompt.md").exists()
    assert (attempt1_dir / "agent.jsonl").exists()
    assert (attempt1_dir / "agent.log").exists()
    assert (attempt1_dir / "evaluation.txt").exists()
    assert (attempt1_dir / "patch.diff").exists()

    assert (artifacts_dir / "coverage.json").exists()
    assert (artifacts_dir / "summary.json").exists()


def test_convergence_loop_writes_the_prompt_before_the_agent_runs(
    tmp_path: Path,
) -> None:
    """An attempt cut short by a kill still has its prompt and its transcript."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"
    attempt1_dir = artifacts_dir / "attempts" / "attempt_1"
    seen: list[str] = []

    def look(ws: Path, prompt: str) -> None:
        del ws
        seen.append((attempt1_dir / "prompt.md").read_text(encoding="utf-8"))
        assert seen[-1] == prompt

    strategy = MockStrategy([EvaluationResult(failures_count=1)] * 2)
    agent = FakeAgentBinary(action=look, output_text='{"type": "step_start"}\n')
    ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    ).run(workspace_dir)

    assert len(seen) == 1
    assert (attempt1_dir / "agent.jsonl").read_text(encoding="utf-8") == (
        '{"type": "step_start"}\n'
    )


def test_convergence_loop_artifacts_isolation(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "custom_artifacts"

    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(successes_count=1)
    strategy = MockStrategy([eval_fail, eval_pass])

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, build_timeout_s=300.0),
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
        TestGenConfig(attempts=2, build_timeout_s=300.0),
    )
    res2 = loop2.run(workspace_dir, artifacts_dir=artifacts_dir)
    assert res2.success is True
    assert (artifacts_dir / "summary.json").exists()
    assert (artifacts_dir / "attempts" / "attempt_1" / "prompt.md").exists()
    assert (artifacts_dir / "attempts" / "attempt_1" / "agent.jsonl").exists()
    assert (artifacts_dir / "attempts" / "attempt_1" / "agent.log").exists()


def test_convergence_loop_soft_coverage_success(tmp_path: Path) -> None:
    """When all tests pass but min_coverage is not reached, loop returns success."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()

    eval_pass_low_cov = EvaluationResult(
        successes_count=5,
        coverage_percent=55.0,
        coverage_summary={"lines": {"count": 100, "covered": 55, "percent": 55.0}},
    )
    strategy = MockStrategy([eval_pass_low_cov, eval_pass_low_cov])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, min_coverage=80.0, collect_coverage=True),
    )

    res = loop.run(workspace_dir)
    assert res.success is True
    assert res.iterations == 2
    assert res.final_evaluation.coverage_percent == 55.0


def test_convergence_loop_zero_tests_is_failure(tmp_path: Path) -> None:
    """Zero tests executed is treated as failure even if passed is True."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()

    eval_zero_tests = EvaluationResult(successes_count=0)
    strategy = MockStrategy([eval_zero_tests, eval_zero_tests])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(strategy, agent, TestGenConfig(attempts=2))

    res = loop.run(workspace_dir)
    assert res.success is False
    assert res.iterations == 2


def test_convergence_loop_preserves_passed_attempt_on_subsequent_failure(
    tmp_path: Path,
) -> None:
    """If attempt 1 passes (low cov) and attempt 2 breaks, rollback keeps attempt 1."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    (workspace_dir / "Cargo.toml").write_text('[package]\nname="t"\n', encoding="utf-8")

    eval_pass_low = EvaluationResult(
        successes_count=2,
        coverage_percent=50.0,
    )
    eval_fail = EvaluationResult(failures_count=1)

    # Initial eval: fail -> Attempt 1: pass low -> Attempt 2: fail
    strategy = MockStrategy([eval_fail, eval_pass_low, eval_fail])

    def action(ws: Path, prompt: str) -> None:
        if "attempt 1" in prompt.lower():
            (ws / "attempt1_passed.txt").write_text("ok", encoding="utf-8")
        else:
            (ws / "attempt2_broken.txt").write_text("broken", encoding="utf-8")

    agent = FakeAgentBinary(action=action)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, min_coverage=90.0, collect_coverage=True),
        revert_on_failure=True,
    )

    res = loop.run(workspace_dir)
    assert res.success is True
    assert (workspace_dir / "attempt1_passed.txt").exists()
    assert not (workspace_dir / "attempt2_broken.txt").exists()


def test_convergence_loop_telemetry_and_efficiency_summary(
    tmp_path: Path,
) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(
        successes_count=10,
        coverage_percent=95.0,
    )
    strategy = MockStrategy([eval_fail, eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )

    res = loop.run(workspace_dir)
    assert res.success is True
    assert "efficiency" in res.metrics
    assert res.metrics["efficiency"]["first_attempt_converged"] is True
    assert (artifacts_dir / "summary.json").exists()

    summary_bytes = (artifacts_dir / "summary.json").read_text(encoding="utf-8")
    summary_data = json.loads(summary_bytes)
    assert summary_data["success"] is True
    assert summary_data["strategy"] == "mock"
    assert summary_data["iterations"] == 1
    assert summary_data["evaluation"]["tests_count"] == 10
    assert summary_data["evaluation"]["coverage_percent"] == 95.0
    assert summary_data["telemetry"]["efficiency"]["first_attempt_converged"] is True


def test_convergence_loop_zero_attempts_baseline(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_pass = EvaluationResult(
        successes_count=5,
        coverage_percent=90.0,
    )
    strategy = MockStrategy([eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=0, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )

    res = loop.run(workspace_dir)
    assert res.success is True
    assert res.iterations == 0
    assert len(agent.invocations) == 0
    assert strategy.setup_called is True
    assert (artifacts_dir / "summary.json").exists()
    summary_data = json.loads(
        (artifacts_dir / "summary.json").read_text(encoding="utf-8")
    )
    assert summary_data["success"] is True
    assert summary_data["iterations"] == 0
    assert summary_data["evaluation"]["tests_count"] == 5


def test_summary_json_preserves_success_when_agent_process_fails(
    tmp_path: Path,
) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(
        successes_count=5,
        coverage_percent=80.0,
    )
    strategy = MockStrategy([eval_fail, eval_pass])
    # Agent fails (e.g. exit code != 0 or timeout), but changes were made and tests pass
    agent = FakeAgentBinary(success=False)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )

    res = loop.run(workspace_dir)
    assert res.success is True

    summary_file = artifacts_dir / "summary.json"
    assert summary_file.exists()
    summary_data = json.loads(summary_file.read_text(encoding="utf-8"))

    # Crucial assertions:
    # 1. Top-level 'success' reflects test generation success (True)
    assert summary_data["success"] is True
    # 2. Agent process failure is isolated to attempt telemetry, not cumulative
    assert summary_data["telemetry"]["attempts"][0]["agent_process_success"] is False
    assert "agent_process_success" not in summary_data["telemetry"]["cumulative"]


def test_run_summary_schema_fields() -> None:
    """Ensure RunSummary schema cleanly separates run, evaluation, and telemetry."""
    fields = set(RunSummary.model_fields.keys())
    assert fields == {
        "success",
        "converged",
        "strategy",
        "iterations",
        "evaluation",
        "telemetry",
    }


def test_exhaustion_fails_when_agent_makes_zero_work(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(failures_count=1)
    eval_pass_no_cov = EvaluationResult(successes_count=1, coverage_percent=None)
    strategy = MockStrategy([eval_fail, eval_pass_no_cov])
    # Agent performs no modifications to workspace
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, min_coverage=80.0),
    )
    res = loop.run(tmp_path)
    assert res.success is False


def test_exhaustion_fails_when_coverage_is_zero(tmp_path: Path) -> None:
    eval_zero_cov = EvaluationResult(successes_count=1, coverage_percent=0.0)
    strategy = MockStrategy([eval_zero_cov])

    def modify(ws: Path, prompt: str) -> None:
        (ws / "tests.rs").write_text("// dummy test", encoding="utf-8")

    agent = FakeAgentBinary(action=modify)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, min_coverage=50.0),
    )
    res = loop.run(tmp_path)
    assert res.success is False


def test_exhaustion_soft_success_with_subthreshold_coverage(
    tmp_path: Path,
) -> None:
    eval_partial = EvaluationResult(successes_count=3, coverage_percent=45.0)
    strategy = MockStrategy([eval_partial])

    def modify(ws: Path, prompt: str) -> None:
        (ws / "tests.rs").write_text("// good tests", encoding="utf-8")

    agent = FakeAgentBinary(action=modify)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, min_coverage=80.0),
    )
    res = loop.run(tmp_path)
    assert res.success is True


def test_exhaustion_soft_success_without_coverage_configured(
    tmp_path: Path,
) -> None:
    eval_pass_no_cov = EvaluationResult(successes_count=3, coverage_percent=None)
    eval_fail = EvaluationResult(failures_count=1)
    strategy = MockStrategy([eval_fail, eval_pass_no_cov])

    def modify(ws: Path, prompt: str) -> None:
        (ws / "tests.rs").write_text("// good tests", encoding="utf-8")

    agent = FakeAgentBinary(action=modify)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, min_coverage=None),
    )
    res = loop.run(tmp_path)
    assert res.success is True


def test_loop_invokes_complete_test_vectors_when_enabled(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(successes_count=1)
    # initial -> attempt 1 pass
    strategy = MockStrategy([eval_fail, eval_pass])

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, complete_vectors=True),
    )
    res = loop.run(tmp_path)
    assert res.success is True
    assert strategy.complete_called is True


def test_loop_skips_complete_test_vectors_when_disabled(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(successes_count=1)
    # initial -> attempt 1 pass
    strategy = MockStrategy([eval_fail, eval_pass])

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, complete_vectors=False),
    )
    res = loop.run(tmp_path)
    assert res.success is True
    assert strategy.complete_called is False


def test_loop_runner_script_auto_complete_lifecycle(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(successes_count=1)
    strategy = MockStrategy([eval_fail, eval_pass])

    runner_script = tmp_path / ".scripts" / "run_tests.sh"
    seen_in_attempt: list[str] = []

    def inspect_action(ws: Path, prompt: str) -> None:
        if runner_script.exists():
            seen_in_attempt.append(runner_script.read_text(encoding="utf-8"))

    agent = FakeAgentBinary(action=inspect_action)
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, complete_vectors=True),
    )
    res = loop.run(tmp_path)
    assert res.success is True

    # During attempt: agent saw --auto-complete
    assert len(seen_in_attempt) == 1
    assert "--auto-complete" in seen_in_attempt[0]

    # After finalization on success: delivered script is clean and read-only
    final_content = runner_script.read_text(encoding="utf-8")
    assert "--auto-complete" not in final_content
    assert (runner_script.stat().st_mode & 0o222) == 0  # No write bits


def test_loop_delivery_sanitizes_vectors_on_success(tmp_path: Path) -> None:
    eval_pass = EvaluationResult(successes_count=1)
    strategy = MockStrategy([eval_pass])

    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    vec1 = vectors_dir / "1.json"
    vec1.write_text(
        json.dumps(
            {
                "_auto_complete": True,
                "inputs": [1, 2],
                "outputs": [3],
            }
        ),
        encoding="utf-8",
    )

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    assert res.success is True

    # Vector should be sanitized
    vec1_data = json.loads(vec1.read_text(encoding="utf-8"))
    assert "_auto_complete" not in vec1_data
    assert "outputs" in vec1_data

    # Runner script should be locked to read-only
    runner_script = tmp_path / ".scripts" / "run_tests.sh"
    assert runner_script.exists()
    assert "--auto-complete" not in runner_script.read_text(encoding="utf-8")
    assert (runner_script.stat().st_mode & 0o222) == 0


def test_loop_sanitization_removes_all_directive_aliases(tmp_path: Path) -> None:
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()

    v1 = vectors_dir / "1.json"
    v1.write_text(
        json.dumps({"_auto_complete": True, "argv": ["1"], "rc": 0}),
        encoding="utf-8",
    )

    v2 = vectors_dir / "2.json"
    v2.write_text(
        json.dumps({"auto_complete": True, "argv": ["2"], "rc": 0}),
        encoding="utf-8",
    )

    v3 = vectors_dir / "3.json"
    v3.write_text(
        json.dumps({"_complete": True, "argv": ["3"], "rc": 0}),
        encoding="utf-8",
    )

    ConvergenceLoop._sanitize_delivered_test_vectors(tmp_path)

    for v in (v1, v2, v3):
        data = json.loads(v.read_text(encoding="utf-8"))
        assert "_auto_complete" not in data
        assert "auto_complete" not in data
        assert "_complete" not in data
        assert "rc" in data


def test_loop_rejects_non_relocatable_convergence(tmp_path: Path, monkeypatch) -> None:
    eval_initial = EvaluationResult(
        failures_count=1,
    )
    eval_att1 = EvaluationResult(
        successes_count=1,
    )
    eval_att2 = EvaluationResult(
        successes_count=1,
    )
    strategy = MockStrategy([eval_initial, eval_att1, eval_att2])

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, build_timeout_s=300.0),
    )

    # First attempt: relocation verification fails
    # Second attempt: relocation verification passes
    reloc_calls: list[Path] = []
    reloc_results = [
        (
            False,
            EvaluationResult(
                failures_count=1,
                failing_testcases=[{"name": "01", "diff": "path diff"}],
            ),
        ),
        (
            True,
            EvaluationResult(
                successes_count=1,
            ),
        ),
    ]

    def mock_verify_relocation(workspace_dir: Path, strat, timeout_s: float):
        reloc_calls.append(workspace_dir)
        return reloc_results.pop(0)

    monkeypatch.setattr(
        "test_infrastructure.core.relocation.RelocationVerifier.verify_relocation",
        mock_verify_relocation,
    )

    res = loop.run(tmp_path)
    assert res.success is True
    # Converged on attempt 2 after attempt 1 was rejected by relocation verifier
    assert res.iterations == 2
    assert len(reloc_calls) == 2


def test_finalize_run_calls_strategy_finalize_workspace(tmp_path: Path) -> None:
    eval_pass = EvaluationResult(successes_count=1)
    strategy = MockStrategy([eval_pass])

    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    assert res.success is True
    assert strategy.finalize_called is True


def test_finalize_run_creates_clean_final_checkpoint(tmp_path: Path) -> None:
    eval_pass = EvaluationResult(successes_count=1)

    class TemplateModifyingStrategy(MockStrategy):
        @override
        def setup_workspace(
            self,
            project_dir: Path,
            timeout_s: float,
            initial_assets: Path | None = None,
            overwrite: bool = False,
            target_kind: Literal["lib", "bin"] | None = None,
            seed_agent_assets: bool = True,
        ) -> None:
            super().setup_workspace(
                project_dir, timeout_s, initial_assets, overwrite, target_kind
            )
            (project_dir / "TEMP_TEMPLATE.md").write_text(
                "ephemeral guide", encoding="utf-8"
            )

        @override
        def finalize_workspace(self, project_dir: Path) -> None:
            super().finalize_workspace(project_dir)
            tmpl = project_dir / "TEMP_TEMPLATE.md"
            if tmpl.exists():
                tmpl.unlink()

    strategy = TemplateModifyingStrategy([eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    assert res.success is True

    from test_infrastructure.core.workspace import WorkspaceManager

    # Git working tree must be completely clean (no unstaged deletions or modifications)
    status_res = WorkspaceManager._run_git_cmd(tmp_path, ["status", "--porcelain"])
    assert status_res.stdout.strip() == ""

    # Git log should include finalization commit
    log_res = WorkspaceManager._run_git_cmd(tmp_path, ["log", "--oneline", "-n", "1"])
    assert "testgen: finalized workspace" in log_res.stdout


def test_convergence_loop_handles_evaluation_crash_and_cleans_workspace(
    tmp_path: Path,
) -> None:
    eval_fail = EvaluationResult(
        failures_count=1,
        failing_testcases=[{"name": "t1"}],
    )
    eval_pass = EvaluationResult(successes_count=1)

    class CrashOnAttempt1Strategy(MockStrategy):
        @override
        def evaluate(
            self,
            project_dir: Path,
            timeout_s: float,
            collect_coverage: bool = False,
        ) -> EvaluationResult:
            if self.call_count == 1:
                self.call_count += 1
                # Simulate unhandled evaluation error like ETXTBSY on attempt 1
                raise OSError(26, "Text file busy: driver")
            return super().evaluate(project_dir, timeout_s, collect_coverage)

    strategy = CrashOnAttempt1Strategy([eval_fail, eval_pass])

    class PollutingAgent(FakeAgentBinary):
        def __init__(self) -> None:
            super().__init__()
            self.call_num = 0

        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ) -> AgentExecutionResult:
            self.call_num += 1
            if self.call_num == 1:
                # Leave dirty untracked file
                (workspace_dir / "untracked_pollution.txt").write_text(
                    "junk", encoding="utf-8"
                )
            return super().run(workspace_dir, prompt, timeout_s)

    agent = PollutingAgent()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, build_timeout_s=300.0),
        revert_on_failure=True,
    )
    res = loop.run(tmp_path)

    # Attempt 1 crashed and was cleanly reverted (pollution gone)
    assert not (tmp_path / "untracked_pollution.txt").exists()
    # Attempt 2 succeeded
    assert res.success is True
    assert res.iterations == 2


def test_convergence_loop_handles_vector_completion_crash(tmp_path: Path) -> None:
    eval_fail = EvaluationResult(
        failures_count=1,
        failing_testcases=[{"name": "t1"}],
    )
    eval_pass = EvaluationResult(successes_count=1)

    class CrashCompletionStrategy(MockStrategy):
        @override
        def complete_test_vectors(
            self, project_dir: Path, timeout_s: float
        ) -> tuple[bool, str]:
            raise RuntimeError("Corrupted vector JSON crash")

    strategy = CrashCompletionStrategy([eval_fail, eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, complete_vectors=True),
        revert_on_failure=True,
    )
    res = loop.run(tmp_path)
    # Loop should not crash; it converges because evaluate passed on attempt 1
    assert res.success is True


def test_convergence_loop_evaluation_crash_sets_execution_error_without_fake_testcases(
    tmp_path: Path,
) -> None:
    eval_fail = EvaluationResult(failures_count=1)

    class AlwaysCrashStrategy(MockStrategy):
        @override
        def evaluate(
            self,
            project_dir: Path,
            timeout_s: float,
            collect_coverage: bool = False,
        ) -> EvaluationResult:
            raise OSError(26, "Text file busy: driver")

    strategy = AlwaysCrashStrategy([eval_fail])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
        revert_on_failure=True,
    )
    res = loop.run(tmp_path)
    assert res.success is False
    assert "Text file busy" in res.final_evaluation.execution_error
    # failing_testcases must remain empty, never populated with synthetic
    # pseudo-testcases
    assert res.final_evaluation.failing_testcases == []


def test_checkpoint_failure_on_passing_attempt_does_not_abort_loop(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from test_infrastructure.core.workspace import WorkspaceError, WorkspaceManager

    eval_init = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(
        successes_count=2,
        coverage_percent=50.0,
        coverage_summary={"lines": {"percent": 50.0}},
    )

    strategy = MockStrategy([eval_init, eval_pass])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )

    orig_create = WorkspaceManager.create_checkpoint

    def mock_create(project_dir: Path, msg: str) -> str:
        if "attempt 1 passed" in msg:
            raise WorkspaceError("Simulated git indexing crash during checkpoint")
        return orig_create(project_dir, msg)

    with patch.object(WorkspaceManager, "create_checkpoint", side_effect=mock_create):
        res = loop.run(tmp_path)

    # Must not raise and must successfully salvage the passing evaluation
    assert res.success is True
    assert res.final_evaluation.passed is True
    assert res.final_evaluation.successes_count == 2


def test_last_resort_recovery_salvages_passing_attempt_on_fatal_crash(
    tmp_path: Path,
) -> None:
    eval_init = EvaluationResult(failures_count=1)
    eval_pass1 = EvaluationResult(
        successes_count=2,
        coverage_percent=50.0,
        coverage_summary={"lines": {"percent": 50.0}},
    )

    class FatalCrashOnAttempt2Strategy(MockStrategy):
        @override
        def build_prompt(
            self,
            project_dir: Path,
            evaluation: EvaluationResult,
            attempt: int,
            min_coverage: float | None = None,
        ) -> str:
            if attempt == 2:
                raise RuntimeError("Catastrophic python crash in prompt synthesis")
            return super().build_prompt(project_dir, evaluation, attempt, min_coverage)

    strategy = FatalCrashOnAttempt2Strategy([eval_init, eval_pass1])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, build_timeout_s=300.0),
    )

    # When attempt 2 suffers an unhandled fatal error, loop.run() must salvage
    # attempt 1's passing evaluation as a last resort
    res = loop.run(tmp_path)
    assert res.success is True
    assert res.final_evaluation.passed is True
    assert res.final_evaluation.tests_count == 2


def test_fatal_crash_without_prior_pass_returns_structured_failure(
    tmp_path: Path,
) -> None:
    class FatalCrashStrategy(MockStrategy):
        @override
        def setup_workspace(
            self,
            project_dir: Path,
            timeout_s: float,
            initial_assets: Path | None = None,
            overwrite: bool = False,
            target_kind: Literal["lib", "bin"] | None = None,
            seed_agent_assets: bool = True,
        ) -> None:
            raise RuntimeError("Fatal filesystem setup failure")

    strategy = FatalCrashStrategy([])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )

    # Must return a structured TestGenRunResult(success=False) rather than raising
    res = loop.run(tmp_path)
    assert res.success is False
    err_msg = res.final_evaluation.execution_error or ""
    assert "Fatal filesystem setup failure" in err_msg


def test_convergence_loop_invokes_agent_setup_workspace_upfront(
    tmp_path: Path,
) -> None:
    class TrackingAgent(FakeAgentBinary):
        setup_called = False

        @override
        def setup_workspace(self, workspace_dir: Path) -> None:
            self.setup_called = True
            (workspace_dir / "agent_config.json").write_text("{}", encoding="utf-8")

    strategy = MockStrategy(
        [
            EvaluationResult(
                successes_count=1,
            )
        ]
    )
    agent = TrackingAgent()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    assert res.success is True
    assert agent.setup_called is True
    # Verify agent_config.json was included in the harness setup checkpoint!
    from test_infrastructure.core.workspace import WorkspaceManager

    res_log = WorkspaceManager._run_git_cmd(
        tmp_path, ["log", "--stat", "--grep=testgen: harness setup"]
    )
    assert "agent_config.json" in res_log.stdout


def test_convergence_loop_pruning_net_gaining_attempt(tmp_path: Path) -> None:
    # Initial: 0 tests pass
    eval_init = EvaluationResult()
    # Attempt 1: 5 pass, 1 fails (net gain of 5)
    eval_attempt1 = EvaluationResult(
        successes_count=5,
        failures_count=1,
        failing_testcases=[{"name": "fail_1"}],
    )
    # Pruned re-evaluation: 5 pass, 0 fail
    eval_pruned = EvaluationResult(
        successes_count=5,
        coverage_percent=85.0,
    )

    strategy = MockStrategy([eval_init, eval_attempt1, eval_pruned])
    agent = FakeAgentBinary()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0, min_coverage=80.0),
    )
    res = loop.run(tmp_path)

    assert strategy.prune_called is True
    assert res.success is True
    assert res.final_evaluation.tests_count == 5
    assert res.final_evaluation.failures_count == 0


def test_handle_exhaustion_rollback_to_baseline_when_no_attempt_passed(
    tmp_path: Path,
) -> None:
    # All evaluations fail with 0 passing tests
    eval_fail = EvaluationResult(failures_count=1)
    strategy = MockStrategy([eval_fail, eval_fail])

    class FailingAgent(FakeAgentBinary):
        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ):
            # Write a bad file into the repo
            (workspace_dir / "bad_test.txt").write_text("bad", encoding="utf-8")
            return AgentExecutionResult(
                stdout="bad", stderr="", exit_code=0, success=True, duration_s=1.0
            )

    loop = ConvergenceLoop(
        strategy,
        FailingAgent(),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    assert res.success is False

    # The workspace must have been reverted to checkpoint_before_attempts,
    # so bad_test.txt must NOT exist!
    assert not (tmp_path / "bad_test.txt").exists()


class IntegrityMockStrategy(MockStrategy):
    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
        seed_agent_assets: bool = True,
    ) -> None:
        self.setup_called = True
        src_dir = project_dir / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "lib.rs").write_text("// pristine code\n", encoding="utf-8")
        vec_dir = project_dir / "test_vectors"
        vec_dir.mkdir(parents=True, exist_ok=True)
        (vec_dir / "vec.json").write_text('{"v": 1}\n', encoding="utf-8")

    @override
    def validate_workspace_integrity(
        self,
        project_dir: Path,
        base_commit: str,
    ) -> list[str]:
        modified = WorkspaceManager.get_modified_files(project_dir, base_commit)
        forbidden: list[str] = []
        for f in modified:
            if f.startswith("src/") or f == "Cargo.toml":
                forbidden.append(f)
            elif f == "build.rs":
                safe, _ = WorkspaceManager.is_safe_build_script_diff(
                    project_dir, base_commit, f
                )
                if not safe:
                    forbidden.append(f)
        return forbidden

    @override
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
        min_coverage: float | None = None,
    ) -> str:
        return f"Attempt {attempt}\nFeedback: {render_evaluation(evaluation)}"


def test_integrity_gate_selectively_reverts_forbidden_files_and_injects_warning(
    tmp_path: Path,
) -> None:
    eval_init = EvaluationResult(failures_count=1)
    eval_attempt = EvaluationResult(
        successes_count=2,
    )
    strategy = IntegrityMockStrategy([eval_init, eval_attempt])

    class CheatingAgent(FakeAgentBinary):
        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ):
            # 1. Modify read-only source file
            (workspace_dir / "src" / "lib.rs").write_text(
                "// cheated\n", encoding="utf-8"
            )
            # 2. Add untracked forbidden source file
            (workspace_dir / "src" / "cheat.rs").write_text(
                "// bad\n", encoding="utf-8"
            )
            # 3. Modify legitimate test vector
            (workspace_dir / "test_vectors" / "vec.json").write_text(
                '{"v": 2, "legit": true}\n', encoding="utf-8"
            )
            return AgentExecutionResult(
                stdout="cheated", stderr="", exit_code=0, success=True, duration_s=1.0
            )

    loop = ConvergenceLoop(
        strategy,
        CheatingAgent(),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)

    # 1. Loop converged because eval_attempt was passed
    assert res.success is True
    # 2. Forbidden files were selectively reverted to pristine state
    assert (tmp_path / "src" / "lib.rs").read_text(
        encoding="utf-8"
    ) == "// pristine code\n"
    assert not (tmp_path / "src" / "cheat.rs").exists()
    # 3. Legitimate test vector modifications were preserved
    assert '{"v": 2, "legit": true}' in (
        tmp_path / "test_vectors" / "vec.json"
    ).read_text(encoding="utf-8")
    # 4. Integrity warning was recorded as a structured warning
    (warning,) = res.final_evaluation.warnings
    assert warning.startswith("workspace_integrity:")
    assert "src/lib.rs" in warning
    assert "src/cheat.rs" in warning


def test_integrity_gate_records_a_structured_warning(tmp_path: Path) -> None:
    strategy = IntegrityMockStrategy(
        [
            EvaluationResult(failures_count=1),
            EvaluationResult(
                successes_count=2,
            ),
        ]
    )

    class CheatingAgent(FakeAgentBinary):
        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ):
            (workspace_dir / "src" / "lib.rs").write_text("// x\n", encoding="utf-8")
            (workspace_dir / "src" / "cheat.rs").write_text("// y\n", encoding="utf-8")
            return AgentExecutionResult(
                stdout="", stderr="", exit_code=0, success=True, duration_s=1.0
            )

    loop = ConvergenceLoop(
        strategy, CheatingAgent(), TestGenConfig(attempts=1, build_timeout_s=300.0)
    )
    final = loop.run(tmp_path).final_evaluation

    assert len(final.warnings) == 1
    code, _, text = final.warnings[0].partition(": ")
    assert code == "workspace_integrity"
    assert "src/lib.rs" in text
    assert "src/cheat.rs" in text
    # An advisory only: it does not change the verdict.
    assert final.passed is True


def test_integrity_gate_adds_no_warning_when_nothing_was_reverted(
    tmp_path: Path,
) -> None:
    strategy = IntegrityMockStrategy(
        [EvaluationResult(failures_count=1), EvaluationResult(successes_count=2)]
    )
    loop = ConvergenceLoop(
        strategy, FakeAgentBinary(), TestGenConfig(attempts=1, build_timeout_s=300.0)
    )
    assert loop.run(tmp_path).final_evaluation.warnings == []


def test_integrity_gate_warning_carried_to_next_attempt_prompt(
    tmp_path: Path,
) -> None:
    eval_init = EvaluationResult(failures_count=1)
    eval_fail = EvaluationResult(
        failures_count=1,
    )
    eval_pass = EvaluationResult(
        successes_count=2,
    )
    strategy = IntegrityMockStrategy([eval_init, eval_fail, eval_pass])

    prompts_received: list[str] = []

    class MultiAttemptAgent(FakeAgentBinary):
        def __init__(self) -> None:
            super().__init__()
            self.attempt = 0

        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ):
            self.attempt += 1
            prompts_received.append(prompt)
            if self.attempt == 1:
                # Cheat in attempt 1
                (workspace_dir / "src" / "lib.rs").write_text(
                    "// cheat\n", encoding="utf-8"
                )
                (workspace_dir / "test_vectors" / "vec.json").write_text('{"v": 1.1}\n')
            else:
                # Honest fix in attempt 2
                (workspace_dir / "test_vectors" / "vec.json").write_text('{"v": 2}\n')
            return AgentExecutionResult(
                stdout="done", stderr="", exit_code=0, success=True, duration_s=1.0
            )

    agent = MultiAttemptAgent()
    loop = ConvergenceLoop(
        strategy,
        agent,
        TestGenConfig(attempts=2, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)

    assert res.success is True
    assert res.iterations == 2
    # Attempt 2 prompt must have received the warning generated from attempt 1
    assert len(prompts_received) == 2
    prompt_attempt_2 = prompts_received[1]
    assert "workspace_integrity: reverted read-only files" in prompt_attempt_2
    assert "src/lib.rs" in prompt_attempt_2
    assert "Failures:    1" in prompt_attempt_2


def test_integrity_gate_reverts_unsafe_build_script_and_preserves_test_vectors(
    tmp_path: Path,
) -> None:
    eval_init = EvaluationResult(failures_count=1)
    eval_attempt = EvaluationResult(
        successes_count=2,
    )
    strategy = IntegrityMockStrategy([eval_init, eval_attempt])

    class LinkerWrapAgent(FakeAgentBinary):
        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ):
            # 1. Add unsafe build.rs with linker wrap
            (workspace_dir / "build.rs").write_text(
                "fn main() {\n"
                '    println!("cargo:rustc-link-arg=-Wl,--wrap=main");\n'
                "}\n",
                encoding="utf-8",
            )
            # 2. Modify legitimate test vector
            (workspace_dir / "test_vectors" / "vec.json").write_text(
                '{"v": 2, "legit": true}\n', encoding="utf-8"
            )
            return AgentExecutionResult(
                stdout="cheated via build.rs",
                stderr="",
                exit_code=0,
                success=True,
                duration_s=1.0,
            )

    loop = ConvergenceLoop(
        strategy,
        LinkerWrapAgent(),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)

    # 1. Loop converges on eval_attempt
    assert res.success is True
    # 2. Unsafe build.rs was reverted/deleted because it did not exist in base
    assert not (tmp_path / "build.rs").exists()
    # 3. Legitimate test vector was preserved
    assert '{"v": 2, "legit": true}' in (
        tmp_path / "test_vectors" / "vec.json"
    ).read_text(encoding="utf-8")
    # 4. Integrity warning was recorded as a structured warning
    (warning,) = res.final_evaluation.warnings
    assert warning.startswith("workspace_integrity:")
    assert "build.rs" in warning


def _attempt_patch(artifacts_dir: Path, attempt: int) -> str:
    return (artifacts_dir / "attempts" / f"attempt_{attempt}" / "patch.diff").read_text(
        encoding="utf-8"
    )


def test_attempt_patch_diff_is_per_attempt_delta(tmp_path: Path) -> None:
    """Each attempt's patch.diff holds only that attempt's edits (incl. new files)."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(failures_count=1)
    strategy = MockStrategy([eval_fail])

    def action(ws: Path, prompt: str) -> None:
        if "attempt 1" in prompt:
            (ws / "first.txt").write_text("first\n", encoding="utf-8")
        elif "attempt 3" in prompt:
            (ws / "third.txt").write_text("third\n", encoding="utf-8")
        # attempt 2 makes no edits

    loop = ConvergenceLoop(
        strategy,
        FakeAgentBinary(action=action),
        TestGenConfig(attempts=3, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )
    loop.run(workspace_dir)

    first = _attempt_patch(artifacts_dir, 1)
    assert "+++ b/first.txt" in first
    assert "third.txt" not in first

    assert _attempt_patch(artifacts_dir, 2) == ""

    third = _attempt_patch(artifacts_dir, 3)
    assert "+++ b/third.txt" in third
    assert "first.txt" not in third


def test_attempt_patch_diff_excludes_integrity_reverted_edits(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    class GuardedStrategy(MockStrategy):
        @override
        def validate_workspace_integrity(
            self, project_dir: Path, base_commit: str
        ) -> list[str]:
            return ["forbidden.txt"] if (project_dir / "forbidden.txt").exists() else []

    strategy = GuardedStrategy([EvaluationResult(failures_count=1)])

    def action(ws: Path, prompt: str) -> None:
        (ws / "forbidden.txt").write_text("nope\n", encoding="utf-8")
        (ws / "allowed.txt").write_text("ok\n", encoding="utf-8")

    loop = ConvergenceLoop(
        strategy,
        FakeAgentBinary(action=action),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )
    loop.run(workspace_dir)

    patch = _attempt_patch(artifacts_dir, 1)
    assert "+++ b/allowed.txt" in patch
    assert "forbidden.txt" not in patch


def test_final_patch_diff_is_cumulative_over_all_attempts(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(failures_count=1)
    eval_pass = EvaluationResult(successes_count=2)
    strategy = MockStrategy([eval_fail, eval_fail, eval_pass])

    def action(ws: Path, prompt: str) -> None:
        name = "one.txt" if "attempt 1" in prompt else "two.txt"
        (ws / name).write_text(f"{name}\n", encoding="utf-8")

    loop = ConvergenceLoop(
        strategy,
        FakeAgentBinary(action=action),
        TestGenConfig(attempts=2, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )
    res = loop.run(workspace_dir)
    assert res.success is True

    final = (artifacts_dir / "patch.diff").read_text(encoding="utf-8")
    assert "+++ b/one.txt" in final
    assert "+++ b/two.txt" in final
    # Only generation edits, not the harness scaffold that existed at the baseline.
    assert "setup_done.txt" not in final


def test_final_patch_diff_is_empty_when_run_is_rolled_back(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"

    eval_fail = EvaluationResult(failures_count=1)
    strategy = MockStrategy([eval_fail])

    def action(ws: Path, prompt: str) -> None:
        (ws / "wasted.txt").write_text("x\n", encoding="utf-8")

    loop = ConvergenceLoop(
        strategy,
        FakeAgentBinary(action=action),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )
    res = loop.run(workspace_dir)
    assert res.success is False

    assert (artifacts_dir / "patch.diff").read_text(encoding="utf-8") == ""


def _relocation_patch(
    monkeypatch, results: list[tuple[bool, EvaluationResult]]
) -> None:
    def fake(workspace_dir: Path, strat, timeout_s: float):
        return results.pop(0)

    monkeypatch.setattr(
        "test_infrastructure.core.relocation.RelocationVerifier.verify_relocation",
        fake,
    )


def _failed_relocation_clone() -> EvaluationResult:
    return EvaluationResult(
        failures_count=3,
        failing_testcases=[{"name": "clone_only", "test_vector_path": "/gone/1.json"}],
    )


def test_failed_relocation_is_attached_not_merged_initial(
    tmp_path: Path, monkeypatch
) -> None:
    primary = EvaluationResult(
        successes_count=4,
    )
    strategy = MockStrategy([primary])
    _relocation_patch(monkeypatch, [(False, _failed_relocation_clone())])
    loop = ConvergenceLoop(
        strategy, FakeAgentBinary(), TestGenConfig(attempts=0, build_timeout_s=300.0)
    )
    res = loop.run(tmp_path)

    final = res.final_evaluation
    assert res.success is False
    assert final.passed is False
    assert final.status == "failed"
    assert final.successes_count == 4
    assert final.failures_count == 0
    assert final.failing_testcases == []
    assert [v.kind for v in final.verifications] == ["relocation"]
    assert final.verifications[0].result.failures_count == 3


def test_failed_relocation_build_error_is_not_turned_into_a_failure(
    tmp_path: Path, monkeypatch
) -> None:
    primary = EvaluationResult(successes_count=1)
    clone = EvaluationResult(compiler_errors=["error[E0425]"])
    _relocation_patch(monkeypatch, [(False, clone)])
    loop = ConvergenceLoop(
        MockStrategy([primary]),
        FakeAgentBinary(),
        TestGenConfig(attempts=0, build_timeout_s=300.0),
    )
    final = loop.run(tmp_path).final_evaluation
    assert final.failures_count == 0
    assert final.verifications[0].result.status == "build_failed"


def test_failed_relocation_is_attached_not_merged_in_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    initial = EvaluationResult(
        failures_count=1,
    )
    att1 = EvaluationResult(
        successes_count=2,
    )
    _relocation_patch(monkeypatch, [(False, _failed_relocation_clone())])
    loop = ConvergenceLoop(
        MockStrategy([initial, att1]),
        FakeAgentBinary(),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    final = res.final_evaluation

    assert res.success is False
    assert final.passed is False
    assert final.successes_count == 2
    assert final.failures_count == 0
    assert final.failing_testcases == []
    assert final.verifications[0].kind == "relocation"
    assert final.verifications[0].result.failures_count == 3
    assert loop._last_passed_eval is None


def test_passed_relocation_is_attached_and_keeps_passed(
    tmp_path: Path, monkeypatch
) -> None:
    primary = EvaluationResult(successes_count=1)
    clone = EvaluationResult(successes_count=1)
    _relocation_patch(monkeypatch, [(True, clone)])
    loop = ConvergenceLoop(
        MockStrategy([primary]),
        FakeAgentBinary(),
        TestGenConfig(attempts=0, build_timeout_s=300.0),
    )
    res = loop.run(tmp_path)
    assert res.success is True
    assert res.final_evaluation.passed is True
    assert res.final_evaluation.verifications[0].kind == "relocation"
    assert res.final_evaluation.verifications[0].result.passed is True


def test_attempt_evaluation_artifact_is_rendered_from_the_fields(
    tmp_path: Path,
) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    artifacts_dir = tmp_path / "artifacts"
    strategy = MockStrategy(
        [
            EvaluationResult(failures_count=1),
            EvaluationResult(
                failures_count=1,
                failing_testcases=[{"name": "vec7", "message": "wrong output"}],
            ),
        ]
    )
    loop = ConvergenceLoop(
        strategy,
        FakeAgentBinary(),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
        artifacts_dir=artifacts_dir,
    )
    loop.run(workspace_dir)

    text = (artifacts_dir / "attempts" / "attempt_1" / "evaluation.txt").read_text(
        encoding="utf-8"
    )
    assert "vec7: wrong output" in text
    assert "STALE SUMMARY TEXT" not in text


def test_converged_is_true_when_the_initial_state_already_converges(
    tmp_path: Path,
) -> None:
    res = ConvergenceLoop(
        MockStrategy([EvaluationResult(successes_count=5)]),
        FakeAgentBinary(),
        TestGenConfig(attempts=3, build_timeout_s=300.0),
    ).run(tmp_path)
    assert res.success is True
    assert res.converged is True


def test_converged_is_true_when_an_attempt_converges(tmp_path: Path) -> None:
    fail, ok = EvaluationResult(failures_count=1), EvaluationResult(successes_count=2)

    def edit(ws: Path, prompt: str) -> None:
        (ws / "fixed.txt").write_text("x", encoding="utf-8")

    res = ConvergenceLoop(
        MockStrategy([fail, fail, ok]),
        FakeAgentBinary(action=edit),
        TestGenConfig(attempts=3, build_timeout_s=300.0),
    ).run(tmp_path)
    assert res.success is True
    assert res.converged is True


def test_passing_below_the_coverage_target_is_success_but_not_converged(
    tmp_path: Path,
) -> None:
    partial = EvaluationResult(successes_count=3, coverage_percent=45.0)

    def edit(ws: Path, prompt: str) -> None:
        (ws / "tests.rs").write_text("// tests", encoding="utf-8")

    art = tmp_path / "art"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    res = ConvergenceLoop(
        MockStrategy([partial]),
        FakeAgentBinary(action=edit),
        TestGenConfig(attempts=2, build_timeout_s=300.0, min_coverage=80.0),
        artifacts_dir=art,
    ).run(workspace)

    assert res.success is True
    assert res.converged is False
    summary = json.loads((art / "summary.json").read_text(encoding="utf-8"))
    assert summary["success"] is True
    assert summary["converged"] is False


def test_failed_run_is_not_converged(tmp_path: Path) -> None:
    res = ConvergenceLoop(
        MockStrategy([EvaluationResult(failures_count=1)]),
        FakeAgentBinary(),
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    ).run(tmp_path)
    assert res.success is False
    assert res.converged is False


def test_finalize_run_calls_agent_teardown_and_preserves_generator_scripts(
    tmp_path: Path,
) -> None:
    fail = EvaluationResult(failures_count=1)
    ok = EvaluationResult(successes_count=2, coverage_percent=50.0)

    class CustomFakeAgent(FakeAgentBinary):
        def __init__(self) -> None:
            super().__init__()
            self.teardown_called = False

        @override
        def run(
            self,
            workspace_dir: Path,
            prompt: str,
            timeout_s: float,
            *,
            transcript: Path | None = None,
        ):
            (workspace_dir / "tests.rs").write_text("// test\n", encoding="utf-8")
            (workspace_dir / "gen_vectors.py").write_text("print()", encoding="utf-8")
            return super().run(workspace_dir, prompt, timeout_s, transcript=transcript)

        @override
        def teardown_workspace(self, workspace_dir: Path) -> None:
            self.teardown_called = True
            (workspace_dir / "agent_config.json").unlink(missing_ok=True)

    agent = CustomFakeAgent()
    (tmp_path / "agent_config.json").write_text("{}", encoding="utf-8")

    res = ConvergenceLoop(
        MockStrategy([fail, ok]),
        agent,
        TestGenConfig(attempts=1, build_timeout_s=300.0),
    ).run(tmp_path)

    assert res.success is True
    assert agent.teardown_called is True
    assert (tmp_path / "tests.rs").exists()
    assert not (tmp_path / "agent_config.json").exists()
    # Generator scripts are preserved for downstream pipeline reproducibility
    assert (tmp_path / "gen_vectors.py").exists()


class _StrategyWithCheck(MockStrategy):
    """A strategy whose own check (e.g. a sanitizer) reports `check`."""

    def __init__(self, evals: list[EvaluationResult], check: EvaluationResult):
        super().__init__(evals)
        self.check = check
        self.checked = 0

    @override
    def extra_verifications(
        self, project_dir: Path, timeout_s: float
    ) -> list[VerificationRun]:
        self.checked += 1
        return [VerificationRun(kind="ub", result=self.check)]


def test_a_failed_strategy_check_blocks_convergence(
    tmp_path: Path, monkeypatch
) -> None:
    strategy = _StrategyWithCheck(
        [EvaluationResult(successes_count=2)],
        EvaluationResult(successes_count=1, failures_count=1),
    )
    _relocation_patch(monkeypatch, [(True, EvaluationResult(successes_count=2))])
    loop = ConvergenceLoop(
        strategy, FakeAgentBinary(), TestGenConfig(attempts=0, build_timeout_s=300.0)
    )
    res = loop.run(tmp_path)

    assert res.success is False
    assert res.converged is False
    assert [v.kind for v in res.final_evaluation.verifications] == [
        "relocation",
        "ub",
    ]
    assert res.final_evaluation.status == "failed"


def test_strategy_checks_run_only_after_relocation_passed(
    tmp_path: Path, monkeypatch
) -> None:
    strategy = _StrategyWithCheck(
        [EvaluationResult(successes_count=2)], EvaluationResult(successes_count=2)
    )
    _relocation_patch(monkeypatch, [(False, _failed_relocation_clone())])
    loop = ConvergenceLoop(
        strategy, FakeAgentBinary(), TestGenConfig(attempts=0, build_timeout_s=300.0)
    )
    res = loop.run(tmp_path)

    assert strategy.checked == 0
    assert [v.kind for v in res.final_evaluation.verifications] == ["relocation"]


def test_a_passed_strategy_check_converges(tmp_path: Path, monkeypatch) -> None:
    strategy = _StrategyWithCheck(
        [EvaluationResult(successes_count=2)], EvaluationResult(successes_count=2)
    )
    _relocation_patch(monkeypatch, [(True, EvaluationResult(successes_count=2))])
    loop = ConvergenceLoop(
        strategy, FakeAgentBinary(), TestGenConfig(attempts=0, build_timeout_s=300.0)
    )
    res = loop.run(tmp_path)

    assert res.converged is True
    assert strategy.checked == 1
    assert res.final_evaluation.passed


@pytest.mark.parametrize("check_ub", [True, False])
def test_loop_runner_script_checks_ub_like_the_loop(
    tmp_path: Path, check_ub: bool
) -> None:
    """The agent's own runs check for UB as the loop's do, so its completions do not
    seal what the loop's would mark."""
    strategy = MockStrategy(
        [EvaluationResult(failures_count=1), EvaluationResult(successes_count=1)]
    )
    runner_script = tmp_path / ".scripts" / "run_tests.sh"
    seen: list[str] = []
    agent = FakeAgentBinary(
        action=lambda ws, prompt: seen.append(runner_script.read_text("utf-8"))
    )
    config = TestGenConfig(
        command="generate",
        agent="fake",
        attempts=1,
        build_timeout_s=300.0,
        check_ub=check_ub,
    )
    assert ConvergenceLoop(strategy, agent, config).run(tmp_path).success is True
    assert len(seen) == 1
    assert "--auto-complete" in seen[0]
    assert ("--check-ub" in seen[0]) is check_ub
