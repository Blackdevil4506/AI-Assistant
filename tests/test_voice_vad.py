"""Tests for SileroVAD padding and single-warning fail-open behaviour."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np

_PARENT = str(Path(__file__).resolve().parent.parent.parent)
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
import JARVIS  # noqa: F401,E402

from jarvis.voice.vad import SileroVAD


def test_480_sample_silence_pads_without_warning(caplog):
    vad = SileroVAD(threshold=0.5)
    SileroVAD._warned_inference_error = False
    pcm = np.zeros(480, dtype=np.int16).tobytes()
    with caplog.at_level(logging.WARNING, logger="jarvis.voice.vad"):
        res = vad.is_speech(pcm, 16000)
    assert isinstance(res, bool)
    assert res is False
    assert not any("inference error" in r.message for r in caplog.records)


def test_512_sample_silence_returns_false():
    vad = SileroVAD(threshold=0.5)
    pcm = np.zeros(512, dtype=np.int16).tobytes()
    assert vad.is_speech(pcm, 16000) is False


def test_raising_model_warns_once(caplog):
    vad = SileroVAD(threshold=0.5)
    SileroVAD._warned_inference_error = False

    def _boom(*a, **kw):
        raise RuntimeError("boom")

    vad._model = _boom
    pcm = np.zeros(512, dtype=np.int16).tobytes()
    with caplog.at_level(logging.WARNING, logger="jarvis.voice.vad"):
        assert vad.is_speech(pcm, 16000) is True
        assert vad.is_speech(pcm, 16000) is True
    warns = [r for r in caplog.records if "inference error" in r.message]
    assert len(warns) == 1
    assert "boom" in warns[0].message
