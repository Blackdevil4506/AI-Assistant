import pytest
import asyncio
import numpy as np
import time
import sys
from pathlib import Path
from typing import AsyncIterator, Tuple

_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.agent.ttfa_metrics import TTFATracker
from jarvis.voice.sentence_boundary import SentenceBoundaryDetector
from jarvis.voice.synthesis_pool import SpeechSynthesisWorkerPool
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.tts import TTSEngine


class DummyTTSEngine(TTSEngine):
    """Deterministic mock TTS engine generating 16kHz audio chunks."""

    def __init__(self, delay: float = 0.01) -> None:
        super().__init__()
        self.delay = delay
        self.call_count = 0

    async def synthesize(self, text: str, **kwargs) -> bytes:
        self.call_count += 1
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        num_samples = int(16000 * 0.1)
        t = np.linspace(0, 0.1, num_samples, endpoint=False)
        waveform = (np.sin(2 * np.pi * 440 * t) * 16384).astype(np.int16)
        return waveform.tobytes()

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        audio = await self.synthesize(text)
        yield audio


def test_sentence_boundary_detector():
    detector = SentenceBoundaryDetector(min_clause_chars=10, max_clause_chars=200)
    tokens = ["Hello", " world!", " This", " is", " the", " second", " sentence.", " And", " third."]
    results = []
    for token in tokens:
        sentences = detector.feed(token)
        results.extend(sentences)
    trailing = detector.flush()
    if trailing:
        results.append(trailing)

    assert len(results) >= 2
    assert any("Hello world!" in s for s in results)
    assert any("second sentence." in s for s in results)


def test_ttfa_tracker_recording():
    from jarvis.reasoning.turn_classifier import TurnClassification

    tracker = TTFATracker()
    t0 = time.monotonic()

    m = tracker.start_measurement(
        turn_id="test-turn-1",
        classification=TurnClassification.NEW_DIRECTIVE,
        transcript_ts=t0,
    )
    assert m is not None
    assert m.turn_id == "test-turn-1"
    assert m.transcript_ts == t0

    # Simulate ACK PCM delivery at +120ms
    t_ack = t0 + 0.12
    tracker.record_ack_pcm(m, pcm_ts=t_ack)
    assert m.ack_ttfa_ms == pytest.approx(120.0, abs=1.0)

    # Simulate final response PCM delivery at +420ms
    t_resp = t0 + 0.42
    tracker.record_response_pcm(m, pcm_ts=t_resp)
    assert m.response_ttfa_ms == pytest.approx(420.0, abs=1.0)


def test_synthesis_worker_pool_ordering():
    async def _test():
        tts = DummyTTSEngine(delay=0.02)
        pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)

        await pool.start()
        await pool.submit_sentence("Sentence number one.")
        await pool.submit_sentence("Sentence number two.")
        await pool.submit_sentence("Sentence number three.")
        await pool.finish_input()

        received = []
        async for chunk, sr in pool.stream_audio_chunks():
            assert sr == 16000
            assert isinstance(chunk, np.ndarray)
            received.append(chunk)

        await pool.stop()
        assert len(received) == 3
        assert tts.call_count == 3

    asyncio.run(_test())


def test_interruptible_playback_stop():
    async def _test():
        playback = InterruptiblePlayback()
        assert not playback.is_playing

        async def sample_generator():
            for _ in range(10):
                yield np.zeros((1600, 1), dtype=np.float32), 16000
                await asyncio.sleep(0.01)

        play_task = asyncio.create_task(playback.play_stream_chunks(sample_generator()))
        await asyncio.sleep(0.02)

        latency = playback.interrupt(t_detect=time.monotonic())
        assert latency >= 0.0
        await play_task
        assert not playback.is_playing

    asyncio.run(_test())
