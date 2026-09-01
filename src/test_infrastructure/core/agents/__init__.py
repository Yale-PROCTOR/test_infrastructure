from __future__ import annotations

from test_infrastructure.core.agents.antigravity import AntigravityAgent
from test_infrastructure.core.agents.base import (
    AgentBinary,
    AgentExecutionResult,
    AgentMetrics,
    BaseAgentBinary,
    run_agent_subprocess,
)
from test_infrastructure.core.agents.claude import ClaudeCodeAgent
from test_infrastructure.core.agents.fake import FakeAgentBinary
from test_infrastructure.core.agents.opencode import OpenCodeAgent
from test_infrastructure.core.agents.registry import (
    AGENT_REGISTRY,
    get_agent,
    list_agents,
)

__all__ = [
    "AGENT_REGISTRY",
    "AgentBinary",
    "AgentExecutionResult",
    "AgentMetrics",
    "AntigravityAgent",
    "BaseAgentBinary",
    "ClaudeCodeAgent",
    "FakeAgentBinary",
    "OpenCodeAgent",
    "get_agent",
    "list_agents",
    "run_agent_subprocess",
]
