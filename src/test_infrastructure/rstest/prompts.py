from __future__ import annotations

import logging
from importlib import resources
from pathlib import Path

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.rstest.preparer import detect_project_kind

logger = logging.getLogger("test_infrastructure.rstest.prompts")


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
) -> str:
    """Renders prompt for coding agent to synthesize or fix rstest harness."""
    cargo_toml = project_dir / "Cargo.toml"
    kind = detect_project_kind(cargo_toml, project_dir)

    sections: list[str] = []

    sections.append(f"# Task: Author and Validate Rust Tests (Attempt {attempt})\n")
    sections.append(
        "You are an expert Rust software testing engineer. Your goal is to make "
        f"the automated test suite pass completely for this Rust {kind} project "
        "by authoring test vectors and completing any necessary harness code.\n"
    )

    if kind == "lib":
        schema_doc = _read_resource_text("test_vector_lib.md")
        sections.append("## Project Type: Library (`lib`)\n")
        sections.append(
            "1. Inspect the source code in `src/` (such as `src/lib.rs`) to "
            "understand the exported functions and types.\n"
            "2. Complete `tests/int_tests.rs`:\n"
            "   - Update the `LibState` struct with appropriate fields (or types) "
            "needed for inputs/outputs.\n"
            "   - In `test_lib_interface`, invoke the library functions "
            "directly from the linked crate with data from `vector.lib_state_in` "
            "and assert that `vector.lib_state_out` matches.\n"
            "3. Create JSON test vectors in `tests/test_vectors/*.json` covering "
            "valid inputs, edge cases, and expected outputs.\n"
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

        if evaluation.compiler_errors:
            sections.append("### Compiler Errors:\n```text\n")
            sections.append("\n".join(evaluation.compiler_errors))
            sections.append("\n```\n")
            sections.append(
                "Please fix the compilation errors in `tests/int_tests.rs` or "
                "other files.\n"
            )

        if evaluation.feedback_text:
            sections.append("### Test Failure Feedback:\n```text\n")
            sections.append(evaluation.feedback_text)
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

        sections.append(
            "Review the failures above, edit `tests/int_tests.rs` and "
            "`tests/test_vectors/*.json` as needed, and ensure all tests pass.\n"
        )
    else:
        sections.append(
            "Please create the test vectors and complete `tests/int_tests.rs` so that "
            "`cargo nextest run` succeeds."
        )

    return "\n".join(sections)
