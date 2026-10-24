from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal, override

from test_infrastructure.core.manifest import remove_manifest, write_manifest
from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.rstest.preparer import ProjectPreparer
from test_infrastructure.rstest.prompts import build_rstest_prompt
from test_infrastructure.rstest.runner import TestRunner

logger = logging.getLogger(__name__)


class RstestStrategy(TestGenStrategy):
    """Strategy implementing parameterized rstest + JSON vector test generation."""

    def __init__(
        self,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
    ) -> None:
        self._runner = TestRunner(
            bin_override=bin_override,
            lib_override=lib_override,
        )

    @property
    @override
    def name(self) -> str:
        return "rstest"

    @classmethod
    @override
    def add_cli_arguments(cls, parser: Any) -> None:
        """Register rstest-specific CLI options."""
        parser.add_argument(
            "--test-vectors",
            "--vectors",
            dest="vectors",
            type=Path,
            default=None,
            help="Directory with initial test vector JSONs (alias: --vectors)",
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
            help="Path to pre-compiled or instrumented library override (.rlib)",
        )

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
        seed_placeholder_vector: bool = True,
    ) -> None:
        # rstest never seeds a placeholder vector; the flag exists for the protocol.
        preparer = ProjectPreparer(project_dir)
        detected_kind = preparer.setup(
            timeout_s=timeout_s,
            kind=target_kind,
            initial_test_vectors=initial_assets,
            overwrite=overwrite,
        )
        write_manifest(project_dir, strategy=self.name, target_kind=detected_kind)

    @override
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        run_res = self._runner.run_tests(
            project_dir,
            timeout_s=timeout_s,
            collect_coverage=collect_coverage,
        )
        cov_percent: float | None = None
        cov_summary: dict[str, Any] | None = None
        if run_res.coverage is not None:
            cov_percent = run_res.coverage.lines.percent
            cov_summary = run_res.coverage.model_dump()

        return EvaluationResult(
            passed=run_res.ok,
            tests_count=run_res.tests,
            successes_count=run_res.successes,
            failures_count=run_res.failures,
            errors_count=run_res.errors,
            skipped_count=run_res.skipped,
            summary=run_res.format_readable(),
            compiler_errors=run_res.compiler_errors,
            execution_error=run_res.execution_error,
            failing_testcases=[tc.model_dump() for tc in run_res.incorrect_testcases],
            coverage_percent=cov_percent,
            coverage_summary=cov_summary,
        )

    @override
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
        min_coverage: float | None = None,
    ) -> str:
        return build_rstest_prompt(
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
    ) -> bool:
        if not (evaluation.passed and evaluation.tests_count > 0):
            return False
        return not (
            min_coverage is not None
            and (
                evaluation.coverage_percent is None
                or evaluation.coverage_percent < min_coverage
            )
        )

    @override
    def teardown(self, project_dir: Path) -> None:
        preparer = ProjectPreparer(project_dir)
        preparer.teardown()
        remove_manifest(project_dir)

    @override
    def prune_failing_tests(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
    ) -> int:
        vectors_dir = project_dir / "tests" / "test_vectors"
        pruned_count = 0
        seen_files: set[Path] = set()

        for tc in evaluation.failing_testcases:
            target_file: Path | None = None
            raw_path = tc.get("test_vector_path")
            if raw_path:
                p = Path(raw_path)
                if not p.is_absolute():
                    p = project_dir / p
                if p.is_file():
                    target_file = p

            if target_file is None:
                name = tc.get("name")
                if name:
                    cand = vectors_dir / f"{name}.json"
                    if cand.is_file():
                        target_file = cand

            if target_file is not None:
                resolved = target_file.resolve()
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)
                target_file.unlink(missing_ok=True)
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
        }

        for f in modified_files:
            posix_path = Path(f).as_posix()

            # 1. Harness & agent configuration files
            if (
                posix_path in forbidden_configs
                or Path(posix_path).name in forbidden_configs
            ):
                forbidden_edits.append(posix_path)
                continue

            # 2. Harness runner scripts in .scripts/
            if posix_path == ".scripts" or posix_path.startswith(".scripts/"):
                forbidden_edits.append(posix_path)
                continue

            # 3. Candidate Cargo manifest
            if posix_path == "Cargo.toml":
                forbidden_edits.append(posix_path)
                continue

            # 4. Candidate source files in src/
            if posix_path == "src" or posix_path.startswith("src/"):
                forbidden_edits.append(posix_path)
                continue

            # 5. Any Rust source files outside tests/ or build.rs
            if (
                posix_path.endswith(".rs")
                and not posix_path.startswith("tests/")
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

        return sorted(forbidden_edits)
