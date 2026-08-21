from __future__ import annotations

from pathlib import Path

from test_infrastructure.rstest.preparer import (
    detect_project_kind,
    ensure_rlib,
    prepare_test_assets,
)


def test_detect_project_kind_bin(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "demo"
version = "0.1.0"
edition = "2021"

[[bin]]
name = "demo"
path = "src/main.rs"
""",
        encoding="utf-8",
    )
    assert detect_project_kind(cargo_toml, tmp_path) == "bin"


def test_detect_project_kind_lib(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "demo_lib"
version = "0.1.0"
edition = "2021"

[lib]
name = "demo_lib"
path = "src/lib.rs"
""",
        encoding="utf-8",
    )
    assert detect_project_kind(cargo_toml, tmp_path) == "lib"


def test_ensure_rlib(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "demo"
version = "0.1.0"

[lib]
name = "demo"
crate-type = ["staticlib", "cdylib"]
""",
        encoding="utf-8",
    )
    modified = ensure_rlib(cargo_toml)
    assert modified is True
    content = cargo_toml.read_text(encoding="utf-8")
    assert '"rlib"' in content

    # Calling again should be idempotent
    modified_again = ensure_rlib(cargo_toml)
    assert modified_again is False


def test_prepare_test_assets(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "my_lib"
version = "0.1.0"

[lib]
name = "my_lib"
""",
        encoding="utf-8",
    )

    vec_dir = tmp_path / "init_vectors"
    vec_dir.mkdir()
    (vec_dir / "test1.json").write_text('{"argv": []}', encoding="utf-8")

    prepare_test_assets(tmp_path, "lib", initial_test_vectors=vec_dir)

    int_tests = tmp_path / "tests" / "int_tests.rs"
    assert int_tests.exists()
    assert "{{crate_name}}" not in int_tests.read_text(encoding="utf-8")
    assert (tmp_path / "tests" / "test_vectors" / "test1.json").exists()
    assert (tmp_path / ".config" / "nextest.toml").exists()
    assert (tmp_path / ".testinfra" / "run_tests.sh").exists()


def test_teardown_test_assets_and_deps(tmp_path: Path) -> None:
    from test_infrastructure.rstest.preparer import ProjectPreparer

    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "teardown_demo"
version = "0.1.0"
edition = "2021"

[dev-dependencies]
rstest = "0.26.1"
serde = { version = "1.0", features = ["derive"] }
serde_json = "1.0"
custom_dep = "1.2.3"
gag = "1.0.0"
""",
        encoding="utf-8",
    )

    prepare_test_assets(tmp_path, "bin")
    (tmp_path / "target" / "nextest").mkdir(parents=True, exist_ok=True)
    (tmp_path / "target" / "llvm-cov-target").mkdir(parents=True, exist_ok=True)
    (tmp_path / "stray.profraw").write_text("profdata", encoding="utf-8")

    assert (tmp_path / "tests" / "int_tests.rs").exists()
    assert (tmp_path / ".config" / "nextest.toml").exists()
    assert (tmp_path / ".testinfra" / "run_tests.sh").exists()
    assert (tmp_path / "target" / "nextest").exists()
    assert (tmp_path / "target" / "llvm-cov-target").exists()
    assert (tmp_path / "stray.profraw").exists()

    preparer = ProjectPreparer(tmp_path)
    preparer.teardown(kind="bin")

    assert not (tmp_path / "tests").exists()
    assert not (tmp_path / ".config").exists()
    assert not (tmp_path / ".testinfra").exists()
    assert not (tmp_path / "target" / "nextest").exists()
    assert not (tmp_path / "target" / "llvm-cov-target").exists()
    assert not (tmp_path / "stray.profraw").exists()

    updated_cargo = cargo_toml.read_text(encoding="utf-8")
    assert "rstest" not in updated_cargo
    assert "serde" not in updated_cargo
    # Custom non-scaffolded dependency is preserved
    assert "custom_dep" in updated_cargo
    # lib-only dependency is preserved when tearing down a bin target
    assert "gag" in updated_cargo


def test_prepare_test_assets_preserves_existing_harness_unless_overwrite(
    tmp_path: Path,
) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "preserve_demo"
version = "0.1.0"
edition = "2021"
""",
        encoding="utf-8",
    )

    prepare_test_assets(tmp_path, "bin")
    int_tests = tmp_path / "tests" / "int_tests.rs"
    assert int_tests.exists()

    # User modifies int_tests.rs
    int_tests.write_text("// custom customized harness code", encoding="utf-8")

    # Non-destructive call does not overwrite
    prepare_test_assets(tmp_path, "bin", overwrite=False)
    assert int_tests.read_text(encoding="utf-8") == "// custom customized harness code"

    # Forced overwrite resets to template
    prepare_test_assets(tmp_path, "bin", overwrite=True)
    assert int_tests.read_text(encoding="utf-8") != "// custom customized harness code"
