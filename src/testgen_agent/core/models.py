from __future__ import annotations

from pathlib import Path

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
    feedback_text: str = ""
    compiler_errors: list[str] = Field(default_factory=list)
    execution_error: str = ""
    coverage_percent: float | None = None


class LoopConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    max_attempts: int = 3
    timeout_s: float = 300.0
    agent_type: str = "opencode"


class TestGenRunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    success: bool
    strategy_name: str
    iterations: int
    final_evaluation: EvaluationResult
    artifacts_dir: Path | None = None
