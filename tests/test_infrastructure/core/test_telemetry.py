from __future__ import annotations

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.telemetry import (
    AttemptTelemetry,
    RunSummary,
    TelemetryCollector,
)


def test_telemetry_collector_single_attempt() -> None:
    collector = TelemetryCollector()
    attempt = AttemptTelemetry(
        total_tokens=1000,
        input_tokens=200,
        output_tokens=100,
        peak_context_tokens=800,
        cached_read_tokens=700,
        cached_write_tokens=0,
        reasoning_tokens=50,
        agent_steps_count=5,
        compaction_invoked=False,
        cost_usd=0.01,
        tool_calls_count=10,
        tool_calls_breakdown={"bash": 6, "edit": 4},
        tool_errors_count=1,
        tool_time_s=10.0,
        llm_time_s=50.0,
        files_modified=["tests/int_tests.rs"],
        duration_s=60.0,
        agent_process_success=True,
    )
    collector.record_attempt(attempt)

    eval_result = EvaluationResult(
        passed=True,
        tests_count=20,
        successes_count=20,
        coverage_percent=80.0,
    )

    session = collector.finalize(eval_result, success=True, iterations=1)

    assert session.cumulative.total_tokens == 1000
    assert session.cumulative.peak_context_tokens == 800
    assert session.cumulative.tool_calls_count == 10
    assert session.cumulative.tool_errors_count == 1
    assert session.cumulative.files_modified == ["tests/int_tests.rs"]

    eff = session.efficiency
    assert eff.first_attempt_converged is True
    # cached_read: 700 / (700 + 200) = 77.78%
    assert eff.cache_hit_ratio == 77.78
    # tool_success: (10 - 1) / 10 = 90.0%
    assert eff.tool_success_rate == 90.0
    # tests_per_step: 20 / 5 = 4.0
    assert eff.tests_per_step == 4.0
    # coverage_per_minute: 80 / 1.0 min = 80.0
    assert eff.coverage_per_minute == 80.0
    # tokens_per_test: 1000 / 20 = 50.0
    assert eff.tokens_per_test == 50.0

    d = session.to_dict()
    assert d["total_tokens"] == 1000
    assert "efficiency" in d
    assert d["efficiency"]["first_attempt_converged"] is True


def test_telemetry_collector_multi_attempt() -> None:
    collector = TelemetryCollector()
    att1 = AttemptTelemetry(
        total_tokens=1000,
        input_tokens=300,
        cached_read_tokens=700,
        peak_context_tokens=600,
        agent_steps_count=4,
        tool_calls_count=5,
        tool_calls_breakdown={"read": 3, "edit": 2},
        tool_errors_count=0,
        tool_time_s=5.0,
        duration_s=30.0,
        files_modified=["tests/int_tests.rs"],
    )
    att2 = AttemptTelemetry(
        total_tokens=2000,
        input_tokens=500,
        cached_read_tokens=1500,
        peak_context_tokens=900,
        agent_steps_count=6,
        tool_calls_count=8,
        tool_calls_breakdown={"edit": 4, "bash": 4},
        tool_errors_count=1,
        tool_time_s=10.0,
        duration_s=30.0,
        files_modified=["tests/test_vectors/01.json"],
    )
    collector.record_attempt(att1)
    collector.record_attempt(att2)

    eval_result = EvaluationResult(
        passed=True,
        tests_count=10,
        successes_count=10,
        coverage_percent=90.0,
    )

    session = collector.finalize(eval_result, success=True, iterations=2)

    assert session.cumulative.total_tokens == 3000
    assert session.cumulative.peak_context_tokens == 900
    assert session.cumulative.agent_steps_count == 10
    assert session.cumulative.tool_calls_count == 13
    assert session.cumulative.tool_calls_breakdown == {
        "read": 3,
        "edit": 6,
        "bash": 4,
    }
    assert session.cumulative.files_modified == [
        "tests/int_tests.rs",
        "tests/test_vectors/01.json",
    ]
    assert session.efficiency.first_attempt_converged is False


def test_telemetry_agent_process_success_isolation() -> None:
    collector = TelemetryCollector()
    att1 = AttemptTelemetry(agent_process_success=True)
    att2 = AttemptTelemetry(agent_process_success=False)
    collector.record_attempt(att1)
    collector.record_attempt(att2)

    eval_result = EvaluationResult(passed=True, tests_count=5, successes_count=5)
    session = collector.finalize(eval_result, success=True, iterations=2)

    assert session.cumulative.agent_process_success is False
    d = session.to_dict()
    assert "agent_process_success" in d
    assert d["agent_process_success"] is False
    assert "success" not in d


def test_run_summary_serialization_roundtrip() -> None:
    eval_result = EvaluationResult(
        passed=True,
        tests_count=5,
        successes_count=5,
        coverage_percent=80.0,
    )
    collector = TelemetryCollector()
    collector.record_attempt(
        AttemptTelemetry(agent_process_success=True, total_tokens=500)
    )
    session = collector.finalize(eval_result, success=True, iterations=1)

    summary = RunSummary(
        success=True,
        strategy="cando2",
        iterations=1,
        evaluation=eval_result,
        telemetry=session,
    )

    json_str = summary.model_dump_json(indent=2)
    loaded = RunSummary.model_validate_json(json_str)

    assert loaded.success is True
    assert loaded.strategy == "cando2"
    assert loaded.iterations == 1
    assert loaded.evaluation.tests_count == 5
    assert loaded.evaluation.coverage_percent == 80.0
    assert loaded.telemetry is not None
    assert loaded.telemetry.cumulative.total_tokens == 500
    assert loaded.telemetry.cumulative.agent_process_success is True
    assert loaded.telemetry.efficiency.first_attempt_converged is True
