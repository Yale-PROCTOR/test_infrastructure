from __future__ import annotations

import logging
from importlib import resources
from pathlib import Path

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.rstest.preparer import (
    detect_project_kind,
    get_crate_name,
)

logger = logging.getLogger(__name__)


def _read_resource_text(filename: str) -> str:
    try:
        return (
            resources.files("test_infrastructure.rstest.resources")
            .joinpath(filename)
            .read_text(encoding="utf-8")
        )
    except Exception:
        return ""


def build_rstest_prompt(
    project_dir: Path,
    evaluation: EvaluationResult,
    attempt: int,
    min_coverage: float | None = None,
) -> str:
    """Renders prompt for coding agent to synthesize or fix rstest harness."""
    cargo_toml = project_dir / "Cargo.toml"
    kind = detect_project_kind(cargo_toml, project_dir)
    crate_name = get_crate_name(cargo_toml)
    resolved_dir = project_dir.resolve()

    sections: list[str] = []

    sections.append(f"# Task: Author and Validate Rust Tests (Attempt {attempt})\n")
    sections.append(
        "You are an expert Rust software testing engineer operating in an automated, "
        "headless test generation pipeline. Your goal is to make the automated "
        f"test suite pass completely for the Rust {kind} project `{crate_name}`.\n"
    )

    boundaries = [
        "## Target Project & Boundaries:\n",
        f"- Project Root: `{resolved_dir}`\n",
        f"- Crate Name: `{crate_name}`\n",
        f"- Project Kind: `{kind}`\n",
    ]
    if min_coverage is not None:
        boundaries.append(f"- Target Line Coverage: {min_coverage:.1f}%\n")
    boundaries.extend(
        [
            (
                "- **READ-ONLY SOURCE**: Source code in `src/` and `Cargo.toml` is "
                "strictly read-only. Do NOT modify any files in `src/` or edit "
                "`Cargo.toml`.\n"
            ),
            (
                "- **WRITE SCOPE**: You are ONLY permitted to create and edit files "
                "inside `./tests/` (`tests/int_tests.rs`, `tests/test_vectors/*.json`, "
                "or test helper files).\n"
            ),
            (
                "- **ISOLATION**: Work strictly within this project directory. "
                "Do NOT search, grep, or inspect files outside the project root.\n"
            ),
            (
                "- **AUTONOMY**: You are running non-interactively. DO NOT ask "
                "questions, DO NOT request user confirmation, and DO NOT ask "
                "'Shall I proceed?'. Directly implement all changes by writing the "
                "files before finishing your turn.\n"
            ),
        ]
    )
    sections.append("".join(boundaries))

    if kind == "lib":
        schema_doc = _read_resource_text("test_vector_lib.md")
        sections.append("## Project Type: Library (`lib`)\n")
        sections.append(
            "1. Inspect the source code in `src/` (such as `src/lib.rs` or "
            "`lib.rs`) to understand the exported functions and types.\n"
            "   - **NOTE ON MODULE HIERARCHY**: In C-to-Rust translated crates, "
            "functions and structs are often located under "
            f"`{crate_name}::src::lib::...` or `{crate_name}::src::...` "
            f"rather than at `{crate_name}::...` directly.\n"
            "2. Complete `tests/int_tests.rs`:\n"
            "   - **Declare only needed fields**: `LibState` uses `#[serde(default)]`. "
            "Inspect 1 vector file, declare the fields you actually use (e.g. "
            "`primary_values: Vec<i64>`, `insert_value: i64`, `target_index: usize`, "
            "`size: usize`). Serde automatically ignores all other fields.\n"
            "   - In `test_lib_interface`, instantiate the library object, call the "
            "corresponding library functions with `vector.lib_state_in`, and assert "
            "on `vector.lib_state_out`.\n"
            "3. Create JSON test vectors in `tests/test_vectors/*.json` covering "
            "valid inputs, edge cases, and expected outputs.\n"
            "4. **Direct Unit Tests (`#[test]`)**:\n"
            "   - You can also write direct Rust `#[test]` functions inside "
            "`tests/int_tests.rs` (or `tests/api_tests.rs`) to directly call library "
            "functions (e.g. new, add, remove, filter, sort, iterators) and reach "
            "target coverage quickly.\n"
            "   - **Iterate & Verify**: Run `.scripts/run_tests.sh` early and often "
            "to check compiler errors and test results.\n"
            "   - **Fast & Focused Unit Tests**: Keep unit tests focused on specific "
            "internal functions, branches, edge cases, and helper routines. "
            "Avoid excessively long-running or computationally heavy loops that "
            "might exceed test execution timeouts in debug mode.\n"
        )
        if schema_doc:
            sections.append(f"### Test Vector Schema & Reference:\n{schema_doc}\n")
    else:
        schema_doc = _read_resource_text("test_vector_bin.md")
        sections.append("## Project Type: Executable (`bin`)\n")
        sections.append(
            "1. Inspect the CLI behavior and source code in `src/` (such as "
            "`src/main.rs`).\n"
            "2. Author JSON test vectors in `tests/test_vectors/*.json` specifying "
            "`argv`, `stdin`, `stdout`, `stderr`, and `rc`.\n"
            "3. Ensure `tests/int_tests.rs` runs correctly with "
            "`cargo nextest run`.\n"
        )
        if schema_doc:
            sections.append(f"### Test Vector Schema & Reference:\n{schema_doc}\n")

    # Feedback / Errors from previous evaluation
    if attempt > 1 or not evaluation.passed:
        sections.append("## Current Test Evaluation & Errors to Fix:\n")

        if attempt > 1 and not evaluation.passed:
            sections.append(
                "> **Iterative Refinement**: Your changes from Attempt "
                f"{attempt - 1} remain in place. Inspect the test failure feedback "
                "and compiler errors below to directly fix failing assertions, "
                "syntax errors, or uncovered branches.\n\n"
            )

        if evaluation.compiler_errors:
            sections.append("### Compiler Errors:\n```text\n")
            sections.append("\n".join(evaluation.compiler_errors))
            sections.append("\n```\n")
            sections.append(
                "Please fix the compilation errors in `tests/int_tests.rs`.\n"
            )

        if evaluation.summary:
            sections.append("### Test Failure Feedback:\n```text\n")
            sections.append(evaluation.summary)
            sections.append("\n```\n")

        if evaluation.coverage_summary:
            lines_cov = evaluation.coverage_summary.get("lines", {})
            funcs_cov = evaluation.coverage_summary.get("functions", {})
            l_cov = lines_cov.get("covered", 0)
            l_cnt = lines_cov.get("count", 0)
            l_pct = lines_cov.get("percent", 0.0)
            f_cov = funcs_cov.get("covered", 0)
            f_cnt = funcs_cov.get("count", 0)
            f_pct = funcs_cov.get("percent", 0.0)
            sections.append("### Code Coverage Status:\n")
            sections.append(
                f"- Line Coverage: {l_cov}/{l_cnt} ({l_pct:.1f}%)\n"
                f"- Function Coverage: {f_cov}/{f_cnt} ({f_pct:.1f}%)\n"
            )

        if evaluation.execution_error:
            sections.append(f"### Execution Error:\n{evaluation.execution_error}\n")

        if evaluation.passed and evaluation.tests_count > 0:
            target_str = (
                f"{min_coverage:.1f}%"
                if min_coverage is not None
                else "the required target"
            )
            cov_pct = evaluation.coverage_percent or 0.0
            sections.append(
                f"All existing tests are currently PASSING, but line coverage "
                f"({cov_pct:.1f}%) is below the required target ({target_str}).\n"
                "Inspect `src/` to identify uncovered functions, branches, error "
                "conditions, and input formats. You must author additional test "
                f"vectors in `tests/test_vectors/*.json` to increase line coverage "
                f"to at least {target_str}.\n"
            )
        else:
            sections.append(
                "Review the test feedback above, edit `tests/int_tests.rs` and "
                "`tests/test_vectors/*.json` as needed, and ensure all tests pass.\n"
            )
    else:
        sections.append(
            "Please create the test vectors and complete `tests/int_tests.rs` so that "
            "the test suite passes.\n"
        )

    sections.append(
        "## Test Execution & Verification:\n"
        "To execute tests and view live code coverage at any time, run:\n"
        "```bash\n"
        ".scripts/run_tests.sh --coverage\n"
        "```\n"
        "Iterate on your test vectors and harness until all tests pass and coverage "
        "reaches the required target before completing your turn.\n"
    )

    return "\n".join(sections)
