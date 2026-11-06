from __future__ import annotations

import subprocess
from pathlib import Path

from test_infrastructure.rstest.runner import (
    TestRunner,
    extract_compiler_errors,
    parse_junit_xml,
)


def test_parse_junit_xml_success(tmp_path: Path) -> None:
    xml_content = """<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="nextest-run" tests="2" failures="0" errors="0" skipped="0">
    <testsuite name="int_tests" tests="2" disabled="0" errors="0" failures="0">
        <testcase name="test_from_json::test1.json" classname="int_tests" time="0.010"/>
        <testcase name="test_from_json::test2.json" classname="int_tests" time="0.012"/>
    </testsuite>
</testsuites>
"""
    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(xml_content, encoding="utf-8")

    res = parse_junit_xml(xml_path)
    assert res.tests == 2
    assert res.successes == 2
    assert res.failures == 0
    assert res.errors == 0
    assert len(res.incorrect_testcases) == 0
    assert res.ok is True


def test_parse_junit_xml_failure(tmp_path: Path) -> None:
    vectors_dir = tmp_path / "test_vectors"
    vectors_dir.mkdir()
    vec1 = vectors_dir / "test1.json"
    vec1.write_text('{"argv": ["bad"]}', encoding="utf-8")

    xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="nextest-run" tests="2" failures="1" errors="0" skipped="0">
    <testsuite name="int_tests" tests="2" disabled="0" errors="0" failures="1">
        <testcase name="test_from_json::test1" classname="int_tests" time="0.010">
            <failure message="assertion failed" type="test failure">
Test Failed in file: "{vec1.as_posix()}"
assertion failed: `(left == right)`
            </failure>
        </testcase>
        <testcase name="test_from_json::test2" classname="int_tests" time="0.012"/>
    </testsuite>
</testsuites>
"""
    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(xml_content, encoding="utf-8")

    res = parse_junit_xml(xml_path, vectors_dir)
    assert res.tests == 2
    assert res.successes == 1
    assert res.failures == 1
    assert len(res.incorrect_testcases) == 1
    tc = res.incorrect_testcases[0]
    assert tc.test_vector_path == vec1
    assert "test_vector_data" not in tc.model_dump()


def test_extract_compiler_errors() -> None:
    err_json = (
        '{"reason":"compiler-message","package_id":"foo","message":'
        '{"rendered":"error[E0425]: cannot find value `x` in this scope\\n '
        '--> src/main.rs:2:5\\n","level":"error","code":{"code":"E0425"}}}'
    )
    warn_json = (
        '{"reason":"compiler-message","package_id":"foo","message":'
        '{"rendered":"warning: unused variable `y`\\n","level":"warning"}}'
    )
    done_json = '{"reason":"build-finished","success":false}\n'
    stdout = f"{err_json}\n{warn_json}\n{done_json}"
    errors = extract_compiler_errors(stdout)
    assert len(errors) == 1
    assert "error[E0425]" in errors[0]


def test_runner_bin_override_env(tmp_path: Path, monkeypatch) -> None:
    captured_env: dict[str, str] = {}

    def mock_run(args, cwd, env, timeout, capture_output, text, check):
        captured_env.update(env)
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    custom_bin = tmp_path / "custom_bin"
    runner = TestRunner(bin_override=custom_bin)
    runner.run_tests(tmp_path, timeout_s=60.0)

    assert captured_env.get("TEST_DRIVER_BIN") == str(custom_bin.resolve())


def test_runner_lib_override_rlib_env(tmp_path: Path, monkeypatch) -> None:
    captured_env: dict[str, str] = {}

    def mock_run(args, cwd, env, timeout, capture_output, text, check):
        captured_env.update(env)
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    custom_rlib = tmp_path / "libdemo.rlib"
    runner = TestRunner(lib_override=custom_rlib)
    runner.run_tests(tmp_path, timeout_s=60.0)

    assert "RUSTC_WRAPPER" in captured_env
    assert "rustc_wrapper.py" in captured_env["RUSTC_WRAPPER"]
    assert captured_env.get("TEST_OVERRIDE_CRATE") == "demo"
    assert captured_env.get("TEST_OVERRIDE_RLIB") == str(custom_rlib.resolve())


def test_runner_lib_override_so_env(tmp_path: Path, monkeypatch) -> None:
    captured_env: dict[str, str] = {}

    def mock_run(args, cwd, env, timeout, capture_output, text, check):
        captured_env.update(env)
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    custom_so = tmp_path / "libdemo.so"
    runner = TestRunner(lib_override=custom_so)
    runner.run_tests(tmp_path, timeout_s=60.0)

    assert captured_env.get("TEST_DRIVER_LIB") == str(custom_so.resolve())


def test_parse_llvm_cov_json() -> None:
    from test_infrastructure.rstest.runner import parse_llvm_cov_json

    sample_json = """{
      "data": [
        {
          "files": [
            {
              "filename": "/path/to/src/main.rs",
              "summary": {
                "lines": { "count": 10, "covered": 8, "percent": 80.0 },
                "functions": { "count": 2, "covered": 2, "percent": 100.0 },
                "regions": { "count": 12, "covered": 9, "percent": 75.0 }
              }
            }
          ],
          "totals": {
            "lines": { "count": 10, "covered": 8, "percent": 80.0 },
            "functions": { "count": 2, "covered": 2, "percent": 100.0 },
            "regions": { "count": 12, "covered": 9, "percent": 75.0 }
          }
        }
      ],
      "type": "llvm.coverage.json.export"
    }"""
    cov = parse_llvm_cov_json(sample_json)
    assert cov.lines.count == 10
    assert cov.lines.covered == 8
    assert cov.lines.percent == 80.0
    assert cov.functions.percent == 100.0
    assert cov.regions.percent == 75.0
    assert len(cov.files) == 1


def test_collect_coverage_env_and_cleanup(tmp_path: Path, monkeypatch) -> None:
    captured_env: dict[str, str] = {}

    def mock_run(args, cwd, env, timeout, capture_output, text, check):
        captured_env.update(env)
        # Create a stray profraw in cwd during execution
        (cwd / "default_123_0_456.profraw").write_text("raw data", encoding="utf-8")
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout='{"type": "llvm.coverage.json.export"}'
        )

    monkeypatch.setattr(subprocess, "run", mock_run)

    runner = TestRunner()
    runner.collect_coverage(tmp_path, timeout_s=30.0)

    # Verify LLVM_PROFILE_FILE points to isolated target directory
    assert "LLVM_PROFILE_FILE" in captured_env
    assert "target/llvm-cov-target/profdata" in captured_env["LLVM_PROFILE_FILE"]

    # Verify stray profraw was cleaned up from project root
    assert not (tmp_path / "default_123_0_456.profraw").exists()


def test_runner_missing_cargo_nextest_defensive_error(
    tmp_path: Path, monkeypatch
) -> None:
    import shutil

    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: None if cmd == "cargo-nextest" else "/usr/bin/mock",
    )

    runner = TestRunner()
    res = runner.run_tests(tmp_path, timeout_s=10.0)
    assert not res.ok
    assert "cargo-nextest is required" in res.execution_error


def test_runner_missing_cargo_llvm_cov_warning(tmp_path: Path, monkeypatch) -> None:
    import shutil

    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: None if cmd == "cargo-llvm-cov" else "/usr/bin/mock",
    )

    runner = TestRunner()
    cov = runner.collect_coverage(tmp_path, timeout_s=10.0)
    assert cov is None


def test_runner_collect_coverage_missing_cargo_nextest_warning(
    tmp_path: Path, monkeypatch
) -> None:
    import shutil

    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: None if cmd == "cargo-nextest" else "/usr/bin/mock",
    )

    runner = TestRunner()
    cov = runner.collect_coverage(tmp_path, timeout_s=10.0)
    assert cov is None


def test_runner_collect_coverage_discovers_all_integration_test_files(
    tmp_path: Path, monkeypatch
) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "int_tests.rs").write_text("// int tests", encoding="utf-8")
    (tests_dir / "api_tests.rs").write_text("// api tests", encoding="utf-8")
    (tests_dir / "extra_tests.rs").write_text("// extra tests", encoding="utf-8")

    captured_args: list[str] = []

    def mock_run(args, cwd, env, timeout, capture_output, text, check):
        captured_args.extend(args)
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout='{"type": "llvm.coverage.json.export"}'
        )

    monkeypatch.setattr(subprocess, "run", mock_run)

    runner = TestRunner()
    runner.collect_coverage(tmp_path, timeout_s=10.0)

    assert "--test" in captured_args
    assert "api_tests" in captured_args
    assert "extra_tests" in captured_args
    assert "int_tests" in captured_args


def test_build_env_deterministic() -> None:
    runner = TestRunner()
    env = runner._build_env()
    assert env["SOURCE_DATE_EPOCH"] == "1700000000"
    assert env["GIT_COMMITTER_DATE"] == "2026-01-01T00:00:00Z"
    assert env["GIT_AUTHOR_DATE"] == "2026-01-01T00:00:00Z"
    assert env["TZ"] == "UTC"
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["LANG"] == "C.UTF-8"


def test_parse_junit_xml_caps_huge_failure_message(tmp_path: Path) -> None:
    from test_infrastructure.core.text import MAX_FAILURE_CHARS

    body = "noise line\n" * 200_000 + "assertion failed at the end"
    xml_path = tmp_path / "junit.xml"
    xml_path.write_text(
        '<?xml version="1.0"?><testsuites tests="1" failures="1" errors="0" '
        'skipped="0"><testsuite name="s" tests="1"><testcase name="t::a" '
        f'classname="c"><failure message="m">{body}</failure></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    res = parse_junit_xml(xml_path)
    msg = res.incorrect_testcases[0].message
    assert len(msg) < 2 * MAX_FAILURE_CHARS
    assert msg.endswith("assertion failed at the end")
    assert "[truncated" in msg


def test_extract_compiler_errors_caps_a_cascade() -> None:
    import json

    stdout = "\n".join(
        json.dumps(
            {
                "reason": "compiler-message",
                "message": {"level": "error", "rendered": f"error[E0425]: v{i}"},
            }
        )
        for i in range(500)
    )
    errors = extract_compiler_errors(stdout)
    assert errors[0] == "error[E0425]: v0"
    assert len(errors) < 50
    assert errors[-1].startswith("... and ")


def test_runner_stops_each_test_at_the_vector_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    """Each rstest test (one per vector) is stopped by nextest at the vector limit.

    The nextest call builds and then runs, so its limit is the build limit plus
    the limit for the vectors; the project's own nextest config is not touched.
    """
    vectors = tmp_path / "tests" / "test_vectors"
    vectors.mkdir(parents=True)
    for name in ("1.json", "2.json"):
        (vectors / name).write_text("{}", encoding="utf-8")
    calls: list[dict[str, object]] = []

    def mock_run(args, cwd, env, timeout, capture_output, text, check):
        calls.append({"args": args, "timeout": timeout})
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="")

    monkeypatch.setattr(subprocess, "run", mock_run)

    TestRunner(vector_timeout_s=7.0).run_tests(tmp_path, timeout_s=60.0)

    args = calls[0]["args"]
    assert isinstance(args, list)
    tool_config = args[args.index("--tool-config-file") + 1]
    limits = tmp_path.resolve() / "target" / "testinfra" / "nextest-limits.toml"
    assert tool_config == f"testinfra:{limits}"
    assert 'slow-timeout = { period = "7s", terminate-after = 1 }' in (
        limits.read_text(encoding="utf-8")
    )
    assert calls[0]["timeout"] == 60.0 + 2 * (7.0 + 15.0) + 60.0
    assert "slow-timeout" not in (tmp_path / ".config" / "nextest.toml").read_text(
        encoding="utf-8"
    )


def test_runner_reports_which_limit_stopped_the_test_run(
    tmp_path: Path, monkeypatch
) -> None:
    def timed_out(args, cwd, env, timeout, capture_output, text, check):
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(subprocess, "run", timed_out)

    res = TestRunner(vector_timeout_s=5.0).run_tests(tmp_path, timeout_s=10.0)

    assert res.execution_error == "Test run timed out after 90s"
