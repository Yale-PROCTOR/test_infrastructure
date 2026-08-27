from __future__ import annotations

import json
import logging
from pathlib import Path

from test_infrastructure.core.agent import AgentBinary
from test_infrastructure.core.models import (
    EvaluationResult,
    TestGenConfig,
    TestGenRunResult,
)
from test_infrastructure.core.protocols import TestGenStrategy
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
        success: bool,
        iterations: int,
        final_result: TestGenRunResult,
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

            summary = {
                "success": success,
                "strategy": self.strategy.name,
                "iterations": iterations,
                "passed": final_result.final_evaluation.passed,
                "tests_count": final_result.final_evaluation.tests_count,
                "successes_count": final_result.final_evaluation.successes_count,
                "failures_count": final_result.final_evaluation.failures_count,
                "errors_count": final_result.final_evaluation.errors_count,
                "coverage_percent": final_result.final_evaluation.coverage_percent,
                **final_result.metrics,
            }
            (artifacts_dir / "summary.json").write_text(
                json.dumps(summary, indent=2), encoding="utf-8"
            )
        except Exception as e:
            logger.warning("Failed to write final summary to %s: %s", artifacts_dir, e)

    def run(
        self,
        workspace_dir: Path,
        initial_assets: Path | None = None,
        artifacts_dir: Path | None = None,
    ) -> TestGenRunResult:
        workspace_dir = workspace_dir.resolve()
        target_art_dir = artifacts_dir or self.artifacts_dir
        art_dir = target_art_dir.resolve() if target_art_dir is not None else None

        if art_dir is not None:
            with redirect_streams(art_dir / "testinfra.log"):
                return self._run_loop(workspace_dir, initial_assets, art_dir)
        else:
            return self._run_loop(workspace_dir, initial_assets, None)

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

        # 1. Initialize git baseline
        WorkspaceManager.init_git(workspace_dir)
        WorkspaceManager.create_checkpoint(workspace_dir, "testgen: baseline")

        # 2. Setup test harness and scaffold assets
        self.strategy.setup_workspace(
            workspace_dir,
            initial_assets=initial_assets,
            timeout_s=self.config.timeout_s,
        )
        checkpoint_before_attempts = WorkspaceManager.create_checkpoint(
            workspace_dir, "testgen: harness setup"
        )

        # 3. Initial evaluation
        collect_cov = (
            self.config.collect_coverage or self.config.min_coverage is not None
        )
        eval_result = self.strategy.evaluate(
            workspace_dir,
            timeout_s=self.config.timeout_s,
            collect_coverage=collect_cov,
        )
        if self.strategy.is_converged(
            eval_result, min_coverage=self.config.min_coverage
        ):
            logger.info("Tests already converged after initial setup.")
            run_res = TestGenRunResult(
                success=True,
                strategy_name=self.strategy.name,
                iterations=0,
                final_evaluation=eval_result,
                artifacts_dir=art_dir or workspace_dir,
            )
            if art_dir:
                self._record_final_summary(art_dir, True, 0, run_res)
            return run_res

        last_checkpoint = checkpoint_before_attempts
        last_passing_checkpoint = checkpoint_before_attempts
        last_passed_eval: EvaluationResult | None = None

        # Cumulative metrics across attempts
        total_input_tokens = 0
        total_output_tokens = 0
        total_tokens = 0
        peak_context_tokens = 0
        total_cached_read_tokens = 0
        total_cached_write_tokens = 0
        total_reasoning_tokens = 0
        total_agent_steps = 0
        any_compaction_invoked = False
        total_cost_usd = 0.0
        total_tool_calls_count = 0
        tool_calls_breakdown: dict[str, int] = {}
        total_duration_s = 0.0

        # 4. Iterative refinement loop
        for attempt in range(1, self.config.attempts + 1):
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

            # Accumulate attempt metrics
            rendered_log, attempt_metrics = self.agent.parse_trajectory(
                agent_result.stdout
            )
            total_input_tokens += attempt_metrics.input_tokens
            total_output_tokens += attempt_metrics.output_tokens
            total_tokens += attempt_metrics.total_tokens
            peak_context_tokens = max(
                peak_context_tokens, attempt_metrics.peak_context_tokens
            )
            total_cached_read_tokens += attempt_metrics.cached_read_tokens
            total_cached_write_tokens += attempt_metrics.cached_write_tokens
            total_reasoning_tokens += attempt_metrics.reasoning_tokens
            total_agent_steps += attempt_metrics.agent_steps_count
            if attempt_metrics.compaction_invoked:
                any_compaction_invoked = True
            total_cost_usd += attempt_metrics.cost_usd
            total_tool_calls_count += attempt_metrics.tool_calls_count
            for t_name, t_cnt in attempt_metrics.tool_calls_breakdown.items():
                tool_calls_breakdown[t_name] = (
                    tool_calls_breakdown.get(t_name, 0) + t_cnt
                )
            total_duration_s += agent_result.duration_s

            if not agent_result.success:
                logger.warning(
                    "Agent execution failed on attempt %d: %s",
                    attempt,
                    agent_result.error_message,
                )

            eval_result = self.strategy.evaluate(
                workspace_dir,
                timeout_s=self.config.timeout_s,
                collect_coverage=collect_cov,
            )

            diff_text = WorkspaceManager.get_diff(
                workspace_dir, checkpoint_before_attempts
            )

            if art_dir:
                attempt_dir = art_dir / "attempts" / f"attempt_{attempt}"
                self._record_attempt_artifacts(
                    attempt_dir=attempt_dir,
                    prompt=prompt,
                    log=agent_result.stdout,
                    feedback=eval_result.summary,
                    diff=diff_text,
                    rendered_log=rendered_log,
                )

            cov_str = (
                f"{eval_result.coverage_summary['lines']['percent']:.1f}%"
                if eval_result.coverage_summary
                else "N/A"
            )
            is_conv = self.strategy.is_converged(
                eval_result, min_coverage=self.config.min_coverage
            )
            logger.info(
                "Attempt %d completed in %.1fs: %d/%d tests passed, "
                "line coverage %s (converged: %s)",
                attempt,
                agent_result.duration_s,
                eval_result.successes_count,
                eval_result.tests_count,
                cov_str,
                is_conv,
            )

            cumulative_metrics = {
                "total_tokens": total_tokens,
                "input_tokens": total_input_tokens,
                "output_tokens": total_output_tokens,
                "peak_context_tokens": peak_context_tokens,
                "cached_read_tokens": total_cached_read_tokens,
                "cached_write_tokens": total_cached_write_tokens,
                "reasoning_tokens": total_reasoning_tokens,
                "agent_steps_count": total_agent_steps,
                "compaction_invoked": any_compaction_invoked,
                "cost_usd": total_cost_usd,
                "tool_calls_count": total_tool_calls_count,
                "tool_calls_breakdown": tool_calls_breakdown,
                "duration_s": total_duration_s,
            }

            if is_conv:
                logger.info("Test suite converged on attempt %d!", attempt)
                WorkspaceManager.create_checkpoint(
                    workspace_dir, f"testgen: attempt {attempt} converged"
                )
                run_res = TestGenRunResult(
                    success=True,
                    strategy_name=self.strategy.name,
                    iterations=attempt,
                    final_evaluation=eval_result,
                    artifacts_dir=art_dir or workspace_dir,
                    metrics=cumulative_metrics,
                )
                if art_dir:
                    self._record_final_summary(art_dir, True, attempt, run_res)
                return run_res

            logger.warning(
                "Attempt %d did not converge. Failures: %d, Errors: %d, "
                "Compiler Errors: %d",
                attempt,
                eval_result.failures_count,
                eval_result.errors_count,
                len(eval_result.compiler_errors),
            )

            if not eval_result.passed:
                if self.revert_on_failure:
                    logger.info(
                        "Rolling back workspace to checkpoint before attempt %d",
                        attempt,
                    )
                    WorkspaceManager.revert_to_checkpoint(
                        workspace_dir, last_checkpoint
                    )
                else:
                    last_checkpoint = WorkspaceManager.create_checkpoint(
                        workspace_dir, f"testgen: attempt {attempt} failed"
                    )
            else:
                last_passed_eval = eval_result
                last_passing_checkpoint = WorkspaceManager.create_checkpoint(
                    workspace_dir,
                    f"testgen: attempt {attempt} passed (coverage {cov_str})",
                )
                last_checkpoint = last_passing_checkpoint

        effective_eval = (
            last_passed_eval
            if (last_passed_eval is not None and not eval_result.passed)
            else eval_result
        )

        if last_passed_eval is not None and not eval_result.passed:
            logger.info("Restoring workspace to last passing checkpoint")
            WorkspaceManager.revert_to_checkpoint(
                workspace_dir, last_passing_checkpoint
            )

        final_cov_str = (
            f"{effective_eval.coverage_summary['lines']['percent']:.1f}%"
            if effective_eval.coverage_summary
            else "N/A"
        )
        cumulative_metrics = {
            "total_tokens": total_tokens,
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
            "peak_context_tokens": peak_context_tokens,
            "cached_read_tokens": total_cached_read_tokens,
            "cached_write_tokens": total_cached_write_tokens,
            "reasoning_tokens": total_reasoning_tokens,
            "agent_steps_count": total_agent_steps,
            "compaction_invoked": any_compaction_invoked,
            "cost_usd": total_cost_usd,
            "tool_calls_count": total_tool_calls_count,
            "tool_calls_breakdown": tool_calls_breakdown,
            "duration_s": total_duration_s,
        }
        # Check if test suite is passing even if min_coverage threshold was not reached
        all_passed = effective_eval.passed and effective_eval.tests_count > 0
        if all_passed:
            logger.info(
                "All %d test(s) passed across %d attempts (line coverage: %s). "
                "Completed with success.",
                effective_eval.tests_count,
                self.config.attempts,
                final_cov_str,
            )
            run_res = TestGenRunResult(
                success=True,
                strategy_name=self.strategy.name,
                iterations=self.config.attempts,
                final_evaluation=effective_eval,
                artifacts_dir=art_dir or workspace_dir,
                metrics=cumulative_metrics,
            )
            if art_dir:
                self._record_final_summary(art_dir, True, self.config.attempts, run_res)
            return run_res

        logger.error(
            "Exhausted all %d attempts without a valid passing test suite. "
            "Failures: %d, Errors: %d, Compiler Errors: %d",
            self.config.attempts,
            effective_eval.failures_count,
            effective_eval.errors_count,
            len(effective_eval.compiler_errors),
        )
        run_res = TestGenRunResult(
            success=False,
            strategy_name=self.strategy.name,
            iterations=self.config.attempts,
            final_evaluation=effective_eval,
            artifacts_dir=art_dir or workspace_dir,
            metrics=cumulative_metrics,
        )
        if art_dir:
            self._record_final_summary(art_dir, False, self.config.attempts, run_res)
        return run_res
