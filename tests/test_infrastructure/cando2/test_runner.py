from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.cando2.models import Cando2RunResult
from test_infrastructure.cando2.runner import (
    Cando2Runner,
    copy_if_changed,
    extract_compiler_errors,
    is_cargo_compiler_override,
    safe_copy_file,
)
from test_infrastructure.core.process import _ORIGINAL_SUBPROCESS_RUN


def test_extract_compiler_errors_json() -> None:
    json_output = (
        '{"reason":"compiler-message","message":{"level":"error",'
        '"rendered":"error: type mismatch"}}\n'
        '{"reason":"compiler-message","message":{"level":"warning",'
        '"rendered":"unused variable"}}\n'
    )
    errors = extract_compiler_errors(json_output)
    assert errors == ["error: type mismatch"]


def test_extract_compiler_errors_fallback_text() -> None:
    raw_output = "error[E0425]: cannot find value `foo` in this scope\nother line"
    errors = extract_compiler_errors(raw_output)
    assert len(errors) == 1
    assert "cannot find value `foo`" in errors[0]


def test_classify_outcome_varieties() -> None:
    assert Cando2Runner._classify_outcome({"result": "Pass"}) == ("success", None)
    assert Cando2Runner._classify_outcome({"result": "NoCompare"}) == ("success", None)
    assert Cando2Runner._classify_outcome({"result": "Skip"}) == ("skipped", None)
    assert Cando2Runner._classify_outcome({"result": "Timeout"}) == (
        "failure",
        "Timeout",
    )

    fail_res = {"result": "VectorComparisonFailed", "diff": "Expected 1 got 2"}
    assert Cando2Runner._classify_outcome(fail_res) == ("failure", "Expected 1 got 2")

    panic_res = {
        "result": "Panic",
        "output": {"stdout": "", "stderr": "panicked at main.rs:10"},
    }
    bucket, msg = Cando2Runner._classify_outcome(panic_res)
    assert bucket == "failure"
    assert "panicked at main.rs:10" in str(msg)


def test_runner_build_project_success(tmp_path: Path, monkeypatch) -> None:
    runner = Cando2Runner()
    target_dir = tmp_path / "target"
    captured_env: dict[str, str] = {}

    def mock_run(*args, **kwargs):
        captured_env.update(kwargs.get("env") or {})
        return subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout="", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", mock_run)
    ok, errors, err_msg = runner.build_project(tmp_path, target_dir, timeout_s=10.0)
    assert ok is True
    assert errors == []
    assert err_msg == ""
    assert captured_env.get("SOURCE_DATE_EPOCH") == "1700000000"
    assert captured_env.get("TZ") == "UTC"


def test_runner_build_project_failure(tmp_path: Path, monkeypatch) -> None:
    runner = Cando2Runner()
    target_dir = tmp_path / "target"

    err_json = (
        '{"reason":"compiler-message","message":{"level":"error",'
        '"rendered":"syntax error"}}\n'
    )

    def mock_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0], returncode=101, stdout=err_json, stderr="error"
        )

    monkeypatch.setattr(subprocess, "run", mock_run)
    ok, errors, err_msg = runner.build_project(tmp_path, target_dir, timeout_s=10.0)
    assert ok is False
    assert errors == ["syntax error"]
    assert "error" in err_msg


def test_runner_run_tests_success(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )
    (vectors_dir / "2.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )

    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    runner = Cando2Runner()

    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)

    def mock_run_cando(cmd, *args, **kwargs):
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        report_data = {
            "1.json": {"result": "Pass"},
            "2.json": {"result": "VectorComparisonFailed", "diff": "mismatch"},
        }
        rep_path.write_text(json.dumps(report_data), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 2
    assert res.successes == 1
    assert res.failures == 1
    assert len(res.incorrect_testcases) == 1
    assert res.incorrect_testcases[0].name == "2"
    # The diff is carried once, in `message`; `diff` is not duplicated.
    assert res.incorrect_testcases[0].message == "mismatch"
    assert res.incorrect_testcases[0].diff is None
    assert not (tmp_path / ".cando2_lib_report.json").exists()


@pytest.mark.parametrize(
    ("collect_coverage", "build_target"),
    [(False, "target"), (True, "target/llvm-cov-target")],
)
def test_run_tests_reports_into_its_own_dir_next_to_the_build(
    tmp_path: Path, monkeypatch, collect_coverage: bool, build_target: str
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[[bin]]\nname = "driver"\n'
        'path = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text('{"argv": [], "rc": 0}', encoding="utf-8")

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    monkeypatch.setattr(runner, "build_binrunner", lambda *args, **kwargs: tmp_path)
    monkeypatch.setattr(runner, "_get_llvm_cov_env", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "_collect_coverage", lambda *args, **kwargs: None)

    outputs: list[Path] = []

    def mock_run_cando(cmd, *args, **kwargs):
        report = Path(cmd[cmd.index("--output") + 1])
        outputs.append(report)
        report.write_text(json.dumps({"1.json": {"result": "Pass"}}), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    for _ in range(2):
        res = runner.run_tests(
            tmp_path, timeout_s=10.0, collect_coverage=collect_coverage
        )
        assert res.successes == 1

    first, second = outputs
    assert first != second
    for report in outputs:
        assert report.parent.parent == tmp_path / build_target / "cando2"
        assert not report.parent.exists()
    assert not list(tmp_path.glob(".cando2_*_report.json"))


@pytest.mark.parametrize(
    ("given_target", "collect_coverage", "build_target"),
    [
        (None, False, "target"),
        (None, True, "target/llvm-cov-target"),
        ("elsewhere", False, "elsewhere"),
        ("elsewhere", True, "elsewhere/llvm-cov-target"),
    ],
)
def test_run_tests_builds_and_loads_the_candidate_in_the_target_dir(
    tmp_path: Path,
    monkeypatch,
    given_target: str | None,
    collect_coverage: bool,
    build_target: str,
) -> None:
    project = tmp_path / "project"
    (project / "test_vectors").mkdir(parents=True)
    (project / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    (project / "test_vectors" / "1.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )
    (project / "runner").mkdir()
    (project / "runner" / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n', encoding="utf-8"
    )

    built_into: list[Path] = []

    def fake_build(project_dir, target_dir, *args, **kwargs):
        built_into.append(target_dir)
        (target_dir / "release").mkdir(parents=True, exist_ok=True)
        (target_dir / "release" / "libdemo.so").write_text("so", encoding="utf-8")
        return True, [], ""

    runner = Cando2Runner(target_dir=tmp_path / given_target if given_target else None)
    monkeypatch.setattr(runner, "build_project", fake_build)
    monkeypatch.setattr(runner, "build_custom_runner", lambda *a, **k: tmp_path)
    monkeypatch.setattr(runner, "_get_llvm_cov_env", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_collect_coverage", lambda *a, **k: None)

    commands: list[list[str]] = []

    def mock_run_cando(cmd, *args, **kwargs):
        commands.append(cmd)
        report = Path(cmd[cmd.index("--output") + 1])
        report.write_text(json.dumps({"1.json": {"result": "Pass"}}), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(project, timeout_s=10.0, collect_coverage=collect_coverage)
    assert res.successes == 1

    base = project if given_target is None else tmp_path
    expected_build = base / build_target
    assert built_into == [expected_build]
    (cmd,) = commands
    assert cmd[cmd.index("--rust-build-dir") + 1] == str(expected_build / "release")
    # The library aliases sit next to the build the runner loads.
    assert (expected_build / "release" / "librust.so").exists()
    if given_target is not None:
        assert not (project / "target").exists()
    elif collect_coverage:
        # Nothing is copied back into the default build any more.
        assert not (project / "target" / "release").exists()


def test_run_tests_puts_an_override_in_the_target_dir(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    (project / "test_vectors").mkdir(parents=True)
    (project / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (project / "test_vectors" / "1.json").write_text(
        '{"argv": [], "rc": 0}', encoding="utf-8"
    )
    fake_bin = tmp_path / "custom_driver"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    target = tmp_path / "other_target"
    runner = Cando2Runner(bin_override=fake_bin, target_dir=target)
    monkeypatch.setattr(runner, "build_binrunner", lambda *a, **k: tmp_path)

    commands: list[list[str]] = []

    def mock_run_cando(cmd, *args, **kwargs):
        commands.append(cmd)
        report = Path(cmd[cmd.index("--output") + 1])
        report.write_text(json.dumps({"1.json": {"result": "Pass"}}), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(project, timeout_s=10.0)
    assert res.successes == 1
    assert (target / "release" / "driver").exists()
    assert not (project / "target").exists()
    (cmd,) = commands
    assert cmd[cmd.index("--rust-build-dir") + 1] == str(target / "release")


def test_llvm_cov_runs_in_the_target_dir(tmp_path: Path, monkeypatch) -> None:
    seen_envs: list[dict[str, str]] = []

    def mock_run(cmd, *args, **kwargs):
        seen_envs.append(kwargs.get("env") or {})
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")

    monkeypatch.setattr(shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(subprocess, "run", mock_run)
    target = tmp_path / "other_target"

    Cando2Runner._get_llvm_cov_env(tmp_path, target)
    Cando2Runner._collect_coverage(tmp_path, target, timeout_s=10.0)

    assert [env.get("CARGO_TARGET_DIR") for env in seen_envs] == [str(target)] * 2


def test_runner_run_tests_with_coverage(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )

    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)
    monkeypatch.setattr(
        runner,
        "_get_llvm_cov_env",
        lambda *args, **kwargs: {"LLVM_PROFILE_FILE": "test.profraw"},
    )

    from test_infrastructure.core.coverage import CoverageItem, CoverageSummary

    mock_cov = CoverageSummary(lines=CoverageItem(count=10, covered=9, percent=90.0))
    monkeypatch.setattr(runner, "_collect_coverage", lambda *args, **kwargs: mock_cov)

    def mock_run_cando(cmd, *args, **kwargs):
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        report_data = {
            "1.json": {"result": "Pass"},
        }
        rep_path.write_text(json.dumps(report_data), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(tmp_path, timeout_s=10.0, collect_coverage=True)
    assert res.tests == 1
    assert res.successes == 1
    assert res.ok is True
    assert res.coverage_percent == 90.0
    assert res.coverage is not None
    assert res.coverage.lines.percent == 90.0


def test_runner_run_tests_with_bin_override(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text('{"argv": [], "rc": 0}', encoding="utf-8")

    fake_bin = tmp_path / "custom_driver"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    runner = Cando2Runner(bin_override=fake_bin)
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    def mock_run_cando(cmd, *args, **kwargs):
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        report_data = {"1.json": {"result": "Pass"}}
        rep_path.write_text(json.dumps(report_data), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.successes == 1
    assert res.ok is True
    assert (tmp_path / "target" / "release" / "driver").exists()


def test_runner_run_tests_passes_bin_name_flag(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_tool"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "my_tool"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text('{"argv": [], "rc": 0}', encoding="utf-8")

    target_release = tmp_path / "target" / "release"
    target_release.mkdir(parents=True)
    custom_bin = target_release / "my_tool"
    custom_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    custom_bin.chmod(0o755)

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    captured_cmds: list[list[str]] = []

    def mock_run_cando(cmd, *args, **kwargs):
        captured_cmds.append(cmd)
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        report_data = {"1.json": {"result": "Pass"}}
        rep_path.write_text(json.dumps(report_data), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.ok is True
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--rust-root-dir" in cmd
    rust_idx = cmd.index("--rust-root-dir")
    assert cmd[rust_idx + 1] == str(tmp_path.resolve())
    assert "--test-vectors-dir" in cmd
    vec_idx = cmd.index("--test-vectors-dir")
    assert cmd[vec_idx + 1] == str((tmp_path / "test_vectors").resolve())
    assert "--test-root-dir" not in cmd
    assert "bin" in cmd
    bin_idx = cmd.index("bin")
    assert cmd[bin_idx + 1] == "-n"
    assert cmd[bin_idx + 2] == "my_tool"


def test_runner_run_tests_with_lib_override(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text('{"lib_state_in": {}}', encoding="utf-8")

    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    fake_lib = tmp_path / "libdemo.so"
    fake_lib.touch()

    runner = Cando2Runner(lib_override=fake_lib)
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)

    def mock_run_cando(cmd, *args, **kwargs):
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        report_data = {"1.json": {"result": "Pass"}}
        rep_path.write_text(json.dumps(report_data), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.successes == 1
    assert res.ok is True
    assert (tmp_path / "target" / "release" / "libdemo.so").exists()


def test_runner_run_tests_hierarchical_with_setup_script(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    (tmp_path / "target" / "release").mkdir(parents=True)
    driver_bin = tmp_path / "target" / "release" / "driver"
    driver_bin.touch(mode=0o755)

    vec_dir_a = tmp_path / "test_vectors" / "test_a"
    vec_dir_a.mkdir(parents=True)
    (vec_dir_a / "cando_vector.json").write_text(
        '{"argv": ["-a"], "rc": 0}', encoding="utf-8"
    )
    captured_setup_info = tmp_path / "captured_setup.txt"
    setup_a = vec_dir_a / "setup"
    setup_a.write_text(
        f"#!/bin/sh\n"
        f'echo "$DEFAULT_RUN_DIR" > "$WORKING_DIR_FILE"\n'
        f'echo "$CANDO_CANDIDATE_BIN" > "{captured_setup_info}"\n'
        f'echo "$PROJECT_DIR" >> "{captured_setup_info}"\n',
        encoding="utf-8",
    )

    vec_dir_b = tmp_path / "test_vectors" / "test_b"
    vec_dir_b.mkdir(parents=True)
    (vec_dir_b / "cando_vector.json").write_text(
        '{"argv": ["-b"], "rc": 0}', encoding="utf-8"
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    executed_vectors = []

    def mock_run_cmd(cmd, *args, **kwargs):
        if cmd[0] == "sh":
            return _ORIGINAL_SUBPROCESS_RUN(cmd, *args, **kwargs)
        if "-v" in cmd:
            v_idx = cmd.index("-v") + 1
            executed_vectors.append(cmd[v_idx])
            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            rep_path.write_text(
                json.dumps({cmd[v_idx]: {"result": "Pass"}}),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 2
    assert res.successes == 2
    assert res.ok is True
    assert "test_a/cando_vector.json" in executed_vectors
    assert "test_b/cando_vector.json" in executed_vectors

    setup_lines = captured_setup_info.read_text(encoding="utf-8").splitlines()
    assert setup_lines[0] == str(driver_bin.resolve())
    assert setup_lines[1] == str(tmp_path.resolve())


def test_runner_hierarchical_setup_inherits_coverage_env(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    (tmp_path / "target" / "release").mkdir(parents=True)
    driver_bin = tmp_path / "target" / "release" / "driver"
    driver_bin.touch(mode=0o755)

    vec_dir_a = tmp_path / "test_vectors" / "test_cov_setup"
    vec_dir_a.mkdir(parents=True)
    (vec_dir_a / "cando_vector.json").write_text(
        '{"argv": ["-a"], "rc": 0}', encoding="utf-8"
    )
    captured_setup_info = tmp_path / "captured_setup_cov.txt"
    setup_a = vec_dir_a / "setup"
    setup_a.write_text(
        "#!/bin/sh\n"
        'echo "$DEFAULT_RUN_DIR" > "$WORKING_DIR_FILE"\n'
        f'echo "$LLVM_PROFILE_FILE" > "{captured_setup_info}"\n',
        encoding="utf-8",
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )
    monkeypatch.setattr(
        runner,
        "_get_llvm_cov_env",
        lambda *args, **kwargs: {"LLVM_PROFILE_FILE": "/tmp/isolated/%p-%m.profraw"},
    )
    monkeypatch.setattr(
        runner,
        "_collect_coverage",
        lambda *args, **kwargs: None,
    )

    def mock_run_cmd(cmd, *args, **kwargs):
        if cmd[0] == "sh":
            return _ORIGINAL_SUBPROCESS_RUN(cmd, *args, **kwargs)
        if "-v" in cmd:
            v_idx = cmd.index("-v") + 1
            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            rep_path.write_text(
                json.dumps({cmd[v_idx]: {"result": "Pass"}}),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0, collect_coverage=True)
    assert res.tests == 1
    assert res.successes == 1

    setup_content = captured_setup_info.read_text(encoding="utf-8").strip()
    assert setup_content == "/tmp/isolated/%p-%m.profraw"


def test_runner_run_tests_auto_stages_resources_without_setup(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    vec_dir = tmp_path / "test_vectors" / "test_res"
    res_dir = vec_dir / "resources"
    (res_dir / "inc").mkdir(parents=True)
    (res_dir / "inc" / "header.h").write_text("#define TEST 1\n", encoding="utf-8")
    (res_dir / "data.txt").write_text("hello\n", encoding="utf-8")
    (vec_dir / "cando_vector.json").write_text(
        '{"argv": ["-I."], "rc": 0}', encoding="utf-8"
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    captured_cwd: Path | None = None

    def mock_run_cmd(cmd, *args, **kwargs):
        nonlocal captured_cwd
        if "-v" in cmd:
            cwd_raw = kwargs.get("cwd")
            captured_cwd = Path(cwd_raw) if cwd_raw else None
            assert captured_cwd is not None
            assert (captured_cwd / "inc" / "header.h").is_file()
            assert (captured_cwd / "data.txt").is_file()
            assert (captured_cwd / "inc" / "header.h").read_text(
                encoding="utf-8"
            ) == "#define TEST 1\n"

            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            rep_path.write_text(
                json.dumps({"test_res/cando_vector.json": {"result": "Pass"}}),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.successes == 1
    assert res.ok is True

    # Vector was executed in an isolated temporary staging directory
    assert captured_cwd is not None
    assert captured_cwd != vec_dir
    assert captured_cwd != tmp_path
    # Staging directory is cleaned up afterwards
    assert not captured_cwd.exists()


def test_runner_run_tests_hierarchical_plain_vector_runs_in_parent_dir(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    vec_dir = tmp_path / "test_vectors" / "test_plain"
    vec_dir.mkdir(parents=True)
    (vec_dir / "cando_vector.json").write_text(
        '{"argv": ["--help"], "rc": 0}', encoding="utf-8"
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    captured_cwd: Path | None = None

    def mock_run_cmd(cmd, *args, **kwargs):
        nonlocal captured_cwd
        if "-v" in cmd:
            cwd_raw = kwargs.get("cwd")
            captured_cwd = Path(cwd_raw) if cwd_raw else None
            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            rep_path.write_text(
                json.dumps({"test_plain/cando_vector.json": {"result": "Pass"}}),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.successes == 1
    assert res.ok is True
    assert captured_cwd == vec_dir


def test_runner_run_tests_requested_lib_alias(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "driver"\ncrate-type = ["cdylib"]\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text('{"lib_state_in": {}}', encoding="utf-8")

    runner_dir = tmp_path / "runner"
    (runner_dir / "src").mkdir(parents=True)
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (runner_dir / "src" / "main.rs").write_text(
        'harness! { library: "custom_crypto", symbol: "init" }\n',
        encoding="utf-8",
    )

    runner = Cando2Runner()
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)

    target_rel = tmp_path / "target" / "release"
    target_rel.mkdir(parents=True)
    (target_rel / "libdriver.so").touch()

    def mock_run_cmd(cmd, *args, **kwargs):
        if "--output" in cmd:
            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            rep_path.write_text(
                json.dumps({"1.json": {"result": "Pass"}}),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.successes == 1
    assert (target_rel / "libcustom_crypto.so").exists()
    assert (target_rel / "librust.so").exists()


def _lib_project_requesting(root: Path, requested: str) -> Path:
    """A lib project whose crate builds `libdriver.so` and whose runner asks for
    `lib<requested>.so`; returns its `target/release`."""
    (root / "Cargo.toml").write_text(
        '[package]\nname = "demo_lib"\nversion = "0.1.0"\n\n'
        '[lib]\nname = "driver"\ncrate-type = ["cdylib"]\n',
        encoding="utf-8",
    )
    (root / "test_vectors").mkdir()
    (root / "test_vectors" / "1.json").write_text(
        '{"lib_state_in": {}}', encoding="utf-8"
    )
    (root / "runner" / "src").mkdir(parents=True)
    (root / "runner" / "Cargo.toml").write_text(
        '[package]\nname = "runner"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (root / "runner" / "src" / "main.rs").write_text(
        f'harness! {{ library: "{requested}", symbol: "init" }}\n', encoding="utf-8"
    )
    release = root / "target" / "release"
    release.mkdir(parents=True)
    return release


def _write_old(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    os.utime(path, (1_000_000, 1_000_000))


def _run_lib_project(runner: Cando2Runner, project: Path, monkeypatch) -> None:
    monkeypatch.setattr(runner, "build_custom_runner", lambda *a, **k: project)

    def mock_run_cando(cmd, *args, **kwargs):
        report = Path(cmd[cmd.index("--output") + 1])
        report.write_text(json.dumps({"1.json": {"result": "Pass"}}), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)
    assert runner.run_tests(project, timeout_s=10.0).successes == 1


@pytest.mark.parametrize("requested", ["custom_crypto", "driver"])
def test_run_tests_refreshes_aliases_left_by_an_older_build(
    tmp_path: Path, monkeypatch, requested: str
) -> None:
    release = _lib_project_requesting(tmp_path, requested)
    _write_old(release / "librust.so", "old build")
    _write_old(release / "libcustom_crypto.so", "old build")

    runner = Cando2Runner()

    def rebuild(project_dir, target_dir, *args, **kwargs):
        (target_dir / "release" / "libdriver.so").write_text("new", encoding="utf-8")
        return True, [], ""

    monkeypatch.setattr(runner, "build_project", rebuild)
    _run_lib_project(runner, tmp_path, monkeypatch)

    assert (release / "libdriver.so").read_text(encoding="utf-8") == "new"
    assert (release / "librust.so").read_text(encoding="utf-8") == "new"
    expected = "new" if requested == "custom_crypto" else "old build"
    assert (release / "libcustom_crypto.so").read_text(encoding="utf-8") == expected


def test_run_tests_refreshes_aliases_from_an_older_override(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    release = _lib_project_requesting(project, "custom_crypto")
    (release / "libdriver.so").write_text("newer build", encoding="utf-8")
    (release / "librust.so").write_text("newer build", encoding="utf-8")
    (release / "libcustom_crypto.so").write_text("newer build", encoding="utf-8")
    override = tmp_path / "libinstrumented.so"
    _write_old(override, "override")

    runner = Cando2Runner(lib_override=override)
    _run_lib_project(runner, project, monkeypatch)

    for alias in ("librust.so", "libcustom_crypto.so"):
        assert (release / alias).read_text(encoding="utf-8") == "override"
    assert (release / "libdriver.so").read_text(encoding="utf-8") == "newer build"


def test_copy_if_changed_skips_an_existing_copy(tmp_path: Path) -> None:
    src, dest = tmp_path / "src.so", tmp_path / "dest.so"
    src.write_text("a", encoding="utf-8")
    copy_if_changed(src, dest)
    inode = dest.stat().st_ino
    copy_if_changed(src, dest)
    assert dest.stat().st_ino == inode

    src.write_text("b", encoding="utf-8")
    os.utime(src, (2_000_000_000, 2_000_000_000))
    copy_if_changed(src, dest)
    assert dest.read_text(encoding="utf-8") == "b"


def test_is_cargo_compiler_override() -> None:
    # Exact matches
    assert is_cargo_compiler_override("RUSTFLAGS", "-C opt-level=3") is True
    assert is_cargo_compiler_override("RUSTDOCFLAGS", "") is True
    assert is_cargo_compiler_override("CARGO_ENCODED_RUSTFLAGS", "") is True
    assert is_cargo_compiler_override("RUSTC", "/usr/bin/rustc") is True
    assert is_cargo_compiler_override("RUSTC_WORKSPACE_WRAPPER", "/bin/wrap") is True
    assert is_cargo_compiler_override("LLVM_PROFILE_FILE", "prof.raw") is True

    # RUSTC_WRAPPER: sccache allowed, custom wrapper denied
    assert is_cargo_compiler_override("RUSTC_WRAPPER", "/usr/bin/sccache") is False
    assert is_cargo_compiler_override("RUSTC_WRAPPER", "sccache") is False
    assert is_cargo_compiler_override("RUSTC_WRAPPER", "/path/to/instrumenter") is True

    # CARGO_BUILD_RUST* prefixes
    assert is_cargo_compiler_override("CARGO_BUILD_RUSTFLAGS", "-D warnings") is True
    assert is_cargo_compiler_override("CARGO_BUILD_RUSTC", "/nightly/rustc") is True
    assert (
        is_cargo_compiler_override("CARGO_BUILD_RUSTC_WRAPPER", "/usr/bin/sccache")
        is False
    )
    assert (
        is_cargo_compiler_override("CARGO_BUILD_RUSTC_WRAPPER", "/path/to/wrapper")
        is True
    )

    # Cargo settings that change what is built
    for key, value in [
        ("CARGO_PROFILE_RELEASE_DEBUG", "true"),
        ("CARGO_PROFILE_RELEASE_OPT_LEVEL", "0"),
        ("CARGO_BUILD_TARGET", "x86_64-unknown-linux-musl"),
        ("CARGO_BUILD_TARGET_DIR", "/elsewhere"),
        ("CARGO_INCREMENTAL", "1"),
        ("CARGO_UNSTABLE_BUILD_STD", "std"),
    ]:
        assert is_cargo_compiler_override(key, value) is True, key
    # ... but not how fast it is built
    assert is_cargo_compiler_override("CARGO_BUILD_JOBS", "4") is False

    # CARGO_TARGET_* compiler overrides
    assert (
        is_cargo_compiler_override(
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS", "-C opt-level=3"
        )
        is True
    )
    assert (
        is_cargo_compiler_override(
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER", "valgrind"
        )
        is True
    )

    # Non-compiler system & environment variables
    assert is_cargo_compiler_override("PATH", "/usr/bin") is False
    assert is_cargo_compiler_override("LD_LIBRARY_PATH", "/usr/lib") is False
    assert is_cargo_compiler_override("CC", "clang") is False
    assert is_cargo_compiler_override("PKG_CONFIG_PATH", "/usr/lib/pkgconfig") is False
    assert (
        is_cargo_compiler_override("CARGO_REGISTRIES_CRATES_IO_TOKEN", "token") is False
    )
    assert is_cargo_compiler_override("HTTP_PROXY", "http://proxy:8080") is False
    assert is_cargo_compiler_override("CARGO_HOME", "/home/u/.cargo") is False
    assert is_cargo_compiler_override("CARGO_NET_OFFLINE", "true") is False
    assert (
        is_cargo_compiler_override("CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER", "cc")
        is False
    )
    assert is_cargo_compiler_override("NIX_LD_LIBRARY_PATH", "/nix/lib") is False


def test_get_runner_env_isolation(monkeypatch) -> None:
    # Set ambient variables that must NOT leak into runner build
    monkeypatch.setenv("RUSTC_WORKSPACE_WRAPPER", "/path/to/instrumenter")
    monkeypatch.setenv("RUSTC_WRAPPER", "/path/to/wrapper")
    monkeypatch.setenv("RUSTFLAGS", "-C instrument-coverage -L /extra")
    monkeypatch.setenv("CARGO_ENCODED_RUSTFLAGS", "-C\x1finstrument-coverage")
    monkeypatch.setenv("RUSTC", "/path/to/nightly/rustc")
    monkeypatch.setenv("CARGO_BUILD_RUSTC", "/path/to/other/rustc")
    monkeypatch.setenv("CARGO_BUILD_RUSTFLAGS", "-D warnings")
    monkeypatch.setenv(
        "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS", "-C opt-level=3"
    )
    monkeypatch.setenv(
        "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER", "/usr/bin/valgrind"
    )
    monkeypatch.setenv("LLVM_PROFILE_FILE", "default.profraw")
    # The caller's profile for the candidate (an instrumented build with debug info)
    monkeypatch.setenv("CARGO_PROFILE_RELEASE_DEBUG", "true")

    # Set system, linker, toolchain, and auth variables that MUST be preserved
    monkeypatch.setenv("PATH", "/custom/bin:/usr/bin")
    monkeypatch.setenv("HOME", "/custom/home")
    monkeypatch.setenv("CARGO_HOME", "/custom/home/.cargo")
    monkeypatch.setenv("RUSTUP_HOME", "/custom/home/.rustup")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/custom/lib")
    monkeypatch.setenv("CC", "clang")
    monkeypatch.setenv("PKG_CONFIG_PATH", "/custom/pkgconfig")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/ssh.sock")
    monkeypatch.setenv("CARGO_REGISTRIES_CRATES_IO_TOKEN", "secret-token")
    monkeypatch.setenv("NIX_LD_LIBRARY_PATH", "/nix/store/lib")
    monkeypatch.setenv("CUSTOM_USER_ENV", "user_val")

    runner = Cando2Runner(runner_toolchain="1.94.1")
    env = runner._get_runner_env()

    # Preserved system, linker, auth, and environment settings
    assert env["PATH"] == "/custom/bin:/usr/bin"
    assert env["HOME"] == "/custom/home"
    assert env["CARGO_HOME"] == "/custom/home/.cargo"
    assert env["RUSTUP_HOME"] == "/custom/home/.rustup"
    assert env["LD_LIBRARY_PATH"] == "/custom/lib"
    assert env["CC"] == "clang"
    assert env["PKG_CONFIG_PATH"] == "/custom/pkgconfig"
    assert env["SSH_AUTH_SOCK"] == "/tmp/ssh.sock"
    assert env["CARGO_REGISTRIES_CRATES_IO_TOKEN"] == "secret-token"
    assert env["NIX_LD_LIBRARY_PATH"] == "/nix/store/lib"
    assert env["CUSTOM_USER_ENV"] == "user_val"

    # Pinned runner settings
    assert env["RUSTUP_TOOLCHAIN"] == "1.94.1"
    assert env["CARGO_TARGET_DIR"] == str(runner.cando2_path.resolve() / "target")

    # Stripped ambient candidate / compiler variables
    assert "RUSTC_WORKSPACE_WRAPPER" not in env
    assert "RUSTC_WRAPPER" not in env
    assert "RUSTFLAGS" not in env
    assert "CARGO_ENCODED_RUSTFLAGS" not in env
    assert "RUSTC" not in env
    assert "CARGO_BUILD_RUSTC" not in env
    assert "CARGO_BUILD_RUSTFLAGS" not in env
    assert "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS" not in env
    assert "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER" not in env
    assert "CARGO_PROFILE_RELEASE_DEBUG" not in env
    assert "LLVM_PROFILE_FILE" not in env


def test_runner_run_tests_vector_timeout_decoupling(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )
    (vectors_dir / "2.json").write_text(
        '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
    )

    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    runner = Cando2Runner(vector_timeout_s=25.0)
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)

    captured_calls: list[dict[str, Any]] = []

    def mock_run_cando(cmd, *args, **kwargs):
        captured_calls.append({"cmd": cmd, "kwargs": kwargs})
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        report_data = {
            "1.json": {"result": "Pass"},
            "2.json": {"result": "Pass"},
        }
        rep_path.write_text(json.dumps(report_data), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    # 1. Test using runner's default vector_timeout_s (25.0)
    runner.run_tests(tmp_path, timeout_s=900.0)
    assert len(captured_calls) == 1
    call1 = captured_calls[0]
    timeout_flag_idx = call1["cmd"].index("--timeout") + 1
    assert call1["cmd"][timeout_flag_idx] == "25"
    # vector_run_timeout: 2 * (25 + 15) + 60
    assert call1["kwargs"]["timeout"] == 140

    # 2. Test explicit vector_timeout_s override (10.0)
    captured_calls.clear()
    runner.run_tests(tmp_path, timeout_s=900.0, vector_timeout_s=10.0)
    assert len(captured_calls) == 1
    call2 = captured_calls[0]
    timeout_flag_idx = call2["cmd"].index("--timeout") + 1
    assert call2["cmd"][timeout_flag_idx] == "10"
    # vector_run_timeout: 2 * (10 + 15) + 60
    assert call2["kwargs"]["timeout"] == 110

    # 3. The build limit does not cap the vector run
    captured_calls.clear()
    runner.run_tests(tmp_path, timeout_s=900.0, vector_timeout_s=1800.0)
    assert captured_calls[0]["cmd"][timeout_flag_idx] == "1800"
    assert captured_calls[0]["kwargs"]["timeout"] == 2 * (1800 + 15) + 60


def _lib_project_with_vectors(root: Path, names: list[str]) -> Path:
    """A lib project with a stub runner; returns its `test_vectors` dir."""
    (root / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = root / "test_vectors"
    for name in names:
        (vectors_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (vectors_dir / name).write_text(
            '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
        )
    runner_dir = root / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    return vectors_dir


def _stub_builds(runner: Cando2Runner, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)


def test_run_tests_keeps_the_vectors_that_finished_when_the_run_is_stopped(
    tmp_path: Path, monkeypatch
) -> None:
    """A stopped run dropped every result as "not run".

    cando2 rewrites its report after each vector; the vectors in it are kept,
    and only the rest are failures, not run, with the reason.
    """
    vectors_dir = _lib_project_with_vectors(tmp_path, ["1.json", "2.json", "3.json"])
    runner = Cando2Runner(vector_timeout_s=50.0)
    _stub_builds(runner, tmp_path, monkeypatch)

    def stopped_after_one_vector(cmd, *args, **kwargs):
        report = Path(cmd[cmd.index("--output") + 1])
        report.write_text(json.dumps({"1.json": {"result": "Pass"}}), encoding="utf-8")
        raise subprocess.TimeoutExpired(cmd, 165.0)

    monkeypatch.setattr(subprocess, "run", stopped_after_one_vector)
    reason = "the cando2 run timed out after 165s"

    res = runner.run_tests(tmp_path, timeout_s=900.0)

    assert res.execution_error is None or res.execution_error == ""
    assert (res.successes, res.failures, res.errors) == (1, 2, 0)
    assert [
        (f.name, f.outcome, f.message, f.test_vector_path)
        for f in res.incorrect_testcases
    ] == [
        ("2", "NotRun", f"not run: {reason}", vectors_dir / "2.json"),
        ("3", "NotRun", f"not run: {reason}", vectors_dir / "3.json"),
    ]
    assert not (tmp_path / "target").exists() or not list(
        (tmp_path / "target").rglob("*report*.json")
    )


def test_run_tests_per_vector_call_that_outlives_its_limit_is_a_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    """Vectors run one call each (sub-directories): a call that outlives the
    vector's limit was an exception from `run_tests`; it is a `Timeout`.
    """
    _lib_project_with_vectors(tmp_path, ["a/1.json", "a/2.json", "z.json"])
    runner = Cando2Runner(vector_timeout_s=5.0)
    _stub_builds(runner, tmp_path, monkeypatch)
    timeouts: list[float] = []

    def one_call_per_vector(cmd, *args, **kwargs):
        vector = cmd[cmd.index("-v") + 1]
        timeouts.append(kwargs["timeout"])
        if vector == "a/2.json":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        report = Path(cmd[cmd.index("--output") + 1])
        report.write_text(json.dumps({vector: {"result": "Pass"}}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", one_call_per_vector)

    res = runner.run_tests(tmp_path, timeout_s=900.0)

    assert timeouts == [5 + 15] * 3
    assert (res.successes, res.failures) == (2, 1)
    assert [(f.name, f.outcome, f.message) for f in res.incorrect_testcases] == [
        ("a/2", "Timeout", "Timeout"),
    ]


def test_run_tests_passes_complete_vectors_flag(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text('{"argv": ["-v"]}', encoding="utf-8")

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_exe = tmp_path / "fake_binrunner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_binrunner", lambda *args, **kwargs: fake_exe)

    captured_cmds: list[list[str]] = []

    def mock_run_cando(cmd, *args, **kwargs):
        captured_cmds.append(cmd)
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        rep_path.write_text(
            json.dumps({"1.json": {"result": "Pass"}}), encoding="utf-8"
        )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    # When complete_vectors=True, --complete-vectors must be in the CLI invocation
    runner.run_tests(tmp_path, timeout_s=60.0, complete_vectors=True)
    assert len(captured_cmds) == 1
    assert "--complete-vectors" in captured_cmds[0]


def test_runner_complete_vectors_method(tmp_path: Path, monkeypatch) -> None:
    runner = Cando2Runner()
    calls: list[dict[str, Any]] = []

    def mock_run_tests(project_dir, **kwargs):
        calls.append({"project_dir": project_dir, **kwargs})
        return Cando2RunResult(successes=1)

    sanitized_dirs: list[Path] = []
    monkeypatch.setattr(
        "test_infrastructure.core.sanitizer.VectorSanitizer.sanitize_workspace",
        lambda p: sanitized_dirs.append(p),
    )
    monkeypatch.setattr(runner, "run_tests", mock_run_tests)

    res = runner.complete_vectors(tmp_path, timeout_s=45.0)
    assert res.ok is True
    assert len(calls) == 1
    assert calls[0]["project_dir"] == tmp_path
    assert calls[0]["timeout_s"] == 45.0
    assert calls[0]["complete_vectors"] is True
    assert tmp_path in sanitized_dirs


def test_safe_copy_file(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    src.write_text("version1", encoding="utf-8")
    dest = tmp_path / "dest.bin"

    # Case 1: Initial copy when destination does not exist
    safe_copy_file(src, dest)
    assert dest.exists()
    assert dest.read_text(encoding="utf-8") == "version1"

    # Case 2: Overwrite existing file (unlinks first)
    src.write_text("version2", encoding="utf-8")
    safe_copy_file(src, dest)
    assert dest.read_text(encoding="utf-8") == "version2"

    # Case 3: Overwrite when dest is a symlink
    link_target = tmp_path / "other.bin"
    link_target.write_text("other", encoding="utf-8")
    dest.unlink()
    dest.symlink_to(link_target)
    assert dest.is_symlink()

    src.write_text("version3", encoding="utf-8")
    safe_copy_file(src, dest)
    # The symlink should be unlinked and replaced with the new regular file
    assert not dest.is_symlink()
    assert dest.read_text(encoding="utf-8") == "version3"
    # Target of former symlink remains untouched
    assert link_target.read_text(encoding="utf-8") == "other"


@pytest.mark.skipif(
    sys.platform != "linux",
    reason="ETXTBSY is specific to Linux ELF binaries",
)
def test_safe_copy_file_linux_etxtbsy(tmp_path: Path) -> None:
    sleep_exe = shutil.which("sleep") or "/bin/sleep"
    if not Path(sleep_exe).exists():
        pytest.skip("sleep binary not available for ETXTBSY test")

    sleep_name = Path(sleep_exe).name
    busy_dest = tmp_path / sleep_name
    shutil.copy2(sleep_exe, busy_dest)
    busy_dest.chmod(0o755)

    proc = subprocess.Popen([sleep_name, "2"], executable=str(busy_dest))
    try:
        time.sleep(0.1)  # Ensure kernel process entry is established
        assert proc.poll() is None, f"Process exited prematurely: {proc.returncode}"
        new_src = tmp_path / "replacement.bin"
        new_src.write_text("updated", encoding="utf-8")

        # Standard copy2 must trigger ETXTBSY on Linux
        with pytest.raises(OSError) as exc_info:
            shutil.copy2(new_src, busy_dest)
        assert exc_info.value.errno == errno.ETXTBSY

        # safe_copy_file must succeed by unlinking the busy dentry first
        safe_copy_file(new_src, busy_dest)
        assert busy_dest.read_text(encoding="utf-8") == "updated"
    finally:
        proc.kill()
        proc.wait()


def test_runner_setup_script_failure_captured_in_report(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    vec_dir = tmp_path / "test_vectors" / "failing_setup"
    vec_dir.mkdir(parents=True)
    (vec_dir / "cando_vector.json").write_text(
        '{"argv": ["-a"], "rc": 0}', encoding="utf-8"
    )
    setup = vec_dir / "setup"
    setup.write_text(
        "#!/bin/sh\necho 'Fatal fixture initialization error' >&2\nexit 1\n",
        encoding="utf-8",
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    def mock_build(cmd, *args, **kwargs):
        if cmd[0] == "sh":
            return _ORIGINAL_SUBPROCESS_RUN(cmd, *args, **kwargs)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_build)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.failures == 1
    assert res.ok is False
    assert len(res.incorrect_testcases) == 1
    tc = res.incorrect_testcases[0]
    assert tc.name == "failing_setup/cando_vector"
    assert "Setup script failed" in str(tc.diff)
    assert "Fatal fixture initialization error" in str(tc.diff)


def test_runner_run_tests_hierarchical_empty_report(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    vec_dir = tmp_path / "test_vectors" / "test_empty_rep"
    vec_dir.mkdir(parents=True)
    (vec_dir / "cando_vector.json").write_text(
        '{"argv": ["-a"], "rc": 0}', encoding="utf-8"
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    def mock_run_cmd(cmd, *args, **kwargs):
        if "-v" in cmd:
            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            # Create an empty report file
            rep_path.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.failures == 1
    assert len(res.incorrect_testcases) == 1
    assert "Empty report produced" in str(res.incorrect_testcases[0].diff)


def test_runner_run_tests_hierarchical_malformed_report(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "driver"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    vec_dir = tmp_path / "test_vectors" / "test_bad_rep"
    vec_dir.mkdir(parents=True)
    (vec_dir / "cando_vector.json").write_text(
        '{"argv": ["-a"], "rc": 0}', encoding="utf-8"
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    def mock_run_cmd(cmd, *args, **kwargs):
        if "-v" in cmd:
            report_idx = cmd.index("--output") + 1
            rep_path = Path(cmd[report_idx])
            # Create a malformed report file
            rep_path.write_text("{not valid json", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cmd)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 1
    assert res.failures == 1
    assert len(res.incorrect_testcases) == 1
    assert "Could not parse report" in str(res.incorrect_testcases[0].diff)


def test_runner_run_tests_flat_empty_report(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    (vectors_dir / "1.json").write_text("{}", encoding="utf-8")

    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "build_project", lambda *args, **kwargs: (True, [], ""))
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *args, **kwargs: fake_exe)

    def mock_run_cando(cmd, *args, **kwargs):
        report_idx = cmd.index("--output") + 1
        rep_path = Path(cmd[report_idx])
        rep_path.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run_cando)

    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert res.tests == 0
    assert res.errors == 0
    assert "empty report file" in res.execution_error
    assert len(res.incorrect_testcases) == 1
    assert res.incorrect_testcases[0].message == "not run: see execution_error"


def _make_lib_project(tmp_path: Path, vectors: int = 2) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    for i in range(1, vectors + 1):
        (vectors_dir / f"{i}.json").write_text(
            '{"lib_state_in": {}, "lib_state_out": {}}', encoding="utf-8"
        )
    runner_dir = tmp_path / "runner"
    runner_dir.mkdir()
    (runner_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )


def test_build_failure_reports_diagnostics_once(tmp_path: Path, monkeypatch) -> None:
    _make_lib_project(tmp_path)
    runner = Cando2Runner()
    raw_stderr = "Compiling demo\nerror[E0425]: cannot find value\n" * 20
    monkeypatch.setattr(
        runner,
        "build_project",
        lambda *a, **k: (False, ["error[E0425]: cannot find value"], raw_stderr),
    )

    res = runner.run_tests(tmp_path, timeout_s=10.0)

    assert res.compiler_errors == ["error[E0425]: cannot find value"]
    assert res.execution_error == "cargo build failed"
    assert not res.ok


def test_build_failure_without_diagnostics_keeps_raw_error(
    tmp_path: Path, monkeypatch
) -> None:
    _make_lib_project(tmp_path)
    runner = Cando2Runner()
    monkeypatch.setattr(
        runner,
        "build_project",
        lambda *a, **k: (False, [], "Project compilation timed out after 10s"),
    )

    res = runner.run_tests(tmp_path, timeout_s=10.0)

    assert res.compiler_errors == []
    assert res.execution_error == "Project compilation timed out after 10s"


def test_create_all_error_reports_message_once() -> None:
    vectors = [Path("a.json"), Path("b.json"), Path("c.json")]
    message = "cando2 lib runner failed before producing a report\n" + "x" * 500

    res = Cando2Runner._create_all_error(vectors, message)

    assert res.execution_error == message
    # No vector ran: the harness failure is not a count of tests.
    assert res.tests == 0
    assert res.errors == 0
    assert [tc.name for tc in res.incorrect_testcases] == ["a", "b", "c"]
    for tc in res.incorrect_testcases:
        assert tc.message == "not run: see execution_error"
    assert not res.ok


def test_classify_outcome_caps_huge_crash_output() -> None:
    from test_infrastructure.core.text import MAX_FAILURE_CHARS

    big = "noise\n" * 200_000 + "panicked at src/lib.rs:88"
    res = {"result": "Panic", "output": {"stdout": big, "stderr": big}}
    bucket, msg = Cando2Runner._classify_outcome(res)
    assert bucket == "failure"
    assert msg is not None
    assert len(msg) < 4 * MAX_FAILURE_CHARS
    assert "panicked at src/lib.rs:88" in msg
    assert "[truncated" in msg


def test_classify_outcome_caps_huge_diff() -> None:
    from test_infrastructure.core.text import MAX_FAILURE_CHARS

    res = {"result": "VectorComparisonFailed", "diff": "-a\n+b\n" * 500_000}
    _, msg = Cando2Runner._classify_outcome(res)
    assert msg is not None
    assert len(msg) < 2 * MAX_FAILURE_CHARS


def test_extract_compiler_errors_caps_a_cascade() -> None:
    lines = [
        json.dumps(
            {
                "reason": "compiler-message",
                "message": {"level": "error", "rendered": f"error[E0425]: v{i}"},
            }
        )
        for i in range(500)
    ]
    errors = extract_compiler_errors("\n".join(lines))
    assert errors[0] == "error[E0425]: v0"
    assert len(errors) < 50
    assert errors[-1].startswith("... and ")


def test_build_project_caps_raw_stderr(tmp_path: Path, monkeypatch) -> None:
    from test_infrastructure.core.text import MAX_FAILURE_CHARS

    def mock_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0], returncode=101, stdout="", stderr="boom\n" * 500_000
        )

    monkeypatch.setattr(subprocess, "run", mock_run)
    _, _, err_msg = Cando2Runner().build_project(
        tmp_path, tmp_path / "target", timeout_s=10.0
    )
    assert len(err_msg) < 2 * MAX_FAILURE_CHARS


def _make_runner_project(project: Path, runner_name: str = "demo_runner") -> Path:
    """A set-up lib project whose runner uses the corpus-style relative cando2 path."""
    runner_dir = project / "runner"
    (runner_dir / "src").mkdir(parents=True)
    (runner_dir / "Cargo.toml").write_text(
        f'[package]\nname = "{runner_name}"\nversion = "0.1.0"\nedition = "2024"\n\n'
        '[lints.rust]\nnon_snake_case = "allow"\n\n'
        "[dependencies]\n"
        'cando2 = { path = "../../../../tools/cando2" }\n'
        'helper = { path = "../helper" }\n'
        'serde = "1.0"\n',
        encoding="utf-8",
    )
    (runner_dir / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    return runner_dir


def _runner_snapshot(runner_dir: Path) -> dict[str, bytes]:
    return {
        p.relative_to(runner_dir).as_posix(): p.read_bytes()
        for p in sorted(runner_dir.rglob("*"))
        if p.is_file()
    }


def test_generate_runner_manifest_points_at_project_sources(tmp_path: Path) -> None:
    import tomllib

    cando2 = tmp_path / "cando2"
    cando2.mkdir()
    project = tmp_path / "proj"
    runner_dir = _make_runner_project(project)
    (runner_dir / "build.rs").write_text("fn main() {}\n", encoding="utf-8")
    runner = Cando2Runner(cando2_path=cando2)

    manifest_dir, exe_name = runner._generate_runner_manifest(project, runner_dir)

    assert manifest_dir.parent == cando2.resolve() / "target" / "runners"
    assert not manifest_dir.is_relative_to(project)
    doc = tomllib.loads((manifest_dir / "Cargo.toml").read_text(encoding="utf-8"))
    assert exe_name.startswith("demo_runner_hash_")
    assert doc["package"]["name"] == exe_name
    assert doc["package"]["edition"] == "2024"
    assert doc["package"]["autobins"] is False
    assert doc["package"]["build"] == str((runner_dir / "build.rs").resolve())
    assert doc["bin"] == [
        {"name": exe_name, "path": str((runner_dir / "src" / "main.rs").resolve())}
    ]
    assert doc["dependencies"]["cando2"]["path"] == str(cando2.resolve())
    assert doc["dependencies"]["helper"]["path"] == str((project / "helper").resolve())
    assert doc["dependencies"]["serde"] == "1.0"
    assert doc["lints"] == {"rust": {"non_snake_case": "allow"}}
    assert "workspace" in doc


def test_generate_runner_manifest_replaces_an_old_hash_suffix(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    runner_dir = _make_runner_project(project, runner_name="demo_hash_22d0772d")
    runner = Cando2Runner(cando2_path=tmp_path / "cando2")

    _, exe_name = runner._generate_runner_manifest(project, runner_dir)

    assert exe_name.startswith("demo_hash_")
    assert exe_name.count("_hash_") == 1


def test_generate_runner_manifest_is_unique_per_project_path(tmp_path: Path) -> None:
    """Worktrees of the same code build distinct executables in the shared target."""
    runner = Cando2Runner(cando2_path=tmp_path / "cando2")
    first = tmp_path / "worktree_a"
    second = tmp_path / "worktree_b"
    first_runner = _make_runner_project(first)
    second_runner = _make_runner_project(second)

    dir_a, name_a = runner._generate_runner_manifest(first, first_runner)
    dir_a_again, name_a_again = runner._generate_runner_manifest(first, first_runner)
    dir_b, name_b = runner._generate_runner_manifest(second, second_runner)

    assert (dir_a, name_a) == (dir_a_again, name_a_again)
    assert dir_a != dir_b
    assert name_a != name_b


def test_generate_runner_manifest_is_written_once_and_seeds_the_lock(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    runner_dir = _make_runner_project(project)
    (runner_dir / "Cargo.lock").write_text("# pinned\n", encoding="utf-8")
    runner = Cando2Runner(cando2_path=tmp_path / "cando2")

    manifest_dir, _ = runner._generate_runner_manifest(project, runner_dir)
    manifest = manifest_dir / "Cargo.toml"
    first_mtime = manifest.stat().st_mtime_ns
    assert (manifest_dir / "Cargo.lock").read_text(encoding="utf-8") == "# pinned\n"
    # cargo owns the generated lock from now on; it is not re-seeded.
    (manifest_dir / "Cargo.lock").write_text("# updated by cargo\n", encoding="utf-8")
    time.sleep(0.01)

    runner._generate_runner_manifest(project, runner_dir)

    assert manifest.stat().st_mtime_ns == first_mtime
    lock = (manifest_dir / "Cargo.lock").read_text(encoding="utf-8")
    assert lock == "# updated by cargo\n"


def test_build_custom_runner_builds_the_generated_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    """The project's runner/ is only read; the build happens outside the project."""
    project = tmp_path / "proj"
    runner_dir = _make_runner_project(project)
    (runner_dir / "Cargo.lock").write_text("# pinned\n", encoding="utf-8")
    before = _runner_snapshot(runner_dir)
    runner = Cando2Runner(cando2_path=tmp_path / "cando2")
    calls: list[dict[str, Any]] = []

    def mock_run(cmd, *args, **kwargs):
        calls.append({"cmd": cmd, "cwd": kwargs.get("cwd")})
        manifest = Path(cmd[cmd.index("--manifest-path") + 1])
        name = manifest.parent.name
        release = tmp_path / "cando2" / "target" / "release"
        release.mkdir(parents=True, exist_ok=True)
        (release / f"demo_runner_hash_{name}").touch()
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    exe = runner.build_custom_runner(project, runner_dir, timeout_s=10.0)

    assert len(calls) == 1
    cmd = calls[0]["cmd"]
    manifest_dir = (tmp_path / "cando2").resolve() / "target" / "runners"
    assert cmd[:3] == ["cargo", "build", "--release"]
    assert Path(cmd[cmd.index("--manifest-path") + 1]).parent.parent == manifest_dir
    assert not Path(calls[0]["cwd"]).is_relative_to(project)
    assert exe.parent == (tmp_path / "cando2").resolve() / "target" / "release"
    assert exe.name.startswith("demo_runner_hash_")
    assert _runner_snapshot(runner_dir) == before


def test_runner_run_tests_sanitized(tmp_path: Path, monkeypatch) -> None:
    """Each vector runs alone, with twice its limit and its own ASan report dir."""
    from test_infrastructure.cando2.asan import asan_evaluation

    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n\n[lib]\nname = "demo"\n',
        encoding="utf-8",
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    for name in ("1", "2", "3"):
        (vectors_dir / f"{name}.json").write_text(
            '{"lib_state_in": {"a": 1}, "lib_state_out": {"a": 1}}', encoding="utf-8"
        )
    (tmp_path / "runner").mkdir()
    (tmp_path / "runner" / "Cargo.toml").write_text(
        '[package]\nname = "demo_runner"\nversion = "0.1.0"\n', encoding="utf-8"
    )

    runner = Cando2Runner(vector_timeout_s=25.0)
    monkeypatch.setattr(runner, "toolchain_available", lambda toolchain: True)
    builds: list[dict[str, Any]] = []
    monkeypatch.setattr(
        runner,
        "build_project",
        lambda *args, **kwargs: builds.append(kwargs) or (True, [], ""),
    )
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_custom_runner", lambda *a, **k: fake_exe)

    calls: list[dict[str, Any]] = []
    results = {"1.json": "UnknownFailure", "2.json": "Timeout", "3.json": "Pass"}

    def mock_run(cmd, *args, **kwargs):
        calls.append({"cmd": cmd, "kwargs": kwargs})
        vector = cmd[cmd.index("-v") + 1]
        options = dict(
            o.split("=", 1) for o in kwargs["env"]["ASAN_OPTIONS"].split(":")
        )
        if vector == "1.json":
            Path(f"{options['log_path']}.42").write_text(
                "==42==ERROR: AddressSanitizer: heap-use-after-free on address 0x1\n"
                f"    #0 0x1 in demo_get {tmp_path}/src/lib.rs:7:3\n",
                encoding="utf-8",
            )
        report = Path(cmd[cmd.index("--output") + 1])
        report.write_text(
            json.dumps({vector: {"result": results[vector]}}), encoding="utf-8"
        )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    run = runner.run_tests(tmp_path, timeout_s=900.0, sanitize=True)

    assert builds[0]["target_triple"] == "x86_64-unknown-linux-gnu"
    assert builds[0]["build_env"]["RUSTFLAGS"] == (
        "-Zsanitizer=address -Zub-checks=yes -Coverflow-checks=on"
    )
    assert len(calls) == 3
    build_dir = str(
        tmp_path / "target" / "asan" / "x86_64-unknown-linux-gnu" / "release"
    )
    log_paths = set()
    for call in calls:
        cmd = call["cmd"]
        assert cmd[cmd.index("--timeout") + 1] == "50"
        assert call["kwargs"]["timeout"] == 50 + 15
        assert cmd.count("--rust-build-dir") == 1
        assert call["kwargs"]["env"]["RUST_BACKTRACE"] == "1"
        assert cmd[cmd.index("--rust-build-dir") + 1] == build_dir
        log_paths.add(call["kwargs"]["env"]["ASAN_OPTIONS"])
    assert len(log_paths) == 3
    assert [(f.name, f.reason) for f in run.sanitizer_findings] == [
        ("1", "AddressSanitizer: heap-use-after-free in demo_get (src/lib.rs:7)")
    ]

    result = asan_evaluation(run)
    # 2 timed out: not checked, so neither clean nor a finding.
    assert (result.successes_count, result.failures_count) == (1, 1)
    assert result.skipped_count == 1


_OVERFLOW_PANIC = """
thread 'main' panicked at src/main.rs:3:109:
attempt to add with overflow
stack backtrace:
   0: __rustc::rust_begin_unwind
             at /rustc/be19eda0/library/std/src/panicking.rs:697:5
   3: main_0
             at ./src/main.rs:3:109
"""


@pytest.mark.parametrize("sanitize", [True, False])
def test_runner_run_tests_reports_failed_ub_checks(
    tmp_path: Path, monkeypatch, sanitize: bool
) -> None:
    """Under `sanitize`, a vector that failed a UB check is a sanitizer finding,
    unless ASan reported on it first; a normal run reports no such findings."""
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "testinfra.toml").write_text(
        'strategy = "cando2"\ntarget_kind = "bin"\n', encoding="utf-8"
    )
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    # Nested, so the normal run also goes vector by vector (one shared mock).
    for name in ("overflow", "asan_first", "plain_panic"):
        (vectors_dir / "v").mkdir(exist_ok=True)
        (vectors_dir / "v" / f"{name}.json").write_text(
            '{"argv": ["x"], "rc": 0}', encoding="utf-8"
        )

    runner = Cando2Runner()
    monkeypatch.setattr(runner, "toolchain_available", lambda toolchain: True)
    monkeypatch.setattr(runner, "build_project", lambda *a, **k: (True, [], ""))
    fake_exe = tmp_path / "fake_runner"
    fake_exe.touch()
    monkeypatch.setattr(runner, "build_binrunner", lambda *a, **k: fake_exe)
    stderr = {
        "v/overflow.json": _OVERFLOW_PANIC,
        "v/asan_first.json": _OVERFLOW_PANIC,
        "v/plain_panic.json": (
            "thread 'main' panicked at src/main.rs:9:5:\n"
            "called `Option::unwrap()` on a `None` value\n"
        ),
    }

    def mock_run(cmd, *args, **kwargs):
        vector = cmd[cmd.index("-v") + 1]
        if vector == "v/asan_first.json" and "ASAN_OPTIONS" in kwargs["env"]:
            options = dict(
                o.split("=", 1) for o in kwargs["env"]["ASAN_OPTIONS"].split(":")
            )
            Path(f"{options['log_path']}.42").write_text(
                "==42==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x1\n"
                f"    #0 0x1 in demo_get {tmp_path}/src/main.rs:7:3\n",
                encoding="utf-8",
            )
        report = Path(cmd[cmd.index("--output") + 1])
        entry = {"result": "Panic", "output": {"stdout": "", "stderr": stderr[vector]}}
        report.write_text(json.dumps({vector: entry}), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    run = runner.run_tests(tmp_path, timeout_s=900.0, sanitize=sanitize)

    findings = sorted((f.name, f.reason) for f in run.sanitizer_findings)
    if not sanitize:
        assert findings == []
        return
    assert findings == [
        (
            "v/asan_first",
            "AddressSanitizer: heap-buffer-overflow in demo_get (src/main.rs:7)",
        ),
        (
            "v/overflow",
            "integer overflow: attempt to add with overflow in main_0 (src/main.rs:3)",
        ),
    ]
    finding = next(f for f in run.sanitizer_findings if f.name == "v/overflow")
    assert finding.test_vector_path == vectors_dir / "v" / "overflow.json"
