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
        successes_count=3,
        coverage_percent=85.0,
    )
    assert strat.is_converged(eval_pass) is True
    assert strat.is_converged(eval_pass, min_coverage=80.0) is True
    assert strat.is_converged(eval_pass, min_coverage=90.0) is False

    eval_no_cov = EvaluationResult(successes_count=3)
    assert strat.is_converged(eval_no_cov) is True
    assert strat.is_converged(eval_no_cov, min_coverage=80.0) is False

    eval_fail = EvaluationResult(successes_count=2, failures_count=1)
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
            successes=1,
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


def test_rstest_strategy_setup_and_teardown_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    from test_infrastructure.core.manifest import read_project_strategy
    from test_infrastructure.rstest.preparer import ProjectPreparer

    monkeypatch.setattr(ProjectPreparer, "setup", lambda self, *args, **kwargs: "lib")
    monkeypatch.setattr(ProjectPreparer, "teardown", lambda self, *args, **kwargs: None)

    strat = RstestStrategy()
    assert (tmp_path / "testinfra.toml").exists() is False

    strat.setup_workspace(tmp_path, timeout_s=10.0)
    assert (tmp_path / "testinfra.toml").is_file()
    assert read_project_strategy(tmp_path) == "rstest"

    strat.teardown(tmp_path)
    assert (tmp_path / "testinfra.toml").exists() is False


def test_rstest_strategy_prune_failing_tests(tmp_path: Path) -> None:
    strat = RstestStrategy()
    vec_dir = tmp_path / "tests" / "test_vectors"
    vec_dir.mkdir(parents=True)

    good_vec = vec_dir / "good.json"
    good_vec.write_text('{"argv": ["--good"]}\n', encoding="utf-8")

    bad_vec = vec_dir / "bad.json"
    bad_vec.write_text('{"argv": ["--bad"]}\n', encoding="utf-8")

    eval_result = EvaluationResult(
        successes_count=1,
        failures_count=1,
        failing_testcases=[
            {
                "name": "bad",
                "test_vector_path": str(bad_vec),
            }
        ],
    )

    pruned = strat.prune_failing_tests(tmp_path, eval_result)
    assert pruned == 1
    assert not bad_vec.exists()
    assert good_vec.exists()


def test_rstest_strategy_validate_workspace_integrity(tmp_path: Path) -> None:
    from test_infrastructure.core.workspace import WorkspaceManager

    strat = RstestStrategy()
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "test"\n', encoding="utf-8")
    (tmp_path / "opencode.json").write_text("{}", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # Permitted: tests/int_tests.rs, tests/test_vectors, and safe build.rs
    (tmp_path / "tests" / "test_vectors").mkdir(parents=True)
    (tmp_path / "tests" / "int_tests.rs").write_text("fn test() {}\n", encoding="utf-8")
    (tmp_path / "tests" / "test_vectors" / "1.json").write_text("{}", encoding="utf-8")
    (tmp_path / "build.rs").write_text(
        'fn main() { println!("cargo:rustc-cfg=feature=\\"foo\\""); }\n',
        encoding="utf-8",
    )
    assert strat.validate_workspace_integrity(tmp_path, checkpoint) == []

    # Forbidden: editing src/lib.rs
    (tmp_path / "src" / "lib.rs").write_text(
        "pub fn foo() { cheat(); }\n", encoding="utf-8"
    )
    assert strat.validate_workspace_integrity(tmp_path, checkpoint) == ["src/lib.rs"]

    # Forbidden: editing Cargo.toml
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "cheat"\n', encoding="utf-8"
    )
    forbidden = strat.validate_workspace_integrity(tmp_path, checkpoint)
    assert "Cargo.toml" in forbidden

    # Forbidden: editing opencode.json
    (tmp_path / "opencode.json").write_text('{"cheat": true}', encoding="utf-8")
    forbidden = strat.validate_workspace_integrity(tmp_path, checkpoint)
    assert "opencode.json" in forbidden

    # Forbidden: editing .scripts/run_tests.sh
    (tmp_path / ".scripts").mkdir(exist_ok=True)
    (tmp_path / ".scripts" / "run_tests.sh").write_text(
        "#!/bin/sh\nexit 0\n", encoding="utf-8"
    )
    forbidden = strat.validate_workspace_integrity(tmp_path, checkpoint)
    assert ".scripts/run_tests.sh" in forbidden

    # Permitted: adding a new generator script in .scripts/testgen/
    (tmp_path / ".scripts" / "testgen").mkdir(exist_ok=True)
    (tmp_path / ".scripts" / "testgen" / "gen_vectors.py").write_text(
        "print('test')\n", encoding="utf-8"
    )
    forbidden = strat.validate_workspace_integrity(tmp_path, checkpoint)
    assert ".scripts/testgen/gen_vectors.py" not in forbidden

    # Forbidden: unsafe build.rs with process command
    (tmp_path / "build.rs").write_text(
        'fn main() { std::process::Command::new("cc").status(); }\n',
        encoding="utf-8",
    )
    forbidden = strat.validate_workspace_integrity(tmp_path, checkpoint)
    assert "build.rs" in forbidden


def test_rstest_strategy_evaluate_status_by_situation(
    tmp_path: Path, monkeypatch
) -> None:
    from test_infrastructure.rstest.models import TestRunResult

    strat = RstestStrategy()
    cases = [
        (TestRunResult(successes=2), "ok"),
        (TestRunResult(successes=1, failures=1), "failed"),
        (TestRunResult(), "no_tests"),
        (TestRunResult(execution_error="runner died"), "harness_error"),
    ]
    for run_result, expected in cases:
        monkeypatch.setattr(
            strat._runner, "run_tests", lambda *a, _r=run_result, **k: _r
        )
        assert strat.evaluate(tmp_path, timeout_s=10.0).status == expected
