from __future__ import annotations

from pathlib import Path

from test_infrastructure.cando2.prompts import (
    build_cando2_prompt,
)
from test_infrastructure.core.models import EvaluationResult


def test_build_cando2_prompt_lib(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_lib"\nversion = "0.1.0"\n\n[lib]\nname = "my_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "runner").mkdir()
    (tmp_path / "runner" / "Cargo.toml").write_text(
        '[package]\nname = "r"\n', encoding="utf-8"
    )

    eval_res = EvaluationResult(
        passed=False,
        tests_count=2,
        failures_count=1,
        summary="1 passed, 1 failed",
        failing_testcases=[
            {
                "name": "vec_1",
                "message": "VectorComparisonFailed",
                "diff": "- 10\n+ 20",
            }
        ],
    )

    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1, min_coverage=80.0)
    assert "# Task: Author and Validate Rust Tests via cando2 (Attempt 1)" in prompt
    assert "Project Kind: `lib`" in prompt
    assert "runner/src/main.rs" in prompt
    assert "1 passed, 1 failed" in prompt
    assert "Vector `vec_1`" in prompt
    assert "- 10" in prompt
    assert "Target Line Coverage: 80.0%" in prompt
    assert ".scripts/run_tests.sh --coverage" in prompt
    assert "coverage reaches the required target (80.0%)" in prompt
    assert "./runner/README.md" in prompt
    assert 'library: "<crate_name_from_cargo_toml>"' in prompt
    assert "lib_fn!" in prompt
    assert "Do NOT write monolithic unit tests" in prompt
    assert "Quality Gate" in prompt
    assert "Automatic Output Completion" in prompt
    assert (
        "Recommended Workflow: Draft Vectors with Automatic Output Completion" in prompt
    )
    assert "Relocatable Oracles" in prompt
    assert "Build & Linker Configuration" in prompt
    assert "cargo:rustc-cfg" in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt


def test_build_cando2_prompt_bin(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "my_bin"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(
        passed=False,
        tests_count=1,
        failures_count=0,
        errors_count=1,
        summary="Compilation failed",
        compiler_errors=["error[E0425]: cannot find value `x`"],
    )

    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=2)
    assert "Project Kind: `bin`" in prompt
    assert "Binary Testing with cando2" in prompt
    assert "Automatic Output Completion" in prompt
    assert (
        "Recommended Workflow: Draft & Automatic Output Completion (Preferred)"
        in prompt
    )
    assert "error[E0425]: cannot find value `x`" in prompt
    assert ".scripts/run_tests.sh\n" in prompt
    assert "--coverage" not in prompt
    assert '`"pattern"` defaults to an **exact string match**' in prompt
    assert '"is_regex": true' in prompt
    assert "Relocatable Oracles (CRITICAL)" in prompt
    assert "Relocation Verification" in prompt
    assert 'RUSTFLAGS="-A warnings" cargo run -- <args>' in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "Directory-based `setup` scripts" in prompt
    assert "JSON Escaping Rule (CRITICAL)" in prompt
    assert "Do NOT inspect, read, or execute tools against parent directories" in prompt


def test_binary_prompt_includes_project_classification_rubric(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(passed=True, tests_count=1, summary="All passed")
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    assert "Project Classification & Testing Guardrails" in prompt
    assert "Stream / Data Transformation" in prompt
    assert "Stateful CLI & Filesystem Tools" in prompt
    assert "Code Generators, Compilers, Assemblers & Transpilers" in prompt


def test_binary_prompt_warns_against_raw_code_auto_complete(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(passed=True, tests_count=1, summary="All passed")
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    assert "DO NOT" in prompt
    assert (
        "intermediate artifact" in prompt
        or "intermediate code" in prompt
        or "intermediate representation" in prompt
    )
    assert "_auto_complete" in prompt


def test_binary_prompt_references_testing_patterns_guide(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(passed=True, tests_count=1, summary="All passed")
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    assert ".scripts/TESTING_PATTERNS.md" in prompt


def test_binary_prompt_has_no_benchmark_specific_names(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(passed=True, tests_count=1, summary="All passed")
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    for prohibited in ["chibicc", "b03", "public-tests", "sphincs", "libgit2"]:
        assert prohibited not in prompt.lower()
