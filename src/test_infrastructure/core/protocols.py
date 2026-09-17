from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Protocol

from test_infrastructure.core.models import EvaluationResult


class TestGenStrategy(Protocol):
    """Protocol implemented by each test generation variant."""

    __test__: bool = False

    @property
    def name(self) -> str:
        """Name of the strategy."""
        ...

    @classmethod
    def add_cli_arguments(cls, parser: Any) -> None:
        """Register strategy-specific CLI arguments onto the given parser/group."""
        ...

    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
    ) -> None:
        """Scaffold dependencies, harness templates, and initial test vectors."""
        ...

    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        """Execute the test suite, parsing results into counts & feedback."""
        ...

    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
        min_coverage: float | None = None,
    ) -> str:
        """Render the prompt for the coding agent."""
        ...

    def is_converged(
        self,
        evaluation: EvaluationResult,
        min_coverage: float | None = None,
    ) -> bool:
        """Determine if all tests pass and coverage criteria are satisfied."""
        ...

    def teardown(self, project_dir: Path) -> None:
        """Purge scaffolded test harnesses, vectors, and strategy artifacts."""
        ...

    def complete_test_vectors(
        self,
        project_dir: Path,
        timeout_s: float,
    ) -> tuple[bool, str]:
        """Optionally complete expected outputs for qualifying test vectors."""
        return True, ""
