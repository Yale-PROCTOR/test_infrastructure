from __future__ import annotations

from importlib import resources
from pathlib import Path

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.render import render_evaluation
from test_infrastructure.core.skeleton import (
    DEFAULT_SKELETON_JSON,
    DEFAULT_SKELETON_MD,
)
from test_infrastructure.core.text import truncate_middle
from test_infrastructure.rstest.preparer import (
    detect_project_kind,
    get_crate_name,
)


def _read_resource_text(filename: str) -> str:
    return (
        resources.files("test_infrastructure.rstest.resources")
        .joinpath(filename)
        .read_text(encoding="utf-8")
    )


def _build_header(kind: str, crate_name: str) -> str:
    return f"""# Task: Author and Validate Rust Tests

You are an expert Rust software testing engineer operating in an automated, headless test generation pipeline.
Your goal is to make the automated test suite pass completely for the Rust {kind} project `{crate_name}`.
"""


def _build_boundaries(
    resolved_dir: Path,
    kind: str,
    crate_name: str,
    min_coverage: float | None,
) -> str:
    coverage_line = (
        f"- Target Line Coverage: {min_coverage:.1f}% (for organically reachable code)"
        if min_coverage is not None
        else ""
    )
    return f"""## Target Project & Boundaries:
- Project Root: `{resolved_dir}`
- Crate Name: `{crate_name}`
- Project Kind: `{kind}`
{coverage_line}
- **READ-ONLY SOURCE**: Source code in `src/`, root `*.rs` files, and `Cargo.toml` are strictly read-only. Do NOT modify, format, or mutate candidate source code to bypass errors or artificially boost coverage.
- **FORBIDDEN HARNESS & CONFIGURATION FILES**: Runner scripts (`.scripts/**`), agent configuration files (`opencode.json`), harness configurations (`testinfra.toml`, `proctor.toml`), and project specifications are strictly READ-ONLY. Do NOT edit, delete, or alter any scripts in `.scripts/` or harness configuration files.
- **AUTOMATIC INTEGRITY REVERSION & GUARDRAILS**: An integrity gate runs on every attempt: violations of the two rules above are **AUTOMATICALLY DETECTED AND REVERTED** before evaluation. Only edits within the WRITE SCOPE are preserved.
- **WRITE SCOPE**:
  - You are permitted to create and edit files inside `./tests/` (`tests/int_tests.rs`, `tests/test_vectors/*.json`, or test helper files). Directory-based `setup` scripts (`tests/test_vectors/<name>/setup`) must ONLY be used to stage input files or prepare filesystem state for the candidate binary; they must NEVER be used to compile helper binaries or call candidate library symbols directly.
  - **Build & Linker Configuration**: If the crate fails to compile because items were configured out (`note: found an item that was configured out`) or requires native libraries, you may edit or create `build.rs` to select required feature cfgs (`println!("cargo:rustc-cfg=feature=\\"...\\"");`) or link native dependencies (`println!("cargo:rustc-link-lib=...");`). External compiler invocations (`cc`, `rustc`), entry point wrapping (`--wrap`), constructor hooks (`.init_array`), and raw linker arguments are strictly forbidden and will be automatically reverted.
- **ORGANIC TESTING & STOPPING CRITERIA**: Tests must exercise the candidate authentically through public interfaces.
  - Aim for comprehensive coverage of available functions, options, error conditions, and interface behaviors.
  - If you have thoroughly exercised all reachable functionality and the remaining uncovered lines belong to dead code or uncalled modules, **it is completely acceptable to stop with all your tests passing green**: the harness accepts a clean, passing suite even if unreachable dead code prevents reaching the numerical target.
  - **NEVER** write dummy shims, synthetic background callers, or fake runners solely to inflate coverage numbers on unreachable code.
- **ISOLATION & SANDBOX**: Work strictly within this project directory.
  - You may use `/tmp` for temporary scratch files or bash output redirection.
  - All other external directories are strictly forbidden: do not read, search (e.g. `find /`) or modify anything outside this project directory.
  - Do NOT inspect, read, or execute tools against parent directories outside this workspace. All harness contracts and testing patterns are fully self-contained in this workspace and .scripts/.
  - All permanent test suites, JSON test vectors, and harnesses must be created in `./tests/`.
- **RELOCATABILITY**: Never hardcode absolute filesystem paths into tests or expected outputs. All tests and test vectors must pass when the workspace is copied to a new directory.
- **AUTONOMY**: You are running non-interactively. DO NOT ask questions, DO NOT request user confirmation, and DO NOT ask 'Shall I proceed?'. Directly implement all changes by writing the files before finishing your turn.
"""


def _build_lib_instructions(crate_name: str) -> str:
    schema_doc = _read_resource_text("test_vector_lib.md")
    schema_section = f"### Test Vector Schema & Reference:\n{schema_doc}\n"
    return f"""## Project Type: Library (`lib`)

1. Inspect the source code in `src/` (such as `src/lib.rs` or `lib.rs`) to understand exported functions and types.
   - **NOTE ON MODULE HIERARCHY**: In C-to-Rust translated crates, functions and structs are often located under `{crate_name}::src::lib::...` or `{crate_name}::src::...` rather than at `{crate_name}::...` directly.
2. Complete `tests/int_tests.rs`:
   - **Declare only needed fields**: `LibState` uses `#[serde(default)]`. Inspect 1 vector file, declare the fields you actually use (e.g. `primary_values: Vec<i64>`, `insert_value: i64`, `target_index: usize`, `size: usize`). Serde automatically ignores all other fields.
   - In `test_lib_interface`, instantiate the library object, call the corresponding library functions with `vector.lib_state_in`, and assert on `vector.lib_state_out`.
3. Create JSON test vectors in `tests/test_vectors/*.json` covering valid inputs, edge cases, and expected outputs.
   - **Bulk Vector Generation via Scripting**: You do not have to author dozens of JSON files manually one by one. You are strongly encouraged to write a concise Python or shell script directly in the repository to generate parameterized test vectors in bulk into `tests/test_vectors/` in a single tool call.
   - **JSON Escaping Rule (CRITICAL)**: In JSON strings, all backslashes MUST be escaped. When writing regular expressions, always double-escape backslashes (e.g. use `"\\\\s+"`, `"\\\\d+"`, `"\\\\b"`, `"\\\\S+"` instead of `"\\s+"`). Single backslashes like `"\\s"` are invalid JSON syntax and will cause test loading to fail.
   - **Relocatable Oracles (CRITICAL)**: Never assert on hardcoded filesystem paths or workspace directories in `lib_state_out` or tests. Tests must pass relocatably in any directory.
4. **Direct Unit Tests (`#[test]`)**:
   - You can also write direct Rust `#[test]` functions inside `tests/int_tests.rs` (or `tests/api_tests.rs`) to directly call library functions (e.g. new, add, remove, filter, sort, iterators) and reach target coverage quickly.
   - **In-Tree Debugging**: If you need to print debug traces or verify library behavior, author `#[test]` functions directly in `tests/int_tests.rs` with `println!` and execute `cargo nextest run --test int_tests <test_name> --nocapture`.
   - **Iterate & Verify**: Run `.scripts/run_tests.sh` early and often to check compiler errors and test results.
   - **Fast & Focused Unit Tests**: Keep unit tests focused on specific internal functions, branches, edge cases, and helper routines. Avoid excessively long-running or computationally heavy loops that might exceed test execution timeouts in debug mode.

{schema_section}"""


def _build_bin_instructions(crate_name: str) -> str:
    schema_doc = _read_resource_text("test_vector_bin.md")
    schema_section = f"### Test Vector Schema & Reference:\n{schema_doc}\n"
    return f"""## Project Type: Executable (`bin`)

1. Inspect the CLI behavior and source code in `src/` (such as `src/main.rs`).
2. **Initial Test Vectors Setup**: The proc macro `#[files("tests/test_vectors/**/*.json")]` requires at least one `.json` vector file in `tests/test_vectors/` to compile. Start by creating initial JSON test vectors in `tests/test_vectors/*.json` (e.g. `01_help.json`, `02_no_args.json`) or author direct `#[test]` functions in `tests/int_tests.rs`.
3. Author JSON test vectors in `tests/test_vectors/*.json` specifying `argv`, `stdin`, `stdout`, `stderr`, and `rc`.
   - **Bulk Vector Generation via Scripting**: You do not have to author dozens of JSON files manually one by one. You are strongly encouraged to write a concise Python or shell script directly in the repository to generate parameterized test vectors in bulk into `tests/test_vectors/` in a single tool call.
   - **JSON Escaping Rule (CRITICAL)**: In JSON strings, all backslashes MUST be escaped. When writing regular expressions, always double-escape backslashes (e.g. use `"\\\\s+"`, `"\\\\d+"`, `"\\\\b"`, `"\\\\S+"` instead of `"\\s+"`). Single backslashes like `"\\s"` are invalid JSON syntax and will cause test loading to fail.
   - **Relocatable Oracles (CRITICAL)**:
     - Never hardcode absolute filesystem paths, current working directory (`pwd`), or binary path invocations (`argv[0]`) into exact-match patterns.
     - If CLI output prints `argv[0]`, usage banners with binary paths, or file paths, use `"is_regex": true` with path wildcards (e.g. `{{"pattern": "(?s)^Usage: \\\\S+ \\\\[options\\\\].*$", "is_regex": true}}`).
     - *Note on Relocation Verification*: Our test pipeline automatically validates that tests pass in an isolated sibling directory before declaring success.
4. Ensure `tests/int_tests.rs` runs correctly with `cargo nextest run`.
5. **In-Tree Debugging**: If you need to inspect binary behavior, run the binary directly (e.g. `cargo run --bin {crate_name} -- ...`) or run `cargo nextest run --test int_tests <test_name> --nocapture`.
6. **Direct Unit Tests (`#[test]`)**: You can also author direct Rust `#[test]` functions inside `tests/int_tests.rs` calling exported crate functions to reach target coverage quickly.

{schema_section}"""


_MAX_LISTED_FAILURES = 8
_MAX_FEEDBACK_CHARS = 12000


def _is_blank(evaluation: EvaluationResult) -> bool:
    """True for the evaluation of a fresh project: nothing ran, nothing to report."""
    return (
        evaluation.status == "no_tests"
        and not evaluation.warnings
        and not evaluation.verifications
    )


def _build_evaluation_feedback(
    evaluation: EvaluationResult,
    attempt: int,
    min_coverage: float | None,
) -> str:
    if attempt == 1 and _is_blank(evaluation):
        return "Please create the test vectors and complete `tests/int_tests.rs` so that the test suite passes.\n"

    parts: list[str] = []

    if attempt > 1 and not evaluation.passed:
        parts.append(
            f"> **Iterative Refinement**: Your changes from Attempt {attempt - 1} remain in place. Inspect the test failure feedback and compiler errors below to directly fix failing assertions, syntax errors, or uncovered branches.\n\n"
        )

    rendered = render_evaluation(evaluation, max_failures=_MAX_LISTED_FAILURES)
    parts.append(
        f"### Test Evaluation Feedback:\n```text\n"
        f"{truncate_middle(rendered, _MAX_FEEDBACK_CHARS)}\n```\n"
    )

    if evaluation.passed and evaluation.tests_count > 0:
        target_str = (
            f"{min_coverage:.1f}%"
            if min_coverage is not None
            else "the required target"
        )
        cov_pct = evaluation.coverage_percent or 0.0
        parts.append(
            f"All existing tests are currently PASSING, but line coverage ({cov_pct:.1f}%) is below the required target ({target_str}).\n"
            "Inspect `src/` to identify uncovered functions, branches, error conditions, and input formats. "
            f"You must author additional test vectors in `tests/test_vectors/*.json` to increase line coverage to at least {target_str}.\n"
        )
    else:
        parts.append(
            "Fix the failures above, then re-run `.scripts/run_tests.sh` until all tests pass.\n"
        )

    return "".join(parts)


def _build_footer(min_coverage: float | None = None) -> str:
    if min_coverage is None:
        return """## Test Execution & Verification:
To execute tests at any time, run:
```bash
.scripts/run_tests.sh
```
- Iterate on your test vectors and harness until all tests pass green before completing your turn.
- Use `.scripts/run_tests.sh` to run and judge tests; do not run custom ad-hoc test scripts.
"""
    return f"""## Test Execution & Verification:
To execute tests and view live code coverage at any time, run:
```bash
.scripts/run_tests.sh --coverage
```
- **Coverage Reporting Prerequisite**: Code coverage metrics are only computed and displayed when ALL executed tests pass without errors or failures. If any test fails or compilation fails, coverage calculation is skipped. Ensure all tests are passing green first to see updated coverage numbers.
- Coverage details, including per-file figures, are in the `.scripts/run_tests.sh --coverage` output; do not invoke `llvm-cov` or `cargo llvm-cov` directly.
- Iterate on your test vectors and harness until all tests pass green and coverage reaches the required target ({min_coverage:.1f}%) before completing your turn. If organic coverage of the candidate's capabilities is thorough, you do not need to artificially force coverage into dead code.
- Use `.scripts/run_tests.sh` to run and judge tests; do not run custom ad-hoc test scripts.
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

    header = _build_header(kind, crate_name)
    boundaries = _build_boundaries(resolved_dir, kind, crate_name, min_coverage)
    instructions = (
        _build_lib_instructions(crate_name)
        if kind == "lib"
        else _build_bin_instructions(crate_name)
    )
    skeleton_section = _build_skeleton_section(resolved_dir)
    feedback = _build_evaluation_feedback(evaluation, attempt, min_coverage)
    footer = _build_footer(min_coverage)

    sections = [header, boundaries, instructions]
    if skeleton_section:
        sections.append(skeleton_section)
    sections.extend([footer, f"## Attempt {attempt}\n", feedback])

    return "\n".join(sections)
