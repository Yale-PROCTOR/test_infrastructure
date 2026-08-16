from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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
    test_vector_data: dict[str, Any] | None = None


class CoverageItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    count: int = 0
    covered: int = 0
    percent: float = 0.0


class FileCoverage(BaseModel):
    model_config = ConfigDict(frozen=True)

    filename: str
    lines: CoverageItem = Field(default_factory=CoverageItem)
    functions: CoverageItem = Field(default_factory=CoverageItem)
    regions: CoverageItem = Field(default_factory=CoverageItem)


class CoverageSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    lines: CoverageItem = Field(default_factory=CoverageItem)
    functions: CoverageItem = Field(default_factory=CoverageItem)
    regions: CoverageItem = Field(default_factory=CoverageItem)
    files: list[FileCoverage] = Field(default_factory=list)

    def format_readable(self) -> str:
        lines = [
            "Coverage Summary:",
            (
                f"  Lines:     {self.lines.covered}/{self.lines.count} "
                f"({self.lines.percent:.1f}%)"
            ),
            (
                f"  Functions: {self.functions.covered}/{self.functions.count} "
                f"({self.functions.percent:.1f}%)"
            ),
            (
                f"  Regions:   {self.regions.covered}/{self.regions.count} "
                f"({self.regions.percent:.1f}%)"
            ),
        ]
        if self.files:
            lines.append("\nFile Details:")
            for f in self.files:
                rel = Path(f.filename).name
                lines.append(
                    f"  - {rel}: lines {f.lines.percent:.1f}%, "
                    f"funcs {f.functions.percent:.1f}%"
                )
        return "\n".join(lines)


class TestRunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    tests: int = 0
    successes: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    incorrect_testcases: list[TestCaseFailure] = Field(default_factory=list)
    compiler_errors: list[str] = Field(default_factory=list)
    execution_error: str = ""
    coverage: CoverageSummary | None = None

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
            "Test Results Summary:",
            f"  Total tests: {self.tests}",
            f"  Successes:   {self.successes}",
            f"  Failures:    {self.failures}",
            f"  Errors:      {self.errors}",
            f"  Skipped:     {self.skipped}",
        ]
        if self.coverage is not None:
            lines.append(f"\n{self.coverage.format_readable()}")
        if self.compiler_errors:
            lines.append("\nCompiler Errors:")
            for i, err in enumerate(self.compiler_errors, 1):
                lines.append(f"  {i}) {err}")
        if self.execution_error:
            lines.append(f"\nExecution Error:\n  {self.execution_error}")
        if self.incorrect_testcases:
            lines.append("\nFailing Testcases:")
            for tc in self.incorrect_testcases:
                lines.append(f"  - {tc.name}: {tc.message}")
                if tc.test_vector_path:
                    lines.append(f"    Vector file: {tc.test_vector_path}")
        return "\n".join(lines)
