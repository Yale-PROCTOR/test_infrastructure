from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from test_infrastructure.core.agents import AgentBinary
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    TestGenRunResult,
    VerificationRun,
)
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.core.relocation import RelocationVerifier
from test_infrastructure.core.render import render_evaluation
from test_infrastructure.core.telemetry import (
    RunSummary,
    SessionTelemetry,
    TelemetryCollector,
)
from test_infrastructure.core.workspace import WorkspaceManager, redirect_streams

logger = logging.getLogger(__name__)


class ConvergenceLoop:
    """Orchestrates iterative test generation until tests converge or budget ends."""

    def __init__(
        self,
        strategy: TestGenStrategy,
        agent: AgentBinary,
        config: TestGenConfig,
        *,
        revert_on_failure: bool = False,
        artifacts_dir: Path | None = None,
    ) -> None:
        self.strategy = strategy
        self.agent = agent
        self.config = config
        self.revert_on_failure = revert_on_failure
        self.artifacts_dir = artifacts_dir
        self._last_passed_eval: EvaluationResult | None = None
        self._last_passing_checkpoint: str = "HEAD"
        self._baseline_checkpoint: str | None = None
        self._telemetry: TelemetryCollector = TelemetryCollector()

    def run(
        self,
        workspace_dir: Path,
        initial_assets: Path | None = None,
        artifacts_dir: Path | None = None,
    ) -> TestGenRunResult:
        """Run the loop, redirecting logs to file if artifacts_dir is set."""
        workspace_dir = workspace_dir.resolve()
        target_art_dir = artifacts_dir or self.artifacts_dir
        art_dir = target_art_dir.resolve() if target_art_dir is not None else None

        self._last_passed_eval = None
        self._baseline_checkpoint = None
        self._last_passing_checkpoint = "HEAD"
        self._telemetry = TelemetryCollector()

        try:
            if art_dir is not None:
                with redirect_streams(art_dir / "testinfra.log"):
                    return self._run_loop(workspace_dir, initial_assets, art_dir)
            else:
                return self._run_loop(workspace_dir, initial_assets, None)
        except Exception as e:
            logger.critical(
                "Fatal error during test generation loop: %s", e, exc_info=True
            )
            try:
                status_res = WorkspaceManager._run_git_cmd(
                    workspace_dir, ["status", "--porcelain"], check=False
                )
                if status_res.stdout.strip():
                    if self.revert_on_failure:
                        logger.info("Restoring workspace to HEAD on fatal abort")
                        WorkspaceManager.revert_to_checkpoint(workspace_dir, "HEAD")
                    else:
                        WorkspaceManager.create_checkpoint(
                            workspace_dir, f"testgen: fatal abort - {e}"
                        )
            except Exception as git_err:
                logger.debug(
                    "Failed to restore/checkpoint git on fatal abort: %s", git_err
                )

            # Last-resort recovery: salvage prior passing evaluation if one exists
            if self._last_passed_eval is not None and self._last_passed_eval.passed:
                logger.warning(
                    "Salvaging passing test suite despite fatal crash: %s",
                    e,
                )
                try:
                    WorkspaceManager.revert_to_checkpoint(
                        workspace_dir, self._last_passing_checkpoint
                    )
                except Exception as rev_err:
                    logger.debug("Failed to revert to passing checkpoint: %s", rev_err)
                return self._finalize_run(
                    success=True,
                    iterations=self.config.attempts,
                    eval_result=self._last_passed_eval,
                    telemetry=self._telemetry,
                    art_dir=art_dir,
                    workspace_dir=workspace_dir,
                )

            # No passing result to salvage: return clean structured failure result
            fail_eval = EvaluationResult(
                execution_error=str(e),
                summary=f"Fatal error during test generation loop: {e}",
            )
            session_telemetry = self._telemetry.finalize(
                final_eval=fail_eval,
                success=False,
                iterations=self.config.attempts,
            )
            run_res = TestGenRunResult(
                success=False,
                strategy_name=self.strategy.name,
                iterations=self.config.attempts,
                final_evaluation=fail_eval,
                artifacts_dir=art_dir or workspace_dir,
                metrics=session_telemetry.to_dict(),
            )
            if art_dir:
                self._record_final_summary(
                    artifacts_dir=art_dir,
                    final_result=run_res,
                    telemetry=session_telemetry,
                )
            return run_res

    def _run_loop(
        self,
        workspace_dir: Path,
        initial_assets: Path | None,
        art_dir: Path | None,
    ) -> TestGenRunResult:
        logger.info(
            "Starting test generation loop on %s with strategy '%s' (attempts=%d)",
            workspace_dir,
            self.strategy.name,
            self.config.attempts,
        )

        telemetry = self._telemetry

        # 1. Initialize git baseline & harness setup
        WorkspaceManager.init_git(workspace_dir)
        WorkspaceManager.create_checkpoint(workspace_dir, "testgen: baseline")

        setup_kwargs: dict[str, Any] = {
            "initial_assets": initial_assets,
            "timeout_s": self.config.timeout_s,
        }
        if self.config.target_kind is not None:
            setup_kwargs["target_kind"] = self.config.target_kind

        self.strategy.setup_workspace(workspace_dir, **setup_kwargs)
        self.agent.setup_workspace(workspace_dir)
        if self.config.complete_vectors:
            WorkspaceManager.write_runner_script(workspace_dir, auto_complete=True)
        checkpoint_before_attempts = WorkspaceManager.create_checkpoint(
            workspace_dir, "testgen: harness setup"
        )
        self._baseline_checkpoint = checkpoint_before_attempts

        # 2. Initial evaluation
        collect_cov = (
            self.config.collect_coverage or self.config.min_coverage is not None
        )
        try:
            eval_result = self.strategy.evaluate(
                workspace_dir,
                timeout_s=self.config.timeout_s,
                collect_coverage=collect_cov,
            )
        except Exception as e:
            logger.error("Initial evaluation raised exception: %s", e, exc_info=True)
            eval_result = EvaluationResult(
                execution_error=str(e),
                summary=f"Initial evaluation failed: {e}",
            )

        if self.strategy.is_converged(
            eval_result, min_coverage=self.config.min_coverage
        ):
            reloc_ok, reloc_eval, reloc_feedback = RelocationVerifier.verify_relocation(
                workspace_dir,
                self.strategy,
                timeout_s=self.config.timeout_s,
            )
            relocation_run = VerificationRun(kind="relocation", result=reloc_eval)
            eval_result = eval_result.model_copy(
                update={"verifications": [*eval_result.verifications, relocation_run]}
            )
            if reloc_ok:
                logger.info("Tests already converged after initial setup.")
                return self._finalize_run(
                    success=True,
                    iterations=0,
                    eval_result=eval_result,
                    telemetry=telemetry,
                    art_dir=art_dir,
                    workspace_dir=workspace_dir,
                )
            logger.warning(
                "Initial tests passed locally but failed relocatability verification."
            )
            eval_result = eval_result.model_copy(
                update={
                    "summary": f"{eval_result.summary}\n\n{reloc_feedback}",
                }
            )

        last_checkpoint = checkpoint_before_attempts
        last_passing_checkpoint = checkpoint_before_attempts
        last_passed_eval: EvaluationResult | None = None

        # 3. Iterative refinement loop
        for attempt in range(1, self.config.attempts + 1):
            try:
                eval_result, is_conv = self._execute_attempt(
                    workspace_dir=workspace_dir,
                    eval_result=eval_result,
                    attempt=attempt,
                    checkpoint_before_attempts=checkpoint_before_attempts,
                    last_checkpoint=last_checkpoint,
                    collect_cov=collect_cov,
                    telemetry=telemetry,
                    art_dir=art_dir,
                    last_passed_eval=last_passed_eval,
                )

            except Exception as e:
                logger.error(
                    "Unexpected error during test generation attempt %d: %s",
                    attempt,
                    e,
                    exc_info=True,
                )
                eval_result = EvaluationResult(
                    execution_error=str(e),
                    summary=f"Attempt {attempt} aborted due to unexpected error: {e}",
                )
                is_conv = False

            if is_conv:
                logger.info("Test suite converged on attempt %d!", attempt)
                try:
                    WorkspaceManager.create_checkpoint(
                        workspace_dir, f"testgen: attempt {attempt} converged"
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to create convergence checkpoint for attempt %d: %s",
                        attempt,
                        e,
                    )
                return self._finalize_run(
                    success=True,
                    iterations=attempt,
                    eval_result=eval_result,
                    telemetry=telemetry,
                    art_dir=art_dir,
                    workspace_dir=workspace_dir,
                )

            logger.warning(
                "Attempt %d did not converge. Failures: %d, Errors: %d, "
                "Compiler Errors: %d",
                attempt,
                eval_result.failures_count,
                eval_result.errors_count,
                len(eval_result.compiler_errors),
            )

            last_checkpoint, last_passing_checkpoint, last_passed_eval = (
                self._update_checkpoint(
                    workspace_dir=workspace_dir,
                    eval_result=eval_result,
                    attempt=attempt,
                    last_checkpoint=last_checkpoint,
                    last_passing_checkpoint=last_passing_checkpoint,
                    last_passed_eval=last_passed_eval,
                )
            )

        # 4. Handle exhaustion
        return self._handle_exhaustion(
            workspace_dir=workspace_dir,
            eval_result=eval_result,
            last_passed_eval=last_passed_eval,
            last_passing_checkpoint=last_passing_checkpoint,
            checkpoint_before_attempts=checkpoint_before_attempts,
            telemetry=telemetry,
            art_dir=art_dir,
        )

    def _execute_attempt(
        self,
        workspace_dir: Path,
        eval_result: EvaluationResult,
        attempt: int,
        checkpoint_before_attempts: str,
        last_checkpoint: str,
        collect_cov: bool,
        telemetry: TelemetryCollector,
        art_dir: Path | None,
        last_passed_eval: EvaluationResult | None = None,
    ) -> tuple[EvaluationResult, bool]:
        """Execute a single coding agent attempt and evaluate the resulting code."""
        logger.info(
            "Beginning test generation attempt %d/%d",
            attempt,
            self.config.attempts,
        )
        prompt = self.strategy.build_prompt(
            workspace_dir,
            eval_result,
            attempt,
            min_coverage=self.config.min_coverage,
        )

        agent_result = self.agent.run(
            workspace_dir=workspace_dir,
            prompt=prompt,
            timeout_s=self.config.timeout_s,
        )

        rendered_log, attempt_metrics = self.agent.parse_trajectory(agent_result.stdout)
        # Record actual subprocess duration and agent process success
        attempt_telemetry = attempt_metrics.model_copy(
            update={
                "duration_s": agent_result.duration_s,
                "llm_time_s": max(
                    0.0, agent_result.duration_s - attempt_metrics.tool_time_s
                ),
                "agent_process_success": agent_result.success,
                "error_message": agent_result.error_message,
            }
        )
        telemetry.record_attempt(attempt_telemetry)

        if not agent_result.success:
            logger.warning(
                "Agent execution failed on attempt %d: %s",
                attempt,
                agent_result.error_message,
            )

        # Integrity Gate: detect and selectively revert edits to read-only code/configs
        integrity_warning: str | None = None
        reverted_files: list[str] = []
        try:
            forbidden_files = self.strategy.validate_workspace_integrity(
                workspace_dir, checkpoint_before_attempts
            )
            if forbidden_files:
                file_list = ", ".join(forbidden_files)
                reverted_files = list(forbidden_files)
                logger.warning(
                    "Agent modified forbidden read-only files on attempt %d: %s. "
                    "Selectively reverting forbidden files to preserve candidate "
                    "codebase integrity.",
                    attempt,
                    file_list,
                )
                WorkspaceManager.revert_files(
                    workspace_dir, checkpoint_before_attempts, forbidden_files
                )
                bullet_files = "\n".join(f"- {f}" for f in forbidden_files)
                integrity_warning = (
                    "[WARNING: Workspace Integrity Guardrail Triggered]\n"
                    "The following candidate source code or configuration files were "
                    "modified during your attempt and have been AUTOMATICALLY REVERTED "
                    "to their original state:\n"
                    f"{bullet_files}\n\n"
                    "All candidate Rust source code (src/**, root *.rs, Cargo.toml), "
                    "runner scripts (.scripts/**), and harness/agent configuration "
                    "files (opencode.json, testinfra.toml, etc.) are strictly "
                    "READ-ONLY.\nTest generation must be achieved exclusively by "
                    "creating/updating test vectors and harness files, NEVER by "
                    "mutating candidate source code or bypassing harness "
                    "configurations."
                )
        except Exception as e:
            logger.warning(
                "Failed to validate workspace integrity on attempt %d: %s",
                attempt,
                e,
                exc_info=True,
            )

        if self.config.complete_vectors:
            logger.info("Attempting automatic test vector output completion...")
            try:
                comp_ok, comp_msg = self.strategy.complete_test_vectors(
                    workspace_dir, timeout_s=self.config.timeout_s
                )
                if not comp_ok:
                    logger.warning("Vector completion encountered issues: %s", comp_msg)
            except Exception as e:
                logger.warning(
                    "Vector completion raised exception on attempt %d: %s",
                    attempt,
                    e,
                )

        try:
            new_eval = self.strategy.evaluate(
                workspace_dir,
                timeout_s=self.config.timeout_s,
                collect_coverage=collect_cov,
            )
        except Exception as e:
            logger.error(
                "Evaluation raised exception on attempt %d: %s",
                attempt,
                e,
                exc_info=True,
            )
            new_eval = EvaluationResult(
                execution_error=str(e),
                summary=f"Evaluation aborted on attempt {attempt}: {e}",
            )

        last_passed_successes = (
            last_passed_eval.successes_count if last_passed_eval is not None else 0
        )
        if (
            not new_eval.passed
            and len(new_eval.compiler_errors) == 0
            and not new_eval.execution_error
            and new_eval.successes_count > last_passed_successes
            and (new_eval.failures_count > 0 or new_eval.errors_count > 0)
        ):
            logger.info(
                "Attempt %d produced %d passing tests (net gain over %d). "
                "Attempting to prune %d non-passing test(s)...",
                attempt,
                new_eval.successes_count,
                last_passed_successes,
                new_eval.failures_count + new_eval.errors_count,
            )
            pruned = self.strategy.prune_failing_tests(workspace_dir, new_eval)
            if pruned > 0:
                logger.info(
                    "Pruned %d failing testcase(s). Re-evaluating workspace...", pruned
                )
                try:
                    pruned_eval = self.strategy.evaluate(
                        workspace_dir,
                        timeout_s=self.config.timeout_s,
                        collect_coverage=collect_cov,
                    )
                    if pruned_eval.passed and pruned_eval.tests_count > 0:
                        logger.info(
                            "Pruning successful! %d/%d test(s) now pass (100%%). "
                            "Adopting pruned evaluation.",
                            pruned_eval.successes_count,
                            pruned_eval.tests_count,
                        )
                        new_eval = pruned_eval
                except Exception as e:
                    logger.warning("Re-evaluation after pruning failed: %s", e)

        if integrity_warning:
            new_eval = new_eval.model_copy(
                update={
                    "summary": (
                        f"{integrity_warning}\n\n{new_eval.summary}"
                        if new_eval.summary
                        else integrity_warning
                    ),
                    "warnings": [
                        *new_eval.warnings,
                        "workspace_integrity: reverted read-only files: "
                        + ", ".join(reverted_files),
                    ],
                }
            )

        # Edits made during this attempt only: relative to the checkpoint that
        # preceded it, not to the baseline before attempt 1.
        diff_text = WorkspaceManager.get_diff(workspace_dir, last_checkpoint)

        if art_dir:
            attempt_dir = art_dir / "attempts" / f"attempt_{attempt}"
            self._record_attempt_artifacts(
                attempt_dir=attempt_dir,
                prompt=prompt,
                log=agent_result.stdout,
                feedback=render_evaluation(new_eval),
                diff=diff_text,
                rendered_log=rendered_log,
            )

        cov_str = (
            f"{new_eval.coverage_summary['lines']['percent']:.1f}%"
            if new_eval.coverage_summary
            else "N/A"
        )
        is_conv = self.strategy.is_converged(
            new_eval, min_coverage=self.config.min_coverage
        )
        if is_conv:
            reloc_ok, reloc_eval, reloc_feedback = RelocationVerifier.verify_relocation(
                workspace_dir,
                self.strategy,
                timeout_s=self.config.timeout_s,
            )
            relocation_run = VerificationRun(kind="relocation", result=reloc_eval)
            new_eval = new_eval.model_copy(
                update={"verifications": [*new_eval.verifications, relocation_run]}
            )
            if not reloc_ok:
                logger.warning(
                    "Attempt %d passed locally but failed relocatability verification!",
                    attempt,
                )
                is_conv = False
                new_eval = new_eval.model_copy(
                    update={
                        "summary": f"{new_eval.summary}\n\n{reloc_feedback}",
                    }
                )

        logger.info(
            "Attempt %d completed in %.1fs: %d/%d tests passed, "
            "line coverage %s (converged: %s)",
            attempt,
            agent_result.duration_s,
            new_eval.successes_count,
            new_eval.tests_count,
            cov_str,
            is_conv,
        )
        return new_eval, is_conv

    def _update_checkpoint(
        self,
        workspace_dir: Path,
        eval_result: EvaluationResult,
        attempt: int,
        last_checkpoint: str,
        last_passing_checkpoint: str,
        last_passed_eval: EvaluationResult | None,
    ) -> tuple[str, str, EvaluationResult | None]:
        """Update git checkpoints based on whether current attempt passed or failed."""
        cov_str = (
            f"{eval_result.coverage_summary['lines']['percent']:.1f}%"
            if eval_result.coverage_summary
            else "N/A"
        )

        if not eval_result.passed:
            if self.revert_on_failure:
                logger.info(
                    "Rolling back workspace to checkpoint before attempt %d",
                    attempt,
                )
                try:
                    WorkspaceManager.revert_to_checkpoint(
                        workspace_dir, last_checkpoint
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to revert workspace to checkpoint %s: %s",
                        last_checkpoint,
                        e,
                    )
                return last_checkpoint, last_passing_checkpoint, last_passed_eval

            try:
                new_checkpoint = WorkspaceManager.create_checkpoint(
                    workspace_dir, f"testgen: attempt {attempt} failed"
                )
                return new_checkpoint, last_passing_checkpoint, last_passed_eval
            except Exception as e:
                logger.warning(
                    "Failed to create failed-attempt checkpoint for attempt %d: %s",
                    attempt,
                    e,
                )
                return last_checkpoint, last_passing_checkpoint, last_passed_eval

        # Attempt passed: record the passing evaluation first
        self._last_passed_eval = eval_result
        try:
            new_passing_checkpoint = WorkspaceManager.create_checkpoint(
                workspace_dir,
                f"testgen: attempt {attempt} passed (coverage {cov_str})",
            )
            self._last_passing_checkpoint = new_passing_checkpoint
            return (
                new_passing_checkpoint,
                new_passing_checkpoint,
                eval_result,
            )
        except Exception as e:
            logger.warning(
                "Failed to create passing checkpoint for attempt %d: %s. "
                "Preserving passing evaluation result.",
                attempt,
                e,
            )
            return (
                last_checkpoint,
                last_passing_checkpoint,
                eval_result,
            )

    def _handle_exhaustion(
        self,
        workspace_dir: Path,
        eval_result: EvaluationResult,
        last_passed_eval: EvaluationResult | None,
        last_passing_checkpoint: str,
        checkpoint_before_attempts: str,
        telemetry: TelemetryCollector,
        art_dir: Path | None,
    ) -> TestGenRunResult:
        """Handle run completion when attempt budget has been exhausted."""
        effective_eval = (
            last_passed_eval
            if (last_passed_eval is not None and not eval_result.passed)
            else eval_result
        )

        # Check 1: Tests must exist and pass
        tests_pass = effective_eval.passed and effective_eval.tests_count > 0

        if last_passed_eval is not None and not eval_result.passed:
            logger.info("Restoring workspace to last passing checkpoint")
            try:
                WorkspaceManager.revert_to_checkpoint(
                    workspace_dir, last_passing_checkpoint
                )
            except Exception as e:
                logger.warning(
                    "Failed to restore workspace to last passing checkpoint %s: %s",
                    last_passing_checkpoint,
                    e,
                )
        elif not tests_pass:
            logger.info("Restoring workspace to initial checkpoint before attempts")
            try:
                WorkspaceManager.revert_to_checkpoint(
                    workspace_dir, checkpoint_before_attempts
                )
            except Exception as e:
                logger.warning(
                    "Failed to restore workspace to initial checkpoint %s: %s",
                    checkpoint_before_attempts,
                    e,
                )

        # Check 2: Zero-work gate (agent produced no changes and no positive coverage)

        has_changes = bool(
            WorkspaceManager.get_diff(workspace_dir, checkpoint_before_attempts).strip()
        )
        zero_work = (
            self.config.attempts > 0
            and not has_changes
            and (
                effective_eval.coverage_percent is None
                or effective_eval.coverage_percent <= 0.0
            )
        )

        # Check 3: 0.0% coverage floor
        zero_coverage = (
            effective_eval.coverage_percent is not None
            and effective_eval.coverage_percent <= 0.0
        )

        final_cov_str = (
            f"{effective_eval.coverage_summary['lines']['percent']:.1f}%"
            if effective_eval.coverage_summary
            else (
                f"{effective_eval.coverage_percent:.1f}%"
                if effective_eval.coverage_percent is not None
                else "N/A"
            )
        )

        if not tests_pass:
            success = False
            logger.error(
                "Exhausted all %d attempts without a valid passing test suite. "
                "Failures: %d, Errors: %d, Compiler Errors: %d",
                self.config.attempts,
                effective_eval.failures_count,
                effective_eval.errors_count,
                len(effective_eval.compiler_errors),
            )
        elif zero_work:
            success = False
            logger.warning(
                "Exhausted all %d attempts: Agent produced no changes from "
                "initial scaffold; failing run.",
                self.config.attempts,
            )
        elif zero_coverage:
            success = False
            logger.warning(
                "Exhausted all %d attempts: Test suite achieved 0.0%% coverage; "
                "failing run.",
                self.config.attempts,
            )
        else:
            success = True
            if self.config.min_coverage is not None and (
                effective_eval.coverage_percent is None
                or effective_eval.coverage_percent < self.config.min_coverage
            ):
                logger.info(
                    "Exhausted all %d attempts: All %d test(s) pass. "
                    "Accepting partial coverage (%s < %.1f%%) as soft success.",
                    self.config.attempts,
                    effective_eval.tests_count,
                    final_cov_str,
                    self.config.min_coverage,
                )
            else:
                logger.info(
                    "All %d test(s) passed across %d attempts (line coverage: %s). "
                    "Completed with success.",
                    effective_eval.tests_count,
                    self.config.attempts,
                    final_cov_str,
                )

        return self._finalize_run(
            success=success,
            iterations=self.config.attempts,
            eval_result=effective_eval,
            telemetry=telemetry,
            art_dir=art_dir,
            workspace_dir=workspace_dir,
        )

    def _finalize_run(
        self,
        success: bool,
        iterations: int,
        eval_result: EvaluationResult,
        telemetry: TelemetryCollector,
        art_dir: Path | None,
        workspace_dir: Path,
    ) -> TestGenRunResult:
        """Finalize run result, serialize summary.json and coverage.json."""
        session_telemetry = telemetry.finalize(
            final_eval=eval_result,
            success=success,
            iterations=iterations,
        )
        if success:
            self._sanitize_delivered_test_vectors(workspace_dir)
            WorkspaceManager.write_runner_script(
                workspace_dir, auto_complete=False, read_only=True
            )

        # Delegate strategy-specific workspace finalization (e.g. template cleanup)
        try:
            self.strategy.finalize_workspace(workspace_dir)
        except Exception as e:
            logger.debug(
                "Strategy finalize_workspace failed on %s: %s", workspace_dir, e
            )

        # Commit workspace finalization changes (e.g. template removal, runner updates)
        if success:
            try:
                WorkspaceManager.create_checkpoint(
                    workspace_dir, "testgen: finalized workspace"
                )
            except Exception as e:
                logger.debug(
                    "Failed to create workspace finalization checkpoint on %s: %s",
                    workspace_dir,
                    e,
                )

        metrics_dict = session_telemetry.to_dict()

        if art_dir:
            self._record_final_patch(art_dir, workspace_dir)

        run_res = TestGenRunResult(
            success=success,
            strategy_name=self.strategy.name,
            iterations=iterations,
            final_evaluation=eval_result,
            artifacts_dir=art_dir or workspace_dir,
            metrics=metrics_dict,
        )

        if art_dir:
            self._record_final_summary(
                artifacts_dir=art_dir,
                final_result=run_res,
                telemetry=session_telemetry,
            )
        return run_res

    def _record_final_patch(self, art_dir: Path, workspace_dir: Path) -> None:
        """Write the cumulative deliverable patch (baseline -> final workspace)."""
        if self._baseline_checkpoint is None:
            return
        try:
            diff = WorkspaceManager.get_diff(workspace_dir, self._baseline_checkpoint)
            art_dir.mkdir(parents=True, exist_ok=True)
            (art_dir / "patch.diff").write_text(diff, encoding="utf-8")
        except Exception as e:
            logger.warning(
                "Failed to write cumulative patch.diff to %s: %s", art_dir, e
            )

    def _record_attempt_artifacts(
        self,
        attempt_dir: Path,
        prompt: str,
        log: str,
        feedback: str,
        diff: str,
        rendered_log: str,
    ) -> None:
        try:
            attempt_dir.mkdir(parents=True, exist_ok=True)
            (attempt_dir / "prompt.md").write_text(prompt, encoding="utf-8")
            (attempt_dir / "agent.jsonl").write_text(log, encoding="utf-8")
            (attempt_dir / "agent.log").write_text(rendered_log, encoding="utf-8")
            (attempt_dir / "evaluation.txt").write_text(feedback, encoding="utf-8")
            (attempt_dir / "patch.diff").write_text(diff, encoding="utf-8")
        except Exception as e:
            logger.warning(
                "Failed to write attempt artifacts to %s: %s", attempt_dir, e
            )

    def _record_final_summary(
        self,
        artifacts_dir: Path,
        final_result: TestGenRunResult,
        telemetry: SessionTelemetry | None = None,
    ) -> None:
        try:
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            if final_result.final_evaluation.coverage_summary:
                (artifacts_dir / "coverage.json").write_text(
                    json.dumps(
                        final_result.final_evaluation.coverage_summary, indent=2
                    ),
                    encoding="utf-8",
                )

            summary = RunSummary(
                success=final_result.success,
                strategy=self.strategy.name,
                iterations=final_result.iterations,
                evaluation=final_result.final_evaluation,
                telemetry=telemetry,
            )
            (artifacts_dir / "summary.json").write_text(
                summary.model_dump_json(indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.warning("Failed to write final summary to %s: %s", artifacts_dir, e)

    @classmethod
    def _sanitize_delivered_test_vectors(cls, workspace_dir: Path) -> None:
        """Sanitizes test vectors upon finalization: strips directive keys."""
        candidate_dirs = [
            workspace_dir / "test_vectors",
            workspace_dir / "tests" / "test_vectors",
        ]
        metadata_keys = {"_auto_complete", "auto_complete", "_complete"}
        for v_dir in candidate_dirs:
            if not v_dir.is_dir():
                continue
            for json_file in v_dir.glob("*.json"):
                try:
                    data = json.loads(json_file.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        continue
                    modified = False
                    for k in metadata_keys:
                        if k in data:
                            data.pop(k, None)
                            modified = True
                    if modified:
                        json_file.write_text(
                            json.dumps(data, indent=2), encoding="utf-8"
                        )
                except Exception as e:
                    logger.debug("Failed to sanitize vector %s: %s", json_file, e)
