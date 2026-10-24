from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.core.manifest import write_manifest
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


def test_detect_project_kind_explicit_and_manifest(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "dual"
version = "0.1.0"

[lib]
name = "dual"
path = "src/lib.rs"

[[bin]]
name = "dual_bin"
path = "src/main.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    (tmp_path / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")

    # 1. Dual target without manifest/arg raises ValueError
    with pytest.raises(ValueError, match="Could not determine target kind"):
        detect_project_kind(cargo_toml, tmp_path)

    # 2. Explicit target_kind argument
    assert detect_project_kind(cargo_toml, tmp_path, target_kind="lib") == "lib"
    assert detect_project_kind(cargo_toml, tmp_path, target_kind="bin") == "bin"

    # 3. Read from proctor.toml (Option 2)
    (tmp_path / "proctor.toml").write_text(
        'target_kind = "executable"\n', encoding="utf-8"
    )
    assert detect_project_kind(cargo_toml, tmp_path) == "bin"

    # 4. Read from testinfra.toml manifest (Option 3)
    write_manifest(tmp_path, strategy="rstest", target_kind="lib")
    # The stored decision (testinfra.toml, "lib") outranks proctor.toml
    # ("executable" -> "bin"): the kind is decided once and then reused.
    assert detect_project_kind(cargo_toml, tmp_path) == "lib"

    # Explicit argument takes precedence over proctor.toml
    assert detect_project_kind(cargo_toml, tmp_path, target_kind="lib") == "lib"

    # Removing proctor.toml changes nothing: the stored decision is respected
    (tmp_path / "proctor.toml").unlink()
    assert detect_project_kind(cargo_toml, tmp_path) == "lib"


def test_detect_project_kind_harness_and_vectors(tmp_path: Path) -> None:
    cargo_toml = tmp_path / "Cargo.toml"
    cargo_toml.write_text(
        """
[package]
name = "dual2"
version = "0.1.0"

[lib]
name = "dual2"
path = "src/lib.rs"

[[bin]]
name = "dual2_bin"
path = "src/main.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    # Existing harness check (bin)
    (tests_dir / "int_tests.rs").write_text(
        'let mut cmd = Command::cargo_bin("dual2_bin");\n', encoding="utf-8"
    )
    assert detect_project_kind(cargo_toml, tmp_path) == "bin"

    # Existing harness check (lib)
    (tests_dir / "int_tests.rs").write_text("use dual2::*;\n", encoding="utf-8")
    assert detect_project_kind(cargo_toml, tmp_path) == "lib"

    # Existing vector check (remove harness to test vector fallback)
    (tests_dir / "int_tests.rs").unlink()
    vec_dir = tests_dir / "test_vectors"
    vec_dir.mkdir()
    (vec_dir / "1.json").write_text('{"stdin": "input", "argv": []}', encoding="utf-8")
    assert detect_project_kind(cargo_toml, tmp_path) == "bin"

    (vec_dir / "1.json").write_text(
        '{"inputs": [1, 2], "expected": 3}', encoding="utf-8"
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
    assert (tmp_path / ".scripts" / "run_tests.sh").exists()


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
    assert (tmp_path / ".scripts" / "run_tests.sh").exists()
    assert (tmp_path / "target" / "nextest").exists()
    assert (tmp_path / "target" / "llvm-cov-target").exists()
    assert (tmp_path / "stray.profraw").exists()

    preparer = ProjectPreparer(tmp_path)
    preparer.teardown(kind="bin")

    assert not (tmp_path / "tests").exists()
    assert not (tmp_path / ".config").exists()
    assert not (tmp_path / ".scripts").exists()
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
