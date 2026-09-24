"""
tests/test_phase10_2_34_stream_lifecycle.py
Phase 10.2.34 -- Streaming Playback Pre-Interrupt Parity & Wake Sound Turn Arbitration Suite
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import AsyncIterator, List, Tuple
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(PROJECT_ROOT.name)

import jarvis.agent.tools  # noqa: E402 -- registers all 67 tools

from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.pipeline import PipelineState, VoicePipeline


def _make_pipeline(sounds_enabled: bool = True, wake_sound: str = "test_chime.wav") -> Tuple[VoicePipeline, type]:
    cfg = MagicMock()
    cfg.sample_rate = 16000
    cfg.chunk_frames = 480
    cfg.follow_up_dwell_s = 5.0
    cfg.sounds_enabled = sounds_enabled
    cfg.wake_sound = wake_sound
    cfg.wake_engine = "mock"
    cfg.stt_engine = "mock"
    cfg.tts_engine = "mock"
    cfg.input_device_index = None
    cfg.max_record_s = 30.0
    cfg.silence_timeout_s = 0.8
    cfg.wake_cooldown_s = 1.0
    bus = MagicMock()
    bus.emit = AsyncMock()
    bus.emit_sync = MagicMock()
    p = VoicePipeline.__new__(VoicePipeline)
    VoicePipeline.__init__(p, cfg, bus)
    p._wake = p._vad = p._stt = None
    tts = MagicMock()
    tts._is_speaking = False
    tts._set_interrupt = MagicMock()
    p._tts = tts
    pb = MagicMock()
    pb.interrupt = MagicMock(return_value=0.0)
    pb.last_barge_in_metrics = {}
    pb.is_playing = False
    p._playback = pb
    return p, PipelineState


class TestStreamingPlaybackPreInterrupt(unittest.IsolatedAsyncioTestCase):
    """Verifies AudioPlayer/InterruptiblePlayback streaming interrupt fast-exit and state preservation."""

    async def test_01_play_stream_chunks_pre_empted_by_interrupt(self):
        player = InterruptiblePlayback()
        player._interrupt_flag.set()

        chunks_consumed = []

        async def sample_chunks() -> AsyncIterator[Tuple[np.ndarray, int]]:
            chunks_consumed.append(1)
            yield np.zeros(1600, dtype=np.float32), 16000

        result = await player.play_stream_chunks(sample_chunks())

        self.assertFalse(result)
        self.assertFalse(player.is_playing)
        # Verify iterator was never consumed
        self.assertEqual(len(chunks_consumed), 0)

    async def test_02_play_stream_chunks_clears_flag_and_plays_mocked(self):
        player = InterruptiblePlayback()
        self.assertFalse(player._interrupt_flag.is_set())

        async def sample_chunks() -> AsyncIterator[Tuple[np.ndarray, int]]:
            yield np.zeros(3200, dtype=np.float32), 16000

        mock_stream = MagicMock()

        with patch("sounddevice.OutputStream", return_value=mock_stream):
            result = await player.play_stream_chunks(sample_chunks())

        self.assertTrue(result)
        self.assertFalse(player.is_playing)
        self.assertTrue(mock_stream.stop.called)
        self.assertTrue(mock_stream.close.called)

    async def test_03_play_stream_chunks_interrupt_mid_stream(self):
        player = InterruptiblePlayback()

        async def sample_chunks() -> AsyncIterator[Tuple[np.ndarray, int]]:
            yield np.zeros(1600, dtype=np.float32), 16000
            player.interrupt()
            yield np.zeros(1600, dtype=np.float32), 16000

        mock_stream = MagicMock()

        with patch("sounddevice.OutputStream", return_value=mock_stream):
            result = await player.play_stream_chunks(sample_chunks())

        self.assertFalse(result)
        self.assertFalse(player.is_playing)


class TestWakeSequenceTurnArbitration(unittest.IsolatedAsyncioTestCase):
    """Verifies VoicePipeline._do_wake_sequence() turn-generation protection across sound playback."""

    async def test_01_wake_sequence_aborts_if_interrupted_during_sound(self):
        p, _ = _make_pipeline(sounds_enabled=True, wake_sound="test_chime.wav")

        collect_mock = AsyncMock()
        p._do_collect_and_transcribe = collect_mock

        async def mock_play_sound(path: str):
            p.interrupt()

        p._play_sound_file = AsyncMock(side_effect=mock_play_sound)

        await p._do_wake_sequence(barge_in=False)

        p._play_sound_file.assert_awaited_once_with("test_chime.wav")
        collect_mock.assert_not_called()

    async def test_02_wake_sequence_proceeds_when_turn_valid(self):
        p, _ = _make_pipeline(sounds_enabled=True, wake_sound="test_chime.wav")

        collect_mock = AsyncMock()
        p._do_collect_and_transcribe = collect_mock
        p._play_sound_file = AsyncMock()

        await p._do_wake_sequence(barge_in=False)

        p._play_sound_file.assert_awaited_once_with("test_chime.wav")
        collect_mock.assert_awaited_once()

    async def test_03_wake_sequence_aborts_if_superseded_by_new_wake_turn(self):
        p, _ = _make_pipeline(sounds_enabled=True, wake_sound="test_chime.wav")

        collected_turns: List[int] = []

        async def fake_collect():
            collected_turns.append(p._turn_generation)

        p._do_collect_and_transcribe = AsyncMock(side_effect=fake_collect)

        async def mock_play_sound(path: str):
            p._turn_generation += 1

        p._play_sound_file = AsyncMock(side_effect=mock_play_sound)

        await p._do_wake_sequence(barge_in=False)

        self.assertEqual(len(collected_turns), 0)

    async def test_04_wake_sequence_barge_in_skips_sound_and_collects(self):
        p, _ = _make_pipeline(sounds_enabled=True, wake_sound="test_chime.wav")

        collect_mock = AsyncMock()
        p._do_collect_and_transcribe = collect_mock
        p._play_sound_file = AsyncMock()

        await p._do_wake_sequence(barge_in=True)

        p._play_sound_file.assert_not_called()
        collect_mock.assert_awaited_once()
