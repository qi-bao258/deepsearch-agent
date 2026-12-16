import json

import httpx
import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from app.agent.llm import get_model
from app.infra.settings import validate_settings


@pytest.fixture(autouse=True)
def config(monkeypatch):
    get_model.cache_clear()
    for name, value in {
        "OPENAI_BASE_URL": "https://api.deepseek.com",
        "OPENAI_API_KEY": "test-chat",
        "EMBEDDING_BASE_URL": "https://api.siliconflow.cn/v1",
        "EMBEDDING_API_KEY": "test-embedding",
        "LLM_MODEL": "deepseek-v4-pro",
        "LLM_FAST": "deepseek-flash",
    }.items():
        monkeypatch.setenv(name, value)
    yield
    get_model.cache_clear()


@pytest.mark.parametrize(
    "tier,model", [("standard", "deepseek-v4-pro"), ("fast", "deepseek-flash")]
)
def test_tool_round_trip(monkeypatch, tier, model):
    seen = []

    def send(self, request, **kwargs):
        payload = json.loads(request.content)
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["authorization"] == "Bearer test-chat"
        assert payload["model"] == model
        assert payload["thinking"] == {"type": "disabled"}
        seen.append(payload)
        msg = {"role": "assistant", "content": "20%"}
        if len(seen) == 1:
            msg = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "growth", "arguments": "{}"},
                    }
                ],
            }
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "mock",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": msg,
                        "finish_reason": "tool_calls" if len(seen) == 1 else "stop",
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx.Client, "send", send)

    def growth() -> str:
        """Calculate order growth."""
        return "20%"

    agent = get_model(tier).bind_tools([growth])
    messages = [HumanMessage(content="计算订单增长率")]
    first = agent.invoke(messages)
    assert first.tool_calls[0]["name"] == "growth"
    final = agent.invoke(
        [*messages, first, ToolMessage(content=growth(), tool_call_id="call_1")]
    )
    assert final.text == "20%"
    assert seen[1]["messages"][-1]["tool_call_id"] == "call_1"


def test_legacy_provider(monkeypatch):
    monkeypatch.delenv("LLM_MODEL")
    monkeypatch.setenv("LLM_QWEN_MAX", "qwen-max")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    assert "LLM_MODEL" not in validate_settings()["required_missing"]
    model = get_model()
    assert model.model_name == "qwen-max"
    assert not model.extra_body


def test_never_use_siliconflow_key_for_deepseek(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-embedding")
    with pytest.raises(RuntimeError, match="分别"):
        get_model()
