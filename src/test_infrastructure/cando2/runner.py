from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import tomlkit

from test_infrastructure.cando2.models import (
    Cando2RunResult,
    Cando2TestCaseFailure,
)
from test_infrastructure.cando2.preparer import (
    Cando2Layout,
    Cando2Preparer,
    detect_project_kind,
    get_local_cando2_path,
)

logger = logging.getLogger(__name__)


def extract_compiler_errors(output: str) -> list[str]:
    """Extract compiler error messages from cargo json or stderr output."""
    errors: list[str] = []
    seen: set[str] = set()

    for line in output.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                dct = json.loads(line)
                if dct.get("reason") == "compiler-message":
                    msg = dct.get("message") or {}
                    if msg.get("level") == "error":
                        rendered = (msg.get("rendered") or "").strip()
                        if rendered and rendered not in seen:
                            seen.add(rendered)
                            errors.append(rendered)
            except json.JSONDecodeError:
                pass

    if not errors and ("error:" in output or "error[" in output):
        error_lines = [
            ln for ln in output.splitlines() if ln.startswith("error") or "error[" in ln
        ]
        for el in error_lines:
            el_clean = el.strip()
            if el_clean and el_clean not in seen:
                seen.add(el_clean)
                errors.append(el_clean)

    return errors


class Cando2Runner:
    """Orchestrates candidate compilation and cando2 harness runner execution."""

    __test__ = False

    def __init__(
        self,
        cando2_path: Path | None = None,
        runner_toolchain: str | None = "1.94.1",
    ) -> None:
        self.cando2_path = (
            cando2_path.resolve() if cando2_path else get_local_cando2_path()
        )
        self.runner_toolchain = runner_toolchain
        self._binrunner_exe: Path | None = None

    def _get_runner_env(self, runner_dir: Path | None = None) -> dict[str, str]:
        env = os.environ.copy()
        if self.runner_toolchain:
            env["RUSTUP_TOOLCHAIN"] = self.runner_toolchain

        shared_target = self.cando2_path.resolve() / "target"
        env["CARGO_TARGET_DIR"] = str(shared_target)
        return env

    def build_project(
        self,
        project_dir: Path,
        target_dir: Path,
        timeout_s: float,
    ) -> tuple[bool, list[str], str]:
        """Compiles the candidate project directly into `target_dir`."""
        cmd = [
            "cargo",
            "build",
            "--release",
            "--target-dir",
            str(target_dir),
            "--message-format=json",
        ]
        logger.debug(
            "Building project in %s (--target-dir %s)", project_dir, target_dir
        )
        try:
            proc = subprocess.run(
                cmd,
                cwd=project_dir,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            compiler_errors = extract_compiler_errors(proc.stdout)
            if not compiler_errors and proc.returncode != 0:
                compiler_errors = extract_compiler_errors(proc.stderr)

            if proc.returncode != 0:
                err_msg = (
                    proc.stderr.strip()
                    or f"cargo build exited with code {proc.returncode}"
                )
                return False, compiler_errors, err_msg

            self._copy_so_deps(target_dir)
            return True, [], ""
        except subprocess.TimeoutExpired:
            return False, [], f"Project compilation timed out after {timeout_s}s"
        except Exception as e:
            return False, [], str(e)

    @staticmethod
    def _copy_so_deps(target_dir: Path) -> None:
        """Copies any .so libraries from deps/ to release/ if present."""
        release_dir = target_dir / "release"
        deps_dir = release_dir / "deps"
        if deps_dir.exists():
            for so_file in deps_dir.glob("*.so"):
                dest = release_dir / so_file.name
                if not dest.exists() or so_file.stat().st_mtime > dest.stat().st_mtime:
                    shutil.copy2(so_file, dest)

    def build_custom_runner(
        self,
        staged_runner_dir: Path,
        timeout_s: float,
    ) -> Path:
        """Compiles the project-specific custom harness runner."""
        logger.debug("Building custom runner in %s", staged_runner_dir)
        proc = subprocess.run(
            ["cargo", "build", "--release"],
            cwd=staged_runner_dir,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=self._get_runner_env(staged_runner_dir),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Runner build failed:\n{proc.stderr}")

        cargo_toml = staged_runner_dir / "Cargo.toml"
        doc = tomlkit.parse(cargo_toml.read_text(encoding="utf-8"))
        runner_name = str(doc["package"]["name"])

        shared_target = self.cando2_path.resolve() / "target"
        release_bin = shared_target / "release" / runner_name

        if not release_bin.exists():
            raise FileNotFoundError(
                f"Runner binary {release_bin} not found after build"
            )

        return release_bin

    def build_binrunner(self, timeout_s: float) -> Path:
        """Builds generic cando_binrunner binary from cando2."""
        if self._binrunner_exe and self._binrunner_exe.exists():
            return self._binrunner_exe

        logger.debug("Building cando2 binrunner from %s", self.cando2_path)
        proc = subprocess.run(
            ["cargo", "build", "--release", "--bin", "cando_binrunner"],
            cwd=self.cando2_path,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=self._get_runner_env(),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"cando_binrunner build failed:\n{proc.stderr}")

        shared_target = self.cando2_path.resolve() / "target"
        exe = shared_target / "release" / "cando_binrunner"
        if not exe.exists():
            raise FileNotFoundError(f"cando_binrunner not found at {exe} after build")

        self._binrunner_exe = exe
        return exe

    def run_tests(
        self,
        project_dir: Path,
        *,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> Cando2RunResult:
        cwd = project_dir.resolve()
        layout = Cando2Layout(cwd)

        kind = detect_project_kind(cwd)
        test_vectors_dir = layout.find_test_vectors_dir()
        if not test_vectors_dir or not test_vectors_dir.exists():
            return Cando2RunResult(
                execution_error=f"test_vectors directory not found for {cwd}"
            )

        test_vectors = sorted(test_vectors_dir.glob("*.json"))

        target_dir = cwd / "target"
        ok, comp_errs, exec_err = self.build_project(cwd, target_dir, timeout_s)
        if not ok:
            return Cando2RunResult(
                tests=len(test_vectors),
                compiler_errors=comp_errs,
                execution_error=exec_err,
            )

        try:
            if kind == "lib":
                staged_runner = layout.staged_runner_dir
                if not staged_runner.exists():
                    source_runner = layout.find_runner_dir()
                    if not source_runner:
                        return Cando2RunResult(
                            tests=len(test_vectors),
                            execution_error=(
                                "No runner directory found for library project"
                            ),
                        )
                    preparer = Cando2Preparer(cwd, self.cando2_path)
                    staged_runner = preparer.stage_runner(source_runner)

                runner_exe = self.build_custom_runner(staged_runner, timeout_s)
                subcommand = "lib"
            else:
                runner_exe = self.build_binrunner(timeout_s)
                subcommand = "bin"
        except Exception as e:
            return Cando2RunResult(
                tests=len(test_vectors),
                execution_error=f"Failed to build cando2 runner: {e}",
            )

        report_path = layout.report_path(subcommand)
        if report_path.exists():
            report_path.unlink()

        per_vector_timeout = int(timeout_s)
        overall_timeout = per_vector_timeout * max(len(test_vectors), 1) + 60

        benchmark_root = cwd.parent if (cwd.parent / "test_vectors").exists() else cwd

        cmd = [
            str(runner_exe.resolve()),
            "--test-root-dir",
            str(benchmark_root.resolve()),
            "--rust",
            "--log-level",
            "none",
            "--output",
            str(report_path.resolve()),
            "--timeout",
            str(per_vector_timeout),
            subcommand,
        ]

        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                check=False,
                capture_output=True,
                text=True,
                timeout=overall_timeout,
            )
        except subprocess.TimeoutExpired:
            return self._create_all_error(test_vectors, "Timeout running cando2")

        if not report_path.exists():
            msg = (
                f"cando2 {subcommand} runner failed before producing a report "
                f"(exit code {proc.returncode}).\n"
                f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
            )
            return self._create_all_error(test_vectors, msg)

        try:
            report_text = report_path.read_text(encoding="utf-8")
            report: dict[str, Any] = json.loads(report_text)
        except Exception as e:
            return self._create_all_error(
                test_vectors, f"Could not parse cando2 report: {e}"
            )
        finally:
            if report_path.exists():
                report_path.unlink()

        stats = {"success": 0, "failure": 0, "error": 0, "skipped": 0}
        incorrect_testcases: list[Cando2TestCaseFailure] = []

        for key, result in report.items():
            name = key[:-5] if key.endswith(".json") else key
            bucket, msg = self._classify_outcome(result)
            stats[bucket] += 1

            if bucket in ("failure", "error"):
                diff_val = result.get("diff")
                vector_file = test_vectors_dir / f"{name}.json"
                vec_path = vector_file if vector_file.exists() else None
                vec_data = None
                if vec_path:
                    with contextlib.suppress(Exception):
                        vec_data = json.loads(vec_path.read_text(encoding="utf-8"))

                incorrect_testcases.append(
                    Cando2TestCaseFailure(
                        name=name,
                        outcome=result.get("result"),
                        message=msg,
                        diff=str(diff_val) if diff_val else None,
                        test_vector_path=vec_path,
                        test_vector_data=vec_data,
                    )
                )

        return Cando2RunResult(
            tests=len(report),
            successes=stats["success"],
            failures=stats["failure"],
            errors=stats["error"],
            skipped=stats["skipped"],
            incorrect_testcases=incorrect_testcases,
        )

    @staticmethod
    def _classify_outcome(result: dict[str, Any]) -> tuple[str, str | None]:
        outcome = result.get("result")
        if outcome in ("Pass", "NoCompare", "Benchmark"):
            return "success", None
        if outcome == "Skip":
            return "skipped", None
        if outcome == "VectorComparisonFailed":
            diff_val = result.get("diff")
            return (
                "failure",
                str(diff_val) if diff_val is not None else "Vector comparison failed",
            )
        if outcome == "Timeout":
            return "failure", "Timeout"
        if outcome == "BenchFail":
            msg_val = result.get("message")
            return (
                "failure",
                str(msg_val) if msg_val is not None else "Benchmark failed",
            )
        if outcome in ("Panic", "SegmentationFault"):
            out = result.get("output", {})
            return "failure", (
                f"{outcome}\nstdout:\n{out.get('stdout', '')}\n"
                f"stderr:\n{out.get('stderr', '')}"
            )
        if outcome == "UnknownFailure":
            out = result.get("output", {})
            return "failure", (
                f"Unknown failure (wait_status={result.get('wait_status')})\n"
                f"stdout:\n{out.get('stdout', '')}\nstderr:\n{out.get('stderr', '')}"
            )
        return "error", f"Unrecognized outcome from cando2: {outcome!r}"

    @staticmethod
    def _create_all_error(test_vectors: list[Path], message: str) -> Cando2RunResult:
        return Cando2RunResult(
            tests=len(test_vectors),
            errors=len(test_vectors),
            execution_error=message,
            incorrect_testcases=[
                Cando2TestCaseFailure(name=v.stem, message=message)
                for v in test_vectors
            ],
        )
