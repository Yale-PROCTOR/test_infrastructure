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
        return """## Library Testing with cando2 (`runner/src/main.rs` & `test_vectors/*.json`):
1. **Harness Macro (`harness!`) in `runner/src/main.rs`**:
   - `state: { ... }`: Declare memory state fields corresponding to `test_vectors/*.json` (`lib_state_in` and `lib_state_out`).
     - Use standard Rust / FFI types (`Vec<u8>`, `Vec<i32>`, `c_int`, `usize`, `CString`, etc.).
     - For buffers passed as pointers (`*const T`, `*mut T`), store them as `Vec<T>` in `state`.
     - For return values, declare `returns: <Type>` in `state`.
     - For composite structures, declare them with `state_member! { struct MyType { ... } }` or `#[repr(C)]`.
   - `signature`: Specify the candidate function's exact FFI signature: `unsafe extern "C" fn(...) -> ...`.
   - `fn run(&mut self)`:
     - Invoke the candidate function pointer via `(*SYMBOL)(...)`.
     - Pass slice pointers with `util::vec_as_ptr(&self.buf)` for `*const T` or `util::vec_as_mut_ptr(&mut self.buf)` for `*mut T`.
     - Store output/return value: `self.returns = unsafe { (*SYMBOL)(...) };`.
2. **Optional Overrides**:
   - If the candidate library or symbol name differs from the default, specify `library: "libname"` and/or `symbol: "func_name"`.
   - To invoke auxiliary functions (e.g. constructors/initializers), declare `lib_fn! { name: init_fn, library: LIBRARY, symbol: b"init", signature: ... }`.
3. **Test Vectors (`test_vectors/*.json`)**:
   - Each vector JSON must contain `lib_state_in` (inputs) and `lib_state_out` (expected final state and `returns`).
"""
    return """## Binary Testing with cando2 (`test_vectors/*.json`):
1. **Vector Structure**:
   - `argv`: Array of CLI arguments (e.g. `["--option", "val"]`).
   - `stdin`: String passed to the candidate's stdin.
   - `rc`: Expected exit status code (integer, default `0`).
   - `stdout`: Expected stdout assertion. NOTE: `"pattern"` defaults to an **exact string match** across the entire output. If you want substring matching or regular expressions, you MUST set `"is_regex": true` (e.g. `{"pattern": ".*expected substring.*", "is_regex": true}`).
   - `stderr`: (Optional) Expected stderr assertion (same exact-vs-regex rules as stdout).
2. Author diverse and valid test vector JSON files in `test_vectors/` (e.g. `1.json`, `2.json`, ...).
"""


def _build_evaluation_feedback(evaluation: EvaluationResult) -> str:
    sections: list[str] = [
        "## Previous Evaluation Feedback:",
    ]

    summary_text = evaluation.summary
    if len(summary_text) > 8000:
        summary_text = summary_text[:8000] + "\n... [summary truncated]"
    sections.append(summary_text)

    if evaluation.compiler_errors:
        sections.append("\n### Compiler Errors to Fix:")
        for err in evaluation.compiler_errors:
            sections.append(f"```text\n{err}\n```")

    if evaluation.execution_error:
        err_msg = evaluation.execution_error
        if len(err_msg) > 4000:
            err_msg = err_msg[:4000] + "\n... [error truncated]"
        sections.append(f"\n### Execution Error:\n```text\n{err_msg}\n```")

    if evaluation.failing_testcases:
        sections.append("\n### Failing Test Vector Details:")
        for tc in evaluation.failing_testcases[:8]:
            name = tc.get("name", "unknown")
            msg = tc.get("message") or tc.get("outcome") or "failure"
            diff = tc.get("diff")
            if diff and len(str(diff)) > 1500:
                diff = str(diff)[:1500] + "\n... [diff truncated]"
            sections.append(f"- **Vector `{name}`**: {msg}")
            if diff:
                sections.append(f"  ```diff\n{diff}\n  ```")
        if len(evaluation.failing_testcases) > 8:
            remaining = len(evaluation.failing_testcases) - 8
            sections.append(f"\n... and {remaining} more failing test vector(s).")

    return "\n".join(sections)


def _build_footer() -> str:
    return """## Test Execution & Verification:
To execute tests and view live evaluation feedback at any time, run:
```bash
.scripts/run_tests.sh
```
Iterate on your test vectors and harness until all tests pass before completing your turn.
Do not run custom ad-hoc test scripts or assume substrings match exact patterns without `"is_regex": true`.
"""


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
    footer = _build_footer()

    return f"""{header}
{boundaries}
{instructions}
{feedback}

## Objective:
Analyze the failures above, inspect the project's library/binary interface and test vectors, and update the test harness or vectors so all test vectors pass without modifying the candidate source files.

{footer}"""
