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
    preparer.patch_runner_dependencies(runner_dir)
    assert runner_dir.exists()
    assert (runner_dir / "Cargo.toml").exists()

    with (runner_dir / "Cargo.toml").open("rb") as fp:
        patched_toml = tomllib.load(fp)

    assert "workspace" in patched_toml
    assert patched_toml["package"]["name"].startswith("custom_runner_hash_")
    assert patched_toml["dependencies"]["cando2"]["path"] == str(
        get_local_cando2_path().resolve()
    )

    # Teardown
    (project_dir / ".cando2_lib_report.json").write_text("{}", encoding="utf-8")
    preparer.teardown()
    assert not (project_dir / ".cando2_lib_report.json").exists()
    assert not (project_dir / ".scripts").exists()


def test_preparer_greenfield_lib_scaffolding(tmp_path: Path) -> None:
    project_dir = tmp_path / "bare_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "bare_lib"\nversion = "0.1.0"\n\n[lib]\nname = "bare_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    preparer.setup(timeout_s=30)

    # Verify runner was scaffolded
    runner_dir = project_dir / "runner"
    assert runner_dir.exists()
    assert (runner_dir / "Cargo.toml").exists()
    assert (runner_dir / "src" / "main.rs").exists()
    assert (runner_dir / "README.md").exists()
    assert "cando2 Library Test Harness Guide" in (runner_dir / "README.md").read_text(
        encoding="utf-8"
    )
    runner_main = (runner_dir / "src" / "main.rs").read_text(encoding="utf-8")
    assert "use cando2" in runner_main
    assert "harness!" in runner_main

    # Verify test_vectors was scaffolded
    vectors_dir = project_dir / "test_vectors"
    assert vectors_dir.exists()
    assert (vectors_dir / "1.json").exists()
    import json

    vec = json.loads((vectors_dir / "1.json").read_text(encoding="utf-8"))
    assert "lib_state_in" in vec
    assert "lib_state_out" in vec


def test_preparer_greenfield_bin_scaffolding(tmp_path: Path) -> None:
    project_dir = tmp_path / "bare_bin"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        "[package]\n"
        'name = "bare_bin"\n'
        'version = "0.1.0"\n\n'
        "[[bin]]\n"
        'name = "bare_bin"\n'
        'path = "src/main.rs"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "main.rs").write_text(
        'fn main() { println!("hello"); }\n',
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    preparer.setup(timeout_s=30)

    # Runner should NOT be created for binary project
    assert not (project_dir / "runner").exists()

    # Binary test vector should be scaffolded
    vectors_dir = project_dir / "test_vectors"
    assert vectors_dir.exists()
    assert (vectors_dir / "1.json").exists()
    import json

    vec = json.loads((vectors_dir / "1.json").read_text(encoding="utf-8"))
    assert "argv" in vec
    assert "stdin" in vec
    assert "stdout" in vec

    # Runner script should be scaffolded
    runner_script = project_dir / ".scripts" / "run_tests.sh"
    assert runner_script.exists()
    assert runner_script.stat().st_mode & 0o111

    preparer.teardown()
    assert not (project_dir / ".scripts").exists()


def test_preparer_bootstrapping_with_initial_runner(tmp_path: Path) -> None:
    project_dir = tmp_path / "boot_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "boot_lib"\nversion = "0.1.0"\n\n[lib]\nname = "boot_lib"\n',
        encoding="utf-8",
    )

    custom_runner = tmp_path / "external_runner"
    custom_runner.mkdir()
    (custom_runner / "Cargo.toml").write_text(
        "[package]\n"
        'name = "ext"\n'
        'version = "0.1.0"\n\n'
        "[dependencies]\n"
        'cando2 = { path = "p" }\n',
        encoding="utf-8",
    )
    (custom_runner / "src").mkdir()
    (custom_runner / "src" / "main.rs").write_text(
        "// custom runner main\n",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    preparer.setup(timeout_s=30, initial_runner=custom_runner)

    runner_code = (project_dir / "runner" / "src" / "main.rs").read_text(
        encoding="utf-8"
    )
    assert runner_code == "// custom runner main\n"
    assert (project_dir / "runner" / "README.md").exists()
