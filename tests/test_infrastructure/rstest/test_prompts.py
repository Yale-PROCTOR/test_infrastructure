from __future__ import annotations

from pathlib import Path

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.rstest.prompts import build_rstest_prompt


def test_build_rstest_prompt_bin(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        """
[package]
name = "cli_demo"
version = "0.1.0"

[[bin]]
name = "cli_demo"
path = "src/main.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_initial = EvaluationResult(summary="No tests found")
    prompt = build_rstest_prompt(tmp_path, eval_initial, attempt=1)

    assert "Executable (`bin`)" in prompt
    assert "tests/test_vectors/*.json" in prompt
    assert "Relocatable Oracles (CRITICAL)" in prompt
    assert "is_regex" in prompt
    assert "Build & Linker Configuration" in prompt
    assert "cargo:rustc-cfg" in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" in prompt
    assert "JSON Escaping Rule (CRITICAL)" in prompt
    assert "Do NOT inspect, read, or execute tools against parent directories" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "Directory-based `setup` scripts" in prompt


def test_build_rstest_prompt_lib_with_compiler_errors(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        """
[package]
name = "lib_demo"
version = "0.1.0"

[lib]
name = "lib_demo"
path = "src/lib.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    eval_error = EvaluationResult(
        compiler_errors=[
            "error[E0425]: cannot find function `bar` in crate `lib_demo`"
        ],
        summary="compilation failed",
    )
    prompt = build_rstest_prompt(tmp_path, eval_error, attempt=2)

    assert "Library (`lib`)" in prompt
    assert "LibState" in prompt
    assert "error[E0425]" in prompt
    assert "READ-ONLY SOURCE" in prompt
    assert "WRITE SCOPE" in prompt
    assert "AUTONOMY" in prompt
    assert "RELOCATABILITY" in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" in prompt
    assert "JSON Escaping Rule (CRITICAL)" in prompt
    assert "Do NOT inspect, read, or execute tools against parent directories" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "Directory-based `setup` scripts" in prompt


def test_build_rstest_prompt_low_coverage(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        """
[package]
name = "cov_demo"
version = "0.1.0"

[lib]
name = "cov_demo"
path = "src/lib.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    eval_pass_low_cov = EvaluationResult(
        successes_count=5,
        coverage_percent=60.0,
        coverage_summary={
            "lines": {"count": 100, "covered": 60, "percent": 60.0},
            "functions": {"count": 10, "covered": 8, "percent": 80.0},
        },
    )
    prompt = build_rstest_prompt(
        tmp_path,
        eval_pass_low_cov,
        attempt=2,
        min_coverage=80.0,
    )

    assert "Target Line Coverage: 80.0%" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "coverage reaches the required target (80.0%)" in prompt
    assert "All existing tests are currently PASSING" in prompt
    assert "Lines:     60/100 (60.0%)" in prompt
    assert "below the required target (80.0%)" in prompt
    assert "author additional test vectors" in prompt


def _lib_project(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "l"\nversion = "0.1.0"\n\n[lib]\nname = "l"\n'
        'path = "src/lib.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")


def test_feedback_is_rendered_from_the_fields_not_from_summary(tmp_path: Path) -> None:
    _lib_project(tmp_path)
    res = EvaluationResult(
        failures_count=1,
        failing_testcases=[{"name": "t1", "message": "assertion failed"}],
        summary="STALE SUMMARY TEXT",
    )
    prompt = build_rstest_prompt(tmp_path, res, attempt=2)
    assert "STALE SUMMARY TEXT" not in prompt
    assert prompt.count("assertion failed") == 1


def test_integrity_and_relocation_feedback_come_from_the_fields(
    tmp_path: Path,
) -> None:
    from test_infrastructure.core.models import VerificationRun

    _lib_project(tmp_path)
    clone = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "argv0", "diff": "-/a\n+/b"}]
    )
    res = EvaluationResult(
        successes_count=2,
        warnings=["workspace_integrity: reverted read-only files: src/lib.rs"],
        verifications=[VerificationRun(kind="relocation", result=clone)],
    )
    prompt = build_rstest_prompt(tmp_path, res, attempt=2)
    assert "reverted read-only files: src/lib.rs" in prompt
    assert "Relocation Verification FAILED" in prompt
