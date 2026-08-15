from __future__ import annotations

from pathlib import Path
from typing import override

from testgen_agent.core.models import EvaluationResult
from testgen_agent.core.protocols import TestGenStrategy
from testgen_agent.rstest.preparer import ProjectPreparer
from testgen_agent.rstest.prompts import build_rstest_prompt
from testgen_agent.rstest.runner import TestRunner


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

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        initial_assets: Path | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        preparer = ProjectPreparer(project_dir)
        preparer.setup(
            initial_test_vectors=initial_assets,
            timeout_s=timeout_s,
        )

    @override
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float = 300.0,
    ) -> EvaluationResult:
        run_res = self._runner.run_tests(project_dir, timeout_s=timeout_s)
        return EvaluationResult(
            passed=run_res.ok,
            tests_count=run_res.tests,
            successes_count=run_res.successes,
            failures_count=run_res.failures,
            errors_count=run_res.errors,
            skipped_count=run_res.skipped,
            feedback_text=run_res.format_readable(),
            compiler_errors=run_res.compiler_errors,
            execution_error=run_res.execution_error,
        )

    @override
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
    ) -> str:
        return build_rstest_prompt(project_dir, evaluation, attempt)

    @override
    def is_converged(self, evaluation: EvaluationResult) -> bool:
        return evaluation.passed and evaluation.tests_count > 0

    @override
    def teardown(self, project_dir: Path) -> None:
        preparer = ProjectPreparer(project_dir)
        preparer.teardown()
