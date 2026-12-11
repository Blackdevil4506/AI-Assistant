"""Tests for GeminiProvider (google-genai SDK) and AIRouter fallback."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

_PARENT = str(Path(__file__).resolve().parent.parent.parent)
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
import JARVIS  # noqa: F401,E402
import pytest

from jarvis.agent.ai.health_monitor import HealthMonitor
from jarvis.agent.ai.metrics import MetricsCollector
from jarvis.agent.ai.provider import (
    AIMessage,
    AIModelInfo,
    AIProvider,
    AIRequest,
    AIResponse,
    AIStreamChunk,
    CapabilitySet,
    ProviderCapability,
)
from jarvis.agent.ai.providers.gemini import GeminiProvider
from jarvis.agent.ai.quota_manager import QuotaManager
from jarvis.agent.ai.registry import ProviderRegistry
from jarvis.agent.ai.router import AIRouter, RoutingRequest, RoutingStrategy
from jarvis.core.agent_config import get_agent_config


@pytest.mark.asyncio
async def test_available_false_without_key():
    provider = GeminiProvider(api_key="")
    assert await provider.available() is False


@pytest.mark.asyncio
async def test_available_true_with_key():
    provider = GeminiProvider(api_key="test-key")
    assert await provider.available() is True


@pytest.mark.asyncio
async def test_generate_maps_messages_and_returns_response():
    provider = GeminiProvider(api_key="test-key")
    fake_raw = SimpleNamespace(
        text="hello back",
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text="hello back")]), finish_reason=SimpleNamespace(name="STOP"))],
        usage_metadata=SimpleNamespace(prompt_token_count=5, candidates_token_count=2),
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = fake_raw
    provider._client = mock_client

    req = AIRequest(
        messages=[
            AIMessage(role="system", content="Be concise."),
            AIMessage(role="user", content="Hi"),
            AIMessage(role="assistant", content="Hello"),
            AIMessage(role="user", content="How are you?"),
        ]
    )
    resp = await provider.generate(req)
    assert isinstance(resp, AIResponse)
    assert resp.text == "hello back"

    call_kwargs = mock_client.models.generate_content.call_args.kwargs
    assert call_kwargs["config"].system_instruction == "Be concise."
    roles = [c.role for c in call_kwargs["contents"]]
    assert roles == ["user", "model", "user"]


@pytest.mark.asyncio
async def test_stream_yields_chunks():
    provider = GeminiProvider(api_key="test-key")
    chunks = [
        SimpleNamespace(text="hel", candidates=[SimpleNamespace(finish_reason=None)]),
        SimpleNamespace(text="lo", candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name="STOP"))]),
    ]
    mock_client = MagicMock()
    mock_client.models.generate_content_stream.return_value = iter(chunks)
    provider._client = mock_client

    req = AIRequest(messages=[AIMessage(role="user", content="Hi")])
    collected = [c async for c in provider.stream(req)]
    assert len(collected) >= 2
    assert all(isinstance(c, AIStreamChunk) for c in collected)
    assert "".join(c.delta_text for c in collected) == "hello"


class _StubFallbackProvider(AIProvider):
    name = "stub_fallback"

    async def available(self) -> bool:
        return True

    def capabilities(self) -> CapabilitySet:
        return CapabilitySet(supported={ProviderCapability.STREAMING}, context_window_tokens=8192, max_output_tokens=2048)

    def models(self) -> list[AIModelInfo]:
        return [AIModelInfo(name="stub-1", provider_name=self.name, context_window=8192, max_output_tokens=2048, capabilities=self.capabilities())]

    def estimate_cost(self, request: AIRequest):
        from jarvis.agent.ai.provider import AICostEstimate
        return AICostEstimate()

    async def generate(self, request: AIRequest) -> AIResponse:
        return AIResponse(text="fallback ok", provider_name=self.name, model_used="stub-1")

    async def stream(self, request: AIRequest):
        yield AIStreamChunk(delta_text="fallback ok", is_final=True, finish_reason="stop", provider_name=self.name, model_used="stub-1")

    async def health(self):
        from jarvis.agent.ai.provider import AIHealth
        return AIHealth(provider_name=self.name, healthy=True)


@pytest.mark.asyncio
async def test_sdk_exception_triggers_router_fallback():
    failing_gemini = GeminiProvider(api_key="test-key")
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = RuntimeError("503 service unavailable")
    failing_gemini._client = mock_client

    registry = ProviderRegistry()
    registry.register(failing_gemini)
    registry.register(_StubFallbackProvider())

    router = AIRouter(registry, QuotaManager(), HealthMonitor(), MetricsCollector())
    req = RoutingRequest(
        ai_request=AIRequest(messages=[AIMessage(role="user", content="ping")]),
        strategy=RoutingStrategy.FAILOVER,
        max_attempts=2,
    )
    resp = await router.generate(req)
    assert resp.text == "fallback ok"
    assert resp.provider_name == "stub_fallback"


@pytest.mark.asyncio
async def test_live_gemini_pong():
    if os.environ.get("JARVIS_LIVE_TESTS") != "1":
        pytest.skip("JARVIS_LIVE_TESTS != 1")
    key = get_agent_config().gemini_api_key
    if not key:
        pytest.skip("GEMINI_API_KEY not configured")

    provider = GeminiProvider(api_key=key)
    resp = await provider.generate(
        AIRequest(messages=[AIMessage(role="user", content="Reply with the single word: pong")])
    )
    assert "pong" in resp.text.lower()


def test_provider_uses_config_gemini_model(monkeypatch):
    cfg = get_agent_config()
    monkeypatch.setattr(cfg, "gemini_model", "gemini-custom-test-model")
    provider = GeminiProvider(api_key="test-key")
    assert provider._default_model == "gemini-custom-test-model"


def test_launcher_path_uses_config_gemini_model(monkeypatch):
    cfg = get_agent_config()
    monkeypatch.setattr(cfg, "gemini_model", "gemini-launcher-test-model")
    provider = GeminiProvider(default_model=cfg.gemini_model)
    assert provider._default_model == "gemini-launcher-test-model"


@pytest.mark.asyncio
async def test_health_uses_default_model():
    provider = GeminiProvider(api_key="test-key", default_model="gemini-3.5-flash-lite")
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(text="pong")
    provider._client = mock_client

    h = await provider.health()
    assert h.healthy is True
    assert mock_client.models.generate_content.call_args.kwargs["model"] == "gemini-3.5-flash-lite"


def test_estimate_cost_unknown_model_falls_back():
    from jarvis.agent.ai.provider import AICostEstimate
    provider = GeminiProvider(api_key="test-key")
    est = provider.estimate_cost(AIRequest(messages=[AIMessage(role="user", content="hello")], model="unknown-model-xyz"))
    assert isinstance(est, AICostEstimate)
    assert est.total_cost >= 0.0


@pytest.mark.asyncio
async def test_request_with_tool_passes_config_tools():
    from jarvis.agent.ai.provider import AIToolDefinition
    provider = GeminiProvider(api_key="test-key")
    fake_raw = SimpleNamespace(
        text="ok",
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text="ok")]), finish_reason=SimpleNamespace(name="STOP"))],
        usage_metadata=SimpleNamespace(prompt_token_count=5, candidates_token_count=1),
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = fake_raw
    provider._client = mock_client

    tool = AIToolDefinition(
        name="get_time",
        description="Get current time in a timezone",
        parameters={"type": "object", "properties": {"timezone": {"type": "string"}}, "required": ["timezone"]},
    )
    await provider.generate(AIRequest(messages=[AIMessage(role="user", content="Time?")], tools=[tool]))
    cfg = mock_client.models.generate_content.call_args.kwargs["config"]
    assert cfg.tools is not None
    assert cfg.tools[0].function_declarations[0].name == "get_time"


@pytest.mark.asyncio
async def test_response_parses_function_call_part():
    provider = GeminiProvider(api_key="test-key")
    fc_part = SimpleNamespace(text=None, function_call=SimpleNamespace(name="get_time", args={"timezone": "Asia/Tokyo"}))
    fake_raw = SimpleNamespace(
        text=None,
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[fc_part]), finish_reason=SimpleNamespace(name="STOP"))],
        usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5),
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = fake_raw
    provider._client = mock_client

    resp = await provider.generate(AIRequest(messages=[AIMessage(role="user", content="Time in Tokyo?")]))
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "get_time"
    assert resp.tool_calls[0].arguments == {"timezone": "Asia/Tokyo"}


@pytest.mark.asyncio
async def test_live_gemini_tool_calling():
    if os.environ.get("JARVIS_LIVE_TESTS") != "1":
        pytest.skip("JARVIS_LIVE_TESTS != 1")
    key = get_agent_config().gemini_api_key
    if not key:
        pytest.skip("GEMINI_API_KEY not configured")

    from jarvis.agent.ai.provider import AIToolDefinition
    provider = GeminiProvider(api_key=key)
    tool = AIToolDefinition(
        name="get_time",
        description="Get the current time for a given timezone.",
        parameters={"type": "object", "properties": {"timezone": {"type": "string"}}, "required": ["timezone"]},
    )
    resp = await provider.generate(
        AIRequest(messages=[AIMessage(role="user", content="What time is it in Tokyo? Use the tool.")], tools=[tool])
    )
    assert any(tc.name == "get_time" and "timezone" in tc.arguments for tc in resp.tool_calls)


@pytest.mark.asyncio
async def test_messages_to_contents_tool_round_trip():
    from jarvis.agent.ai.provider import AIToolCall
    provider = GeminiProvider(api_key="test-key")
    fake_raw = SimpleNamespace(
        text="10:42 JST",
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text="10:42 JST")]), finish_reason=SimpleNamespace(name="STOP"))],
        usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=3),
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = fake_raw
    provider._client = mock_client

    msgs = [
        AIMessage(role="user", content="Time in Tokyo?"),
        AIMessage(role="assistant", content="", tool_calls=[AIToolCall(id="get_time", name="get_time", arguments={"timezone": "Asia/Tokyo"})]),
        AIMessage(role="tool", name="get_time", tool_call_id="get_time", content="10:42 JST"),
    ]
    await provider.generate(AIRequest(messages=msgs))
    contents = mock_client.models.generate_content.call_args.kwargs["contents"]
    assert contents[1].parts[0].function_call.name == "get_time"
    assert contents[2].parts[0].function_response.name == "get_time"


@pytest.mark.asyncio
async def test_live_gemini_tool_round_trip():
    if os.environ.get("JARVIS_LIVE_TESTS") != "1":
        pytest.skip("JARVIS_LIVE_TESTS != 1")
    key = get_agent_config().gemini_api_key
    if not key:
        pytest.skip("GEMINI_API_KEY not configured")

    from jarvis.agent.ai.provider import AIToolDefinition
    provider = GeminiProvider(api_key=key)
    tool = AIToolDefinition(
        name="get_time",
        description="Get the current time for a given timezone.",
        parameters={"type": "object", "properties": {"timezone": {"type": "string"}}, "required": ["timezone"]},
    )
    history = [AIMessage(role="user", content="What time is it in Tokyo? Use the tool.")]
    resp1 = await provider.generate(AIRequest(messages=history, tools=[tool]))
    assert resp1.tool_calls
    tc = resp1.tool_calls[0]

    history.append(AIMessage(role="assistant", content="", tool_calls=[tc]))
    history.append(AIMessage(role="tool", name=tc.name, tool_call_id=tc.id, content="The time in Asia/Tokyo is 10:42"))
    resp2 = await provider.generate(AIRequest(messages=history, tools=[tool]))
    assert "10:42" in resp2.text
    assert resp2.tool_calls == []
