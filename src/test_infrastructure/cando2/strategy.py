from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, override

from test_infrastructure.cando2.models import DEFAULT_RUNNER_TOOLCHAIN
from test_infrastructure.cando2.preparer import Cando2Preparer, detect_project_kind
from test_infrastructure.cando2.prompts import build_cando2_prompt
from test_infrastructure.cando2.runner import Cando2Runner
from test_infrastructure.core.manifest import remove_manifest, write_manifest
from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.protocols import TestGenStrategy


class Cando2Strategy(TestGenStrategy):
    """Strategy implementing test execution and synthesis via cando2 harnesses."""

    def __init__(
        self,
        bin_override: Path | None = None,
        lib_override: Path | None = None,
        cando2_path: Path | None = None,
        runner: Path | None = None,
        runner_toolchain: str = DEFAULT_RUNNER_TOOLCHAIN,
        vector_timeout_s: float = 30.0,
    ) -> None:
        self._runner = Cando2Runner(
            cando2_path=cando2_path,
            runner_toolchain=runner_toolchain,
            bin_override=bin_override,
            lib_override=lib_override,
            vector_timeout_s=vector_timeout_s,
        )
        self._cando2_path = cando2_path
        self._initial_runner = runner
        self._bin_override = bin_override
        self._lib_override = lib_override
        self._vector_timeout_s = vector_timeout_s

    @property
    @override
    def name(self) -> str:
        return "cando2"

    @classmethod
    @override
    def add_cli_arguments(cls, parser: Any) -> None:
        """Register cando2-specific CLI options."""
        parser.add_argument(
            "--vectors",
            type=Path,
            default=None,
            help="Directory with initial test vector JSONs",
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
            "--vector-timeout",
            type=float,
            default=30.0,
            help="Timeout in seconds for individual test vectors",
        )

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
    ) -> None:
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
        )
        resolved_kind = detect_project_kind(project_dir, target_kind=target_kind)
        write_manifest(project_dir, strategy=self.name, target_kind=resolved_kind)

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
            vector_timeout_s=self._vector_timeout_s,
            collect_coverage=collect_coverage,
            bin_override=self._bin_override,
            lib_override=self._lib_override,
        )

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
            coverage_percent=run_res.coverage_percent,
            coverage_summary=run_res.coverage_summary,
        )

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
        preparer = Cando2Preparer(project_dir, cando2_path=self._cando2_path)
        preparer.teardown()
        remove_manifest(project_dir)
