from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import override

from test_infrastructure.core.agents.base import (
    AgentExecutionResult,
    AgentMetrics,
    BaseAgentBinary,
)


class FakeAgentBinary(BaseAgentBinary):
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

    @property
    @override
    def name(self) -> str:
        return "Fake"

    @override
    def build_command(
        self,
        workspace_dir: Path,
        prompt_file: Path,
    ) -> list[str]:
        del workspace_dir
        return ["fake-agent", str(prompt_file)]

    @override
    def run(
        self,
        workspace_dir: Path,
        prompt: str,
        timeout_s: float,
        *,
        transcript: Path | None = None,
    ) -> AgentExecutionResult:
        del timeout_s
        if transcript is not None:
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text(self.output_text, encoding="utf-8")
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

    @override
    def parse_trajectory(self, stdout: str) -> tuple[str, AgentMetrics]:
        return stdout, AgentMetrics()

    @override
    def summarise_events(self, stdout: str) -> str:
        del stdout
        return ""
