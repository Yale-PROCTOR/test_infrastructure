"""Undefined behaviour in the candidate: detecting it and keeping it out of oracles.

A vector shows UB in one of two ways. Natively, the candidate crashes on it
(`crash_reason`), but only when the UB happens to corrupt something glibc checks. In
the checked build (`check_ub`), AddressSanitizer reports an out-of-bounds access, a
use after free or a double free at the faulty access itself, whatever the heap layout,
and rustc's own UB checks (there is no UBSan for Rust) report a violated unsafe
precondition or an integer overflow (`parse_ub_check`).

A draft vector's expected outputs are recorded from the candidate. If the candidate
shows UB on it, there is nothing trustworthy to record, so the vector is kept with a
`has_ub` marker (cando2 then skips it) instead of being left to fail or being sealed
with the UB's output. Only testinfra's own markers carry `UB_MARKER_PREFIX`, which
tells them apart from the corpus's and the agent's.

This module holds the pure parts: the checked build's toolchain and runtime options,
reading reports, marking vectors, and turning the findings into the `ub`
verification's result. Building and running live in `Cando2Runner`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from test_infrastructure.core.models import EvaluationResult

if TYPE_CHECKING:
    from test_infrastructure.cando2.models import Cando2RunResult

logger = logging.getLogger(__name__)

UB_MARKER_PREFIX = "testinfra: "

_MAX_STDERR_CHARS = 160


def _signal_name(signum: int) -> str:
    try:
        return signal.Signals(signum).name
    except ValueError:
        return f"signal {signum}"


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            line = line.strip()
            if len(line) > _MAX_STDERR_CHARS:
                return line[: _MAX_STDERR_CHARS - 3] + "..."
            return line
    return ""


def crash_reason(result: Mapping[str, Any]) -> str | None:
    """Why a cando2 report entry is a crash, or `None` if it is not one.

    A crash is a death by signal: `SegmentationFault`, or `UnknownFailure` whose wait
    status is a signal other than SIGKILL (timeouts and the OOM killer use it). A Rust
    panic, a non-zero exit code (`exit(1)` is defined behaviour) and a timeout are not.
    """
    outcome = result.get("result")
    if outcome == "SegmentationFault":
        signum = int(signal.SIGSEGV)
    elif outcome == "UnknownFailure":
        wait_status = result.get("wait_status")
        if not isinstance(wait_status, int) or not os.WIFSIGNALED(wait_status):
            return None
        signum = os.WTERMSIG(wait_status)
        if signum == signal.SIGKILL:
            return None
    else:
        return None
    output = result.get("output")
    stderr = output.get("stderr", "") if isinstance(output, Mapping) else ""
    reason = f"crashed with {_signal_name(signum)}"
    first = _first_line(str(stderr))
    return f"{reason}: {first}" if first else reason


def is_draft(data: Mapping[str, Any]) -> bool:
    """Whether completion would record this vector's outputs.

    Mirrors the vendored cando2's `TestVector::should_complete`.
    """
    auto = data.get("_auto_complete", data.get("auto_complete"))
    if auto is not None:
        return bool(auto)
    has_bin_inputs = bool(data.get("argv")) or bool(data.get("stdin"))
    has_lib_inputs = data.get("lib_state_in") is not None
    if has_bin_inputs and all(data.get(k) is None for k in ("rc", "stdout", "stderr")):
        return True
    return has_lib_inputs and data.get("lib_state_out") is None


def is_unmarked_draft(vector_path: Path) -> bool:
    """Whether the vector file is a draft without a `has_ub` (False if unreadable)."""
    try:
        data = json.loads(vector_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and "has_ub" not in data and is_draft(data)


def mark_has_ub(vector_path: Path, reason: str) -> bool:
    """Add a `has_ub` marker to a draft vector; True if the file was changed.

    Everything else in the vector is kept, including `_auto_complete`, so the vector is
    completed as usual if the marker is ever removed and the candidate no longer
    crashes. A vector that is not a draft, or already has a `has_ub`, is left alone:
    its expected outputs did not come from the candidate, so a crash on it is a
    failure to report, not a recording to prevent.
    """
    try:
        data = json.loads(vector_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Could not read %s to mark it has_ub: %s", vector_path, e)
        return False
    if not isinstance(data, dict) or "has_ub" in data or not is_draft(data):
        return False
    data["has_ub"] = f"{UB_MARKER_PREFIX}{reason}"
    vector_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    logger.info("Marked %s has_ub: %s", vector_path, reason)
    return True


# `-Zsanitizer` needs a nightly. Used when the project does not pin one; the corpus
# pins this one, and it is in the proctor image.
DEFAULT_UB_CHECK_TOOLCHAIN = "nightly-2025-11-11"
UB_CHECK_TARGET = "x86_64-unknown-linux-gnu"
# Exit code of a process ASan stopped, distinct from the candidate's own codes.
ASAN_EXIT_CODE = 97
VERIFICATION_KIND = "ub"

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


def ub_check_toolchain(
    project_dir: Path, default: str = DEFAULT_UB_CHECK_TOOLCHAIN
) -> str:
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


# Outcomes of a vector that did not run to its end, so it was not checked all through.
_UNCHECKED_OUTCOMES = frozenset({"Timeout", "NotRun"})
NOT_CHECKED_WARNING_CODE = "ub_not_checked"
_MAX_LISTED = 10


def unchecked_vectors(run: Cando2RunResult) -> list[str]:
    """Vectors that timed out or did not run in the checked build, without a finding."""
    reported = {f.name for f in run.ub_findings}
    return [
        tc.name
        for tc in run.incorrect_testcases
        if tc.outcome in _UNCHECKED_OUTCOMES and tc.name not in reported
    ]


def not_checked_warning(names: list[str], vector_limit_s: float | None) -> str | None:
    """The `ub_not_checked` warning naming `names`, or `None` if there are none."""
    if not names:
        return None
    limit = f" after {vector_limit_s:g}s" if vector_limit_s is not None else ""
    listed = ", ".join(names[:_MAX_LISTED])
    hidden = len(names) - _MAX_LISTED
    more = f", and {hidden} more" if hidden > 0 else ""
    return (
        f"{NOT_CHECKED_WARNING_CODE}: {len(names)} vector(s) were not checked for "
        f"UB (timed out{limit} or did not run): {listed}{more}"
    )


def _finding_outcome(reason: str) -> str:
    """Which check found it: `AddressSanitizer`, or one of rustc's `UB check`s."""
    return "AddressSanitizer" if reason.startswith("AddressSanitizer:") else "UB check"


def ub_evaluation(
    run: Cando2RunResult, vector_limit_s: float | None = None
) -> EvaluationResult:
    """The `ub` verification's result: a vector fails only if it has a UB finding.

    Output mismatches are the primary run's business; here a vector that ran without a
    finding is a success. A vector that timed out (`vector_limit_s` is its limit) or
    did not run was not checked: it is skipped, neither clean nor a finding (a
    failure or error would fail the check, and a timeout is no evidence of UB), and
    the `ub_not_checked` warning names it.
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
        successes_count=ran - len(run.ub_findings) - len(unchecked),
        failures_count=len(run.ub_findings),
        skipped_count=run.skipped + len(unchecked),
        warnings=[warning] if warning else [],
        failing_testcases=[
            {
                "name": f.name,
                "outcome": _finding_outcome(f.reason),
                "message": f.reason,
                "test_vector_path": str(f.test_vector_path),
            }
            for f in run.ub_findings
        ],
    )
