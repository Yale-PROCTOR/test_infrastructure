from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.cando2.models import (
    Cando2RunResult,
    Cando2TestCaseFailure,
    Cando2VectorFinding,
)
from test_infrastructure.cando2.prompts import build_cando2_prompt
from test_infrastructure.cando2.runner import Cando2Runner
from test_infrastructure.cando2.strategy import Cando2Strategy
from test_infrastructure.cando2.ub import (
    DEFAULT_UB_CHECK_TOOLCHAIN,
    asan_options,
    crash_reason,
    is_draft,
    is_unmarked_draft,
    mark_has_ub,
    not_checked_warning,
    parse_asan_report,
    parse_ub_check,
    read_asan_reports,
    ub_check_toolchain,
    ub_evaluation,
)
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    VerificationRun,
)
from test_infrastructure.core.render import render_verification

_ABORT_STDERR = {"stdout": "", "stderr": "free(): invalid pointer\n"}


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        # glibc's abort after heap corruption, core dumped.
        (
            {"result": "UnknownFailure", "wait_status": 134, "output": _ABORT_STDERR},
            "crashed with SIGABRT: free(): invalid pointer",
        ),
        (
            {"result": "UnknownFailure", "wait_status": 6, "output": _ABORT_STDERR},
            "crashed with SIGABRT: free(): invalid pointer",
        ),
        (
            {"result": "SegmentationFault", "output": {"stdout": "", "stderr": ""}},
            "crashed with SIGSEGV",
        ),
        ({"result": "UnknownFailure", "wait_status": 7}, "crashed with SIGBUS"),
        # SIGKILL is how timeouts and the OOM killer stop a vector.
        ({"result": "UnknownFailure", "wait_status": 9}, None),
        # exit(1): a non-zero exit code is defined behaviour.
        ({"result": "UnknownFailure", "wait_status": 256}, None),
        ({"result": "UnknownFailure"}, None),
        ({"result": "Panic", "output": _ABORT_STDERR}, None),
        ({"result": "Timeout"}, None),
        ({"result": "VectorComparisonFailed", "diff": "x"}, None),
        ({"result": "Pass"}, None),
    ],
)
def test_crash_reason(result: dict[str, Any], expected: str | None) -> None:
    assert crash_reason(result) == expected


def test_crash_reason_keeps_only_the_first_stderr_line_shortened() -> None:
    stderr = "\n  " + "x" * 500 + "\nsecond line\n"
    reason = crash_reason(
        {"result": "SegmentationFault", "output": {"stdout": "", "stderr": stderr}}
    )
    assert reason is not None
    assert reason.startswith("crashed with SIGSEGV: xxx")
    assert reason.endswith("...")
    assert "second line" not in reason
    assert len(reason) < 200


@pytest.mark.parametrize(
    ("vector", "expected"),
    [
        ({"_auto_complete": True, "lib_state_in": {"a": 1}, "lib_state_out": {}}, True),
        ({"auto_complete": True, "argv": ["-v"], "rc": 0}, True),
        ({"_auto_complete": False, "lib_state_in": {"a": 1}}, False),
        ({"lib_state_in": {"a": 1}}, True),
        ({"lib_state_in": {"a": 1}, "lib_state_out": {"a": 2}}, False),
        ({"argv": ["-v"]}, True),
        ({"argv": ["-v"], "rc": 1}, False),
        ({"stdin": "x", "stdout": {"pattern": ""}}, False),
        ({"argv": []}, False),
        ({}, False),
    ],
)
def test_is_draft_mirrors_should_complete(
    vector: dict[str, Any], expected: bool
) -> None:
    assert is_draft(vector) is expected


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_mark_has_ub_marks_a_draft_and_keeps_the_rest(tmp_path: Path) -> None:
    draft = {
        "_auto_complete": True,
        "lib_state_in": {"values": [], "capacity": 8},
        "stdout": {"pattern": ".*", "is_regex": True},
    }
    path = _write(tmp_path / "2.json", draft)

    assert mark_has_ub(path, "crashed with SIGABRT: free(): invalid pointer") is True

    assert _read(path) == {
        **draft,
        "has_ub": "testinfra: crashed with SIGABRT: free(): invalid pointer",
    }
    # Marking again changes nothing.
    before = path.read_text(encoding="utf-8")
    assert mark_has_ub(path, "crashed with SIGSEGV") is False
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    "vector",
    [
        # Its expected outputs did not come from the candidate: a crash is a failure.
        {"lib_state_in": {"a": 1}, "lib_state_out": {"a": 2}},
        {"argv": ["x"], "rc": 0, "stdout": {"pattern": "ok"}},
        # Someone else's marker is never replaced.
        {"lib_state_in": {"a": 1}, "has_ub": "reads freed memory"},
    ],
)
def test_mark_has_ub_leaves_other_vectors_alone(
    tmp_path: Path, vector: dict[str, Any]
) -> None:
    path = _write(tmp_path / "v.json", vector)
    assert mark_has_ub(path, "crashed with SIGSEGV") is False
    assert _read(path) == vector


def test_mark_has_ub_ignores_an_unreadable_vector(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    assert mark_has_ub(path, "crashed with SIGSEGV") is False
    assert mark_has_ub(tmp_path / "missing.json", "crashed with SIGSEGV") is False


def test_completion_marks_the_crashed_drafts(tmp_path: Path, monkeypatch) -> None:
    vec_dir = tmp_path / "test_vectors"
    draft = _write(vec_dir / "draft.json", {"lib_state_in": {"a": -1}})
    sealed = _write(
        vec_dir / "sealed.json", {"lib_state_in": {"a": -2}, "lib_state_out": {}}
    )
    strategy = Cando2Strategy()
    result = Cando2RunResult(
        successes=1,
        failures=2,
        crashed=[
            Cando2VectorFinding(
                name=p.stem, test_vector_path=p, reason="crashed with SIGABRT"
            )
            for p in (draft, sealed)
        ],
    )
    monkeypatch.setattr(strategy._runner, "run_tests", lambda *a, **k: result)

    strategy.complete_test_vectors(tmp_path, timeout_s=30.0)

    assert _read(draft)["has_ub"] == "testinfra: crashed with SIGABRT"
    assert "has_ub" not in _read(sealed)


def test_is_unmarked_draft(tmp_path: Path) -> None:
    assert is_unmarked_draft(_write(tmp_path / "d.json", {"argv": ["x"]})) is True
    marked = _write(tmp_path / "m.json", {"argv": ["x"], "has_ub": "known"})
    assert is_unmarked_draft(marked) is False
    sealed = _write(tmp_path / "s.json", {"argv": ["x"], "rc": 0})
    assert is_unmarked_draft(sealed) is False
    assert is_unmarked_draft(tmp_path / "missing.json") is False


def _asan_finding(path: Path) -> Cando2VectorFinding:
    return Cando2VectorFinding(
        name=path.stem,
        test_vector_path=path,
        reason="AddressSanitizer: heap-buffer-overflow (WRITE of size 1) in touch",
    )


def test_checked_completion_marks_drafts_with_ub_before_completing(
    tmp_path: Path, monkeypatch
) -> None:
    draft = _write(tmp_path / "test_vectors" / "draft.json", {"argv": ["boom"]})
    runner = Cando2Runner()
    calls: list[dict[str, Any]] = []

    def run_tests(project_dir: Path, **kwargs: Any) -> Cando2RunResult:
        calls.append(kwargs)
        if kwargs.get("check_ub"):
            return Cando2RunResult(successes=1, ub_findings=[_asan_finding(draft)])
        # The completion run comes after the marking.
        assert "has_ub" in _read(draft)
        return Cando2RunResult(skipped=1)

    monkeypatch.setattr(runner, "run_tests", run_tests)

    runner.complete_vectors(tmp_path, timeout_s=30.0, check_ub=True)

    assert [c.get("check_ub", False) for c in calls] == [True, False]
    assert calls[0]["only_unmarked_drafts"] is True
    assert "complete_vectors" not in calls[0]
    assert calls[1]["complete_vectors"] is True
    assert _read(draft)["has_ub"] == (
        "testinfra: AddressSanitizer: heap-buffer-overflow (WRITE of size 1) in touch"
    )


def test_checked_completion_goes_on_without_the_check(
    tmp_path: Path, monkeypatch
) -> None:
    draft = _write(tmp_path / "test_vectors" / "draft.json", {"argv": ["x"]})
    runner = Cando2Runner()
    calls: list[dict[str, Any]] = []

    def run_tests(project_dir: Path, **kwargs: Any) -> Cando2RunResult:
        calls.append(kwargs)
        if kwargs.get("check_ub"):
            return Cando2RunResult(execution_error="no nightly")
        return Cando2RunResult(successes=1)

    monkeypatch.setattr(runner, "run_tests", run_tests)

    assert runner.complete_vectors(tmp_path, timeout_s=30.0, check_ub=True).ok
    assert len(calls) == 2
    assert "has_ub" not in _read(draft)


def test_checked_completion_skips_the_check_for_an_override(
    tmp_path: Path, monkeypatch
) -> None:
    runner = Cando2Runner()
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        runner,
        "run_tests",
        lambda project_dir, **kwargs: calls.append(kwargs) or Cando2RunResult(),
    )
    runner.complete_vectors(
        tmp_path, timeout_s=30.0, check_ub=True, bin_override=tmp_path / "driver"
    )
    assert [c.get("check_ub", False) for c in calls] == [False]


def test_only_unmarked_drafts_builds_nothing_without_drafts(
    tmp_path: Path, monkeypatch
) -> None:
    _write(tmp_path / "test_vectors" / "sealed.json", {"argv": ["x"], "rc": 0})
    _write(tmp_path / "test_vectors" / "marked.json", {"argv": ["y"], "has_ub": "z"})
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "p"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    runner = Cando2Runner()

    def no_build(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("nothing to build")

    monkeypatch.setattr(runner, "toolchain_available", no_build)
    monkeypatch.setattr(runner, "build_project", no_build)

    res = runner.run_tests(
        tmp_path, timeout_s=30.0, check_ub=True, only_unmarked_drafts=True
    )
    assert (res.tests, res.execution_error, res.ub_findings) == (0, "", [])


def test_the_strategy_checks_ub_in_completion_when_asked(
    tmp_path: Path, monkeypatch
) -> None:
    for check_ub in (True, False):
        strategy = Cando2Strategy(check_ub=check_ub)
        seen: list[bool] = []

        def complete_vectors(*a: Any, seen: list[bool] = seen, **k: Any) -> Any:
            seen.append(k["check_ub"])
            return Cando2RunResult()

        monkeypatch.setattr(strategy._runner, "complete_vectors", complete_vectors)
        strategy.complete_test_vectors(tmp_path, timeout_s=30.0)
        assert seen == [check_ub]


@pytest.mark.parametrize("kind", ["lib", "bin"])
def test_the_prompt_explains_skipped_has_ub_vectors(tmp_path: Path, kind: str) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "p"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    main = "lib.rs" if kind == "lib" else "main.rs"
    (tmp_path / "src" / main).write_text("", encoding="utf-8")
    if kind == "lib":
        (tmp_path / "runner").mkdir()

    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), attempt=1)

    section = "Library Testing" if kind == "lib" else "Binary Testing"
    assert section in prompt
    assert "**Skipped vectors (`has_ub`)**" in prompt
    assert '"has_ub": "testinfra: <reason>"' in prompt
    assert "Keep the vector unchanged, with its marker" in prompt
    assert "it does not stop the tests from passing" in prompt
    assert "Do not spend time investigating" in prompt
    assert "A marker you add yourself starts with `agent: `." in prompt
    assert "avoid such inputs" not in prompt
    # Only a library has a runner of the agent's own that can cause the fault.
    runner_rule = "if you already know your runner is at fault"
    assert (runner_rule in prompt) == (kind == "lib")
    assert ("delete the vector's `has_ub` line" in prompt) == (kind == "lib")


PROJECT = Path("/work/proj")

# Trimmed from a real report on B03_organic/cc_dequeue_lib.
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
        ({}, DEFAULT_UB_CHECK_TOOLCHAIN),
        ({"rust-toolchain": "nightly-2025-06-23\n"}, "nightly-2025-06-23"),
        (
            {"rust-toolchain.toml": '[toolchain]\nchannel = "nightly-2024-03-05"\n'},
            "nightly-2024-03-05",
        ),
        ({"rust-toolchain": "1.94.1\n"}, DEFAULT_UB_CHECK_TOOLCHAIN),
        (
            {"rust-toolchain.toml": '[toolchain]\nchannel = "stable"\n'},
            "nightly-2025-11-11",
        ),
    ],
)
def test_ub_check_toolchain(
    tmp_path: Path, files: dict[str, str], expected: str
) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert ub_check_toolchain(tmp_path) == expected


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


# Trimmed from real runs with `RUST_BACKTRACE=1` (planted violations in B03 copies).
UB_CHECK_BIN = """
thread 'main' panicked at /home/u/.rustup/toolchains/nightly/lib/rustlib/src/rust/library/core/src/ptr/mod.rs:522:5:
unsafe precondition(s) violated: ptr::copy_nonoverlapping requires that both pointer arguments are aligned and non-null and the specified memory ranges do not overlap

This indicates a bug in the program. This Undefined Behavior check is optional, and cannot be relied on for safety.
stack backtrace:
   0: __rustc::rust_begin_unwind
             at /rustc/be19eda0/library/std/src/panicking.rs:697:5
   1: core::panicking::panic_nounwind_fmt::runtime
             at /rustc/be19eda0/library/core/src/panicking.rs:117:22
   3: precondition_check
             at /home/u/.rustup/toolchains/nightly/lib/rustlib/src/rust/library/core/src/ub_checks.rs:72:21
   4: copy_nonoverlapping<u8>
             at /home/u/.rustup/toolchains/nightly/lib/rustlib/src/rust/library/core/src/ub_checks.rs:77:17
   5: main_0
             at ./src/main.rs:3:95
   6: main
             at ./src/main.rs:13:30
note: Some details are omitted, run with `RUST_BACKTRACE=full` for a verbose backtrace.
thread caused non-unwinding panic. aborting.
"""  # noqa: E501

UB_CHECK_LIB = """
thread '<unnamed>' panicked at /home/u/.rustup/toolchains/nightly/lib/rustlib/src/rust/library/core/src/ptr/mod.rs:522:5:
unsafe precondition(s) violated: ptr::copy_nonoverlapping requires that both pointer arguments are aligned and non-null and the specified memory ranges do not overlap

This indicates a bug in the program. This Undefined Behavior check is optional, and cannot be relied on for safety.
stack backtrace:
   0: __rustc::rust_begin_unwind
             at /rustc/be19eda0/library/std/src/panicking.rs:697:5
   2: core::panicking::panic_nounwind_fmt
             at /rustc/be19eda0/library/core/src/intrinsics/mod.rs:2340:9
   3: cc_deque_filter
   4: <runner_hash_31a77ae2::State as cando2::state::RunnableState<runner_hash_31a77ae2::ExpectedState>>::run
   5: core::ops::function::FnOnce::call_once
thread caused non-unwinding panic. aborting.
"""  # noqa: E501

OVERFLOW_LIB = f"""
thread '<unnamed>' panicked at src/cc_deque.rs:92:109:
attempt to add with overflow
stack backtrace:
   0: __rustc::rust_begin_unwind
             at /rustc/be19eda0/library/std/src/panicking.rs:697:5
   2: core::panicking::panic_const::panic_const_add_overflow
             at /rustc/be19eda0/library/core/src/panicking.rs:175:17
   3: cc_deque_new
             at ./src/cc_deque.rs:92:109
   4: cc_deque_filter
             at ./src/cc_deque.rs:625:5

thread '<unnamed>' panicked at library/core/src/panicking.rs:225:5:
panic in a function that cannot unwind
stack backtrace:
   0:     0x7f062c3488b2 - std::backtrace_rs::backtrace::libunwind::trace::ha664f45713bcf186
                               at /rustc/be19eda0/library/std/src/../../backtrace/src/backtrace/libunwind.rs:117:9
  19:     0x7f062c32104a - cc_deque_new
                               at {PROJECT}/src/cc_deque.rs:90:1
"""  # noqa: E501


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (
            UB_CHECK_BIN,
            (
                "UB check: ptr::copy_nonoverlapping precondition violated in main_0 "
                "(src/main.rs:3)"
            ),
        ),
        # The `cdylib`'s frame has no line tables: the function alone.
        (
            UB_CHECK_LIB,
            (
                "UB check: ptr::copy_nonoverlapping precondition violated in "
                "cc_deque_filter"
            ),
        ),
        # The first panic is the finding; the abort that follows it is not.
        (
            OVERFLOW_LIB,
            (
                "integer overflow: attempt to add with overflow in cc_deque_new "
                "(src/cc_deque.rs:92)"
            ),
        ),
        # Without a backtrace: an overflow still has its own location.
        (
            OVERFLOW_LIB.split("stack backtrace:")[0],
            "integer overflow: attempt to add with overflow (src/cc_deque.rs:92)",
        ),
        (
            UB_CHECK_BIN.split("stack backtrace:")[0],
            "UB check: ptr::copy_nonoverlapping precondition violated",
        ),
    ],
)
def test_parse_ub_check(stderr: str, expected: str) -> None:
    assert parse_ub_check(stderr, PROJECT) == expected


def test_parse_ub_check_reads_a_full_backtrace() -> None:
    stderr = (
        "thread 'main' panicked at src/m.rs:4:1:\n"
        "attempt to shift left with overflow\n"
        "stack backtrace:\n"
        "   0:     0x7f - core::panicking::panic_fmt::h0123456789abcdef\n"
        "                    at /rustc/x/library/core/src/panicking.rs:75:14\n"
        "   1:     0x7f - driver::m::shl::h0123456789abcdef\n"
        f"                    at {PROJECT}/src/m.rs:4:1\n"
    )
    assert parse_ub_check(stderr, PROJECT) == (
        "integer overflow: attempt to shift left with overflow in driver::m::shl "
        "(src/m.rs:4)"
    )


@pytest.mark.parametrize(
    "stderr",
    [
        "",
        # An ordinary panic is the candidate's own, defined behaviour.
        (
            "thread 'main' panicked at src/main.rs:9:5:\n"
            "called `Option::unwrap()` on a `None` value\n"
        ),
        # The words alone, printed by the candidate, are not a failed check.
        "attempt to add with overflow\nunsafe precondition(s) violated: x\n",
    ],
)
def test_parse_ub_check_ignores_other_output(stderr: str) -> None:
    assert parse_ub_check(stderr, PROJECT) is None


def test_ub_evaluation_fails_only_the_vectors_with_findings() -> None:
    # The sanitized run counts vector 2 as failed (ASan stopped it) and vector 5 as
    # failed for an output mismatch; only vector 2 fails the verification.
    run = Cando2RunResult(
        successes=7, failures=2, skipped=1, ub_findings=[_finding("2")]
    )
    result = ub_evaluation(run)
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
    assert ub_evaluation(Cando2RunResult(successes=3)).status == "ok"


def test_ub_evaluation_names_the_check_that_found_it() -> None:
    reasons = [
        "AddressSanitizer: heap-buffer-overflow in f",
        "UB check: ptr::copy_nonoverlapping precondition violated in g",
        "integer overflow: attempt to add with overflow in h (src/lib.rs:3)",
    ]
    run = Cando2RunResult(
        failures=3,
        ub_findings=[
            Cando2VectorFinding(
                name=str(i), test_vector_path=Path(f"/v/{i}.json"), reason=r
            )
            for i, r in enumerate(reasons)
        ],
    )
    outcomes = [tc["outcome"] for tc in ub_evaluation(run).failing_testcases]
    assert outcomes == ["AddressSanitizer", "UB check", "UB check"]


def test_extra_verifications_are_off_by_default(monkeypatch) -> None:
    strategy = Cando2Strategy()

    def no_run(*args, **kwargs):
        raise AssertionError("the vectors must not run")

    monkeypatch.setattr(strategy._runner, "run_tests", no_run)
    assert strategy.extra_verifications(Path("/p"), timeout_s=1.0) == []


def test_extra_verifications_check_the_vectors_for_ub(monkeypatch) -> None:
    strategy = Cando2Strategy(check_ub=True, vector_timeout_s=7.0)
    calls: list[dict[str, object]] = []

    def run_tests(project_dir, **kwargs):
        calls.append(kwargs)
        return Cando2RunResult(successes=1, failures=1, ub_findings=[_finding("2")])

    monkeypatch.setattr(strategy._runner, "run_tests", run_tests)

    [run] = strategy.extra_verifications(Path("/p"), timeout_s=30.0)

    assert calls == [{"timeout_s": 30.0, "vector_timeout_s": 7.0, "check_ub": True}]
    assert run.kind == "ub"
    assert run.result.failures_count == 1


def test_extra_verifications_skip_when_the_check_cannot_run(
    monkeypatch, caplog
) -> None:
    strategy = Cando2Strategy(check_ub=True)
    monkeypatch.setattr(
        strategy._runner,
        "run_tests",
        lambda *a, **k: Cando2RunResult(execution_error="needs nightly-x"),
    )
    assert strategy.extra_verifications(Path("/p"), timeout_s=1.0) == []
    assert "Skipped the UB check: needs nightly-x" in caplog.text


def test_check_ub_is_cando2_only() -> None:
    assert TestGenConfig(check_ub=True).get_strategy_kwargs()["check_ub"] is True
    assert "check_ub" not in TestGenConfig().get_strategy_kwargs()
    with pytest.raises(ValueError, match="only supported by the cando2 strategy"):
        TestGenConfig(strategy="rstest", check_ub=True)


def _failed_ub_run() -> VerificationRun:
    return VerificationRun(
        kind="ub",
        result=EvaluationResult(
            successes_count=1,
            failures_count=1,
            failing_testcases=[
                {"name": "2", "message": "AddressSanitizer: heap-buffer-overflow"}
            ],
        ),
    )


def test_render_verification_uses_the_strategy_advice() -> None:
    run = _failed_ub_run()
    assert render_verification(run).startswith("### Verification 'ub' FAILED\n")
    text = render_verification(run, {"ub": "Do the thing."})
    assert text.startswith("### Verification 'ub' FAILED\nDo the thing.\n\n")
    assert "AddressSanitizer: heap-buffer-overflow" in text


@pytest.mark.parametrize("kind", ["lib", "bin"])
def test_the_prompt_explains_a_failed_ub_verification(
    tmp_path: Path, kind: str
) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "p"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    main = "lib.rs" if kind == "lib" else "main.rs"
    (tmp_path / "src" / main).write_text("", encoding="utf-8")
    if kind == "lib":
        (tmp_path / "runner").mkdir()
    evaluation = EvaluationResult(successes_count=2, verifications=[_failed_ub_run()])

    prompt = build_cando2_prompt(tmp_path, evaluation, attempt=2)

    assert "The UB check found undefined behaviour" in prompt
    assert '`"has_ub": "agent: <the reason below>"`' in prompt
    assert "leave the vector otherwise unchanged" in prompt
    assert "or change its inputs" not in prompt
    assert "does not stop the tests from passing" in prompt
    assert "Do not investigate" in prompt or "do not investigate" in prompt
    # A binary has no runner of the agent's own to blame.
    assert ("fix `runner/src/main.rs`" in prompt) == (kind == "lib")
    assert "2: AddressSanitizer: heap-buffer-overflow" in prompt


def test_ub_evaluation_skips_the_vectors_it_could_not_check() -> None:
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
        ub_findings=[_finding("2")],
    )
    result = ub_evaluation(run, vector_limit_s=120.0)
    assert (result.successes_count, result.failures_count) == (6, 1)
    assert result.skipped_count == 2
    # Only the finding on 2 fails the check; a timeout is no evidence of UB.
    assert result.status == "failed"
    assert result.warnings == [
        (
            "ub_not_checked: 2 vector(s) were not checked for UB "
            "(timed out after 120s or did not run): slow, late"
        )
    ]
    clean = ub_evaluation(
        Cando2RunResult(
            successes=1,
            failures=1,
            incorrect_testcases=[Cando2TestCaseFailure(name="slow", outcome="Timeout")],
        )
    )
    assert clean.passed
    assert clean.warnings == [
        (
            "ub_not_checked: 1 vector(s) were not checked for UB "
            "(timed out or did not run): slow"
        )
    ]


def test_not_checked_warning_is_capped() -> None:
    assert not_checked_warning([], 1.0) is None
    warning = not_checked_warning([str(i) for i in range(13)], 2.0)
    assert warning is not None
    assert warning.startswith("ub_not_checked: 13 vector(s)")
    assert ": 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, and 3 more" in warning


def test_extra_verifications_warn_about_the_unchecked_vectors(
    monkeypatch, caplog
) -> None:
    strategy = Cando2Strategy(check_ub=True, vector_timeout_s=30.0)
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
        "ub_not_checked: 1 vector(s) were not checked for UB "
        "(timed out after 60s or did not run): slow"
    )
    assert run.result.warnings == [warning]
    assert warning in caplog.text
