"""Subprocess execution utilities with process group isolation and cleanup."""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ORIGINAL_SUBPROCESS_RUN = subprocess.run

DETERMINISTIC_ENV_VARS: dict[str, str] = {
    "SOURCE_DATE_EPOCH": "1700000000",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_AUTHOR_NAME": "TestGen Agent",
    "GIT_AUTHOR_EMAIL": "testgen@proctor.local",
    "GIT_COMMITTER_NAME": "TestGen Agent",
    "GIT_COMMITTER_EMAIL": "testgen@proctor.local",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "TZ": "UTC",
    "LC_ALL": "C.UTF-8",
    "LANG": "C.UTF-8",
}


def get_deterministic_env(
    base_env: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build an execution environment populated with determinism variables.

    Ensures that commands generating timestamps, git commits, or locale-dependent
    strings produce reproducible, relocatable outputs.
    """
    env = (base_env if base_env is not None else os.environ).copy()
    env.update(DETERMINISTIC_ENV_VARS)
    if extra_env:
        env.update(extra_env)
    return env


def describe_timeout(exc: subprocess.TimeoutExpired, step: str) -> str:
    """`<step> timed out after <limit>s`."""
    return f"{step} timed out after {exc.timeout:g}s"


# Margin for a vector's process start and report beyond its own limit, and for
# the runner's start-up, in `vector_run_timeout`.
VECTOR_OVERHEAD_S = 15.0
RUN_OVERHEAD_S = 60.0


# How much slower a vector runs under a sanitizer (AddressSanitizer: ~1.5-3x).
SANITIZER_SLOWDOWN = 2.0


def sanitized_vector_timeout(vector_timeout_s: float) -> float:
    """Limit for one vector run against a sanitized build.

    Derived from the vector's own limit, which keeps meaning "how long a vector may
    take": the instrumented build is slower, not the vector (issue #14).
    """
    return vector_timeout_s * SANITIZER_SLOWDOWN


def vector_run_timeout(n_vectors: int, vector_timeout_s: float) -> float:
    """Limit for one run of `n_vectors` vectors, each limited to `vector_timeout_s`.

    Every vector already stops at its own limit, so this only catches a runner
    that hangs; it is derived from the vectors alone and never shorter.
    """
    return max(n_vectors, 1) * (vector_timeout_s + VECTOR_OVERHEAD_S) + RUN_OVERHEAD_S


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill a process and everything left in its process group.

    The command is started with `start_new_session=True`, so its group id is its
    pid. The pid is used directly: once the leader has exited and been reaped,
    `os.getpgid(proc.pid)` fails, but its descendants are still in the group.
    """
    if hasattr(os, "killpg"):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


def run_process_isolated(
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float | None = None,
    capture_output: bool = True,
    text: bool = True,
    check: bool = False,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Execute a command in a new process group and kill the group when it ends.

    Guarantees that on return, timeout or cancellation, any child worker processes
    (such as those spawned by forking test runners, build scripts, or language
    servers) are terminated via SIGKILL on their process group rather than
    orphaned. A process that leaves the group itself (`setsid`) is not reached.
    """
    if subprocess.run is not _ORIGINAL_SUBPROCESS_RUN:
        kwargs_copy = dict(kwargs)
        if timeout_s is not None:
            kwargs_copy["timeout"] = timeout_s
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=capture_output,
            text=text,
            check=check,
            **kwargs_copy,
        )
    stdout_dest = kwargs.pop("stdout", subprocess.PIPE if capture_output else None)
    stderr_dest = kwargs.pop("stderr", subprocess.PIPE if capture_output else None)

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=stdout_dest,
        stderr=stderr_dest,
        text=text,
        start_new_session=True,
        **kwargs,
    )

    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        logger.debug(
            "Process %s timed out after %ss, killing process group",
            cmd[0] if cmd else "unknown",
            timeout_s,
        )
        _kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5.0)
        except Exception:
            stdout, stderr = ("" if text else b"", "" if text else b"")
        raise subprocess.TimeoutExpired(
            cmd, timeout_s or 0.0, output=stdout, stderr=stderr
        ) from exc
    except BaseException:
        _kill_process_tree(proc)
        with contextlib.suppress(Exception):
            proc.wait(timeout=5.0)
        raise

    # Whatever the command left running (e.g. a timed-out cando2 lib vector, or a
    # forking candidate's children) would outlive this call; see issue #10.
    _kill_process_tree(proc)

    retcode = proc.poll()
    if check and retcode:
        raise subprocess.CalledProcessError(
            retcode or 1, cmd, output=stdout, stderr=stderr
        )

    return subprocess.CompletedProcess(cmd, retcode or 0, stdout, stderr)
