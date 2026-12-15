"""Tests for centralized secret redaction, STT hallucination filter, and Gemini 12 RPM cap."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.ai.quota_manager import QuotaManager
from core.redaction import HIDDEN, redact_secrets
from voice.pipeline import VoicePipeline


def test_redact_secrets_patterns_and_env(monkeypatch):
    monkeypatch.setenv("TEST_DUMMY_API_KEY", "super_secret_env_val_999")
    raw = (
        "key=AIzaSyDummyKey1234567890123456789012345 "
        "token=gsk_123456789012345678901234567890123456789012345678 "
        "Your OTP is 482913. "
        "env=super_secret_env_val_999"
    )
    cleaned = redact_secrets(raw)
    assert "AIzaSyDummyKey" not in cleaned
    assert "gsk_1234567890" not in cleaned
    assert "482913" not in cleaned
    assert "super_secret_env_val_999" not in cleaned
    assert HIDDEN in cleaned


@pytest.mark.asyncio
async def test_stt_hallucination_filter_drops_noise_keeps_okay():
    vp = VoicePipeline.__new__(VoicePipeline)
    vp._enter_follow_up_or_idle = MagicMock()
    vp._ctx = SimpleNamespace(transition=MagicMock())
    vp._emit_state = AsyncMock()
    vp._response_handler = AsyncMock(return_value="Sure")
    vp._do_speak = AsyncMock()

    for bad in (".", "!", "thank you.", "You", "bye!", "Thanks for watching."):
        vp._response_handler.reset_mock()
        await vp._do_thinking(bad)
        vp._response_handler.assert_not_called()

    await vp._do_thinking("okay")
    vp._response_handler.assert_called_once_with("okay")


def test_quota_manager_gemini_12_rpm_cap():
    qm = QuotaManager()
    for _ in range(12):
        assert qm.is_available("gemini") is True
        qm.record_request("gemini")
    assert qm.is_available("gemini") is False
