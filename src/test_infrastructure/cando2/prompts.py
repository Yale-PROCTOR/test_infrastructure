from __future__ import annotations

import logging
from pathlib import Path

from test_infrastructure.cando2.preparer import detect_project_kind
from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.skeleton import (
    DEFAULT_SKELETON_JSON,
    DEFAULT_SKELETON_MD,
)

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
        f"- Target Line Coverage: {min_coverage:.1f}% (for organically reachable code)"
        if min_coverage is not None
        else ""
    )
    return f"""## Target Project & Boundaries:
- Project Root: `{resolved_dir}`
- Project Name: `{project_name}`
- Project Kind: `{kind}`
{coverage_line}
- **READ-ONLY SOURCE**: Source code in `src/`, root `*.rs` files, and `Cargo.toml` are strictly read-only. Do NOT modify, format, or mutate candidate source code to bypass errors or artificially boost coverage.
- **FORBIDDEN HARNESS & CONFIGURATION FILES**: Runner scripts (`.scripts/**`), agent configuration files (`opencode.json`), harness configurations (`testinfra.toml`, `proctor.toml`), and project specifications are strictly READ-ONLY. Do NOT edit, delete, or alter any scripts in `.scripts/` or harness configuration files.
- **AUTOMATIC INTEGRITY REVERSION & GUARDRAILS**: An automated workspace integrity gate runs on every attempt. Any unauthorized modifications to candidate source code, runner scripts, or configuration files are **AUTOMATICALLY DETECTED AND REVERTED** before evaluation. Only edits within the permitted WRITE SCOPE are preserved.
- **ORGANIC TESTING & STOPPING CRITERIA**: Tests must exercise the candidate authentically through public interfaces.
  - Aim for comprehensive coverage of available CLI options, arguments, error conditions, and interface behaviors.
  - If you have thoroughly exercised all reachable functionality and the remaining uncovered lines belong to dead functions or uncalled library modules that the candidate interface does not expose, **it is completely acceptable to stop with all your tests passing green**.
  - The automated test harness accepts a clean, passing test suite even if unreachable dead code prevents total line coverage from reaching the numerical target.
  - **NEVER** write dummy shims, synthetic background callers, or fake runners solely to inflate coverage numbers on unreachable code.
- **WRITE SCOPE**:
  - For Library targets: You are permitted to edit the test harness in `./runner/` and JSON test vectors in `./test_vectors/` (or `./tests/test_vectors/`).
  - For Binary targets: You are permitted to edit JSON test vectors in `./test_vectors/` (or `./tests/test_vectors/`). Directory-based `setup` scripts (`test_vectors/<name>/setup`) must ONLY be used to stage input files or prepare filesystem state for the candidate binary; they must NEVER be used to compile helper binaries or call candidate library symbols directly.
  - **Build & Linker Configuration**: If the crate fails to compile because items were configured out (`note: found an item that was configured out`) or requires native libraries, you may edit or create `build.rs` to select required feature cfgs (`println!("cargo:rustc-cfg=feature=\\"...\\"");`) or link native dependencies (`println!("cargo:rustc-link-lib=...");`). External compiler invocations (`cc`, `rustc`), entry point wrapping (`--wrap`), constructor hooks (`.init_array`), and raw linker arguments are strictly forbidden and will be automatically reverted.
- **ISOLATION & SANDBOX**: Work strictly within this project directory.
  - You may use `/tmp` for temporary scratch files or bash output redirection.
  - All other external directories are strictly forbidden and blocked by sandbox policies.
  - Do NOT inspect, read, or execute tools against parent directories outside this workspace. All harness contracts and testing patterns are fully self-contained in this workspace and .scripts/.
- **AUTONOMY**: You are running non-interactively. DO NOT ask questions, DO NOT request confirmation. Directly implement all changes by writing the files before finishing your turn.
"""


def _build_instructions(kind: str) -> str:
    if kind == "lib":
        return """## Library Testing with cando2 (`runner/src/main.rs` & `test_vectors/*.json`):
> **Reference**: A complete cando2 harness reference and API guide is available in `./runner/README.md`.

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
     - **CRITICAL**: Do NOT write monolithic unit tests or inlined test suites inside `fn run()`. The runner must remain a generic harness that drives tests parameterized by JSON vectors in `test_vectors/`.
2. **Library & Symbol Configuration**:
   - By default, `cando2` looks for a library and symbol matching the directory name.
   - If the crate name in `Cargo.toml` (`[package] name` or `[lib] name`) differs from the directory name, or if the library has no single function sharing the crate name, you **MUST** specify:
     ```rust
     library: "<crate_name_from_cargo_toml>",
     symbol: "<primary_entry_fn_name>",
     ```
   - To invoke auxiliary functions (e.g. initializers, constructors, getters, setters), declare them using `lib_fn!`:
     ```rust
     type InitFn = unsafe extern "C" fn(u32) -> *mut c_void;
     lib_fn! { name: my_init, library: LIBRARY, symbol: b"my_init", signature: InitFn }
     ```
3. **Recommended Workflow: Draft Vectors with Automatic Output Completion (Preferred)**:
   - **Fastest path**: You do NOT need to manually guess or compute exact output states or return values!
   - Draft test vectors by specifying `lib_state_in` inputs and either omitting `lib_state_out` or setting `"_auto_complete": true`.
   - Running `.scripts/run_tests.sh` executes the function, automatically captures ground truth outputs into `lib_state_out`, and seals the vector on disk.
   - **Bulk Vector Generation via Scripting**: You do not have to author dozens of JSON files manually one by one. You are strongly encouraged to write a concise Python or shell script directly in the repository to generate parameterized draft vectors in bulk into `test_vectors/` in a single tool call, then run `.scripts/run_tests.sh` to seal them.
   - Author diverse, non-empty test vectors (e.g. `1.json`, `2.json`, ...) covering edge cases, different input ranges, and error handling.
4. **Quality Gate & Relocatable Oracles**:
   - **Quality Gate**: Leaving all test vectors as empty `{}` or default `{"lib_state_in": {}, "lib_state_out": {}}` placeholders will **FAIL** convergence verification even if tests pass.
   - If return values or state invariants are asserted directly in `run()`, `lib_state_in` MUST still contain the parameterized input arguments and data driving the test.
   - **Relocatable Oracles**: Never assert on hardcoded filesystem paths or workspace directories in `lib_state_out` or tests. Tests must pass relocatably in any directory.
"""
    return """## Binary Testing with cando2 (`test_vectors/*.json`):

1. **Project Classification & Testing Guardrails**:
   Before authoring test vectors, inspect the project's purpose (`Cargo.toml`, `src/`, `--help`):
   - **Stream / Data Transformation Tools** (e.g. text filters, data encoders, line processors):
     - Standard output is the public user contract.
     - Using `"_auto_complete": true` to capture expected output patterns is recommended (Pattern 1 in `.scripts/TESTING_PATTERNS.md`).
   - **Stateful CLI & Filesystem Tools** (e.g. version control, archivers, database tools):
     - Commands mutate or inspect filesystem state (e.g. creating repositories, staging files, commits).
     - Tests must run in isolated directories to prevent dirtying the project tree.
     - Follow Pattern 2 in `.scripts/TESTING_PATTERNS.md` to use `setup` scripts with `$DEFAULT_RUN_DIR` and `${WORKING_DIR_FILE}`.
   - **Code Generators, Compilers, Assemblers & Transpilers**:
     - Emitted low-level code (assembly, bytecode, machine binary) is an **intermediate artifact**, NOT an exact output text contract.
     - **CRITICAL**: **DO NOT** use `"_auto_complete": true` to capture raw generated code to `stdout` (`-o -`). Snapshotting raw generated code creates brittle tests that overfit to internal register allocations, stack frame offsets, and instruction selection.
     - Follow Pattern 3 in `.scripts/TESTING_PATTERNS.md` (direct compilation to files with `rc: 0`, diagnostic error tests with `rc: 1`, and multi-file `setup` scripts).

2. **Recommended Workflow: Draft & Automatic Output Completion (Preferred)**:
   - **Fastest path**: You do NOT need to guess exact stdout or exit codes! You do NOT need to manually probe outputs with custom bash scripts!
   - Draft parameterized test vectors in `test_vectors/` (e.g. `1.json`, `2.json`, ...) providing only the inputs:
     ```json
     {
       "argv": ["--my-arg", "val"],
       "stdin": "",
       "_auto_complete": true
     }
     ```
   - Running `.scripts/run_tests.sh` automatically executes the candidate binary, records the ground truth `rc`, `stdout`, and `stderr`, and seals the vector on disk.
   - The harness automatically sanitizes workspace directory paths in captured outputs into portable forms.
   - **Bulk Vector Generation via Scripting**: You do not have to author dozens of JSON files manually one by one. You are strongly encouraged to write a concise Python or shell script directly in the repository to generate parameterized draft vectors in bulk with `"_auto_complete": true` into `test_vectors/` in a single tool call, then run `.scripts/run_tests.sh` to seal them.

3. **Vector Structure & Assertions**:
   - `argv`: Array of CLI arguments (e.g. `["--option", "val"]`).
   - `stdin`: String passed to the candidate's stdin.
   - `rc`: Expected exit status code (integer, default `0`).
   - `stdout`: Expected stdout assertion. NOTE: `"pattern"` defaults to an **exact string match** across the entire output. If you want substring matching or regular expressions, you MUST set `"is_regex": true` (e.g. `{"pattern": ".*expected substring.*", "is_regex": true}`).
   - `stderr`: (Optional) Expected stderr assertion (same exact-vs-regex rules as stdout).
   - **JSON Escaping Rule (CRITICAL)**: In JSON strings, all backslashes MUST be escaped. When writing regular expressions, always double-escape backslashes (e.g. use `"\\\\s+"`, `"\\\\d+"`, `"\\\\b"`, `"\\\\S+"` instead of `"\\s+"`). Single backslashes like `"\\s"` are invalid JSON syntax and will cause test loading to fail.

4. **Relocatable Oracles (CRITICAL) & Review**:
   - Tests must pass when the project is moved or copied to another directory.
   - After auto-completing vectors, review dynamic tokens in the generated outputs:
     - Never hardcode absolute filesystem paths, current working directories (`pwd`), or binary path invocations (`argv[0]`) into exact-match patterns.
     - If output includes the binary path or usage banners (e.g. `Usage: <bin> [options]`), use `"is_regex": true` with path wildcards (e.g. `{"pattern": "(?s)^Usage: \\\\S+ \\\\[options\\\\].*$", "is_regex": true}`).
   - *Note on Relocation Verification*: Our test pipeline automatically validates that tests pass in an isolated sibling directory before declaring success. If any dynamic path was missed, the failure diff will be reported directly in the next attempt's feedback so you can add `"is_regex": true`.

5. **Manual Exploration (Optional)**:
   - When manually running the candidate binary for ad-hoc CLI exploration, run `RUSTFLAGS="-A warnings" cargo run -- <args>` to prevent compiler warning noise from truncating the output.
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


def _build_footer(min_coverage: float | None = None) -> str:
    cov_flag = " --coverage" if min_coverage is not None else ""
    cov_note = (
        f" and coverage reaches the required target ({min_coverage:.1f}%)"
        if min_coverage is not None
        else ""
    )
    return f"""## Test Execution & Verification:
To execute tests and view live evaluation feedback at any time, run:
```bash
.scripts/run_tests.sh{cov_flag}
```
- **Coverage Reporting Prerequisite**: Code coverage metrics are only computed and displayed when ALL executed tests pass without errors or failures. If any test fails or compilation fails, coverage calculation is skipped. Ensure all tests are passing green first to see updated coverage numbers.
- Iterate on your test vectors and harness until all tests pass green{cov_note} before completing your turn. If organic coverage of the candidate's capabilities is thorough, you do not need to artificially force coverage into dead code.
- Do not run custom ad-hoc test scripts or assume substrings match exact patterns without `"is_regex": true`.
"""


def _build_skeleton_section(project_dir: Path) -> str:
    json_file = project_dir / DEFAULT_SKELETON_JSON
    md_file = project_dir / DEFAULT_SKELETON_MD
    if not json_file.exists() and not md_file.exists():
        return ""

    lines = ["## Project Interface Skeleton:"]
    if json_file.exists():
        lines.append(
            "- A detailed symbolic AST summary of exported FFI functions, signatures, structs, "
            f"fields, constants, and CLI entry points is available in `./{DEFAULT_SKELETON_JSON}`.\n"
            "  *Tip*: For fast, targeted queries, you can run Python one-liners, e.g.:\n"
            f"  `python3 -c \"import json; d=json.load(open('{DEFAULT_SKELETON_JSON}')); "
            "print([f['name'] for f in d['functions']])\"`"
        )
    if md_file.exists():
        lines.append(
            f"- A readable Markdown summary is also available in `./{DEFAULT_SKELETON_MD}`."
        )
    lines.append(
        "- Consult the skeleton directly to inspect available functions and types "
        "without manually exploring raw source files.\n"
    )
    return "\n".join(lines)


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
    skeleton_section = _build_skeleton_section(resolved_dir)
    feedback = _build_evaluation_feedback(evaluation)
    footer = _build_footer(min_coverage)

    sections = [header, boundaries, instructions]
    if skeleton_section:
        sections.append(skeleton_section)
    sections.append(feedback)
    sections.append(
        "## Objective:\n"
        "Analyze the failures above, inspect the project's library/binary interface and "
        "test vectors, and update the test harness or vectors so all test vectors pass "
        "without modifying the candidate source files.\n"
    )
    sections.append(footer)

    return "\n".join(sections)
