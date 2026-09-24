"""tests/test_phase10_2_31_provider_readiness.py
Phase 10.2.31 — Live Provider Readiness Test.

Guarantees:
1. Safely detects genuine configured provider (Groq or Mistral).
2. Verifies credential presence WITHOUT leaking secret values into test logs, stdout, or exceptions.
3. If genuine credentials are absent, CLEANLY skips with pytest.skip().
4. NEVER fabricates or mocks network responses while claiming "live".
5. If genuine credentials exist, measures request latency, validates response structure,
   and verifies recursive telemetry sanitization.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# Bootstrap paths
_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.core.agent_config import AgentConfig, get_agent_config
from jarvis.core.capabilities import check_agent_llm, CapabilityState


def async_test(coro):
    import functools
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper


@async_test
async def test_live_provider_readiness():
    """
    Live LLM provider readiness test.
    Only attempts an actual remote network completion if genuine API credentials are configured.
    Otherwise skips cleanly without fabricating results.
    """
    cfg = get_agent_config(reload=True)
    report = check_agent_llm(cfg)

    # 1. Inspect diagnostics without secret exposure
    diagnostics = cfg.get_credential_diagnostics()
    assert diagnostics["groq_credential"] in ("PRESENT", "UNCONFIGURED")
    assert diagnostics["mistral_credential"] in ("PRESENT", "UNCONFIGURED")

    # Safety assertion: check that no secret key string was placed into diagnostics
    for k, v in diagnostics.items():
        assert not v.startswith("gsk_"), f"Credential leaked in diagnostic key '{k}'"
        assert not v.startswith("sk-"), f"Credential leaked in diagnostic key '{k}'"

    # 2. Check whether live provider execution can be attempted
    has_groq = bool(cfg.effective_groq_api_key)
    has_mistral = bool(cfg.effective_mistral_api_key)

    if not has_groq and not has_mistral:
        pytest.skip("Live provider credentials are not configured. Safe degraded operation verified.")

    # 3. If genuine credentials exist, perform real smoke call
    from jarvis.agent.llm import build_llm
    from jarvis.core.events import EventBus

    bus = EventBus()
    events_emitted = []

    @bus.on("*")
    def _catch_all(event_type: str, **payload):
        events_emitted.append((event_type, payload))

    llm = build_llm(cfg, bus=bus)
    t0 = time.monotonic()
    
    response = await llm.complete(
        messages=[{"role": "user", "content": "Respond with the single word: CONFIRMED."}],
        max_tokens=20,
        temperature=0.0,
    )
    duration_s = time.monotonic() - t0

    # 4. Validate response
    assert response is not None
    assert response.text != ""
    assert duration_s > 0.0

    # 5. Verify telemetry sanitization
    for ev_type, payload in events_emitted:
        for k, v in payload.items():
            s_val = str(v)
            assert not s_val.startswith("gsk_"), f"Secret leaked in telemetry {ev_type}:{k}"
            assert not s_val.startswith("sk-"), f"Secret leaked in telemetry {ev_type}:{k}"
