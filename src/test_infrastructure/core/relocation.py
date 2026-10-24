from __future__ import annotations

import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path

from test_infrastructure.core.models import EvaluationResult, VerificationRun
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.core.render import render_verification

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
        return render_verification(
            VerificationRun(kind="relocation", result=evaluation)
        )
