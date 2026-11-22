from __future__ import annotations

import abc
import sys
import threading
import time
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


def test_agent_output_streams_to_the_transcript(tmp_path: Path) -> None:
    transcript = tmp_path / "attempt" / "agent.jsonl"
    code = "import sys; print('out'); print('err', file=sys.stderr)"
    res = run_agent_subprocess(
        [sys.executable, "-c", code],
        tmp_path,
        "TestAgent",
        timeout_s=10.0,
        transcript=transcript,
    )
    assert res.success is True
    assert transcript.read_text() == res.stdout
    assert "out\n" in res.stdout
    assert "err\n" in res.stdout  # stderr is merged in, as without a transcript


def test_agent_transcript_grows_while_the_agent_runs(tmp_path: Path) -> None:
    """What makes `tail -f` work: nothing waits for the agent to end."""
    transcript, go = tmp_path / "agent.jsonl", tmp_path / "go"
    code = (
        "import pathlib, time\n"
        "print('first', flush=True)\n"
        f"while not pathlib.Path({str(go)!r}).exists(): time.sleep(0.01)\n"
        "print('second')\n"
    )
    worker = threading.Thread(
        target=run_agent_subprocess,
        args=([sys.executable, "-c", code], tmp_path, "TestAgent", 10.0),
        kwargs={"transcript": transcript},
    )
    worker.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (
        not transcript.exists() or "first" not in transcript.read_text()
    ):
        time.sleep(0.01)
    assert transcript.read_text() == "first\n"
    go.touch()
    worker.join()
    assert transcript.read_text() == "first\nsecond\n"


def test_agent_timeout_keeps_the_streamed_output(tmp_path: Path) -> None:
    transcript = tmp_path / "agent.jsonl"
    code = "import time; print('partial', flush=True); time.sleep(30)"
    res = run_agent_subprocess(
        [sys.executable, "-c", code],
        tmp_path,
        "TestAgent",
        timeout_s=1.0,
        transcript=transcript,
    )
    assert res.success is False
    assert res.error_message == "TestAgent agent execution timed out after 1s"
    assert res.stdout == "partial\n"
    assert transcript.read_text() == "partial\n"


def test_agent_missing_binary_leaves_an_empty_transcript(tmp_path: Path) -> None:
    transcript = tmp_path / "agent.jsonl"
    res = run_agent_subprocess(
        ["testinfra-no-such-agent"],
        tmp_path,
        "TestAgent",
        timeout_s=10.0,
        transcript=transcript,
    )
    assert res.success is False
    assert res.stdout == ""
    assert transcript.read_text() == ""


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

    transcript = tmp_path.parent / f"{tmp_path.name}-agent.jsonl"
    streamed = agent.run(
        tmp_path, "TestPromptLifecycle", timeout_s=5.0, transcript=transcript
    )
    assert "Read: TestPromptLifecycle" in transcript.read_text()
    assert streamed.stdout == transcript.read_text()


def test_agent_binary_abstract_cannot_instantiate() -> None:
    with pytest.raises(TypeError, match="Can't instantiate abstract class AgentBinary"):
        AgentBinary()  # type: ignore[abstract]
