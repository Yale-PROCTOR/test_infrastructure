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

from test_infrastructure.core.telemetry import AttemptTelemetry

logger = logging.getLogger(__name__)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_MAX_NOTES = 3
_NOTE_LENGTH = 200

AgentMetrics = AttemptTelemetry


def render_and_extract_trajectory(output: str) -> tuple[str, AttemptTelemetry]:
    """Parse raw agent output into a rendered log and telemetry."""
    rendered_parts: list[str] = []
    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    peak_context_tokens = 0
    cached_read_tokens = 0
    cached_write_tokens = 0
    reasoning_tokens = 0
    agent_steps_count = 0
    compaction_invoked = False
    total_cost = 0.0
    tool_counts: dict[str, int] = {}
    tool_errors_count = 0
    tool_time_s = 0.0
    files_modified: set[str] = set()
    is_jsonl = False

    for line in output.splitlines():
        stripped = _ANSI.sub("", line).strip()
        if not stripped:
            continue
        if not stripped.startswith("{"):
            rendered_parts.append(stripped)
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            rendered_parts.append(stripped)
            continue

        is_jsonl = True
        event_type = event.get("type")
        part = event.get("part", {})
        if not isinstance(part, dict):
            part = {}

        if event_type in ("compact", "compaction") or part.get("type") in (
            "compact",
            "compaction",
        ):
            compaction_invoked = True

        if event_type == "tool_use" or part.get("type") == "tool":
            tool_name = str(part.get("tool") or "tool")
            tool_counts[tool_name] = tool_counts.get(tool_name, 0) + 1
            state = part.get("state", {})
            tool_input = state.get("input", {}) if isinstance(state, dict) else {}
            tool_output = state.get("output", "") if isinstance(state, dict) else ""

            if isinstance(state, dict):
                if state.get("status") == "error" or state.get("error"):
                    tool_errors_count += 1
                time_info = state.get("time", {})
                if isinstance(time_info, dict):
                    t_start = time_info.get("start")
                    t_end = time_info.get("end")
                    if isinstance(t_start, (int, float)) and isinstance(
                        t_end, (int, float)
                    ):
                        tool_time_s += max(0.0, (t_end - t_start) / 1000.0)

            if tool_name in ("write", "edit", "create", "replace") and isinstance(
                tool_input, dict
            ):
                fpath = (
                    tool_input.get("filePath")
                    or tool_input.get("path")
                    or tool_input.get("file")
                    or tool_input.get("TargetFile")
                )
                if fpath:
                    files_modified.add(str(fpath))

            rendered_parts.append(f"\n[Tool Call: {tool_name}]")
            if isinstance(tool_input, dict) and tool_input:
                for k, v in tool_input.items():
                    val_str = str(v)
                    if len(val_str) > 1000:
                        val_str = val_str[:1000] + "... [truncated]"
                    rendered_parts.append(f"  {k}: {val_str}")
            if tool_output:
                out_str = str(tool_output).strip()
                if len(out_str) > 2000:
                    out_str = out_str[:2000] + "... [truncated]"
                rendered_parts.append(f"Output:\n{out_str}")

        elif event_type == "text" or part.get("type") == "text":
            text = part.get("text", "").strip()
            if text:
                rendered_parts.append(f"\n[Assistant]:\n{text}")

        elif event_type == "step_finish" or part.get("type") == "step-finish":
            agent_steps_count += 1
            tokens = part.get("tokens", {})
            if isinstance(tokens, dict):
                total_input_tokens += tokens.get("input", 0)
                total_output_tokens += tokens.get("output", 0)
                step_total = tokens.get("total", 0)
                total_tokens += step_total
                peak_context_tokens = max(peak_context_tokens, step_total)
                reasoning_tokens += tokens.get("reasoning", 0)
                cache = tokens.get("cache", {})
                if isinstance(cache, dict):
                    cached_read_tokens += cache.get("read", 0)
                    cached_write_tokens += cache.get("write", 0)
            total_cost += float(part.get("cost", 0.0) or 0.0)

    if is_jsonl:
        tools_summary = ", ".join(f"{k}: {v}" for k, v in sorted(tool_counts.items()))
        header = [
            "=" * 80,
            "Agent Trajectory Summary:",
            (
                f"  - Total Tool Calls: {sum(tool_counts.values())} "
                f"({tools_summary or 'none'})"
            ),
            f"  - Agent Steps: {agent_steps_count}",
            (
                f"  - Tokens: total={total_tokens}, input={total_input_tokens}, "
                f"output={total_output_tokens}, peak_context={peak_context_tokens}"
            ),
            (
                f"  - Cache: read={cached_read_tokens}, write={cached_write_tokens}, "
                f"reasoning={reasoning_tokens}"
            ),
            f"  - Compaction: {'yes' if compaction_invoked else 'no'}",
            f"  - Cost USD: ${total_cost:.4f}",
            "=" * 80,
            "",
        ]
        rendered_text = "\n".join(header) + "\n".join(rendered_parts)
    else:
        rendered_text = output

    metrics = AttemptTelemetry(
        total_tokens=total_tokens,
        input_tokens=total_input_tokens,
        output_tokens=total_output_tokens,
        peak_context_tokens=peak_context_tokens,
        cached_read_tokens=cached_read_tokens,
        cached_write_tokens=cached_write_tokens,
        reasoning_tokens=reasoning_tokens,
        agent_steps_count=agent_steps_count,
        compaction_invoked=compaction_invoked,
        cost_usd=total_cost,
        tool_calls_count=sum(tool_counts.values()),
        tool_calls_breakdown=tool_counts,
        tool_errors_count=tool_errors_count,
        tool_time_s=round(tool_time_s, 3),
        files_modified=sorted(files_modified),
    )
    return rendered_text, metrics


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

    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]:
        """Parse raw agent output into a human-readable log and metrics."""
        ...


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


_OPENCODE_SANDBOX_CONFIG = """{
  "$schema": "https://opencode.ai/config.json",
  "permission": {
    "*": "allow",
    "external_directory": {
      "*": "deny",
      "/tmp/**": "allow"
    }
  }
}
"""


def _ensure_opencode_config(workspace_dir: Path) -> None:
    config_file = workspace_dir / "opencode.json"
    dot_config = workspace_dir / ".opencode.json"
    if not config_file.exists() and not dot_config.exists():
        config_file.write_text(_OPENCODE_SANDBOX_CONFIG, encoding="utf-8")


class OpenCodeAgent:
    """Coding agent driver for OpenCode CLI."""

    def __init__(
        self,
        binary: str = "opencode",
        model: str | None = None,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary = binary
        self.model = model
        self.extra_args = extra_args or []

    def build_command(
        self,
        prompt_file: Path,
        workspace_dir: Path | None = None,
    ) -> list[str]:
        cmd = [
            self.binary,
            "run",
            "Please follow all instructions in the attached prompt file.",
            "-f",
            str(prompt_file.resolve()),
            "--format",
            "json",
        ]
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
        _ensure_opencode_config(workspace_dir)
        prompt_file = workspace_dir / ".agent_prompt.md"
        try:
            prompt_file.write_text(prompt, encoding="utf-8")
            cmd = self.build_command(prompt_file, workspace_dir=workspace_dir)
            return _run_agent_command(cmd, workspace_dir, "OpenCode", timeout_s)
        finally:
            prompt_file.unlink(missing_ok=True)

    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]:
        """Parse OpenCode JSON event stream into readable log and metrics."""
        return render_and_extract_trajectory(stdout)


class ClaudeCodeAgent:
    """Coding agent driver for Claude Code CLI."""

    def __init__(
        self,
        binary: str = "claude",
        model: str | None = None,
        extra_args: list[str] | None = None,
    ) -> None:
        self.binary = binary
        self.model = model
        self.extra_args = extra_args or []

    def build_command(self, prompt: str) -> list[str]:
        cmd = [self.binary, "-p", prompt]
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

    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]:
        """Parse Claude Code output stream into readable log and metrics."""
        return render_and_extract_trajectory(stdout)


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

    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]:
        """Parse fake agent output into readable log and metrics."""
        return stdout, AgentMetrics()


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
