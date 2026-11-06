from __future__ import annotations

import abc
import sys
from pathlib import Path
from typing import override

import pytest

from test_infrastructure.core.agents.base import (
    AgentBinary,
    BaseAgentBinary,
    run_agent_subprocess,
)


def test_agent_command_execution(tmp_path: Path) -> None:
    cmd = [
        sys.executable,
        "-c",
        "import sys; print(f'Executed: {sys.argv[-1]}')",
        "my_prompt",
    ]
    res = run_agent_subprocess(cmd, tmp_path, "TestAgent", timeout_s=10.0)
    assert res.success is True
    assert res.exit_code == 0
    assert "Executed: my_prompt" in res.stdout


def test_agent_command_timeout(tmp_path: Path) -> None:
    cmd = [sys.executable, "-c", "import time; time.sleep(2)"]
    res = run_agent_subprocess(cmd, tmp_path, "TestAgent", timeout_s=0.2)
    assert res.success is False
    assert res.error_message == "TestAgent agent execution timed out after 0.2s"


def test_base_agent_run_lifecycle(tmp_path: Path) -> None:
    class DummyAgent(BaseAgentBinary):
        @property
        @override
        def name(self) -> str:
            return "Dummy"

        @override
        def build_command(self, workspace_dir: Path, prompt_file: Path) -> list[str]:
            del workspace_dir
            code = (
                "import sys, pathlib; "
                "p = pathlib.Path(sys.argv[1]); "
                "print('Read:', p.read_text());"
            )
            return [sys.executable, "-c", code, str(prompt_file)]

        @override
        def parse_trajectory(self, stdout: str):
            from test_infrastructure.core.telemetry import AttemptTelemetry

            return stdout, AttemptTelemetry()

        @override
        def summarise_events(self, stdout: str) -> str:
            del stdout
            return ""

    agent = DummyAgent()
    assert isinstance(agent, AgentBinary)
    assert isinstance(agent, BaseAgentBinary)
    assert issubclass(BaseAgentBinary, AgentBinary)
    assert issubclass(AgentBinary, abc.ABC)
    res = agent.run(tmp_path, "TestPromptLifecycle", timeout_s=5.0)
    assert res.success is True
    assert "Read: TestPromptLifecycle" in res.stdout
    # Verify .agent_prompt.md was unlinked after run
    assert not (tmp_path / ".agent_prompt.md").exists()


def test_agent_binary_abstract_cannot_instantiate() -> None:
    with pytest.raises(TypeError, match="Can't instantiate abstract class AgentBinary"):
        AgentBinary()  # type: ignore[abstract]
