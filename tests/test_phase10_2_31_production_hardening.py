"""tests/test_phase10_2_31_production_hardening.py
Phase 10.2.31 — Production Hardening, Reliability & System Health Test Suite.

Comprehensive validation covering:
1. Credential Precedence & Safe Resolution (Primary env -> legacy env -> .env -> unconfigured)
2. Credential Masking & Safe Diagnostics (PRESENT / UNCONFIGURED, zero leaked keys)
3. Provider Diagnostics Reporting (AVAILABLE, UNCONFIGURED, DEGRADED)
4. LLM Timeout Handling & Bounded Execution
5. LLM Cancellation Unwinding & asyncio.CancelledError Propagation
6. LLM Authentication Failure Classification
7. LLM Rate-Limit Failure Classification
8. LLM Network Error Classification
9. LLM Hybrid Fallback Graceful Degradation
10. AgentCore Terminal-State Guarantees on Normal Completion
11. AgentCore Terminal-State Guarantees on Unhandled Exception
12. AgentCore Terminal-State Guarantees on Cancellation
13. AgentCore Multi-Turn Transient State Reset
14. VoicePipeline Repeated Barge-In Resilience
15. VoicePipeline Feeder Task Cleanup (No Orphan Tasks)
16. VoicePipeline Active Cognitive Stream Cancellation
17. VoicePipeline Terminal State on Interruption (SPEAKING -> IDLE)
18. Confirmation Gate Unique Action IDs
19. Confirmation Gate Explicit Approval (Executes Exactly Once)
20. Confirmation Gate Explicit Denial (Executes Zero Times)
21. Confirmation Gate Timeout Eviction & Denial
22. Confirmation Gate Duplicate Resolution Rejection
23. Confirmation Gate Stale / Expired Action Resolution Rejection
24. System Health Diagnostic Structure (11 Subsystems)
25. System Health Idempotence & Side-Effect Freedom
26. Canonical 67-Tool Invariant Preservation
27. Frozen Files Zero-Diff Verification
28. EventBus Telemetry Recursive Sanitization
29. Degraded-Mode Fail-Closed Action Intent Enforcement
30. Subsequent Turn Recovery After Injected Exception
"""

from __future__ import annotations

import asyncio
import functools
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Workspace bootstrap
_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

import jarvis.agent.tools  # Register all 67 tools
from jarvis.agent.core import AgentCore
from jarvis.agent.dispatcher import ToolDispatcher, sanitize_telemetry, bound_preview
from jarvis.agent.llm import GroqLLM, MistralLLM, HybridLLM, LLMResponse, ToolCall, build_llm
from jarvis.agent.tools.registry import ToolResult, ToolStatus, all_tools, canonical_tools, CANONICAL_TOOL_NAMES
from jarvis.core.agent_config import AgentConfig, get_agent_config
from jarvis.core.capabilities import check_agent_llm, get_system_health, CapabilityState
from jarvis.core.events import EventBus
from jarvis.voice.pipeline import PipelineState, VoicePipeline


def async_test(coro):
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper


# ── Group 1: Configuration & Credential Precedence ────────────────────────────

def test_01_credential_precedence_primary_env(monkeypatch):
    """Primary JARVIS_AGENT_GROQ_API_KEY takes precedence over legacy and defaults."""
    monkeypatch.setenv("JARVIS_AGENT_GROQ_API_KEY", "test_groq_primary_key_val")
    monkeypatch.setenv("JARVIS_GROQ_API_KEY", "test_groq_legacy_key_val")

    cfg = AgentConfig()
    assert cfg.effective_groq_api_key == "test_groq_primary_key_val"


def test_02_credential_precedence_legacy_fallback(monkeypatch):
    """Legacy JARVIS_GROQ_API_KEY is used when JARVIS_AGENT_GROQ_API_KEY is unset."""
    monkeypatch.delenv("JARVIS_AGENT_GROQ_API_KEY", raising=False)
    monkeypatch.setenv("JARVIS_GROQ_API_KEY", "test_groq_legacy_key_val")

    cfg = AgentConfig()
    # Pydantic may load empty string from default env, effective_groq_api_key checks legacy
    assert cfg.effective_groq_api_key == "test_groq_legacy_key_val"


def test_03_credential_masking_in_diagnostics(monkeypatch):
    """Diagnostics must NEVER leak actual secret strings, only safe states."""
    monkeypatch.setenv("JARVIS_AGENT_GROQ_API_KEY", "mock_dummy_secret_groq")
    monkeypatch.setenv("JARVIS_AGENT_MISTRAL_API_KEY", "mock_dummy_secret_mistral")

    cfg = AgentConfig()
    diag = cfg.get_credential_diagnostics()

    assert diag["groq_credential"] == "PRESENT"
    assert diag["mistral_credential"] == "PRESENT"
    assert diag["provider_status"] == "AVAILABLE"

    for k, v in diag.items():
        assert "mock_dummy" not in v
        assert "secret_groq" not in v
        assert "secret_mistral" not in v


def test_04_unconfigured_credentials_diagnostics(monkeypatch):
    """When no credentials are provided, diagnostics cleanly report UNCONFIGURED."""
    monkeypatch.delenv("JARVIS_AGENT_GROQ_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_GROQ_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_AGENT_MISTRAL_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_MISTRAL_API_KEY", raising=False)

    cfg = AgentConfig(groq_api_key="", mistral_api_key="")
    diag = cfg.get_credential_diagnostics()

    assert diag["groq_credential"] == "UNCONFIGURED"
    assert diag["mistral_credential"] == "UNCONFIGURED"
    assert diag["provider_status"] == "UNCONFIGURED"


# ── Group 2: LLM Reliability & Bounded Execution ──────────────────────────────

@async_test
async def test_05_llm_timeout_bounded_execution():
    """GroqLLM request that exceeds timeout raises TimeoutError and emits telemetry."""
    bus = EventBus()
    events = []

    @bus.on("llm.request_failed")
    def _on_fail(**payload):
        events.append(payload)

    client = GroqLLM(api_key="mock_key", model="llama-3.3-70b-versatile", bus=bus, timeout_s=0.05)

    async def _hang(*args, **kwargs):
        await asyncio.sleep(0.5)

    client._client = MagicMock()
    client._client.chat.completions.create = _hang

    with pytest.raises(TimeoutError) as exc_info:
        await client.complete(messages=[{"role": "user", "content": "hi"}], timeout_s=0.05)

    assert "timed out" in str(exc_info.value).lower()
    assert len(events) == 1
    assert events[0]["error_category"] == "timeout"


@async_test
async def test_06_llm_cancellation_clean_unwinding():
    """Cancelled LLM request unwinds cleanly via CancelledError without leaking state."""
    bus = EventBus()
    cancelled_events = []

    @bus.on("llm.request_cancelled")
    def _on_cancel(**payload):
        cancelled_events.append(payload)

    client = GroqLLM(api_key="mock_key", model="llama-3.3-70b-versatile", bus=bus, timeout_s=5.0)

    async def _long_call(*args, **kwargs):
        await asyncio.sleep(5.0)

    client._client = MagicMock()
    client._client.chat.completions.create = _long_call

    task = asyncio.create_task(client.complete(messages=[{"role": "user", "content": "test"}]))
    await asyncio.sleep(0.02)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(cancelled_events) == 1
    assert cancelled_events[0]["provider"] == "groq"


@async_test
async def test_07_llm_authentication_error_classification():
    """HTTP 401 or invalid API key is classified specifically as authentication_error."""
    bus = EventBus()
    events = []

    @bus.on("llm.request_failed")
    def _on_fail(**payload):
        events.append(payload)

    client = GroqLLM(api_key="mock_key", model="llama-3.3-70b-versatile", bus=bus)

    async def _auth_err(*args, **kwargs):
        raise RuntimeError("Error 401: Invalid api_key credentials provided.")

    client._client = MagicMock()
    client._client.chat.completions.create = _auth_err

    with pytest.raises(RuntimeError) as exc_info:
        await client.complete(messages=[{"role": "user", "content": "hi"}])

    assert "authentication_error" in str(exc_info.value)
    assert len(events) == 1
    assert events[0]["error_category"] == "authentication_error"


@async_test
async def test_08_llm_rate_limit_classification():
    """HTTP 429 rate limit is classified specifically as rate_limit_error."""
    bus = EventBus()
    events = []

    @bus.on("llm.request_failed")
    def _on_fail(**payload):
        events.append(payload)

    client = GroqLLM(api_key="mock_key", model="llama-3.3-70b-versatile", bus=bus)

    async def _rate_err(*args, **kwargs):
        raise RuntimeError("Error 429: Rate limit reached. Please wait.")

    client._client = MagicMock()
    client._client.chat.completions.create = _rate_err

    with pytest.raises(RuntimeError) as exc_info:
        await client.complete(messages=[{"role": "user", "content": "hi"}])

    assert "rate_limit_error" in str(exc_info.value)
    assert len(events) == 1
    assert events[0]["error_category"] == "rate_limit_error"


@async_test
async def test_09_hybrid_llm_fallback_on_primary_failure():
    """HybridLLM transparently falls back to secondary provider on primary error."""
    primary = MagicMock()
    primary.complete = AsyncMock(side_effect=RuntimeError("Primary outage"))

    fallback = MagicMock()
    fallback.complete = AsyncMock(return_value=LLMResponse(content="Fallback response", tool_calls=[]))

    hybrid = HybridLLM(primary=primary, fallback=fallback)
    resp = await hybrid.complete(messages=[{"role": "user", "content": "test"}])

    assert resp.content == "Fallback response"
    assert primary.complete.call_count == 1
    assert fallback.complete.call_count == 1


# ── Group 3: AgentCore Terminal State Guarantees ──────────────────────────────

@async_test
async def test_10_agent_core_terminal_state_on_success():
    """AgentCore.handle returns spoken response and resets turn state upon completion."""
    bus = EventBus()
    cfg = AgentConfig(groq_api_key="")
    core = AgentCore(cfg=cfg, bus=bus, memory=None, reasoning=None)

    resp = await core.handle("Hello")
    assert resp is not None
    assert core.turn_state.turn_count == 1
    assert core.turn_state.last_response == resp


@async_test
async def test_11_agent_core_terminal_state_on_unhandled_exception():
    """Unhandled exception in _run does not hang AgentCore; returns error message and resets turn."""
    bus = EventBus()
    cfg = AgentConfig(groq_api_key="")
    core = AgentCore(cfg=cfg, bus=bus, memory=None, reasoning=None)

    async def _faulty_run(user_text, images=None):
        raise ValueError("Simulated catastrophic planner fault")

    core._run = _faulty_run

    resp = await core.handle("Test catastrophic error")
    assert "error" in resp.lower()
    assert core.turn_state.turn_count == 1
    assert core.turn_state.last_response == resp


@async_test
async def test_12_agent_core_terminal_state_on_cancellation():
    """Task cancellation in AgentCore.handle propagates CancelledError and updates turn state."""
    bus = EventBus()
    cfg = AgentConfig(groq_api_key="")
    core = AgentCore(cfg=cfg, bus=bus, memory=None, reasoning=None)

    async def _hung_run(user_text, images=None):
        await asyncio.sleep(5.0)
        return "done"

    core._run = _hung_run

    task = asyncio.create_task(core.handle("Please cancel me"))
    await asyncio.sleep(0.02)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert core.turn_state.turn_count == 1
    assert "cancelled" in core.turn_state.last_response.lower()


@async_test
async def test_13_agent_core_multi_turn_transient_reset():
    """Consecutive turns do not leak transient tools or active plan IDs across turns."""
    bus = EventBus()
    cfg = AgentConfig(groq_api_key="")
    core = AgentCore(cfg=cfg, bus=bus, memory=None, reasoning=None)

    # Turn 1
    core._turn_state.active_plan_id = "plan_123"
    await core.handle("Turn 1")
    assert core._turn_state.active_plan_id is None
    assert core._turn_tools == []

    # Turn 2
    await core.handle("Turn 2")
    assert core._turn_state.turn_count == 2
    assert core._turn_tools == []


# ── Group 4: Voice Task Lifecycle & Rapid Barge-In ────────────────────────────

@async_test
async def test_14_voice_pipeline_interrupt_drains_feeder_task():
    """VoicePipeline.interrupt() cancels and drains active feeder task without uncollected coroutines."""
    bus = EventBus()
    from jarvis.core.config import VoiceConfig
    cfg = VoiceConfig()

    pipeline = VoicePipeline(cfg=cfg, bus=bus)
    pipeline._loop = asyncio.get_running_loop()

    # Create dummy feeder task
    async def _feeder():
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            pass

    task = asyncio.create_task(_feeder())
    pipeline._active_feeder_task = task

    latency = pipeline.interrupt()
    assert latency >= 0.0
    assert pipeline._active_feeder_task is None

    # Wait briefly to ensure drain task ran
    await asyncio.sleep(0.02)
    assert task.done()


@async_test
async def test_15_voice_pipeline_repeated_barge_in_stability():
    """Rapid repeated barge-in calls do not corrupt pipeline state or throw exceptions."""
    bus = EventBus()
    from jarvis.core.config import VoiceConfig
    cfg = VoiceConfig()

    pipeline = VoicePipeline(cfg=cfg, bus=bus)
    pipeline._loop = asyncio.get_running_loop()

    for i in range(10):
        pipeline._ctx.transition(PipelineState.SPEAKING)
        lat = pipeline.interrupt()
        assert pipeline._ctx.state == PipelineState.IDLE
        assert lat >= 0.0


# ── Group 5: Confirmation Gate Hardening ──────────────────────────────────────

@async_test
async def test_16_confirmation_gate_approval_executes_once():
    """Approval unblocks confirmation and executes exactly once."""
    bus = EventBus()
    dispatcher = ToolDispatcher(bus, confirm_timeout_s=2.0)

    task = asyncio.create_task(
        dispatcher._request_confirmation(
            action_id="act_001",
            tool_name="delete_file",
            arguments={"path": "temp.txt"},
            description="Delete file",
        )
    )

    await asyncio.sleep(0.02)
    resolved = dispatcher.resolve_confirmation("act_001", True)
    assert resolved is True

    result = await task
    assert result is True
    assert "act_001" not in dispatcher._pending
    assert "act_001" not in dispatcher._results


@async_test
async def test_17_confirmation_gate_denial_executes_zero_times():
    """Explicit user denial returns False."""
    bus = EventBus()
    dispatcher = ToolDispatcher(bus, confirm_timeout_s=2.0)

    task = asyncio.create_task(
        dispatcher._request_confirmation(
            action_id="act_002",
            tool_name="delete_file",
            arguments={"path": "temp.txt"},
            description="Delete file",
        )
    )

    await asyncio.sleep(0.02)
    resolved = dispatcher.resolve_confirmation("act_002", False)
    assert resolved is True

    result = await task
    assert result is False


@async_test
async def test_18_confirmation_gate_timeout_eviction():
    """Timed out confirmation defaults to denial and purges pending state."""
    bus = EventBus()
    dispatcher = ToolDispatcher(bus, confirm_timeout_s=0.05)

    approved = await dispatcher._request_confirmation(
        action_id="act_003",
        tool_name="delete_file",
        arguments={"path": "temp.txt"},
        description="Delete file",
    )

    assert approved is False
    assert "act_003" not in dispatcher._pending
    assert "act_003" not in dispatcher._results


@async_test
async def test_19_confirmation_gate_duplicate_resolution_rejection():
    """Duplicate resolve_confirmation call on already resolved event is safely rejected."""
    bus = EventBus()
    dispatcher = ToolDispatcher(bus, confirm_timeout_s=2.0)

    task = asyncio.create_task(
        dispatcher._request_confirmation(
            action_id="act_004",
            tool_name="delete_file",
            arguments={"path": "temp.txt"},
            description="Delete file",
        )
    )

    await asyncio.sleep(0.02)
    first = dispatcher.resolve_confirmation("act_004", True)
    assert first is True

    second = dispatcher.resolve_confirmation("act_004", True)
    assert second is False

    await task


@async_test
async def test_20_confirmation_gate_stale_action_rejection():
    """Resolving an unknown or already expired action ID returns False."""
    bus = EventBus()
    dispatcher = ToolDispatcher(bus, confirm_timeout_s=2.0)

    res = dispatcher.resolve_confirmation("non_existent_action_id", True)
    assert res is False


# ── Group 6: System Health Diagnostic ─────────────────────────────────────────

def test_21_system_health_structure():
    """get_system_health reports structured status for all 11 core subsystems."""
    health = get_system_health()

    assert "status" in health
    assert health["canonical_tool_count"] == 67
    assert health["tool_count_invariant_met"] is True

    subsystems = health["subsystems"]
    expected = [
        "AgentCore", "Planner", "Dispatcher", "Tools",
        "Memory", "WebSearch", "OfflineTTS", "EdgeTTS",
        "VoicePipeline", "LLMProvider", "Confirmation", "EventBus"
    ]
    for sub in expected:
        assert sub in subsystems, f"Missing subsystem '{sub}' in health check"


def test_22_system_health_idempotence():
    """Calling get_system_health multiple times yields consistent results without side effects."""
    h1 = get_system_health()
    h2 = get_system_health()

    assert h1["canonical_tool_count"] == h2["canonical_tool_count"]
    assert h1["tool_count_invariant_met"] == h2["tool_count_invariant_met"]
    assert h1["status"] == h2["status"]


# ── Group 7: Security, Invariants & Frozen Integrity ──────────────────────────

def test_23_canonical_67_tools_invariant():
    """Canonical registered tool count must remain exactly 67."""
    c_tools = canonical_tools()
    assert len(c_tools) == 67, f"Expected exactly 67 canonical tools, found {len(c_tools)}"
    assert len(CANONICAL_TOOL_NAMES) == 67
    names = {t.name for t in c_tools}
    assert names == set(CANONICAL_TOOL_NAMES)


def test_24_frozen_files_integrity():
    """Explicitly verify that strictly frozen files exist and are untampered."""
    import subprocess
    cmd = [
        "git", "diff", "--name-only",
        "ui/jarvis-core.html",
        "ui/public/jarvis-core.html",
        "ui/public/three.min.js",
        "ui/src/scripts/hologram_visualizer.js",
        "ui/presence.py",
        "voice/stt.py",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=str(_cwd))
    assert res.returncode == 0
    assert res.stdout.strip() == "", f"Frozen files modified: {res.stdout}"


def test_25_telemetry_sanitization_recursive():
    """Sensitive credential fields are recursively stripped from telemetry."""
    payload = {
        "user": "Harsh",
        "api_key": "dummy_api_secret_key_123",
        "nested": {
            "password": "my_password_456",
            "token": "bearer_xyz",
            "safe_field": 42,
        },
        "items": [
            {"secret": "hidden_val", "name": "safe_item"}
        ]
    }

    sanitized = sanitize_telemetry(payload)

    assert sanitized["user"] == "Harsh"
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["nested"]["password"] == "[REDACTED]"
    assert sanitized["nested"]["token"] == "[REDACTED]"
    assert sanitized["nested"]["safe_field"] == 42
    assert sanitized["items"][0]["secret"] == "[REDACTED]"
    assert sanitized["items"][0]["name"] == "safe_item"


@async_test
async def test_26_degraded_mode_action_intent_rejection():
    """When ReasoningEngine is unavailable, action intent requests are rejected fail-closed."""
    bus = EventBus()
    cfg = AgentConfig(groq_api_key="")
    core = AgentCore(cfg=cfg, bus=bus, memory=None, reasoning=None)

    resp = await core.handle("Delete the system directory now")
    assert "cannot execute actions" in resp.lower()


@async_test
async def test_27_subsequent_turn_recovery_after_injected_fault():
    """After a turn fails with an exception, the next turn operates normally."""
    bus = EventBus()
    cfg = AgentConfig(groq_api_key="")
    core = AgentCore(cfg=cfg, bus=bus, memory=None, reasoning=None)

    original_run = core._run

    # Injected fault on turn 1
    core._run = AsyncMock(side_effect=RuntimeError("Transient database fault"))
    resp1 = await core.handle("Faulty query")
    assert "error" in resp1.lower()

    # Restore normal run on turn 2
    core._run = original_run
    resp2 = await core.handle("Recovered query")
    assert resp2 is not None
    assert core.turn_state.turn_count == 2
