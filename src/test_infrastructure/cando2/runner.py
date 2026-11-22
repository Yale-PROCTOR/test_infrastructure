from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import tomlkit

from test_infrastructure.cando2.asan import (
    ASAN_TARGET,
    CANDIDATE_PROFILE_ENV,
    CANDIDATE_RUSTFLAGS,
    DEFAULT_ASAN_TOOLCHAIN,
    RUNNER_RUSTFLAGS,
    asan_options,
    asan_toolchain,
    parse_ub_check,
    read_asan_reports,
)
from test_infrastructure.cando2.models import (
    DEFAULT_RUNNER_TOOLCHAIN,
    Cando2RunResult,
    Cando2TestCaseFailure,
    Cando2VectorFinding,
)
from test_infrastructure.cando2.preparer import (
    Cando2Layout,
    detect_project_kind,
    get_local_cando2_path,
)
from test_infrastructure.cando2.ub import crash_reason, is_unmarked_draft, mark_has_ub
from test_infrastructure.core.coverage import CoverageSummary, parse_llvm_cov_json
from test_infrastructure.core.models import DEFAULT_VECTOR_TIMEOUT_S
from test_infrastructure.core.process import (
    VECTOR_OVERHEAD_S,
    describe_timeout,
    get_deterministic_env,
    run_process_isolated,
    sanitized_vector_timeout,
    vector_run_timeout,
)
from test_infrastructure.core.sanitizer import VectorSanitizer
from test_infrastructure.core.text import cap_messages, truncate_middle
from test_infrastructure.rstest.preparer import get_crate_name

logger = logging.getLogger(__name__)


def runner_hash(project_dir: Path) -> str:
    """Short id of a project path; keeps runners apart in the shared target."""
    return hashlib.md5(project_dir.resolve().as_posix().encode()).hexdigest()[:8]


def safe_copy_file(src: Path, dest: Path) -> None:
    """Copies src to dest, unlinking dest first to prevent ETXTBSY on binaries."""
    dest.unlink(missing_ok=True)
    shutil.copy2(src, dest)


def copy_if_changed(src: Path, dest: Path) -> None:
    """Copies src to dest unless dest is already a copy of it.

    `safe_copy_file` keeps the size and mtime, so a dest that differs in either is
    not a copy of the current src (e.g. src was rebuilt, or is an older override).
    """
    if dest.exists():
        src_stat, dest_stat = src.stat(), dest.stat()
        if (
            src_stat.st_size == dest_stat.st_size
            and src_stat.st_mtime_ns == dest_stat.st_mtime_ns
        ):
            return
    safe_copy_file(src, dest)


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

    return cap_messages(errors)


_COMPILER_OVERRIDE_EXACT: frozenset[str] = frozenset(
    {
        "RUSTFLAGS",
        "RUSTDOCFLAGS",
        "CARGO_ENCODED_RUSTFLAGS",
        "RUSTC",
        "RUSTC_WORKSPACE_WRAPPER",
        "LLVM_PROFILE_FILE",
        "CARGO_INCREMENTAL",
    }
)

# Cargo settings that change what is built (profile, target, flags, unstable
# features), as opposed to how fast or from where.
_COMPILER_OVERRIDE_PREFIXES: tuple[str, ...] = (
    "CARGO_BUILD_",
    "CARGO_PROFILE_",
    "CARGO_UNSTABLE_",
)


def is_cargo_compiler_override(key: str, value: str = "") -> bool:
    """Detects if an env var changes how Cargo builds: rustc, its flags or wrappers,
    the profile, the target or unstable features.

    These are the caller's settings for the candidate (e.g. an instrumented build
    with debug info); the harness's own tools must not follow them, or runs with
    different settings would rebuild and replace the one shared runner executable.
    Ambient system, parallelism (`CARGO_BUILD_JOBS`), host linker, proxy, registry
    and auth variables are kept.
    """
    if key in _COMPILER_OVERRIDE_EXACT:
        return True
    if key == "RUSTC_WRAPPER":
        # Preserve benign caching wrappers (sccache); strip instrumenters
        return Path(value).name != "sccache"
    if key.startswith(_COMPILER_OVERRIDE_PREFIXES):
        if key == "CARGO_BUILD_JOBS":
            return False
        return not (
            key == "CARGO_BUILD_RUSTC_WRAPPER" and Path(value).name == "sccache"
        )
    return key.startswith("CARGO_TARGET_") and key.endswith(
        ("_RUSTFLAGS", "_RUNNER", "_RUSTDOCFLAGS")
    )


class Cando2Runner:
    """Orchestrates candidate compilation and cando2 harness runner execution."""

    __test__ = False

    def __init__(
        self,
        cando2_path: Path | None = None,
        runner_toolchain: str = DEFAULT_RUNNER_TOOLCHAIN,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        vector_timeout_s: float = DEFAULT_VECTOR_TIMEOUT_S,
        target_dir: Path | None = None,
        asan_toolchain: str = DEFAULT_ASAN_TOOLCHAIN,
    ) -> None:
        self.cando2_path = (
            cando2_path.resolve() if cando2_path else get_local_cando2_path()
        )
        self.runner_toolchain = runner_toolchain
        self.bin_override = bin_override
        self.lib_override = lib_override
        self.vector_timeout_s = vector_timeout_s
        self.target_dir = target_dir
        self.asan_toolchain = asan_toolchain
        self._binrunner_exe: Path | None = None
        self._available_toolchains: dict[str, bool] = {}

    def _get_runner_env(self) -> dict[str, str]:
        """Constructs an isolated build environment for internal harness tools."""
        env = {
            k: v for k, v in os.environ.items() if not is_cargo_compiler_override(k, v)
        }
        env["RUSTUP_TOOLCHAIN"] = self.runner_toolchain

        shared_target = self.cando2_path.resolve() / "target"
        env["CARGO_TARGET_DIR"] = str(shared_target)
        return env

    def toolchain_available(self, toolchain: str) -> bool:
        """Whether rustup can run `toolchain` (checked once per toolchain)."""
        if toolchain not in self._available_toolchains:
            try:
                proc = run_process_isolated(
                    ["rustup", "run", toolchain, "rustc", "--version"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout_s=60.0,
                )
                available = proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                available = False
            self._available_toolchains[toolchain] = available
        return self._available_toolchains[toolchain]

    @staticmethod
    def _asan_build_env(toolchain: str) -> dict[str, str]:
        """Environment for the sanitized candidate build: the ambient compiler
        overrides are dropped, so the sanitizer flags are the only ones."""
        base = {
            k: v for k, v in os.environ.items() if not is_cargo_compiler_override(k, v)
        }
        return get_deterministic_env(
            base_env=base,
            extra_env={
                "RUSTUP_TOOLCHAIN": toolchain,
                "RUSTFLAGS": CANDIDATE_RUSTFLAGS,
                **CANDIDATE_PROFILE_ENV,
            },
        )

    @staticmethod
    def _llvm_cov_process_env(target_root: Path) -> dict[str, str]:
        """`cargo llvm-cov` keeps its build in `<CARGO_TARGET_DIR>/llvm-cov-target`."""
        return {**os.environ, "CARGO_TARGET_DIR": str(target_root)}

    @staticmethod
    def _get_llvm_cov_env(cwd: Path, target_root: Path) -> dict[str, str] | None:
        if shutil.which("cargo-llvm-cov") is None:
            logger.debug("cargo-llvm-cov not found in PATH")
            return None
        try:
            proc = run_process_isolated(
                ["cargo", "llvm-cov", "show-env", "--release", "--sh"],
                cwd=cwd,
                env=Cando2Runner._llvm_cov_process_env(target_root),
                capture_output=True,
                text=True,
                check=False,
                timeout_s=30.0,
            )
            if proc.returncode != 0:
                logger.debug(
                    "cargo llvm-cov show-env returned %d: %s",
                    proc.returncode,
                    proc.stderr,
                )
                return None

            env_vars: dict[str, str] = {}
            for line in proc.stdout.splitlines():
                line = line.strip()
                if line.startswith("export "):
                    line = line[len("export ") :]
                if "=" in line:
                    k, v = line.split("=", 1)
                    if (v.startswith("'") and v.endswith("'")) or (
                        v.startswith('"') and v.endswith('"')
                    ):
                        v = v[1:-1]
                    env_vars[k.strip()] = v.strip()

            cov_prof_dir = target_root / "llvm-cov-target"
            cov_prof_dir.mkdir(parents=True, exist_ok=True)
            env_vars["LLVM_PROFILE_FILE"] = str(cov_prof_dir / "%p-%16m.profraw")
            return env_vars
        except Exception as e:
            logger.debug("Failed to obtain llvm-cov env: %s", e)
            return None

    @staticmethod
    def _collect_coverage(
        cwd: Path, target_root: Path, timeout_s: float
    ) -> CoverageSummary | None:
        if shutil.which("cargo-llvm-cov") is None:
            return None
        try:
            proc = run_process_isolated(
                [
                    "cargo",
                    "llvm-cov",
                    "report",
                    "--json",
                    "--summary-only",
                    "--release",
                ],
                cwd=cwd,
                env=Cando2Runner._llvm_cov_process_env(target_root),
                capture_output=True,
                text=True,
                check=False,
                timeout_s=timeout_s,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return parse_llvm_cov_json(proc.stdout)
            logger.debug(
                "cargo llvm-cov report returned %d: %s",
                proc.returncode,
                proc.stderr.strip(),
            )
            return None
        except Exception as e:
            logger.debug("Failed to collect cando2 coverage: %s", e)
            return None

    def build_project(
        self,
        project_dir: Path,
        target_dir: Path,
        timeout_s: float,
        extra_env: dict[str, str] | None = None,
        *,
        build_env: dict[str, str] | None = None,
        target_triple: str | None = None,
    ) -> tuple[bool, list[str], str]:
        """Compiles the candidate project directly into `target_dir`.

        `build_env` replaces the default environment (the sanitized build); with
        `target_triple` the outputs are in `<target_dir>/<triple>/release`.
        """
        cmd = [
            "cargo",
            "build",
            "--release",
            "--target-dir",
            str(target_dir),
            "--message-format=json",
        ]
        if target_triple is not None:
            cmd.extend(["--target", target_triple])
        logger.debug(
            "Building project in %s (--target-dir %s)", project_dir, target_dir
        )
        if build_env is None:
            build_env = get_deterministic_env(extra_env=extra_env)

        try:
            proc = run_process_isolated(
                cmd,
                cwd=project_dir,
                env=build_env,
                check=False,
                capture_output=True,
                text=True,
                timeout_s=timeout_s,
            )
            compiler_errors = extract_compiler_errors(proc.stdout)
            if not compiler_errors and proc.returncode != 0:
                compiler_errors = extract_compiler_errors(proc.stderr)

            if proc.returncode != 0:
                raw_err = truncate_middle(proc.stderr.strip()) if proc.stderr else ""
                err_msg = str(
                    raw_err or f"cargo build exited with code {proc.returncode}"
                )
                return False, compiler_errors, err_msg

            self._copy_so_deps(
                target_dir / target_triple if target_triple else target_dir
            )
            return True, [], ""
        except subprocess.TimeoutExpired as e:
            return False, [], describe_timeout(e, "Project compilation")
        except Exception as e:
            return False, [], str(e)

    @staticmethod
    def _candidate_library(
        project_dir: Path, build_release: Path, override_name: str | None
    ) -> Path | None:
        """The candidate's shared library in `build_release`, if there is one.

        The override when one was given, else the crate's own `lib<name>.so`, else
        (an unexpected layout) the newest library that is not the `librust.so` alias.
        """
        if not build_release.is_dir():
            return None
        crate = get_crate_name(project_dir / "Cargo.toml").replace("-", "_")
        for name in (override_name, f"lib{crate}.so"):
            if name and (build_release / name).is_file():
                return build_release / name
        libraries = [so for so in build_release.glob("*.so") if so.name != "librust.so"]
        if not libraries:
            return None
        return max(libraries, key=lambda so: so.stat().st_mtime_ns)

    @staticmethod
    def _copy_so_deps(target_dir: Path) -> None:
        """Copies any .so libraries from deps/ to release/ if present."""
        release_dir = target_dir / "release"
        deps_dir = release_dir / "deps"
        if deps_dir.exists():
            for so_file in deps_dir.glob("*.so"):
                copy_if_changed(so_file, release_dir / so_file.name)

    def _generate_runner_manifest(
        self, project_dir: Path, runner_dir: Path
    ) -> tuple[Path, str]:
        """Writes a testinfra-owned manifest that builds `runner_dir` in place.

        The project's runner is only read: the generated manifest lives under the
        shared target, points `[[bin]]` at the runner's own `src/main.rs`, makes every
        path dependency absolute (cando2 at the vendored crate) and gives the package
        a name unique per project path, so runners of different projects (or of
        parallel worktrees of one project) never share an executable.
        Returns the manifest directory and the executable name.
        """
        project_hash = runner_hash(project_dir)
        manifest_dir = self.cando2_path.resolve() / "target" / "runners" / project_hash
        runner_dir = runner_dir.resolve()

        doc = tomlkit.parse((runner_dir / "Cargo.toml").read_text(encoding="utf-8"))
        package = doc["package"]
        assert isinstance(package, dict)
        base_name = re.sub(r"_hash_[a-f0-9]{8}$", "", str(package["name"]))
        exe_name = f"{base_name}_hash_{project_hash}"
        package["name"] = exe_name
        for key in ("autobins", "autoexamples", "autotests", "autobenches"):
            package[key] = False
        if "build" in package:
            package["build"] = str((runner_dir / str(package["build"])).resolve())
        elif (runner_dir / "build.rs").exists():
            package["build"] = str(runner_dir / "build.rs")

        bins = tomlkit.aot()
        main_rs = tomlkit.table()
        main_rs["name"] = exe_name
        main_rs["path"] = str(runner_dir / "src" / "main.rs")
        bins.append(main_rs)
        doc["bin"] = bins

        for section in ("dependencies", "dev-dependencies", "build-dependencies"):
            deps = doc.get(section)
            if not isinstance(deps, dict):
                continue
            for name, dep in deps.items():
                if not isinstance(dep, dict) or "path" not in dep:
                    continue
                if name == "cando2":
                    dep["path"] = str(self.cando2_path.resolve())
                else:
                    dep["path"] = str((runner_dir / str(dep["path"])).resolve())

        if "workspace" not in doc:
            doc["workspace"] = tomlkit.table()

        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest = manifest_dir / "Cargo.toml"
        content = tomlkit.dumps(doc)
        if not manifest.exists() or manifest.read_text(encoding="utf-8") != content:
            manifest.write_text(content, encoding="utf-8")
        source_lock = runner_dir / "Cargo.lock"
        generated_lock = manifest_dir / "Cargo.lock"
        if source_lock.exists() and not generated_lock.exists():
            shutil.copy2(source_lock, generated_lock)
        return manifest_dir, exe_name

    def build_custom_runner(
        self,
        project_dir: Path,
        runner_dir: Path,
        timeout_s: float,
        sanitize_toolchain: str | None = None,
    ) -> Path:
        """Builds the custom library runner of `project_dir` without writing to it.

        With `sanitize_toolchain`, builds it with AddressSanitizer into
        `<cando2>/target/asan`, so it can load the candidate's sanitized `cdylib`.
        """
        manifest_dir, exe_name = self._generate_runner_manifest(project_dir, runner_dir)
        cmd = [
            "cargo",
            "build",
            "--release",
            "--manifest-path",
            str(manifest_dir / "Cargo.toml"),
        ]
        env = self._get_runner_env()
        release_dir = self.cando2_path.resolve() / "target" / "release"
        if sanitize_toolchain is not None:
            asan_target_dir = self.cando2_path.resolve() / "target" / "asan"
            env["RUSTUP_TOOLCHAIN"] = sanitize_toolchain
            env["RUSTFLAGS"] = RUNNER_RUSTFLAGS
            env["CARGO_TARGET_DIR"] = str(asan_target_dir)
            # The candidate's nightly may predate cando2's `rust-version`.
            cmd.extend(["--target", ASAN_TARGET, "--ignore-rust-version"])
            release_dir = asan_target_dir / ASAN_TARGET / "release"
        logger.debug("Building custom runner %s via %s", runner_dir, manifest_dir)
        proc = run_process_isolated(
            cmd,
            cwd=manifest_dir,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout_s=timeout_s,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Custom runner build failed:\n{proc.stderr}")

        exe = release_dir / exe_name
        if not exe.exists():
            raise FileNotFoundError(f"Custom runner executable not found at {exe}")
        return exe

    def build_binrunner(self, timeout_s: float) -> Path:
        """Builds `cando_binrunner` once and returns its path."""
        if self._binrunner_exe and self._binrunner_exe.exists():
            return self._binrunner_exe

        runner_env = self._get_runner_env()
        cmd = [
            "cargo",
            "build",
            "--release",
            "--bin",
            "cando_binrunner",
        ]
        logger.debug("Building cando_binrunner in %s", self.cando2_path)
        proc = run_process_isolated(
            cmd,
            cwd=self.cando2_path,
            env=runner_env,
            check=False,
            capture_output=True,
            text=True,
            timeout_s=timeout_s,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"cando_binrunner build failed:\n{proc.stderr}")

        shared_target = self.cando2_path.resolve() / "target"
        exe = shared_target / "release" / "cando_binrunner"
        if not exe.exists():
            raise FileNotFoundError(f"cando_binrunner not found at {exe} after build")

        self._binrunner_exe = exe
        return exe

    def complete_vectors(
        self,
        project_dir: Path,
        *,
        timeout_s: float,
        vector_timeout_s: float | None = None,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        sanitize: bool = False,
    ) -> Cando2RunResult:
        """Executes candidate in completion mode on qualified vectors.

        With `sanitize`, the drafts first run under AddressSanitizer, and those it
        reports on are marked `has_ub` (so they are skipped, not sealed) before the
        completion run. A sanitized build that cannot be made is logged
        and the completion goes on without it.
        """
        if (
            sanitize
            and (bin_override or self.bin_override) is None
            and (lib_override or self.lib_override) is None
        ):
            self._mark_sanitizer_findings(
                project_dir, timeout_s=timeout_s, vector_timeout_s=vector_timeout_s
            )
        res = self.run_tests(
            project_dir,
            timeout_s=timeout_s,
            vector_timeout_s=vector_timeout_s,
            complete_vectors=True,
            bin_override=bin_override,
            lib_override=lib_override,
        )
        # A draft the candidate crashed on was not completed: keep it, marked, rather
        # than leave it failing or let a later run seal the crash.
        for crashed in res.crashed:
            mark_has_ub(crashed.test_vector_path, crashed.reason)
        VectorSanitizer.sanitize_workspace(project_dir)
        return res

    def _mark_sanitizer_findings(
        self,
        project_dir: Path,
        *,
        timeout_s: float,
        vector_timeout_s: float | None,
    ) -> None:
        """Runs the unmarked drafts under ASan and marks those it reports on."""
        res = self.run_tests(
            project_dir,
            timeout_s=timeout_s,
            vector_timeout_s=vector_timeout_s,
            sanitize=True,
            only_unmarked_drafts=True,
        )
        if res.execution_error or res.compiler_errors:
            logger.warning(
                "Completing without AddressSanitizer: %s",
                res.execution_error or "; ".join(res.compiler_errors),
            )
            return
        for finding in res.sanitizer_findings:
            mark_has_ub(finding.test_vector_path, finding.reason)

    def run_tests(
        self,
        project_dir: Path,
        *,
        timeout_s: float,
        vector_timeout_s: float | None = None,
        collect_coverage: bool = False,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        complete_vectors: bool = False,
        target_dir: Path | None = None,
        sanitize: bool = False,
        only_unmarked_drafts: bool = False,
    ) -> Cando2RunResult:
        """Runs the vectors; with `sanitize`, against an AddressSanitizer build.

        The sanitized build lives in `<target>/asan` (the normal build is untouched),
        each vector runs on its own with its own report directory, and the vectors
        ASan reported on, or on which a UB check failed (`asan.parse_ub_check`), are
        in `sanitizer_findings`. Coverage is not collected then.
        `only_unmarked_drafts` runs only the drafts without a `has_ub`, and builds
        nothing if there are none.
        """
        cwd = project_dir.resolve()
        layout = Cando2Layout(cwd)

        kind = detect_project_kind(cwd)
        test_vectors_dir = layout.find_test_vectors_dir()
        if not test_vectors_dir or not test_vectors_dir.exists():
            return Cando2RunResult(
                execution_error=f"test_vectors directory not found for {cwd}"
            )

        test_vectors = sorted(test_vectors_dir.rglob("*.json"))
        if only_unmarked_drafts:
            test_vectors = [v for v in test_vectors if is_unmarked_draft(v)]
            if not test_vectors:
                return Cando2RunResult()

        bin_over = bin_override or self.bin_override
        lib_over = lib_override or self.lib_override

        toolchain: str | None = None
        if sanitize:
            if bin_over is not None or lib_over is not None:
                return Cando2RunResult(
                    execution_error="Cannot sanitize a prebuilt override binary"
                )
            toolchain = asan_toolchain(cwd, self.asan_toolchain)
            if not self.toolchain_available(toolchain):
                return Cando2RunResult(
                    execution_error=(
                        f"AddressSanitizer needs the {toolchain} toolchain, which "
                        "is not installed"
                    )
                )
            collect_coverage = False

        # The candidate is built into, and loaded from, `target_root` (default
        # `<project>/target`): runs whose builds differ (e.g. an instrumented one) must
        # use different directories, or one would load the other's library.
        target_root = (target_dir or self.target_dir or cwd / "target").resolve()
        cov_env = self._get_llvm_cov_env(cwd, target_root) if collect_coverage else None
        # The directory given to `cargo build --target-dir`, and the one the cando2
        # runner loads the candidate from.
        if toolchain is not None:
            # The sanitized build is kept apart from the normal one.
            build_target = target_root / "asan"
            build_release = build_target / ASAN_TARGET / "release"
        else:
            build_target = (
                target_root / "llvm-cov-target" if collect_coverage else target_root
            )
            build_release = build_target / "release"

        if bin_over is not None:
            resolved_bin = bin_over.resolve()
            if not resolved_bin.exists():
                return Cando2RunResult(
                    execution_error=f"Override binary not found at {resolved_bin}",
                )
            build_release.mkdir(parents=True, exist_ok=True)
            safe_copy_file(resolved_bin, build_release / "driver")
        elif lib_over is not None:
            resolved_lib = lib_over.resolve()
            if not resolved_lib.exists():
                return Cando2RunResult(
                    execution_error=f"Override library not found at {resolved_lib}",
                )
            build_release.mkdir(parents=True, exist_ok=True)
            safe_copy_file(resolved_lib, build_release / resolved_lib.name)
        else:
            ok, comp_errs, exec_err = self.build_project(
                cwd,
                build_target,
                timeout_s,
                extra_env=cov_env,
                build_env=self._asan_build_env(toolchain) if toolchain else None,
                target_triple=ASAN_TARGET if toolchain else None,
            )
            if not ok:
                # rustc diagnostics live in `compiler_errors`; only fall back to the
                # raw cargo output when there are none to carry the explanation.
                return Cando2RunResult(
                    compiler_errors=comp_errs,
                    execution_error="cargo build failed" if comp_errs else exec_err,
                )

        runner_dir = layout.find_runner_dir() if kind == "lib" else None
        if kind == "lib":
            requested_lib = None
            if runner_dir is not None:
                runner_main = runner_dir / "src" / "main.rs"
                if runner_main.exists():
                    match = re.search(
                        r'library:\s*"([^"]+)"',
                        runner_main.read_text(encoding="utf-8"),
                    )
                    if match:
                        requested_lib = f"lib{match.group(1)}.so"

            library = self._candidate_library(
                cwd,
                build_release,
                lib_over.resolve().name if lib_over is not None else None,
            )
            if library is not None:
                # The runner may ask for the library under another name; the aliases
                # are refreshed from the current build, never left from an older one.
                for alias in ("librust.so", requested_lib):
                    if alias and alias != library.name:
                        copy_if_changed(library, build_release / alias)

        candidate_bin: Path | None = None
        if kind == "bin":
            std_driver = build_release / "driver"
            if std_driver.exists():
                candidate_bin = std_driver.resolve()
            elif build_release.exists():
                for f in build_release.iterdir():
                    if (
                        f.is_file()
                        and os.access(f, os.X_OK)
                        and not f.name.endswith(".so")
                    ):
                        candidate_bin = f.resolve()
                        break

        try:
            if kind == "lib":
                if runner_dir is None:
                    return Cando2RunResult(
                        execution_error=(
                            "No runner directory found for library project"
                        ),
                    )
                runner_exe = self.build_custom_runner(
                    cwd, runner_dir, timeout_s, sanitize_toolchain=toolchain
                )
                subcommand = "lib"
            else:
                runner_exe = self.build_binrunner(timeout_s)
                subcommand = "bin"
        except Exception as e:
            return Cando2RunResult(
                execution_error=f"Failed to build cando2 runner: {e}",
            )

        actual_vector_timeout = (
            vector_timeout_s if vector_timeout_s is not None else self.vector_timeout_s
        )
        if sanitize:
            actual_vector_timeout = sanitized_vector_timeout(actual_vector_timeout)
        per_vector_timeout = max(1, int(actual_vector_timeout))
        # Each vector stops at its own limit; `timeout_s` (the build limit) does not
        # cap the run.
        overall_timeout = vector_run_timeout(len(test_vectors), per_vector_timeout)

        run_env = get_deterministic_env(extra_env=cov_env)

        has_hierarchical_or_setup = (
            any(v.parent != test_vectors_dir for v in test_vectors)
            or any(test_vectors_dir.rglob("setup"))
            or any(test_vectors_dir.rglob("resources"))
        )

        # Each run reports into its own directory next to the build it tests, so
        # concurrent runs of one project never read or delete each other's report.
        report_root = build_target / "cando2"
        report_root.mkdir(parents=True, exist_ok=True)
        report_dir = Path(tempfile.mkdtemp(prefix="report_", dir=report_root))
        report_path = report_dir / "report.json"

        sanitizer_findings: list[Cando2VectorFinding] = []
        try:
            report: dict[str, Any] = {}
            # Vectors that did not run because the run was stopped, and why.
            not_run: list[Path] = []
            stop_reason = ""
            # Sanitized vectors run one at a time, so each ASan report is theirs.
            if has_hierarchical_or_setup or sanitize:
                for v in test_vectors:
                    rel_v = v.relative_to(test_vectors_dir)
                    setup_script = v.parent / "setup"
                    temp_dir: Path | None = None
                    working_dir = cwd

                    setup_err: str | None = None
                    if setup_script.exists():
                        temp_dir = Path(tempfile.mkdtemp(prefix="cando_wdf_"))
                        wdf_path = temp_dir / "working_dir.txt"
                        setup_env = get_deterministic_env(extra_env=cov_env)
                        setup_env["DEFAULT_RUN_DIR"] = str(temp_dir)
                        setup_env["WORKING_DIR_FILE"] = str(wdf_path)
                        setup_env["PROJECT_DIR"] = str(cwd)
                        if candidate_bin is not None:
                            setup_env["CANDO_CANDIDATE_BIN"] = str(candidate_bin)
                        res_dir = v.parent / "resources"
                        if res_dir.exists():
                            setup_env["TEST_RESOURCES"] = str(res_dir)
                        try:
                            setup_proc = run_process_isolated(
                                ["sh", str(setup_script)],
                                cwd=v.parent,
                                env=setup_env,
                                capture_output=True,
                                text=True,
                                timeout_s=60,
                                check=False,
                            )
                            if setup_proc.returncode != 0:
                                raw_err = setup_proc.stderr.strip()
                                code = setup_proc.returncode
                                setup_err = raw_err or f"setup failed (code {code})"
                                logger.warning(
                                    "Setup script %s failed (exit %d): %s",
                                    setup_script,
                                    setup_proc.returncode,
                                    setup_err,
                                )
                        except Exception as e:
                            setup_err = f"Failed to execute setup script: {e}"
                            logger.warning(
                                "Failed to run setup script %s: %s", setup_script, e
                            )
                        if wdf_path.exists():
                            candidate_wd = Path(
                                wdf_path.read_text(encoding="utf-8").strip()
                            )
                            if candidate_wd.exists() and candidate_wd.is_dir():
                                working_dir = candidate_wd
                        elif temp_dir.exists():
                            working_dir = temp_dir
                    elif (v.parent / "resources").is_dir():
                        temp_dir = Path(tempfile.mkdtemp(prefix="cando_wdf_"))
                        shutil.copytree(
                            v.parent / "resources", temp_dir, dirs_exist_ok=True
                        )
                        working_dir = temp_dir
                    elif v.parent != test_vectors_dir:
                        working_dir = v.parent

                    if setup_err:
                        report[str(rel_v)] = {
                            "result": "Panic",
                            "diff": f"Setup script failed: {setup_err}",
                        }
                        if temp_dir and temp_dir.exists():
                            shutil.rmtree(temp_dir, ignore_errors=True)
                        continue

                    v_cmd = [
                        str(runner_exe.resolve()),
                        "--test-vectors-dir",
                        str(test_vectors_dir.resolve()),
                        "--rust-root-dir",
                        str(cwd.resolve()),
                    ]
                    v_env = run_env
                    asan_dir: Path | None = None
                    if sanitize:
                        asan_dir = Path(tempfile.mkdtemp(prefix="cando_asan_"))
                        v_env = {
                            **run_env,
                            "ASAN_OPTIONS": asan_options(asan_dir / "asan"),
                            # Names the candidate's frame of a failed UB check.
                            "RUST_BACKTRACE": "1",
                        }
                    if kind == "lib" and runner_dir is not None:
                        v_cmd.extend(["--runner-root-dir", str(runner_dir.resolve())])
                    v_cmd.extend(["--rust-build-dir", str(build_release)])
                    v_cmd.extend(
                        [
                            "--log-level",
                            "none",
                            "--output",
                            str(report_path.resolve()),
                            "--timeout",
                            str(per_vector_timeout),
                            "-v",
                            str(rel_v),
                        ]
                    )
                    if complete_vectors:
                        v_cmd.append("--complete-vectors")
                    v_cmd.append(subcommand)
                    if subcommand == "bin" and candidate_bin is not None:
                        v_cmd.extend(["-n", candidate_bin.name])

                    try:
                        try:
                            run_process_isolated(
                                v_cmd,
                                cwd=working_dir,
                                env=v_env,
                                check=False,
                                capture_output=True,
                                text=True,
                                timeout_s=per_vector_timeout + VECTOR_OVERHEAD_S,
                            )
                        except subprocess.TimeoutExpired:
                            # The runner outlived the vector's own limit.
                            report[str(rel_v)] = {"result": "Timeout"}
                            continue
                        if report_path.exists():
                            try:
                                report_text = report_path.read_text(
                                    encoding="utf-8"
                                ).strip()
                                if report_text:
                                    v_rep = json.loads(report_text)
                                    report.update(v_rep)
                                else:
                                    report[str(rel_v)] = {
                                        "result": "Panic",
                                        "diff": f"Empty report produced for {rel_v}",
                                    }
                            except Exception as e:
                                logger.warning(
                                    "Could not parse cando2 report for %s: %s",
                                    rel_v,
                                    e,
                                )
                                report[str(rel_v)] = {
                                    "result": "Panic",
                                    "diff": f"Could not parse report for {rel_v}: {e}",
                                }
                            finally:
                                if report_path.exists():
                                    report_path.unlink()
                        else:
                            report[str(rel_v)] = {
                                "result": "Panic",
                                "diff": f"Failed before report: {rel_v}",
                            }
                    finally:
                        if temp_dir and temp_dir.exists():
                            shutil.rmtree(temp_dir, ignore_errors=True)
                        if asan_dir is not None:
                            reason = read_asan_reports(asan_dir, cwd)
                            if reason is not None:
                                sanitizer_findings.append(
                                    Cando2VectorFinding(
                                        name=str(rel_v)[: -len(".json")],
                                        test_vector_path=v,
                                        reason=reason,
                                    )
                                )
                            shutil.rmtree(asan_dir, ignore_errors=True)
            else:
                cmd = [
                    str(runner_exe.resolve()),
                    "--test-vectors-dir",
                    str(test_vectors_dir.resolve()),
                    "--rust-root-dir",
                    str(cwd.resolve()),
                ]
                if kind == "lib" and runner_dir is not None:
                    cmd.extend(["--runner-root-dir", str(runner_dir.resolve())])
                cmd.extend(["--rust-build-dir", str(build_release)])
                cmd.extend(
                    [
                        "--log-level",
                        "none",
                        "--output",
                        str(report_path.resolve()),
                        "--timeout",
                        str(per_vector_timeout),
                    ]
                )
                if complete_vectors:
                    cmd.append("--complete-vectors")
                cmd.append(subcommand)
                if subcommand == "bin" and candidate_bin is not None:
                    cmd.extend(["-n", candidate_bin.name])
                try:
                    proc = run_process_isolated(
                        cmd,
                        cwd=cwd,
                        env=run_env,
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout_s=overall_timeout,
                    )
                except subprocess.TimeoutExpired as e:
                    # cando2 rewrites its report after each vector, so the vectors
                    # that finished are kept; only the rest are reported as not run.
                    report = self._read_partial_report(report_path)
                    not_run = [
                        v
                        for v in test_vectors
                        if str(v.relative_to(test_vectors_dir)) not in report
                    ]
                    stop_reason = describe_timeout(e, "the cando2 run")
                else:
                    if not report_path.exists():
                        msg = (
                            f"cando2 {subcommand} runner failed before producing a "
                            f"report (exit code {proc.returncode}).\n"
                            f"stdout:\n{truncate_middle(proc.stdout)}\n"
                            f"stderr:\n{truncate_middle(proc.stderr)}"
                        )
                        return self._create_all_error(test_vectors, msg)

                    try:
                        report_text = report_path.read_text(encoding="utf-8").strip()
                        if not report_text:
                            return self._create_all_error(
                                test_vectors, "cando2 produced an empty report file"
                            )
                        report = json.loads(report_text)
                    except Exception as e:
                        return self._create_all_error(
                            test_vectors, f"Could not parse cando2 report: {e}"
                        )
                    finally:
                        if report_path.exists():
                            report_path.unlink()

            stats = {"success": 0, "failure": 0, "error": 0, "skipped": 0}
            incorrect_testcases: list[Cando2TestCaseFailure] = []
            crashed: list[Cando2VectorFinding] = []
            # ASan stops a vector at its first error, so a vector it reported on did
            # not get as far as a UB check; its report is the finding.
            asan_reported = {f.name for f in sanitizer_findings}

            for key, result in report.items():
                name = key[:-5] if key.endswith(".json") else key
                bucket, msg = self._classify_outcome(result)
                stats[bucket] += 1

                if bucket in ("failure", "error"):
                    diff_val = result.get("diff")
                    vector_file = (
                        test_vectors_dir / f"{name}.json"
                        if (test_vectors_dir / f"{name}.json").exists()
                        else test_vectors_dir / name
                    )
                    vec_path = vector_file if vector_file.exists() else None
                    reason = crash_reason(result)
                    if reason is not None and vec_path is not None:
                        crashed.append(
                            Cando2VectorFinding(
                                name=name, test_vector_path=vec_path, reason=reason
                            )
                        )
                    ub_check = (
                        self._ub_check_reason(result, cwd)
                        if sanitize and name not in asan_reported
                        else None
                    )
                    if ub_check is not None and vec_path is not None:
                        sanitizer_findings.append(
                            Cando2VectorFinding(
                                name=name, test_vector_path=vec_path, reason=ub_check
                            )
                        )
                    # `_classify_outcome` already carries the diff as the message
                    # for comparison failures; do not emit the same text twice.
                    diff_str = truncate_middle(str(diff_val)) if diff_val else None
                    incorrect_testcases.append(
                        Cando2TestCaseFailure(
                            name=name,
                            outcome=result.get("result"),
                            message=msg,
                            diff=None if diff_str == msg else diff_str,
                            test_vector_path=vec_path,
                        )
                    )

            for v in not_run:
                stats["failure"] += 1
                incorrect_testcases.append(
                    Cando2TestCaseFailure(
                        name=str(v.relative_to(test_vectors_dir))[: -len(".json")],
                        outcome="NotRun",
                        message=f"not run: {stop_reason}",
                        test_vector_path=v,
                    )
                )

            coverage: CoverageSummary | None = None
            if (
                collect_coverage
                and len(report) > 0
                and stats["failure"] == 0
                and stats["error"] == 0
            ):
                coverage = self._collect_coverage(cwd, target_root, timeout_s)

            return Cando2RunResult(
                successes=stats["success"],
                failures=stats["failure"],
                errors=stats["error"],
                skipped=stats["skipped"],
                incorrect_testcases=incorrect_testcases,
                crashed=crashed,
                sanitizer_findings=sanitizer_findings,
                coverage=coverage,
                coverage_percent=coverage.lines.percent if coverage else None,
                coverage_summary=coverage.model_dump() if coverage else None,
            )
        finally:
            shutil.rmtree(report_dir, ignore_errors=True)
            if collect_coverage:
                for p in cwd.glob("*.profraw"):
                    with contextlib.suppress(OSError):
                        p.unlink()
                if target_root.exists():
                    for p in target_root.rglob("*.profraw"):
                        with contextlib.suppress(OSError):
                            p.unlink()

    @staticmethod
    def _ub_check_reason(result: dict[str, Any], project_dir: Path) -> str | None:
        """Why a sanitized vector's run failed one of rustc's UB checks, if it did."""
        if result.get("result") not in ("Panic", "UnknownFailure"):
            return None
        output = result.get("output")
        stderr = output.get("stderr") if isinstance(output, dict) else None
        if not isinstance(stderr, str):
            return None
        return parse_ub_check(stderr, project_dir)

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
                truncate_middle(str(diff_val))
                if diff_val is not None
                else "Vector comparison failed",
            )
        if outcome == "Timeout":
            return "failure", "Timeout"
        if outcome == "BenchFail":
            msg_val = result.get("message")
            return (
                "failure",
                truncate_middle(str(msg_val))
                if msg_val is not None
                else "Benchmark failed",
            )
        if outcome in ("Panic", "SegmentationFault"):
            out = result.get("output", {})
            return "failure", (
                f"{outcome}\nstdout:\n{truncate_middle(str(out.get('stdout', '')))}\n"
                f"stderr:\n{truncate_middle(str(out.get('stderr', '')))}"
            )
        if outcome == "UnknownFailure":
            out = result.get("output", {})
            return "failure", (
                f"Unknown failure (wait_status={result.get('wait_status')})\n"
                f"stdout:\n{truncate_middle(str(out.get('stdout', '')))}\n"
                f"stderr:\n{truncate_middle(str(out.get('stderr', '')))}"
            )
        return "error", f"Unrecognized outcome from cando2: {outcome!r}"

    @staticmethod
    def _read_partial_report(report_path: Path) -> dict[str, Any]:
        """The vectors cando2 finished before it was stopped; removes the file."""
        try:
            text = report_path.read_text(encoding="utf-8").strip()
            report = json.loads(text) if text else {}
            return report if isinstance(report, dict) else {}
        except (OSError, ValueError):
            return {}
        finally:
            report_path.unlink(missing_ok=True)

    @staticmethod
    def _create_all_error(test_vectors: list[Path], message: str) -> Cando2RunResult:
        """Harness-level failure: no vector ran.

        The message is reported once in `execution_error`. Per-vector entries only
        reference it, and `errors` stays 0 because no vector produced an outcome.
        """
        return Cando2RunResult(
            execution_error=message,
            incorrect_testcases=[
                Cando2TestCaseFailure(
                    name=v.stem, message="not run: see execution_error"
                )
                for v in test_vectors
            ],
        )
