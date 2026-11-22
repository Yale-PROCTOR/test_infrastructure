"""Running test vectors under AddressSanitizer.

A crash only shows the undefined behaviour that happens to corrupt something glibc
checks. AddressSanitizer reports an out-of-bounds access, a use after free or a double
free at the faulty access itself, whatever the heap layout, so its verdict does not
depend on the machine. This module holds the pure parts: which toolchain builds the
sanitized candidate, the runtime options, reading a report, and turning the findings
into a verification result. Building and running live in `Cando2Runner`.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from test_infrastructure.core.models import EvaluationResult

if TYPE_CHECKING:
    from test_infrastructure.cando2.models import Cando2RunResult

# `-Zsanitizer` needs a nightly. Used when the project does not pin one; the corpus
# pins this one, and it is in the proctor image.
DEFAULT_ASAN_TOOLCHAIN = "nightly-2025-11-11"
ASAN_TARGET = "x86_64-unknown-linux-gnu"
# Exit code of a process ASan stopped, distinct from the candidate's own codes.
ASAN_EXIT_CODE = 97
VERIFICATION_KIND = "asan"

# Besides ASan, rustc's own UB checks (there is no UBSan for Rust): the standard
# library's unsafe-precondition checks (`ptr::copy_nonoverlapping` overlap, alignment,
# null, `slice::from_raw_parts`, ...) abort, and integer overflow panics. Translated
# code spells C's unsigned arithmetic as `wrapping_*`, so an overflow of a plain
# operator is C's signed overflow.
CANDIDATE_RUSTFLAGS = "-Zsanitizer=address -Zub-checks=yes -Coverflow-checks=on"
# Line tables give the report a `src/<file>.rs:<line>` for the candidate's frames. Set
# through the profile: cargo strips debug info from a release profile without any,
# whatever RUSTFLAGS ask for.
CANDIDATE_PROFILE_ENV = {"CARGO_PROFILE_RELEASE_DEBUG": "line-tables-only"}
# The ASan runtime is linked into the runner executable; exporting its symbols lets
# the candidate's instrumented `cdylib`, loaded with `dlopen`, resolve `__asan_*`.
RUNNER_RUSTFLAGS = "-Zsanitizer=address -Clink-arg=-Wl,--export-dynamic"


def asan_options(log_prefix: Path) -> str:
    """`ASAN_OPTIONS` for one vector, its report written to `<log_prefix>.<pid>`.

    - `detect_leaks=0`: translated C leaks on many paths; that is not UB.
    - `allocator_may_return_null=1`: a huge `malloc` returns NULL as in C, instead of
      ASan reporting it.
    - `detect_odr_violation=0`: the runner and the candidate both carry Rust's std.
    - the report goes to a file, so the vector's own stderr is unchanged and the
      report survives a candidate that closes stderr.
    """
    return ":".join(
        [
            "detect_leaks=0",
            "halt_on_error=1",
            "allocator_may_return_null=1",
            "detect_odr_violation=0",
            f"exitcode={ASAN_EXIT_CODE}",
            f"log_path={log_prefix}",
        ]
    )


def _pinned_channel(project_dir: Path) -> str | None:
    plain = project_dir / "rust-toolchain"
    toml_file = project_dir / "rust-toolchain.toml"
    for path in (toml_file, plain):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8").strip()
        try:
            channel = tomllib.loads(text).get("toolchain", {}).get("channel")
        except tomllib.TOMLDecodeError:
            channel = text.splitlines()[0].strip() if text else None
        if isinstance(channel, str) and channel:
            return channel
    return None


def asan_toolchain(project_dir: Path, default: str = DEFAULT_ASAN_TOOLCHAIN) -> str:
    """The project's pinned toolchain if it is a nightly, else `default`.

    The runner is built with the same toolchain, so the ASan runtime in the runner and
    the instrumentation in the candidate come from one compiler.
    """
    channel = _pinned_channel(project_dir)
    if channel is not None and channel.startswith("nightly"):
        return channel
    return default


_ERROR_RE = re.compile(r"ERROR: AddressSanitizer: (\S+)")
_ACCESS_RE = re.compile(r"^(READ|WRITE) of size (\d+)", re.MULTILINE)
_FRAME_RE = re.compile(r"^\s*#\d+ 0x[0-9a-f]+ in (\S+)(.*)$")
_HASH_RE = re.compile(r"::h[0-9a-f]{16}$")
_LOCATION_RE = re.compile(r"(\S+\.rs):(\d+)")


def _candidate_frame(report: str, project_dir: Path) -> tuple[str, str | None] | None:
    """The first stack frame in the candidate: its function and `src/...:line`."""
    root = str(project_dir.resolve())
    for line in report.splitlines():
        if line.strip().startswith(("allocated by", "freed by", "previously")):
            break
        match = _FRAME_RE.match(line)
        if match is None or root not in match.group(2):
            continue
        function = _HASH_RE.sub("", match.group(1))
        location = None
        loc = _LOCATION_RE.search(match.group(2))
        if loc is not None:
            path = loc.group(1)
            if path.startswith(root + "/"):
                path = path[len(root) + 1 :]
            location = f"{path}:{loc.group(2)}"
        return function, location
    return None


def parse_asan_report(report: str, project_dir: Path) -> str | None:
    """A one-line reason from an ASan report, or `None` if there is no error in it.

    E.g. `AddressSanitizer: heap-buffer-overflow (WRITE of size 64) in copy_buffer
    (src/cc_deque.rs:654)`.
    """
    error = _ERROR_RE.search(report)
    if error is None:
        return None
    reason = f"AddressSanitizer: {error.group(1)}"
    access = _ACCESS_RE.search(report)
    if access is not None:
        reason += f" ({access.group(1)} of size {access.group(2)})"
    frame = _candidate_frame(report, project_dir)
    if frame is not None:
        function, location = frame
        reason += f" in {function}"
        if location is not None:
            reason += f" ({location})"
    return reason


def read_asan_reports(log_dir: Path, project_dir: Path) -> str | None:
    """The reason from the first ASan report written under `log_dir`, if any."""
    for path in sorted(log_dir.glob("asan.*")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        reason = parse_asan_report(text, project_dir)
        if reason is not None:
            return reason
    return None


# The first panic's location and message. Requiring the `panicked at` line keeps a
# candidate that merely prints these words from being taken for a failed check.
_PANIC_RE = re.compile(
    r"panicked at (?P<location>\S+?):(?P<line>\d+):\d+:\n"
    r"(?:(?P<overflow>attempt to [a-z ]+ with overflow)"
    r"|unsafe precondition\(s\) violated: (?P<function>\S+))"
)
# `   3: cc_deque_new`, optionally followed by `at <path>:<line>:<col>` on the next
# line; with `RUST_BACKTRACE=full` both are on one line, after the address.
_BACKTRACE_FRAME_RE = re.compile(
    r"^\s*\d+:\s+(?:0x[0-9a-f]+ - )?(?P<function>\S.*?)\s*"
    r"(?:\n\s+at (?P<path>\S+?):(?P<line>\d+):\d+)?$",
    re.MULTILINE,
)
# Frames of the panic machinery and the standard library, before the candidate's.
_RUNTIME_PREFIXES = ("core::", "std::", "alloc::", "__rust", "<")


def _project_path(path: str, project_dir: Path) -> str | None:
    """`path` relative to the project, or `None` if it is outside it."""
    root = str(project_dir.resolve())
    if path.startswith(root + "/"):
        return path[len(root) + 1 :]
    if path.startswith("./"):
        return path[2:]
    if not path.startswith("/"):
        return path
    return None


def _backtrace_frame(
    backtrace: str, project_dir: Path
) -> tuple[str, str | None] | None:
    """The candidate's frame that panicked: its function and `src/...:line`.

    The first frame located in the project, or else the first one without a location
    (the candidate's `cdylib` may carry no line tables for it) that is not part of the
    runtime. Frames located outside the project are the standard library's.
    """
    for match in _BACKTRACE_FRAME_RE.finditer(backtrace):
        function = _HASH_RE.sub("", match.group("function"))
        path = match.group("path")
        if path is None:
            if function.startswith(_RUNTIME_PREFIXES):
                continue
            return function, None
        relative = _project_path(path, project_dir)
        if relative is not None:
            return function, f"{relative}:{match.group('line')}"
    return None


def parse_ub_check(stderr: str, project_dir: Path) -> str | None:
    """A one-line reason if the candidate failed one of rustc's UB checks, else `None`.

    E.g. `UB check: ptr::copy_nonoverlapping precondition violated in main_0
    (src/main.rs:3)` or `integer overflow: attempt to add with overflow in
    cc_deque_new (src/cc_deque.rs:92)`. The function comes from the backtrace
    (`RUST_BACKTRACE=1`); an overflow's location is the panic's own.
    """
    panic = _PANIC_RE.search(stderr)
    if panic is None:
        return None
    overflow = panic.group("overflow")
    if overflow is not None:
        reason = f"integer overflow: {overflow}"
    else:
        reason = f"UB check: {panic.group('function')} precondition violated"
    frame = _backtrace_frame(stderr[panic.end() :], project_dir)
    location = None
    if overflow is not None:
        relative = _project_path(panic.group("location"), project_dir)
        if relative is not None:
            location = f"{relative}:{panic.group('line')}"
    if frame is not None:
        function, frame_location = frame
        reason += f" in {function}"
        location = location or frame_location
    if location is not None:
        reason += f" ({location})"
    return reason


# Outcomes of a vector that did not run to its end, so ASan could not check all of it.
_UNCHECKED_OUTCOMES = frozenset({"Timeout", "NotRun"})
NOT_CHECKED_WARNING_CODE = "asan_not_checked"
_MAX_LISTED = 10


def unchecked_vectors(run: Cando2RunResult) -> list[str]:
    """Vectors that timed out or did not run under ASan, without an ASan report."""
    reported = {f.name for f in run.sanitizer_findings}
    return [
        tc.name
        for tc in run.incorrect_testcases
        if tc.outcome in _UNCHECKED_OUTCOMES and tc.name not in reported
    ]


def not_checked_warning(names: list[str], vector_limit_s: float | None) -> str | None:
    """The `asan_not_checked` warning naming `names`, or `None` if there are none."""
    if not names:
        return None
    limit = f" after {vector_limit_s:g}s" if vector_limit_s is not None else ""
    listed = ", ".join(names[:_MAX_LISTED])
    hidden = len(names) - _MAX_LISTED
    more = f", and {hidden} more" if hidden > 0 else ""
    return (
        f"{NOT_CHECKED_WARNING_CODE}: {len(names)} vector(s) were not checked under "
        f"AddressSanitizer (timed out{limit} or did not run): {listed}{more}"
    )


def asan_evaluation(
    run: Cando2RunResult, vector_limit_s: float | None = None
) -> EvaluationResult:
    """The `asan` verification's result: a vector fails only if ASan reported on it.

    Output mismatches are the primary run's business; here a vector that ran without a
    report is a success. A vector that timed out (`vector_limit_s` is its limit) or
    did not run was not checked: it is skipped, neither clean nor a finding (a
    failure or error would fail the check, and a timeout is no evidence of UB), and
    the `asan_not_checked` warning names it.
    """
    if run.execution_error or run.compiler_errors:
        return EvaluationResult(
            compiler_errors=run.compiler_errors,
            execution_error=run.execution_error,
        )
    ran = run.successes + run.failures + run.errors
    unchecked = unchecked_vectors(run)
    warning = not_checked_warning(unchecked, vector_limit_s)
    return EvaluationResult(
        successes_count=ran - len(run.sanitizer_findings) - len(unchecked),
        failures_count=len(run.sanitizer_findings),
        skipped_count=run.skipped + len(unchecked),
        warnings=[warning] if warning else [],
        failing_testcases=[
            {
                "name": f.name,
                "outcome": "AddressSanitizer",
                "message": f.reason,
                "test_vector_path": str(f.test_vector_path),
            }
            for f in run.sanitizer_findings
        ],
    )
