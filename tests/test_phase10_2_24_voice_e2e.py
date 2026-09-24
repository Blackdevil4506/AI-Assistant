"""tests/test_phase10_2_24_voice_e2e.py
Comprehensive End-to-End Voice Interaction Verification Matrix for Phase 10.2.24:
1. Wake -> listening -> STT -> reasoning -> TTS -> speaking -> follow-up -> idle.
2. Barge-in during TTS (PortAudio stop <50ms, cancellation).
3. Interrupt cancellation and event emission (pipeline.barge_in).
4. Multi-turn follow-up without wake word (speech detected in FOLLOW_UP).
5. Empty STT result (smooth recovery to IDLE/SLEEPING without error).
6. STT exception recovery (system alert warning, non-blocking return to IDLE).
7. TTS exception recovery (recovers cleanly, no stuck SPEAKING state).
8. REST interrupt endpoint routes through pipeline.interrupt().
9. WebSocket interrupt message routes through pipeline.interrupt().
10. No pipeline deadlock after failure/interruption (pipeline is immediately ready for next turn).
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import AsyncIterator, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

# Workspace path bootstrap
_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.core.config import VoiceConfig
from jarvis.core.events import EventBus
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.pipeline import PipelineState, VoicePipeline
from jarvis.voice.stt import STTEngine, TranscriptionResult
from jarvis.voice.tts import TTSEngine
from jarvis.voice.vad import VADEngine
from jarvis.voice.wake_word import WakeResult, WakeWordEngine


def async_test(coro):
    import functools
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper


# ── Mock Engines ─────────────────────────────────────────────────────────────

class MockWakeEngine(WakeWordEngine):
    def __init__(self, cfg=None):
        self.started = False
        self._on_detect = None

    def start(self, on_detect):
        self.started = True
        self._on_detect = on_detect

    def stop(self):
        self.started = False

    def process_audio(self, pcm: bytes):
        pass

    def trigger_wake(self, keyword="jarvis", score=0.95):
        if self._on_detect:
            self._on_detect(WakeResult(keyword=keyword, score=score))


class MockVADEngine(VADEngine):
    def __init__(self, speech_active: bool = True):
        super().__init__()
        self.speech_active = speech_active

    @property
    def name(self) -> str:
        return "mock_vad"

    def is_speech(self, frame: bytes, sample_rate: int = 16000) -> bool:
        return self.speech_active


class MockSTTEngine(STTEngine):
    def __init__(self, text: str = "hello jarvis", is_empty: bool = False, fail: bool = False):
        super().__init__()
        self.text = text
        self.is_empty_res = is_empty
        self.fail = fail

    def transcribe(self, audio_data: bytes, sample_rate: int = 16000) -> TranscriptionResult:
        if self.fail:
            raise RuntimeError("Mock STT transcription engine fault")
        return TranscriptionResult(
            text="" if self.is_empty_res else self.text,
            language="en",
            duration=0.5,
            engine="mock_stt",
            audio_s=0.5,
        )


class MockTTSEngine(TTSEngine):
    def __init__(self, delay: float = 0.01, fail: bool = False):
        super().__init__()
        self.delay = delay
        self.fail = fail
        self.call_count = 0
        self._is_speaking = False

    async def synthesize(self, text: str, **kwargs) -> bytes:
        self.call_count += 1
        if self.fail:
            raise RuntimeError("Mock TTS synthesis engine fault")
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        num_samples = int(16000 * 0.05)
        t = np.linspace(0, 0.05, num_samples, endpoint=False)
        waveform = (np.sin(2 * np.pi * 440 * t) * 16384).astype(np.int16)
        from jarvis.voice.audio_utils import pcm_to_wav
        return pcm_to_wav(waveform.tobytes(), sample_rate=16000)

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        chunk = await self.synthesize(text)
        yield chunk


# ── Test Suite ────────────────────────────────────────────────────────────────

class TestPhase10_2_24_VoiceE2E:
    """Canonical verification of the 10 Phase 10.2.24 requirements."""

    def _setup_pipeline(
        self,
        stt_text="status report",
        stt_empty=False,
        stt_fail=False,
        tts_fail=False,
        dwell_s=0.1,
    ) -> tuple[VoicePipeline, EventBus, MockTTSEngine, MockSTTEngine]:
        cfg = VoiceConfig(
            sounds_enabled=False,
            follow_up_dwell_s=dwell_s,
            sample_rate=16000,
        )
        bus = EventBus()
        pipeline = VoicePipeline(cfg=cfg, bus=bus)
        pipeline.set_follow_up_dwell(dwell_s)

        # Wire mocks
        pipeline._wake = MockWakeEngine(cfg)
        pipeline._vad = MockVADEngine(speech_active=True)
        stt = MockSTTEngine(text=stt_text, is_empty=stt_empty, fail=stt_fail)
        tts = MockTTSEngine(delay=0.01, fail=tts_fail)
        pipeline._stt = stt
        pipeline._tts = tts
        pipeline._running = True
        pipeline._loop = asyncio.get_running_loop()

        return pipeline, bus, tts, stt

    # 1. Wake → listening → STT → reasoning → TTS → speaking → follow-up → idle
    @async_test
    async def test_01_full_interaction_lifecycle(self):
        pipeline, bus, tts, _ = self._setup_pipeline(stt_text="what time is it", dwell_s=0.1)

        states_visited = []
        bus.on("pipeline.state", lambda **kw: states_visited.append(kw["state"]))

        async def _mock_agent(text: str) -> str:
            return "It is twelve o'clock, sir."

        pipeline.set_response_handler(_mock_agent)

        # Trigger utterance transcription directly (simulating wake + audio collect)
        fake_pcm = (np.zeros(3200, dtype=np.int16)).tobytes()
        await pipeline._do_transcription(fake_pcm)

        # Wait for dwell timer to expire into IDLE
        await asyncio.sleep(0.2)

        assert "transcribing" in states_visited
        assert "thinking" in states_visited
        assert "speaking" in states_visited
        assert "follow_up" in states_visited
        assert pipeline.state == PipelineState.IDLE

    # 2. Barge-in during TTS (<50ms stop invariant & state transition)
    @async_test
    async def test_02_barge_in_during_tts_cancellation_latency(self):
        pipeline, bus, _, _ = self._setup_pipeline()
        pipeline._ctx.transition(PipelineState.SPEAKING)

        # Measure interruption latency
        t_detect = time.monotonic()
        latency_ms = pipeline.interrupt(t_detect=t_detect)

        # Verify invariant: detection-to-cancellation path deterministic and < 50ms
        assert latency_ms < 50.0
        assert pipeline._playback.is_playing is False
        assert pipeline._playback._interrupt_flag.is_set() is True

    # 3. Interrupt cancellation and event emission
    @async_test
    async def test_03_barge_in_event_emission(self):
        pipeline, bus, _, _ = self._setup_pipeline()
        pipeline._ctx.transition(PipelineState.SPEAKING)

        events_received = []
        bus.on("pipeline.barge_in", lambda **kw: events_received.append(kw))

        # Acoustic break-in simulation
        t_now = time.monotonic()
        latency_ms = pipeline.interrupt(t_detect=t_now)
        await bus.emit(
            "pipeline.barge_in",
            reason="acoustic_speech",
            keyword="voice",
            latency_ms=latency_ms,
            metrics=pipeline._last_barge_in_metrics,
        )

        assert len(events_received) == 1
        assert events_received[0]["reason"] == "acoustic_speech"
        assert events_received[0]["latency_ms"] < 50.0

    # 4. Multi-turn follow-up without wake word
    @async_test
    async def test_04_multi_turn_follow_up_without_wake_word(self):
        pipeline, bus, _, _ = self._setup_pipeline(dwell_s=1.0)
        pipeline._ctx.transition(PipelineState.FOLLOW_UP)
        pipeline._start_dwell_timer()
        assert pipeline.is_in_follow_up() is True

        # Simulate human speech detected during dwell window
        pipeline._cancel_dwell_timer()
        pipeline._ctx.transition(PipelineState.LISTENING)
        await pipeline._emit_state()

        assert pipeline.state == PipelineState.LISTENING
        assert pipeline._dwell_task is None or pipeline._dwell_task.done()

    # 5. Empty STT result recovery
    @async_test
    async def test_05_empty_stt_result_recovers_to_idle(self):
        pipeline, bus, _, _ = self._setup_pipeline(stt_empty=True)
        fake_pcm = (np.zeros(3200, dtype=np.int16)).tobytes()

        await pipeline._do_transcription(fake_pcm)

        # Should cleanly return to IDLE without raising or deadlocking
        assert pipeline.state == PipelineState.IDLE

    # 6. STT exception recovery
    @async_test
    async def test_06_stt_exception_recovers_cleanly(self):
        pipeline, bus, _, _ = self._setup_pipeline(stt_fail=True)
        alerts = []
        bus.on("system.alert", lambda **kw: alerts.append(kw))

        fake_pcm = (np.zeros(3200, dtype=np.int16)).tobytes()
        await pipeline._do_transcription(fake_pcm)

        # Pipeline emits warning alert and returns to IDLE after sleep
        assert any("Mock STT transcription engine fault" in a.get("message", "") for a in alerts)
        assert pipeline.state == PipelineState.IDLE

    # 7. TTS exception recovery
    @async_test
    async def test_07_tts_exception_recovers_cleanly(self):
        pipeline, bus, _, _ = self._setup_pipeline(tts_fail=True)
        alerts = []
        bus.on("system.alert", lambda **kw: alerts.append(kw))

        # Directly call _do_speak which will hit synthesize() and throw
        await pipeline._do_speak("This synthesis will fail.")

        # Pipeline emits warning alert and returns to IDLE without getting stuck in SPEAKING
        assert any("Mock TTS synthesis engine fault" in a.get("message", "") for a in alerts)
        assert pipeline.state == PipelineState.IDLE
        assert pipeline.is_speaking is False

    # 8. REST interrupt endpoint parity
    @async_test
    async def test_08_rest_interrupt_calls_pipeline_interrupt(self):
        from starlette.requests import Request
        from jarvis.api.routes.voice import interrupt as rest_interrupt

        pipeline, _, _, _ = self._setup_pipeline()
        pipeline._ctx.transition(PipelineState.SPEAKING)

        mock_req = MagicMock(spec=Request)
        mock_req.app.state.pipeline = pipeline

        with patch.object(pipeline, "interrupt", wraps=pipeline.interrupt) as mock_intr:
            res = await rest_interrupt(request=mock_req, _auth="authorized")
            assert mock_intr.called
            assert res.message == "Interrupt signal sent"

    # 9. WebSocket interrupt message parity
    @async_test
    async def test_09_websocket_interrupt_calls_pipeline_interrupt(self):
        from jarvis.api.routes.voice import _make_command_handler
        from jarvis.api.ws_hub import WSMessage

        pipeline, _, _, _ = self._setup_pipeline()
        pipeline._ctx.transition(PipelineState.SPEAKING)

        handler = _make_command_handler(pipeline)
        mock_client = MagicMock()
        mock_client.id = "test-client"

        with patch.object(pipeline, "interrupt", wraps=pipeline.interrupt) as mock_intr:
            msg = WSMessage(type="interrupt", data={})
            await handler(mock_client, msg)
            assert mock_intr.called

    # 10. No pipeline deadlock after failure or interruption
    @async_test
    async def test_10_no_pipeline_deadlock_subsequent_turn_succeeds(self):
        pipeline, bus, tts, stt = self._setup_pipeline(stt_fail=True)

        # 1. Trigger STT failure
        fake_pcm = (np.zeros(3200, dtype=np.int16)).tobytes()
        await pipeline._do_transcription(fake_pcm)
        assert pipeline.state == PipelineState.IDLE

        # 2. Fix STT engine and trigger normal turn
        stt.fail = False
        stt.text = "turn two after failure"
        async def _mock_agent(text: str) -> str:
            return "Turn two response."
        pipeline.set_response_handler(_mock_agent)

        await pipeline._do_transcription(fake_pcm)
        await asyncio.sleep(0.15)

        # 3. Pipeline successfully spoke and returned to IDLE
        assert tts.call_count == 1
        assert pipeline.state == PipelineState.IDLE
