from __future__ import annotations

from pathlib import Path

from test_infrastructure.core.agents.fake import FakeAgentBinary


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
    assert agent.name == "Fake"
    assert agent.build_command(tmp_path, tmp_path / "prompt.md") == [
        "fake-agent",
        str(tmp_path / "prompt.md"),
    ]
