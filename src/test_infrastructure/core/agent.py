from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

logger = logging.getLogger(__name__)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_MAX_NOTES = 3
_NOTE_LENGTH = 200


def summarise_events(output: str) -> str:
    """Condense an agent's JSON event stream into one line for the log."""
    tools: list[str] = []
    notes: list[str] = []
    events = 0

    for line in output.splitlines():
        stripped = _ANSI.sub("", line).strip()
        if not stripped:
            continue
        if not stripped.startswith("{"):
            notes.append(stripped[:_NOTE_LENGTH])
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        events += 1
        part = event.get("part")
        if isinstance(part, dict) and part.get("tool"):
            tools.append(str(part["tool"]))

    if not events:
        return ""

    named = ", ".join(dict.fromkeys(tools))
    return "; ".join(
        [
            f"{len(tools)} tool call(s){f': {named}' if named else ''}",
            *notes[:_MAX_NOTES],
        ]
    )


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


class AgentBinary(Protocol):
    """Protocol for coding agent binary execution."""

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float,
    ) -> AgentExecutionResult: ...


def _run_agent_command(
    cmd: list[str],
    workspace_dir: Path,
    agent_name: str,
    timeout_s: float,
) -> AgentExecutionResult:
    """Execute an agent subprocess command with timeout and error handling."""
    workspace_dir = workspace_dir.resolve()
    logger.info(
        "Executing %s agent in %s: %s",
        agent_name,
        workspace_dir,
        _describe_command(cmd),
    )
    start_time = time.monotonic()
    try:
        res = subprocess.run(
            cmd,
            cwd=workspace_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        duration = time.monotonic() - start_time
        success = res.returncode == 0
        summary = summarise_events(res.stdout)
        if summary:
            logger.info("%s summary: %s", agent_name, summary)
        return AgentExecutionResult(
            success=success,
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr="",
            duration_s=duration,
            error_message="" if success else f"Exit code {res.returncode}",
        )
    except subprocess.TimeoutExpired as e:
        duration = time.monotonic() - start_time
        logger.error(
            "%s agent execution timed out after %.1f seconds",
            agent_name,
            timeout_s,
        )
        raw_out = e.stdout
        stdout = raw_out.decode() if isinstance(raw_out, bytes) else (raw_out or "")
        return AgentExecutionResult(
            success=False,
            exit_code=-1,
            stdout=stdout,
            stderr="",
            duration_s=duration,
            error_message=f"Timeout after {timeout_s}s",
        )
    except Exception as e:
        duration = time.monotonic() - start_time
        logger.error("Failed to spawn %s agent binary: %s", agent_name, e)
        return AgentExecutionResult(
            success=False,
            exit_code=-1,
            stdout="",
            stderr=str(e),
            duration_s=duration,
            error_message=str(e),
        )


class OpenCodeAgent:
    """Coding agent driver for OpenCode CLI."""

    def __init__(
        self,
        binary: str = "opencode",
        model: str | None = None,
        auto_approve: bool = True,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary = binary
        self.model = model
        self.auto_approve = auto_approve
        self.extra_args = extra_args or []

    def build_command(
        self, prompt: str, workspace_dir: Path | None = None
    ) -> list[str]:
        cmd = [self.binary, "run", prompt, "--format", "json"]
        if workspace_dir is not None:
            cmd.extend(["--dir", str(workspace_dir.resolve())])
        if self.model:
            cmd.extend(["--model", self.model])
        cmd.extend(self.extra_args)
        return cmd

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float,
    ) -> AgentExecutionResult:
        cmd = self.build_command(prompt, workspace_dir=workspace_dir)
        return _run_agent_command(cmd, workspace_dir, "OpenCode", timeout_s)


class ClaudeCodeAgent:
    """Coding agent driver for Claude Code CLI."""

    def __init__(
        self,
        binary: str = "claude",
        model: str | None = None,
        danger_skip_permissions: bool = True,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary = binary
        self.model = model
        self.danger_skip_permissions = danger_skip_permissions
        self.extra_args = extra_args or []

    def build_command(self, prompt: str) -> list[str]:
        cmd = [self.binary, "-p", prompt]
        if self.danger_skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        if self.model:
            cmd.extend(["--model", self.model])
        cmd.extend(self.extra_args)
        return cmd

    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float,
    ) -> AgentExecutionResult:
        cmd = self.build_command(prompt)
        return _run_agent_command(cmd, workspace_dir, "ClaudeCode", timeout_s)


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
        timeout_s: float,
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


def _claude_code(model: str | None = None, **kwargs: Any) -> ClaudeCodeAgent:
    return ClaudeCodeAgent(model=model, **kwargs)


def _opencode(model: str | None = None, **kwargs: Any) -> OpenCodeAgent:
    return OpenCodeAgent(model=model, **kwargs)


def _fake(model: str | None = None, **kwargs: Any) -> FakeAgentBinary:
    del model
    return FakeAgentBinary(**kwargs)


AGENT_REGISTRY: dict[str, Callable[..., AgentBinary]] = {
    "opencode": _opencode,
    "claude-code": _claude_code,
    "fake": _fake,
}


def get_agent(name: str, model: str | None = None, **kwargs: Any) -> AgentBinary:
    """Retrieve and instantiate an agent driver by name."""
    key = name.lower()
    factory = AGENT_REGISTRY.get(key)
    if factory is None:
        available = list_agents()
        raise ValueError(f"Unknown coding agent '{name}'. Available: {available}")
    return factory(model=model, **kwargs)


def list_agents() -> list[str]:
    """Return sorted list of supported agent driver names."""
    return sorted(AGENT_REGISTRY.keys())
