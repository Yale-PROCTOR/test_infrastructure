from __future__ import annotations

import pytest

from test_infrastructure.core.agents.antigravity import AntigravityAgent
from test_infrastructure.core.agents.claude import DEFAULT_MODEL, ClaudeCodeAgent
from test_infrastructure.core.agents.fake import FakeAgentBinary
from test_infrastructure.core.agents.opencode import OpenCodeAgent
from test_infrastructure.core.agents.registry import get_agent, list_agents


def test_get_agent_factory() -> None:
    assert list_agents() == ["antigravity", "claude-code", "fake", "opencode"]

    opencode = get_agent("opencode")
    assert isinstance(opencode, OpenCodeAgent)
    assert opencode.name == "OpenCode"

    claude = get_agent("claude-code")
    assert isinstance(claude, ClaudeCodeAgent)
    assert claude.name == "ClaudeCode"
    assert claude.model == DEFAULT_MODEL

    agy = get_agent("antigravity")
    assert isinstance(agy, AntigravityAgent)
    assert agy.name == "Antigravity"
    assert agy.model == "gemini-3.7-flash-low"

    fake = get_agent("fake")
    assert isinstance(fake, FakeAgentBinary)
    assert fake.name == "Fake"


def test_get_agent_unknown_raises() -> None:
    with pytest.raises(ValueError, match="Unknown coding agent 'unknown'"):
        get_agent("unknown")
