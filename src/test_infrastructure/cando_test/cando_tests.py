#!/usr/bin/env python3

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import tomlkit


class CandoTests:
    def __init__(
        self,
        timeout: float = 300,
        global_toolchain: str | None = None,
        cando2_path: Path | None = None,
    ):
        self.timeout = timeout
        self.global_toolchain = global_toolchain
        self.cando2_path = (
            cando2_path.resolve() if cando2_path else self.get_local_cando2_path()
        )
        self._runner_staged: set[Path] = set()
        self._binrunner_exe: Path | None = None

    @staticmethod
    def get_local_cando2_path() -> Path:
        """Returns the absolute path to the local cando2 resource."""
        script_root = Path(__file__).resolve().parent
        return script_root / "resources" / "cando2"

    def run_tests(
        self,
        timeout: float | None = None,
        cwd: Path | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Orchestrates the full testing lifecycle for a Rust project."""
        timeout = timeout or self.timeout
        input_dir = (cwd if cwd else Path.cwd()).resolve()

        if (input_dir / "Cargo.toml").exists():
            project_dir = input_dir
            benchmark_root = (
                input_dir.parent
                if (input_dir.parent / "test_vectors").exists()
                else input_dir
            )
        elif (input_dir / "translated_rust" / "Cargo.toml").exists():
            project_dir = input_dir / "translated_rust"
            benchmark_root = input_dir
        else:
            return (
                {},
                f"Cargo.toml not found in {input_dir} or {input_dir}/translated_rust",
            )

        test_vectors_dir = (
            project_dir / "test_vectors"
            if (project_dir / "test_vectors").exists()
            else benchmark_root / "test_vectors"
        )
        if not test_vectors_dir.exists():
            return {}, f"test_vectors directory not found in {test_vectors_dir}"

        source_runner_dir = (
            project_dir / "runner"
            if (project_dir / "runner").exists()
            else benchmark_root / "runner"
        )

        try:
            target_dir = project_dir / "target"
            self._build_project(project_dir, target_dir, timeout)

            is_library = (source_runner_dir / "Cargo.toml").exists()

            if is_library:
                staged_runner_dir = self._stage_runner(project_dir, source_runner_dir)
                runner_exe = self._build_custom_runner(staged_runner_dir, timeout)
                subcommand = "lib"
            else:
                runner_exe = self._build_binrunner(timeout, project_dir)
                subcommand = "bin"

            results = self._run_cando2(
                benchmark_root, runner_exe, subcommand, test_vectors_dir, timeout
            )
            return results, ""

        except Exception as e:
            return {}, str(e)

    def _stage_runner(self, project_dir: Path, source_runner_dir: Path) -> Path:
        """
        Copies `runner/` into a build-only location before patching its
        Cargo.toml, so we never modify files in the source tree.
        """
        staged_dir = project_dir / ".staged_runner"

        if project_dir in self._runner_staged and staged_dir.exists():
            return staged_dir

        if not self.cando2_path.exists():
            raise RuntimeError(f"Local cando2 not found at {self.cando2_path}")

        if staged_dir.exists():
            shutil.rmtree(staged_dir)
        shutil.copytree(source_runner_dir, staged_dir)

        self._patch_runner_dependencies(staged_dir, self.cando2_path, project_dir)

        self._runner_staged.add(project_dir)
        return staged_dir

    def _patch_runner_dependencies(
        self, runner_dir: Path, local_cando2: Path, root_dir: Path
    ):
        for cargo_toml in runner_dir.rglob("Cargo.toml"):
            original_content = cargo_toml.read_text(encoding="utf-8")
            doc = tomlkit.parse(original_content)
            changed = False

            if "workspace" not in doc:
                doc["workspace"] = tomlkit.table()
                changed = True

            # Ensure package name is unique to the worker directory
            # to avoid overwrite races in shared CARGO_TARGET_DIR.
            if "package" in doc and "name" in doc["package"]:
                pkg_name = str(doc["package"]["name"])
                hash_suffix = hashlib.md5(root_dir.as_posix().encode()).hexdigest()[:8]
                expected_suffix = f"_hash_{hash_suffix}"

                if not pkg_name.endswith(expected_suffix):
                    new_name = (
                        re.sub(r"_hash_[a-f0-9]{8}$", "", pkg_name) + expected_suffix
                    )
                    if new_name != pkg_name:
                        doc["package"]["name"] = new_name
                        changed = True

            expected_path = str(local_cando2.resolve())
            for section in ["dependencies", "dev-dependencies"]:
                if section in doc and "cando2" in doc[section]:
                    dep = doc[section]["cando2"]
                    if isinstance(dep, dict) and dep.get("path") != expected_path:
                        dep["path"] = expected_path
                        changed = True

            if changed:
                new_content = tomlkit.dumps(doc)
                if new_content != original_content:
                    cargo_toml.write_text(new_content, encoding="utf-8")

    def _build_project(self, project_dir: Path, target_dir: Path, timeout: float):
        """Compiles the candidate directly into `target`."""
        print(f"Building project in {project_dir} (--target-dir {target_dir})")
        try:
            subprocess.run(
                ["cargo", "build", "--release", "--target-dir", str(target_dir)],
                cwd=project_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            self._copy_so_deps(target_dir)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Project build failed:\n{e.stderr}") from e

    @staticmethod
    def _copy_so_deps(target_dir: Path):
        """Workaround for some tools placing .so files in deps/."""
        release_dir = target_dir / "release"
        deps_dir = release_dir / "deps"
        if deps_dir.exists():
            for so_file in deps_dir.glob("*.so"):
                dest = release_dir / so_file.name
                if not dest.exists() or so_file.stat().st_mtime > dest.stat().st_mtime:
                    shutil.copy2(so_file, dest)

    def _get_runner_env(self, project_dir: Path | None = None) -> dict[str, str]:
        env = os.environ.copy()
        if self.global_toolchain:
            env["RUSTUP_TOOLCHAIN"] = self.global_toolchain
        elif project_dir:
            toolchain_file = project_dir / "rust-toolchain"
            if toolchain_file.exists():
                env["RUSTUP_TOOLCHAIN"] = toolchain_file.read_text(
                    encoding="utf-8"
                ).strip()

        # Use a shared target directory for all runners to cache cando2 dependencies.
        shared_target = self.cando2_path.resolve() / "target"
        env["CARGO_TARGET_DIR"] = str(shared_target)

        return env

    def _build_custom_runner(self, runner_dir: Path, timeout: float) -> Path:
        """Compiles a project-specific `harness!`-based library runner."""
        print(f"Building custom runner in {runner_dir}")
        try:
            subprocess.run(
                ["cargo", "build", "--release"],
                cwd=runner_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self._get_runner_env(runner_dir),
            )

            cargo_toml = runner_dir / "Cargo.toml"
            doc = tomlkit.parse(cargo_toml.read_text(encoding="utf-8"))
            runner_name = str(doc["package"]["name"])

            shared_target = self.cando2_path.resolve() / "target"
            release_bin = shared_target / "release" / runner_name

            if not release_bin.exists():
                raise FileNotFoundError(
                    f"Runner binary {release_bin} not found after build"
                )

            return release_bin

        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Runner build failed:\n{e.stderr}") from e

    def _build_binrunner(self, timeout: float, project_dir: Path | None = None) -> Path:
        """
        Builds cando2's own generic `cando_binrunner` binary. Unlike the
        library harness, this isn't project-specific, so it's built once per
        cando2 checkout and reused for every binary project.
        """
        if self._binrunner_exe and self._binrunner_exe.exists():
            return self._binrunner_exe

        print(f"Building cando2 binrunner from {self.cando2_path}")
        try:
            subprocess.run(
                ["cargo", "build", "--release", "--bin", "cando_binrunner"],
                cwd=self.cando2_path,
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self._get_runner_env(project_dir),
            )
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"cando_binrunner build failed:\n{e.stderr}") from e

        shared_target = self.cando2_path.resolve() / "target"
        exe = shared_target / "release" / "cando_binrunner"
        if not exe.exists():
            raise FileNotFoundError(f"cando_binrunner not found at {exe} after build")

        self._binrunner_exe = exe
        return exe

    def _run_cando2(
        self,
        root_dir: Path,
        runner_exe: Path,
        subcommand: str,
        test_vectors_dir: Path,
        timeout: float,
    ) -> dict[str, Any]:
        """
        Runs the test vector suite with a single cando2 invocation
        (`lib` or `bin` subcommand), and parses cando2's own structured,
        per-vector JSON report.
        """
        test_vectors = sorted(test_vectors_dir.glob("*.json"))
        print(
            f"Running {len(test_vectors)} test vector(s) via `cando2 {subcommand}`..."
        )

        report_path = root_dir / f".cando2_{subcommand}_report.json"
        if report_path.exists():
            report_path.unlink()

        per_vector_timeout = int(timeout)
        overall_timeout = per_vector_timeout * max(len(test_vectors), 1) + 60

        cmd = [
            str(runner_exe.resolve()),
            "--test-root-dir",
            str(root_dir.resolve()),
            "--rust",
            "--log-level",
            "none",
            "--output",
            str(report_path),
            "--timeout",
            str(per_vector_timeout),
            subcommand,
        ]

        try:
            proc = subprocess.run(
                cmd,
                cwd=root_dir,
                check=False,
                capture_output=True,
                text=True,
                timeout=overall_timeout,
            )
        except subprocess.TimeoutExpired:
            return self._all_error(test_vectors, "Timeout running cando2")

        if not report_path.exists():
            message = (
                f"cando2 {subcommand} runner failed before producing a report "
                f"(exit code {proc.returncode}).\n"
                f"stdout:\n{proc.stdout}\n"
                f"stderr:\n{proc.stderr}"
            )
            return self._all_error(test_vectors, message)

        try:
            report = json.loads(report_path.read_text())
        except json.JSONDecodeError as e:
            return self._all_error(test_vectors, f"Couldn't parse cando2 report: {e}")

        stats = {"success": 0, "failure": 0, "error": 0, "skipped": 0}
        incorrect_testcases = []

        for key, result in report.items():
            name = key[:-5] if key.endswith(".json") else key
            bucket, message = self._classify_outcome(result)
            stats[bucket] += 1
            print(f"  {name} ... {bucket.upper()}")
            if bucket in ("failure", "error"):
                incorrect_testcases.append(
                    {"name": name, "outcome": result.get("result"), "message": message}
                )

        return {
            "tests": len(report),
            "successes": stats["success"],
            "failures": stats["failure"],
            "errors": stats["error"],
            "skipped": stats["skipped"],
            "incorrect_testcases": incorrect_testcases,
        }

    @staticmethod
    def _classify_outcome(result: dict[str, Any]) -> tuple[str, str | None]:
        """Maps one entry of cando2's `TestOutcome` JSON report to (bucket, message)."""
        outcome = result.get("result")

        if outcome in ("Pass", "NoCompare", "Benchmark"):
            return "success", None
        if outcome == "Skip":
            return "skipped", None
        if outcome == "VectorComparisonFailed":
            diff_val = result.get("diff")
            return "failure", str(diff_val) if diff_val is not None else None
        if outcome == "Timeout":
            return "failure", "Timeout"
        if outcome == "BenchFail":
            msg_val = result.get("message")
            return "failure", str(msg_val) if msg_val is not None else None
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
    def _all_error(test_vectors: list[Path], message: str) -> dict[str, Any]:
        return {
            "tests": len(test_vectors),
            "successes": 0,
            "failures": 0,
            "errors": len(test_vectors),
            "skipped": 0,
            "incorrect_testcases": [
                {"name": v.stem, "error": message} for v in test_vectors
            ],
        }


def print_results(results: dict[str, Any]):
    print()
    print("=" * 60)
    print("Cando2 Test Results")
    print("=" * 60)
    print(f"Tests:     {results.get('tests', 0)}")
    print(f"Successes: {results.get('successes', 0)}")
    print(f"Failures:  {results.get('failures', 0)}")
    print(f"Errors:    {results.get('errors', 0)}")
    print(f"Skipped:   {results.get('skipped', 0)}")

    incorrect = results.get("incorrect_testcases", [])
    if incorrect:
        print()
        print("Incorrect test cases:")
        print()
        for testcase in incorrect:
            print(json.dumps(testcase, indent=2))


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("project_dir", type=str)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument(
        "--runner-toolchain",
        type=str,
        default=None,
        help="Toolchain to use for building the harness runner",
    )
    parser.add_argument(
        "--cando2",
        type=str,
        default=None,
        help="Path to the local cando2 checkout",
    )
    return parser


def main():
    args = get_parser().parse_args()

    project_dir = Path(args.project_dir).resolve()
    if not project_dir.exists():
        raise SystemExit(f"Project directory does not exist: {project_dir}")

    cando2_path = Path(args.cando2).resolve() if args.cando2 else None

    tester = CandoTests(
        timeout=args.timeout,
        global_toolchain=args.runner_toolchain,
        cando2_path=cando2_path,
    )
    results, error = tester.run_tests(cwd=project_dir)

    if error:
        print(f"ERROR: {error}")
        raise SystemExit(1)

    print_results(results)

    if results.get("failures", 0) > 0 or results.get("errors", 0) > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
