from __future__ import annotations

import logging
from pathlib import Path

from testgen_agent.core.agent import AgentBinary
from testgen_agent.core.models import TestGenConfig, TestGenRunResult
from testgen_agent.core.protocols import TestGenStrategy
from testgen_agent.core.workspace import WorkspaceManager

logger = logging.getLogger("testgen_agent.core.loop")


class ConvergenceLoop:
    """Orchestrates iterative test generation until tests converge or budget ends."""

    def __init__(
        self,
        strategy: TestGenStrategy,
        agent: AgentBinary,
        config: TestGenConfig,
        revert_on_failure: bool = False,
    ) -> None:
        self.strategy = strategy
        self.agent = agent
        self.config = config
        self.revert_on_failure = revert_on_failure

    def run(
        self,
        workspace_dir: Path,
        initial_assets: Path | None = None,
    ) -> TestGenRunResult:
        workspace_dir = workspace_dir.resolve()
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
            return TestGenRunResult(
                success=True,
                strategy_name=self.strategy.name,
                iterations=0,
                final_evaluation=eval_result,
                artifacts_dir=workspace_dir,
            )

        # 4. Iterative refinement loop
        for attempt in range(1, self.config.attempts + 1):
            logger.info(
                "Beginning test generation attempt %d/%d",
                attempt,
                self.config.attempts,
            )
            prompt = self.strategy.build_prompt(workspace_dir, eval_result, attempt)

            agent_result = self.agent.run(
                workspace_dir=workspace_dir,
                prompt=prompt,
                timeout_s=self.config.timeout_s,
            )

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

            if self.strategy.is_converged(
                eval_result, min_coverage=self.config.min_coverage
            ):
                logger.info("Test suite converged on attempt %d!", attempt)
                WorkspaceManager.create_checkpoint(
                    workspace_dir, f"testgen: attempt {attempt} converged"
                )
                return TestGenRunResult(
                    success=True,
                    strategy_name=self.strategy.name,
                    iterations=attempt,
                    final_evaluation=eval_result,
                    artifacts_dir=workspace_dir,
                )

            logger.warning(
                "Attempt %d did not converge. Failures: %d, Errors: %d, "
                "Compiler Errors: %d",
                attempt,
                eval_result.failures_count,
                eval_result.errors_count,
                len(eval_result.compiler_errors),
            )

            if self.revert_on_failure:
                logger.info(
                    "Rolling back workspace to checkpoint before attempt %d",
                    attempt,
                )
                WorkspaceManager.revert_to_checkpoint(
                    workspace_dir, checkpoint_before_attempts
                )
            else:
                WorkspaceManager.create_checkpoint(
                    workspace_dir, f"testgen: attempt {attempt} failed"
                )

        logger.error(
            "Exhausted all %d attempts without convergence.",
            self.config.attempts,
        )
        return TestGenRunResult(
            success=False,
            strategy_name=self.strategy.name,
            iterations=self.config.attempts,
            final_evaluation=eval_result,
            artifacts_dir=workspace_dir,
        )
