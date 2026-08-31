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
        model="model",
    )
    prompt_file = tmp_path / "prompt.md"
    cmd = agent.build_command(prompt_file)
    assert cmd == [
        "opencode",
        "run",
        "Please follow all instructions in the attached prompt file.",
        "-f",
        str(prompt_file.resolve()),
        "--format",
        "json",
        "--model",
        "model",
    ]

    cmd_dir = agent.build_command(prompt_file, workspace_dir=tmp_path)
    assert cmd_dir == [
        "opencode",
        "run",
        "Please follow all instructions in the attached prompt file.",
        "-f",
        str(prompt_file.resolve()),
        "--format",
        "json",
        "--dir",
        str(tmp_path.resolve()),
        "--model",
        "model",
    ]


def test_ensure_opencode_config(tmp_path: Path) -> None:
    from test_infrastructure.core.agent import _ensure_opencode_config

    _ensure_opencode_config(tmp_path)
    config_file = tmp_path / "opencode.json"
    assert config_file.exists()
    content = config_file.read_text(encoding="utf-8")
    assert '"/tmp/**": "allow"' in content
    assert '"*": "deny"' in content


def test_claude_code_agent_build_command() -> None:
    agent = ClaudeCodeAgent(
        binary="claude",
        model="claude-3-7-sonnet",
    )
    cmd = agent.build_command("Generate test harness")
    assert cmd == [
        "claude",
        "-p",
        "Generate test harness",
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


def test_render_and_extract_trajectory() -> None:
    from test_infrastructure.core.agent import render_and_extract_trajectory

    sample_jsonl = (
        '{"type": "step_start", "part": {"type": "step-start"}}\n'
        '{"type": "text", "part": {"type": "text", '
        '"text": "I will run cargo test."}}\n'
        '{"type": "tool_use", "part": {"type": "tool", "tool": "bash", '
        '"state": {"status": "completed", "input": {"command": "cargo test"}, '
        '"output": "test result: ok"}}}\n'
        '{"type": "step_finish", "part": {"type": "step-finish", '
        '"tokens": {"total": 500, "input": 450, "output": 50, "reasoning": 10, '
        '"cache": {"read": 200, "write": 0}}, "cost": 0.005}}\n'
    )

    rendered, metrics = render_and_extract_trajectory(sample_jsonl)
    assert "[Tool Call: bash]" in rendered
    assert "command: cargo test" in rendered
    assert "test result: ok" in rendered
    assert "[Assistant]:" in rendered
    assert "I will run cargo test." in rendered
    assert "Agent Trajectory Summary:" in rendered

    assert metrics.total_tokens == 500
    assert metrics.input_tokens == 450
    assert metrics.output_tokens == 50
    assert metrics.peak_context_tokens == 500
    assert metrics.cached_read_tokens == 200
    assert metrics.reasoning_tokens == 10
    assert metrics.agent_steps_count == 1
    assert metrics.compaction_invoked is False
    assert metrics.cost_usd == 0.005
    assert metrics.tool_calls_count == 1
    assert metrics.tool_calls_breakdown == {"bash": 1}


def test_render_and_extract_trajectory_with_errors_and_edits() -> None:
    from test_infrastructure.core.agent import render_and_extract_trajectory

    sample_jsonl = (
        '{"type": "tool_use", "part": {"type": "tool", "tool": "edit", '
        '"state": {"status": "completed", "input": {"filePath": "tests/int_tests.rs"}, '
        '"time": {"start": 1000, "end": 2500}}}}\n'
        '{"type": "tool_use", "part": {"type": "tool", "tool": "bash", '
        '"state": {"status": "error", "error": "command failed", '
        '"input": {"command": "bad_cmd"}, '
        '"time": {"start": 3000, "end": 3500}}}}\n'
        '{"type": "compact", "part": {"type": "compact"}}\n'
        '{"type": "step_finish", "part": {"type": "step-finish", '
        '"tokens": {"total": 1200, "input": 1000, "output": 200}}}\n'
    )

    rendered, metrics = render_and_extract_trajectory(sample_jsonl)
    assert metrics.tool_calls_count == 2
    assert metrics.tool_calls_breakdown == {"edit": 1, "bash": 1}
    assert metrics.tool_errors_count == 1
    assert metrics.tool_time_s == 2.0  # (1500ms + 500ms) = 2.0s
    assert metrics.files_modified == ["tests/int_tests.rs"]
    assert metrics.compaction_invoked is True
    assert metrics.peak_context_tokens == 1200
