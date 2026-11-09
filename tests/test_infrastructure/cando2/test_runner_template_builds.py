from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
import tomlkit

from test_infrastructure.cando2.models import DEFAULT_RUNNER_TOOLCHAIN
from test_infrastructure.cando2.preparer import (
    LOCAL_CANDO2_PATH,
    RUNNER_CARGO_TOML_TEMPLATE,
    RUNNER_MAIN_RS_TEMPLATE,
)
from test_infrastructure.core.process import run_process_isolated

pytestmark = pytest.mark.slow


def _toolchain_available(channel: str) -> bool:
    if shutil.which("cargo") is None or shutil.which("rustup") is None:
        return False
    listed = run_process_isolated(
        ["rustup", "toolchain", "list"], capture_output=True, text=True, check=False
    )
    return any(line.startswith(channel) for line in listed.stdout.splitlines())


def test_lib_runner_template_builds_against_vendored_crate(
    tmp_path: Path,
) -> None:
    """The generated lib runner must build and link against the crate we ship.

    Verifies that the runner scaffold and `harness!` macro expansion compile
    cleanly without compiler errors such as E0382 (partial move).
    """
    if not _toolchain_available(DEFAULT_RUNNER_TOOLCHAIN):
        pytest.skip(f"toolchain {DEFAULT_RUNNER_TOOLCHAIN} is not installed")

    runner = tmp_path / "runner"
    (runner / "src").mkdir(parents=True)
    doc = tomlkit.parse(RUNNER_CARGO_TOML_TEMPLATE.read_text(encoding="utf-8"))
    doc["workspace"] = tomlkit.table()
    doc["dependencies"]["cando2"]["path"] = str(LOCAL_CANDO2_PATH.resolve())  # type: ignore[index]
    (runner / "Cargo.toml").write_text(tomlkit.dumps(doc), encoding="utf-8")
    shutil.copyfile(RUNNER_MAIN_RS_TEMPLATE, runner / "src" / "main.rs")
    (runner / "rust-toolchain.toml").write_text(
        f'[toolchain]\nchannel = "{DEFAULT_RUNNER_TOOLCHAIN}"\n', encoding="utf-8"
    )

    proc = run_process_isolated(
        ["cargo", "build", "--quiet"],
        cwd=runner,
        env={**os.environ, "CARGO_TARGET_DIR": str(tmp_path / "target")},
        capture_output=True,
        text=True,
        timeout_s=900,
        check=False,
    )

    assert "E0382" not in proc.stderr, proc.stderr[-1500:]
    assert proc.returncode == 0, proc.stderr[-1500:]


def test_vendored_cando2_unit_tests_pass(tmp_path: Path) -> None:
    """The vendored cando2 crate must pass its full library unit test suite.

    Exercises test vector deserialization (including descriptive `has_ub` skipping,
    issue #09), output completion, runner harnesses, and reporting.
    """
    if shutil.which("cargo") is None:
        pytest.skip("cargo is not installed")

    proc = run_process_isolated(
        ["cargo", "test", "--quiet", "--lib"],
        cwd=LOCAL_CANDO2_PATH,
        env={**os.environ, "CARGO_TARGET_DIR": str(tmp_path / "target")},
        capture_output=True,
        text=True,
        timeout_s=900,
        check=False,
    )

    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-1500:]
    assert "test result: ok." in proc.stdout, proc.stdout[-1500:]
