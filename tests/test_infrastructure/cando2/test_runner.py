from __future__ import annotations

import json
import subprocess
from pathlib import Path

from test_infrastructure.cando2.runner import (
    Cando2Runner,
    extract_compiler_errors,
)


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

    def mock_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout="", stderr=""
        )

    monkeypatch.setattr(subprocess, "run", mock_run)
    ok, errors, err_msg = runner.build_project(tmp_path, target_dir, timeout_s=10.0)
    assert ok is True
    assert errors == []
    assert err_msg == ""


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
    assert res.incorrect_testcases[0].diff == "mismatch"
    assert not (tmp_path / ".cando2_lib_report.json").exists()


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

    vec_dir_a = tmp_path / "test_vectors" / "test_a"
    vec_dir_a.mkdir(parents=True)
    (vec_dir_a / "cando_vector.json").write_text(
        '{"argv": ["-a"], "rc": 0}', encoding="utf-8"
    )
    setup_a = vec_dir_a / "setup"
    setup_a.write_text(
        '#!/bin/sh\necho "$DEFAULT_RUN_DIR" > "$WORKING_DIR_FILE"\n',
        encoding="utf-8",
    )

    vec_dir_b = tmp_path / "test_vectors" / "test_b"
    vec_dir_b.mkdir(parents=True)
    (vec_dir_b / "cando_vector.json").write_text(
        '{"argv": ["-b"], "rc": 0}', encoding="utf-8"
    )

    runner = Cando2Runner()
    fake_binrunner = tmp_path / "fake_binrunner"
    fake_binrunner.touch()
    monkeypatch.setattr(
        runner, "build_binrunner", lambda *args, **kwargs: fake_binrunner
    )

    executed_vectors = []

    def mock_run_cmd(cmd, *args, **kwargs):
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
