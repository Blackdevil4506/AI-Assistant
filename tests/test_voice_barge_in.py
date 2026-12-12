"""Tests for VoicePipeline barge-in echo gate during SPEAKING."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from voice.pipeline import PipelineState, VoicePipeline


@pytest.mark.asyncio
async def test_barge_in_echo_gate_active_when_speaking_even_if_not_playing():
    vp = VoicePipeline.__new__(VoicePipeline)
    vp._ctx = SimpleNamespace(state=PipelineState.SPEAKING, transition=MagicMock())
    vp._playback = SimpleNamespace(is_playing=False)
    vp._recent_playback_energy = 0.0
    vp._consecutive_speech_barge_in_frames = 0
    vp._last_speech_barge_in_ts = 0.0
    vp._speech_start_ts = 0.0
    vp._speech_started_ts = 0.0
    vp._last_barge_in_ts = 0.0
    vp._wake = None
    vp._vad = SimpleNamespace(is_speech=lambda pcm, sr: True)
    vp._cfg = SimpleNamespace(barge_in_cooldown_s=0.0, sample_rate=16000)
    vp._last_barge_in_metrics = {}
    vp.interrupt = MagicMock(return_value=12.0)

    async def _emit(*args, **kwargs):
        pass

    vp._emit_state = _emit

    vp._bus = SimpleNamespace(emit=_emit)

    import numpy as np
    chunk = np.zeros(480, dtype=np.int16)

    # Low mic_rms (0.08 < 0.35) should NOT trigger barge-in
    vp._spectrum_analyzer = SimpleNamespace(analyze=lambda pcm: (0.08, []))
    for _ in range(3):
        await vp._check_speaking_barge_in(b"\x00\x00" * 480, chunk)
    vp.interrupt.assert_not_called()

    # High mic_rms (0.50 >= 0.35) for 3 consecutive frames SHOULD trigger barge-in
    vp._spectrum_analyzer = SimpleNamespace(analyze=lambda pcm: (0.50, []))
    for _ in range(3):
        await vp._check_speaking_barge_in(b"\x00\x00" * 480, chunk)
    vp.interrupt.assert_called_once()
