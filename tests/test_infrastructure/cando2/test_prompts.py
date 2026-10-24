from __future__ import annotations

from pathlib import Path

import pytest

from test_infrastructure.cando2.prompts import (
    build_cando2_prompt,
)
from test_infrastructure.core.models import EvaluationResult


def test_build_cando2_prompt_lib(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_lib"\nversion = "0.1.0"\n\n[lib]\nname = "my_lib"\n',
        encoding="utf-8",
    )
    (tmp_path / "runner").mkdir()
    (tmp_path / "runner" / "Cargo.toml").write_text(
        '[package]\nname = "r"\n', encoding="utf-8"
    )

    eval_res = EvaluationResult(
        successes_count=1,
        failures_count=1,
        failing_testcases=[
            {
                "name": "vec_1",
                "message": "VectorComparisonFailed",
                "diff": "- 10\n+ 20",
            }
        ],
    )

    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1, min_coverage=80.0)
    assert "# Task: Author and Validate Rust Tests via cando2\n" in prompt
    assert "Project Kind: `lib`" in prompt
    assert "runner/src/main.rs" in prompt
    assert "Failures:    1" in prompt
    assert "- vec_1: VectorComparisonFailed" in prompt
    assert "- 10" in prompt
    assert "Target Line Coverage: 80.0%" in prompt
    assert ".scripts/run_tests.sh --coverage" in prompt
    assert "coverage reaches the required target (80.0%)" in prompt
    assert "./runner/README.md" in prompt
    assert 'library: "<crate_name_from_cargo_toml>"' in prompt
    assert "lib_fn!" in prompt
    assert "Do NOT write monolithic unit tests" in prompt
    assert "Quality Gate" in prompt
    assert "Automatic Output Completion" in prompt
    assert (
        "Recommended Workflow: Draft Vectors with Automatic Output Completion" in prompt
    )
    assert "Relocatable Oracles" in prompt
    assert "Build & Linker Configuration" in prompt
    assert "cargo:rustc-cfg" in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt


def test_build_cando2_prompt_bin(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n\n'
        '[[bin]]\nname = "my_bin"\npath = "src/main.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(
        failures_count=0,
        errors_count=1,
        compiler_errors=["error[E0425]: cannot find value `x`"],
    )

    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=2)
    assert "Project Kind: `bin`" in prompt
    assert "Binary Testing with cando2" in prompt
    assert "Automatic Output Completion" in prompt
    assert (
        "Recommended Workflow: Draft & Automatic Output Completion (Preferred)"
        in prompt
    )
    assert "error[E0425]: cannot find value `x`" in prompt
    assert ".scripts/run_tests.sh\n" in prompt
    assert "--coverage" not in prompt
    assert '`"pattern"` defaults to an **exact string match**' in prompt
    assert '"is_regex": true' in prompt
    assert "Relocatable Oracles (CRITICAL)" in prompt
    assert "Relocation Verification" in prompt
    assert 'RUSTFLAGS="-A warnings" cargo run -- <args>' in prompt
    assert "Bulk Vector Generation via Scripting" in prompt
    assert "Coverage Reporting Prerequisite" not in prompt
    assert "FORBIDDEN HARNESS & CONFIGURATION FILES" in prompt
    assert "AUTOMATIC INTEGRITY REVERSION & GUARDRAILS" in prompt
    assert "ORGANIC TESTING & STOPPING CRITERIA" in prompt
    assert "Directory-based `setup` scripts" in prompt
    assert "JSON Escaping Rule (CRITICAL)" in prompt
    assert "Do NOT inspect, read, or execute tools against parent directories" in prompt


def test_binary_prompt_includes_project_classification_rubric(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(
        successes_count=1,
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    assert "Project Classification & Testing Guardrails" in prompt
    assert "Stream / Data Transformation" in prompt
    assert "Stateful CLI & Filesystem Tools" in prompt
    assert "Code Generators, Compilers, Assemblers & Transpilers" in prompt


def test_binary_prompt_warns_against_raw_code_auto_complete(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(
        successes_count=1,
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    assert "DO NOT" in prompt
    assert (
        "intermediate artifact" in prompt
        or "intermediate code" in prompt
        or "intermediate representation" in prompt
    )
    assert "_auto_complete" in prompt


def test_binary_prompt_references_testing_patterns_guide(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(
        successes_count=1,
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    assert ".scripts/TESTING_PATTERNS.md" in prompt


def test_binary_prompt_has_no_benchmark_specific_names(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.rs").write_text("fn main() {}\n", encoding="utf-8")

    eval_res = EvaluationResult(
        successes_count=1,
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=1)

    for prohibited in ["chibicc", "b03", "public-tests", "sphincs", "libgit2"]:
        assert prohibited not in prompt.lower()


def _bin_project(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_bin"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")


def _project(tmp_path: Path, kind: str) -> None:
    if kind == "bin":
        _bin_project(tmp_path)
        return
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "my_lib"\nversion = "0.1.0"\n\n[lib]\npath = "src/lib.rs"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")


def test_feedback_is_rendered_from_the_fields_not_from_summary(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    eval_res = EvaluationResult(
        failures_count=1,
        failing_testcases=[{"name": "vec_9", "message": "wrong stdout"}],
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=2)
    assert "STALE SUMMARY TEXT" not in prompt
    assert prompt.count("wrong stdout") == 1


def test_feedback_lists_a_bounded_number_of_failures(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    eval_res = EvaluationResult(
        failures_count=30,
        failing_testcases=[{"name": f"v{i}", "message": "bad"} for i in range(30)],
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=2)
    assert "- v7: bad" in prompt
    assert "- v8: bad" not in prompt
    assert "22 more" in prompt


def test_quality_gate_guidance_follows_the_warning(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    warned = EvaluationResult(
        successes_count=1,
        warnings=["test_vector_quality_gate: all test vectors are placeholders"],
    )
    clean = EvaluationResult(successes_count=1)
    marker = "Convergence requires at least one parameterized test vector"
    assert marker in build_cando2_prompt(tmp_path, warned, attempt=2)
    assert marker not in build_cando2_prompt(tmp_path, clean, attempt=2)


def test_integrity_and_relocation_feedback_come_from_the_fields(
    tmp_path: Path,
) -> None:
    from test_infrastructure.core.models import VerificationRun

    _bin_project(tmp_path)
    clone = EvaluationResult(
        failures_count=1,
        failing_testcases=[{"name": "argv0", "diff": "-/old\n+/new"}],
    )
    eval_res = EvaluationResult(
        successes_count=2,
        warnings=["workspace_integrity: reverted read-only files: src/lib.rs"],
        verifications=[VerificationRun(kind="relocation", result=clone)],
    )
    prompt = build_cando2_prompt(tmp_path, eval_res, attempt=2)
    assert "reverted read-only files: src/lib.rs" in prompt
    assert "Relocation Verification FAILED" in prompt
    assert "argv0" in prompt


def test_prompt_is_static_until_the_attempt_section(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    first = build_cando2_prompt(tmp_path, EvaluationResult(), attempt=1)
    failing = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "v", "message": "bad"}]
    )
    third = build_cando2_prompt(tmp_path, failing, attempt=3)

    head1, _, tail1 = first.partition("\n## Attempt 1\n")
    head3, _, tail3 = third.partition("\n## Attempt 3\n")
    assert head1 == head3
    assert "Attempt" not in head1
    assert "- v: bad" in tail3
    assert tail1 != tail3


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_each_rule_is_stated_once(tmp_path: Path, kind: str) -> None:
    _project(tmp_path, kind)
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1, min_coverage=80.0)
    assert prompt.count("completely acceptable to stop") == 1
    assert prompt.count("## Objective") == 0
    assert prompt.count("run_tests.sh --coverage\n```") == 1
    assert prompt.count("Coverage Reporting Prerequisite") == 1


@pytest.mark.parametrize(("kind", "budget"), [("bin", 9000), ("lib", 8400)])
def test_prompt_stays_within_its_size_budget(
    tmp_path: Path, kind: str, budget: int
) -> None:
    _project(tmp_path, kind)
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1)
    assert len(prompt) < budget


def test_no_coverage_target_means_no_coverage_instructions(tmp_path: Path) -> None:
    _project(tmp_path, "bin")
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1)
    assert "--coverage" not in prompt
    assert "Coverage Reporting Prerequisite" not in prompt


def test_fresh_first_attempt_has_no_evaluation_block(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), attempt=1)
    assert "Total tests" not in prompt
    assert "Create the test vectors" in prompt


def test_evaluation_block_is_fenced_when_there_is_something_to_report(
    tmp_path: Path,
) -> None:
    _bin_project(tmp_path)
    broken = EvaluationResult(compiler_errors=["error[E0425]: nope"])
    failing = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "v", "message": "bad"}]
    )
    for attempt, evaluation in ((1, broken), (2, failing)):
        prompt = build_cando2_prompt(tmp_path, evaluation, attempt=attempt)
        assert "```text\nTest Results Summary:" in prompt
        assert "Create the test vectors" not in prompt


def test_dead_code_directive_accompanies_the_coverage_target(tmp_path: Path) -> None:
    _project(tmp_path, "bin")
    marker = "do not need to artificially force coverage into dead code"
    assert marker in build_cando2_prompt(
        tmp_path, EvaluationResult(), 1, min_coverage=80.0
    )
    assert marker not in build_cando2_prompt(tmp_path, EvaluationResult(), 1)


def test_footer_forbids_ad_hoc_test_scripts(tmp_path: Path) -> None:
    _project(tmp_path, "bin")
    for cov in (None, 80.0):
        prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1, min_coverage=cov)
        assert "do not run custom ad-hoc test scripts" in prompt


_BOUNDARY_ORDER = [
    "READ-ONLY SOURCE",
    "FORBIDDEN HARNESS",
    "AUTOMATIC INTEGRITY REVERSION",
    "WRITE SCOPE",
    "ORGANIC TESTING",
    "ISOLATION & SANDBOX",
    "RELOCATABILITY",
    "AUTONOMY",
]


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_boundaries_pair_prohibitions_with_permissions(
    tmp_path: Path, kind: str
) -> None:
    _project(tmp_path, kind)
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1)
    positions = [prompt.index(f"**{label}") for label in _BOUNDARY_ORDER]
    assert positions == sorted(positions)


def test_lib_quality_gate_comes_before_the_workflow(tmp_path: Path) -> None:
    _project(tmp_path, "lib")
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1)
    assert prompt.index("2. **Quality Gate**") < prompt.index("**Recommended Workflow")


def test_prompt_ends_with_the_task_after_feedback(tmp_path: Path) -> None:
    _project(tmp_path, "bin")
    failing = EvaluationResult(
        failures_count=1, failing_testcases=[{"name": "v", "message": "bad"}]
    )
    prompt = build_cando2_prompt(tmp_path, failing, attempt=2)
    assert prompt.rstrip().endswith("until all tests pass.")
    assert prompt.index("- v: bad") < prompt.index("then re-run")


_SEEDED = EvaluationResult(
    failures_count=1,
    failing_testcases=[
        {"name": "1", "message": "Stdout diff:\n-TODO_EXPECTED_OUTPUT\n+real output"}
    ],
    warnings=["test_vector_quality_gate: all test vectors are empty placeholders"],
)


def test_seeded_placeholder_failure_is_not_fed_back_on_attempt_one(
    tmp_path: Path,
) -> None:
    _bin_project(tmp_path)
    prompt = build_cando2_prompt(tmp_path, _SEEDED, attempt=1)
    assert "TODO_EXPECTED_OUTPUT" not in prompt
    assert "Total tests" not in prompt
    assert "Create the test vectors" in prompt


def test_placeholder_feedback_returns_once_the_agent_has_acted(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    assert "TODO_EXPECTED_OUTPUT" in build_cando2_prompt(tmp_path, _SEEDED, attempt=2)


def test_real_failures_on_attempt_one_are_still_reported(tmp_path: Path) -> None:
    _bin_project(tmp_path)
    broken = EvaluationResult(
        compiler_errors=["error[E0425]: nope"],
        warnings=["test_vector_quality_gate: placeholders"],
    )
    other = EvaluationResult(
        failures_count=1,
        warnings=["workspace_integrity: reverted read-only files: src/lib.rs"],
    )
    assert "E0425" in build_cando2_prompt(tmp_path, broken, attempt=1)
    assert "reverted read-only files" in build_cando2_prompt(tmp_path, other, attempt=1)


def test_footer_denies_calling_llvm_cov_only_with_a_coverage_target(
    tmp_path: Path,
) -> None:
    _bin_project(tmp_path)
    marker = "do not invoke `llvm-cov`"
    with_target = build_cando2_prompt(tmp_path, EvaluationResult(), 1, min_coverage=80)
    assert marker in with_target
    assert marker not in build_cando2_prompt(tmp_path, EvaluationResult(), 1)


@pytest.mark.parametrize("kind", ["bin", "lib"])
def test_isolation_does_not_claim_a_sandbox_that_is_not_enforced(
    tmp_path: Path, kind: str
) -> None:
    _project(tmp_path, kind)
    prompt = build_cando2_prompt(tmp_path, EvaluationResult(), 1)
    assert "blocked by sandbox" not in prompt
    assert "`find /`" in prompt
    assert "cando2` crate" in prompt
