from __future__ import annotations

import argparse
import json
import logging
import shutil
from pathlib import Path
from typing import Any, Literal, override

from test_infrastructure.cando2.asan import VERIFICATION_KIND, asan_evaluation
from test_infrastructure.cando2.models import DEFAULT_RUNNER_TOOLCHAIN
from test_infrastructure.cando2.preparer import (
    Cando2Layout,
    Cando2Preparer,
    detect_project_kind,
    get_local_cando2_path,
)
from test_infrastructure.cando2.prompts import build_cando2_prompt
from test_infrastructure.cando2.runner import Cando2Runner
from test_infrastructure.cando2.vendored import VendoredCrateGuard
from test_infrastructure.core.manifest import remove_manifest, write_manifest
from test_infrastructure.core.models import (
    DEFAULT_VECTOR_TIMEOUT_S,
    EvaluationResult,
    VerificationRun,
)
from test_infrastructure.core.process import sanitized_vector_timeout
from test_infrastructure.core.protocols import TestGenStrategy

logger = logging.getLogger(__name__)


def is_meaningful_test_vector(data: dict[str, Any]) -> bool:
    """Checks if a test vector JSON payload contains inputs or assertions."""
    if not isinstance(data, dict) or not data:
        return False

    # 1. Library harness: non-empty input state or output assertions
    if bool(data.get("lib_state_in")) or bool(data.get("lib_state_out")):
        return True

    # 2. Binary harness: non-empty CLI args, stdin, or output assertions
    if any(k in data for k in ("argv", "stdin", "stdout", "stderr", "rc")):
        if data.get("argv") or data.get("stdin"):
            return True
        for channel in ("stdout", "stderr"):
            val = data.get(channel)
            pattern = val.get("pattern") if isinstance(val, dict) else val
            if pattern and not str(pattern).upper().startswith(("TODO", "FIXME")):
                return True
        return False

    # 3. Fallback for custom schemas: non-empty payload outside metadata
    metadata_keys = {
        "comment",
        "description",
        "name",
        "rc",
        "note",
        "has_ub",
        "_auto_complete",
        "auto_complete",
        "_complete",
    }
    return any(bool(v) for k, v in data.items() if k not in metadata_keys)


def has_meaningful_test_vectors(project_dir: Path) -> bool:
    """Returns True if project_dir contains at least one non-placeholder test vector."""
    layout = Cando2Layout(project_dir)
    test_vectors_dir = layout.find_test_vectors_dir()
    if test_vectors_dir is None or not test_vectors_dir.exists():
        # If no vector directory exists, don't fail (e.g. mocked unit tests)
        return True

    vector_files = sorted(test_vectors_dir.rglob("*.json"))
    if not vector_files:
        return False

    for vec_file in vector_files:
        try:
            data = json.loads(vec_file.read_text(encoding="utf-8"))
            if is_meaningful_test_vector(data):
                return True
        except Exception:
            continue

    return False


class Cando2Strategy(TestGenStrategy):
    """Strategy implementing test execution and synthesis via cando2 harnesses."""

    _last_project_dir: Path | None = None
    _sanitize: Literal["address"] | None = None
    _sanitize_completion: bool = False

    def __init__(
        self,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        cando2_path: Path | None = None,
        runner: Path | None = None,
        runner_toolchain: str = DEFAULT_RUNNER_TOOLCHAIN,
        vector_timeout_s: float = DEFAULT_VECTOR_TIMEOUT_S,
        target_dir: Path | None = None,
        sanitize: Literal["address"] | None = None,
        sanitize_completion: bool = False,
    ) -> None:
        self._runner = Cando2Runner(
            cando2_path=cando2_path,
            runner_toolchain=runner_toolchain,
            bin_override=bin_override,
            lib_override=lib_override,
            vector_timeout_s=vector_timeout_s,
            target_dir=target_dir,
        )
        self._cando2_path = cando2_path
        self._initial_runner = runner
        self._bin_override = bin_override
        self._lib_override = lib_override
        self._vector_timeout_s = vector_timeout_s
        self._sanitize = sanitize
        self._sanitize_completion = sanitize_completion
        self._last_project_dir = None
        self._vendored_guard: VendoredCrateGuard | None = None

    def watch_vendored_crate(self) -> None:
        """Snapshot the cando2 crate so edits to it can be detected and undone."""
        self._vendored_guard = VendoredCrateGuard(
            self._cando2_path or get_local_cando2_path()
        )

    @property
    @override
    def name(self) -> str:
        return "cando2"

    @classmethod
    @override
    def add_cli_arguments(cls, parser: Any) -> None:
        """Register cando2-specific CLI options."""
        parser.add_argument(
            "--test-vectors",
            "--vectors",
            dest="vectors",
            type=Path,
            default=None,
            help="Directory with initial test vector JSONs (alias: --vectors)",
        )
        parser.add_argument(
            "--runner",
            type=Path,
            default=None,
            help="Path to initial cando2 library runner directory",
        )
        parser.add_argument(
            "--cando-path",
            type=Path,
            default=None,
            help="Path to custom cando2 installation/resource",
        )
        parser.add_argument(
            "--bin-override",
            type=Path,
            default=None,
            help="Path to pre-compiled or instrumented binary override",
        )
        parser.add_argument(
            "--lib-override",
            type=Path,
            default=None,
            help="Path to pre-compiled or instrumented library override (.so)",
        )
        parser.add_argument(
            "--sanitize",
            choices=["address", "none"],
            default=None,
            help=(
                "Also run the vectors under AddressSanitizer; a vector it reports on "
                "fails the 'asan' verification (needs a nightly toolchain, skipped "
                "without one). Default: address for generate, none otherwise"
            ),
        )
        parser.add_argument(
            "--sanitize-completion",
            action=argparse.BooleanOptionalAction,
            default=None,
            help=(
                "Before completing draft vectors, run them under AddressSanitizer "
                "and mark the ones it reports on has_ub (default: on for generate; "
                "needs a nightly toolchain, skipped without one)"
            ),
        )

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
        seed_agent_assets: bool = True,
    ) -> None:
        self._last_project_dir = project_dir
        preparer = Cando2Preparer(
            project_dir,
            cando2_path=self._cando2_path,
            runner_toolchain=self._runner.runner_toolchain,
        )
        preparer.setup(
            timeout_s=timeout_s,
            initial_test_vectors=initial_assets,
            initial_runner=self._initial_runner,
            overwrite=overwrite,
            target_kind=target_kind,
            seed_agent_assets=seed_agent_assets,
        )
        resolved_kind = detect_project_kind(project_dir, target_kind=target_kind)
        write_manifest(project_dir, strategy=self.name, target_kind=resolved_kind)
        if seed_agent_assets:
            self.watch_vendored_crate()

    @override
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        self._last_project_dir = project_dir
        run_res = self._runner.run_tests(
            project_dir,
            timeout_s=timeout_s,
            vector_timeout_s=self._vector_timeout_s,
            collect_coverage=collect_coverage,
            bin_override=self._bin_override,
            lib_override=self._lib_override,
        )

        warnings: list[str] = []
        if not has_meaningful_test_vectors(project_dir):
            warnings.append(
                "test_vector_quality_gate: all test vectors are empty or unmodified "
                "placeholders"
            )

        return EvaluationResult(
            successes_count=run_res.successes,
            failures_count=run_res.failures,
            errors_count=run_res.errors,
            skipped_count=run_res.skipped,
            compiler_errors=run_res.compiler_errors,
            execution_error=run_res.execution_error,
            failing_testcases=[tc.model_dump() for tc in run_res.incorrect_testcases],
            coverage_percent=run_res.coverage_percent,
            coverage_summary=run_res.coverage_summary,
            warnings=warnings,
        )

    @override
    def extra_verifications(
        self,
        project_dir: Path,
        timeout_s: float,
    ) -> list[VerificationRun]:
        """With `sanitize="address"`, the vectors run under AddressSanitizer.

        A sanitized build that cannot be made (no nightly, a build failure) is
        logged and skipped rather than failing the run.
        """
        if self._sanitize != "address":
            return []
        run = self._runner.run_tests(
            project_dir,
            timeout_s=timeout_s,
            vector_timeout_s=self._vector_timeout_s,
            sanitize=True,
        )
        if run.execution_error or run.compiler_errors:
            logger.warning(
                "Skipped the AddressSanitizer check: %s",
                run.execution_error or "; ".join(run.compiler_errors),
            )
            return []
        result = asan_evaluation(
            run, vector_limit_s=sanitized_vector_timeout(self._vector_timeout_s)
        )
        for warning in result.warnings:
            logger.warning("%s", warning)
        return [VerificationRun(kind=VERIFICATION_KIND, result=result)]

    @override
    def complete_test_vectors(
        self,
        project_dir: Path,
        timeout_s: float,
    ) -> tuple[bool, str]:
        if self._runner is None:
            return True, ""
        self._last_project_dir = project_dir
        run_res = self._runner.complete_vectors(
            project_dir,
            timeout_s=timeout_s,
            vector_timeout_s=self._vector_timeout_s,
            bin_override=self._bin_override,
            lib_override=self._lib_override,
            sanitize=self._sanitize_completion,
        )
        if run_res.ok:
            return True, ""
        if run_res.execution_error:
            return False, run_res.execution_error
        if run_res.compiler_errors:
            return False, f"{len(run_res.compiler_errors)} compiler error(s)"
        return False, f"{run_res.failures} failure(s), {run_res.errors} error(s)"

    @override
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
        min_coverage: float | None = None,
    ) -> str:
        return build_cando2_prompt(
            project_dir,
            evaluation,
            attempt,
            min_coverage=min_coverage,
        )

    @override
    def is_converged(
        self,
        evaluation: EvaluationResult,
        min_coverage: float | None = None,
        project_dir: Path | None = None,
    ) -> bool:
        if not (evaluation.passed and evaluation.tests_count > 0):
            return False
        if min_coverage is not None and (
            evaluation.coverage_percent is None
            or evaluation.coverage_percent < min_coverage
        ):
            return False

        target_dir = project_dir or self._last_project_dir
        return not (
            target_dir is not None and not has_meaningful_test_vectors(target_dir)
        )

    @override
    def teardown(self, project_dir: Path) -> None:
        if self._last_project_dir == project_dir:
            self._last_project_dir = None
        preparer = Cando2Preparer(project_dir, cando2_path=self._cando2_path)
        preparer.teardown()
        remove_manifest(project_dir)

    @override
    def finalize_workspace(self, project_dir: Path) -> None:
        Cando2Preparer.remove_templates(project_dir)

    @override
    def prune_failing_tests(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
    ) -> int:
        test_vectors_dir = project_dir / "test_vectors"
        pruned_count = 0
        seen_targets: set[Path] = set()

        for tc in evaluation.failing_testcases:
            target_to_remove: Path | None = None
            raw_path = tc.get("test_vector_path")
            if raw_path:
                p = Path(raw_path)
                if not p.is_absolute():
                    p = project_dir / p
                if (
                    p.name == "cando_vector.json"
                    and p.parent.is_dir()
                    and p.parent.resolve() != test_vectors_dir.resolve()
                ):
                    target_to_remove = p.parent
                elif p.exists():
                    target_to_remove = p

            if target_to_remove is None:
                name = tc.get("name")
                if name:
                    cand_file = test_vectors_dir / f"{name}.json"
                    cand_dir = test_vectors_dir / name
                    cand_top = test_vectors_dir / Path(name).parts[0]
                    if cand_file.is_file():
                        target_to_remove = cand_file
                    elif cand_dir.is_dir():
                        target_to_remove = cand_dir
                    elif (
                        cand_top.is_dir()
                        and cand_top.resolve() != test_vectors_dir.resolve()
                    ):
                        target_to_remove = cand_top

            if target_to_remove is not None:
                target_res = target_to_remove.resolve()
                if (
                    target_res in seen_targets
                    or target_res == test_vectors_dir.resolve()
                ):
                    continue
                seen_targets.add(target_res)
                if target_to_remove.is_dir():
                    shutil.rmtree(target_to_remove, ignore_errors=True)
                    pruned_count += 1
                elif target_to_remove.is_file():
                    target_to_remove.unlink(missing_ok=True)
                    pruned_count += 1

        return pruned_count

    @override
    def validate_workspace_integrity(
        self,
        project_dir: Path,
        base_commit: str,
    ) -> list[str]:
        from test_infrastructure.core.workspace import WorkspaceManager

        modified_files = WorkspaceManager.get_modified_files(project_dir, base_commit)
        forbidden_edits: list[str] = []

        forbidden_configs = {
            "opencode.json",
            "testinfra.toml",
            "proctor.toml",
            "SKELETON.json",
            "SKELETON.md",
            ".scripts/run_tests.sh",
            ".scripts/TESTING_PATTERNS.md",
        }

        for f in modified_files:
            posix_path = Path(f).as_posix()

            # 1. Harness & agent configuration files and scaffolded runner files
            if (
                posix_path in forbidden_configs
                or Path(posix_path).name in forbidden_configs
            ):
                forbidden_edits.append(posix_path)
                continue

            # 2. Candidate Cargo manifest
            if posix_path == "Cargo.toml":
                forbidden_edits.append(posix_path)
                continue

            # 4. Candidate source files in src/
            if posix_path == "src" or posix_path.startswith("src/"):
                forbidden_edits.append(posix_path)
                continue

            # 5. Any Rust source files outside runner/src/ or build.rs (runner/target
            # holds build output, and a copied crate under runner/ is not allowed)
            if (
                posix_path.endswith(".rs")
                and not posix_path.startswith(("runner/src/", "runner/target/"))
                and posix_path != "build.rs"
            ):
                forbidden_edits.append(posix_path)
                continue

            # 6. Candidate root build.rs: must only contain safe cargo directives
            if posix_path == "build.rs":
                safe, reason = WorkspaceManager.is_safe_build_script_diff(
                    project_dir, base_commit, posix_path
                )
                if not safe:
                    logger.warning(
                        "Workspace integrity check flagged %s: %s",
                        posix_path,
                        reason,
                    )
                    forbidden_edits.append(posix_path)
                continue

        if self._vendored_guard is not None:
            forbidden_edits.extend(self._vendored_guard.restore_changes())

        return sorted(forbidden_edits)
