from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    TestGenRunResult,
    VerificationRun,
)


def test_evaluation_result() -> None:
    res = EvaluationResult(
        successes_count=5,
        failures_count=0,
        errors_count=0,
        skipped_count=0,
        coverage_percent=100.0,
        failing_testcases=[{"name": "tc1", "message": "assertion error"}],
    )
    assert res.passed is True
    assert res.tests_count == 5
    assert len(res.failing_testcases) == 1
    assert res.failing_testcases[0]["name"] == "tc1"


def test_test_gen_config_defaults() -> None:
    from test_infrastructure.core.models import TestGenConfig

    cfg = TestGenConfig()
    assert cfg.command == "run"
    assert cfg.strategy == "cando2"
    assert cfg.agent == "opencode"
    assert cfg.attempts == 3
    assert cfg.build_timeout_s == 900.0
    assert cfg.agent_timeout_s == 900.0
    assert cfg.vector_timeout_s == 60.0
    assert cfg.runner is None
    assert cfg.cando2_path is None
    assert cfg.complete_vectors is False


def test_test_gen_config_custom() -> None:
    from test_infrastructure.core.models import TestGenConfig

    cfg = TestGenConfig(
        command="generate",
        strategy="cando2",
        agent="claude-code",
        model="claude-3-5-sonnet",
        attempts=5,
        build_timeout_s=150.0,
        agent_timeout_s=1200.0,
        vector_timeout_s=45.0,
        runner=Path("/tmp/runner"),
        cando2_path=Path("/tmp/cando2"),
    )
    assert cfg.command == "generate"
    assert cfg.strategy == "cando2"
    assert cfg.agent == "claude-code"
    assert cfg.model == "claude-3-5-sonnet"
    assert cfg.attempts == 5
    assert cfg.build_timeout_s == 150.0
    assert cfg.agent_timeout_s == 1200.0
    assert cfg.vector_timeout_s == 45.0
    assert cfg.runner == Path("/tmp/runner")
    assert cfg.cando2_path == Path("/tmp/cando2")


def test_test_gen_config_generate_requires_model() -> None:
    import pytest
    from pydantic import ValidationError

    from test_infrastructure.core.models import TestGenConfig

    with pytest.raises(ValidationError, match="`model` is required"):
        TestGenConfig(command="generate", agent="opencode")

    # Fake agent does not require model
    cfg_fake = TestGenConfig(command="generate", agent="fake")
    assert cfg_fake.model is None


def test_test_gen_config_aliases_and_strategy_kwargs() -> None:
    from test_infrastructure.core.models import TestGenConfig
    from test_infrastructure.core.registry import build_strategy

    cfg = TestGenConfig.model_validate(
        {
            "command": "setup",
            "strategy": "cando2",
            "vector_timeout": 60.0,
            "auto_complete": False,
            "runner": "/tmp/custom_runner",
            "cando_path": "/tmp/custom_cando",
        }
    )
    assert cfg.command == "setup"
    assert cfg.vector_timeout_s == 60.0
    assert cfg.complete_vectors is False
    assert cfg.runner == Path("/tmp/custom_runner")

    kwargs = cfg.get_strategy_kwargs()
    assert kwargs["vector_timeout_s"] == 60.0
    assert kwargs["runner"] == Path("/tmp/custom_runner")

    strategy = build_strategy(cfg)
    assert strategy.name == "cando2"


def test_test_gen_config_target_dir_reaches_the_cando2_runner() -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy
    from test_infrastructure.core.models import TestGenConfig
    from test_infrastructure.core.registry import build_strategy

    cfg = TestGenConfig(command="run", strategy="cando2", target_dir=Path("/tmp/t"))
    strategy = build_strategy(cfg)
    assert isinstance(strategy, Cando2Strategy)
    assert strategy._runner.target_dir == Path("/tmp/t")

    # Unset, the strategies do not receive it at all.
    assert "target_dir" not in TestGenConfig().get_strategy_kwargs()


@pytest.mark.parametrize(
    ("command", "strategy"), [("run", "rstest"), ("setup", "cando2")]
)
def test_test_gen_config_target_dir_is_only_for_cando2_run(
    command: str, strategy: str
) -> None:
    from pydantic import ValidationError

    from test_infrastructure.core.models import TestGenConfig

    with pytest.raises(ValidationError, match="target_dir"):
        TestGenConfig.model_validate(
            {"command": command, "strategy": strategy, "target_dir": "/tmp/t"}
        )


def test_test_gen_run_result() -> None:
    eval_res = EvaluationResult(successes_count=3)
    run_res = TestGenRunResult(
        success=True,
        strategy_name="rstest",
        iterations=1,
        final_evaluation=eval_res,
    )
    assert run_res.success is True
    assert run_res.strategy_name == "rstest"


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"successes_count": 2}, "ok"),
        ({"successes_count": 1, "skipped_count": 1}, "ok"),
        ({"successes_count": 1, "failures_count": 1}, "failed"),
        ({"successes_count": 1, "errors_count": 1}, "failed"),
        ({"successes_count": 3, "compiler_errors": ["E0425"]}, "build_failed"),
        (
            {"compiler_errors": ["E0425"], "execution_error": "cargo build failed"},
            "build_failed",
        ),
        ({"execution_error": "test_vectors/ missing"}, "harness_error"),
        ({"successes_count": 3, "execution_error": "no report"}, "harness_error"),
        ({}, "no_tests"),
        ({"summary": "nothing ran"}, "no_tests"),
    ],
)
def test_evaluation_result_status(fields: dict[str, Any], status: str) -> None:
    res = EvaluationResult(**fields)
    assert res.status == status
    assert res.passed == (res.status == "ok")


def test_passed_is_derived_not_a_constructor_field() -> None:
    assert "passed" not in EvaluationResult.model_fields
    assert "passed" in EvaluationResult.model_computed_fields
    assert (
        json.loads(EvaluationResult(successes_count=1).model_dump_json())["passed"]
        is True
    )


def _verification(kind: str, **fields: Any) -> VerificationRun:
    return VerificationRun(kind=kind, result=EvaluationResult(**fields))


def test_failed_verification_makes_an_otherwise_ok_run_failed() -> None:
    res = EvaluationResult(
        successes_count=4,
        verifications=[_verification("relocation", failures_count=2)],
    )
    assert res.status == "failed"
    assert res.passed is False
    assert res.successes_count == 4
    assert res.failures_count == 0


def test_passing_verifications_keep_the_run_ok() -> None:
    res = EvaluationResult(
        successes_count=4,
        verifications=[
            _verification("relocation", successes_count=4),
            _verification("repeat", successes_count=4),
        ],
    )
    assert res.status == "ok"
    assert res.passed is True


def test_verifications_do_not_mask_the_primary_cause() -> None:
    res = EvaluationResult(
        compiler_errors=["E0425"],
        verifications=[_verification("relocation", successes_count=1)],
    )
    assert res.status == "build_failed"


def test_one_failed_verification_among_many_fails_the_run() -> None:
    res = EvaluationResult(
        successes_count=1,
        verifications=[
            _verification("relocation", successes_count=1),
            _verification("repeat", failures_count=1),
        ],
    )
    assert res.passed is False


def test_evaluation_result_status_is_serialized() -> None:
    res = EvaluationResult(execution_error="boom")
    assert json.loads(res.model_dump_json())["status"] == "harness_error"
    assert res.model_dump()["status"] == "harness_error"


def test_evaluation_result_status_follows_model_copy() -> None:
    """Status is derived, so loop-level `model_copy(update=...)` stays coherent."""
    res = EvaluationResult(successes_count=2)
    flipped = res.model_copy(update={"passed": False, "failures_count": 1})
    assert res.status == "ok"
    assert flipped.status == "failed"


def test_evaluation_result_warnings_default_to_empty() -> None:
    res = EvaluationResult(successes_count=1)
    assert res.warnings == []
    dumped = json.loads(res.model_dump_json())
    assert dumped["warnings"] == []


def test_tests_count_is_the_sum_of_the_outcome_counts() -> None:
    res = EvaluationResult(
        successes_count=3,
        failures_count=2,
        errors_count=1,
        skipped_count=4,
    )
    assert res.tests_count == 10
    assert json.loads(res.model_dump_json())["tests_count"] == 10


def test_tests_count_is_not_a_constructor_field() -> None:
    assert "tests_count" not in EvaluationResult.model_fields
    assert "tests_count" in EvaluationResult.model_computed_fields


def test_tests_count_follows_model_copy() -> None:
    res = EvaluationResult(successes_count=2)
    flipped = res.model_copy(update={"passed": False, "failures_count": 1})
    assert res.tests_count == 2
    assert flipped.tests_count == 3


def test_tests_count_is_zero_when_nothing_ran() -> None:
    build_failed = EvaluationResult(compiler_errors=["E0425"])
    harness = EvaluationResult(execution_error="no report")
    assert build_failed.tests_count == 0
    assert harness.tests_count == 0


def test_verifications_default_to_empty() -> None:
    assert EvaluationResult(successes_count=1).verifications == []


def test_verification_run_round_trips_and_has_its_own_status() -> None:
    from test_infrastructure.core.models import VerificationRun

    inner = EvaluationResult(compiler_errors=["error[E0425]"])
    outer = EvaluationResult(
        successes_count=1,
        verifications=[VerificationRun(kind="relocation", result=inner)],
    )
    restored = EvaluationResult.model_validate_json(outer.model_dump_json())
    assert restored.verifications[0].kind == "relocation"
    assert restored.verifications[0].result.status == "build_failed"
    assert restored.status == "failed"
    assert restored.passed is False


def test_model_copy_keeps_verifications() -> None:
    from test_infrastructure.core.models import VerificationRun

    run = VerificationRun(
        kind="relocation",
        result=EvaluationResult(
            successes_count=1,
        ),
    )
    res = EvaluationResult(successes_count=1, verifications=[run])
    assert res.model_copy(update={"summary": "x"}).verifications == [run]


def test_summary_is_not_part_of_the_result() -> None:
    assert "summary" not in EvaluationResult.model_fields
    assert "summary" not in json.loads(
        EvaluationResult(successes_count=1).model_dump_json()
    )


def test_complete_vectors_defaults_to_on_only_for_generate() -> None:
    from test_infrastructure.core.models import TestGenConfig

    for command in ("run", "setup", "teardown"):
        assert TestGenConfig(command=command).complete_vectors is False
    assert TestGenConfig(command="generate", agent="fake").complete_vectors is True


def test_complete_vectors_explicit_value_wins_for_every_command() -> None:
    from test_infrastructure.core.models import TestGenConfig

    assert TestGenConfig(command="run", complete_vectors=True).complete_vectors is True
    assert (
        TestGenConfig(
            command="generate", agent="fake", complete_vectors=False
        ).complete_vectors
        is False
    )
    assert (
        TestGenConfig.model_validate(
            {"command": "run", "auto_complete": True}
        ).complete_vectors
        is True
    )


def test_sanitize_completion_defaults_to_on_only_for_cando2_generate() -> None:
    assert TestGenConfig(command="generate", agent="fake").sanitize_completion is True
    for command in ("run", "setup", "teardown"):
        assert TestGenConfig(command=command).sanitize_completion is False
    rstest = TestGenConfig(command="generate", agent="fake", strategy="rstest")
    assert rstest.sanitize_completion is False
    assert "sanitize_completion" not in rstest.get_strategy_kwargs()


def test_sanitize_completion_explicit_value_wins() -> None:
    off = TestGenConfig(command="generate", agent="fake", sanitize_completion=False)
    assert off.sanitize_completion is False
    assert "sanitize_completion" not in off.get_strategy_kwargs()
    on = TestGenConfig(command="run", sanitize_completion=True)
    assert on.get_strategy_kwargs()["sanitize_completion"] is True
    # None (the CLI without the flag) means the default.
    unset = TestGenConfig.model_validate(
        {"command": "generate", "agent": "fake", "sanitize_completion": None}
    )
    assert unset.sanitize_completion is True
    with pytest.raises(ValueError, match="sanitize_completion"):
        TestGenConfig(command="run", strategy="rstest", sanitize_completion=True)


def test_sanitize_defaults_to_address_only_for_cando2_generate() -> None:
    assert TestGenConfig(command="generate", agent="fake").sanitize == "address"
    for command in ("run", "setup", "teardown"):
        assert TestGenConfig(command=command).sanitize is None
    rstest = TestGenConfig(command="generate", agent="fake", strategy="rstest")
    assert rstest.sanitize is None
    assert "sanitize" not in rstest.get_strategy_kwargs()
    # An explicit None turns it off; `run` can still ask for it.
    off = TestGenConfig(command="generate", agent="fake", sanitize=None)
    assert off.sanitize is None
    assert TestGenConfig(command="run", sanitize="address").sanitize == "address"
