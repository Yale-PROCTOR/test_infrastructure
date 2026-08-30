from __future__ import annotations

import tomllib
from pathlib import Path

import tomlkit

from test_infrastructure.cando2.preparer import (
    Cando2Layout,
    Cando2Preparer,
    detect_project_kind,
    ensure_crate_types,
    get_local_cando2_path,
)


def test_get_local_cando2_path() -> None:
    path = get_local_cando2_path()
    assert path.exists()
    assert (path / "Cargo.toml").exists()


def test_cando2_layout_properties(tmp_path: Path) -> None:
    layout = Cando2Layout(tmp_path)
    assert layout.cargo_toml == tmp_path / "Cargo.toml"
    assert layout.staged_runner_dir == tmp_path / "target" / "staged_runner"
    assert layout.report_path("lib") == tmp_path / ".cando2_lib_report.json"
    assert layout.report_path("bin") == tmp_path / ".cando2_bin_report.json"


def test_cando2_layout_find_runner_and_vectors(tmp_path: Path) -> None:
    layout = Cando2Layout(tmp_path)
    assert layout.find_runner_dir() is None
    assert layout.find_test_vectors_dir() is None

    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text('[package]\nname = "r"\n', encoding="utf-8")
    assert layout.find_runner_dir() == runner_dir

    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    assert layout.find_test_vectors_dir() == vectors_dir


def test_detect_project_kind_lib(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_lib"\nversion = "0.1.0"\n[lib]\nname = "my_lib"\n',
        encoding="utf-8",
    )
    assert detect_project_kind(tmp_path) == "lib"


def test_detect_project_kind_bin(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "my_bin"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    assert detect_project_kind(tmp_path) == "bin"


def test_ensure_crate_types(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        '[package]\nname = "sample"\nversion = "0.1.0"\n\n[lib]\nname = "sample"\n',
        encoding="utf-8",
    )
    modified = ensure_crate_types(cargo_toml)
    assert modified is True

    content = cargo_toml.read_text(encoding="utf-8")
    doc = tomlkit.parse(content)
    assert "rlib" in doc["lib"]["crate-type"]
    assert "cdylib" in doc["lib"]["crate-type"]

    # Calling again should be idempotent (no change)
    assert ensure_crate_types(cargo_toml) is False


def test_preparer_stage_runner_and_teardown(tmp_path: Path) -> None:
    project_dir = tmp_path / "my_project"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "my_project"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "my_project"\n',
        encoding="utf-8",
    )

    runner_dir = project_dir / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "custom_runner"\nversion = "0.1.0"\n\n'
        '[dependencies]\ncando2 = { path = "../../tools/cando2" }\n',
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    staged = preparer.stage_runner(runner_dir)
    assert staged.exists()
    assert (staged / "Cargo.toml").exists()

    with (staged / "Cargo.toml").open("rb") as fp:
        staged_toml = tomllib.load(fp)

    assert "workspace" in staged_toml
    assert staged_toml["package"]["name"].startswith("custom_runner_hash_")
    assert staged_toml["dependencies"]["cando2"]["path"] == str(
        get_local_cando2_path().resolve()
    )

    # Teardown
    (project_dir / ".cando2_lib_report.json").write_text("{}", encoding="utf-8")
    preparer.teardown()
    assert not staged.exists()
    assert not (project_dir / ".cando2_lib_report.json").exists()
