from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path

from bs4 import BeautifulSoup

from test_infrastructure.core.coverage import parse_llvm_cov_json
from test_infrastructure.core.models import DEFAULT_VECTOR_TIMEOUT_S
from test_infrastructure.core.process import (
    describe_timeout,
    get_deterministic_env,
    run_process_isolated,
    vector_run_timeout,
)
from test_infrastructure.core.text import cap_messages, truncate_middle
from test_infrastructure.rstest.models import (
    CoverageSummary,
    TestCaseFailure,
    TestRunResult,
)
from test_infrastructure.rstest.preparer import ensure_nextest_config

logger = logging.getLogger(__name__)

_FILENAME_IN_FAILURE_PATTERN = re.compile(r'Test Failed in file:\s*"([^"]+)"')


def parse_junit_xml(
    xml_path: Path,
    test_vectors_dir: Path | None = None,
) -> TestRunResult:
    if not xml_path.exists():
        logger.warning("JUnit XML not found at %s", xml_path)
        return TestRunResult()

    with xml_path.open("rt", encoding="utf-8") as fp:
        soup = BeautifulSoup(fp, "xml")

    tests = 0
    errors = 0
    failures = 0
    skipped = 0
    incorrect_testcases: list[TestCaseFailure] = []

    testsuites = soup.find_all("testsuite")
    for testsuite in testsuites:
        tests += int(str(testsuite.get("tests", "0")))
        errors += int(str(testsuite.get("errors", "0")))
        failures += int(str(testsuite.get("failures", "0")))
        skipped += int(str(testsuite.get("skipped", "0")))

        for testcase in testsuite.find_all("testcase"):
            failure_tag = testcase.find("failure") or testcase.find("error")
            if not failure_tag:
                continue

            tc_name = str(testcase.get("name") or "unknown")
            content = truncate_middle(failure_tag.get_text().strip())

            vector_path: Path | None = None

            match = _FILENAME_IN_FAILURE_PATTERN.search(content)
            if match:
                vector_path = Path(match.group(1))

            if not vector_path and test_vectors_dir and test_vectors_dir.exists():
                for p in sorted(test_vectors_dir.glob("*.json")):
                    stem = p.stem.replace("-", "_")
                    if stem in tc_name:
                        vector_path = p
                        break

            incorrect_testcases.append(
                TestCaseFailure(
                    name=tc_name,
                    message=content,
                    test_vector_path=vector_path,
                )
            )

    successes = max(0, tests - failures - errors - skipped)
    return TestRunResult(
        successes=successes,
        failures=failures,
        errors=errors,
        skipped=skipped,
        incorrect_testcases=incorrect_testcases,
    )


def extract_compiler_errors(stdout: str) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()

    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue

        try:
            dct = json.loads(line)
        except json.JSONDecodeError:
            continue

        if dct.get("reason") != "compiler-message":
            continue

        msg = dct.get("message") or {}
        if msg.get("level") != "error":
            continue

        rendered = (msg.get("rendered") or "").strip()
        if rendered and rendered not in seen:
            seen.add(rendered)
            errors.append(rendered)

    return cap_messages(errors)


class TestRunner:
    """Executes cargo nextest (or cargo test) and collects structured test results."""

    __test__ = False

    def __init__(
        self,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        vector_timeout_s: float = DEFAULT_VECTOR_TIMEOUT_S,
    ):
        self.bin_override = bin_override
        self.lib_override = lib_override
        self.vector_timeout_s = vector_timeout_s

    def _write_nextest_limits(self, cwd: Path) -> Path:
        """Writes nextest's per-test limit (`--vector-timeout`) under `target/`.

        Passed as a tool config file, so the project's own `.config/nextest.toml`
        still takes precedence and is never rewritten by `run`.
        """
        path = cwd / "target" / "testinfra" / "nextest-limits.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        period = max(1, round(self.vector_timeout_s))
        path.write_text(
            "[profile.default]\n"
            f'slow-timeout = {{ period = "{period}s", terminate-after = 1 }}\n',
            encoding="utf-8",
        )
        return path

    def _build_env(
        self,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, str]:
        env = get_deterministic_env(extra_env=extra_env)

        bin_over = bin_override or self.bin_override
        lib_over = lib_override or self.lib_override

        if bin_over is not None:
            resolved_bin = bin_over.resolve()
            env["TEST_DRIVER_BIN"] = str(resolved_bin)
            logger.debug("Running tests with TEST_DRIVER_BIN=%s", resolved_bin)

        if lib_over is not None:
            resolved_lib = lib_over.resolve()
            if resolved_lib.suffix == ".rlib":
                crate_name = resolved_lib.stem.removeprefix("lib")
                wrapper_path = Path(__file__).resolve().parent / "rustc_wrapper.py"
                if wrapper_path.exists():
                    current_mode = wrapper_path.stat().st_mode
                    wrapper_path.chmod(current_mode | 0o755)
                env["RUSTC_WRAPPER"] = str(wrapper_path)
                env["TEST_OVERRIDE_CRATE"] = crate_name
                env["TEST_OVERRIDE_RLIB"] = str(resolved_lib)
                logger.debug(
                    "Running tests with RUSTC_WRAPPER=%s for crate %s=%s",
                    wrapper_path,
                    crate_name,
                    resolved_lib,
                )
            else:
                env["TEST_DRIVER_LIB"] = str(resolved_lib)
                logger.debug("Running tests with TEST_DRIVER_LIB=%s", resolved_lib)

        return env

    def collect_coverage(
        self,
        project_dir: Path,
        *,
        timeout_s: float,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> CoverageSummary | None:
        """Executes cargo llvm-cov to extract structured coverage metrics."""
        cwd = project_dir.resolve()
        bin_over = bin_override or self.bin_override
        env = self._build_env(
            bin_override=bin_override,
            lib_override=lib_override,
            extra_env=extra_env,
        )

        if shutil.which("cargo-llvm-cov") is None:
            logger.warning(
                "cargo-llvm-cov is required for code coverage collection but was "
                "not found in PATH. Install it via: cargo install cargo-llvm-cov"
            )
            return None

        if shutil.which("cargo-nextest") is None:
            logger.warning(
                "cargo-nextest is required for code coverage collection in the "
                "'rstest' strategy but was not found in PATH. "
                "Install it via: cargo install cargo-nextest"
            )
            return None

        profdata_dir = cwd / "target" / "llvm-cov-target" / "profdata"
        profdata_dir.mkdir(parents=True, exist_ok=True)
        env["LLVM_PROFILE_FILE"] = str(profdata_dir / "%m_%p.profraw")

        try:
            if bin_over is not None and bin_over.exists():
                # 1. Run tests with --no-report so child process emits profraw counters
                run_args = [
                    "cargo",
                    "llvm-cov",
                    "--test",
                    "int_tests",
                    "--no-report",
                    "--",
                    "--test-threads=1",
                ]
                run_process_isolated(
                    run_args,
                    cwd=cwd,
                    env=env,
                    timeout_s=timeout_s,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                # 2. Sync override binary into llvm-cov build destination
                target_bin = (
                    cwd / "target" / "llvm-cov-target" / "debug" / bin_over.name
                )
                if target_bin.parent.exists():
                    target_bin.unlink(missing_ok=True)
                    shutil.copy2(bin_over, target_bin)

                # 3. Generate summary report
                rep_args = [
                    "cargo",
                    "llvm-cov",
                    "report",
                    "--json",
                    "--summary-only",
                ]
                proc = run_process_isolated(
                    rep_args,
                    cwd=cwd,
                    env=env,
                    timeout_s=timeout_s,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return parse_llvm_cov_json(proc.stdout)
                return None

            test_files = sorted(
                p.stem for p in (cwd / "tests").glob("*.rs") if p.is_file()
            )
            args = [
                "cargo",
                "llvm-cov",
                "nextest",
            ]
            for test_stem in test_files:
                args.extend(["--test", test_stem])
            if not test_files:
                args.extend(["--test", "int_tests"])
            args.extend(
                [
                    "--json",
                    "--summary-only",
                    "--no-fail-fast",
                ]
            )
            proc = run_process_isolated(
                args,
                cwd=cwd,
                env=env,
                timeout_s=timeout_s,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return parse_llvm_cov_json(proc.stdout)
            logger.debug(
                "cargo llvm-cov returned %d: %s",
                proc.returncode,
                proc.stderr.strip(),
            )
            return None
        except Exception as e:
            logger.debug("Coverage collection failed: %s", e)
            return None
        finally:
            for p in cwd.glob("*.profraw"):
                with contextlib.suppress(OSError):
                    p.unlink()

    def run_tests(
        self,
        project_dir: Path,
        *,
        timeout_s: float,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        extra_env: dict[str, str] | None = None,
        collect_coverage: bool = False,
    ) -> TestRunResult:
        cwd = project_dir.resolve()

        if shutil.which("cargo-nextest") is None:
            return TestRunResult(
                execution_error=(
                    "cargo-nextest is required by the 'rstest' strategy but was "
                    "not found in PATH. Install it via: cargo install cargo-nextest"
                )
            )

        ensure_nextest_config(cwd)
        xml_path = cwd / "target" / "nextest" / "default" / "junit.xml"
        test_vectors_dir = cwd / "tests" / "test_vectors"

        # Remove stale junit xml if present
        if xml_path.exists():
            xml_path.unlink()

        # One nextest call builds and then runs every test (one per vector), each
        # stopped at the vector limit; `timeout_s` is the build's share.
        n_vectors = len(list(test_vectors_dir.glob("*.json")))
        timeout = timeout_s + vector_run_timeout(n_vectors, self.vector_timeout_s)
        limits = self._write_nextest_limits(cwd)
        args = [
            "cargo",
            "nextest",
            "run",
            "--no-fail-fast",
            "--cargo-message-format",
            "json",
            "--tool-config-file",
            f"testinfra:{limits}",
        ]

        env = self._build_env(
            bin_override=bin_override,
            lib_override=lib_override,
            extra_env=extra_env,
        )

        try:
            proc = run_process_isolated(
                args,
                cwd=cwd,
                env=env,
                timeout_s=timeout,
                capture_output=True,
                text=True,
                check=False,
            )

            result = parse_junit_xml(xml_path, test_vectors_dir)
            compiler_errors = extract_compiler_errors(proc.stdout)

            execution_error = ""
            if proc.returncode != 0 and result.tests == 0 and not compiler_errors:
                execution_error = (
                    truncate_middle(proc.stderr.strip())
                    or f"cargo nextest exited with code {proc.returncode}"
                )

            coverage: CoverageSummary | None = None
            if (
                collect_coverage
                and result.ok
                and not compiler_errors
                and not execution_error
            ):
                coverage = self.collect_coverage(
                    cwd,
                    timeout_s=timeout,
                    bin_override=bin_override,
                    lib_override=lib_override,
                    extra_env=extra_env,
                )

            return TestRunResult(
                successes=result.successes,
                failures=result.failures,
                errors=result.errors,
                skipped=result.skipped,
                incorrect_testcases=result.incorrect_testcases,
                compiler_errors=compiler_errors,
                execution_error=execution_error,
                coverage=coverage,
            )

        except subprocess.TimeoutExpired as e:
            return TestRunResult(execution_error=describe_timeout(e, "Test run"))
        except FileNotFoundError:
            return TestRunResult(
                execution_error="cargo or cargo-nextest executable not found"
            )
        except Exception as e:
            logger.exception("Unexpected error during test execution")
            return TestRunResult(execution_error=str(e))
