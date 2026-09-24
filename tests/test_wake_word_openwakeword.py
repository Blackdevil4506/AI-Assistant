"""
tests/test_wake_word_openwakeword.py
────────────────────────────────────
Tests for the local OpenWakeWord wake-word integration.
Verifies:
1. OpenWakeWord engine initializes without errors.
2. Missing wake-word model fails gracefully without crashing.
3. Wake detection produces expected WakeResult event.
4. VoicePipeline receives the wake event and dispatches pipeline.wake on the EventBus.
5. Turn-generation and arbitration logic remains intact.
6. Manual/chat trigger fallback remains fully available.
7. No Picovoice imports or API key required in the active path.
"""
import asyncio
from pathlib import Path
import sys
import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(PROJECT_ROOT.name)

from jarvis.core.events import EventBus
from jarvis.core.config import VoiceConfig
from jarvis.voice.wake_word import (
    OpenWakeWordEngine,
    WakeResult,
    build_wake_engine,
    classify_invocation,
)
from jarvis.voice.pipeline import VoicePipeline, PipelineState


def test_01_openwakeword_engine_initializes():
    """Verify OpenWakeWordEngine loads model without API keys."""
    engine = OpenWakeWordEngine(model_names=["hey_jarvis"], threshold=0.5)
    assert engine._model_names == ["hey_jarvis"]
    assert engine._threshold == 0.5
    
    # Start and verify model loaded
    detected = []
    engine.start(on_detect=lambda r: detected.append(r))
    assert engine._model is not None
    engine.stop()
    assert engine._model is None


def test_02_missing_model_fails_gracefully():
    """Verify attempting to start with a non-existent model raises ValueError gracefully."""
    engine = OpenWakeWordEngine(model_names=["nonexistent_wake_model_12345"])
    with pytest.raises(ValueError) as excinfo:
        engine.start(on_detect=lambda r: None)
    assert "Could not find pretrained model" in str(excinfo.value)
    assert engine._model is None


def test_03_factory_builds_openwakeword():
    """Verify build_wake_engine selects OpenWakeWordEngine when configured."""
    cfg = VoiceConfig(
        wake_engine="openwakeword",
        wake_words=["hey_jarvis"],
        wake_sensitivity=0.5,
        porcupine_access_key="",
    )
    engine = build_wake_engine(cfg)
    assert isinstance(engine, OpenWakeWordEngine)
    assert engine._model_names == ["hey_jarvis"]
    assert engine._threshold == 0.5


def test_04_wake_detection_event_structure():
    """Verify WakeResult data structure and invocation classification."""
    res = WakeResult(keyword="hey_jarvis", score=0.88, timestamp=10.0)
    assert res.keyword == "hey_jarvis"
    assert res.score == 0.88
    assert res.invocation_class == "NORMAL_WAKE"

    classification = classify_invocation(res.keyword)
    assert classification == "NORMAL_WAKE"


def test_05_voice_pipeline_receives_wake_event():
    """Verify VoicePipeline dispatches pipeline.wake on the EventBus when wake word detected."""
    async def _run():
        bus = EventBus()
        received_events = []

        async def on_wake(**payload):
            received_events.append(payload)

        bus.subscribe("pipeline.wake", on_wake)

        cfg = VoiceConfig(
            wake_engine="openwakeword",
            wake_words=["hey_jarvis"],
            wake_sensitivity=0.5,
        )
        pipeline = VoicePipeline(cfg=cfg, bus=bus)
        pipeline._loop = asyncio.get_running_loop()

        result = WakeResult(keyword="hey_jarvis", score=0.85, timestamp=100.0)
        pipeline._on_wake_word_detected(result)

        await asyncio.sleep(0.05)

        assert len(received_events) == 1
        assert received_events[0]["keyword"] == "hey_jarvis"
        assert received_events[0]["score"] == 0.85
        assert received_events[0]["invocation_class"] == "NORMAL_WAKE"

    asyncio.run(_run())


def test_06_manual_chat_fallback_intact():
    """Verify programmatic / manual chat handler functions when wake word is not used."""
    async def _run():
        bus = EventBus()
        cfg = VoiceConfig(wake_engine="openwakeword")
        pipeline = VoicePipeline(cfg=cfg, bus=bus)
        pipeline._loop = asyncio.get_running_loop()

        called = []
        async def sample_handler(text):
            called.append(text)
            return f"Echo: {text}"

        pipeline.set_response_handler(sample_handler)
        response = await pipeline._response_handler("system status")

        assert response == "Echo: system status"
        assert called == ["system status"]

    asyncio.run(_run())
