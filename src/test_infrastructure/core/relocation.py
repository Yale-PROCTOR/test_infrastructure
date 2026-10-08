from __future__ import annotations

import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.protocols import TestGenStrategy

logger = logging.getLogger(__name__)


class RelocationVerifier:
    """Verifies that a test suite remains passing when relocated to a new directory."""

    @classmethod
    def clone_workspace(cls, source: Path, target: Path) -> None:
        """Fast workspace cloning using hardlinks to eliminate copying overhead."""
        target.mkdir(parents=True, exist_ok=True)

        # Fast path: GNU cp -al (preserves symlinks, hardlinks regular files)
        try:
            res = subprocess.run(
                ["cp", "-al", f"{source}/.", str(target)],
                check=False,
                capture_output=True,
            )
            if res.returncode == 0:
                return
        except Exception as e:
            logger.debug("cp -al failed, falling back to python linker: %s", e)

        # Fallback: traverse directory tree and hardlink or copy files
        for root, dirs, files in os.walk(source):
            rel_root = Path(root).relative_to(source)
            dest_dir = target / rel_root
            dest_dir.mkdir(parents=True, exist_ok=True)

            for item in dirs:
                src_item = Path(root) / item
                if src_item.is_symlink():
                    dest_sym = dest_dir / item
                    link_target = src_item.readlink()
                    dest_sym.symlink_to(link_target)

            for file in files:
                src_file = Path(root) / file
                dest_file = dest_dir / file
                if src_file.is_symlink():
                    link_target = src_file.readlink()
                    dest_file.symlink_to(link_target)
                else:
                    try:
                        os.link(src_file, dest_file)
                    except OSError:
                        shutil.copy2(src_file, dest_file)

    @classmethod
    def verify_relocation(
        cls,
        workspace_dir: Path,
        strategy: TestGenStrategy,
        timeout_s: float,
    ) -> tuple[bool, EvaluationResult, str | None]:
        """Clones workspace to sibling directory, evaluates, and returns status.

        Returns:
            (passed, evaluation_result, failure_summary)
        """
        temp_name = f".verify_relocation_{uuid.uuid4().hex[:8]}"
        clone_dir = workspace_dir.parent / temp_name

        try:
            cls.clone_workspace(workspace_dir, clone_dir)
            logger.info(
                "Verifying test relocatability in isolated clone: %s", clone_dir
            )
            eval_res = strategy.evaluate(clone_dir, timeout_s=timeout_s)

            if (
                eval_res.passed
                and eval_res.failures_count == 0
                and eval_res.errors_count == 0
            ):
                return True, eval_res, None

            # Relocation verification failed
            feedback = cls.format_relocation_feedback(eval_res)
            return False, eval_res, feedback
        finally:
            shutil.rmtree(clone_dir, ignore_errors=True)

    @classmethod
    def format_relocation_feedback(cls, evaluation: EvaluationResult) -> str:
        """Formats actionable feedback for coding agent when relocation fails."""
        lines = [
            "### Relocation Verification FAILED",
            (
                "The test suite passed in the current workspace, but failed when "
                "relocated to an isolated path."
            ),
            (
                "This indicates that test oracles or harnesses contain hardcoded "
                "absolute filesystem paths, working directory paths (pwd), or "
                "binary path invocations (argv[0])."
            ),
            "",
            "To resolve this:",
            "1. Inspect the failing test case differences below.",
            (
                "2. If the failure is due to a path or usage message containing the "
                'binary name or directory, set `"is_regex": true` in the vector and '
                "replace the hardcoded path with a wildcard (e.g. `\\S+` or `.*`)."
            ),
            "3. Ensure tests do not assert on literal absolute paths.",
            "",
            "Failing Details in Relocated Workspace:",
            evaluation.summary,
        ]
        if evaluation.failing_testcases:
            lines.append("\nFailing Testcases:")
            for tc in evaluation.failing_testcases:
                name = tc.get("name", "unknown")
                diff = tc.get("diff") or tc.get("message") or ""
                lines.append(f"- Test `{name}`:\n```text\n{diff}\n```")

        return "\n".join(lines)
