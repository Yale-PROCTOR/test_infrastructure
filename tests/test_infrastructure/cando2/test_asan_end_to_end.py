from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.cando2.asan import DEFAULT_ASAN_TOOLCHAIN
from test_infrastructure.cando2.runner import Cando2Runner
from test_infrastructure.main import main

pytestmark = pytest.mark.slow

# One byte written past a 4-byte block: glibc never notices, so the vector passes
# natively; only AddressSanitizer reports it (issue #14).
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

_RUNNER_MAIN = (
    "use cando2::*;\n"
    "harness! { state: { a: i32, b: i32, ret: i32 }, "
    'signature: unsafe extern "C" fn(i32, i32) -> i32, '
    "fn run(&mut self) { self.ret = unsafe { (*SYMBOL)(self.a, self.b) }; } }\n"
)


@pytest.fixture(autouse=True)
def needs_the_asan_toolchain() -> None:
    if shutil.which("cargo") is None or shutil.which("rustup") is None:
        pytest.skip("needs cargo and rustup")
    if not Cando2Runner().toolchain_available(DEFAULT_ASAN_TOOLCHAIN):
        pytest.skip(f"needs the {DEFAULT_ASAN_TOOLCHAIN} toolchain")


def _project(root: Path, kind: str, vectors: dict[str, dict[str, Any]]) -> None:
    (root / "src").mkdir(parents=True)
    (root / "test_vectors").mkdir()
    name = "overflow_lib" if kind == "lib" else "overflow"
    lib = f'\n[lib]\nname = "{name}"\n' if kind == "lib" else ""
    (root / "Cargo.toml").write_text(
        f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2024"\n{lib}',
        encoding="utf-8",
    )
    source = ("lib.rs", _LIB_RS) if kind == "lib" else ("main.rs", _MAIN_RS)
    (root / "src" / source[0]).write_text(source[1], encoding="utf-8")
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
    project: Path, capsys: pytest.CaptureFixture[str], bad: str, source: str
) -> None:
    rc, result = _run(project, capsys, "--sanitize", "address")

    # The vectors themselves pass: the overflow changes no output.
    assert rc == 1, result
    assert (result["successes_count"], result["failures_count"]) == (2, 0)
    [asan] = result["verifications"]
    assert asan["kind"] == "asan"
    assert asan["result"]["successes_count"] == 1
    [finding] = asan["result"]["failing_testcases"]
    assert finding["name"] == bad
    message = finding["message"]
    assert message.startswith(
        "AddressSanitizer: heap-buffer-overflow (WRITE of size 1) in "
    ), message
    assert f"(src/{source}:" in message, message

    # The sanitized build lives apart: a normal run still uses the normal build.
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


@pytest.mark.parametrize("kind", ["lib", "bin"])
def test_sanitized_completion_marks_the_overflowing_draft(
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

    rc, result = _run(project, capsys, "--auto-complete", "--sanitize-completion")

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
