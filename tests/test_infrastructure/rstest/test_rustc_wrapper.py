from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from test_infrastructure.rstest.rustc_wrapper import (
    main as wrapper_main,
)
from test_infrastructure.rstest.rustc_wrapper import (
    transform_rustc_args,
)


def test_transform_rustc_args_no_override() -> None:
    args = ["--crate-name", "int_tests", "--extern", "foo=libfoo.rlib"]
    assert transform_rustc_args(args, None, None) == args
    assert transform_rustc_args(args, "foo", None) == args
    assert transform_rustc_args(args, None, "/tmp/libfoo.rlib") == args


def test_transform_rustc_args_space_separated(tmp_path: Path) -> None:
    override_rlib = tmp_path / "override_dir" / "libmycrate.rlib"
    raw_args = [
        "rustc",
        "--crate-name",
        "int_tests",
        "--extern",
        "mycrate=/some/target/debug/deps/libmycrate-12345.rlib",
        "--extern",
        "rstest=/path/to/rstest.rlib",
    ]
    transformed = transform_rustc_args(raw_args, "mycrate", str(override_rlib))

    assert "--extern" in transformed
    idx = transformed.index("--extern")
    assert transformed[idx + 1] == f"mycrate={override_rlib.resolve()}"
    # Verify -L dependency=<override_dir> was appended
    assert "-L" in transformed
    assert f"dependency={override_rlib.parent.resolve()}" in transformed


def test_transform_rustc_args_equal_separated(tmp_path: Path) -> None:
    override_rlib = tmp_path / "override_dir" / "libmycrate.rlib"
    raw_args = [
        "rustc",
        "--crate-name",
        "int_tests",
        "--extern=mycrate=/some/target/debug/deps/libmycrate-12345.rlib",
        "-L",
        f"dependency={override_rlib.parent.resolve()}",
    ]
    transformed = transform_rustc_args(raw_args, "mycrate", str(override_rlib))

    assert f"--extern=mycrate={override_rlib.resolve()}" in transformed
    # Verify no duplicate -L dependency added
    assert transformed.count("-L") == 1


def test_rustc_wrapper_main(monkeypatch, tmp_path: Path) -> None:
    override_rlib = tmp_path / "libdemo.rlib"
    monkeypatch.setenv("TEST_OVERRIDE_CRATE", "demo")
    monkeypatch.setenv("TEST_OVERRIDE_RLIB", str(override_rlib))

    captured_cmd: list[str] = []

    def mock_run(cmd, check):
        captured_cmd.extend(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(subprocess, "run", mock_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "rustc_wrapper.py",
            "rustc",
            "--crate-name",
            "int_tests",
            "--extern",
            "demo=old.rlib",
        ],
    )

    rc = wrapper_main()
    assert rc == 0
    assert captured_cmd[0] == "rustc"
    assert f"demo={override_rlib.resolve()}" in captured_cmd


def test_rustc_wrapper_main_no_args(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["rustc_wrapper.py"])
    rc = wrapper_main()
    assert rc == 1
