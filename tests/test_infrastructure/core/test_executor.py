from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from test_infrastructure.core.agents.fake import FakeAgentBinary
from test_infrastructure.core.executor import (
    build_evaluation_metrics,
    execute_command,
    execute_generate,
    execute_run,
    execute_setup,
    execute_teardown,
    format_evaluation_error,
)
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    TestGenRunResult,
    VerificationRun,
)


def _make_mock_strategy(name: str = "cando2") -> MagicMock:
    strat = MagicMock()
    strat.name = name
    strat.evaluate.return_value = EvaluationResult(successes_count=3)
    strat.is_converged.return_value = True
    strat.complete_test_vectors.return_value = (True, "all completed")
    strat.extra_verifications.return_value = []
    return strat


def test_execute_setup(tmp_path: Path, monkeypatch) -> None:
    mock_strat = _make_mock_strategy()
    written_scripts: list[Path] = []
    from test_infrastructure.core.workspace import WorkspaceManager

    monkeypatch.setattr(
        WorkspaceManager,
        "write_runner_script",
        lambda ws, auto_complete: written_scripts.append(ws),
    )

    cfg = TestGenConfig(command="setup", strategy="cando2", complete_vectors=True)
    execute_setup(cfg, tmp_path, strategy=mock_strat, overwrite=True)

    mock_strat.setup_workspace.assert_called_once_with(
        tmp_path,
        initial_assets=None,
        timeout_s=cfg.build_timeout_s,
        overwrite=True,
    )
    assert tmp_path in written_scripts


def test_execute_run_success(tmp_path: Path) -> None:
    mock_strat = _make_mock_strategy()
    cfg = TestGenConfig(command="run", strategy="cando2", complete_vectors=True)

    eval_res, converged = execute_run(cfg, tmp_path, strategy=mock_strat)

    assert converged is True
    assert eval_res.passed is True
    assert eval_res.tests_count == 3
    mock_strat.setup_workspace.assert_called_once_with(
        tmp_path,
        initial_assets=None,
        timeout_s=cfg.build_timeout_s,
        overwrite=False,
        seed_agent_assets=False,
    )
    mock_strat.complete_test_vectors.assert_called_once_with(
        tmp_path, timeout_s=cfg.build_timeout_s
    )
    mock_strat.evaluate.assert_called_once_with(
        tmp_path, timeout_s=cfg.build_timeout_s, collect_coverage=False
    )
    mock_strat.is_converged.assert_called_once_with(eval_res, min_coverage=None)


def test_execute_run_not_converged(tmp_path: Path) -> None:
    mock_strat = _make_mock_strategy()
    mock_strat.is_converged.return_value = False
    mock_strat.evaluate.return_value = EvaluationResult(
        successes_count=2, failures_count=1
    )
    cfg = TestGenConfig(
        command="run",
        strategy="cando2",
        complete_vectors=False,
        collect_coverage=True,
    )

    eval_res, converged = execute_run(cfg, tmp_path, strategy=mock_strat)

    assert converged is False
    assert eval_res.passed is False
    mock_strat.complete_test_vectors.assert_not_called()
    mock_strat.evaluate.assert_called_once_with(
        tmp_path, timeout_s=cfg.build_timeout_s, collect_coverage=True
    )


def test_execute_generate(tmp_path: Path, monkeypatch) -> None:
    mock_strat = _make_mock_strategy()
    fake_agent = FakeAgentBinary()
    expected_result = TestGenRunResult(
        success=True,
        strategy_name="cando2",
        iterations=1,
        final_evaluation=EvaluationResult(successes_count=2),
    )

    from test_infrastructure.core.loop import ConvergenceLoop

    monkeypatch.setattr(
        ConvergenceLoop,
        "run",
        lambda self, workspace_dir, initial_assets, artifacts_dir: expected_result,
    )

    cfg = TestGenConfig(command="generate", strategy="cando2", model="test-model")
    res = execute_generate(
        cfg,
        tmp_path,
        strategy=mock_strat,
        agent=fake_agent,
        artifacts_dir=tmp_path / "artifacts",
    )

    assert res == expected_result
    assert res.success is True


def test_execute_teardown(tmp_path: Path) -> None:
    mock_strat = _make_mock_strategy()
    cfg = TestGenConfig(command="teardown", strategy="cando2")

    execute_teardown(cfg, tmp_path, strategy=mock_strat)
    mock_strat.teardown.assert_called_once_with(tmp_path)


def test_execute_command_dispatch(tmp_path: Path) -> None:
    mock_strat = _make_mock_strategy()

    # 1. setup
    cfg_setup = TestGenConfig(command="setup", strategy="cando2")
    res, ok = execute_command(cfg_setup, tmp_path, strategy=mock_strat)
    assert res is None
    assert ok is True

    # 2. run
    cfg_run = TestGenConfig(command="run", strategy="cando2")
    res, ok = execute_command(cfg_run, tmp_path, strategy=mock_strat)
    assert isinstance(res, EvaluationResult)
    assert ok is True

    # 3. teardown
    cfg_teardown = TestGenConfig(command="teardown", strategy="cando2")
    res, ok = execute_command(cfg_teardown, tmp_path, strategy=mock_strat)
    assert res is None
    assert ok is True


def test_harness_error_reported_without_error_count() -> None:
    """A harness-level failure carries its message in execution_error only."""
    harness_failure = EvaluationResult(execution_error="runner produced no report")

    assert format_evaluation_error(harness_failure) == "runner produced no report"
    metrics = build_evaluation_metrics(harness_failure)
    assert metrics["errors_count"] == 0
    assert metrics["passed"] is False


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "target" not in p.relative_to(root).parts
    }


def test_execute_run_leaves_a_set_up_project_unchanged(
    tmp_path: Path, monkeypatch
) -> None:
    """`run` re-applies the idempotent setup but must not touch a set-up project."""
    from test_infrastructure.cando2.strategy import Cando2Strategy

    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "Cargo.toml").write_text(
        '[package]\nname = "proj"\nversion = "0.1.0"\n\n[lib]\nname = "proj"\n',
        encoding="utf-8",
    )
    (project / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    strategy = Cando2Strategy()
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1
        ),
    )
    setup_cfg = TestGenConfig(
        command="setup", strategy="cando2", target_kind="lib", complete_vectors=False
    )
    execute_setup(setup_cfg, project, strategy=strategy)
    before = _snapshot(project)

    run_cfg = setup_cfg.model_copy(update={"command": "run"})
    execute_run(run_cfg, project, strategy=strategy)

    assert _snapshot(project) == before


def test_execute_run_leaves_a_relocated_project_unchanged(
    tmp_path: Path, monkeypatch
) -> None:
    """A set-up project evaluated elsewhere (copy, worktree, next stage) and with
    the vendored cando2 crate elsewhere is not rewritten by `run` (#08)."""
    import shutil

    from test_infrastructure.cando2.strategy import Cando2Strategy

    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "Cargo.toml").write_text(
        '[package]\nname = "proj"\nversion = "0.1.0"\n\n[lib]\nname = "proj"\n',
        encoding="utf-8",
    )
    (project / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1
        ),
    )
    setup_cfg = TestGenConfig(
        command="setup", strategy="cando2", target_kind="lib", complete_vectors=False
    )
    execute_setup(setup_cfg, project, strategy=Cando2Strategy())
    relocated = tmp_path / "elsewhere" / "proj"
    shutil.copytree(project, relocated)
    before = _snapshot(relocated)

    execute_run(
        setup_cfg.model_copy(update={"command": "run"}),
        relocated,
        Cando2Strategy(cando2_path=tmp_path / "other_vendor" / "cando2"),
    )

    assert _snapshot(relocated) == before


def test_execute_run_leaves_a_delivered_project_unchanged(
    tmp_path: Path, monkeypatch
) -> None:
    """`run` must not bring back the agent-only guide a delivered project lacks."""
    from test_infrastructure.cando2.strategy import Cando2Strategy

    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "Cargo.toml").write_text(
        '[package]\nname = "proj"\nversion = "0.1.0"\n\n[lib]\nname = "proj"\n',
        encoding="utf-8",
    )
    (project / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    strategy = Cando2Strategy()
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1
        ),
    )
    setup_cfg = TestGenConfig(
        command="setup", strategy="cando2", target_kind="lib", complete_vectors=False
    )
    execute_setup(setup_cfg, project, strategy=strategy)
    strategy.finalize_workspace(project)
    assert not (project / ".scripts" / "TESTING_PATTERNS.md").exists()
    before = _snapshot(project)

    execute_run(setup_cfg.model_copy(update={"command": "run"}), project, strategy)

    assert _snapshot(project) == before
    assert not (project / ".scripts" / "TESTING_PATTERNS.md").exists()


def test_execute_run_attaches_the_strategy_checks(tmp_path: Path) -> None:
    mock_strat = _make_mock_strategy()
    mock_strat.is_converged.side_effect = lambda e, min_coverage=None: e.passed
    check = VerificationRun(
        kind="asan", result=EvaluationResult(successes_count=2, failures_count=1)
    )
    mock_strat.extra_verifications.return_value = [check]
    cfg = TestGenConfig(command="run", strategy="cando2")

    eval_res, converged = execute_run(cfg, tmp_path, strategy=mock_strat)

    mock_strat.extra_verifications.assert_called_once_with(
        tmp_path, timeout_s=cfg.build_timeout_s
    )
    assert eval_res.verifications == [check]
    assert eval_res.status == "failed"
    assert converged is False


def test_execute_run_skips_the_strategy_checks_when_nothing_ran(
    tmp_path: Path,
) -> None:
    mock_strat = _make_mock_strategy()
    mock_strat.evaluate.return_value = EvaluationResult(compiler_errors=["E0425"])
    cfg = TestGenConfig(command="run", strategy="cando2")

    execute_run(cfg, tmp_path, strategy=mock_strat)

    mock_strat.extra_verifications.assert_not_called()
