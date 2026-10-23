from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, TextIO

logger = logging.getLogger(__name__)

DEFAULT_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s"


def setup_logging(
    level: int | str = logging.INFO,
    stream: TextIO | None = None,
    fmt: str = DEFAULT_LOG_FORMAT,
    *,
    force: bool = True,
) -> None:
    """Configure Python logging with a standard format and destination."""
    logging.basicConfig(
        level=level,
        format=fmt,
        stream=stream,
        force=force,
    )


@contextmanager
def redirect_streams(path: Path) -> Iterator[None]:
    """Point this process's stdout and stderr at `path` until the block ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    saved_fds = os.dup(1), os.dup(2)
    saved_streams = sys.stdout, sys.stderr

    with path.open("a", encoding="utf-8", buffering=1) as sink:
        saved_handler_streams: list[tuple[logging.StreamHandler[Any], Any]] = []
        for handler in logging.root.handlers:
            if isinstance(handler, logging.StreamHandler):
                saved_handler_streams.append((handler, handler.stream))
                handler.stream = sink
        try:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            sys.stdout = sys.stderr = sink
            yield
        finally:
            for handler, stream in saved_handler_streams:
                handler.stream = stream
            sys.stdout, sys.stderr = saved_streams
            sink.flush()
            os.dup2(saved_fds[0], 1)
            os.dup2(saved_fds[1], 2)
            os.close(saved_fds[0])
            os.close(saved_fds[1])


class WorkspaceError(RuntimeError):
    """Raised when a workspace or git operation fails."""


class WorkspaceManager:
    """Manages workspace staging and git transactional checkpoints/reverts."""

    @classmethod
    def _sanitize_nested_git_repos(cls, project_dir: Path) -> None:
        """Removes any nested `.git` directories or files inside the project tree.

        Git aborts with a fatal error on `git add -A` when encountering an
        uncommitted nested repository ('does not have a commit checked out')
        or creates broken embedded submodule links. Nested `.git` folders are
        never valid in a Rust crate tree and are either ephemeral test outputs
        or transient fixtures.
        """
        root_git = (project_dir / ".git").resolve()
        for p in list(project_dir.rglob(".git")):
            if p.resolve() == root_git:
                continue
            logger.info("Purging nested .git artifact at %s", p)
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
            parent = p.parent
            if parent != project_dir and parent.exists() and not any(parent.iterdir()):
                with suppress(OSError):
                    parent.rmdir()

    @staticmethod
    def _drop_borrowed_gitdir(project_dir: Path) -> None:
        """Remove a `.git` file that points at a repository living elsewhere."""
        git_path = project_dir / ".git"
        if git_path.is_file():
            git_path.unlink()
            logger.info("Dropped borrowed .git pointer file in %s", project_dir)

    @staticmethod
    def check_destination(target_dir: Path, overwrite: bool = True) -> None:
        """Verify the output destination is usable and not holding preexisting work."""
        target = target_dir.resolve()
        if target.exists() and any(target.iterdir()):
            if overwrite:
                shutil.rmtree(target)
            else:
                raise WorkspaceError(
                    f"Target directory already exists and is not empty: {target}"
                )

    @classmethod
    def stage_project(
        cls,
        source_dir: Path,
        target_dir: Path,
        overwrite: bool = True,
        skeleton_format: str = "json",
    ) -> Path:
        """Copies project to target directory, materialising symlinks.

        Ignores build and git artifacts.
        """
        source = source_dir.resolve()
        target = target_dir.resolve()

        if not source.exists() or not source.is_dir():
            raise WorkspaceError(
                f"Source directory does not exist or is not a directory: {source}"
            )

        cargo_toml = source / "Cargo.toml"
        if not cargo_toml.exists():
            raise WorkspaceError(f"No Cargo.toml found in source project: {source}")

        cls.check_destination(target, overwrite=overwrite)
        target.parent.mkdir(parents=True, exist_ok=True)

        def _ignore_patterns(path: str, names: list[str]) -> set[str]:
            ignored = set()
            for name in names:
                if name in {".git", "target", ".venv", "__pycache__"}:
                    ignored.add(name)
            return ignored

        shutil.copytree(
            source,
            target,
            symlinks=False,
            ignore=_ignore_patterns,
            dirs_exist_ok=True,
        )
        cls._drop_borrowed_gitdir(target)
        cls._sanitize_nested_git_repos(target)
        try:
            from test_infrastructure.core.skeleton import SkeletonExtractor

            SkeletonExtractor().write_skeleton(target, format=skeleton_format)
        except Exception as e:
            logger.warning("Failed to generate skeleton during project staging: %s", e)
        logger.debug("Staged project from %s to %s", source, target)
        return target

    @classmethod
    def ensure_skeleton(cls, project_dir: Path, format: str = "json") -> Path:
        """Ensures SKELETON files exist in project_dir, generating if absent."""
        from test_infrastructure.core.skeleton import (
            DEFAULT_SKELETON_JSON,
            DEFAULT_SKELETON_MD,
            SkeletonExtractor,
        )

        json_file = project_dir / DEFAULT_SKELETON_JSON
        md_file = project_dir / DEFAULT_SKELETON_MD

        needs_generation = (
            (format == "json" and not json_file.exists())
            or (format == "markdown" and not md_file.exists())
            or (format == "all" and (not json_file.exists() or not md_file.exists()))
        )

        if needs_generation:
            SkeletonExtractor().write_skeleton(project_dir, format=format)

        return json_file if json_file.exists() else md_file

    @staticmethod
    def _run_git_cmd(
        project_dir: Path,
        args: list[str],
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        cmd = ["git", *args]
        try:
            res = subprocess.run(
                cmd,
                cwd=project_dir,
                capture_output=True,
                text=True,
                check=check,
            )
        except subprocess.CalledProcessError as e:
            logger.error("Git command '%s' failed: %s", " ".join(cmd), e.stderr)
            raise WorkspaceError(
                f"Git command failed: {' '.join(cmd)}\n{e.stderr}"
            ) from e
        return res

    @classmethod
    def init_git(cls, project_dir: Path) -> None:
        """Initializes git repository if not already initialized."""
        project_dir = project_dir.resolve()
        cls._drop_borrowed_gitdir(project_dir)
        cls._sanitize_nested_git_repos(project_dir)
        git_dir = project_dir / ".git"

        if not git_dir.exists():
            cls._run_git_cmd(project_dir, ["init", "-b", "main"])

        # Configure local git user/email if not set
        cls._run_git_cmd(project_dir, ["config", "user.name", "TestGen Agent"])
        cls._run_git_cmd(project_dir, ["config", "user.email", "testgen@proctor.local"])

        cls.ensure_gitignore(project_dir)

    @classmethod
    def ensure_gitignore(cls, project_dir: Path) -> Path:
        """Ensure default ignore patterns (.profraw, target) exist in .gitignore."""
        gitignore = project_dir / ".gitignore"
        existing_ignore = (
            gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
        )
        candidates = [
            "/target",
            ".venv",
            "*.log",
            "__pycache__",
            ".testinfra",
            "*.profraw",
            "*.profdata",
        ]
        ignores_to_add = [c for c in candidates if c not in existing_ignore]
        if ignores_to_add:
            new_content = (
                existing_ignore.rstrip() + "\n" + "\n".join(ignores_to_add) + "\n"
            )
            gitignore.write_text(new_content.lstrip(), encoding="utf-8")
        return gitignore

    @classmethod
    def create_checkpoint(cls, project_dir: Path, message: str) -> str:
        """Stages all files and commits a checkpoint. Returns the commit hash."""
        project_dir = project_dir.resolve()
        cls.init_git(project_dir)

        cls._sanitize_nested_git_repos(project_dir)
        cls._run_git_cmd(project_dir, ["add", "-A"])
        # Check if there are changes to commit
        status_res = cls._run_git_cmd(project_dir, ["status", "--porcelain"])
        if status_res.stdout.strip():
            cls._run_git_cmd(project_dir, ["commit", "-m", message])
        else:
            # Check if HEAD exists, if not, create empty commit
            head_check = cls._run_git_cmd(
                project_dir, ["rev-parse", "--verify", "HEAD"], check=False
            )
            if head_check.returncode != 0:
                cls._run_cmd = cls._run_git_cmd(
                    project_dir, ["commit", "--allow-empty", "-m", message]
                )

        rev_res = cls._run_git_cmd(project_dir, ["rev-parse", "HEAD"])
        commit_hash = rev_res.stdout.strip()
        logger.debug("Created git checkpoint %s: %s", commit_hash[:8], message)
        return commit_hash

    @classmethod
    def revert_to_checkpoint(cls, project_dir: Path, commit_ish: str = "HEAD") -> None:
        """Hard resets workspace to a given commit and cleans untracked files."""
        project_dir = project_dir.resolve()
        logger.debug("Reverting workspace %s to %s", project_dir, commit_ish)
        cls._run_git_cmd(project_dir, ["reset", "--hard", commit_ish])
        cls._run_git_cmd(project_dir, ["clean", "-ffd"])
        cls._sanitize_nested_git_repos(project_dir)

    @classmethod
    def revert_files(
        cls, project_dir: Path, base_commit: str, files: list[str]
    ) -> None:
        """Revert specific files to base_commit and remove forbidden files."""
        project_dir = project_dir.resolve()
        for f in files:
            posix_path = Path(f).as_posix()
            res = cls._run_git_cmd(
                project_dir,
                ["checkout", base_commit, "--", posix_path],
                check=False,
            )
            if res.returncode != 0:
                # File did not exist in base_commit. Remove from working tree and index.
                target = project_dir / posix_path
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                elif target.is_file() or target.is_symlink():
                    target.unlink(missing_ok=True)
                cls._run_git_cmd(
                    project_dir, ["rm", "-f", "--cached", posix_path], check=False
                )
                # Clean up empty parent directories up to project_dir
                parent = target.parent
                while parent != project_dir and parent.exists():
                    try:
                        parent.rmdir()
                        parent = parent.parent
                    except OSError:
                        break

    @classmethod
    def get_diff(cls, project_dir: Path, base_commit: str = "HEAD~1") -> str:
        """Returns the diff against base_commit or HEAD."""
        project_dir = project_dir.resolve()
        res = cls._run_git_cmd(project_dir, ["diff", base_commit], check=False)
        return res.stdout

    @classmethod
    def get_modified_files(
        cls, project_dir: Path, base_commit: str = "HEAD"
    ) -> list[str]:
        """Returns relative file paths modified or added since base_commit."""
        project_dir = project_dir.resolve()
        files: set[str] = set()

        # 1. Changes between base_commit and current HEAD (committed by agent if any)
        res_committed = cls._run_git_cmd(
            project_dir, ["diff", "--name-only", base_commit, "HEAD"], check=False
        )
        if res_committed.stdout.strip():
            files.update(
                f.strip() for f in res_committed.stdout.splitlines() if f.strip()
            )

        # 2. Uncommitted changes in working tree relative to base_commit
        res_working = cls._run_git_cmd(
            project_dir, ["diff", "--name-only", base_commit], check=False
        )
        if res_working.stdout.strip():
            files.update(
                f.strip() for f in res_working.stdout.splitlines() if f.strip()
            )

        # 3. Untracked files
        res_untracked = cls._run_git_cmd(
            project_dir, ["ls-files", "--others", "--exclude-standard"], check=False
        )
        if res_untracked.stdout.strip():
            files.update(
                f.strip() for f in res_untracked.stdout.splitlines() if f.strip()
            )

        return sorted(files)

    @classmethod
    def write_runner_script(
        cls,
        project_dir: Path,
        auto_complete: bool = False,
        read_only: bool = False,
    ) -> Path:
        """Generate an executable .scripts/run_tests.sh script for the workspace."""
        scripts_dir = project_dir / ".scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        repo_root = Path(__file__).resolve().parents[3]
        flag = " --auto-complete" if auto_complete else ""
        content = f"""#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(dirname "$(realpath "${{BASH_SOURCE[0]}}")")"
PROJECT_DIR="$(realpath "$SCRIPT_DIR/..")"
TESTINFRA_REPO="${{PROCTOR_TESTINFRA_ROOT:-{repo_root}}}"

exec uv run --directory "$TESTINFRA_REPO" \\
    testinfra run --project-dir "$PROJECT_DIR"{flag} "$@"
"""
        runner_script = scripts_dir / "run_tests.sh"
        # If file is read-only from previous run, make it writable first to overwrite
        if runner_script.exists():
            runner_script.chmod(0o755)
        runner_script.write_text(content, encoding="utf-8")
        if read_only:
            runner_script.chmod(0o555)
        else:
            runner_script.chmod(0o755)
        logger.debug("Scaffolded %s", runner_script)
        return runner_script

    @classmethod
    def remove_runner_script(cls, project_dir: Path) -> None:
        """Removes .scripts/run_tests.sh and empty .scripts/ directory if present."""
        scripts_dir = project_dir / ".scripts"
        runner_script = scripts_dir / "run_tests.sh"
        if runner_script.exists():
            runner_script.unlink()
            logger.debug("Removed %s", runner_script)
        if scripts_dir.exists():
            with suppress(OSError):
                scripts_dir.rmdir()
