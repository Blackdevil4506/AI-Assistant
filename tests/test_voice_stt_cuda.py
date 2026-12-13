"""Tests for CUDA DLL path preparation and CPU fallback in FasterWhisperSTT."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import faster_whisper

_PARENT = str(Path(__file__).resolve().parent.parent.parent)
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
import JARVIS  # noqa: F401,E402

from jarvis.voice.stt import FasterWhisperSTT, _prepare_cuda_dll_paths


def test_prepare_cuda_dll_paths_idempotent_and_platform_guard(tmp_path, monkeypatch):
    cublas_bin = tmp_path / "nvidia" / "cublas" / "bin"
    cublas_bin.mkdir(parents=True)
    fake_spec = SimpleNamespace(submodule_search_locations=[str(tmp_path / "nvidia")])
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: fake_spec if name == "nvidia" else None)
    monkeypatch.setenv("PATH", "C:\\Windows\\System32")
    monkeypatch.setattr(sys, "platform", "win32")

    _prepare_cuda_dll_paths()
    path_after_one = os.environ["PATH"]
    assert str(cublas_bin) in path_after_one

    _prepare_cuda_dll_paths()
    assert os.environ["PATH"] == path_after_one

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("PATH", "/usr/bin")
    _prepare_cuda_dll_paths()
    assert os.environ["PATH"] == "/usr/bin"


def test_cuda_failure_falls_back_to_cpu_int8(monkeypatch):
    calls = []

    class FakeWhisperModel:
        def __init__(self, model_size_or_path, device, compute_type, num_workers=2):
            calls.append((model_size_or_path, device, compute_type))
            if device == "cuda":
                raise RuntimeError("cublas missing")

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    stt = FasterWhisperSTT(model_size="medium", device="cuda", compute_type="float16")
    assert stt._device == "cpu"
    assert stt._compute_type == "int8"
    assert calls == [("medium", "cuda", "float16"), ("small", "cpu", "int8")]


def test_hybrid_stt_warmup_calls_local_only():
    from jarvis.voice.stt import HybridSTT

    class FakeGroq:
        def warmup(self):
            raise AssertionError("Groq warmup should never be called")

    class FakeLocal:
        def __init__(self):
            self.calls = 0
        def warmup(self):
            self.calls += 1

    local = FakeLocal()
    h = HybridSTT(FakeGroq(), local)
    h.warmup()
    assert local.calls == 1

    h_none = HybridSTT(FakeGroq(), None)
    h_none.warmup()


def test_faster_whisper_warmup_disables_vad_and_consumes_generator():
    from unittest.mock import MagicMock
    from voice.stt import FasterWhisperSTT

    stt = FasterWhisperSTT.__new__(FasterWhisperSTT)
    consumed = {"done": False}

    def _gen():
        yield MagicMock(text="hi")
        consumed["done"] = True

    mock_model = MagicMock()
    mock_model.transcribe.return_value = (_gen(), MagicMock(language="en"))
    stt._model = mock_model

    stt.warmup()
    mock_model.transcribe.assert_called_once()
    assert mock_model.transcribe.call_args.kwargs["vad_filter"] is False
    assert consumed["done"] is True


def test_groq_stt_passes_language_and_prompt():
    from unittest.mock import MagicMock
    from voice.stt import GroqSTT

    stt = GroqSTT.__new__(GroqSTT)
    stt._model = "whisper-large-v3"
    stt._language = "en"
    stt._prompt = "Jarvis. Hey Jarvis."
    stt._client = MagicMock()
    stt._client.audio.transcriptions.create.return_value = MagicMock(text="Hey Jarvis", language="en")

    res = stt.transcribe(b"\x00\x00" * 1600, sample_rate=16000)
    assert res.text == "Hey Jarvis"
    kwargs = stt._client.audio.transcriptions.create.call_args.kwargs
    assert kwargs["language"] == "en"
    assert kwargs["prompt"] == "Jarvis. Hey Jarvis."


def test_faster_whisper_stt_passes_language_without_prompt_or_hotwords():
    from unittest.mock import MagicMock
    from voice.stt import FasterWhisperSTT

    stt = FasterWhisperSTT.__new__(FasterWhisperSTT)
    stt._device = "cuda"
    stt._compute_type = "float16"
    stt._beam_size = 1
    stt._language = "en"
    stt._initial_prompt = "Jarvis. Hey Jarvis."
    stt._hotwords = "Jarvis Chennai"
    mock_model = MagicMock()
    mock_model.transcribe.return_value = ([MagicMock(text="Hey Jarvis")], MagicMock(language="en"))
    stt._model = mock_model

    res = stt.transcribe(b"\x00\x00" * 1600, sample_rate=16000)
    assert res.text == "Hey Jarvis"
    kwargs = mock_model.transcribe.call_args.kwargs
    assert kwargs["language"] == "en"
    assert "initial_prompt" not in kwargs
    assert "hotwords" not in kwargs
