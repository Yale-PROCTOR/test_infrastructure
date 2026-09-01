from __future__ import annotations

from collections.abc import Callable
from typing import Any

from test_infrastructure.core.agents.antigravity import AntigravityAgent
from test_infrastructure.core.agents.base import AgentBinary
from test_infrastructure.core.agents.claude import ClaudeCodeAgent
from test_infrastructure.core.agents.fake import FakeAgentBinary
from test_infrastructure.core.agents.opencode import OpenCodeAgent


def _antigravity(model: str | None = None, **kwargs: Any) -> AntigravityAgent:
    return AntigravityAgent(model=model, **kwargs)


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
    "antigravity": _antigravity,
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
