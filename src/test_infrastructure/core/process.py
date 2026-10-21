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


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill a process and all its descendant processes in its process group."""
    if hasattr(os, "killpg") and hasattr(os, "getpgid"):
        with contextlib.suppress(ProcessLookupError, OSError):
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGKILL)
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
    """Execute a command in a new process group, killing all descendants on timeout.

    Guarantees that on timeout or cancellation, any child worker processes (such
    as those spawned by forking test runners, build scripts, or language servers)
    are terminated via SIGKILL on their process group rather than orphaned.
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

    retcode = proc.poll()
    if check and retcode:
        raise subprocess.CalledProcessError(
            retcode or 1, cmd, output=stdout, stderr=stderr
        )

    return subprocess.CompletedProcess(cmd, retcode or 0, stdout, stderr)
