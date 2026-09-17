from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvaluationResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    passed: bool
    tests_count: int = 0
    successes_count: int = 0
    failures_count: int = 0
    errors_count: int = 0
    skipped_count: int = 0
    summary: str = ""
    compiler_errors: list[str] = Field(default_factory=list)
    execution_error: str = ""
    failing_testcases: list[dict[str, Any]] = Field(default_factory=list)
    coverage_percent: float | None = None
    coverage_summary: dict[str, Any] | None = None


class TestGenConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    strategy: str = "rstest"
    target_kind: Literal["lib", "bin"] | None = None
    skeleton_format: Literal["json", "markdown", "all"] = "json"
    agent: str = "opencode"
    model: str | None = None
    attempts: int = Field(default=3, ge=0)
    timeout_s: float = Field(default=900.0, gt=0.0)
    bin_override: Path | None = None
    lib_override: Path | None = None
    vectors: Path | None = None
    collect_coverage: bool = False
    min_coverage: float | None = Field(default=None, ge=0.0, le=100.0)
    complete_vectors: bool = True


class TestGenRunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    success: bool
    strategy_name: str
    iterations: int
    final_evaluation: EvaluationResult
    artifacts_dir: Path | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
