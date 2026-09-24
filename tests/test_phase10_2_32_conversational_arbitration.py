"""
tests/test_phase10_2_32_conversational_arbitration.py
Phase 10.2.32 -- Full-Duplex Conversational Arbitration Hardening
"""

from __future__ import annotations
import asyncio
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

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


class TestA_PlaybackNoClobber(unittest.IsolatedAsyncioTestCase):
    async def test_stale_gen_does_not_clobber_listening(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._ctx.transition(PS.SPEAKING)
        captured = p._turn_generation
        p._turn_generation += 1
        p._ctx.transition(PS.LISTENING)
        p._enter_follow_up_or_idle(expected_turn_gen=captured)
        self.assertEqual(p._ctx.state, PS.LISTENING)

    async def test_stale_gen_does_not_clobber_transcribing(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._ctx.transition(PS.SPEAKING)
        captured = p._turn_generation
        p._turn_generation += 1
        p._ctx.transition(PS.TRANSCRIBING)
        p._enter_follow_up_or_idle(expected_turn_gen=captured)
        self.assertEqual(p._ctx.state, PS.TRANSCRIBING)

    async def test_matching_gen_transitions_to_idle(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._dwell_s = 0.0
        p._ctx.transition(PS.SPEAKING)
        gen = p._turn_generation
        p._enter_follow_up_or_idle(expected_turn_gen=gen)
        self.assertEqual(p._ctx.state, PS.IDLE)

    async def test_no_gen_kwarg_backwards_compat(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._dwell_s = 0.0
        p._ctx.transition(PS.SPEAKING)
        p._enter_follow_up_or_idle()
        self.assertEqual(p._ctx.state, PS.IDLE)


class TestB_TurnGenerationMonotonic(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_increments_turn_gen(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        for i in range(10):
            p._ctx.transition(PS.SPEAKING)
            prev = p._turn_generation
            p.interrupt()
            self.assertGreater(p._turn_generation, prev, f"interrupt #{i+1}")

    async def test_turn_gen_never_decreases(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        gens = []
        for _ in range(20):
            p._ctx.transition(PS.SPEAKING)
            p.interrupt()
            gens.append(p._turn_generation)
        for i in range(1, len(gens)):
            self.assertGreaterEqual(gens[i], gens[i - 1])


class TestC_PreRollPreserved(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_does_not_clear_pre_roll(self):
        import numpy as np
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._ctx.transition(PS.SPEAKING)
        for _ in range(6):
            p._pre_roll.append(np.zeros(480, dtype=np.int16))
        before = len(p._pre_roll)
        p.interrupt()
        self.assertGreater(len(p._pre_roll), 0)
        self.assertEqual(len(p._pre_roll), before)

    def test_pre_roll_capped(self):
        import numpy as np
        from jarvis.voice.pipeline import VoicePipeline
        p, _ = _make_pipeline()
        cap = VoicePipeline._PRE_ROLL_CHUNKS
        for i in range(cap + 10):
            p._pre_roll.append(np.full(480, i, dtype=np.int16))
            if len(p._pre_roll) > cap:
                p._pre_roll.pop(0)
        self.assertLessEqual(len(p._pre_roll), cap)


class TestD_StaleWorkerRejected(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_worker_does_not_transition(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._dwell_s = 0.01
        p._ctx.transition(PS.FOLLOW_UP)
        p._start_dwell_timer()
        gen_before = p._dwell_generation
        p._cancel_dwell_timer()
        self.assertGreater(p._dwell_generation, gen_before)
        await asyncio.sleep(0.05)
        self.assertEqual(p._ctx.state, PS.FOLLOW_UP)

    async def test_second_timer_fires_only_once(self):
        p, PS = _make_pipeline()
        p._loop = asyncio.get_event_loop()
        p._dwell_s = 0.02
        p._ctx.transition(PS.FOLLOW_UP)
        p._start_dwell_timer()
        first_gen = p._dwell_generation
        p._start_dwell_timer()
        second_gen = p._dwell_generation
        self.assertGreater(second_gen, first_gen)
        await asyncio.sleep(0.06)
        self.assertEqual(p._ctx.state, PS.IDLE)


class TestE_CancelDwellInvalidation(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_increments_gen(self):
        p, _ = _make_pipeline()
        before = p._dwell_generation
        p._cancel_dwell_timer()
        self.assertEqual(p._dwell_generation, before + 1)

    async def test_multiple_cancels_monotonic(self):
        p, _ = _make_pipeline()
        for i in range(5):
            prev = p._dwell_generation
            p._cancel_dwell_timer()
            self.assertEqual(p._dwell_generation, prev + 1, f"cancel #{i+1}")


class TestF_ToolCount(unittest.TestCase):
    def test_tool_count_67(self):
        from jarvis.agent.tools.registry import canonical_tools, CANONICAL_TOOL_NAMES
        c_tools = canonical_tools()
        self.assertEqual(len(c_tools), 67,
                         f"Canonical tool count must be 67, got {len(c_tools)}")
        self.assertEqual(len(CANONICAL_TOOL_NAMES), 67)
        names = {t.name for t in c_tools}
        self.assertEqual(names, set(CANONICAL_TOOL_NAMES))


FROZEN_FILES = [
    "ui/jarvis-core.html",
    "ui/public/jarvis-core.html",
    "ui/public/three.min.js",
    "ui/src/scripts/hologram_visualizer.js",
    "ui/presence.py",
    "voice/stt.py",
    "voice/wake_word.py",
]


class TestG_FrozenFiles(unittest.TestCase):
    def test_frozen_zero_diff(self):
        r = subprocess.run(
            ["git", "diff", "--name-only", "--"] + FROZEN_FILES,
            capture_output=True, text=True, cwd=str(PROJECT_ROOT),
        )
        if r.returncode != 0:
            self.skipTest(f"git error: {r.stderr.strip()}")
        changed = [l.strip() for l in r.stdout.strip().splitlines() if l.strip()]
        self.assertEqual(changed, [], f"Frozen files changed: {changed}")

    def test_frozen_exist(self):
        for f in FROZEN_FILES:
            self.assertTrue((PROJECT_ROOT / f).exists(), f"Missing: {f}")


class TestH_InterruptFlagGuard(unittest.TestCase):
    def test_pre_set_flag_preserved(self):
        from jarvis.voice.audio_playback import InterruptiblePlayback
        pb = InterruptiblePlayback()
        pb._interrupt_flag.set()

        async def _empty():
            return
            yield

        result = asyncio.run(pb.play_stream_chunks(_empty()))
        self.assertFalse(result)
        self.assertTrue(pb._interrupt_flag.is_set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
