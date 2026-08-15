from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

logger = logging.getLogger("testgen_agent.core.agent")


class AgentExecutionResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    __test__ = False

    success: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    error_message: str = ""


class AgentBinary(Protocol):
    """Protocol for coding agent binary execution."""

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float = 300.0,
    ) -> AgentExecutionResult: ...


class CliAgentBinary:
    """Invokes an external coding agent CLI (e.g. OpenCode, Claude)."""

    def __init__(
        self,
        binary: str = "opencode",
        args: list[str] | None = None,
    ) -> None:
        self.binary = binary
        # Default OpenCode invocation format is `opencode run "<prompt>"`
        self.args = args if args is not None else ["run", "{prompt}"]

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float = 300.0,
    ) -> AgentExecutionResult:
        workspace_dir = workspace_dir.resolve()
        cmd = [self.binary]
        for arg in self.args:
            if "{prompt}" in arg:
                cmd.append(arg.replace("{prompt}", prompt))
            else:
                cmd.append(arg)

        logger.info("Executing agent command in %s: %s", workspace_dir, self.binary)
        start_time = time.monotonic()
        try:
            res = subprocess.run(
                cmd,
                cwd=workspace_dir,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            duration = time.monotonic() - start_time
            success = res.returncode == 0
            return AgentExecutionResult(
                success=success,
                exit_code=res.returncode,
                stdout=res.stdout,
                stderr=res.stderr,
                duration_s=duration,
                error_message="" if success else f"Exit code {res.returncode}",
            )
        except subprocess.TimeoutExpired as e:
            duration = time.monotonic() - start_time
            logger.error("Agent execution timed out after %.1f seconds", timeout_s)
            raw_out = e.stdout
            raw_err = e.stderr
            stdout = raw_out.decode() if isinstance(raw_out, bytes) else (raw_out or "")
            stderr = raw_err.decode() if isinstance(raw_err, bytes) else (raw_err or "")
            return AgentExecutionResult(
                success=False,
                exit_code=-1,
                stdout=stdout,
                stderr=stderr,
                duration_s=duration,
                error_message=f"Timeout after {timeout_s}s",
            )
        except Exception as e:
            duration = time.monotonic() - start_time
            logger.error("Failed to spawn agent binary: %s", e)
            return AgentExecutionResult(
                success=False,
                exit_code=-1,
                stdout="",
                stderr=str(e),
                duration_s=duration,
                error_message=str(e),
            )


class FakeAgentBinary:
    """Deterministic agent stand-in for testing."""

    def __init__(
        self,
        action: Callable[[Path, str], None] | None = None,
        success: bool = True,
        exit_code: int = 0,
        output_text: str = "Fake agent ran",
    ) -> None:
        self.action = action
        self.success = success
        self.exit_code = exit_code
        self.output_text = output_text
        self.invocations: list[tuple[Path, str]] = []

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float = 300.0,
    ) -> AgentExecutionResult:
        self.invocations.append((workspace_dir, prompt))
        if self.action is not None:
            self.action(workspace_dir, prompt)

        return AgentExecutionResult(
            success=self.success,
            exit_code=self.exit_code,
            stdout=self.output_text,
            stderr="",
            duration_s=0.01,
        )
