from __future__ import annotations

from pathlib import Path

from test_infrastructure.core.agents.opencode import OpenCodeAgent


def test_opencode_agent_build_command(tmp_path: Path) -> None:
    agent = OpenCodeAgent(
        binary="opencode",
        model="model",
    )
    prompt_file = tmp_path / ".agent_prompt.md"
    cmd = agent.build_command(tmp_path, prompt_file)
    assert cmd == [
        "opencode",
        "run",
        "Please follow all instructions in the attached prompt file.",
        "-f",
        str(prompt_file.resolve()),
        "--pure",
        "--format",
        "json",
        "--thinking",
        "--dir",
        str(tmp_path.resolve()),
        "--model",
        "model",
    ]


def test_ensure_opencode_config(tmp_path: Path) -> None:
    OpenCodeAgent.ensure_config(tmp_path)
    config_file = tmp_path / "opencode.json"
    assert config_file.exists()
    content = config_file.read_text(encoding="utf-8")
    assert '"/tmp/**": "allow"' in content
    assert '"*": "deny"' in content
    assert '"rust": {"disabled": true}' in content or '"rust": {\n' in content
    assert '"rust-analyzer"' in content
    assert '"python"' in content
    assert '"pyright"' in content
    assert '"pylsp"' in content
    assert '"ruff"' in content
    assert '"ty"' in content


def test_opencode_reasoning_is_rendered_in_order() -> None:
    stream = (
        '{"type": "step_start", "part": {"type": "step-start"}}\n'
        '{"type": "reasoning", "part": {"type": "reasoning", '
        '"text": "The writes alias the reads."}}\n'
        '{"type": "tool_use", "part": {"type": "tool", "tool": "bash", '
        '"state": {"status": "completed", "input": {"command": "cargo test"}}}}\n'
        '{"type": "reasoning", "part": {"type": "reasoning", "text": "  "}}\n'
        '{"type": "text", "part": {"type": "text", "text": "Done."}}\n'
    )

    rendered, _ = OpenCodeAgent.parse_opencode_trajectory(stream)

    reasoning = rendered.index("[Reasoning]:\nThe writes alias the reads.")
    assert reasoning < rendered.index("[Tool Call: bash]")
    assert rendered.index("[Tool Call: bash]") < rendered.index("[Assistant]:\nDone.")
    assert rendered.count("[Reasoning]:") == 1


def test_opencode_trajectory_parser() -> None:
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

    rendered, metrics = OpenCodeAgent.parse_opencode_trajectory(sample_jsonl)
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

    summary = OpenCodeAgent.summarise_opencode_events(sample_jsonl)
    assert "1 tool call(s): bash" in summary


def test_opencode_teardown_workspace(tmp_path: Path) -> None:
    agent = OpenCodeAgent()
    agent.setup_workspace(tmp_path)
    assert (tmp_path / "opencode.json").exists()

    agent.teardown_workspace(tmp_path)
    assert not (tmp_path / "opencode.json").exists()
