from __future__ import annotations

from test_infrastructure.core.models import EvaluationResult, VerificationRun
from test_infrastructure.core.render import render_evaluation, render_verification


def test_counts_are_always_rendered() -> None:
    text = render_evaluation(
        EvaluationResult(
            successes_count=3, failures_count=1, errors_count=2, skipped_count=4
        )
    )
    assert "Total tests: 10" in text
    assert "Successes:   3" in text
    assert "Failures:    1" in text
    assert "Errors:      2" in text
    assert "Skipped:     4" in text


def test_sections_appear_only_when_their_field_is_set() -> None:
    text = render_evaluation(EvaluationResult(successes_count=1))
    for section in (
        "Compiler Errors",
        "Execution Error",
        "Failing Testcases",
        "Warnings",
        "Coverage",
        "Verification",
    ):
        assert section not in text


def test_build_failed_shows_errors_and_no_failure_list() -> None:
    text = render_evaluation(
        EvaluationResult(compiler_errors=["error[E0425]: nope", "error[E0308]: bad"])
    )
    assert "Compiler Errors:" in text
    assert "1) error[E0425]: nope" in text
    assert "2) error[E0308]: bad" in text
    assert "Failing Testcases" not in text


def test_execution_error_is_rendered_once() -> None:
    text = render_evaluation(EvaluationResult(execution_error="runner crashed"))
    assert text.count("runner crashed") == 1
    assert "Execution Error:" in text


def test_failing_testcases_show_message_diff_and_vector() -> None:
    text = render_evaluation(
        EvaluationResult(
            failures_count=2,
            failing_testcases=[
                {"name": "a", "message": "boom", "test_vector_path": "/v/a.json"},
                {"name": "b", "outcome": "Timeout", "diff": "-x\n+y"},
            ],
        )
    )
    assert "- a: boom" in text
    assert "Vector file: /v/a.json" in text
    assert "- b: Timeout" in text
    assert "Diff: -x\n+y" in text


def test_coverage_is_rendered_from_the_summary_dict() -> None:
    text = render_evaluation(
        EvaluationResult(
            successes_count=1,
            coverage_percent=75.0,
            coverage_summary={
                "lines": {"covered": 3, "count": 4, "percent": 75.0},
                "functions": {"covered": 1, "count": 2, "percent": 50.0},
            },
        )
    )
    assert "Lines:     3/4 (75.0%)" in text
    assert "Functions: 1/2 (50.0%)" in text


def test_warnings_are_listed_and_advice_matches_only_its_code() -> None:
    res = EvaluationResult(
        successes_count=1,
        warnings=["quality_gate: placeholders", "other: something"],
    )
    text = render_evaluation(res, advice={"quality_gate": "Parameterize your tests."})
    assert "quality_gate: placeholders" in text
    assert "other: something" in text
    assert text.count("Parameterize your tests.") == 1


def test_workspace_integrity_warning_carries_the_read_only_guidance() -> None:
    res = EvaluationResult(
        successes_count=1,
        warnings=["workspace_integrity: reverted read-only files: src/lib.rs"],
    )
    text = render_evaluation(res)
    assert "src/lib.rs" in text
    assert "READ-ONLY" in text


def test_passed_verification_is_one_line() -> None:
    res = EvaluationResult(
        successes_count=1,
        verifications=[
            VerificationRun(
                kind="relocation", result=EvaluationResult(successes_count=1)
            )
        ],
    )
    text = render_evaluation(res)
    assert "Verification 'relocation': passed" in text
    assert "FAILED" not in text


def test_failed_relocation_shows_guidance_and_the_clone_failures() -> None:
    clone = EvaluationResult(
        successes_count=1,
        failures_count=1,
        failing_testcases=[{"name": "01_argv0", "diff": "- /old/path\n+ /new/path"}],
    )
    run = VerificationRun(kind="relocation", result=clone)
    text = render_verification(run)
    assert "Relocation Verification FAILED" in text
    assert '"is_regex": true' in text
    assert "01_argv0" in text
    assert "- /old/path" in text
    assert "Verification 'relocation': FAILED" not in text

    full = render_evaluation(EvaluationResult(successes_count=2, verifications=[run]))
    assert "Relocation Verification FAILED" in full
    assert "01_argv0" in full


def test_unknown_verification_kind_still_renders_its_result() -> None:
    run = VerificationRun(
        kind="repeat", result=EvaluationResult(compiler_errors=["error[E0425]"])
    )
    text = render_verification(run)
    assert "repeat" in text
    assert "error[E0425]" in text


def test_render_is_a_pure_function_of_the_fields() -> None:
    a = EvaluationResult(failures_count=1, summary="one")
    b = a.model_copy(update={"summary": "something else entirely"})
    assert render_evaluation(a) == render_evaluation(b)
    assert "something else entirely" not in render_evaluation(b)


def test_max_failures_bounds_the_failing_testcase_list() -> None:
    res = EvaluationResult(
        failures_count=5,
        failing_testcases=[{"name": f"v{i}", "message": "bad"} for i in range(5)],
    )
    text = render_evaluation(res, max_failures=2)
    assert "- v1: bad" in text
    assert "- v2: bad" not in text
    assert "3 more" in text
    assert "- v4: bad" in render_evaluation(res)
