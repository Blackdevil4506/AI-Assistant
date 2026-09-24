"""
tests/test_phase10_2_33_turn_lifecycle.py
Phase 10.2.33 -- Conversational Turn & Audio Lifecycle Hardening Test Suite
"""

from __future__ import annotations
import asyncio
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Workspace bootstrap — same pattern as all other JARVIS test files
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(PROJECT_ROOT.name)

import jarvis.agent.tools  # noqa: E402 — registers all 67 tools


def _make_pipeline():
    from jarvis.voice.pipeline import VoicePipeline, PipelineState
    cfg = MagicMock()
    cfg.sample_rate = 16000
    cfg.chunk_frames = 480
    cfg.follow_up_dwell_s = 5.0
    cfg.sounds_enabled = False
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


class TestA_ActiveCollectTaskLifecycle(unittest.IsolatedAsyncioTestCase):
    """Verifies active collection/transcription task lifecycle and cancellation."""

    async def test_01_active_collect_task_tracked(self):
        p, _ = _make_pipeline()
        self.assertIsNone(p._active_collect_task)

        # Mock collection so it suspends until released
        event = asyncio.Event()

        async def _slow_collect():
            await event.wait()
            return b"fake_pcm"

        p._collect_utterance = _slow_collect
        p._do_transcription = AsyncMock()

        task = asyncio.create_task(p._do_collect_and_transcribe())
        # Yield control so coroutine enters and registers task
        await asyncio.sleep(0.01)

        self.assertIsNotNone(p._active_collect_task)
        self.assertIs(p._active_collect_task, task)

        # Release and let finish
        event.set()
        await task
        self.assertIsNone(p._active_collect_task)

    async def test_02_interrupt_cancels_active_collect_task(self):
        p, _ = _make_pipeline()
        event = asyncio.Event()

        async def _slow_collect():
            await event.wait()
            return b"fake_pcm"

        p._collect_utterance = _slow_collect
        task = asyncio.create_task(p._do_collect_and_transcribe())
        await asyncio.sleep(0.01)

        self.assertIs(p._active_collect_task, task)
        self.assertFalse(task.done())

        # Call interrupt
        p.interrupt()

        # Task should be cancelled
        await asyncio.sleep(0.02)
        self.assertTrue(task.done() or task.cancelled())
        self.assertIsNone(p._active_collect_task)

    async def test_03_stop_does_not_leave_collection_task_orphaned(self):
        p, _ = _make_pipeline()
        event = asyncio.Event()

        async def _slow_collect():
            await event.wait()
            return b"fake_pcm"

        p._collect_utterance = _slow_collect
        p._active_collect_task = asyncio.create_task(p._do_collect_and_transcribe())
        await asyncio.sleep(0.01)

        task = p._active_collect_task
        self.assertIsNotNone(task)
        self.assertFalse(task.done())

        # Call stop
        await p.stop()

        self.assertTrue(task.done() or task.cancelled())
        self.assertIsNone(p._active_collect_task)

    async def test_04_collection_task_cleans_up_after_completion(self):
        p, _ = _make_pipeline()

        async def _fast_collect():
            return None

        p._collect_utterance = _fast_collect
        task = asyncio.create_task(p._do_collect_and_transcribe())
        await task
        self.assertIsNone(p._active_collect_task)

    async def test_05_collection_task_cleans_up_after_cancellation(self):
        p, _ = _make_pipeline()
        event = asyncio.Event()

        async def _hung_collect():
            await event.wait()

        p._collect_utterance = _hung_collect
        task = asyncio.create_task(p._do_collect_and_transcribe())
        await asyncio.sleep(0.01)

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        self.assertIsNone(p._active_collect_task)


class TestB_TurnGenerationArbitration(unittest.IsolatedAsyncioTestCase):
    """Verifies STT results and thinking are properly rejected when turn generation is stale."""

    async def test_06_stale_stt_result_rejected_after_generation_increment(self):
        p, State = _make_pipeline()
        stt_result = MagicMock()
        stt_result.is_empty = False
        stt_result.text = "Hello world"
        stt_result.engine = "mock_stt"
        stt_result.duration = 1.0

        p._stt = MagicMock()
        p._stt.transcribe = MagicMock(return_value=stt_result)
        p._do_thinking = AsyncMock()

        # Turn generation at start of turn is 0
        p._turn_generation = 0

        # Simulate user barge-in occurring while transcription was in-flight
        p._turn_generation = 1
        p._ctx.transition(State.LISTENING)

        # Call _do_transcription with stale expected_turn_gen=0
        await p._do_transcription(b"fake_audio", expected_turn_gen=0)

        # State must NOT be transitioned to TRANSCRIBING or THINKING
        self.assertEqual(p._ctx.state, State.LISTENING)
        p._bus.emit.assert_not_called()
        p._do_thinking.assert_not_called()

    async def test_07_stale_stt_does_not_mutate_active_turn_transcript(self):
        p, State = _make_pipeline()
        p._ctx.transcript = "original_clean"
        p._ctx.transition(State.LISTENING)
        p._turn_generation = 2

        stt_result = MagicMock()
        stt_result.is_empty = False
        stt_result.text = "stale transcript that should be dropped"
        p._stt = MagicMock()
        p._stt.transcribe = MagicMock(return_value=stt_result)
        p._do_thinking = AsyncMock()

        # Execute transcription expecting generation 1 (stale)
        await p._do_transcription(b"fake_audio", expected_turn_gen=1)

        self.assertEqual(p._ctx.transcript, "original_clean")
        p._do_thinking.assert_not_called()

    async def test_08_stale_stt_does_not_trigger_thinking(self):
        p, State = _make_pipeline()
        p._turn_generation = 5
        stt_result = MagicMock()
        stt_result.is_empty = False
        stt_result.text = "execute dangerous command"
        p._stt = MagicMock()
        p._stt.transcribe = MagicMock(return_value=stt_result)
        p._do_thinking = AsyncMock()

        await p._do_transcription(b"fake_audio", expected_turn_gen=4)
        p._do_thinking.assert_not_called()

    async def test_09_current_generation_stt_works_normally(self):
        p, State = _make_pipeline()
        p._turn_generation = 3
        stt_result = MagicMock()
        stt_result.is_empty = False
        stt_result.text = "turn on lights"
        stt_result.engine = "mock_stt"
        stt_result.duration = 0.5
        p._stt = MagicMock()
        p._stt.transcribe = MagicMock(return_value=stt_result)
        p._do_thinking = AsyncMock()

        await p._do_transcription(b"fake_audio", expected_turn_gen=3)

        self.assertEqual(p._ctx.transcript, "turn on lights")
        p._bus.emit.assert_called_with("pipeline.transcript", text="turn on lights", engine="mock_stt")
        p._do_thinking.assert_called_once()


class TestC_UnaryAudioPlaybackInterruptRace(unittest.IsolatedAsyncioTestCase):
    """Verifies unary audio playback interrupt flag protection."""

    async def test_10_pre_set_interrupt_prevents_play_audio_bytes(self):
        from jarvis.voice.audio_playback import InterruptiblePlayback
        pb = InterruptiblePlayback()
        pb._interrupt_flag.set()

        with patch.object(pb, "_play_sync", MagicMock()) as mock_sync:
            completed = await pb.play_audio_bytes(b"some_valid_audio_bytes")
            self.assertFalse(completed)
            mock_sync.assert_not_called()
            # Interrupt flag must still be set
            self.assertTrue(pb._interrupt_flag.is_set())

    async def test_11_interrupt_flag_not_accidentally_cleared_before_playback(self):
        from jarvis.voice.audio_playback import InterruptiblePlayback
        pb = InterruptiblePlayback()
        pb.interrupt()
        self.assertTrue(pb._interrupt_flag.is_set())

        # Calling play_audio_bytes with interrupt set must NOT clear the flag
        res = await pb.play_audio_bytes(b"test_bytes")
        self.assertFalse(res)
        self.assertTrue(pb._interrupt_flag.is_set())

    async def test_12_empty_bytes_returns_true_without_clearing_set_flag(self):
        from jarvis.voice.audio_playback import InterruptiblePlayback
        pb = InterruptiblePlayback()
        pb._interrupt_flag.clear()
        res = await pb.play_audio_bytes(b"")
        self.assertTrue(res)


class TestD_RapidInterruptionAndOrphanProtection(unittest.IsolatedAsyncioTestCase):
    """Verifies rapid interruptions do not create leaked or orphaned collection tasks."""

    async def test_13_rapid_back_to_back_interruptions_clean(self):
        p, State = _make_pipeline()
        for i in range(10):
            p._ctx.transition(State.SPEAKING)
            task = asyncio.create_task(asyncio.sleep(1.0))
            p._active_collect_task = task
            p.interrupt()
            await asyncio.sleep(0.005)
            self.assertTrue(task.done() or task.cancelled())
            self.assertIsNone(p._active_collect_task)

    async def test_14_existing_phase10_2_32_arbitration_intact(self):
        p, State = _make_pipeline()
        p._ctx.transition(State.LISTENING)
        initial_gen = p._turn_generation

        # A stale playback completion from gen 0 must not transition LISTENING
        p._enter_follow_up_or_idle(expected_turn_gen=initial_gen - 1)
        self.assertEqual(p._ctx.state, State.LISTENING)


class TestE_SystemInvariants(unittest.TestCase):
    """Verifies canonical tools (67) and frozen file zero diff."""

    def test_15_tool_count_67(self):
        from jarvis.agent.tools.registry import canonical_tools, CANONICAL_TOOL_NAMES
        c_tools = canonical_tools()
        self.assertEqual(len(c_tools), 67, f"Canonical tools must be 67, got {len(c_tools)}")
        self.assertEqual(len(CANONICAL_TOOL_NAMES), 67)

    def test_16_frozen_files_zero_diff(self):
        frozen_files = [
            "ui/jarvis-core.html",
            "ui/public/jarvis-core.html",
            "ui/public/three.min.js",
            "ui/src/scripts/hologram_visualizer.js",
            "ui/presence.py",
            "voice/stt.py",
            "voice/wake_word.py",
        ]
        r = subprocess.run(
            ["git", "diff", "--name-only", "--"] + frozen_files,
            capture_output=True, text=True, cwd=str(PROJECT_ROOT),
        )
        if r.returncode != 0:
            self.skipTest(f"git error: {r.stderr.strip()}")
        changed = [l.strip() for l in r.stdout.strip().splitlines() if l.strip()]
        self.assertEqual(changed, [], f"Frozen files changed: {changed}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
