from __future__ import annotations

from pathlib import Path
from typing import Protocol

from testgen_agent.core.models import EvaluationResult


class TestGenStrategy(Protocol):
    """Protocol implemented by each test generation variant."""

    __test__: bool = False

    @property
    def name(self) -> str:
        """Name of the strategy."""
        ...

    def setup_workspace(
        self,
        project_dir: Path,
        initial_assets: Path | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        """Scaffold dependencies, harness templates, and initial test vectors."""
        ...

    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float = 300.0,
    ) -> EvaluationResult:
        """Execute the test suite, parsing results into counts & feedback."""
        ...

    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
    ) -> str:
        """Render the prompt for the coding agent."""
        ...

    def is_converged(self, evaluation: EvaluationResult) -> bool:
        """Determine if all tests pass and criteria are satisfied."""
        ...

    def teardown(self, project_dir: Path) -> None:
        """Purge scaffolded test harnesses, vectors, and strategy artifacts."""
        ...
