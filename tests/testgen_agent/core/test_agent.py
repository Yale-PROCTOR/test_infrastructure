from __future__ import annotations

import sys
from pathlib import Path

from testgen_agent.core.agent import CliAgentBinary, FakeAgentBinary


def test_fake_agent(tmp_path: Path) -> None:
    def write_file(ws: Path, prompt: str) -> None:
        (ws / "agent_output.txt").write_text(f"Prompt: {prompt}", encoding="utf-8")

    agent = FakeAgentBinary(action=write_file)
    res = agent.run(tmp_path, "Generate tests")

    assert res.success is True
    assert res.exit_code == 0
    content = (tmp_path / "agent_output.txt").read_text(encoding="utf-8")
    assert content == "Prompt: Generate tests"
    assert len(agent.invocations) == 1


def test_cli_agent_echo(tmp_path: Path) -> None:
    # Run python -c "print('hello')" as a mock CLI binary
    agent = CliAgentBinary(
        binary=sys.executable,
        args=["-c", "print('CLI ran: {prompt}')"],
    )
    res = agent.run(tmp_path, "my_prompt")

    assert res.success is True
    assert res.exit_code == 0
    assert "CLI ran: my_prompt" in res.stdout


def test_cli_agent_timeout(tmp_path: Path) -> None:
    # Run a command that sleeps longer than timeout
    agent = CliAgentBinary(
        binary=sys.executable,
        args=["-c", "import time; time.sleep(2)"],
    )
    res = agent.run(tmp_path, "prompt", timeout_s=0.2)

    assert res.success is False
    assert "Timeout" in res.error_message
