"""Tests for proactive_speech_enabled and QuotaManager Gemini RPM cap."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from runtime.proactivity import ProactivityEngine, EventImportance, PrivacyClassification


@pytest.mark.asyncio
async def test_proactive_speech_suppressed_when_disabled(monkeypatch):
    bus = MagicMock()
    bus.emit = AsyncMock()
    vp = MagicMock()
    vp.speak = AsyncMock()

    pro = ProactivityEngine(bus=bus, voice_pipeline=vp)
    monkeypatch.setattr(
        "core.config.get_config",
        lambda: SimpleNamespace(proactive_speech_enabled=False),
    )

    await pro.process_signal(
        title="Test",
        message="Test alert",
        importance=EventImportance.IMPORTANT,
        category="system",
        privacy=PrivacyClassification.PUBLIC,
    )
    vp.speak.assert_not_called()
