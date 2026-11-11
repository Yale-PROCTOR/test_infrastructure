from __future__ import annotations

import abc
from pathlib import Path
from typing import Any, Literal

from test_infrastructure.core.models import EvaluationResult, VerificationRun


class TestGenStrategy(abc.ABC):
    """Abstract base class implemented by each test generation variant."""

    __test__: bool = False

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Name of the strategy."""
        ...

    @classmethod
    @abc.abstractmethod
    def add_cli_arguments(cls, parser: Any) -> None:
        """Register strategy-specific CLI arguments onto the given parser/group."""
        ...

    @abc.abstractmethod
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
        seed_agent_assets: bool = True,
    ) -> None:
        """Scaffold dependencies, harness templates, and initial test vectors.

        `initial_assets` are copied first. `seed_agent_assets` only decides
        whether the starter material that guides the agent is written: a
        placeholder vector when the project still has none after that, and the
        testing-patterns guide. It is meant for `generate` / `setup` and must be
        off for pure evaluation (`run`), which must not change a delivered project.
        """
        ...

    @abc.abstractmethod
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        """Execute the test suite, parsing results into counts & feedback."""
        ...

    @abc.abstractmethod
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
        min_coverage: float | None = None,
    ) -> str:
        """Render the prompt for the coding agent."""
        ...

    @abc.abstractmethod
    def is_converged(
        self,
        evaluation: EvaluationResult,
        min_coverage: float | None = None,
    ) -> bool:
        """Determine if all tests pass and coverage criteria are satisfied."""
        ...

    @abc.abstractmethod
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

    def extra_verifications(
        self,
        project_dir: Path,
        timeout_s: float,
    ) -> list[VerificationRun]:
        """Strategy-specific checks of a suite that already ran (e.g. sanitizers).

        Called by `run` after the evaluation and by `generate` once an attempt
        converged, next to the relocation check. None by default.
        """
        return []

    def finalize_workspace(self, project_dir: Path) -> None:
        """Clean up ephemeral guidance templates before deliverable."""
        return

    def prune_failing_tests(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
    ) -> int:
        """Prune or remove non-passing test vectors or test cases from the workspace.

        Returns the number of pruned testcases.
        """
        return 0

    def validate_workspace_integrity(
        self,
        project_dir: Path,
        base_commit: str,
    ) -> list[str]:
        """Validate workspace integrity by checking for unauthorized file modifications.

        Returns a list of forbidden modified file paths, or an empty list if all
        modifications are within permitted write boundaries.
        """
        return []
