from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from test_infrastructure.cando2.strategy import Cando2Strategy
from test_infrastructure.core.agents import FakeAgentBinary
from test_infrastructure.core.coverage import CoverageItem, CoverageSummary
from test_infrastructure.core.loop import ConvergenceLoop
from test_infrastructure.core.manifest import write_manifest
from test_infrastructure.core.models import EvaluationResult, TestGenConfig

pytestmark = pytest.mark.slow


class SequentialEvaluator:
    """Manages an evaluation sequence for tests, sustaining terminal state."""

    def __init__(self, outcomes: Sequence[EvaluationResult], repeat_last: bool = True):
        self._outcomes = list(outcomes)
        self._repeat_last = repeat_last
        self.calls: list[tuple[Path, float, bool]] = []

    def __call__(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        self.calls.append((project_dir, timeout_s, collect_coverage))
        if not self._outcomes:
            raise RuntimeError("No evaluation outcomes configured.")
        if len(self._outcomes) == 1 and self._repeat_last:
            return self._outcomes[0]
        return self._outcomes.pop(0)

    @property
    def evaluated_paths(self) -> list[Path]:
        return [call[0] for call in self.calls]

    @property
    def call_count(self) -> int:
        return len(self.calls)


@pytest.fixture
def mock_relocation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disables workspace cloning by mocking verify_relocation as successful."""
    monkeypatch.setattr(
        "test_infrastructure.core.relocation.RelocationVerifier.verify_relocation",
        lambda ws, strat, timeout_s: (
            True,
            EvaluationResult(passed=True, tests_count=1, successes_count=1),
            None,
        ),
    )


def test_cando2_greenfield_library_convergence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_relocation: None
) -> None:
    # Setup raw library project without runner/ or test_vectors/
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(
        '#[no_mangle]\npub extern "C" fn add(a: i32, b: i32) -> i32 { a + b }\n',
        encoding="utf-8",
    )

    eval_init_fail = EvaluationResult(
        passed=False,
        tests_count=0,
        compiler_errors=["runner not configured"],
    )
    eval_pass = EvaluationResult(
        passed=True,
        tests_count=2,
        successes_count=2,
        coverage_percent=100.0,
    )

    evaluator = SequentialEvaluator([eval_init_fail, eval_pass])
    monkeypatch.setattr(Cando2Strategy, "evaluate", evaluator)

    # Simulated agent action: edits runner/src/main.rs and adds a test vector
    def agent_fix_action(ws: Path, prompt: str) -> None:
        runner_main = ws / "runner" / "src" / "main.rs"
        assert runner_main.exists()
        runner_main.write_text(
            "use cando2::*;\nharness! { state: { a: i32, b: i32, ret: i32 }, "
            'signature: unsafe extern "C" fn(i32, i32) -> i32, '
            "fn run(&mut self) { "
            "self.ret = unsafe { (*SYMBOL)(self.a, self.b) }; } }\n",
            encoding="utf-8",
        )
        (ws / "test_vectors" / "2.json").write_text(
            '{"lib_state_in": {"a": 2, "b": 3}, "lib_state_out": {"ret": 5}}',
            encoding="utf-8",
        )

    agent = FakeAgentBinary(action=agent_fix_action)
    strategy = Cando2Strategy()
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()

    config = TestGenConfig(
        strategy="cando2",
        agent="fake",
        attempts=2,
        timeout_s=60.0,
    )

    loop = ConvergenceLoop(strategy=strategy, agent=agent, config=config)
    res = loop.run(workspace_dir=tmp_path, artifacts_dir=artifacts_dir)

    assert res.success is True
    assert res.iterations == 1
    assert (tmp_path / "runner" / "src" / "main.rs").exists()
    assert (tmp_path / "test_vectors" / "2.json").exists()
    assert (artifacts_dir / "summary.json").exists()


def test_cando2_greenfield_binary_convergence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_relocation: None
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text(
        'fn main() { println!("Hello"); }\n',
        encoding="utf-8",
    )

    eval_init_fail = EvaluationResult(
        passed=False,
        tests_count=1,
        failures_count=1,
        execution_error="stdout mismatch",
    )
    eval_pass = EvaluationResult(
        passed=True,
        tests_count=2,
        successes_count=2,
        coverage_percent=95.0,
    )

    evaluator = SequentialEvaluator([eval_init_fail, eval_pass])
    monkeypatch.setattr(Cando2Strategy, "evaluate", evaluator)

    def agent_fix_action(ws: Path, prompt: str) -> None:
        (ws / "test_vectors" / "1.json").write_text(
            '{"argv": [], "stdout": {"pattern": "Hello\\n"}, "rc": 0}',
            encoding="utf-8",
        )

    agent = FakeAgentBinary(action=agent_fix_action)
    strategy = Cando2Strategy()
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()

    config = TestGenConfig(
        strategy="cando2",
        agent="fake",
        attempts=2,
        timeout_s=60.0,
    )

    loop = ConvergenceLoop(strategy=strategy, agent=agent, config=config)
    res = loop.run(workspace_dir=tmp_path, artifacts_dir=artifacts_dir)

    assert res.success is True
    assert res.iterations == 1
    assert (tmp_path / "test_vectors" / "1.json").exists()


def test_cando2_rollback_on_failed_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_relocation: None
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(
        "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
        encoding="utf-8",
    )

    eval_fail_init = EvaluationResult(passed=False, tests_count=0)
    eval_fail_att1 = EvaluationResult(
        passed=False,
        tests_count=1,
        compiler_errors=["syntax error in runner"],
    )
    eval_pass_att2 = EvaluationResult(
        passed=True,
        tests_count=2,
        successes_count=2,
        coverage_percent=90.0,
    )

    evaluator = SequentialEvaluator([eval_fail_init, eval_fail_att1, eval_pass_att2])
    monkeypatch.setattr(Cando2Strategy, "evaluate", evaluator)

    attempt_counter = 0

    def agent_action(ws: Path, prompt: str) -> None:
        nonlocal attempt_counter
        attempt_counter += 1
        if attempt_counter == 1:
            # Create bad file that should be rolled back
            (ws / "bad_file.rs").write_text("invalid syntax", encoding="utf-8")
        else:
            # Good fix
            (ws / "fixed.txt").write_text("working", encoding="utf-8")

    agent = FakeAgentBinary(action=agent_action)
    strategy = Cando2Strategy()

    config = TestGenConfig(strategy="cando2", agent="fake", attempts=2)
    loop = ConvergenceLoop(
        strategy=strategy,
        agent=agent,
        config=config,
        revert_on_failure=True,
    )
    res = loop.run(workspace_dir=tmp_path)

    assert res.success is True
    assert res.iterations == 2
    # bad_file.rs was rolled back after attempt 1
    assert not (tmp_path / "bad_file.rs").exists()
    assert (tmp_path / "fixed.txt").exists()


def test_cando2_min_coverage_threshold_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_relocation: None
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    cov_low = CoverageSummary(lines=CoverageItem(count=10, covered=5, percent=50.0))
    cov_high = CoverageSummary(lines=CoverageItem(count=10, covered=9, percent=90.0))

    # initial (50% cov) -> attempt 1 (90% cov)
    eval_init = EvaluationResult(
        passed=True,
        tests_count=1,
        successes_count=1,
        coverage_percent=50.0,
        coverage_summary=cov_low.model_dump(),
    )
    eval_att1 = EvaluationResult(
        passed=True,
        tests_count=3,
        successes_count=3,
        coverage_percent=90.0,
        coverage_summary=cov_high.model_dump(),
    )

    evaluator = SequentialEvaluator([eval_init, eval_att1])
    monkeypatch.setattr(Cando2Strategy, "evaluate", evaluator)

    def agent_add_vectors(ws: Path, prompt: str) -> None:
        (ws / "test_vectors" / "2.json").write_text(
            '{"lib_state_in": {"x": 1}}', encoding="utf-8"
        )
        (ws / "test_vectors" / "3.json").write_text(
            '{"lib_state_in": {"x": 2}}', encoding="utf-8"
        )

    agent = FakeAgentBinary(action=agent_add_vectors)
    strategy = Cando2Strategy()

    config = TestGenConfig(
        strategy="cando2",
        agent="fake",
        attempts=2,
        min_coverage=80.0,
        collect_coverage=True,
    )
    loop = ConvergenceLoop(strategy=strategy, agent=agent, config=config)
    res = loop.run(workspace_dir=tmp_path)

    assert res.success is True
    assert res.iterations == 1
    assert res.final_evaluation.coverage_percent == 90.0


def test_cando2_loop_convergence_with_draft_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_relocation: None
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "demo_bin"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}", encoding="utf-8")
    write_manifest(tmp_path, strategy="cando2", target_kind="bin")

    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()

    def agent_draft_action(ws: Path, prompt: str) -> None:
        v_dir = ws / "test_vectors"
        v_dir.mkdir(exist_ok=True)
        (v_dir / "draft.json").write_text(
            json.dumps({"argv": ["--test"], "stdin": ""}),
            encoding="utf-8",
        )

    agent = FakeAgentBinary(action=agent_draft_action)

    def mock_complete(proj: Path, timeout_s: float) -> tuple[bool, str]:
        v_path = proj / "test_vectors" / "draft.json"
        if v_path.exists():
            d = json.loads(v_path.read_text(encoding="utf-8"))
            d["rc"] = 0
            d["stdout"] = "test output\n"
            d["stderr"] = ""
            v_path.write_text(json.dumps(d), encoding="utf-8")
        return True, "completed"

    def mock_eval(
        proj: Path, timeout_s: float, collect_coverage: bool = False
    ) -> EvaluationResult:
        v_path = proj / "test_vectors" / "draft.json"
        if v_path.exists():
            d = json.loads(v_path.read_text(encoding="utf-8"))
            if "rc" in d:
                return EvaluationResult(passed=True, tests_count=1, successes_count=1)
        return EvaluationResult(passed=False, tests_count=1, failures_count=1)

    monkeypatch.setattr(
        Cando2Strategy,
        "complete_test_vectors",
        lambda self, p, timeout_s: mock_complete(p, timeout_s),
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, p, timeout_s, collect_coverage=False: mock_eval(p, timeout_s),
    )

    strategy = Cando2Strategy()
    loop = ConvergenceLoop(
        strategy=strategy,
        agent=agent,
        config=TestGenConfig(
            strategy="cando2", attempts=1, timeout_s=30.0, complete_vectors=True
        ),
    )

    res = loop.run(tmp_path)
    assert res.success is True
    assert res.iterations == 1

    delivered_v = tmp_path / "test_vectors" / "draft.json"
    assert delivered_v.exists()
    final_data = json.loads(delivered_v.read_text(encoding="utf-8"))
    assert final_data["rc"] == 0
    assert final_data["stdout"] == "test output\n"
    assert "_auto_complete" not in final_data


def test_cando2_loop_verifies_relocation_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    eval_init = EvaluationResult(passed=False, tests_count=0)
    eval_pass = EvaluationResult(passed=True, tests_count=2, successes_count=2)

    evaluator = SequentialEvaluator([eval_init, eval_pass])
    monkeypatch.setattr(Cando2Strategy, "evaluate", evaluator)

    def agent_add_vectors(ws: Path, prompt: str) -> None:
        v_dir = ws / "test_vectors"
        v_dir.mkdir(exist_ok=True)
        (v_dir / "1.json").write_text(
            '{"lib_state_in": {"x": 1}, "lib_state_out": {"y": 2}}',
            encoding="utf-8",
        )

    agent = FakeAgentBinary(action=agent_add_vectors)
    strategy = Cando2Strategy()
    config = TestGenConfig(strategy="cando2", agent="fake", attempts=2)

    loop = ConvergenceLoop(strategy=strategy, agent=agent, config=config)
    res = loop.run(workspace_dir=tmp_path)

    assert res.success is True
    assert res.iterations == 1

    # Verify that evaluate was invoked on both the original workspace
    # and a temporary relocation clone
    evaluated_paths = evaluator.evaluated_paths
    assert tmp_path in evaluated_paths
    assert any(".verify_relocation" in p.name for p in evaluated_paths)


def test_cando2_loop_rejects_non_relocatable_attempt_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    eval_init = EvaluationResult(passed=False, tests_count=0)

    # Path-sensitive evaluation: passes in workspace, but fails in relocation clone
    def path_sensitive_evaluate(
        project_dir: Path, timeout_s: float, collect_coverage: bool = False
    ) -> EvaluationResult:
        if project_dir == tmp_path:
            return EvaluationResult(passed=True, tests_count=2, successes_count=2)
        # Evaluated in real .verify_relocation clone directory
        return EvaluationResult(
            passed=False,
            tests_count=2,
            failures_count=1,
            summary="Relocation failure: hardcoded absolute path missing in clone",
            failing_testcases=[
                {"name": "1.json", "diff": f"- File not found: {tmp_path}/data.txt"}
            ],
        )

    eval_calls = [eval_init]

    def mock_evaluate(self, p: Path, timeout_s: float, collect_coverage: bool = False):
        if eval_calls:
            return eval_calls.pop(0)
        return path_sensitive_evaluate(p, timeout_s, collect_coverage)

    monkeypatch.setattr(Cando2Strategy, "evaluate", mock_evaluate)

    def agent_add_vectors(ws: Path, prompt: str) -> None:
        v_dir = ws / "test_vectors"
        v_dir.mkdir(exist_ok=True)
        (v_dir / "1.json").write_text(
            '{"lib_state_in": {"x": 1}, "lib_state_out": {"y": 2}}',
            encoding="utf-8",
        )

    agent = FakeAgentBinary(action=agent_add_vectors)
    strategy = Cando2Strategy()
    config = TestGenConfig(strategy="cando2", agent="fake", attempts=1)

    loop = ConvergenceLoop(strategy=strategy, agent=agent, config=config)
    res = loop.run(workspace_dir=tmp_path)

    # Must NOT succeed because the test suite failed relocation verification
    assert res.success is False
    assert res.iterations == 1
    assert res.final_evaluation.passed is False
    assert "Relocation Verification FAILED" in res.final_evaluation.summary
