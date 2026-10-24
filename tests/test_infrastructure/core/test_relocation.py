from __future__ import annotations

from pathlib import Path
from typing import override

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.relocation import RelocationVerifier
from test_infrastructure.rstest.strategy import RstestStrategy


class MockRelocationStrategy(RstestStrategy):
    def __init__(self, eval_results: list[EvaluationResult]) -> None:
        self._results = list(eval_results)
        self.evaluate_calls: list[Path] = []

    @override
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        self.evaluate_calls.append(project_dir)
        if self._results:
            return self._results.pop(0)
        return EvaluationResult(successes_count=1)

    @override
    def is_converged(
        self,
        evaluation: EvaluationResult,
        min_coverage: float | None = None,
        project_dir: Path | None = None,
    ) -> bool:
        return evaluation.passed and evaluation.tests_count > 0


def test_clone_workspace_hardlinks_files(tmp_path: Path) -> None:
    src = tmp_path / "src_ws"
    src.mkdir()
    (src / "Cargo.toml").write_text('[package]\nname = "test"\n', encoding="utf-8")
    sub = src / "subdir"
    sub.mkdir()
    f1 = sub / "file.txt"
    f1.write_text("content", encoding="utf-8")

    sym = src / "link_to_sub"
    sym.symlink_to("subdir")

    dest = tmp_path / "dest_ws"
    RelocationVerifier.clone_workspace(src, dest)

    dest_toml = (dest / "Cargo.toml").read_text(encoding="utf-8")
    assert dest_toml == '[package]\nname = "test"\n'
    assert (dest / "subdir" / "file.txt").read_text(encoding="utf-8") == "content"
    assert (dest / "link_to_sub").is_symlink()

    # Verify regular files are hardlinks (share the same inode)
    stat_src = f1.stat()
    stat_dest = (dest / "subdir" / "file.txt").stat()
    assert stat_src.st_ino == stat_dest.st_ino


def test_verify_relocation_success(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "Cargo.toml").write_text("[package]\n", encoding="utf-8")

    eval_pass = EvaluationResult(successes_count=2)
    mock_strat = MockRelocationStrategy([eval_pass])

    ok, res, feedback = RelocationVerifier.verify_relocation(
        ws,
        mock_strat,
        timeout_s=30.0,
    )

    assert ok is True
    assert res.passed is True
    assert feedback is None
    assert len(mock_strat.evaluate_calls) == 1
    # Verify evaluated path was in a temporary sibling directory
    assert mock_strat.evaluate_calls[0] != ws
    assert ".verify_relocation_" in mock_strat.evaluate_calls[0].name
    # Verify cleanup
    assert not mock_strat.evaluate_calls[0].exists()


def test_verify_relocation_failure_and_feedback(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "Cargo.toml").write_text("[package]\n", encoding="utf-8")

    eval_fail = EvaluationResult(
        successes_count=1,
        failures_count=1,
        summary="1 passed, 1 failed in clone",
        failing_testcases=[
            {
                "name": "01_argv0",
                "diff": "- /old/path\n+ /new/path",
            }
        ],
    )
    mock_strat = MockRelocationStrategy([eval_fail])

    ok, res, feedback = RelocationVerifier.verify_relocation(
        ws,
        mock_strat,
        timeout_s=30.0,
    )

    assert ok is False
    assert res.passed is False
    assert feedback is not None
    assert "Relocation Verification FAILED" in feedback
    assert "01_argv0" in feedback
    assert "- /old/path" in feedback
    assert '"is_regex": true' in feedback
    # Built from the fields, not from the clone's free-text summary.
    assert "1 passed, 1 failed in clone" not in feedback
    # Verify cleanup
    assert not mock_strat.evaluate_calls[0].exists()


def test_verify_relocation_fails_on_harness_error_without_error_count(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    harness_failure = EvaluationResult(execution_error="runner produced no report")
    mock_strat = MockRelocationStrategy([harness_failure])

    ok, res, feedback = RelocationVerifier.verify_relocation(
        ws, mock_strat, timeout_s=30.0
    )

    assert ok is False
    assert res.errors_count == 0
    assert feedback is not None
