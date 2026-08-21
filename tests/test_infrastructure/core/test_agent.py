from __future__ import annotations

import sys
from pathlib import Path

import pytest

from test_infrastructure.core.agent import (
    ClaudeCodeAgent,
    FakeAgentBinary,
    OpenCodeAgent,
    get_agent,
    list_agents,
)


def test_fake_agent(tmp_path: Path) -> None:
    def write_file(ws: Path, prompt: str) -> None:
        (ws / "agent_output.txt").write_text(f"Prompt: {prompt}", encoding="utf-8")

    agent = FakeAgentBinary(action=write_file)
    res = agent.run(tmp_path, "Generate tests", timeout_s=10.0)

    assert res.success is True
    assert res.exit_code == 0
    content = (tmp_path / "agent_output.txt").read_text(encoding="utf-8")
    assert content == "Prompt: Generate tests"
    assert len(agent.invocations) == 1


def test_opencode_agent_build_command(tmp_path: Path) -> None:
    agent = OpenCodeAgent(
        binary="opencode",
        model="claude-3-5-sonnet",
        auto_approve=True,
    )
    cmd = agent.build_command("Generate test harness")
    assert cmd == [
        "opencode",
        "run",
        "--auto",
        "--model",
        "claude-3-5-sonnet",
        "Generate test harness",
    ]

    cmd_dir = agent.build_command("Generate test harness", workspace_dir=tmp_path)
    assert cmd_dir == [
        "opencode",
        "run",
        "--auto",
        "--dir",
        str(tmp_path.resolve()),
        "--model",
        "claude-3-5-sonnet",
        "Generate test harness",
    ]


def test_claude_code_agent_build_command() -> None:
    agent = ClaudeCodeAgent(
        binary="claude",
        model="claude-3-7-sonnet",
        danger_skip_permissions=True,
    )
    cmd = agent.build_command("Generate test harness")
    assert cmd == [
        "claude",
        "-p",
        "Generate test harness",
        "--dangerously-skip-permissions",
        "--model",
        "claude-3-7-sonnet",
    ]


def test_agent_command_execution(tmp_path: Path) -> None:
    from test_infrastructure.core.agent import _run_agent_command

    cmd = [
        sys.executable,
        "-c",
        "import sys; print(f'Executed: {sys.argv[-1]}')",
        "my_prompt",
    ]
    res = _run_agent_command(cmd, tmp_path, "TestAgent", timeout_s=10.0)
    assert res.success is True
    assert res.exit_code == 0
    assert "Executed: my_prompt" in res.stdout


def test_agent_command_timeout(tmp_path: Path) -> None:
    from test_infrastructure.core.agent import _run_agent_command

    cmd = [sys.executable, "-c", "import time; time.sleep(2)"]
    res = _run_agent_command(cmd, tmp_path, "TestAgent", timeout_s=0.2)
    assert res.success is False
    assert "Timeout" in res.error_message


def test_get_agent_factory() -> None:
    assert "opencode" in list_agents()
    assert "claude-code" in list_agents()
    assert "fake" in list_agents()

    opencode = get_agent("opencode")
    assert isinstance(opencode, OpenCodeAgent)

    claude = get_agent("claude-code")
    assert isinstance(claude, ClaudeCodeAgent)

    fake = get_agent("fake")
    assert isinstance(fake, FakeAgentBinary)

    with pytest.raises(ValueError, match="Unknown coding agent 'unknown'"):
        get_agent("unknown")
