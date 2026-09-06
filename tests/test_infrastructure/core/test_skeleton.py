from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.skeleton import (
    SkeletonExtractor,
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
    assert not json_path.exists()

    res = WorkspaceManager.ensure_skeleton(sample_rust_lib_project)
    assert res == json_path
    assert json_path.exists()
    assert (sample_rust_lib_project / "SKELETON.md").exists()


def test_workspace_manager_stage_project_creates_skeleton(
    sample_rust_lib_project: Path, tmp_path: Path
) -> None:
    target_dir = tmp_path / "staged_proj"
    WorkspaceManager.stage_project(sample_rust_lib_project, target_dir)

    assert (target_dir / "SKELETON.json").exists()
    assert (target_dir / "SKELETON.md").exists()
    assert "sample_lib" in (target_dir / "SKELETON.json").read_text(encoding="utf-8")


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

    # Generate skeleton
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project)
    prompt_after = build_cando2_prompt(sample_rust_lib_project, eval_res, attempt=1)
    assert "## Project Interface Skeleton:" in prompt_after
    assert "./SKELETON.json" in prompt_after
    assert "./SKELETON.md" in prompt_after


def test_rstest_prompt_points_to_skeleton(sample_rust_lib_project: Path) -> None:
    from test_infrastructure.rstest.prompts import build_rstest_prompt

    eval_res = EvaluationResult(
        passed=False,
        tests_count=1,
        failures_count=1,
        summary="1 test failed",
    )
    WorkspaceManager.ensure_skeleton(sample_rust_lib_project)
    prompt = build_rstest_prompt(sample_rust_lib_project, eval_res, attempt=1)
    assert "## Project Interface Skeleton:" in prompt
    assert "./SKELETON.json" in prompt
    assert "./SKELETON.md" in prompt
