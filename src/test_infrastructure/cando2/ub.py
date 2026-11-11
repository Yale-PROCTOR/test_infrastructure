"""Marking test vectors on which the candidate shows undefined behaviour (issue #14).

A draft vector's expected outputs are recorded from the candidate. If the candidate
crashes on it, there is nothing trustworthy to record, so the vector is kept with a
`has_ub` marker (cando2 then skips it) instead of being left to fail or being sealed
with the crash's output. Only testinfra's own markers carry `UB_MARKER_PREFIX`, which
tells them apart from the corpus's and the agent's.
"""

from __future__ import annotations

import json
import logging
import os
import signal
from collections.abc import Mapping
from pathlib import Path
from typing import Any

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
