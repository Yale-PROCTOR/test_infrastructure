from __future__ import annotations

import logging
from pathlib import Path

from test_infrastructure.cando2.preparer import (
    detect_project_kind,
)
from test_infrastructure.core.models import EvaluationResult

logger = logging.getLogger(__name__)


def _build_header(attempt: int, kind: str, project_name: str) -> str:
    return f"""# Task: Author and Validate Rust Tests via cando2 (Attempt {attempt})

You are an expert Rust software testing engineer operating in an automated, headless test generation pipeline.
Your goal is to make the automated `cando2` test suite pass completely for the Rust {kind} project `{project_name}`.
"""


def _build_boundaries(
    resolved_dir: Path,
    kind: str,
    project_name: str,
    min_coverage: float | None,
) -> str:
    coverage_line = (
        f"- Target Line Coverage: {min_coverage:.1f}%"
        if min_coverage is not None
        else ""
    )
    return f"""## Target Project & Boundaries:
- Project Root: `{resolved_dir}`
- Project Name: `{project_name}`
- Project Kind: `{kind}`
{coverage_line}
- **READ-ONLY SOURCE**: Source code in `src/` and `Cargo.toml` is strictly read-only. Do NOT modify any files in `src/` or edit `Cargo.toml`.
- **WRITE SCOPE**:
  - For Library targets: You are permitted to edit the test harness in `./runner/` and JSON test vectors in `./test_vectors/` (or `./tests/test_vectors/`).
  - For Binary targets: You are permitted to edit JSON test vectors in `./test_vectors/` (or `./tests/test_vectors/`).
- **ISOLATION & SANDBOX**: Work strictly within this project directory.
  - You may use `/tmp` for temporary scratch files or bash output redirection.
  - All other external directories are strictly forbidden and blocked by sandbox policies.
- **AUTONOMY**: You are running non-interactively. DO NOT ask questions, DO NOT request confirmation. Directly implement all changes by writing the files before finishing your turn.
"""


def _build_instructions(kind: str) -> str:
    if kind == "lib":
        return """## Library Testing with cando2:
- Library tests are driven by a runner harness located in `runner/src/main.rs`.
- The harness dynamically loads the candidate's shared library (`.so`) using `libloading` and invokes the exported symbol with the `harness!` macro.
- Test vectors in `test_vectors/*.json` provide `lib_state_in` and expected `lib_state_out` JSON state objects.
- Ensure the fields and types declared in `state: { ... }` in `runner/src/main.rs` accurately match the candidate function signature and memory layout.
"""
    return """## Binary Testing with cando2:
- Binary tests are executed against the compiled binary target.
- Test vectors in `test_vectors/*.json` specify CLI arguments (`argv`), input piped to stdin (`stdin`), expected exit codes (`rc`), and stdout/stderr assertions (`stdout`, `stderr`).
- Ensure all test vectors reflect valid CLI arguments and expected output streams.
"""


def _build_evaluation_feedback(evaluation: EvaluationResult) -> str:
    sections: list[str] = [
        "## Previous Evaluation Feedback:",
        evaluation.summary,
    ]

    if evaluation.compiler_errors:
        sections.append("\n### Compiler Errors to Fix:")
        for err in evaluation.compiler_errors:
            sections.append(f"```text\n{err}\n```")

    if evaluation.execution_error:
        sections.append(
            f"\n### Execution Error:\n```text\n{evaluation.execution_error}\n```"
        )

    if evaluation.failing_testcases:
        sections.append("\n### Failing Test Vector Details:")
        for tc in evaluation.failing_testcases:
            name = tc.get("name", "unknown")
            msg = tc.get("message") or tc.get("outcome") or "failure"
            diff = tc.get("diff")
            sections.append(f"- **Vector `{name}`**: {msg}")
            if diff:
                sections.append(f"  ```diff\n{diff}\n  ```")

    return "\n".join(sections)


def build_cando2_prompt(
    project_dir: Path,
    evaluation: EvaluationResult,
    attempt: int,
    min_coverage: float | None = None,
) -> str:
    """Builds a complete, context-aware prompt for the agent under cando2 strategy."""
    resolved_dir = project_dir.resolve()
    kind = detect_project_kind(resolved_dir)
    project_name = resolved_dir.name

    header = _build_header(attempt, kind, project_name)
    boundaries = _build_boundaries(resolved_dir, kind, project_name, min_coverage)
    instructions = _build_instructions(kind)
    feedback = _build_evaluation_feedback(evaluation)

    return f"""{header}
{boundaries}
{instructions}
{feedback}

## Objective:
Analyze the failures above, inspect the project's library/binary interface and test vectors, and update the test harness or vectors so all test vectors pass without modifying the candidate source files.
"""
