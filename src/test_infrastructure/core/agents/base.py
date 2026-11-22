from __future__ import annotations

import abc
import logging
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import IO, override

from pydantic import BaseModel, ConfigDict

from test_infrastructure.core.process import describe_timeout, run_process_isolated
from test_infrastructure.core.telemetry import AttemptTelemetry

logger = logging.getLogger(__name__)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

AgentMetrics = AttemptTelemetry


def _describe_command(cmd: Sequence[str], max_len: int = 80) -> str:
    """Render argv eliding long prompt arguments for concise logging."""
    parts = []
    for arg in cmd:
        if "\n" in arg or len(arg) > max_len:
            parts.append(f"<{len(arg)} chars>")
        else:
            parts.append(arg)
    return " ".join(parts)


class AgentExecutionResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    success: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    error_message: str = ""


class AgentBinary(abc.ABC):
    """Abstract base class for coding agent binary execution."""

    @property
    @abc.abstractmethod
    def name(self) -> str: ...

    @abc.abstractmethod
    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float,
        *,
        transcript: Path | None = None,
    ) -> AgentExecutionResult:
        """Invoke the agent against `workspace_dir` and return the completed run.

        With `transcript`, the agent's stdout is written there as it arrives.
        """

    @abc.abstractmethod
    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]: ...

    @abc.abstractmethod
    def summarise_events(self, stdout: str) -> str: ...

    @abc.abstractmethod
    def setup_workspace(self, workspace_dir: Path) -> None: ...

    @abc.abstractmethod
    def teardown_workspace(self, workspace_dir: Path) -> None: ...


def _read_back(stream: IO[str] | None) -> str | None:
    """What the agent wrote to the transcript, or None without one."""
    if stream is None:
        return None
    stream.seek(0)
    return stream.read()


def run_agent_subprocess(
    cmd: list[str],
    workspace_dir: Path,
    agent_name: str,
    timeout_s: float,
    env: dict[str, str] | None = None,
    summarizer: Callable[[str], str] | None = None,
    transcript: Path | None = None,
) -> AgentExecutionResult:
    """Execute an agent subprocess command with timeout and error handling.

    With `transcript`, the agent's output is written straight into that file as it
    goes, so it can be followed live and survives if we are killed; the result
    still carries it, read back once the process has ended.
    """
    workspace_dir = workspace_dir.resolve()
    logger.info(
        "Executing %s agent in %s: %s",
        agent_name,
        workspace_dir,
        _describe_command(cmd),
    )
    start_time = time.monotonic()
    with ExitStack() as stack:
        stream: IO[str] | None = None
        if transcript is not None:
            transcript.parent.mkdir(parents=True, exist_ok=True)
            stream = stack.enter_context(
                transcript.open("w+", encoding="utf-8", errors="replace")
            )
        try:
            res = run_process_isolated(
                cmd,
                cwd=workspace_dir,
                env=env,
                stdout=stream if stream is not None else subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout_s=timeout_s,
                check=False,
            )
            duration = time.monotonic() - start_time
            stdout = _read_back(stream)
            if stdout is None:
                stdout = res.stdout or ""
            success = res.returncode == 0
            if summarizer is not None:
                summary = summarizer(stdout)
                if summary:
                    logger.info("%s summary: %s", agent_name, summary)
            return AgentExecutionResult(
                success=success,
                exit_code=res.returncode,
                stdout=stdout,
                stderr="",
                duration_s=duration,
                error_message="" if success else f"Exit code {res.returncode}",
            )
        except subprocess.TimeoutExpired as e:
            duration = time.monotonic() - start_time
            reason = describe_timeout(e, f"{agent_name} agent execution")
            logger.error("%s", reason)
            stdout = _read_back(stream)
            if stdout is None:
                raw_out = e.stdout
                stdout = (
                    raw_out.decode() if isinstance(raw_out, bytes) else (raw_out or "")
                )
            return AgentExecutionResult(
                success=False,
                exit_code=-1,
                stdout=stdout,
                stderr="",
                duration_s=duration,
                error_message=reason,
            )
        except Exception as e:
            duration = time.monotonic() - start_time
            logger.error("Failed to spawn %s agent binary: %s", agent_name, e)
            return AgentExecutionResult(
                success=False,
                exit_code=-1,
                stdout=_read_back(stream) or "",
                stderr=str(e),
                duration_s=duration,
                error_message=str(e),
            )


class BaseAgentBinary(AgentBinary):
    """Abstract base class for coding agents managing prompt lifecycle."""

    @property
    @abc.abstractmethod
    @override
    def name(self) -> str:
        """Display name of the coding agent."""

    @override
    def setup_workspace(self, workspace_dir: Path) -> None:
        """Hook for agent-specific workspace configuration (e.g. sandbox configs)."""
        del workspace_dir

    @override
    def teardown_workspace(self, workspace_dir: Path) -> None:
        """Hook for agent-specific workspace teardown (e.g. purging sandbox configs)."""
        del workspace_dir

    def get_environment(self, workspace_dir: Path) -> dict[str, str] | None:
        """Hook for agent-specific process environment variables."""
        del workspace_dir
        return None

    @abc.abstractmethod
    def build_command(
        self,
        workspace_dir: Path,
        prompt_file: Path,
    ) -> list[str]:
        """Construct the CLI argument list for invocation."""

    @abc.abstractmethod
    @override
    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]:
        """Parse raw agent output into a human-readable log and telemetry."""

    @abc.abstractmethod
    @override
    def summarise_events(self, stdout: str) -> str:
        """Condense event stream into a one-line summary."""

    @override
    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float,
        *,
        transcript: Path | None = None,
    ) -> AgentExecutionResult:
        """Write prompt to workspace file, configure environment, and run agent."""
        self.setup_workspace(workspace_dir)
        env = self.get_environment(workspace_dir)
        prompt_file = workspace_dir / ".agent_prompt.md"
        try:
            prompt_file.write_text(prompt, encoding="utf-8")
            cmd = self.build_command(workspace_dir, prompt_file)
            return run_agent_subprocess(
                cmd,
                workspace_dir,
                self.name,
                timeout_s,
                env=env,
                summarizer=self.summarise_events,
                transcript=transcript,
            )
        finally:
            prompt_file.unlink(missing_ok=True)
