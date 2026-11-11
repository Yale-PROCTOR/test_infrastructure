from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from test_infrastructure.core.process import (
    DETERMINISTIC_ENV_VARS,
    describe_timeout,
    get_deterministic_env,
    run_process_isolated,
    sanitized_vector_timeout,
    vector_run_timeout,
)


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


def _left_behind_child_script() -> str:
    """Forks a child that outlives its parent; the parent prints its PID and exits.

    The child closes the captured pipes so `communicate()` returns at once, like a
    procspawn child that writes to temp files.
    """
    return (
        "import os, sys, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    devnull = os.open(os.devnull, os.O_RDWR)\n"
        "    for fd in (0, 1, 2):\n"
        "        os.dup2(devnull, fd)\n"
        "    time.sleep(30)\n"
        "    os._exit(0)\n"
        "print(pid, flush=True)\n"
    )


def _assert_gone(pid: int) -> None:
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, 9)
    pytest.fail(f"process {pid} outlived run_process_isolated")


def test_run_process_isolated_kills_what_is_left_after_a_normal_return() -> None:
    """A timed-out lib vector's process outlived the runner (issue #10)."""
    res = run_process_isolated(
        [sys.executable, "-c", _left_behind_child_script()], text=True
    )

    assert res.returncode == 0
    _assert_gone(int(res.stdout.strip()))


def test_run_process_isolated_kills_what_is_left_after_a_failed_check() -> None:
    script = _left_behind_child_script() + "sys.exit(3)\n"
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        run_process_isolated([sys.executable, "-c", script], text=True, check=True)

    _assert_gone(int(exc_info.value.stdout.strip()))


def test_get_deterministic_env_defaults() -> None:
    env = get_deterministic_env()
    for key, expected_val in DETERMINISTIC_ENV_VARS.items():
        assert env.get(key) == expected_val


def test_get_deterministic_env_git_isolation() -> None:
    env = get_deterministic_env()
    assert env["GIT_AUTHOR_NAME"] == "TestGen Agent"
    assert env["GIT_AUTHOR_EMAIL"] == "testgen@proctor.local"
    assert env["GIT_COMMITTER_NAME"] == "TestGen Agent"
    assert env["GIT_COMMITTER_EMAIL"] == "testgen@proctor.local"
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"


def test_get_deterministic_env_overrides() -> None:
    custom_base = {"MY_VAR": "base", "TZ": "America/New_York"}
    custom_extra = {"TZ": "Europe/London", "NEW_VAR": "extra"}

    # Base env TZ gets replaced by deterministic default unless overridden by extra
    env1 = get_deterministic_env(base_env=custom_base)
    assert env1["MY_VAR"] == "base"
    assert env1["TZ"] == "UTC"

    # Extra env takes final precedence
    env2 = get_deterministic_env(base_env=custom_base, extra_env=custom_extra)
    assert env2["MY_VAR"] == "base"
    assert env2["TZ"] == "Europe/London"
    assert env2["NEW_VAR"] == "extra"


def test_get_deterministic_env_does_not_mutate_os_environ() -> None:
    orig_env = os.environ.copy()
    _ = get_deterministic_env(extra_env={"MUTATION_CHECK": "1"})
    assert "MUTATION_CHECK" not in os.environ
    assert os.environ == orig_env


def test_describe_timeout_names_the_step_and_its_limit() -> None:
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        run_process_isolated(["sleep", "5"], timeout_s=0.2)
    assert describe_timeout(exc.value, "Build") == "Build timed out after 0.2s"


def test_vector_run_timeout_is_derived_from_the_vectors_alone() -> None:
    assert vector_run_timeout(1, 1800.0) == 1800 + 15 + 60
    assert vector_run_timeout(50, 30.0) == 50 * (30 + 15) + 60
    assert vector_run_timeout(0, 30.0) == vector_run_timeout(1, 30.0)


def test_a_sanitized_vector_gets_twice_its_limit() -> None:
    assert sanitized_vector_timeout(60.0) == 120.0
    assert sanitized_vector_timeout(1.5) == 3.0
