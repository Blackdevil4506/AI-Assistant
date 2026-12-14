"""Tests for OpenWakeWordEngine int16 / 1280-sample framing."""
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from voice.wake_word import OpenWakeWordEngine


def test_openwakeword_engine_int16_1280_framing_and_remainder():
    eng = OpenWakeWordEngine(model_names=["hey_jarvis"], threshold=0.5)
    calls = []
    detections = []

    mock_model = MagicMock()

    def _predict(arr):
        calls.append(arr.copy())
        return {"hey_jarvis": 0.8 if len(calls) == 2 else 0.1}

    mock_model.predict = _predict
    eng._model = mock_model
    eng._on_detect = lambda r: detections.append(r)

    # 5 chunks of 512 = 2560 samples -> 2 predictions (1280 each), 0 remainder
    stream_5 = [np.arange(i * 512, (i + 1) * 512, dtype=np.int16) for i in range(5)]
    for c in stream_5:
        eng.process_audio(c.tobytes())

    assert len(calls) == 2
    assert eng._buf_size == 0
    for arr in calls:
        assert arr.dtype == np.int16
        assert len(arr) == 1280
    assert np.array_equal(np.concatenate(calls), np.concatenate(stream_5))
    assert len(detections) == 1
    assert detections[0].score == 0.8

    # 3 chunks of 512 = 1536 samples -> 1 more prediction (1280), 256 remainder
    calls.clear()
    stream_3 = [np.arange(i * 512, (i + 1) * 512, dtype=np.int16) for i in range(3)]
    for c in stream_3:
        eng.process_audio(c.tobytes())

    assert len(calls) == 1
    assert eng._buf_size == 256


def test_openwakeword_engine_real_wav_control():
    wav_path = Path(__file__).resolve().parent.parent / "scratch" / "takes" / "7_wake_4.wav"
    if not wav_path.exists():
        pytest.skip("7_wake_4.wav not present")

    from scipy.io import wavfile

    sr, data = wavfile.read(str(wav_path))
    if data.ndim > 1:
        data = data[:, 0]
    data = data.astype(np.int16)

    eng = OpenWakeWordEngine(model_names=["hey_jarvis"], threshold=0.5)
    detections = []
    try:
        eng.start(on_detect=lambda r: detections.append(r))
    except Exception as exc:
        pytest.skip(f"OpenWakeWord model unavailable: {exc}")

    for i in range(0, len(data) - 512 + 1, 512):
        eng.process_audio(data[i : i + 512].tobytes())
    eng.stop()

    assert len(detections) >= 1
    assert max(d.score for d in detections) > 0.9
