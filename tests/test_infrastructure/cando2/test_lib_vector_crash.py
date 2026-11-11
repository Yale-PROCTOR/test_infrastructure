from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.main import main

pytestmark = pytest.mark.slow

_RUNNER_MAIN = (
    "use cando2::*;\n"
    "harness! { state: { a: i32, b: i32, ret: i32 }, "
    'signature: unsafe extern "C" fn(i32, i32) -> i32, '
    "fn run(&mut self) { self.ret = unsafe { (*SYMBOL)(self.a, self.b) }; } }\n"
)

# A negative `a` registers an `atexit` handler that aborts: the call returns, the
# vector's process sends its state back and only then dies, like glibc aborting in
# a later `free` after a heap overflow.
_LIB_RS = (
    'unsafe extern "C" {\n'
    '    fn atexit(cb: extern "C" fn()) -> i32;\n'
    "    fn abort() -> !;\n"
    "}\n"
    'extern "C" fn die() {\n'
    "    unsafe { abort() }\n"
    "}\n"
    "#[unsafe(no_mangle)]\n"
    'pub extern "C" fn crashy(a: i32, b: i32) -> i32 {\n'
    "    if a < 0 {\n"
    "        unsafe { atexit(die) };\n"
    "    }\n"
    "    a + b\n"
    "}\n"
)


def _crashy_lib_project(root: Path, crash_vector: dict[str, Any]) -> None:
    (root / "src").mkdir(parents=True)
    (root / "test_vectors").mkdir()
    (root / "Cargo.toml").write_text(
        '[package]\nname = "crashy_lib"\nversion = "0.1.0"\nedition = "2024"\n\n'
        '[lib]\nname = "crashy_lib"\n',
        encoding="utf-8",
    )
    (root / "src" / "lib.rs").write_text(_LIB_RS, encoding="utf-8")
    vectors: dict[str, dict[str, Any]] = {
        "fine": {
            "lib_state_in": {"a": 2, "b": 3, "ret": 0},
            "lib_state_out": {"a": 2, "b": 3, "ret": 5},
        },
        "crash": crash_vector,
    }
    for name, vector in vectors.items():
        (root / "test_vectors" / f"{name}.json").write_text(
            json.dumps(vector), encoding="utf-8"
        )


def _run(
    project: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, dict[str, Any]]:
    assert (
        main(["setup", "cando2", "--project-dir", str(project), "--target-kind", "lib"])
        == 0
    )
    (project / "runner" / "src" / "main.rs").write_text(_RUNNER_MAIN, encoding="utf-8")
    capsys.readouterr()
    rc = main(["run", "--project-dir", str(project), "--json", *extra])
    return rc, json.loads(capsys.readouterr().out)


@pytest.fixture
def needs_cargo() -> None:
    if shutil.which("cargo") is None:
        pytest.skip("needs cargo")


@pytest.mark.usefixtures("needs_cargo")
def test_a_lib_vector_that_dies_after_returning_its_state_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The state matched, so the crash after it went unnoticed."""
    project = tmp_path / "crashy"
    _crashy_lib_project(
        project,
        {
            "lib_state_in": {"a": -1, "b": 3, "ret": 0},
            "lib_state_out": {"a": -1, "b": 3, "ret": 2},
        },
    )

    rc, result = _run(project, capsys)

    assert rc == 1
    assert result["successes_count"] == 1, result
    [failure] = result["failing_testcases"]
    assert (failure["name"], failure["outcome"]) == ("crash", "UnknownFailure")
    # The raw wait status of a SIGABRT (6), with or without the core-dump bit.
    assert failure["message"].startswith(
        ("Unknown failure (wait_status=6)", "Unknown failure (wait_status=134)")
    ), failure


@pytest.mark.usefixtures("needs_cargo")
def test_completion_marks_a_draft_that_crashes_has_ub(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Completion recorded such a crash's stderr as the expected output.

    Now the draft is not completed but kept, marked `has_ub`, so it is skipped.
    """
    project = tmp_path / "crashy"
    _crashy_lib_project(
        project,
        {"_auto_complete": True, "lib_state_in": {"a": -1, "b": 3, "ret": 0}},
    )

    rc, result = _run(project, capsys, "--auto-complete")

    assert rc == 0, result
    assert (result["successes_count"], result["skipped_count"]) == (1, 1)
    draft = json.loads((project / "test_vectors" / "crash.json").read_text())
    assert draft == {
        "_auto_complete": True,
        "lib_state_in": {"a": -1, "b": 3, "ret": 0},
        "has_ub": "testinfra: crashed with SIGABRT",
    }
    assert result["warnings"] == []
