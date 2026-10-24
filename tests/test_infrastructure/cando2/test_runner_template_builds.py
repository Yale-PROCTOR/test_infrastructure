from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import tomlkit

from test_infrastructure.cando2.models import DEFAULT_RUNNER_TOOLCHAIN
from test_infrastructure.cando2.preparer import (
    LOCAL_CANDO2_PATH,
    RUNNER_CARGO_TOML_TEMPLATE,
    RUNNER_MAIN_RS_TEMPLATE,
)

pytestmark = pytest.mark.slow


def _toolchain_available(channel: str) -> bool:
    if shutil.which("cargo") is None or shutil.which("rustup") is None:
        return False
    listed = subprocess.run(
        ["rustup", "toolchain", "list"], capture_output=True, text=True, check=False
    )
    return any(line.startswith(channel) for line in listed.stdout.splitlines())


def test_lib_runner_template_compiles_against_the_vendored_crate(
    tmp_path: Path,
) -> None:
    """The generated lib runner must build against the crate we ship.

    A partial move in the `harness!` macro once made every lib runner fail with
    E0382; nothing else exercised the macro expansion.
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

    proc = subprocess.run(
        ["cargo", "check", "--quiet"],
        cwd=runner,
        env={**os.environ, "CARGO_TARGET_DIR": str(tmp_path / "target")},
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )

    assert "E0382" not in proc.stderr, proc.stderr[-1500:]
    assert proc.returncode == 0, proc.stderr[-1500:]
