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


class Cando2RunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    successes: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    incorrect_testcases: list[Cando2TestCaseFailure] = Field(default_factory=list)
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

    def format_readable(self) -> str:
        lines = [
            "Cando2 Test Results Summary:",
            f"  Total tests: {self.tests}",
            f"  Successes:   {self.successes}",
            f"  Failures:    {self.failures}",
            f"  Errors:      {self.errors}",
            f"  Skipped:     {self.skipped}",
        ]
        if self.compiler_errors:
            lines.append("\nCompiler Errors:")
            for i, err in enumerate(self.compiler_errors, 1):
                lines.append(f"  {i}) {err}")
        if self.execution_error:
            lines.append(f"\nExecution Error:\n  {self.execution_error}")
        if self.incorrect_testcases:
            lines.append("\nFailing Testcases:")
            for tc in self.incorrect_testcases:
                desc = tc.message or tc.outcome or "failed"
                lines.append(f"  - {tc.name}: {desc}")
                if tc.diff:
                    lines.append(f"    Diff: {tc.diff}")
                if tc.test_vector_path:
                    lines.append(f"    Vector file: {tc.test_vector_path}")
        if self.coverage:
            lines.append(f"\n{self.coverage.format_readable()}")
        return "\n".join(lines)
