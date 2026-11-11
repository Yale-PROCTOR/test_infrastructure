from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

# Default limit for each test vector (`--vector-timeout`), in seconds.
DEFAULT_VECTOR_TIMEOUT_S = 60.0

EvaluationStatus = Literal["ok", "failed", "build_failed", "harness_error", "no_tests"]


class VerificationRun(BaseModel):
    """An extra run of the same suite that checks the primary result.

    `kind` names the check (`"relocation"` today); `result` is that run's own
    complete `EvaluationResult`. The primary run is the enclosing result, not an
    entry of this list.
    """

    model_config = ConfigDict(frozen=True)

    kind: str
    result: EvaluationResult


class EvaluationResult(BaseModel):
    """Authoritative outcome of one evaluation of a test suite.

    Each fact is reported in one place: rustc diagnostics in `compiler_errors`,
    harness-level failures (build, missing report, ...) in `execution_error`, and
    per-vector outcomes in `failures_count` / `errors_count` / `failing_testcases`.
    `errors_count` counts only vectors that ran and errored; it does NOT include
    harness-level failures, which leave the counts at 0.

    `status` is derived from the facts above and classifies why a run is (not) ok;
    `passed` is derived too, `passed == (status == "ok")`:

    - `ok`: tests ran, none failed or errored, and every verification passed.
    - `build_failed`: the candidate project did not compile (`compiler_errors`).
    - `harness_error`: the harness could not run (`execution_error` only), e.g. the
      runner build failed, `test_vectors/` is missing or no report was produced.
    - `failed`: vectors ran and some failed or errored, or a verification failed
      (the cause is in `verifications[i].result`).
    - `no_tests`: nothing failed, but no vector ran (all counts are 0).

    `tests_count` is derived: `successes + failures + errors + skipped`, i.e. the
    tests that produced an outcome. It is 0 for `build_failed` and `harness_error`
    (no test ran), so counts are comparable across every status; read `status`
    and `compiler_errors` / `execution_error` for why nothing ran.

    `verifications` holds the extra runs that checked the primary one (e.g. the
    suite re-run in a relocated clone), each a complete `EvaluationResult`. An empty
    list means no extra check ran. They never overwrite the primary's own counts or
    failures; a run whose primary is ok but has a failed verification is `failed`.

    `warnings` lists machine-readable advisories that do not change `passed` or
    `status`, as `"<code>: <text>"` strings. Known codes:
    `test_vector_quality_gate` (every test vector is an empty or unmodified
    placeholder, so "all green" is vacuous) and `workspace_integrity` (the agent
    edited read-only files and they were reverted; added by the loop).
    """

    model_config = ConfigDict(frozen=True)
    __test__ = False

    successes_count: int = 0
    failures_count: int = 0
    errors_count: int = 0
    skipped_count: int = 0
    compiler_errors: list[str] = Field(default_factory=list)
    execution_error: str = ""
    failing_testcases: list[dict[str, Any]] = Field(default_factory=list)
    coverage_percent: float | None = None
    coverage_summary: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)
    verifications: list[VerificationRun] = Field(default_factory=list)

    @computed_field
    @property
    def tests_count(self) -> int:
        return (
            self.successes_count
            + self.failures_count
            + self.errors_count
            + self.skipped_count
        )

    @computed_field
    @property
    def status(self) -> EvaluationStatus:
        if self.compiler_errors:
            return "build_failed"
        if self.execution_error:
            return "harness_error"
        if self.failures_count > 0 or self.errors_count > 0:
            return "failed"
        if self.tests_count == 0:
            return "no_tests"
        if any(not v.result.passed for v in self.verifications):
            return "failed"
        return "ok"

    @computed_field
    @property
    def passed(self) -> bool:
        return self.status == "ok"


VerificationRun.model_rebuild()
EvaluationResult.model_rebuild()

CommandKind = Literal["generate", "setup", "run", "teardown"]
StrategyName = Literal["cando2", "rstest"]


class TestGenConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    command: CommandKind = "run"
    strategy: StrategyName = "cando2"
    target_kind: Literal["lib", "bin"] | None = None
    skeleton_format: Literal["json", "markdown", "all"] = "json"
    agent: str = "opencode"
    model: str | None = None
    attempts: int = Field(default=3, ge=0)
    # Time limits, each for one thing (there is no limit for the whole command).
    # Each build step: cargo builds, `cargo add`, coverage reports.
    build_timeout_s: float = Field(default=900.0, gt=0.0)
    # Each coding-agent attempt (`generate`).
    agent_timeout_s: float = Field(default=900.0, gt=0.0)
    bin_override: Path | None = None
    lib_override: Path | None = None
    vectors: Path | None = None
    collect_coverage: bool = False
    min_coverage: float | None = Field(default=None, ge=0.0, le=100.0)
    complete_vectors: bool = False
    # Each test vector; a vector run's own limit is derived from it.
    vector_timeout_s: float = Field(default=DEFAULT_VECTOR_TIMEOUT_S, gt=0.0)
    runner: Path | None = None
    cando2_path: Path | None = None
    # Cargo target directory for the candidate's build (cando2 `run` only); None
    # means `<project>/target`.
    target_dir: Path | None = None
    # Also run the vectors under a sanitizer, a verification the run must pass
    # (cando2 only). On by default for cando2's `generate`; an explicit `None` turns
    # it off.
    sanitize: Literal["address"] | None = None
    # Run drafts under AddressSanitizer before completing them, and mark the ones it
    # reports on `has_ub` (cando2 only). On by default for cando2's `generate`.
    sanitize_completion: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            # Accept `<name>` as alias for `<name>_s` for the time limits
            for name in ("build_timeout", "agent_timeout", "vector_timeout"):
                if name in data and f"{name}_s" not in data:
                    data = dict(data)
                    data[f"{name}_s"] = data.pop(name)
            # Accept auto_complete as alias for complete_vectors
            if "auto_complete" in data and "complete_vectors" not in data:
                data = dict(data)
                data["complete_vectors"] = data.pop("auto_complete")
            # Completing vectors rewrites the project, so it is on by default only
            # for `generate`; every other command must be asked for it explicitly.
            if "complete_vectors" not in data:
                data = dict(data)
                data["complete_vectors"] = data.get("command") == "generate"
            # High-quality generation keeps UB out of the suite: cando2's `generate`
            # completes drafts under ASan and gates convergence on the `asan` check.
            cando2_generate = (
                data.get("command") == "generate"
                and data.get("strategy", "cando2") == "cando2"
            )
            if data.get("sanitize_completion") is None:
                data = dict(data)
                data["sanitize_completion"] = cando2_generate
            if "sanitize" not in data:
                data = dict(data)
                data["sanitize"] = "address" if cando2_generate else None
        return data

    @model_validator(mode="after")
    def _validate_command_requirements(self) -> Self:
        if (
            self.command == "generate"
            and self.agent != "fake"
            and (not self.model or not self.model.strip())
        ):
            raise ValueError("`model` is required when `command` is 'generate'.")
        if self.target_dir is not None and (
            self.command != "run" or self.strategy != "cando2"
        ):
            raise ValueError("`target_dir` is only supported by `run` with cando2.")
        if self.sanitize is not None and self.strategy != "cando2":
            raise ValueError("`sanitize` is only supported by the cando2 strategy.")
        if self.sanitize_completion and self.strategy != "cando2":
            raise ValueError(
                "`sanitize_completion` is only supported by the cando2 strategy."
            )
        return self

    def get_strategy_kwargs(self) -> dict[str, Any]:
        """Extract keyword arguments relevant to strategy initialization."""
        kwargs: dict[str, Any] = {
            "bin_override": self.bin_override,
            "lib_override": self.lib_override,
            "vector_timeout_s": self.vector_timeout_s,
        }
        if self.runner is not None:
            kwargs["runner"] = self.runner
        if self.cando2_path is not None:
            kwargs["cando2_path"] = self.cando2_path
        if self.target_dir is not None:
            kwargs["target_dir"] = self.target_dir
        if self.sanitize is not None:
            kwargs["sanitize"] = self.sanitize
        if self.sanitize_completion:
            kwargs["sanitize_completion"] = True
        return kwargs


class TestGenRunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    success: bool
    # True only when an attempt met the strategy's convergence criteria. A run can
    # succeed (tests pass) without converging, e.g. coverage stayed below target.
    converged: bool = False
    strategy_name: str
    iterations: int
    final_evaluation: EvaluationResult
    artifacts_dir: Path | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
