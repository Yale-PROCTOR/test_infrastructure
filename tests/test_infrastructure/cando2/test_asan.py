from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.cando2.asan import (
    DEFAULT_ASAN_TOOLCHAIN,
    asan_evaluation,
    asan_options,
    asan_toolchain,
    not_checked_warning,
    parse_asan_report,
    read_asan_reports,
)
from test_infrastructure.cando2.models import (
    Cando2RunResult,
    Cando2TestCaseFailure,
    Cando2VectorFinding,
)
from test_infrastructure.cando2.prompts import build_cando2_prompt
from test_infrastructure.cando2.strategy import Cando2Strategy
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    VerificationRun,
)
from test_infrastructure.core.render import render_verification

PROJECT = Path("/work/proj")

# Trimmed from a real report on B03_organic/cc_dequeue_lib (issue #14).
OVERFLOW_REPORT = f"""\
=================================================================
==1338886==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x7b9290de0158 at pc 0x55a3b62c9a3e bp 0x7ffd05041a20 sp 0x7ffd050411e0
WRITE of size 64 at 0x7b9290de0158 thread T0
    #0 0x55a3b62c9a3d in __asan_memcpy (/cando2/target/asan/x86_64-unknown-linux-gnu/release/runner_hash_c6a076ba+0x5e7a3d)
    #1 0x7f72917c2858 in driver::src::cc_deque::copy_buffer::h749d5c803322ef12 {PROJECT}/src/cc_deque.rs:654:13
    #2 0x7f72917c2858 in cc_deque_trim_capacity {PROJECT}/src/cc_deque.rs:487:5
    #3 0x55a3b6314686 in _$LT$runner_hash_c6a076ba..State$u20$as$u20$cando2..state..RunnableState$LT$runner_hash_c6a076ba..ExpectedState$GT$$GT$::run::hd5242cdc0ffec0d2 runner_hash_c6a076ba.85a0c10ccce82cae-cgu.00

0x7b9290de0158 is located 0 bytes after 8-byte region [0x7b9290de0150,0x7b9290de0158)
allocated by thread T0 here:
    #0 0x56370b256304 in malloc (/cando2/target/asan/x86_64-unknown-linux-gnu/release/runner_hash_c6a076ba+0x5ea304)
    #1 0x7f72917c2042 in cc_deque_trim_capacity {PROJECT}/src/cc_deque.rs:484:9

SUMMARY: AddressSanitizer: heap-buffer-overflow in __asan_memcpy
"""  # noqa: E501


def test_asan_options() -> None:
    options = dict(
        item.split("=", 1) for item in asan_options(Path("/tmp/x/asan")).split(":")
    )
    assert options == {
        "detect_leaks": "0",
        "halt_on_error": "1",
        "allocator_may_return_null": "1",
        "detect_odr_violation": "0",
        "exitcode": "97",
        "log_path": "/tmp/x/asan",
    }


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({}, DEFAULT_ASAN_TOOLCHAIN),
        ({"rust-toolchain": "nightly-2025-06-23\n"}, "nightly-2025-06-23"),
        (
            {"rust-toolchain.toml": '[toolchain]\nchannel = "nightly-2024-03-05"\n'},
            "nightly-2024-03-05",
        ),
        ({"rust-toolchain": "1.94.1\n"}, DEFAULT_ASAN_TOOLCHAIN),
        (
            {"rust-toolchain.toml": '[toolchain]\nchannel = "stable"\n'},
            "nightly-2025-11-11",
        ),
    ],
)
def test_asan_toolchain(tmp_path: Path, files: dict[str, str], expected: str) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert asan_toolchain(tmp_path) == expected


def test_parse_asan_report_names_the_first_candidate_frame() -> None:
    assert parse_asan_report(OVERFLOW_REPORT, PROJECT) == (
        "AddressSanitizer: heap-buffer-overflow (WRITE of size 64) in "
        "driver::src::cc_deque::copy_buffer (src/cc_deque.rs:654)"
    )


def test_parse_asan_report_without_line_tables_or_access() -> None:
    report = (
        "==1==ERROR: AddressSanitizer: SEGV on unknown address 0x000000000000\n"
        f"    #0 0x7f in cc_deque_add_last ({PROJECT}/target/asan/x/release/"
        "libdriver.so+0x16eed)\n"
    )
    assert parse_asan_report(report, PROJECT) == (
        "AddressSanitizer: SEGV in cc_deque_add_last"
    )


def test_parse_asan_report_outside_the_candidate() -> None:
    report = OVERFLOW_REPORT.replace(str(PROJECT), "/elsewhere")
    assert parse_asan_report(report, PROJECT) == (
        "AddressSanitizer: heap-buffer-overflow (WRITE of size 64)"
    )


def test_parse_asan_report_ignores_text_without_an_error() -> None:
    assert parse_asan_report("nothing to see\n", PROJECT) is None


def test_read_asan_reports(tmp_path: Path) -> None:
    assert read_asan_reports(tmp_path, PROJECT) is None
    (tmp_path / "asan.123").write_text(OVERFLOW_REPORT, encoding="utf-8")
    reason = read_asan_reports(tmp_path, PROJECT)
    assert reason is not None
    assert reason.startswith("AddressSanitizer: heap-buffer-overflow")


def _finding(name: str) -> Cando2VectorFinding:
    return Cando2VectorFinding(
        name=name,
        test_vector_path=Path(f"/v/{name}.json"),
        reason="AddressSanitizer: heap-buffer-overflow in f",
    )


def test_asan_evaluation_fails_only_the_reported_vectors() -> None:
    # The sanitized run counts vector 2 as failed (ASan stopped it) and vector 5 as
    # failed for an output mismatch; only vector 2 fails the verification.
    run = Cando2RunResult(
        successes=7, failures=2, skipped=1, sanitizer_findings=[_finding("2")]
    )
    result = asan_evaluation(run)
    assert (result.successes_count, result.failures_count) == (8, 1)
    assert result.skipped_count == 1
    assert result.status == "failed"
    assert result.failing_testcases == [
        {
            "name": "2",
            "outcome": "AddressSanitizer",
            "message": "AddressSanitizer: heap-buffer-overflow in f",
            "test_vector_path": "/v/2.json",
        }
    ]
    assert asan_evaluation(Cando2RunResult(successes=3)).status == "ok"


def test_extra_verifications_are_off_by_default(monkeypatch) -> None:
    strategy = Cando2Strategy()

    def no_run(*args, **kwargs):
        raise AssertionError("the vectors must not run")

    monkeypatch.setattr(strategy._runner, "run_tests", no_run)
    assert strategy.extra_verifications(Path("/p"), timeout_s=1.0) == []


def test_extra_verifications_run_the_vectors_under_asan(monkeypatch) -> None:
    strategy = Cando2Strategy(sanitize="address", vector_timeout_s=7.0)
    calls: list[dict[str, object]] = []

    def run_tests(project_dir, **kwargs):
        calls.append(kwargs)
        return Cando2RunResult(
            successes=1, failures=1, sanitizer_findings=[_finding("2")]
        )

    monkeypatch.setattr(strategy._runner, "run_tests", run_tests)

    [run] = strategy.extra_verifications(Path("/p"), timeout_s=30.0)

    assert calls == [{"timeout_s": 30.0, "vector_timeout_s": 7.0, "sanitize": True}]
    assert run.kind == "asan"
    assert run.result.failures_count == 1


def test_extra_verifications_skip_when_asan_cannot_run(monkeypatch, caplog) -> None:
    strategy = Cando2Strategy(sanitize="address")
    monkeypatch.setattr(
        strategy._runner,
        "run_tests",
        lambda *a, **k: Cando2RunResult(execution_error="needs nightly-x"),
    )
    assert strategy.extra_verifications(Path("/p"), timeout_s=1.0) == []
    assert "Skipped the AddressSanitizer check: needs nightly-x" in caplog.text


def test_sanitize_is_cando2_only() -> None:
    assert TestGenConfig(sanitize="address").get_strategy_kwargs()["sanitize"] == (
        "address"
    )
    assert "sanitize" not in TestGenConfig().get_strategy_kwargs()
    with pytest.raises(ValueError, match="only supported by the cando2 strategy"):
        TestGenConfig(strategy="rstest", sanitize="address")


def _failed_asan_run() -> VerificationRun:
    return VerificationRun(
        kind="asan",
        result=EvaluationResult(
            successes_count=1,
            failures_count=1,
            failing_testcases=[
                {"name": "2", "message": "AddressSanitizer: heap-buffer-overflow"}
            ],
        ),
    )


def test_render_verification_uses_the_strategy_advice() -> None:
    run = _failed_asan_run()
    assert render_verification(run).startswith("### Verification 'asan' FAILED\n")
    text = render_verification(run, {"asan": "Do the thing."})
    assert text.startswith("### Verification 'asan' FAILED\nDo the thing.\n\n")
    assert "AddressSanitizer: heap-buffer-overflow" in text


def test_the_prompt_explains_a_failed_asan_verification(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "p"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("", encoding="utf-8")
    (tmp_path / "runner").mkdir()
    evaluation = EvaluationResult(successes_count=2, verifications=[_failed_asan_run()])

    prompt = build_cando2_prompt(tmp_path, evaluation, attempt=2)

    assert "AddressSanitizer found undefined behaviour" in prompt
    assert '`"has_ub": "<the reason below>"`' in prompt
    assert "2: AddressSanitizer: heap-buffer-overflow" in prompt


def test_asan_evaluation_skips_the_vectors_it_could_not_check() -> None:
    run = Cando2RunResult(
        successes=5,
        failures=4,
        incorrect_testcases=[
            Cando2TestCaseFailure(name="slow", outcome="Timeout"),
            Cando2TestCaseFailure(name="late", outcome="NotRun"),
            # Reported before it timed out: a finding, not unchecked.
            Cando2TestCaseFailure(name="2", outcome="Timeout"),
            Cando2TestCaseFailure(name="diff", outcome="VectorComparisonFailed"),
        ],
        sanitizer_findings=[_finding("2")],
    )
    result = asan_evaluation(run, vector_limit_s=120.0)
    assert (result.successes_count, result.failures_count) == (6, 1)
    assert result.skipped_count == 2
    # Only the finding on 2 fails the check; a timeout is no evidence of UB.
    assert result.status == "failed"
    assert result.warnings == [
        (
            "asan_not_checked: 2 vector(s) were not checked under AddressSanitizer "
            "(timed out after 120s or did not run): slow, late"
        )
    ]
    clean = asan_evaluation(
        Cando2RunResult(
            successes=1,
            failures=1,
            incorrect_testcases=[Cando2TestCaseFailure(name="slow", outcome="Timeout")],
        )
    )
    assert clean.passed
    assert clean.warnings == [
        (
            "asan_not_checked: 1 vector(s) were not checked under AddressSanitizer "
            "(timed out or did not run): slow"
        )
    ]


def test_not_checked_warning_is_capped() -> None:
    assert not_checked_warning([], 1.0) is None
    warning = not_checked_warning([str(i) for i in range(13)], 2.0)
    assert warning is not None
    assert warning.startswith("asan_not_checked: 13 vector(s)")
    assert ": 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, and 3 more" in warning


def test_extra_verifications_warn_about_the_unchecked_vectors(
    monkeypatch, caplog
) -> None:
    strategy = Cando2Strategy(sanitize="address", vector_timeout_s=30.0)
    monkeypatch.setattr(
        strategy._runner,
        "run_tests",
        lambda *a, **k: Cando2RunResult(
            successes=1,
            failures=1,
            incorrect_testcases=[Cando2TestCaseFailure(name="slow", outcome="Timeout")],
        ),
    )
    [run] = strategy.extra_verifications(Path("/p"), timeout_s=1.0)
    assert run.result.passed
    assert run.result.skipped_count == 1
    warning = (
        "asan_not_checked: 1 vector(s) were not checked under AddressSanitizer "
        "(timed out after 60s or did not run): slow"
    )
    assert run.result.warnings == [warning]
    assert warning in caplog.text
