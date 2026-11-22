from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.cando2.runner import Cando2Runner
from test_infrastructure.cando2.ub import DEFAULT_UB_CHECK_TOOLCHAIN
from test_infrastructure.main import main

pytestmark = pytest.mark.slow

# One byte written past a 4-byte block: glibc never notices, so the vector passes
# natively; only AddressSanitizer reports it.
_OVERFLOW = (
    'unsafe extern "C" {\n'
    "    fn malloc(n: usize) -> *mut u8;\n"
    "    fn free(p: *mut u8);\n"
    "}\n"
    "fn touch(past_the_end: bool) {\n"
    "    unsafe {\n"
    "        let p = malloc(4);\n"
    "        // Volatile, or the optimiser drops the unread block altogether.\n"
    "        p.add(if past_the_end { 6 } else { 2 }).write_volatile(1);\n"
    "        free(p);\n"
    "    }\n"
    "}\n"
)

_LIB_RS = _OVERFLOW + (
    "#[unsafe(no_mangle)]\n"
    'pub extern "C" fn overflow(a: i32, b: i32) -> i32 {\n'
    "    touch(a < 0);\n"
    "    a + b\n"
    "}\n"
)

_MAIN_RS = _OVERFLOW + (
    "fn main() {\n"
    "    let arg = std::env::args().nth(1).unwrap_or_default();\n"
    '    touch(arg == "boom");\n'
    '    println!("ok {arg}");\n'
    "}\n"
)

# Rust's own UB checks, both silent in a normal release build: an `i32` addition
# that wraps, and a `copy_nonoverlapping` whose ranges overlap within a stack buffer.
_UB_CHECK_LIB_RS = (
    "#[unsafe(no_mangle)]\n"
    'pub extern "C" fn overflow(a: i32, b: i32) -> i32 {\n'
    "    a + b\n"
    "}\n"
)

_UB_CHECK_MAIN_RS = (
    "fn main() {\n"
    "    let arg = std::env::args().nth(1).unwrap_or_default();\n"
    "    let mut buf = [0u8; 8];\n"
    '    let n = if arg == "boom" { 4 } else { 2 };\n'
    "    unsafe {\n"
    "        let p = buf.as_mut_ptr();\n"
    "        std::ptr::copy_nonoverlapping(p, p.add(2), n);\n"
    "    }\n"
    '    println!("ok {arg}");\n'
    "}\n"
)

_RUNNER_MAIN = (
    "use cando2::*;\n"
    "harness! { state: { a: i32, b: i32, ret: i32 }, "
    'signature: unsafe extern "C" fn(i32, i32) -> i32, '
    "fn run(&mut self) { self.ret = unsafe { (*SYMBOL)(self.a, self.b) }; } }\n"
)


@pytest.fixture(autouse=True)
def needs_the_ub_check_toolchain() -> None:
    if shutil.which("cargo") is None or shutil.which("rustup") is None:
        pytest.skip("needs cargo and rustup")
    if not Cando2Runner().toolchain_available(DEFAULT_UB_CHECK_TOOLCHAIN):
        pytest.skip(f"needs the {DEFAULT_UB_CHECK_TOOLCHAIN} toolchain")


def _project(
    root: Path,
    kind: str,
    vectors: dict[str, dict[str, Any]],
    source: str | None = None,
) -> None:
    (root / "src").mkdir(parents=True)
    (root / "test_vectors").mkdir()
    name = "overflow_lib" if kind == "lib" else "overflow"
    lib = f'\n[lib]\nname = "{name}"\n' if kind == "lib" else ""
    (root / "Cargo.toml").write_text(
        f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2024"\n{lib}',
        encoding="utf-8",
    )
    file, default = ("lib.rs", _LIB_RS) if kind == "lib" else ("main.rs", _MAIN_RS)
    (root / "src" / file).write_text(source or default, encoding="utf-8")
    for vector_name, vector in vectors.items():
        (root / "test_vectors" / f"{vector_name}.json").write_text(
            json.dumps(vector), encoding="utf-8"
        )
    assert (
        main(["setup", "cando2", "--project-dir", str(root), "--target-kind", kind])
        == 0
    )
    if kind == "lib":
        (root / "runner" / "src" / "main.rs").write_text(_RUNNER_MAIN, encoding="utf-8")


def _run(
    project: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, dict[str, Any]]:
    capsys.readouterr()
    rc = main(["run", "--project-dir", str(project), "--json", *extra])
    return rc, json.loads(capsys.readouterr().out)


def _check(
    project: Path,
    capsys: pytest.CaptureFixture[str],
    bad: str,
    source: str,
    reason: str = "AddressSanitizer: heap-buffer-overflow (WRITE of size 1) in ",
    outcome: str = "AddressSanitizer",
    located: bool = True,
) -> None:
    rc, result = _run(project, capsys, "--check-ub")

    # The vectors themselves pass: the overflow changes no output.
    assert rc == 1, result
    assert (result["successes_count"], result["failures_count"]) == (2, 0)
    [ub] = result["verifications"]
    assert ub["kind"] == "ub"
    assert ub["result"]["successes_count"] == 1
    [finding] = ub["result"]["failing_testcases"]
    assert (finding["name"], finding["outcome"]) == (bad, outcome)
    message = finding["message"]
    assert message.startswith(reason), message
    # A failed precondition's frame may carry no line tables: its function only.
    assert (f"(src/{source}:" in message) is located, message

    # The checked build lives apart: a normal run still uses the normal build.
    rc, result = _run(project, capsys)
    assert rc == 0, result
    assert result["verifications"] == []


def test_asan_reports_a_silent_overflow_in_a_lib(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "overflow_lib"
    _project(
        project,
        "lib",
        {
            "fine": {
                "lib_state_in": {"a": 2, "b": 3, "ret": 0},
                "lib_state_out": {"a": 2, "b": 3, "ret": 5},
            },
            "overflow": {
                "lib_state_in": {"a": -1, "b": 3, "ret": 0},
                "lib_state_out": {"a": -1, "b": 3, "ret": 2},
            },
        },
    )
    _check(project, capsys, "overflow", "lib.rs")


def test_asan_reports_a_silent_overflow_in_a_bin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "overflow"
    _project(
        project,
        "bin",
        {
            "fine": {"argv": ["fine"], "stdout": {"pattern": "ok fine\n"}, "rc": 0},
            "boom": {"argv": ["boom"], "stdout": {"pattern": "ok boom\n"}, "rc": 0},
        },
    )
    _check(project, capsys, "boom", "main.rs")


def test_ub_checks_report_a_wrapping_addition_in_a_lib(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "overflow_lib"
    _project(
        project,
        "lib",
        {
            "fine": {
                "lib_state_in": {"a": 2, "b": 3, "ret": 0},
                "lib_state_out": {"a": 2, "b": 3, "ret": 5},
            },
            "wraps": {
                "lib_state_in": {"a": 2147483647, "b": 1, "ret": 0},
                "lib_state_out": {"a": 2147483647, "b": 1, "ret": -2147483648},
            },
        },
        source=_UB_CHECK_LIB_RS,
    )
    _check(
        project,
        capsys,
        "wraps",
        "lib.rs",
        reason="integer overflow: attempt to add with overflow in overflow ",
        outcome="UB check",
    )


def test_ub_checks_report_an_overlapping_copy_in_a_bin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "overflow"
    _project(
        project,
        "bin",
        {
            "fine": {"argv": ["fine"], "stdout": {"pattern": "ok fine\n"}, "rc": 0},
            "boom": {"argv": ["boom"], "stdout": {"pattern": "ok boom\n"}, "rc": 0},
        },
        source=_UB_CHECK_MAIN_RS,
    )
    _check(
        project,
        capsys,
        "boom",
        "main.rs",
        reason="UB check: ptr::copy_nonoverlapping precondition violated in main",
        outcome="UB check",
        located=False,
    )


@pytest.mark.parametrize("kind", ["lib", "bin"])
def test_checked_completion_marks_the_overflowing_draft(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    project = tmp_path / ("overflow_lib" if kind == "lib" else "overflow")
    if kind == "lib":
        drafts = {
            "fine": {
                "_auto_complete": True,
                "lib_state_in": {"a": 2, "b": 3, "ret": 0},
            },
            "overflow": {
                "_auto_complete": True,
                "lib_state_in": {"a": -1, "b": 3, "ret": 0},
            },
        }
        bad, source = "overflow", "lib.rs"
    else:
        drafts = {"fine": {"argv": ["fine"]}, "boom": {"argv": ["boom"]}}
        bad, source = "boom", "main.rs"
    _project(project, kind, drafts)

    rc, result = _run(project, capsys, "--auto-complete", "--check-ub")

    # Natively the overflow changes nothing, so without ASan both would be sealed.
    assert rc == 0, result
    assert (result["successes_count"], result["skipped_count"]) == (1, 1)
    vectors = project / "test_vectors"
    marked = json.loads((vectors / f"{bad}.json").read_text(encoding="utf-8"))
    assert marked["has_ub"].startswith(
        "testinfra: AddressSanitizer: heap-buffer-overflow (WRITE of size 1) in "
    ), marked
    assert f"(src/{source}:" in marked["has_ub"]
    sealed = json.loads((vectors / "fine.json").read_text(encoding="utf-8"))
    assert "has_ub" not in sealed
    assert "_auto_complete" not in sealed
