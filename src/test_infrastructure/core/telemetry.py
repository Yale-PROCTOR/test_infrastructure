from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from test_infrastructure.core.models import EvaluationResult


class AttemptTelemetry(BaseModel):
    """Telemetry data collected from a single agent execution attempt."""

    model_config = ConfigDict(frozen=True)
    __test__ = False

    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    peak_context_tokens: int = 0
    cached_read_tokens: int = 0
    cached_write_tokens: int = 0
    reasoning_tokens: int = 0
    agent_steps_count: int = 0
    compaction_invoked: bool = False
    cost_usd: float = 0.0
    tool_calls_count: int = 0
    tool_calls_breakdown: dict[str, int] = Field(default_factory=dict)
    tool_errors_count: int = 0
    tool_time_s: float = 0.0
    llm_time_s: float = 0.0
    files_modified: list[str] = Field(default_factory=list)
    duration_s: float = 0.0
    agent_process_success: bool = True
    error_message: str = ""


class EfficiencyMetrics(BaseModel):
    """Derived productivity, speed, and precision metrics for test synthesis."""

    model_config = ConfigDict(frozen=True)
    __test__ = False

    first_attempt_converged: bool = False
    cache_hit_ratio: float = 0.0
    tool_success_rate: float = 100.0
    tests_per_step: float = 0.0
    coverage_per_minute: float = 0.0
    coverage_per_step: float = 0.0
    tokens_per_test: float = 0.0
    tokens_per_coverage_pct: float = 0.0
    llm_vs_tool_time_ratio: float = 0.0


class SessionTelemetry(BaseModel):
    """Aggregated session telemetry with cumulative counts and efficiency rates."""

    model_config = ConfigDict(frozen=True)
    __test__ = False

    cumulative: AttemptTelemetry
    efficiency: EfficiencyMetrics
    attempts: list[AttemptTelemetry] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert session telemetry to a flat dictionary suitable for serialization."""
        data = self.cumulative.model_dump()
        data["efficiency"] = self.efficiency.model_dump()
        return data


class RunSummary(BaseModel):
    """Structured summary of a test generation run serialized to summary.json."""

    model_config = ConfigDict(frozen=True)
    __test__ = False

    success: bool
    strategy: str
    iterations: int
    evaluation: EvaluationResult
    telemetry: SessionTelemetry | None = None


class TelemetryCollector:
    """Collects and computes multi-attempt session telemetry and efficiency rates."""

    def __init__(self) -> None:
        self._attempts: list[AttemptTelemetry] = []

    @property
    def attempts(self) -> list[AttemptTelemetry]:
        return list(self._attempts)

    def record_attempt(self, attempt_telemetry: AttemptTelemetry) -> None:
        """Record telemetry from an individual attempt."""
        self._attempts.append(attempt_telemetry)

    def compute_cumulative(self) -> AttemptTelemetry:
        """Aggregate all recorded attempts into a single cumulative telemetry record."""
        total_tokens = sum(a.total_tokens for a in self._attempts)
        input_tokens = sum(a.input_tokens for a in self._attempts)
        output_tokens = sum(a.output_tokens for a in self._attempts)
        peak_context = max((a.peak_context_tokens for a in self._attempts), default=0)
        cached_read = sum(a.cached_read_tokens for a in self._attempts)
        cached_write = sum(a.cached_write_tokens for a in self._attempts)
        reasoning_tokens = sum(a.reasoning_tokens for a in self._attempts)
        agent_steps = sum(a.agent_steps_count for a in self._attempts)
        compaction = any(a.compaction_invoked for a in self._attempts)
        cost_usd = sum(a.cost_usd for a in self._attempts)
        tool_calls = sum(a.tool_calls_count for a in self._attempts)
        tool_errors = sum(a.tool_errors_count for a in self._attempts)
        tool_time = sum(a.tool_time_s for a in self._attempts)
        duration = sum(a.duration_s for a in self._attempts)
        llm_time = max(0.0, duration - tool_time)

        breakdown: dict[str, int] = {}
        for a in self._attempts:
            for k, v in a.tool_calls_breakdown.items():
                breakdown[k] = breakdown.get(k, 0) + v

        all_files: set[str] = set()
        for a in self._attempts:
            all_files.update(a.files_modified)

        return AttemptTelemetry(
            total_tokens=total_tokens,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            peak_context_tokens=peak_context,
            cached_read_tokens=cached_read,
            cached_write_tokens=cached_write,
            reasoning_tokens=reasoning_tokens,
            agent_steps_count=agent_steps,
            compaction_invoked=compaction,
            cost_usd=cost_usd,
            tool_calls_count=tool_calls,
            tool_calls_breakdown=breakdown,
            tool_errors_count=tool_errors,
            tool_time_s=tool_time,
            llm_time_s=llm_time,
            files_modified=sorted(all_files),
            duration_s=duration,
            agent_process_success=(
                all(a.agent_process_success for a in self._attempts)
                if self._attempts
                else True
            ),
        )

    def compute_efficiency(
        self,
        final_eval: EvaluationResult,
        success: bool,
        iterations: int,
    ) -> EfficiencyMetrics:
        """Compute derived efficiency, velocity, and precision metrics."""
        cum = self.compute_cumulative()

        # 1. Cache hit ratio
        denom_cache = cum.cached_read_tokens + cum.input_tokens
        cache_hit_ratio = (
            (cum.cached_read_tokens / denom_cache) * 100.0 if denom_cache > 0 else 0.0
        )

        # 2. Tool success rate
        tool_success_rate = (
            ((cum.tool_calls_count - cum.tool_errors_count) / cum.tool_calls_count)
            * 100.0
            if cum.tool_calls_count > 0
            else 100.0
        )

        # 3. Tests per step
        tests_per_step = (
            final_eval.tests_count / cum.agent_steps_count
            if cum.agent_steps_count > 0
            else 0.0
        )

        # 4. Coverage rates
        cov = final_eval.coverage_percent or 0.0
        dur_mins = cum.duration_s / 60.0
        coverage_per_minute = cov / dur_mins if dur_mins > 0 else 0.0
        coverage_per_step = (
            cov / cum.agent_steps_count if cum.agent_steps_count > 0 else 0.0
        )

        # 5. Token efficiency
        tokens_per_test = (
            cum.total_tokens / final_eval.tests_count
            if final_eval.tests_count > 0
            else 0.0
        )
        tokens_per_cov = cum.total_tokens / cov if cov > 0 else 0.0

        # 6. LLM vs tool time ratio
        llm_vs_tool_ratio = (
            (cum.tool_time_s / cum.duration_s) * 100.0 if cum.duration_s > 0 else 0.0
        )

        first_converged = iterations == 1 and success

        return EfficiencyMetrics(
            first_attempt_converged=first_converged,
            cache_hit_ratio=round(cache_hit_ratio, 2),
            tool_success_rate=round(tool_success_rate, 2),
            tests_per_step=round(tests_per_step, 2),
            coverage_per_minute=round(coverage_per_minute, 2),
            coverage_per_step=round(coverage_per_step, 2),
            tokens_per_test=round(tokens_per_test, 1),
            tokens_per_coverage_pct=round(tokens_per_cov, 1),
            llm_vs_tool_time_ratio=round(llm_vs_tool_ratio, 2),
        )

    def finalize(
        self,
        final_eval: EvaluationResult,
        success: bool,
        iterations: int,
    ) -> SessionTelemetry:
        """Generate final SessionTelemetry containing stats and efficiency card."""
        cumulative = self.compute_cumulative()
        efficiency = self.compute_efficiency(final_eval, success, iterations)
        return SessionTelemetry(
            cumulative=cumulative,
            efficiency=efficiency,
            attempts=self.attempts,
        )
