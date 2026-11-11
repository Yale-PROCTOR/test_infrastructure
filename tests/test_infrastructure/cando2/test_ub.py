from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_infrastructure.cando2.models import Cando2RunResult, Cando2VectorFinding
from test_infrastructure.cando2.prompts import build_cando2_prompt
from test_infrastructure.cando2.runner import Cando2Runner
from test_infrastructure.cando2.strategy import Cando2Strategy
from test_infrastructure.cando2.ub import (
    crash_reason,
    is_draft,
    is_unmarked_draft,
    mark_has_ub,
)
from test_infrastructure.core.models import EvaluationResult

_ABORT_STDERR = {"stdout": "", "stderr": "free(): invalid pointer\n"}


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        # glibc's abort after heap corruption, core dumped (issue #14).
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


def test_sanitized_completion_marks_drafts_asan_reports_on_before_completing(
    tmp_path: Path, monkeypatch
) -> None:
    draft = _write(tmp_path / "test_vectors" / "draft.json", {"argv": ["boom"]})
    runner = Cando2Runner()
    calls: list[dict[str, Any]] = []

    def run_tests(project_dir: Path, **kwargs: Any) -> Cando2RunResult:
        calls.append(kwargs)
        if kwargs.get("sanitize"):
            return Cando2RunResult(
                successes=1, sanitizer_findings=[_asan_finding(draft)]
            )
        # The completion run comes after the marking.
        assert "has_ub" in _read(draft)
        return Cando2RunResult(skipped=1)

    monkeypatch.setattr(runner, "run_tests", run_tests)

    runner.complete_vectors(tmp_path, timeout_s=30.0, sanitize=True)

    assert [c.get("sanitize", False) for c in calls] == [True, False]
    assert calls[0]["only_unmarked_drafts"] is True
    assert "complete_vectors" not in calls[0]
    assert calls[1]["complete_vectors"] is True
    assert _read(draft)["has_ub"] == (
        "testinfra: AddressSanitizer: heap-buffer-overflow (WRITE of size 1) in touch"
    )


def test_sanitized_completion_goes_on_without_asan(tmp_path: Path, monkeypatch) -> None:
    draft = _write(tmp_path / "test_vectors" / "draft.json", {"argv": ["x"]})
    runner = Cando2Runner()
    calls: list[dict[str, Any]] = []

    def run_tests(project_dir: Path, **kwargs: Any) -> Cando2RunResult:
        calls.append(kwargs)
        if kwargs.get("sanitize"):
            return Cando2RunResult(execution_error="no nightly")
        return Cando2RunResult(successes=1)

    monkeypatch.setattr(runner, "run_tests", run_tests)

    assert runner.complete_vectors(tmp_path, timeout_s=30.0, sanitize=True).ok
    assert len(calls) == 2
    assert "has_ub" not in _read(draft)


def test_sanitized_completion_skips_asan_for_an_override(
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
        tmp_path, timeout_s=30.0, sanitize=True, bin_override=tmp_path / "driver"
    )
    assert [c.get("sanitize", False) for c in calls] == [False]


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
        tmp_path, timeout_s=30.0, sanitize=True, only_unmarked_drafts=True
    )
    assert (res.tests, res.execution_error, res.sanitizer_findings) == (0, "", [])


def test_the_strategy_completes_under_asan_when_asked(
    tmp_path: Path, monkeypatch
) -> None:
    for sanitize_completion in (True, False):
        strategy = Cando2Strategy(sanitize_completion=sanitize_completion)
        seen: list[bool] = []

        def complete_vectors(*a: Any, seen: list[bool] = seen, **k: Any) -> Any:
            seen.append(k["sanitize"])
            return Cando2RunResult()

        monkeypatch.setattr(strategy._runner, "complete_vectors", complete_vectors)
        strategy.complete_test_vectors(tmp_path, timeout_s=30.0)
        assert seen == [sanitize_completion]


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
