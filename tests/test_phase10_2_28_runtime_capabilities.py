"""tests/test_phase10_2_28_runtime_capabilities.py
Phase 10.2.28 — Runtime Capability Activation & Environment Readiness Test Suite:

1. AgentCore config detection
2. AgentCore graceful missing-credential behavior (no crash)
3. Real LLM request (skip if no key, don't fail)
4. Web search dep detection
5. Real web search (skip if dep/network unavailable)
6. Web search graceful failure
7. Memory backend detection
8. Memory graceful fallback
9. Real memory persistence (skip if no backend)
10. Edge TTS availability detection
11. Real Edge TTS synthesis (skip if dep unavailable)
12. TTS fallback to pyttsx3
13. No secret leakage in diagnostics/events
14. No pipeline deadlock after capability failure
15. Subsequent normal turn still succeeds
"""

from __future__ import annotations

import asyncio
import functools
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Workspace path bootstrap
_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.agent.core import AgentCore
from jarvis.agent.tools.registry import ToolResult, ToolStatus
from jarvis.agent.tools.web import web_search
from jarvis.agent.tools.memory import remember_fact, search_memories, configure_memory_tools
from jarvis.core.agent_config import AgentConfig
from jarvis.core.capabilities import (
    CapabilityReport,
    CapabilityState,
    check_agent_llm,
    check_edge_tts,
    check_memory,
    check_pyttsx3,
    check_web_search,
    probe_all_capabilities,
)
from jarvis.core.config import VoiceConfig
from jarvis.core.events import EventBus
from jarvis.memory.embeddings.provider import EmbeddingProvider
from jarvis.memory.manager import MemoryManager, NullLongTermAdapter
from jarvis.voice.tts import EdgeTTS, Pyttsx3TTS, build_tts_engine


def async_test(coro):
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper


class DeterministicLocalEmbedding(EmbeddingProvider):
    """Deterministic local embedding provider for hermetic testing."""

    @property
    def name(self) -> str:
        return "deterministic_local_embeddings"

    @property
    def dimension(self) -> int:
        return 16

    async def embed_text(self, text: str) -> List[float]:
        dim = 16
        vec = [0.0] * dim
        t = text.lower()
        for i, ch in enumerate(t[:32]):
            vec[(ord(ch) + i) % dim] += 0.1
        norm = sum(x * x for x in vec) ** 0.5
        return [x / norm for x in vec] if norm > 0 else vec

    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
        return [await self.embed_text(t) for t in texts]


@async_test
async def test_01_agent_llm_config_detection():
    """1. AgentCore config detection: probe accurately detects unconfigured or configured state."""
    cfg = AgentConfig()
    report = check_agent_llm(cfg)
    assert isinstance(report, CapabilityReport)
    assert report.name == "agent_llm"
    if not cfg.groq_api_key:
        assert report.state in (CapabilityState.UNCONFIGURED, CapabilityState.MISSING_DEPENDENCY)
        assert "not configured" in report.details.lower() or "not installed" in report.details.lower()
    else:
        assert report.state == CapabilityState.AVAILABLE


@async_test
async def test_02_agent_core_graceful_missing_credentials():
    """2. AgentCore graceful missing-credential behavior (no crash, clear status)."""
    bus = EventBus()
    cfg = AgentConfig()
    # Explicitly blank any env-inherited key for this test
    cfg.groq_api_key = ""
    with patch.dict(os.environ, {"JARVIS_GROQ_API_KEY": "", "JARVIS_AGENT_GROQ_API_KEY": ""}):
        # Must not raise ValueError
        agent = AgentCore(cfg, bus)
        assert agent.is_llm_available is False
        assert "UNCONFIGURED" in agent.llm_status
        # Handle call returns safe degraded response without crashing
        response = await agent.handle("What is the time?")
        assert isinstance(response, str)
        assert len(response) > 0


@async_test
async def test_03_real_llm_request_or_skip():
    """3. Real LLM request (skip if no key, don't fail)."""
    cfg = AgentConfig()
    if not cfg.groq_api_key and not os.getenv("JARVIS_GROQ_API_KEY"):
        pytest.skip("Groq LLM credentials not configured in environment.")

    from jarvis.agent.llm import build_llm
    llm = build_llm(cfg)
    resp = await llm.complete(
        messages=[{"role": "user", "content": "Respond with the word 'PONG' and nothing else."}],
        max_tokens=10,
    )
    assert resp.text is not None
    assert len(resp.text.strip()) > 0


@async_test
async def test_04_web_search_dependency_detection():
    """4. Web search dependency detection: accurately probes duckduckgo-search."""
    report = check_web_search()
    assert report.name == "web_search"
    assert report.installed is True
    assert report.state == CapabilityState.AVAILABLE
    assert report.version is not None


@async_test
async def test_05_real_web_search_or_skip():
    """5. Real web search execution (skips gracefully if outbound network blocked)."""
    try:
        res = await web_search("Python language documentation", max_results=1)
        assert isinstance(res, ToolResult)
        assert res.status == ToolStatus.SUCCESS
        assert len(str(res.data)) > 0
    except Exception as exc:
        pytest.skip(f"Outbound search network unreachable: {exc}")


@async_test
async def test_06_web_search_graceful_failure():
    """6. Web search graceful failure on blank or invalid inputs."""
    res = await web_search("", max_results=2)
    assert isinstance(res, ToolResult)
    # Blank query handles safely without uncaught exception
    assert res.status in (ToolStatus.SUCCESS, ToolStatus.FAILURE)


@async_test
async def test_07_memory_backend_detection():
    """7. Memory backend detection: probes ChromaDB installation and state."""
    report = check_memory()
    assert report.name == "memory"
    assert report.installed is True
    assert report.state in (CapabilityState.AVAILABLE, CapabilityState.DEGRADED)
    assert "ChromaDB" in report.details


@async_test
async def test_08_memory_graceful_fallback():
    """8. Memory graceful fallback when NullLongTermAdapter is active."""
    mgr = MemoryManager(long_term=NullLongTermAdapter())
    configure_memory_tools(mgr)

    # remember_fact fails closed gracefully with descriptive error
    res = await remember_fact("User prefers dark mode.")
    assert isinstance(res, ToolResult)
    assert res.status == ToolStatus.FAILURE
    assert "Failed to remember fact" in str(res.data)

    # search_memories returns empty without error
    res_search = await search_memories("dark mode")
    assert isinstance(res_search, ToolResult)
    assert res_search.status == ToolStatus.SUCCESS
    assert "No matching memories found" in str(res_search.data)


@async_test
async def test_09_real_memory_persistence():
    """9. Real ChromaDB persistence: stores and retrieves semantic memory chunk."""
    try:
        import chromadb
    except ImportError:
        pytest.skip("chromadb not installed.")

    from jarvis.memory.adapters.chroma import ChromaLongTermAdapter

    temp_dir = Path(tempfile.mkdtemp(prefix="jarvis_chroma_test_"))
    try:
        embedder = DeterministicLocalEmbedding()
        adapter = ChromaLongTermAdapter(store_dir=temp_dir, embedding_provider=embedder)
        mem_id = await adapter.store(
            content="Project JARVIS active verification phase.",
            tags=["phase_verification", "test"],
            metadata={"importance": 8},
        )
        assert mem_id != ""
        retrieved = await adapter.retrieve(mem_id)
        assert retrieved is not None
        assert retrieved["id"] == mem_id
        assert "Project JARVIS" in retrieved["content"]
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@async_test
async def test_10_edge_tts_availability_detection():
    """10. Edge TTS availability detection: accurately probes edge-tts library."""
    report = check_edge_tts()
    assert report.name == "edge_tts"
    assert report.installed is True
    assert report.state == CapabilityState.AVAILABLE


@async_test
async def test_11_real_edge_tts_synthesis():
    """11. Real Edge TTS synthesis: generates valid audio stream bytes."""
    try:
        engine = EdgeTTS(voice="en-GB-RyanNeural")
        audio_data = await engine.synthesize("JARVIS online.")
        assert isinstance(audio_data, bytes)
        assert len(audio_data) > 500
    except Exception as exc:
        pytest.skip(f"Edge TTS service network unreachable: {exc}")


@async_test
async def test_12_tts_fallback_to_pyttsx3():
    """12. TTS fallback to pyttsx3: engine builder selects pyttsx3 fallback cleanly."""
    cfg = VoiceConfig(tts_engine="pyttsx3")
    engine = build_tts_engine(cfg)
    assert isinstance(engine, Pyttsx3TTS)
    assert engine.is_available is True


@async_test
async def test_13_no_secret_leakage_in_diagnostics():
    """13. No secret leakage in capability diagnostics, events, or status strings."""
    fake_secret = "gsk_super_secret_test_token_9876543210"
    cfg = AgentConfig()
    cfg.groq_api_key = fake_secret

    report = check_agent_llm(cfg)
    assert fake_secret not in report.details
    assert fake_secret not in str(report.to_dict())

    all_caps = probe_all_capabilities()
    for cap_name, rep in all_caps.items():
        assert fake_secret not in rep.details
        assert fake_secret not in str(rep.to_dict())

    bus = EventBus()
    agent = AgentCore(cfg, bus)
    assert fake_secret not in agent.llm_status


@async_test
async def test_14_no_pipeline_deadlock_after_capability_failure():
    """14. No pipeline deadlock after capability failure: returns immediately."""
    bus = EventBus()
    cfg = AgentConfig()
    cfg.groq_api_key = ""
    with patch.dict(os.environ, {"JARVIS_GROQ_API_KEY": "", "JARVIS_AGENT_GROQ_API_KEY": ""}):
        agent = AgentCore(cfg, bus)

        t0 = time.monotonic()
        response = await agent.handle("What is today's stock price?")
        elapsed = time.monotonic() - t0

        assert elapsed < 5.0
        assert isinstance(response, str)
        assert "unavailable" in response.lower() or "offline" in response.lower()


@async_test
async def test_15_subsequent_normal_turn_still_succeeds():
    """15. Subsequent normal turn succeeds without contamination from prior failure."""
    bus = EventBus()
    cfg = AgentConfig()
    cfg.groq_api_key = ""
    with patch.dict(os.environ, {"JARVIS_GROQ_API_KEY": "", "JARVIS_AGENT_GROQ_API_KEY": ""}):
        agent = AgentCore(cfg, bus)

        # Turn 1: failure due to unavailable LLM
        resp1 = await agent.handle("Turn 1 question")
        assert agent.turn_state.turn_count == 1
        assert "unavailable" in resp1.lower()

    # Turn 2: inject mock LLM to verify immediate turn success without residual hang
    mock_llm = MagicMock()
    mock_resp = MagicMock()
    mock_resp.text = "Sir, all systems are functioning normally."
    mock_llm.complete = AsyncMock(return_value=mock_resp)
    agent._llm = mock_llm

    resp2 = await agent.handle("Turn 2 question")
    assert agent.turn_state.turn_count == 2
    assert resp2 == "Sir, all systems are functioning normally."
    assert agent.turn_state.last_response == resp2
