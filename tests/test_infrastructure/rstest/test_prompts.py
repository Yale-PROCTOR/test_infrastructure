from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.rstest import prompts
from test_infrastructure.rstest.prompts import build_rstest_prompt


def test_build_rstest_prompt_bin(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        """
[package]
name = "cli_demo"
version = "0.1.0"

[[bin]]
name = "cli_demo"
path = "src/main.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_initial = EvaluationResult()
    prompt = build_rstest_prompt(tmp_path, eval_initial, attempt=1)

    assert "Executable (`bin`)" in prompt
    assert "tests/test_vectors/*.json" in prompt
    assert "Relocatable Oracles (CRITICAL)" in prompt
    assert "is_regex" in prompt
    assert "Build & Linker Configuration" in prompt
    assert "cargo:rustc-cfg" in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" not in prompt
    assert "JSON Escaping Rule (CRITICAL)" in prompt
    assert "Do NOT inspect, read, or execute tools against parent directories" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "Directory-based `setup` scripts" in prompt


def test_build_rstest_prompt_lib_with_compiler_errors(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        """
[package]
name = "lib_demo"
version = "0.1.0"

[lib]
name = "lib_demo"
path = "src/lib.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    eval_error = EvaluationResult(
        compiler_errors=[
            "error[E0425]: cannot find function `bar` in crate `lib_demo`"
        ],
    )
    prompt = build_rstest_prompt(tmp_path, eval_error, attempt=2)

    assert "Library (`lib`)" in prompt
    assert "LibState" in prompt
    assert "error[E0425]" in prompt
    assert "READ-ONLY SOURCE" in prompt
    assert "WRITE SCOPE" in prompt
    assert "AUTONOMY" in prompt
    assert "RELOCATABILITY" in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" not in prompt
    assert "JSON Escaping Rule (CRITICAL)" in prompt
    assert "Do NOT inspect, read, or execute tools against parent directories" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "Directory-based `setup` scripts" in prompt


def test_build_rstest_prompt_low_coverage(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        """
[package]
name = "cov_demo"
version = "0.1.0"

[lib]
name = "cov_demo"
path = "src/lib.rs"
""",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn foo() {}\n", encoding="utf-8")

    eval_pass_low_cov = EvaluationResult(
        successes_count=5,
        coverage_percent=60.0,
        coverage_summary={
            "lines": {"count": 100, "covered": 60, "percent": 60.0},
            "functions": {"count": 10, "covered": 8, "percent": 80.0},
        },
    )
    prompt = build_rstest_prompt(
        tmp_path,
        eval_pass_low_cov,
        attempt=2,
        min_coverage=80.0,
    )

    assert "Target Line Coverage: 80.0%" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "coverage reaches the required target (80.0%)" in prompt
    assert "All existing tests are currently PASSING" in prompt
    assert "Lines:     60/100 (60.0%)" in prompt
    assert "below the required target (80.0%)" in prompt
    assert "author additional test vectors" in prompt


def _lib_project(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "l"\nversion = "0.1.0"\n\n[lib]\nname = "l"\n'
        'path = "src/lib.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")


def test_feedback_is_rendered_from_the_fields_not_from_summary(tmp_path: Path) -> None:
    _lib_project(tmp_path)
    res = EvaluationResult(
        failures_count=1,
        failing_testcases=[{"name": "t1", "message": "assertion failed"}],
    )
    prompt = build_rstest_prompt(tmp_path, res, attempt=2)
    assert "STALE SUMMARY TEXT" not in prompt
    assert prompt.count("assertion failed") == 1


def test_integrity_and_relocation_feedback_come_from_the_fields(
    tmp_path: Path,
) -> None:
    from test_infrastructure.core.models import VerificationRun

    _lib_project(tmp_path)
    clone = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "argv0", "diff": "-/a\n+/b"}]
    )
    res = EvaluationResult(
        successes_count=2,
        warnings=["workspace_integrity: reverted read-only files: src/lib.rs"],
        verifications=[VerificationRun(kind="relocation", result=clone)],
    )
    prompt = build_rstest_prompt(tmp_path, res, attempt=2)
    assert "reverted read-only files: src/lib.rs" in prompt
    assert "Relocation Verification FAILED" in prompt


def _write_project(root: Path, kind: str) -> None:
    section = (
        '[lib]\npath = "src/lib.rs"'
        if kind == "lib"
        else ('[[bin]]\nname = "demo"\npath = "src/main.rs"')
    )
    (root / "Cargo.toml").write_text(
        f'[package]\nname = "demo"\nversion = "0.1.0"\n\n{section}\n',
        encoding="utf-8",
    )
    (root / "src").mkdir()
    entry = "lib.rs" if kind == "lib" else "main.rs"
    (root / "src" / entry).write_text("fn main() {}\n", encoding="utf-8")


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_prompt_embeds_the_test_vector_schema_once(tmp_path: Path, kind: str) -> None:
    _write_project(tmp_path, kind)
    prompt = build_rstest_prompt(tmp_path, EvaluationResult(), attempt=1)
    assert prompt.count("## Test Vector Schema (JSON)") == 1


def test_prompt_fails_loudly_when_the_schema_resource_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_project(tmp_path, "bin")

    def missing(_package: str) -> None:
        raise FileNotFoundError("test_vector_bin.md")

    monkeypatch.setattr(prompts.resources, "files", missing)
    with pytest.raises(FileNotFoundError):
        build_rstest_prompt(tmp_path, EvaluationResult(), attempt=1)


def test_prompt_is_static_until_the_attempt_section(tmp_path: Path) -> None:
    _write_project(tmp_path, "bin")
    first = build_rstest_prompt(tmp_path, EvaluationResult(), attempt=1)
    failing = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "v", "message": "bad"}]
    )
    third = build_rstest_prompt(tmp_path, failing, attempt=3)

    head1, _, tail1 = first.partition("\n## Attempt 1\n")
    head3, _, tail3 = third.partition("\n## Attempt 3\n")
    assert head1 == head3
    assert "Attempt" not in head1
    assert "v: bad" in tail3
    assert tail1 != tail3


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_each_rule_is_stated_once(tmp_path: Path, kind: str) -> None:
    _write_project(tmp_path, kind)
    prompt = build_rstest_prompt(tmp_path, EvaluationResult(), 1, min_coverage=80.0)
    assert prompt.count("completely acceptable to stop") == 1
    assert prompt.count("run_tests.sh --coverage\n```") == 1
    assert prompt.count("Coverage Reporting Prerequisite") == 1
    assert prompt.count("Relocatable Oracles (CRITICAL)") == 1


@pytest.mark.parametrize(("kind", "budget"), [("bin", 8000), ("lib", 8300)])
def test_prompt_stays_within_its_size_budget(
    tmp_path: Path, kind: str, budget: int
) -> None:
    _write_project(tmp_path, kind)
    assert len(build_rstest_prompt(tmp_path, EvaluationResult(), 1)) < budget


def test_no_coverage_target_means_no_coverage_instructions(tmp_path: Path) -> None:
    _write_project(tmp_path, "bin")
    prompt = build_rstest_prompt(tmp_path, EvaluationResult(), 1)
    assert "--coverage" not in prompt
    assert "Coverage Reporting Prerequisite" not in prompt


def test_fresh_first_attempt_has_no_evaluation_block(tmp_path: Path) -> None:
    _write_project(tmp_path, "bin")
    prompt = build_rstest_prompt(tmp_path, EvaluationResult(), attempt=1)
    assert "Total tests" not in prompt
    assert "Please create the test vectors" in prompt


def test_evaluation_block_is_fenced_and_has_no_boilerplate_tail(
    tmp_path: Path,
) -> None:
    _write_project(tmp_path, "bin")
    broken = EvaluationResult(compiler_errors=["error[E0425]: nope"])
    failing = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "v", "message": "bad"}]
    )
    for attempt, evaluation in ((1, broken), (2, failing)):
        prompt = build_rstest_prompt(tmp_path, evaluation, attempt=attempt)
        assert "```text\nTest Results Summary:" in prompt
        assert "Review the test feedback above" not in prompt
        assert "Please create the test vectors" not in prompt
    assert "Iterative Refinement" in prompt


def test_dead_code_directive_accompanies_the_coverage_target(tmp_path: Path) -> None:
    _write_project(tmp_path, "bin")
    marker = "do not need to artificially force coverage into dead code"
    assert marker in build_rstest_prompt(
        tmp_path, EvaluationResult(), 1, min_coverage=80.0
    )
    assert marker not in build_rstest_prompt(tmp_path, EvaluationResult(), 1)


def test_footer_forbids_ad_hoc_test_scripts(tmp_path: Path) -> None:
    _write_project(tmp_path, "bin")
    for cov in (None, 80.0):
        prompt = build_rstest_prompt(tmp_path, EvaluationResult(), 1, min_coverage=cov)
        assert "do not run custom ad-hoc test scripts" in prompt


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_boundaries_pair_prohibitions_with_permissions(
    tmp_path: Path, kind: str
) -> None:
    _write_project(tmp_path, kind)
    prompt = build_rstest_prompt(tmp_path, EvaluationResult(), 1)
    labels = [
        "READ-ONLY SOURCE",
        "FORBIDDEN HARNESS",
        "AUTOMATIC INTEGRITY REVERSION",
        "WRITE SCOPE",
        "ORGANIC TESTING",
        "ISOLATION & SANDBOX",
        "RELOCATABILITY",
        "AUTONOMY",
    ]
    positions = [prompt.index(f"**{label}") for label in labels]
    assert positions == sorted(positions)


def test_prompt_ends_with_the_task_after_feedback(tmp_path: Path) -> None:
    _write_project(tmp_path, "bin")
    failing = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "v", "message": "bad"}]
    )
    prompt = build_rstest_prompt(tmp_path, failing, attempt=2)
    assert prompt.rstrip().endswith("until all tests pass.")
    assert prompt.index("v: bad") < prompt.index("then re-run")


def test_footer_denies_calling_llvm_cov_only_with_a_coverage_target(
    tmp_path: Path,
) -> None:
    _write_project(tmp_path, "bin")
    marker = "do not invoke `llvm-cov`"
    assert marker in build_rstest_prompt(
        tmp_path, EvaluationResult(), 1, min_coverage=80
    )
    assert marker not in build_rstest_prompt(tmp_path, EvaluationResult(), 1)


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_isolation_does_not_claim_a_sandbox_that_is_not_enforced(
    tmp_path: Path, kind: str
) -> None:
    _write_project(tmp_path, kind)
    prompt = build_rstest_prompt(tmp_path, EvaluationResult(), 1)
    assert "blocked by sandbox" not in prompt
    assert "`find /`" in prompt
