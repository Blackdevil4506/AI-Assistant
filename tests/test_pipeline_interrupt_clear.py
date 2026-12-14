"""Tests that VoicePipeline clears stale playback interrupt flags on new turns."""
import asyncio
import io
from unittest.mock import patch

import numpy as np
import pytest
from scipy.io import wavfile

from agent.cognitive_stream import CognitiveStreamSession
from core.config import get_config
from core.events import EventBus
from voice.pipeline import VoicePipeline


class _FakeStream:
    writes = []

    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass

    def write(self, data):
        _FakeStream.writes.append(len(data))

    def stop(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class _FakeTTS:
    def __init__(self, on_synth=None):
        t = np.linspace(0, 0.2, int(24000 * 0.2), dtype=np.float32)
        pcm16 = (0.1 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
        buf = io.BytesIO()
        wavfile.write(buf, 24000, pcm16)
        self._wav = buf.getvalue()
        self._on_synth = on_synth

    async def synthesize(self, text: str, **kwargs) -> bytes:
        if self._on_synth:
            self._on_synth()
        return self._wav

    def synthesize_sync(self, text: str, **kwargs) -> bytes:
        if self._on_synth:
            self._on_synth()
        return self._wav


@pytest.mark.asyncio
async def test_do_speak_plays_after_prior_interrupt():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        vp = VoicePipeline(cfg=get_config(), bus=EventBus())
        vp._tts = _FakeTTS()
        vp._loop = asyncio.get_running_loop()
        vp.interrupt()
        await vp._do_speak("Hello there.")
        assert len(_FakeStream.writes) > 0


@pytest.mark.asyncio
async def test_streaming_plays_after_prior_interrupt():
    _FakeStream.writes.clear()
    bus = EventBus()
    with patch("sounddevice.OutputStream", _FakeStream):
        vp = VoicePipeline(cfg=get_config(), bus=bus)
        vp._tts = _FakeTTS()
        vp._loop = asyncio.get_running_loop()
        vp.interrupt()

        class _FakeAgent:
            async def handle_stream(self, transcript, transcript_ts=None):
                s = CognitiveStreamSession(turn_id="t1", bus=bus)
                await s.process_response_string("Hello there.")
                return s

        await vp._do_streaming_thinking(_FakeAgent(), "hi")
        assert len(_FakeStream.writes) > 0


@pytest.mark.asyncio
async def test_interrupt_during_synthesis_preempts_playback():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        vp = VoicePipeline(cfg=get_config(), bus=EventBus())
        vp._tts = _FakeTTS(on_synth=vp.interrupt)
        vp._loop = asyncio.get_running_loop()
        await vp._do_speak("Hello there.")
        assert len(_FakeStream.writes) == 0
        assert vp._playback._interrupt_flag.is_set()


@pytest.mark.asyncio
async def test_muted_pipeline_does_not_speak():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        vp = VoicePipeline(cfg=get_config(), bus=EventBus())
        vp._tts = _FakeTTS()
        vp._loop = asyncio.get_running_loop()
        vp._is_muted = True
        await vp._do_speak("Hello there.")
        assert len(_FakeStream.writes) == 0
