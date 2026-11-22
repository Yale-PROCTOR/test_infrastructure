from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from test_infrastructure.core.coverage import CoverageSummary

Cando2ProjectKind = Literal["bin", "lib"]

DEFAULT_RUNNER_TOOLCHAIN: str = "1.94.1"


class Cando2TestCaseFailure(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    name: str
    outcome: str | None = None
    message: str | None = None
    diff: str | None = None
    test_vector_path: Path | None = None


class Cando2VectorFinding(BaseModel):
    """A vector on which the candidate showed undefined behaviour, and why.

    In `Cando2RunResult.crashed` its process died of a signal (`ub.crash_reason`); in
    `sanitizer_findings` AddressSanitizer reported on it (`asan.parse_asan_report`) or
    one of rustc's UB checks failed (`asan.parse_ub_check`).
    """

    model_config = ConfigDict(frozen=True)

    name: str
    test_vector_path: Path
    reason: str


class Cando2RunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    successes: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    incorrect_testcases: list[Cando2TestCaseFailure] = Field(default_factory=list)
    crashed: list[Cando2VectorFinding] = Field(default_factory=list)
    sanitizer_findings: list[Cando2VectorFinding] = Field(default_factory=list)
    compiler_errors: list[str] = Field(default_factory=list)
    execution_error: str = ""
    coverage: CoverageSummary | None = None
    coverage_percent: float | None = None
    coverage_summary: dict[str, Any] | None = None

    @property
    def tests(self) -> int:
        """Tests that produced an outcome; derived, never stored."""
        return self.successes + self.failures + self.errors + self.skipped

    @property
    def ok(self) -> bool:
        return (
            self.tests > 0
            and self.failures == 0
            and self.errors == 0
            and not self.execution_error
            and not self.compiler_errors
        )
