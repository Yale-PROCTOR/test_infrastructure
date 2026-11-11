from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from test_infrastructure.core.models import EvaluationResult, VerificationRun

_WARNING_GUIDANCE: dict[str, str] = {
    "workspace_integrity": (
        "All candidate Rust source code (src/**, root *.rs, Cargo.toml), runner "
        "scripts (.scripts/**), and harness/agent configuration files "
        "(opencode.json, testinfra.toml, etc.) are strictly READ-ONLY. Those "
        "edits were AUTOMATICALLY REVERTED. Test generation must be achieved "
        "exclusively by creating/updating test vectors and harness files, NEVER "
        "by mutating candidate source code or bypassing harness configurations."
    ),
}

_RELOCATION_GUIDANCE: tuple[str, ...] = (
    (
        "The test suite passed in the current workspace, but failed when "
        "relocated to an isolated path."
    ),
    (
        "This indicates that test oracles or harnesses contain hardcoded "
        "absolute filesystem paths, working directory paths (pwd), or "
        "binary path invocations (argv[0])."
    ),
    "",
    "To resolve this:",
    "1. Inspect the failing test case differences below.",
    (
        "2. If the failure is due to a path or usage message containing the "
        'binary name or directory, set `"is_regex": true` in the vector and '
        "replace the hardcoded path with a wildcard (e.g. `\\S+` or `.*`)."
    ),
    "3. Ensure tests do not assert on literal absolute paths.",
)


_MAX_COVERAGE_FILES = 10


def _short_path(filename: str) -> str:
    """`.../rust/src/a.rs` -> `src/a.rs`; other paths keep only the file name."""
    path = filename.replace("\\", "/")
    head, sep, tail = path.rpartition("/src/")
    return f"src/{tail}" if sep and head else path.rsplit("/", 1)[-1]


def _percent(part: object) -> float:
    return float(part.get("percent", 0.0)) if isinstance(part, Mapping) else 0.0


def _render_coverage(summary: Mapping[str, Any]) -> list[str]:
    lines = ["Coverage:"]
    for key, label in (
        ("lines", "Lines:    "),
        ("functions", "Functions:"),
        ("regions", "Regions:  "),
    ):
        part = summary.get(key)
        if isinstance(part, Mapping):
            lines.append(
                f"  {label} {part.get('covered', 0)}/{part.get('count', 0)} "
                f"({float(part.get('percent', 0.0)):.1f}%)"
            )
    incomplete = sorted(
        (
            f
            for f in summary.get("files") or []
            if isinstance(f, Mapping) and _percent(f.get("lines")) < 100.0
        ),
        key=lambda f: (_percent(f.get("lines")), str(f.get("filename", ""))),
    )
    if incomplete:
        lines.append("  Files below 100% (lowest first):")
        for f in incomplete[:_MAX_COVERAGE_FILES]:
            lines.append(
                f"    - {_short_path(str(f.get('filename', '')))}: "
                f"lines {_percent(f.get('lines')):.1f}%, "
                f"functions {_percent(f.get('functions')):.1f}%"
            )
        hidden = len(incomplete) - _MAX_COVERAGE_FILES
        if hidden > 0:
            lines.append(f"    ... and {hidden} more file(s) below 100%")
    return lines


def render_verification(
    run: VerificationRun, advice: Mapping[str, str] | None = None
) -> str:
    """Human text for one verification run, with kind-specific guidance.

    `advice` may map the run's kind to guidance from the strategy.
    """
    if run.result.passed:
        return f"Verification '{run.kind}': passed"
    detail = render_evaluation(run.result)
    if run.kind == "relocation":
        head = ["### Relocation Verification FAILED", *_RELOCATION_GUIDANCE]
        return "\n".join([*head, "", "Failing Details in Relocated Workspace:", detail])
    guidance = (advice or {}).get(run.kind)
    if guidance:
        return f"### Verification '{run.kind}' FAILED\n{guidance}\n\n{detail}"
    return f"### Verification '{run.kind}' FAILED\n{detail}"


def render_evaluation(
    result: EvaluationResult,
    advice: Mapping[str, str] | None = None,
    max_failures: int | None = None,
) -> str:
    """Human text for an evaluation, built from its fields only.

    `advice` maps a warning code, or a verification kind, to guidance text and
    extends the built-in guidance, so strategy-specific advice stays outside
    `core`. `max_failures` bounds the failing-testcase list (the rest is counted,
    not listed).
    """
    guidance = {**_WARNING_GUIDANCE, **(advice or {})}
    lines = [
        "Test Results Summary:",
        f"  Total tests: {result.tests_count}",
        f"  Successes:   {result.successes_count}",
        f"  Failures:    {result.failures_count}",
        f"  Errors:      {result.errors_count}",
        f"  Skipped:     {result.skipped_count}",
    ]
    if result.coverage_summary:
        lines.append("")
        lines.extend(_render_coverage(result.coverage_summary))
    if result.compiler_errors:
        lines.append("\nCompiler Errors:")
        for i, err in enumerate(result.compiler_errors, 1):
            lines.append(f"  {i}) {err}")
    if result.execution_error:
        lines.append(f"\nExecution Error:\n  {result.execution_error}")
    if result.failing_testcases:
        lines.append("\nFailing Testcases:")
        shown = result.failing_testcases[:max_failures]
        for tc in shown:
            desc = tc.get("message") or tc.get("outcome") or "failed"
            lines.append(f"  - {tc.get('name', 'unknown')}: {desc}")
            if tc.get("diff"):
                lines.append(f"    Diff: {tc['diff']}")
            if tc.get("test_vector_path"):
                lines.append(f"    Vector file: {tc['test_vector_path']}")
        hidden = len(result.failing_testcases) - len(shown)
        if hidden > 0:
            lines.append(f"  ... and {hidden} more failing testcase(s).")
    if result.warnings:
        lines.append("\nWarnings:")
        seen: set[str] = set()
        for warning in result.warnings:
            lines.append(f"  - {warning}")
            code = warning.partition(":")[0]
            if code in guidance and code not in seen:
                seen.add(code)
                lines.append(f"    {guidance[code]}")
    for run in result.verifications:
        lines.append("")
        lines.append(render_verification(run, advice))
    return "\n".join(lines)
