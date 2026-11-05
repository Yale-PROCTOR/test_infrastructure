from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import tomlkit

from test_infrastructure.cando2.models import DEFAULT_RUNNER_TOOLCHAIN
from test_infrastructure.cando2.preparer import (
    Cando2Layout,
    Cando2Preparer,
    _clean_fn_pointer_sig,
    _clean_params_str,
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


def test_cando2_layout_ignores_parent_dirs(tmp_path: Path) -> None:
    parent_runner = tmp_path / "runner"
    parent_runner.mkdir()
    (parent_runner / "Cargo.toml").write_text(
        '[package]\nname = "r"\n', encoding="utf-8"
    )
    parent_vectors = tmp_path / "test_vectors"
    parent_vectors.mkdir()

    proj = tmp_path / "subproject"
    proj.mkdir()
    layout = Cando2Layout(proj)
    assert layout.find_runner_dir() is None
    assert layout.find_test_vectors_dir() is None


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


def test_detect_project_kind_explicit_and_manifest(tmp_path: Path) -> None:
    proj = tmp_path / "dual_proj"
    proj.mkdir()
    (proj / "Cargo.toml").write_text(
        '[package]\nname = "dual"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "dual"\n\n'
        '[[bin]]\nname = "dummy"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (proj / "src").mkdir()
    (proj / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    # 1. Unresolved dual target raises ValueError without explicit flag/manifest
    with pytest.raises(ValueError, match="Could not determine target kind"):
        detect_project_kind(proj)

    # 2. Explicit argument takes precedence
    assert detect_project_kind(proj, target_kind="lib") == "lib"
    assert detect_project_kind(proj, target_kind="bin") == "bin"

    # 3. Reading from proctor.toml (Option 2)
    (proj / "proctor.toml").write_text('target_kind = "executable"\n', encoding="utf-8")
    assert detect_project_kind(proj) == "bin"

    # 4. Reading from testinfra.toml manifest (Option 3) when proctor.toml is absent
    from test_infrastructure.core.manifest import write_manifest

    write_manifest(proj, strategy="cando2", target_kind="lib")
    # The stored decision (testinfra.toml, "lib") outranks proctor.toml
    # ("executable" -> "bin"): the kind is decided once and then reused.
    assert detect_project_kind(proj) == "lib"

    # Explicit argument takes precedence over proctor.toml
    assert detect_project_kind(proj, target_kind="lib") == "lib"

    # Removing proctor.toml changes nothing: the stored decision is respected
    (proj / "proctor.toml").unlink()
    assert detect_project_kind(proj) == "lib"


def test_detect_project_kind_from_runner_harness(tmp_path: Path) -> None:
    proj = tmp_path / "harness_proj"
    proj.mkdir()
    (proj / "Cargo.toml").write_text(
        '[package]\nname = "harness_proj"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "harness_proj"\n\n'
        '[[bin]]\nname = "dummy"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (proj / "src").mkdir()
    (proj / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    runner_dir = proj / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text('[package]\nname = "r"\n', encoding="utf-8")
    assert detect_project_kind(proj) == "lib"


def test_detect_project_kind_from_vectors(tmp_path: Path) -> None:
    proj = tmp_path / "vec_proj"
    proj.mkdir()
    (proj / "Cargo.toml").write_text(
        '[package]\nname = "vec"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "vec"\n\n'
        '[[bin]]\nname = "dummy"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    vec_dir = proj / "test_vectors"
    vec_dir.mkdir()

    # Library vector detection
    (vec_dir / "1.json").write_text('{"lib_state_in": {}}', encoding="utf-8")
    assert detect_project_kind(proj) == "lib"

    # Binary vector detection
    (vec_dir / "1.json").write_text('{"stdin": "foo", "argv": []}', encoding="utf-8")
    assert detect_project_kind(proj) == "bin"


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
    # The unique build name lives in the generated manifest, not in the project.
    assert patched_toml["package"]["name"] == "custom_runner"
    assert patched_toml["dependencies"]["cando2"]["path"] == str(
        get_local_cando2_path().resolve()
    )
    assert (runner_dir / "rust-toolchain.toml").exists()
    assert 'channel = "1.94.1"' in (runner_dir / "rust-toolchain.toml").read_text(
        encoding="utf-8"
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
    assert (runner_dir / "rust-toolchain.toml").exists()
    assert 'channel = "1.94.1"' in (runner_dir / "rust-toolchain.toml").read_text(
        encoding="utf-8"
    )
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

    # Verify .gitignore ensures coverage artifacts are ignored
    gitignore = project_dir / ".gitignore"
    assert gitignore.exists()
    gitignore_content = gitignore.read_text(encoding="utf-8")
    assert "*.profraw" in gitignore_content
    assert "*.profdata" in gitignore_content
    assert "/target" in gitignore_content

    vec = json.loads((vectors_dir / "1.json").read_text(encoding="utf-8"))
    assert "lib_state_in" in vec
    assert "lib_state_out" in vec


def _bare_lib(tmp_path: Path) -> Path:
    project_dir = tmp_path / "bare_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "bare_lib"\nversion = "0.1.0"\n\n[lib]\nname = "bare_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        "pub fn add(a: i32, b: i32) -> i32 { a + b }\n", encoding="utf-8"
    )
    return project_dir


def test_preparer_without_placeholder_vector_writes_no_vectors(
    tmp_path: Path,
) -> None:
    project_dir = _bare_lib(tmp_path)

    Cando2Preparer(project_dir).setup(timeout_s=30, seed_agent_assets=False)

    assert (project_dir / "runner" / "src" / "main.rs").exists()
    assert list((project_dir / "test_vectors").rglob("*.json")) == []


def test_preparer_without_placeholder_still_copies_initial_vectors(
    tmp_path: Path,
) -> None:
    project_dir = _bare_lib(tmp_path)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "mine.json").write_text('{"lib_state_in": {}}', encoding="utf-8")

    Cando2Preparer(project_dir).setup(
        timeout_s=30, initial_test_vectors=assets, seed_agent_assets=False
    )

    names = sorted(p.name for p in (project_dir / "test_vectors").rglob("*.json"))
    assert names == ["mine.json"]


def test_preparer_seeds_placeholder_vector_by_default(tmp_path: Path) -> None:
    project_dir = _bare_lib(tmp_path)

    Cando2Preparer(project_dir).setup(timeout_s=30)

    assert (project_dir / "test_vectors" / "1.json").exists()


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


def test_clean_params_str() -> None:
    # Basic mut removal
    assert _clean_params_str("mut day: i32, b: u32") == "day: i32, b: u32"
    # Preserving *mut pointer
    assert (
        _clean_params_str("mut cfg: *mut Config, mut ptr: *mut *mut i8")
        == "cfg: *mut Config, ptr: *mut *mut i8"
    )
    # Generic types with commas and callbacks
    assert (
        _clean_params_str("cb: Option<fn(i32, i32) -> i32>, x: [i32; 2]")
        == "cb: Option<fn(i32, i32) -> i32>, x: [i32; 2]"
    )
    # Callback with return arrow in generics followed by mut param (both cleaned)
    assert (
        _clean_params_str(
            'cb: Option<unsafe extern "C" fn(mut a: i32) -> ()>, mut y: i32'
        )
        == 'cb: Option<unsafe extern "C" fn(a: i32) -> ()>, y: i32'
    )
    # Empty string
    assert _clean_params_str("") == ""


def test_clean_fn_pointer_sig() -> None:
    # Full signature with mut and visibility
    sig = 'pub unsafe extern "C" fn add(mut a: i32, b: i32) -> i32'
    expected = 'unsafe extern "C" fn(a: i32, b: i32) -> i32'
    assert _clean_fn_pointer_sig(sig) == expected

    # Plain fn
    assert (
        _clean_fn_pointer_sig("fn run(x: *mut Activity)")
        == 'unsafe extern "C" fn(x: *mut Activity)'
    )

    # Empty / non-matching
    assert _clean_fn_pointer_sig("invalid") == 'unsafe extern "C" fn() -> ()'


def test_generate_runner_main_rs_with_ffi_and_types(tmp_path: Path) -> None:
    project_dir = tmp_path / "calc_engine"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "calc_engine"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "calc_engine"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        """pub type MyInt = i32;

#[repr(C)]
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub enum Status {
    Ok = 0,
    Error = 1,
}

pub const DEFAULT_TIMEOUT: u32 = 5000;

#[repr(C)]
#[derive(Copy, Clone)]
pub struct Config {
    pub timeout: MyInt,
}

#[repr(C)]
pub struct UnusedStruct {
    pub unused_field: i32,
}

pub enum UnusedEnum {
    VariantA = 0,
}

pub type UnusedAlias = i64;

#[no_mangle]
pub unsafe extern "C" fn calc_engine_compute(a: i32, mut b: i32) -> i32 {
    a + b
}

#[no_mangle]
pub unsafe extern "C" fn calc_engine_init(mut cfg: *mut Config) -> Status {
    Status::Ok
}
""",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    generated = preparer.generate_runner_main_rs()

    # Verify crate name and primary symbol (ends with _init)
    assert 'library: "calc_engine",' in generated
    assert 'symbol: "calc_engine_init",' in generated
    assert 'signature: unsafe extern "C" fn(cfg: *mut Config) -> Status,' in generated

    # Verify auxiliary lib_fn! block for compute
    assert (
        'type CalcEngineComputeFn = unsafe extern "C" fn(a: i32, b: i32) -> i32;'
        in generated
    )
    assert "lib_fn! {" in generated
    assert "name: calc_engine_compute_fn," in generated
    assert "library: LIBRARY," in generated
    assert 'symbol: b"calc_engine_compute",' in generated
    assert "signature: CalcEngineComputeFn," in generated

    # Verify transitively reachable types are populated
    assert "pub type MyInt = i32;" in generated
    assert "pub enum Status {" in generated
    assert "pub const DEFAULT_TIMEOUT: u32 = 5000;" in generated
    assert "pub struct Config {" in generated
    assert "pub timeout: MyInt," in generated

    # Verify unreferenced types are pruned
    assert "UnusedStruct" not in generated
    assert "UnusedEnum" not in generated
    assert "UnusedAlias" not in generated


def test_generate_runner_main_rs_prunes_unresolvable_alias(tmp_path: Path) -> None:
    project_dir = tmp_path / "dangling_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "dangling_lib"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "dangling_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        """// Reachable alias whose RHS refers to an undeclared/external type
pub type DanglingAlias = NonExistentExternalType;

#[no_mangle]
pub unsafe extern "C" fn do_something(d: DanglingAlias) -> i32 {
    0
}
""",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    generated = preparer.generate_runner_main_rs()

    # Function itself is scaffolded
    assert 'symbol: "do_something"' in generated
    # But unresolvable alias is omitted to prevent compiler break
    assert "pub type DanglingAlias" not in generated


def test_generate_runner_main_rs_multi_hop_and_cyclic_reachability(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "deep_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "deep_lib"\nversion = "0.1.0"\n\n[lib]\nname = "deep_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        """pub const BUFFER_LEN: usize = 128;
pub const UNRELATED_CONST: usize = 999;

#[repr(C)]
#[derive(Copy, Clone)]
pub enum Mode {
    Fast = 1,
    Safe = 2,
}

#[repr(C)]
pub struct ChildNode {
    pub mode: Mode,
    pub buf: [u8; BUFFER_LEN],
}

#[repr(C)]
pub struct RootNode {
    pub child: ChildNode,
    pub next: *mut RootNode,
}

#[repr(C)]
pub struct AuxParam {
    pub val: i32,
}

#[repr(C)]
pub struct UnrelatedTree {
    pub count: usize,
}

#[no_mangle]
pub unsafe extern "C" fn deep_lib_init(root: *mut RootNode) -> i32 {
    0
}

#[no_mangle]
pub unsafe extern "C" fn deep_lib_aux(param: AuxParam) {
}
""",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    generated = preparer.generate_runner_main_rs()

    # Reachable types across multi-hop and cycle:
    # deep_lib_init -> RootNode (cyclic to RootNode) -> ChildNode -> Mode & BUFFER_LEN
    assert "pub struct RootNode {" in generated
    assert "pub struct ChildNode {" in generated
    assert "pub enum Mode {" in generated
    assert "pub const BUFFER_LEN: usize = 128;" in generated

    # Seeded by auxiliary function: deep_lib_aux -> AuxParam
    assert "pub struct AuxParam {" in generated

    # Unreachable types pruned
    assert "UnrelatedTree" not in generated


def test_generate_runner_main_rs_primitives_only_omits_empty_sections(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "prim_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "prim_lib"\nversion = "0.1.0"\n\n[lib]\nname = "prim_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        """#[repr(C)]
pub struct UnrelatedStruct {
    pub f: i32,
}

pub type UnrelatedAlias = u64;

#[no_mangle]
pub unsafe extern "C" fn prim_add(a: i32, b: i32) -> i32 {
    a + b
}
""",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    generated = preparer.generate_runner_main_rs()

    # Function scaffolded
    assert 'symbol: "prim_add"' in generated
    assert 'signature: unsafe extern "C" fn(a: i32, b: i32) -> i32' in generated

    # Empty sections omitted
    assert "// Type Aliases" not in generated
    assert "// Enums" not in generated
    assert "// Data Structures" not in generated
    assert "UnrelatedStruct" not in generated
    assert "UnrelatedAlias" not in generated


def test_generate_runner_main_rs_fallback_when_empty(tmp_path: Path) -> None:
    project_dir = tmp_path / "empty_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "empty_lib"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "empty_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text("// no functions\n", encoding="utf-8")

    preparer = Cando2Preparer(project_dir)
    generated = preparer.generate_runner_main_rs()

    # Falls back to default template
    assert "use cando2::{utils::util, *};" in generated
    assert "harness! {" in generated


def test_scaffold_runner_overwrite(tmp_path: Path) -> None:
    project_dir = tmp_path / "ov_lib"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "ov_lib"\nversion = "0.1.0"\n\n[lib]\nname = "ov_lib"\n',
        encoding="utf-8",
    )
    (project_dir / "src").mkdir()
    (project_dir / "src" / "lib.rs").write_text(
        "pub fn compute() -> i32 { 42 }\n",
        encoding="utf-8",
    )

    preparer = Cando2Preparer(project_dir)
    preparer.scaffold_runner(overwrite=False)

    main_rs = project_dir / "runner" / "src" / "main.rs"
    assert main_rs.exists()
    assert 'symbol: "compute"' in main_rs.read_text(encoding="utf-8")

    # Manually modify main.rs
    main_rs.write_text("// custom modified\n", encoding="utf-8")

    # scaffold_runner with overwrite=False should NOT overwrite
    preparer.scaffold_runner(overwrite=False)
    assert main_rs.read_text(encoding="utf-8") == "// custom modified\n"

    # scaffold_runner with overwrite=True SHOULD overwrite
    preparer.scaffold_runner(overwrite=True)
    assert 'symbol: "compute"' in main_rs.read_text(encoding="utf-8")


def test_generate_runner_main_rs_with_provided_skeleton(tmp_path: Path) -> None:
    from test_infrastructure.core.skeleton import (
        CrateMetadata,
        ExportedFunction,
        ProjectSkeleton,
    )

    custom_skeleton = ProjectSkeleton(
        metadata=CrateMetadata(name="in_memory_crate", version="0.1.0"),
        functions=[
            ExportedFunction(
                name="custom_api",
                signature='pub unsafe extern "C" fn custom_api(x: i32) -> i32',
                file_path="src/lib.rs",
                start_line=1,
                end_line=3,
                is_c_ffi=True,
                is_public=True,
            )
        ],
    )

    preparer = Cando2Preparer(tmp_path)
    generated = preparer.generate_runner_main_rs(skeleton=custom_skeleton)

    assert 'library: "in_memory_crate",' in generated
    assert 'symbol: "custom_api",' in generated
    assert 'signature: unsafe extern "C" fn(x: i32) -> i32,' in generated


def test_generate_runner_main_rs_contains_todo_macro(tmp_path: Path) -> None:
    preparer = Cando2Preparer(tmp_path)
    # 1. With fallback / no skeleton
    generated_fallback = preparer.generate_runner_main_rs(skeleton=None)
    assert 'todo!("Harness run() not yet implemented");' in generated_fallback

    # 2. With provided skeleton
    from test_infrastructure.core.skeleton import (
        CrateMetadata,
        ExportedFunction,
        ProjectSkeleton,
    )

    custom_skeleton = ProjectSkeleton(
        metadata=CrateMetadata(name="test_lib", version="0.1.0"),
        functions=[
            ExportedFunction(
                name="entry_fn",
                signature='pub unsafe extern "C" fn entry_fn()',
                file_path="src/lib.rs",
                start_line=1,
                end_line=2,
                is_c_ffi=True,
                is_public=True,
            )
        ],
    )
    generated_skeleton = preparer.generate_runner_main_rs(skeleton=custom_skeleton)
    assert 'todo!("Harness run() not yet implemented");' in generated_skeleton


def test_runner_template_file_contains_todo_macro() -> None:
    from test_infrastructure.cando2.preparer import RUNNER_MAIN_RS_TEMPLATE

    assert RUNNER_MAIN_RS_TEMPLATE.is_file()
    content = RUNNER_MAIN_RS_TEMPLATE.read_text(encoding="utf-8")
    assert 'todo!("Harness run() not yet implemented");' in content


def test_vector_bin_template_contains_nonempty_placeholder() -> None:
    import json

    from test_infrastructure.cando2.preparer import VECTOR_BIN_TEMPLATE

    assert VECTOR_BIN_TEMPLATE.is_file()
    data = json.loads(VECTOR_BIN_TEMPLATE.read_text(encoding="utf-8"))
    pattern = data.get("stdout", {}).get("pattern")
    assert pattern == "TODO_EXPECTED_OUTPUT"


def test_scaffold_test_vectors_bin_writes_non_passing_starter(tmp_path: Path) -> None:
    import json

    preparer = Cando2Preparer(tmp_path)
    vectors_dir = preparer.scaffold_test_vectors(kind="bin")
    vector_file = vectors_dir / "1.json"
    assert vector_file.is_file()
    data = json.loads(vector_file.read_text(encoding="utf-8"))
    assert data.get("stdout", {}).get("pattern") == "TODO_EXPECTED_OUTPUT"


def test_preparer_scaffold_runner_pinned_toolchain(tmp_path: Path) -> None:
    preparer = Cando2Preparer(tmp_path)
    runner_dir = preparer.scaffold_runner()

    toolchain_file = runner_dir / "rust-toolchain.toml"
    assert toolchain_file.is_file()
    assert (
        toolchain_file.read_text(encoding="utf-8")
        == f'[toolchain]\nchannel = "{DEFAULT_RUNNER_TOOLCHAIN}"\n'
    )

    # Do not overwrite if overwrite=False
    toolchain_file.write_text(
        '[toolchain]\nchannel = "custom-channel"\n', encoding="utf-8"
    )
    preparer.scaffold_runner(overwrite=False)
    assert 'channel = "custom-channel"' in toolchain_file.read_text(encoding="utf-8")

    # Overwrite if overwrite=True
    preparer.scaffold_runner(overwrite=True)
    assert (
        toolchain_file.read_text(encoding="utf-8")
        == f'[toolchain]\nchannel = "{DEFAULT_RUNNER_TOOLCHAIN}"\n'
    )


def test_scaffold_templates_creates_guide_in_scripts(tmp_path: Path) -> None:
    preparer = Cando2Preparer(tmp_path)
    guide_path = preparer.scaffold_templates()
    assert guide_path is not None
    assert guide_path.is_file()
    assert guide_path == tmp_path / ".scripts" / "TESTING_PATTERNS.md"
    content = guide_path.read_text(encoding="utf-8")
    assert "# Testing Patterns for Binary Targets & Stateful CLIs" in content
    assert "Stateful CLI & Filesystem Tools" in content
    assert "DEFAULT_RUN_DIR" in content
    assert "WORKING_DIR_FILE" in content
    assert "Programmatic Bulk Drafting" in content
    assert "chibicc" not in content


def test_setup_binary_scaffolds_testing_patterns(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    preparer = Cando2Preparer(tmp_path)
    preparer.setup(timeout_s=10.0, target_kind="bin")

    guide = tmp_path / ".scripts" / "TESTING_PATTERNS.md"
    runner_script = tmp_path / ".scripts" / "run_tests.sh"
    assert guide.is_file()
    assert runner_script.is_file()


def test_teardown_removes_testing_patterns(tmp_path: Path) -> None:
    scripts_dir = tmp_path / ".scripts"
    scripts_dir.mkdir(parents=True)
    guide = scripts_dir / "TESTING_PATTERNS.md"
    guide.write_text("dummy", encoding="utf-8")
    runner_script = scripts_dir / "run_tests.sh"
    runner_script.write_text("dummy", encoding="utf-8")

    preparer = Cando2Preparer(tmp_path)
    preparer.teardown()

    assert not guide.exists()


def test_setup_without_seeding_does_not_write_the_testing_patterns_guide(
    tmp_path: Path,
) -> None:
    project_dir = _bare_lib(tmp_path)
    Cando2Preparer(project_dir).setup(timeout_s=30, seed_agent_assets=False)
    assert not (project_dir / ".scripts" / "TESTING_PATTERNS.md").exists()


def test_setup_with_seeding_writes_the_testing_patterns_guide(tmp_path: Path) -> None:
    project_dir = _bare_lib(tmp_path)
    Cando2Preparer(project_dir).setup(timeout_s=30, seed_agent_assets=True)
    assert (project_dir / ".scripts" / "TESTING_PATTERNS.md").exists()


def _lib_project_with_runner(project_dir: Path, runner_name: str) -> Path:
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "proj"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "proj"\ncrate-type = ["cdylib", "rlib"]\n',
        encoding="utf-8",
    )
    runner_dir = project_dir / "runner"
    (runner_dir / "src").mkdir(parents=True)
    (runner_dir / "Cargo.toml").write_text(
        f'[package]\nname = "{runner_name}"\nversion = "0.1.0"\n\n'
        '[dependencies]\ncando2 = { path = "../../tools/cando2" }\n',
        encoding="utf-8",
    )
    (runner_dir / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    return runner_dir


def test_patch_runner_dependencies_keeps_an_existing_hash_suffix(
    tmp_path: Path,
) -> None:
    """Already set-up runners are not renamed, wherever the project now sits."""
    runner_dir = _lib_project_with_runner(tmp_path / "proj", "runner_hash_22d0772d")

    Cando2Preparer(tmp_path / "proj").patch_runner_dependencies(runner_dir)

    with (runner_dir / "Cargo.toml").open("rb") as fp:
        assert tomllib.load(fp)["package"]["name"] == "runner_hash_22d0772d"


def test_setup_without_seeding_leaves_the_runner_untouched(tmp_path: Path) -> None:
    """`run` passes seed_agent_assets=False and must not write into runner/."""
    runner_dir = _lib_project_with_runner(tmp_path / "proj", "custom_runner")
    before = (runner_dir / "Cargo.toml").read_bytes()

    Cando2Preparer(tmp_path / "proj").setup(
        timeout_s=30, target_kind="lib", seed_agent_assets=False
    )

    assert (runner_dir / "Cargo.toml").read_bytes() == before
    assert sorted(p.name for p in runner_dir.iterdir()) == ["Cargo.toml", "src"]


def test_setup_with_seeding_patches_the_runner_for_the_agent(tmp_path: Path) -> None:
    """setup/generate still point the runner at the vendored cando2 crate."""
    runner_dir = _lib_project_with_runner(tmp_path / "proj", "custom_runner")

    Cando2Preparer(tmp_path / "proj").setup(
        timeout_s=30, target_kind="lib", seed_agent_assets=True
    )

    with (runner_dir / "Cargo.toml").open("rb") as fp:
        patched = tomllib.load(fp)
    assert patched["package"]["name"] == "custom_runner"
    assert patched["dependencies"]["cando2"]["path"] == str(
        get_local_cando2_path().resolve()
    )
    assert (runner_dir / "rust-toolchain.toml").exists()
    assert (runner_dir / "README.md").exists()
