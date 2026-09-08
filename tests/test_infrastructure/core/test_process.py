from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from test_infrastructure.core.process import run_process_isolated


def test_run_process_isolated_success() -> None:
    code = "import sys; sys.stdout.write('hello'); sys.stderr.write('world')"
    res = run_process_isolated(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert res.stdout == "hello"
    assert res.stderr == "world"


def test_run_process_isolated_nonzero_exit() -> None:
    res = run_process_isolated(
        [sys.executable, "-c", "import sys; sys.exit(42)"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 42


def test_run_process_isolated_check_raises() -> None:
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        run_process_isolated(
            [sys.executable, "-c", "import sys; sys.exit(3)"],
            check=True,
        )
    assert exc_info.value.returncode == 3


def test_run_process_isolated_timeout_kills_process_group() -> None:
    # Forks a child sleeping forever, prints child PID, then parent sleeps
    script = (
        "import os, time, sys\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    time.sleep(30)\n"
        "    sys.exit(0)\n"
        "else:\n"
        "    print(pid, flush=True)\n"
        "    time.sleep(30)\n"
    )

    with pytest.raises(subprocess.TimeoutExpired) as exc_info:
        run_process_isolated(
            [sys.executable, "-c", script],
            timeout_s=0.5,
            text=True,
        )

    # Parse child PID from stdout
    raw_out = exc_info.value.stdout
    assert raw_out is not None
    if isinstance(raw_out, bytes):
        raw_out = raw_out.decode()
    output = raw_out.strip()
    assert output.isdigit()
    child_pid = int(output)

    # Allow tiny delay for OS signal propagation
    time.sleep(0.1)

    # The child process must be dead (sending signal 0 raises ProcessLookupError)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)
