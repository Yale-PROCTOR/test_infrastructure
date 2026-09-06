from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.skeleton import (
    SkeletonExtractor,
    is_reserved_c_identifier,
    references_reserved_c_identifier,
)
from test_infrastructure.core.workspace import WorkspaceManager
from test_infrastructure.main import main


@pytest.fixture
def sample_rust_lib_project(tmp_path: Path) -> Path:
    proj = tmp_path / "sample_lib"
    src = proj / "src"
    src.mkdir(parents=True)

    (proj / "Cargo.toml").write_text(
        """[package]
name = "sample_lib"
version = "0.1.0"
edition = "2021"

[lib]
crate-type = ["rlib", "cdylib"]
""",
        encoding="utf-8",
    )

    (proj / "rust-toolchain").write_text("nightly-2025-06-23\n", encoding="utf-8")

    (src / "lib.rs").write_text(
        """pub type ItemId = u64;
pub type FILE = _IO_FILE;

pub const MAX_NODES: usize = 100;

pub enum Priority {
    Low = 1,
    High = 2,
}

#[repr(C)]
pub struct _IO_FILE {
    pub _flags: i32,
}

#[repr(C)]
#[derive(Copy, Clone, Debug)]
pub struct Node {
    pub id: ItemId,
    pub next: *mut Node,
    val: i32,
}

fn internal_helper(x: i32) -> i32 {
    x * 2
}

pub fn public_compute(x: i32) -> i32 {
    internal_helper(x) + 1
}

#[no_mangle]
pub unsafe extern "C" fn sample_calc(a: i32, b: i32) -> i32 {
    let res = internal_helper(a);
    internal_helper(res + b)
}
""",
        encoding="utf-8",
    )
    return proj


@pytest.fixture
def sample_rust_bin_project(tmp_path: Path) -> Path:
    proj = tmp_path / "sample_bin"
    src = proj / "src"
    src.mkdir(parents=True)

    (proj / "Cargo.toml").write_text(
        """[package]
name = "sample_bin"
version = "0.2.0"
edition = "2021"

[[bin]]
name = "sample_bin"
path = "src/main.rs"
""",
        encoding="utf-8",
    )

    (src / "main.rs").write_text(
        """fn print_usage() {
    println!("Usage: sample_bin <demo|summary|report> [--empty]");
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 {
        print_usage();
        return;
    }
    match args[1].as_str() {
        "demo" => println!("demo mode"),
        "summary" => println!("summary mode"),
        "report" => println!("report mode"),
        _ => print_usage(),
    }
}
""",
        encoding="utf-8",
    )
    return proj


def test_metadata_extraction_lib(sample_rust_lib_project: Path) -> None:
    extractor = SkeletonExtractor()
    meta = extractor.extract_metadata(sample_rust_lib_project)

    assert meta.name == "sample_lib"
    assert meta.version == "0.1.0"
    assert meta.target_type == "lib"
    assert meta.crate_types == ["rlib", "cdylib"]
    assert meta.toolchain == "nightly-2025-06-23"
    assert "src/lib.rs" in meta.source_files


def test_metadata_extraction_bin(sample_rust_bin_project: Path) -> None:
    extractor = SkeletonExtractor()
    meta = extractor.extract_metadata(sample_rust_bin_project)

    assert meta.name == "sample_bin"
    assert meta.version == "0.2.0"
    assert meta.target_type == "bin"
    assert meta.bin_names == ["sample_bin"]
    assert "src/main.rs" in meta.source_files


def test_extract_skeleton_lib(sample_rust_lib_project: Path) -> None:
    extractor = SkeletonExtractor()
    skeleton = extractor.extract_skeleton(sample_rust_lib_project)

    assert skeleton.metadata.name == "sample_lib"

    # Type aliases
    assert len(skeleton.type_aliases) == 1
    alias = skeleton.type_aliases[0]
    assert alias.name == "ItemId"
    assert alias.alias_type == "u64"
    assert alias.start_line == 1

    # Constants
    assert len(skeleton.constants) == 1
    cn = skeleton.constants[0]
    assert cn.name == "MAX_NODES"
    assert cn.const_type == "usize"
    assert cn.value == "100"

    # Enums
    assert len(skeleton.enums) == 1
    en = skeleton.enums[0]
    assert en.name == "Priority"
    assert len(en.variants) == 2
    assert en.variants[0].name == "Low"
    assert en.variants[0].value == "1"

    # Structs (Note: _IO_FILE should be filtered out)
    assert len(skeleton.structs) == 1
    st = skeleton.structs[0]
    assert st.name == "Node"
    assert "#[repr(C)]" in st.attributes
    assert len(st.fields) == 3
    assert st.fields[0].name == "id"
    assert st.fields[0].type_annotation == "ItemId"
    assert st.fields[0].is_public is True
    assert st.fields[2].name == "val"
    assert st.fields[2].is_public is False

    # Functions
    fn_names = {f.name: f for f in skeleton.functions}
    assert "sample_calc" in fn_names
    calc_fn = fn_names["sample_calc"]
    assert calc_fn.is_c_ffi is True
    assert 'pub unsafe extern "C" fn sample_calc' in calc_fn.signature
    assert "internal_helper" in calc_fn.callees

    assert "public_compute" in fn_names
    comp_fn = fn_names["public_compute"]
    assert comp_fn.is_public is True
    assert "internal_helper" in comp_fn.callees


def test_extract_skeleton_bin_cli_patterns(sample_rust_bin_project: Path) -> None:
    extractor = SkeletonExtractor()
    skeleton = extractor.extract_skeleton(sample_rust_bin_project)

    assert skeleton.metadata.target_type == "bin"
    assert any("Usage: sample_bin" in p for p in skeleton.cli_patterns)
    assert any("demo" in p for p in skeleton.cli_patterns)
    assert any("summary" in p for p in skeleton.cli_patterns)


def test_generate_and_write_skeleton_markdown(sample_rust_lib_project: Path) -> None:
    extractor = SkeletonExtractor()
    out_file = extractor.write_skeleton(sample_rust_lib_project, format="markdown")
    assert isinstance(out_file, Path)

    assert out_file.exists()
    assert out_file.name == "SKELETON.md"

    content = out_file.read_text(encoding="utf-8")
    assert "# Project Skeleton & Interface Summary" in content
    assert "## 1. Package Metadata" in content
    assert "`sample_lib`" in content
    assert '## 2. Exported FFI Functions (`extern "C"`)' in content
    assert "### `sample_calc`" in content
    assert 'pub unsafe extern "C" fn sample_calc' in content
    assert "`internal_helper`" in content
    assert "## 4. Key Struct Definitions" in content
    assert "### `Node`" in content
    assert "```rust" in content
    assert "pub struct Node {" in content
    assert "pub id: ItemId," in content
    assert "## 5. Key Enum Definitions" in content
    assert "### `Priority`" in content
    assert "Low = 1," in content
    assert "## 6. Public Constants" in content
    assert "`pub const MAX_NODES: usize = 100;`" in content
    assert "## 7. Type Aliases" in content
    assert "`pub type ItemId = u64;`" in content


def test_generate_and_write_skeleton_json(sample_rust_lib_project: Path) -> None:
    import json

    extractor = SkeletonExtractor()
    out_file = extractor.write_skeleton(sample_rust_lib_project, format="json")
    assert isinstance(out_file, Path)

    assert out_file.exists()
    assert out_file.name == "SKELETON.json"

    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["metadata"]["name"] == "sample_lib"
    assert any(f["name"] == "sample_calc" for f in data["functions"])
    assert any(s["name"] == "Node" for s in data["structs"])
    assert any(e["name"] == "Priority" for e in data["enums"])
    assert any(c["name"] == "MAX_NODES" for c in data["constants"])
    assert not any(s["name"] == "_IO_FILE" for s in data["structs"])


def test_generate_and_write_skeleton_all(sample_rust_lib_project: Path) -> None:
    extractor = SkeletonExtractor()
    out_files = extractor.write_skeleton(sample_rust_lib_project, format="all")
    assert isinstance(out_files, list)
    assert len(out_files) == 2
    assert any(p.name == "SKELETON.json" and p.exists() for p in out_files)
    assert any(p.name == "SKELETON.md" and p.exists() for p in out_files)


def test_cli_skeleton_command_default_json(
    sample_rust_lib_project: Path, tmp_path: Path
) -> None:
    custom_out = tmp_path / "custom_skeleton.json"
    exit_code = main(
        [
            "skeleton",
            "--project-dir",
            str(sample_rust_lib_project),
            "--output",
            str(custom_out),
        ]
    )

    assert exit_code == 0
    assert custom_out.exists()
    assert "sample_calc" in custom_out.read_text(encoding="utf-8")


def test_cli_skeleton_command_format_all(sample_rust_lib_project: Path) -> None:
    exit_code = main(
        [
            "skeleton",
            "--project-dir",
            str(sample_rust_lib_project),
            "--format",
            "all",
        ]
    )

    assert exit_code == 0
    assert (sample_rust_lib_project / "SKELETON.json").exists()
    assert (sample_rust_lib_project / "SKELETON.md").exists()


def test_cli_skeleton_command_format_all_with_output_dir(
    sample_rust_lib_project: Path, tmp_path: Path
) -> None:
    out_dir = tmp_path / "custom_dir"
    out_dir.mkdir()
    exit_code = main(
        [
            "skeleton",
            "--project-dir",
            str(sample_rust_lib_project),
            "--format",
            "all",
            "--output",
            str(out_dir),
        ]
    )

    assert exit_code == 0
    assert (out_dir / "SKELETON.json").exists()
    assert (out_dir / "SKELETON.md").exists()


def test_cli_skeleton_command_format_all_with_base_filename(
    sample_rust_lib_project: Path, tmp_path: Path
) -> None:
    base_out = tmp_path / "custom_base.ext"
    exit_code = main(
        [
            "skeleton",
            "--project-dir",
            str(sample_rust_lib_project),
            "--format",
            "all",
            "--output",
            str(base_out),
        ]
    )

    assert exit_code == 0
    assert (tmp_path / "custom_base.json").exists()
    assert (tmp_path / "custom_base.md").exists()


def test_workspace_manager_ensure_skeleton(sample_rust_lib_project: Path) -> None:
    json_path = sample_rust_lib_project / "SKELETON.json"
    md_path = sample_rust_lib_project / "SKELETON.md"
    assert not json_path.exists()
    assert not md_path.exists()

    # Default is json only
    res = WorkspaceManager.ensure_skeleton(sample_rust_lib_project)
    assert res == json_path
    assert json_path.exists()
    assert not md_path.exists()

    # Requesting all generates both
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project, format="all")
    assert json_path.exists()
    assert md_path.exists()


def test_workspace_manager_stage_project_creates_skeleton(
    sample_rust_lib_project: Path, tmp_path: Path
) -> None:
    # Default is json only
    target_dir = tmp_path / "staged_proj"
    WorkspaceManager.stage_project(sample_rust_lib_project, target_dir)

    assert (target_dir / "SKELETON.json").exists()
    assert not (target_dir / "SKELETON.md").exists()
    assert "sample_lib" in (target_dir / "SKELETON.json").read_text(encoding="utf-8")

    # skeleton_format="all" produces both
    target_dir_all = tmp_path / "staged_proj_all"
    WorkspaceManager.stage_project(
        sample_rust_lib_project, target_dir_all, skeleton_format="all"
    )
    assert (target_dir_all / "SKELETON.json").exists()
    assert (target_dir_all / "SKELETON.md").exists()

    # skeleton_format="markdown" produces only markdown
    target_dir_md = tmp_path / "staged_proj_md"
    WorkspaceManager.stage_project(
        sample_rust_lib_project, target_dir_md, skeleton_format="markdown"
    )
    assert not (target_dir_md / "SKELETON.json").exists()
    assert (target_dir_md / "SKELETON.md").exists()


def test_cando2_prompt_points_to_skeleton(sample_rust_lib_project: Path) -> None:
    from test_infrastructure.cando2.prompts import build_cando2_prompt

    # Before SKELETON exists
    eval_res = EvaluationResult(
        passed=False,
        tests_count=1,
        failures_count=1,
        summary="1 test failed",
    )
    prompt_before = build_cando2_prompt(sample_rust_lib_project, eval_res, attempt=1)
    assert "SKELETON" not in prompt_before

    # Generate skeleton with default (json only)
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project)
    prompt_after_json = build_cando2_prompt(
        sample_rust_lib_project, eval_res, attempt=1
    )
    assert "## Project Interface Skeleton:" in prompt_after_json
    assert "./SKELETON.json" in prompt_after_json
    assert "./SKELETON.md" not in prompt_after_json

    # When markdown is also generated (e.g. format="all")
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project, format="all")
    prompt_after_all = build_cando2_prompt(sample_rust_lib_project, eval_res, attempt=1)
    assert "## Project Interface Skeleton:" in prompt_after_all
    assert "./SKELETON.json" in prompt_after_all
    assert "./SKELETON.md" in prompt_after_all


def test_rstest_prompt_points_to_skeleton(sample_rust_lib_project: Path) -> None:
    from test_infrastructure.rstest.prompts import build_rstest_prompt

    eval_res = EvaluationResult(
        passed=False,
        tests_count=1,
        failures_count=1,
        summary="1 test failed",
    )
    # Default generates json only
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project)
    prompt_json = build_rstest_prompt(sample_rust_lib_project, eval_res, attempt=1)
    assert "## Project Interface Skeleton:" in prompt_json
    assert "./SKELETON.json" in prompt_json
    assert "./SKELETON.md" not in prompt_json

    # When markdown is also present
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project, format="all")
    prompt_all = build_rstest_prompt(sample_rust_lib_project, eval_res, attempt=1)
    assert "## Project Interface Skeleton:" in prompt_all
    assert "./SKELETON.json" in prompt_all
    assert "./SKELETON.md" in prompt_all


def test_extract_skeleton_target_filtering(tmp_path: Path) -> None:
    project_dir = tmp_path / "dual_crate"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "dual_crate"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "dual_crate"\n\n'
        '[[bin]]\nname = "dual_crate_bin"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    src_dir = project_dir / "src"
    src_dir.mkdir()
    (src_dir / "lib.rs").write_text(
        'pub unsafe extern "C" fn lib_calc(x: i32) -> i32 { x + 1 }\n',
        encoding="utf-8",
    )
    (src_dir / "main.rs").write_text(
        'fn main() { println!("Usage: dual_crate_bin [options]"); }\n',
        encoding="utf-8",
    )
    (project_dir / "build.rs").write_text(
        "fn main() {}\n",
        encoding="utf-8",
    )
    tests_dir = project_dir / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_dummy.rs").write_text(
        "fn dummy_test() {}\n",
        encoding="utf-8",
    )

    extractor = SkeletonExtractor()

    # Target lib: should exclude build.rs, tests/, and main.rs
    lib_skel = extractor.extract_skeleton(project_dir, target_kind="lib")
    fn_names = [f.name for f in lib_skel.functions]
    assert "lib_calc" in fn_names
    assert "main" not in fn_names
    assert "dummy_test" not in fn_names
    assert len(lib_skel.cli_patterns) == 0

    # Target bin: should include main.rs and CLI patterns
    bin_skel = extractor.extract_skeleton(project_dir, target_kind="bin")
    assert any("Usage: dual_crate_bin" in p for p in bin_skel.cli_patterns)


def test_extract_skeleton_include_callees_flag(tmp_path: Path) -> None:
    project_dir = tmp_path / "callee_crate"
    project_dir.mkdir()
    (project_dir / "Cargo.toml").write_text(
        '[package]\nname = "callee_crate"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "callee_crate"\n',
        encoding="utf-8",
    )
    src_dir = project_dir / "src"
    src_dir.mkdir()
    (src_dir / "lib.rs").write_text(
        """fn helper_a() -> i32 { 1 }
fn helper_b() -> i32 { 2 }
pub unsafe extern "C" fn top_func() -> i32 {
    helper_a() + helper_b()
}
""",
        encoding="utf-8",
    )

    extractor = SkeletonExtractor()

    # With include_callees=True (default)
    skel_with_callees = extractor.extract_skeleton(
        project_dir, target_kind="lib", include_callees=True
    )
    top_fn = next(f for f in skel_with_callees.functions if f.name == "top_func")
    assert "helper_a" in top_fn.callees
    assert "helper_b" in top_fn.callees

    # With include_callees=False
    skel_no_callees = extractor.extract_skeleton(
        project_dir, target_kind="lib", include_callees=False
    )
    top_fn_fast = next(f for f in skel_no_callees.functions if f.name == "top_func")
    assert len(top_fn_fast.callees) == 0


def test_iso_c_reserved_identifier_filtering(tmp_path: Path) -> None:
    # Direct helper verification
    assert is_reserved_c_identifier("_IO_FILE") is True
    assert is_reserved_c_identifier("_IO_marker") is True
    assert is_reserved_c_identifier("__va_list_tag") is True
    assert is_reserved_c_identifier("__sigset_t") is True
    assert is_reserved_c_identifier("_ReservedType") is True
    assert is_reserved_c_identifier("Config") is False
    assert is_reserved_c_identifier("node_t") is False
    assert is_reserved_c_identifier("_private_local") is False

    assert references_reserved_c_identifier("_IO_FILE") is True
    assert references_reserved_c_identifier("*mut _IO_FILE") is True
    assert references_reserved_c_identifier("Option<__va_list_tag>") is True
    assert references_reserved_c_identifier("u64") is False
    assert references_reserved_c_identifier("Option<fn(i32) -> i32>") is False

    # AST-level extraction verification
    proj = tmp_path / "c_reserved_proj"
    proj.mkdir()
    (proj / "Cargo.toml").write_text(
        '[package]\nname = "c_reserved_proj"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "c_reserved_proj"\n',
        encoding="utf-8",
    )
    src_dir = proj / "src"
    src_dir.mkdir()
    (src_dir / "lib.rs").write_text(
        """#[repr(C)]
pub struct _ReservedStruct {
    pub a: i32,
}

#[repr(C)]
pub struct ValidStruct {
    pub a: i32,
}

pub enum __ReservedEnum {
    Variant = 1,
}

pub enum ValidEnum {
    Variant = 1,
}

pub const __RESERVED_CONST: i32 = 10;
pub const VALID_CONST: i32 = 20;

pub type ReservedAlias = _IO_FILE;
pub type __AnotherReservedAlias = i32;
pub type ValidAlias = i32;
""",
        encoding="utf-8",
    )

    extractor = SkeletonExtractor()
    skel = extractor.extract_skeleton(proj, target_kind="lib")

    struct_names = {s.name for s in skel.structs}
    enum_names = {e.name for e in skel.enums}
    const_names = {c.name for c in skel.constants}
    alias_names = {a.name for a in skel.type_aliases}

    assert struct_names == {"ValidStruct"}
    assert enum_names == {"ValidEnum"}
    assert const_names == {"VALID_CONST"}
    assert alias_names == {"ValidAlias"}
