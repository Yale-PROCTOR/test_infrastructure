from __future__ import annotations

import json
import os
import shutil
import signal
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.core import process
from test_infrastructure.main import main

pytestmark = pytest.mark.slow

_RUNNER_MAIN = (
    "use cando2::*;\n"
    "harness! { state: { a: i32, b: i32, ret: i32 }, "
    'signature: unsafe extern "C" fn(i32, i32) -> i32, '
    "fn run(&mut self) { self.ret = unsafe { (*SYMBOL)(self.a, self.b) }; } }\n"
)


def _sleepy_lib_project(root: Path, marker: str) -> None:
    """A lib whose `slow` vector sleeps far past the vector timeout."""
    (root / "src").mkdir(parents=True)
    (root / "test_vectors").mkdir()
    (root / "Cargo.toml").write_text(
        '[package]\nname = "sleepy_lib"\nversion = "0.1.0"\nedition = "2021"\n\n'
        '[lib]\nname = "sleepy_lib"\n',
        encoding="utf-8",
    )
    (root / "src" / "lib.rs").write_text(
        "#[no_mangle]\n"
        'pub extern "C" fn sleepy(a: i32, b: i32) -> i32 {\n'
        "    if a < 0 {\n"
        "        std::thread::sleep(std::time::Duration::from_secs(60));\n"
        "    }\n"
        "    a + b\n"
        "}\n",
        encoding="utf-8",
    )
    vectors: dict[str, dict[str, Any]] = {
        "fast": {
            "lib_state_in": {"a": 2, "b": 3, "ret": 0},
            "lib_state_out": {"a": 2, "b": 3, "ret": 5},
        },
        "slow": {
            "env": {"ISSUE10_MARKER": marker},
            "lib_state_in": {"a": -1, "b": 3, "ret": 0},
            "lib_state_out": {"a": -1, "b": 3, "ret": 2},
        },
    }
    for name, vector in vectors.items():
        (root / "test_vectors" / f"{name}.json").write_text(
            json.dumps(vector), encoding="utf-8"
        )


def _processes_with_marker(marker: str) -> list[int]:
    needle = f"ISSUE10_MARKER={marker}".encode()
    found = []
    for proc_dir in Path("/proc").iterdir():
        if not proc_dir.name.isdigit():
            continue
        try:
            environ = (proc_dir / "environ").read_bytes()
        except OSError:
            continue
        if needle in environ.split(b"\0"):
            found.append(int(proc_dir.name))
    return found


def test_timed_out_lib_vector_is_killed_by_the_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A timed-out lib vector's process outlived `run` for hours (issue #10).

    testinfra's own group kill is turned off, so only the runner (procspawn's
    `join_timeout`) can stop the vector.
    """
    if shutil.which("cargo") is None or not Path("/proc/self/environ").exists():
        pytest.skip("needs cargo and /proc")

    def no_group_kill(proc: Any) -> None:
        return None

    monkeypatch.setattr(process, "_kill_process_tree", no_group_kill)
    marker = uuid.uuid4().hex
    project = tmp_path / "sleepy"
    _sleepy_lib_project(project, marker)
    assert (
        main(["setup", "cando2", "--project-dir", str(project), "--target-kind", "lib"])
        == 0
    )
    (project / "runner" / "src" / "main.rs").write_text(_RUNNER_MAIN, encoding="utf-8")
    capsys.readouterr()

    rc = main(["run", "--project-dir", str(project), "--vector-timeout", "2", "--json"])
    result = json.loads(capsys.readouterr().out)

    left: list[int] = []
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        left = _processes_with_marker(marker)
        if not left:
            break
        time.sleep(0.1)
    for pid in left:
        os.kill(pid, signal.SIGKILL)

    assert rc == 1
    assert result["successes_count"] == 1, result
    assert [(f["name"], f["outcome"]) for f in result["failing_testcases"]] == [
        ("slow", "Timeout")
    ]
    assert left == [], f"vector processes left running: {left}"


def test_a_stopped_run_keeps_the_vectors_that_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run stopped part-way dropped every result (issue #11).

    The run's own limit is shortened so it stops while `slow` runs (its vector
    limit is long); cando2's per-vector report keeps `fast`, which ran first.
    """
    if shutil.which("cargo") is None or not Path("/proc/self/environ").exists():
        pytest.skip("needs cargo and /proc")

    from test_infrastructure.cando2 import runner as cando2_runner

    monkeypatch.setattr(cando2_runner, "vector_run_timeout", lambda n, v: 8.0)
    marker = uuid.uuid4().hex
    project = tmp_path / "sleepy"
    _sleepy_lib_project(project, marker)
    assert (
        main(["setup", "cando2", "--project-dir", str(project), "--target-kind", "lib"])
        == 0
    )
    (project / "runner" / "src" / "main.rs").write_text(_RUNNER_MAIN, encoding="utf-8")
    capsys.readouterr()

    rc = main(
        ["run", "--project-dir", str(project), "--vector-timeout", "50", "--json"]
    )
    result = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert result["status"] == "failed", result
    assert result["execution_error"] == ""
    assert result["successes_count"] == 1
    assert [
        (f["name"], f["outcome"], f["message"]) for f in result["failing_testcases"]
    ] == [("slow", "NotRun", "not run: the cando2 run timed out after 8s")]
    assert _processes_with_marker(marker) == []
