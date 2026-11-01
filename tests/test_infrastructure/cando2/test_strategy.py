from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from test_infrastructure.cando2.models import Cando2RunResult, Cando2TestCaseFailure
from test_infrastructure.cando2.strategy import (
    Cando2Strategy,
    is_meaningful_test_vector,
)
from test_infrastructure.core.models import EvaluationResult


def test_cando2_strategy_metadata_and_convergence() -> None:
    strategy = Cando2Strategy()
    assert strategy.name == "cando2"

    eval_pass = EvaluationResult(
        successes_count=5,
    )
    assert strategy.is_converged(eval_pass) is True

    eval_no_tests = EvaluationResult()
    assert strategy.is_converged(eval_no_tests) is False

    eval_fail = EvaluationResult(
        successes_count=4,
        failures_count=1,
    )
    assert strategy.is_converged(eval_fail) is False


def test_cando2_strategy_evaluate(tmp_path: Path, monkeypatch) -> None:
    strategy = Cando2Strategy()

    mock_run_result = Cando2RunResult(
        successes=2,
        failures=1,
        incorrect_testcases=[
            Cando2TestCaseFailure(
                name="test_2",
                outcome="VectorComparisonFailed",
                message="mismatch",
                diff="expected 1 got 2",
            )
        ],
    )

    monkeypatch.setattr(
        strategy._runner, "run_tests", lambda *args, **kwargs: mock_run_result
    )

    eval_res = strategy.evaluate(tmp_path, timeout_s=10.0)
    assert eval_res.passed is False
    assert eval_res.tests_count == 3
    assert eval_res.successes_count == 2
    assert eval_res.failures_count == 1
    assert len(eval_res.failing_testcases) == 1
    assert eval_res.failing_testcases[0]["name"] == "test_2"
    assert eval_res.failing_testcases[0]["diff"] == "expected 1 got 2"


def test_cando2_strategy_build_prompt(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "pkg"\nversion = "0.1.0"\n\n[lib]\nname = "pkg"\n',
        encoding="utf-8",
    )
    strategy = Cando2Strategy()
    eval_res = EvaluationResult(failures_count=1)
    prompt = strategy.build_prompt(tmp_path, eval_res, attempt=1)
    assert "Task: Author and Validate Rust Tests via cando2" in prompt


def test_cando2_strategy_coverage_and_convergence(tmp_path: Path, monkeypatch) -> None:
    strategy = Cando2Strategy()

    mock_run_result = Cando2RunResult(
        successes=2,
        coverage_percent=85.5,
        coverage_summary={"lines": {"percent": 85.5}},
    )
    monkeypatch.setattr(
        strategy._runner, "run_tests", lambda *args, **kwargs: mock_run_result
    )

    eval_res = strategy.evaluate(tmp_path, timeout_s=10.0, collect_coverage=True)
    assert eval_res.passed is True
    assert eval_res.coverage_percent == 85.5
    assert eval_res.coverage_summary == {"lines": {"percent": 85.5}}

    assert strategy.is_converged(eval_res, min_coverage=80.0) is True
    assert strategy.is_converged(eval_res, min_coverage=90.0) is False
    assert strategy.is_converged(eval_res, min_coverage=None) is True

    # No coverage collected when threshold specified
    eval_no_cov = EvaluationResult(successes_count=2, coverage_percent=None)
    assert strategy.is_converged(eval_no_cov, min_coverage=80.0) is False


def test_cando2_strategy_setup_and_teardown_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    from test_infrastructure.cando2.preparer import Cando2Preparer
    from test_infrastructure.core.manifest import read_manifest, read_project_strategy

    monkeypatch.setattr(Cando2Preparer, "setup", lambda self, *args, **kwargs: None)
    monkeypatch.setattr(Cando2Preparer, "teardown", lambda self, *args, **kwargs: None)

    strategy = Cando2Strategy()
    assert (tmp_path / "testinfra.toml").exists() is False

    strategy.setup_workspace(tmp_path, timeout_s=10.0, target_kind="lib")
    assert (tmp_path / "testinfra.toml").is_file()
    assert read_project_strategy(tmp_path) == "cando2"
    manifest = read_manifest(tmp_path)
    assert manifest is not None
    assert manifest.target_kind == "lib"

    strategy.teardown(tmp_path)
    assert (tmp_path / "testinfra.toml").exists() is False


def test_cando2_strategy_forwards_seed_agent_assets(
    tmp_path: Path, monkeypatch
) -> None:
    from test_infrastructure.cando2.preparer import Cando2Preparer

    captured: dict[str, Any] = {}

    def fake_setup(self, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(Cando2Preparer, "setup", fake_setup)

    Cando2Strategy().setup_workspace(
        tmp_path, timeout_s=10.0, target_kind="lib", seed_agent_assets=False
    )

    assert captured["seed_agent_assets"] is False


def test_run_without_vectors_is_harness_error_and_writes_none(
    tmp_path: Path,
) -> None:
    from test_infrastructure.core.executor import execute_run
    from test_infrastructure.core.models import TestGenConfig

    project_dir = tmp_path / "bare_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "bare_lib"\nversion = "0.1.0"\n\n[lib]\nname = "bare_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    cfg = TestGenConfig(command="run", strategy="cando2", target_kind="lib")

    result, converged = execute_run(cfg, project_dir, strategy=Cando2Strategy())

    assert converged is False
    assert result.status == "harness_error"
    assert "test_vectors directory not found" in result.execution_error
    assert list(project_dir.rglob("test_vectors/*.json")) == []


def test_cando2_strategy_passes_vector_timeout(tmp_path: Path, monkeypatch) -> None:
    strategy = Cando2Strategy(vector_timeout_s=42.0)
    captured_kwargs: dict[str, Any] = {}

    def mock_run_tests(project_dir, **kwargs):
        captured_kwargs.update(kwargs)
        return Cando2RunResult(successes=1)

    monkeypatch.setattr(strategy._runner, "run_tests", mock_run_tests)
    strategy.evaluate(tmp_path, timeout_s=300.0)

    assert captured_kwargs.get("vector_timeout_s") == 42.0
    assert captured_kwargs.get("timeout_s") == 300.0


def test_is_meaningful_test_vector() -> None:
    from test_infrastructure.cando2.strategy import is_meaningful_test_vector

    assert is_meaningful_test_vector({}) is False
    assert is_meaningful_test_vector({"lib_state_in": {}, "lib_state_out": {}}) is False
    assert (
        is_meaningful_test_vector(
            {"lib_state_in": {}, "lib_state_out": {}, "comment": "dummy"}
        )
        is False
    )
    assert (
        is_meaningful_test_vector({"lib_state_in": {"x": 10}, "lib_state_out": {}})
        is True
    )
    assert (
        is_meaningful_test_vector({"lib_state_in": {}, "lib_state_out": {"returns": 0}})
        is True
    )
    assert (
        is_meaningful_test_vector(
            {
                "argv": [],
                "stdin": "",
                "rc": 0,
                "stdout": {"pattern": "TODO_EXPECTED_OUTPUT"},
            }
        )
        is False
    )
    assert (
        is_meaningful_test_vector({"argv": ["-v"], "stdout": {"pattern": "1.0"}})
        is True
    )
    assert is_meaningful_test_vector({"stdout": {"pattern": "hello"}}) is True
    assert (
        is_meaningful_test_vector(
            {
                "argv": ["demo"],
                "stdin": "",
                "rc": 0,
                "lib_state_in": None,
                "lib_state_out": None,
            }
        )
        is True
    )


def test_cando2_strategy_is_converged_vector_quality_gate(tmp_path: Path) -> None:
    vec_dir = tmp_path / "test_vectors"
    vec_dir.mkdir()
    (vec_dir / "1.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )

    strategy = Cando2Strategy()
    eval_pass = EvaluationResult(successes_count=1)

    # Rejects placeholder vector
    assert strategy.is_converged(eval_pass, project_dir=tmp_path) is False

    # Accepts once meaningful vector is added
    (vec_dir / "1.json").write_text(
        '{"lib_state_in": {"size": 4}, "lib_state_out": {"returns": 4}}',
        encoding="utf-8",
    )
    assert strategy.is_converged(eval_pass, project_dir=tmp_path) is True


def test_cando2_strategy_evaluate_quality_warning(tmp_path: Path, monkeypatch) -> None:
    vec_dir = tmp_path / "test_vectors"
    vec_dir.mkdir()
    (vec_dir / "1.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )

    strategy = Cando2Strategy()
    mock_run_result = Cando2RunResult(successes=1)
    monkeypatch.setattr(
        strategy._runner, "run_tests", lambda *args, **kwargs: mock_run_result
    )

    eval_res = strategy.evaluate(tmp_path, timeout_s=10.0)
    assert strategy.is_converged(eval_res) is False
    assert eval_res.warnings == [
        (
            "test_vector_quality_gate: all test vectors are empty or unmodified "
            "placeholders"
        )
    ]
    # Structured signal does not change pass/fail on its own.
    assert eval_res.passed is True


def test_cando2_strategy_evaluate_meaningful_vectors_no_warning(
    tmp_path: Path, monkeypatch
) -> None:
    vec_dir = tmp_path / "test_vectors"
    vec_dir.mkdir()
    (vec_dir / "1.json").write_text(
        '{"lib_state_in": {"size": 4}, "lib_state_out": {"returns": 4}}',
        encoding="utf-8",
    )

    strategy = Cando2Strategy()
    mock_run_result = Cando2RunResult(successes=1)
    monkeypatch.setattr(
        strategy._runner, "run_tests", lambda *args, **kwargs: mock_run_result
    )

    eval_res = strategy.evaluate(tmp_path, timeout_s=10.0)
    assert eval_res.warnings == []


def test_cando2_strategy_complete_test_vectors(tmp_path: Path, monkeypatch) -> None:
    strategy = Cando2Strategy()
    calls: list[dict[str, Any]] = []

    def mock_run_tests(project_dir, **kwargs):
        calls.append({"project_dir": project_dir, **kwargs})
        return Cando2RunResult(successes=2)

    monkeypatch.setattr(strategy._runner, "run_tests", mock_run_tests)

    ok, message = strategy.complete_test_vectors(tmp_path, timeout_s=30.0)
    assert ok is True
    assert message == ""
    assert len(calls) == 1
    assert calls[0]["complete_vectors"] is True
    assert calls[0]["project_dir"] == tmp_path
    assert calls[0]["timeout_s"] == 30.0


def test_cando2_strategy_complete_test_vectors_reports_the_cause(
    tmp_path: Path, monkeypatch
) -> None:
    strategy = Cando2Strategy()
    results = iter(
        [
            Cando2RunResult(execution_error="runner crashed"),
            Cando2RunResult(compiler_errors=["e1", "e2"]),
            Cando2RunResult(successes=1, failures=2, errors=1),
        ]
    )
    monkeypatch.setattr(
        strategy._runner, "run_tests", lambda project_dir, **kw: next(results)
    )

    ok, message = strategy.complete_test_vectors(tmp_path, timeout_s=30.0)
    assert (ok, message) == (False, "runner crashed")
    ok, message = strategy.complete_test_vectors(tmp_path, timeout_s=30.0)
    assert (ok, message) == (False, "2 compiler error(s)")
    ok, message = strategy.complete_test_vectors(tmp_path, timeout_s=30.0)
    assert (ok, message) == (False, "2 failure(s), 1 error(s)")


def test_is_meaningful_test_vector_drafts() -> None:
    # 1. Draft vectors with inputs only are meaningful
    assert is_meaningful_test_vector({"argv": ["-v"]}) is True
    assert is_meaningful_test_vector({"stdin": "test input"}) is True
    assert is_meaningful_test_vector({"lib_state_in": {"x": 42}}) is True

    # 2. Vector with _auto_complete directive but valid input is meaningful
    assert (
        is_meaningful_test_vector({"_auto_complete": True, "argv": ["--run"]}) is True
    )

    # 3. Empty placeholders or metadata-only vectors are NOT meaningful
    assert is_meaningful_test_vector({}) is False
    assert is_meaningful_test_vector({"argv": [], "stdin": ""}) is False
    assert is_meaningful_test_vector({"lib_state_in": {}, "lib_state_out": {}}) is False
    assert is_meaningful_test_vector({"_auto_complete": True}) is False
    assert is_meaningful_test_vector({"stdout": {"pattern": "TODO_OUTPUT"}}) is False


def test_cando2_strategy_complete_test_vectors_populates_outputs(
    tmp_path: Path, monkeypatch
) -> None:
    project_dir = tmp_path / "bin_proj"
    project_dir.mkdir()
    vectors_dir = project_dir / "test_vectors"
    vectors_dir.mkdir()

    vector_path = vectors_dir / "2.json"
    vector_path.write_text(
        json.dumps(
            {
                "_auto_complete": True,
                "argv": ["--count", "42"],
                "stdin": "",
            }
        ),
        encoding="utf-8",
    )

    strategy = Cando2Strategy()

    def mock_run_tests(proj, **kwargs):
        data = json.loads(vector_path.read_text(encoding="utf-8"))
        data.pop("_auto_complete", None)
        data["rc"] = 0
        data["stdout"] = "Count is 42\n"
        data["stderr"] = ""
        vector_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return Cando2RunResult(successes=1)

    monkeypatch.setattr(strategy._runner, "run_tests", mock_run_tests)

    ok, msg = strategy.complete_test_vectors(project_dir, timeout_s=30.0)
    assert ok is True

    completed_data = json.loads(vector_path.read_text(encoding="utf-8"))
    assert "_auto_complete" not in completed_data
    assert completed_data["rc"] == 0
    assert completed_data["stdout"] == "Count is 42\n"


def test_cando2_strategy_finalize_workspace(tmp_path: Path) -> None:
    strategy = Cando2Strategy()
    scripts_dir = tmp_path / ".scripts"
    scripts_dir.mkdir(parents=True)
    runner_script = scripts_dir / "run_tests.sh"
    runner_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    guide_file = scripts_dir / "TESTING_PATTERNS.md"
    guide_file.write_text("# Testing Patterns\n", encoding="utf-8")

    strategy.finalize_workspace(tmp_path)

    # TESTING_PATTERNS.md must be removed
    assert not guide_file.exists()
    # run_tests.sh and .scripts/ directory must be preserved
    assert runner_script.exists()
    assert scripts_dir.is_dir()


def test_cando2_strategy_prune_failing_tests(tmp_path: Path) -> None:
    strategy = Cando2Strategy()
    vec_dir = tmp_path / "test_vectors"
    vec_dir.mkdir(parents=True)

    good_flat = vec_dir / "good_flat.json"
    good_flat.write_text('{"argv": ["--good"]}\n', encoding="utf-8")

    bad_flat = vec_dir / "bad_flat.json"
    bad_flat.write_text('{"argv": ["--bad"]}\n', encoding="utf-8")

    good_dir = vec_dir / "good_scenario"
    good_dir.mkdir()
    (good_dir / "cando_vector.json").write_text(
        '{"argv": ["good"]}\n', encoding="utf-8"
    )

    bad_dir = vec_dir / "bad_scenario"
    bad_dir.mkdir()
    bad_dir_vec = bad_dir / "cando_vector.json"
    bad_dir_vec.write_text('{"argv": ["bad"]}\n', encoding="utf-8")
    (bad_dir / "setup").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")

    eval_result = EvaluationResult(
        successes_count=2,
        failures_count=2,
        failing_testcases=[
            {
                "name": "bad_flat",
                "test_vector_path": str(bad_flat),
            },
            {
                "name": "bad_scenario/cando_vector",
                "test_vector_path": str(bad_dir_vec),
            },
        ],
    )

    pruned = strategy.prune_failing_tests(tmp_path, eval_result)
    assert pruned == 2

    # Failing vectors should be pruned
    assert not bad_flat.exists()
    assert not bad_dir.exists()

    # Good vectors must be preserved
    assert good_flat.exists()
    assert good_dir.exists()
    assert (good_dir / "cando_vector.json").exists()


def test_cando2_strategy_validate_workspace_integrity(tmp_path: Path) -> None:
    from test_infrastructure.core.workspace import WorkspaceManager

    strategy = Cando2Strategy()
    WorkspaceManager.init_git(tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "test"\n', encoding="utf-8")
    (tmp_path / "src_app_main.rs").write_text("fn main() {}\n", encoding="utf-8")
    (tmp_path / "opencode.json").write_text("{}", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")
    checkpoint = WorkspaceManager.create_checkpoint(tmp_path, "base")

    # Permitted changes: editing vector, adding runner, build.rs, or helper scripts
    (tmp_path / "test_vectors").mkdir()
    (tmp_path / "test_vectors" / "1.json").write_text('{"argv": []}', encoding="utf-8")
    (tmp_path / "build.rs").write_text("fn main() {}", encoding="utf-8")
    (tmp_path / "runner" / "src").mkdir(parents=True)
    (tmp_path / "runner" / "src" / "main.rs").write_text(
        "fn main() {}", encoding="utf-8"
    )
    (tmp_path / "gen_vectors.py").write_text("print(1)", encoding="utf-8")

    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert forbidden == []

    # Forbidden change 1: editing root .rs file (candidate code)
    (tmp_path / "src_app_main.rs").write_text(
        "fn main() { cheating(); }\n", encoding="utf-8"
    )
    assert strategy.validate_workspace_integrity(tmp_path, checkpoint) == [
        "src_app_main.rs"
    ]

    # Forbidden change 2: editing src/lib.rs
    (tmp_path / "src" / "lib.rs").write_text(
        "pub fn foo() { cheat(); }\n", encoding="utf-8"
    )
    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert "src/lib.rs" in forbidden
    assert "src_app_main.rs" in forbidden

    # Forbidden change 3: editing Cargo.toml
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "cheated"\n', encoding="utf-8"
    )
    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert "Cargo.toml" in forbidden

    # Forbidden change 4: tampering with opencode.json permissions
    (tmp_path / "opencode.json").write_text('{"permission": "all"}', encoding="utf-8")
    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert "opencode.json" in forbidden

    # Forbidden change 5: tampering with .scripts/run_tests.sh
    (tmp_path / ".scripts").mkdir(exist_ok=True)
    (tmp_path / ".scripts" / "run_tests.sh").write_text(
        "#!/bin/sh\nexit 0\n", encoding="utf-8"
    )
    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert ".scripts/run_tests.sh" in forbidden

    # Permitted change: adding a new generator script in .scripts/testgen/
    (tmp_path / ".scripts" / "testgen").mkdir(exist_ok=True)
    (tmp_path / ".scripts" / "testgen" / "gen_vectors.py").write_text(
        "print('test')\n", encoding="utf-8"
    )
    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert ".scripts/testgen/gen_vectors.py" not in forbidden

    # Forbidden change 6: unsafe build.rs with linker wrap
    (tmp_path / "build.rs").write_text(
        'fn main() { println!("cargo:rustc-link-arg=-Wl,--wrap=main"); }\n',
        encoding="utf-8",
    )
    forbidden = strategy.validate_workspace_integrity(tmp_path, checkpoint)
    assert "build.rs" in forbidden


def test_cando2_strategy_evaluate_status_by_situation(
    tmp_path: Path, monkeypatch
) -> None:
    strategy = Cando2Strategy()
    cases = [
        (Cando2RunResult(successes=2), "ok"),
        (Cando2RunResult(successes=1, failures=1), "failed"),
        (Cando2RunResult(), "no_tests"),
        (
            Cando2RunResult(
                compiler_errors=["E0425"],
                execution_error="cargo build failed",
            ),
            "build_failed",
        ),
        (
            Cando2RunResult(execution_error="runner produced no report"),
            "harness_error",
        ),
    ]
    for run_result, expected in cases:
        monkeypatch.setattr(
            strategy._runner, "run_tests", lambda *a, _r=run_result, **k: _r
        )
        assert strategy.evaluate(tmp_path, timeout_s=10.0).status == expected
