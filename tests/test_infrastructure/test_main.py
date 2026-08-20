from __future__ import annotations

from pathlib import Path

from test_infrastructure.main import main, resolve_cli_path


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
    rc = main(["teardown", "--project-dir", "./my_project"])
    assert rc == 0


def test_main_cli_non_existent_project_dir(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    rc = main(["teardown", "--project-dir", "./non_existent_project"])
    assert rc == 1
