from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.main import build_parser, main, resolve_cli_path


def test_resolve_cli_path_none() -> None:
    assert resolve_cli_path(None) is None


def test_resolve_cli_path_absolute(tmp_path: Path) -> None:
    abs_path = tmp_path / "foo" / "bar"
    assert resolve_cli_path(abs_path) == abs_path
    assert resolve_cli_path(str(abs_path)) == abs_path


def test_resolve_cli_path_relative_without_pwd(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PWD", raising=False)
    monkeypatch.chdir(tmp_path)
    rel_path = Path("relative/dir")
    expected = (tmp_path / "relative" / "dir").resolve()
    assert resolve_cli_path(rel_path) == expected


def test_resolve_cli_path_relative_with_pwd(monkeypatch, tmp_path: Path) -> None:
    caller_dir = tmp_path / "caller_dir"
    caller_dir.mkdir()
    process_cwd = tmp_path / "process_cwd"
    process_cwd.mkdir()

    monkeypatch.setenv("PWD", str(caller_dir))
    monkeypatch.chdir(process_cwd)

    rel_path = Path("./sub_project")
    resolved = resolve_cli_path(rel_path)
    assert resolved == (caller_dir / "sub_project").resolve()


def test_resolve_cli_path_relative_with_invalid_pwd(
    monkeypatch, tmp_path: Path
) -> None:
    process_cwd = tmp_path / "process_cwd"
    process_cwd.mkdir()

    monkeypatch.setenv("PWD", str(tmp_path / "non_existent_pwd"))
    monkeypatch.chdir(process_cwd)

    rel_path = Path("./sub_project")
    resolved = resolve_cli_path(rel_path)
    assert resolved == (process_cwd / "sub_project").resolve()


def test_main_cli_relative_project_dir_with_pwd(monkeypatch, tmp_path: Path) -> None:
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()
    project_dir = caller_dir / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    repo_dir = tmp_path / "test_infrastructure"
    repo_dir.mkdir()

    monkeypatch.setenv("PWD", str(caller_dir))
    monkeypatch.chdir(repo_dir)

    # Calling teardown on relative path "./my_project" should resolve against caller_dir
    rc = main(["teardown", "rstest", "--project-dir", "./my_project"])
    assert rc == 0


def test_main_cli_non_existent_project_dir(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    rc = main(["teardown", "rstest", "--project-dir", "./non_existent_project"])
    assert rc == 2


def test_main_cli_run_json(monkeypatch, tmp_path: Path, capsys) -> None:
    from test_infrastructure.core.models import EvaluationResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=2,
            failing_testcases=[],
        ),
    )

    rc = main(["run", "rstest", "--project-dir", str(project_dir), "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    # Output should be compact, unindented JSON
    assert "\n " not in captured.out
    assert captured.out.strip().count("\n") == 0
    import json

    data = json.loads(captured.out)
    assert data["passed"] is True
    assert data["status"] == "ok"
    assert data["tests_count"] == 2
    assert data["failing_testcases"] == []


def test_main_cli_run_json_failure(monkeypatch, tmp_path: Path, capsys) -> None:
    from test_infrastructure.core.models import EvaluationResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1,
            failures_count=1,
            failing_testcases=[{"name": "fail1", "message": "assertion error"}],
        ),
    )

    rc = main(["run", "rstest", "--project-dir", str(project_dir), "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "\n " not in captured.out
    assert captured.out.strip().count("\n") == 0
    import json

    data = json.loads(captured.out)
    assert data["passed"] is False
    assert data["status"] == "failed"
    assert data["failures_count"] == 1
    assert len(data["failing_testcases"]) == 1
    assert data["failing_testcases"][0]["name"] == "fail1"


def test_main_cli_run_json_output_parseable(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """Validate that --json stdout parses with json.loads without error."""
    import json

    from test_infrastructure.core.models import EvaluationResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "parseable_json_proj"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "parseable_json_proj"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    expected_eval = EvaluationResult(
        successes_count=4,
        failures_count=0,
    )

    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: expected_eval,
    )

    rc = main(["run", "rstest", "--project-dir", str(project_dir), "--json"])
    assert rc == 0

    captured = capsys.readouterr()
    # Ensure stdout is unindented and on a single line
    assert "\n " not in captured.out
    assert captured.out.strip().count("\n") == 0

    # Parse JSON output from stdout without error
    data = json.loads(captured.out)
    assert isinstance(data, dict)
    assert data["passed"] is True
    assert data["tests_count"] == 4
    assert data["successes_count"] == 4
    assert data["failures_count"] == 0
    assert "summary" not in data


def test_main_cli_generate_with_run_dir(monkeypatch, tmp_path: Path) -> None:
    from test_infrastructure.core.agents import FakeAgentBinary
    from test_infrastructure.core.loop import ConvergenceLoop
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "src_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "src_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    run_dir = tmp_path / "run_output"

    monkeypatch.setattr(
        "test_infrastructure.main.get_agent",
        lambda name, **kwargs: FakeAgentBinary(),
    )
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        ConvergenceLoop,
        "run",
        lambda self, workspace_dir, initial_assets=None, artifacts_dir=None: (
            TestGenRunResult(
                success=True,
                strategy_name="rstest",
                iterations=1,
                final_evaluation=EvaluationResult(
                    successes_count=1,
                ),
            )
        ),
    )

    rc = main(
        [
            "generate",
            "rstest",
            "--target-kind",
            "lib",
            "--project-dir",
            str(project_dir),
            "--run-dir",
            str(run_dir),
            "--model",
            "test-model",
        ]
    )
    assert rc == 0
    assert (run_dir / "out" / "rust").exists()
    assert (run_dir / "out" / "artifacts").exists()
    assert (run_dir / "work").exists()
    assert not (run_dir / "work" / "rust").exists()

    log_file = run_dir / "out" / "artifacts" / "testinfra.log"
    assert log_file.exists()
    log_content = log_file.read_text(encoding="utf-8")
    assert "Generated" in log_content
    assert "Running test generation loop" in log_content
    assert "Test generation finished after 1 attempt(s)" in log_content
    assert (run_dir / "out" / "rust" / "SKELETON.json").exists()
    assert not (run_dir / "out" / "rust" / "SKELETON.md").exists()


def test_main_cli_generate_with_run_dir_failure_does_not_deliver(
    monkeypatch, tmp_path: Path
) -> None:
    from test_infrastructure.core.agents import FakeAgentBinary
    from test_infrastructure.core.loop import ConvergenceLoop
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "src_project_fail"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "src_project_fail"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    run_dir = tmp_path / "run_output_fail"

    monkeypatch.setattr(
        "test_infrastructure.main.get_agent",
        lambda name, **kwargs: FakeAgentBinary(),
    )
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        ConvergenceLoop,
        "run",
        lambda self, workspace_dir, initial_assets=None, artifacts_dir=None: (
            TestGenRunResult(
                success=False,
                strategy_name="rstest",
                iterations=2,
                final_evaluation=EvaluationResult(
                    failures_count=1,
                ),
            )
        ),
    )

    rc = main(
        [
            "generate",
            "rstest",
            "--target-kind",
            "lib",
            "--project-dir",
            str(project_dir),
            "--run-dir",
            str(run_dir),
            "--model",
            "test-model",
        ]
    )
    assert rc == 1
    # Scratch workspace ran in work/rust and was cleaned up
    assert not (run_dir / "work" / "rust").exists()
    assert (run_dir / "work").exists()
    # out/rust must not exist when generation fails
    assert not (run_dir / "out" / "rust").exists()


def test_main_cli_generate_with_skeleton_format_all(
    monkeypatch, tmp_path: Path
) -> None:
    from test_infrastructure.core.agents import FakeAgentBinary
    from test_infrastructure.core.loop import ConvergenceLoop
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "src_project_all"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "src_project_all"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    run_dir = tmp_path / "run_output_all"

    monkeypatch.setattr(
        "test_infrastructure.main.get_agent",
        lambda name, **kwargs: FakeAgentBinary(),
    )
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        ConvergenceLoop,
        "run",
        lambda self, workspace_dir, initial_assets=None, artifacts_dir=None: (
            TestGenRunResult(
                success=True,
                strategy_name="rstest",
                iterations=1,
                final_evaluation=EvaluationResult(
                    successes_count=1,
                ),
            )
        ),
    )

    rc = main(
        [
            "generate",
            "rstest",
            "--target-kind",
            "lib",
            "--skeleton-format",
            "all",
            "--project-dir",
            str(project_dir),
            "--run-dir",
            str(run_dir),
            "--model",
            "test-model",
        ]
    )
    assert rc == 0
    assert (run_dir / "out" / "rust" / "SKELETON.json").exists()
    assert (run_dir / "out" / "rust" / "SKELETON.md").exists()


def test_main_cli_generate_in_place(monkeypatch, tmp_path: Path) -> None:
    from test_infrastructure.core.agents import FakeAgentBinary
    from test_infrastructure.core.loop import ConvergenceLoop
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "src_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "src_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "test_infrastructure.main.get_agent",
        lambda name, **kwargs: FakeAgentBinary(),
    )
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        ConvergenceLoop,
        "run",
        lambda self, workspace_dir, initial_assets=None, artifacts_dir=None: (
            TestGenRunResult(
                success=True,
                strategy_name="rstest",
                iterations=1,
                final_evaluation=EvaluationResult(
                    successes_count=1,
                ),
            )
        ),
    )

    rc = main(
        [
            "generate",
            "rstest",
            "--target-kind",
            "lib",
            "--project-dir",
            str(project_dir),
            "--in-place",
            "--model",
            "test-model",
        ]
    )
    assert rc == 0


def test_main_cli_generate_missing_mode_fails(tmp_path: Path) -> None:
    import pytest

    project_dir = tmp_path / "src_project"
    project_dir.mkdir()

    with pytest.raises(SystemExit):
        main(["generate", "rstest", "--project-dir", str(project_dir)])


def test_main_cli_strategy_specific_flags(monkeypatch, tmp_path: Path) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.models import EvaluationResult

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    runner_dir = tmp_path / "custom_runner"
    runner_dir.mkdir()
    cando_dir = tmp_path / "custom_cando"
    cando_dir.mkdir()

    captured_kwargs: dict[str, Any] = {}

    def mock_init(self, **kwargs):
        captured_kwargs.update(kwargs)
        self._runner = None  # type: ignore[assignment]
        self._cando2_path = kwargs.get("cando2_path")

    monkeypatch.setattr(Cando2Strategy, "__init__", mock_init)
    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=2,
        ),
    )

    rc = main(
        [
            "run",
            "cando2",
            "--project-dir",
            str(project_dir),
            "--runner",
            str(runner_dir),
            "--cando-path",
            str(cando_dir),
        ]
    )
    assert rc == 0
    assert captured_kwargs.get("cando2_path") == cando_dir.resolve()


def test_main_cli_setup_cando2(monkeypatch, tmp_path: Path) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    setup_called = False

    def mock_setup(
        self,
        project_dir,
        timeout_s,
        initial_assets=None,
        overwrite=False,
        target_kind=None,
        seed_agent_assets=True,
    ):
        nonlocal setup_called
        setup_called = True

    monkeypatch.setattr(Cando2Strategy, "setup_workspace", mock_setup)

    rc = main(
        [
            "setup",
            "cando2",
            "--target-kind",
            "lib",
            "--project-dir",
            str(project_dir),
        ]
    )
    assert rc == 0
    assert setup_called is True


@pytest.mark.parametrize(
    ("proctor_toml", "expected"),
    [
        ('target_kind = "library"\n', "lib"),
        ('target_kind = "executable"\n', "bin"),
        (None, None),
    ],
)
@pytest.mark.parametrize(
    "argv",
    [
        ["setup", "cando2"],
        ["generate", "cando2", "--in-place", "--agent", "fake"],
    ],
)
def test_cli_target_kind_is_optional(
    tmp_path: Path, argv: list[str], proctor_toml: str | None, expected: str | None
) -> None:
    """Like the stage, setup and generate detect the kind when it is not given:
    proctor.toml here, else the strategy at setup (runner/, vectors, crate layout)."""
    from test_infrastructure.main import build_cli_config

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    if proctor_toml is not None:
        (project_dir / "proctor.toml").write_text(proctor_toml, encoding="utf-8")

    args = build_parser().parse_args([*argv, "--project-dir", str(project_dir)])
    assert args.target_kind is None
    assert build_cli_config(args)[1].target_kind == expected


def test_run_target_dir_is_resolved_from_the_caller(
    monkeypatch, tmp_path: Path
) -> None:
    from test_infrastructure.main import build_cli_config

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()
    monkeypatch.setenv("PWD", str(caller_dir))

    args = build_parser().parse_args(
        ["run", "cando2", "--project-dir", str(project_dir), "--target-dir", "t/x"]
    )
    assert build_cli_config(args)[1].target_dir == caller_dir / "t" / "x"

    unset = build_parser().parse_args(
        ["run", "cando2", "--project-dir", str(project_dir)]
    )
    assert build_cli_config(unset)[1].target_dir is None


def test_run_target_dir_with_rstest_is_a_usage_error(tmp_path: Path) -> None:
    from test_infrastructure.main import CliUsageError, build_cli_config

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    args = build_parser().parse_args(
        ["run", "rstest", "--project-dir", str(project_dir), "--target-dir", "/tmp/t"]
    )
    with pytest.raises(CliUsageError, match="target_dir"):
        build_cli_config(args)


def test_main_cli_teardown_cando2(monkeypatch, tmp_path: Path) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    teardown_called = False

    def mock_teardown(self, project_dir):
        nonlocal teardown_called
        teardown_called = True

    monkeypatch.setattr(Cando2Strategy, "teardown", mock_teardown)

    rc = main(["teardown", "cando2", "--project-dir", str(project_dir)])
    assert rc == 0
    assert teardown_called is True


def test_main_cli_generate_cando2(monkeypatch, tmp_path: Path) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.agents import FakeAgentBinary
    from test_infrastructure.core.loop import ConvergenceLoop
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult

    project_dir = tmp_path / "src_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "src_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    run_dir = tmp_path / "run_output"

    monkeypatch.setattr(
        "test_infrastructure.main.get_agent",
        lambda name, **kwargs: FakeAgentBinary(),
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        ConvergenceLoop,
        "run",
        lambda self, workspace_dir, initial_assets=None, artifacts_dir=None: (
            TestGenRunResult(
                success=True,
                strategy_name="cando2",
                iterations=1,
                final_evaluation=EvaluationResult(
                    successes_count=3,
                ),
            )
        ),
    )

    rc = main(
        [
            "generate",
            "cando2",
            "--target-kind",
            "lib",
            "--project-dir",
            str(project_dir),
            "--run-dir",
            str(run_dir),
            "--model",
            "test-model",
        ]
    )
    assert rc == 0
    assert (run_dir / "out" / "rust").exists()
    assert (run_dir / "out" / "artifacts").exists()


def test_main_cli_run_autodetect_from_manifest(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    import json

    from test_infrastructure.core.manifest import write_manifest
    from test_infrastructure.core.models import EvaluationResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    write_manifest(project_dir, strategy="rstest")

    setup_called = False
    eval_called = False

    def mock_setup(self, project_dir, timeout_s, **kwargs):
        nonlocal setup_called
        setup_called = True

    def mock_eval(self, project_dir, timeout_s, collect_coverage=False):
        nonlocal eval_called
        eval_called = True
        return EvaluationResult(
            successes_count=5,
        )

    monkeypatch.setattr(RstestStrategy, "setup_workspace", mock_setup)
    monkeypatch.setattr(RstestStrategy, "evaluate", mock_eval)

    # Calling run without strategy argument should auto-detect from testinfra.toml
    rc = main(["run", "--project-dir", str(project_dir), "--json"])
    assert rc == 0
    assert setup_called is True
    assert eval_called is True

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["passed"] is True
    assert data["tests_count"] == 5


def test_main_cli_run_autodetect_cando2_from_manifest(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.manifest import write_manifest
    from test_infrastructure.core.models import EvaluationResult

    project_dir = tmp_path / "my_cando_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_cando_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    write_manifest(project_dir, strategy="cando2")

    eval_called = False

    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )

    def mock_eval(self, project_dir, timeout_s, collect_coverage=False):
        nonlocal eval_called
        eval_called = True
        return EvaluationResult(
            successes_count=3,
        )

    monkeypatch.setattr(Cando2Strategy, "evaluate", mock_eval)

    rc = main(["run", "--project-dir", str(project_dir)])
    assert rc == 0
    assert eval_called is True


def test_main_cli_run_missing_manifest_fails(tmp_path: Path, capsys) -> None:
    project_dir = tmp_path / "bare_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "bare_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    rc = main(["run", "--project-dir", str(project_dir)])
    assert rc == 2
    captured = capsys.readouterr()
    assert "No test strategy specified" in captured.err
    assert "'testinfra.toml' was not found" in captured.err


def test_main_cli_teardown_autodetect_from_manifest(
    monkeypatch, tmp_path: Path
) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.manifest import write_manifest

    project_dir = tmp_path / "teardown_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "teardown_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    write_manifest(project_dir, strategy="cando2")

    teardown_called = False

    def mock_teardown(self, project_dir):
        nonlocal teardown_called
        teardown_called = True

    monkeypatch.setattr(Cando2Strategy, "teardown", mock_teardown)

    # Calling teardown without strategy argument should auto-detect from testinfra.toml
    rc = main(["teardown", "--project-dir", str(project_dir)])
    assert rc == 0
    assert teardown_called is True


def test_main_cli_teardown_missing_manifest_fails(tmp_path: Path, capsys) -> None:
    project_dir = tmp_path / "bare_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "bare_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )

    rc = main(["teardown", "--project-dir", str(project_dir)])
    assert rc == 2
    captured = capsys.readouterr()
    assert "No test strategy specified" in captured.err
    assert "'testinfra.toml' was not found" in captured.err


def test_main_cli_autodetect_reads_runner_from_manifest(
    monkeypatch, tmp_path: Path
) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.manifest import write_manifest
    from test_infrastructure.core.models import EvaluationResult

    project_dir = tmp_path / "runner_manifest_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "runner_manifest_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    runner_dir = project_dir / "custom_runner"
    runner_dir.mkdir()
    write_manifest(project_dir, strategy="cando2", runner="custom_runner")

    captured_runner: Path | None = None

    def mock_init(self, **kwargs):
        nonlocal captured_runner
        captured_runner = kwargs.get("runner")
        self._runner = None

    monkeypatch.setattr(Cando2Strategy, "__init__", mock_init)
    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1,
        ),
    )

    rc = main(["run", "--project-dir", str(project_dir)])
    assert rc == 0
    assert captured_runner == runner_dir.resolve()


def test_main_cli_skeleton(tmp_path: Path) -> None:
    project_dir = tmp_path / "skeleton_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "skeleton_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    src_dir = project_dir / "src"
    src_dir.mkdir()
    (src_dir / "lib.rs").write_text(
        '#[no_mangle]\npub extern "C" fn greet() -> i32 { 42 }\n',
        encoding="utf-8",
    )

    # Default is JSON
    rc = main(["skeleton", "--project-dir", str(project_dir)])
    assert rc == 0
    skel_json = project_dir / "SKELETON.json"
    assert skel_json.exists()
    assert "greet" in skel_json.read_text(encoding="utf-8")

    # Explicit markdown
    rc = main(["skeleton", "--project-dir", str(project_dir), "--format", "markdown"])
    assert rc == 0
    skel_md = project_dir / "SKELETON.md"
    assert skel_md.exists()
    assert "greet" in skel_md.read_text(encoding="utf-8")

    # Format all
    skel_json.unlink()
    skel_md.unlink()
    rc = main(["skeleton", "--project-dir", str(project_dir), "--format", "all"])
    assert rc == 0
    assert skel_json.exists()
    assert skel_md.exists()


def test_main_cli_vector_timeout(tmp_path: Path, monkeypatch) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.models import EvaluationResult

    project_dir = tmp_path / "timeout_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "timeout_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    captured_kwargs: dict[str, Any] = {}

    def mock_init(self, **kwargs):
        captured_kwargs.update(kwargs)
        self._runner = None

    monkeypatch.setattr(Cando2Strategy, "__init__", mock_init)
    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, *args, **kwargs: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, *args, **kwargs: EvaluationResult(
            successes_count=1,
        ),
    )

    rc = main(
        [
            "run",
            "cando2",
            "--project-dir",
            str(project_dir),
            "--vector-timeout",
            "12.5",
        ]
    )
    assert rc == 0
    assert captured_kwargs.get("vector_timeout_s") == 12.5


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "cando2"],
        ["run", "rstest"],
        ["setup", "cando2", "--target-kind", "lib"],
        ["generate", "cando2", "--target-kind", "lib", "--in-place", "--agent", "fake"],
        ["generate", "rstest", "--target-kind", "lib", "--in-place", "--agent", "fake"],
    ],
)
def test_cli_time_limits_each_mean_one_thing(tmp_path: Path, argv: list[str]) -> None:
    """Each step has its own limit, and no option caps another (#11)."""
    from test_infrastructure.main import build_cli_config

    project = str(tmp_path)
    defaults = build_cli_config(
        build_parser().parse_args([*argv, "--project-dir", project])
    )[1]
    assert not hasattr(defaults, "timeout_s")
    assert defaults.build_timeout_s == 900.0
    assert defaults.agent_timeout_s == 900.0
    assert defaults.vector_timeout_s == 60.0

    limits = ["--build-timeout", "120", "--vector-timeout", "1800"]
    if argv[0] == "generate":
        limits += ["--agent-timeout", "600"]
    config = build_cli_config(
        build_parser().parse_args([*argv, "--project-dir", project, *limits])
    )[1]
    assert config.build_timeout_s == 120.0
    assert config.vector_timeout_s == 1800.0
    assert config.agent_timeout_s == (600.0 if argv[0] == "generate" else 900.0)


def test_main_auto_complete_cli_flag() -> None:
    from test_infrastructure.main import build_parser

    parser = build_parser()
    # 1. run subparser defaults to False
    args_run = parser.parse_args(["run", "cando2", "--project-dir", "/tmp"])
    assert args_run.auto_complete is False

    args_run_optin = parser.parse_args(
        ["run", "cando2", "--project-dir", "/tmp", "--auto-complete"]
    )
    assert args_run_optin.auto_complete is True

    args_run_optout = parser.parse_args(
        ["run", "cando2", "--project-dir", "/tmp", "--no-auto-complete"]
    )
    assert args_run_optout.auto_complete is False

    # 2. generate subparser defaults to True
    args_gen = parser.parse_args(
        [
            "generate",
            "cando2",
            "--project-dir",
            "/tmp",
            "--in-place",
            "--target-kind",
            "bin",
        ]
    )
    assert args_gen.auto_complete is True

    args_gen_optout = parser.parse_args(
        [
            "generate",
            "cando2",
            "--project-dir",
            "/tmp",
            "--in-place",
            "--target-kind",
            "bin",
            "--no-auto-complete",
        ]
    )
    assert args_gen_optout.auto_complete is False


def test_main_run_read_only_by_default(tmp_path: Path, monkeypatch) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.models import EvaluationResult

    project_dir = tmp_path / "run_default_readonly"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "run_default_readonly"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    completed = []

    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, *args, **kwargs: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "complete_test_vectors",
        lambda self, project_dir, timeout_s: (
            completed.append(project_dir) or True,
            "ok",
        ),
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, *args, **kwargs: EvaluationResult(
            successes_count=1,
        ),
    )

    rc = main(["run", "cando2", "--project-dir", str(project_dir)])
    assert rc == 0
    assert len(completed) == 0


def test_main_run_with_auto_complete_flag(tmp_path: Path, monkeypatch) -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.models import EvaluationResult

    project_dir = tmp_path / "run_optin_complete"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "run_optin_complete"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    completed = []

    monkeypatch.setattr(
        Cando2Strategy,
        "setup_workspace",
        lambda self, *args, **kwargs: None,
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "complete_test_vectors",
        lambda self, project_dir, timeout_s: (
            completed.append(project_dir) or True,
            "ok",
        ),
    )
    monkeypatch.setattr(
        Cando2Strategy,
        "evaluate",
        lambda self, *args, **kwargs: EvaluationResult(
            successes_count=1,
        ),
    )

    rc = main(["run", "cando2", "--project-dir", str(project_dir), "--auto-complete"])
    assert rc == 0
    assert len(completed) == 1
    assert completed[0] == project_dir


def test_main_generate_with_min_coverage(tmp_path: Path, monkeypatch) -> None:
    from test_infrastructure.core.loop import ConvergenceLoop
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult

    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "proj"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    captured_configs = []

    def mock_run(self, *args, **kwargs):
        captured_configs.append(self.config)
        return TestGenRunResult(
            success=True,
            strategy_name="rstest",
            iterations=1,
            final_evaluation=EvaluationResult(
                successes_count=1,
            ),
        )

    monkeypatch.setattr(ConvergenceLoop, "run", mock_run)

    rc = main(
        [
            "generate",
            "rstest",
            "--project-dir",
            str(project_dir),
            "--target-kind",
            "lib",
            "--in-place",
            "--coverage",
            "--min-coverage",
            "80.0",
            "--model",
            "test-model",
        ]
    )
    assert rc == 0
    assert len(captured_configs) == 1
    assert captured_configs[0].collect_coverage is True
    assert captured_configs[0].min_coverage == 80.0


def test_main_cli_generate_missing_model_fails(tmp_path: Path) -> None:
    project_dir = tmp_path / "src_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "src_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    rc = main(
        [
            "generate",
            "rstest",
            "--target-kind",
            "lib",
            "--project-dir",
            str(project_dir),
            "--in-place",
        ]
    )
    assert rc == 2


def _bare_project(tmp_path: Path) -> Path:
    project_dir = tmp_path / "bare_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "bare_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    return project_dir


def test_main_cli_run_json_usage_error_emits_harness_error(
    tmp_path: Path, capsys
) -> None:
    """Config errors exit 2 and, with --json, still print exactly one JSON object."""
    import json

    project_dir = _bare_project(tmp_path)

    rc = main(["run", "--project-dir", str(project_dir), "--json"])

    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out.strip().count("\n") == 0
    data = json.loads(captured.out)
    assert data["status"] == "harness_error"
    assert data["passed"] is False
    assert "No test strategy specified" in data["execution_error"]
    # Logging stays on stderr.
    assert "No test strategy specified" in captured.err


def test_main_cli_missing_test_vectors_path_is_usage_error(
    tmp_path: Path, capsys
) -> None:
    """A mistyped --test-vectors path must not silently degrade to 'no vectors'."""
    import json

    project_dir = _bare_project(tmp_path)

    rc = main(
        [
            "run",
            "rstest",
            "--project-dir",
            str(project_dir),
            "--test-vectors",
            str(tmp_path / "typo_vectors"),
            "--json",
        ]
    )

    assert rc == 2
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "harness_error"
    assert "--test-vectors" in data["execution_error"]
    assert "typo_vectors" in data["execution_error"]


def test_main_cli_run_json_missing_project_dir_emits_harness_error(
    tmp_path: Path, capsys
) -> None:
    import json

    rc = main(["run", "rstest", "--project-dir", str(tmp_path / "nope"), "--json"])

    assert rc == 2
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "harness_error"
    assert "does not exist" in data["execution_error"]


def test_main_cli_run_without_json_usage_error_prints_no_stdout(
    tmp_path: Path, capsys
) -> None:
    project_dir = _bare_project(tmp_path)

    rc = main(["run", "--project-dir", str(project_dir)])

    assert rc == 2
    assert capsys.readouterr().out == ""


def test_main_cli_run_json_unexpected_exception_emits_harness_error(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """An unexpected crash while running is 'evaluated but not ok': exit 1 + JSON."""
    import json

    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = _bare_project(tmp_path)
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )

    def boom(self, project_dir, timeout_s, collect_coverage=False):
        raise RuntimeError("runner exploded")

    monkeypatch.setattr(RstestStrategy, "evaluate", boom)

    rc = main(["run", "rstest", "--project-dir", str(project_dir), "--json"])

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out.strip().count("\n") == 0
    data = json.loads(captured.out)
    assert data["status"] == "harness_error"
    assert "runner exploded" in data["execution_error"]
    assert "runner exploded" in captured.err


@pytest.mark.parametrize("strategy", ["cando2", "rstest"])
@pytest.mark.parametrize("flag", ["--test-vectors", "--vectors"])
def test_cli_vectors_flag_and_its_alias(
    strategy: str, flag: str, tmp_path: Path
) -> None:
    """`--test-vectors` is the canonical flag; `--vectors` stays as an alias."""
    args = build_parser().parse_args(
        ["run", strategy, "--project-dir", str(tmp_path), flag, str(tmp_path / "v")]
    )
    assert args.vectors == tmp_path / "v"


def test_cli_test_vectors_flag_is_documented_canonically(capsys) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "--help"])
    help_text = capsys.readouterr().out
    assert "--test-vectors" in help_text


def test_main_cli_run_human_output_is_rendered_from_the_fields(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    from test_infrastructure.core.models import EvaluationResult
    from test_infrastructure.rstest.strategy import RstestStrategy

    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n[lib]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        RstestStrategy,
        "setup_workspace",
        lambda self, project_dir, timeout_s, **kwargs: None,
    )
    monkeypatch.setattr(
        RstestStrategy,
        "evaluate",
        lambda self, project_dir, timeout_s, collect_coverage=False: EvaluationResult(
            successes_count=1,
            failures_count=1,
            failing_testcases=[{"name": "fail1", "message": "assertion error"}],
        ),
    )

    rc = main(["run", "rstest", "--project-dir", str(project_dir)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "fail1: assertion error" in out
    assert "STALE SUMMARY TEXT" not in out


def _generate_result(*, converged: bool) -> Any:
    from test_infrastructure.core.models import EvaluationResult, TestGenRunResult

    return TestGenRunResult(
        success=True,
        converged=converged,
        strategy_name="cando2",
        iterations=3,
        final_evaluation=EvaluationResult(successes_count=1),
    )


def test_generate_output_distinguishes_converged_from_passing_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from test_infrastructure.core.models import TestGenConfig
    from test_infrastructure.main import render_cli_output

    config = TestGenConfig(command="generate", model="m")
    args = argparse.Namespace(json=False)

    with caplog.at_level("INFO"):
        rc = render_cli_output(config, _generate_result(converged=True), True, args)
    assert rc == 0
    assert "Test generation converged in 3 iteration(s)" in caplog.text

    caplog.clear()
    with caplog.at_level("INFO"):
        rc = render_cli_output(config, _generate_result(converged=False), True, args)
    assert rc == 0
    assert "converged in" not in caplog.text
    assert "no attempt met the convergence criteria" in caplog.text


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["run", "cando2"], (None, False)),
        (["run", "cando2", "--sanitize", "address"], ("address", False)),
        (["generate", "cando2"], ("address", True)),
        (["generate", "cando2", "--sanitize", "none"], (None, True)),
        (["generate", "cando2", "--no-sanitize-completion"], ("address", False)),
    ],
)
def test_cli_sanitizer_defaults(
    tmp_path: Path, argv: list[str], expected: tuple[str | None, bool]
) -> None:
    """cando2's generate gates on ASan and completes under it unless told not to."""
    from test_infrastructure.main import build_cli_config

    if argv[0] == "generate":
        argv = [*argv, "--target-kind", "lib", "--in-place", "--agent", "fake"]
    args = build_parser().parse_args([*argv, "--project-dir", str(tmp_path)])
    config = build_cli_config(args)[1]
    assert (config.sanitize, config.sanitize_completion) == expected
