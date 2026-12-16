import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.main_agent import _final_answer, choose_tier


@pytest.mark.parametrize(
    "text,files,tier", json.loads(Path("eval/routes.json").read_text(encoding="utf8"))
)
def test_route(text, files, tier):
    assert choose_tier(text, files) == tier


@pytest.mark.parametrize(
    "last,expected",
    [
        (HumanMessage(content="question"), ""),
        (ToolMessage(content="raw", tool_call_id="1"), ""),
        (AIMessage(content=" "), ""),
        (AIMessage(content=[{"type": "text", "text": "answer"}]), "answer"),
    ],
)
async def test_answer(last, expected):
    state = SimpleNamespace(values={"messages": [AIMessage(content="old"), last]})
    agent = SimpleNamespace(aget_state=AsyncMock(return_value=state))
    assert await _final_answer(agent, {}) == expected


def test_table_guard_before_connection():
    from app.tools.db_tools import get_table_data

    assert "表名不合法" in get_table_data.invoke({"table_name": "invalid name"})


@pytest.mark.parametrize("allow", [True, False])
def test_kb_expert_permission(monkeypatch, allow):
    from app.agent import main_agent as agent

    monkeypatch.setattr(agent, "get_model", lambda tier: None)
    monkeypatch.setattr(agent, "create_deep_agent", lambda **kw: kw)
    graph = agent.get_main_agent.__wrapped__("standard", allow)
    assert (agent.knowledge_base_agent in graph["subagents"]) == allow
