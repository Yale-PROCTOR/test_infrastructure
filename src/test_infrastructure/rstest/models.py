from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from test_infrastructure.core.coverage import (
    CoverageSummary,
)

ProjectKind = Literal["bin", "lib"]


class OutputConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    pattern: str = ""
    is_regex: bool = False


class TestVector(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    argv: list[str] = Field(default_factory=list)
    stdin: str = ""
    rc: int = 0
    stdout: OutputConfig | None = None
    stderr: OutputConfig | None = None
    lib_state_in: dict[str, Any] | None = None
    lib_state_out: dict[str, Any] | None = None
    has_ub: str | None = None


class TestCaseFailure(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    name: str
    message: str
    test_vector_path: Path | None = None


class TestRunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    successes: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    incorrect_testcases: list[TestCaseFailure] = Field(default_factory=list)
    compiler_errors: list[str] = Field(default_factory=list)
    execution_error: str = ""
    coverage: CoverageSummary | None = None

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
