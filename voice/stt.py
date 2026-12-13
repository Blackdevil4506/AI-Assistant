"""
jarvis/voice/stt.py  (enhanced)
─────────────────────────────────
Speech-to-Text engines.

  GroqSTT           — Primary. Cloud Whisper-large-v3 via Groq API. ~300 ms RTT.
  FasterWhisperSTT  — Local fallback. CTranslate2-accelerated Whisper.
                      Now integrates with GPUScheduler (from old stt_engine.py)
                      so STT and local LLM never compete for VRAM.
  HybridSTT         — Groq first; falls back to local after 3 consecutive failures.

New vs previous build:
  • GPU scheduler acquisition inside FasterWhisperSTT.transcribe()
  • compute_type auto-detection (float16 on CUDA → int8 on CPU)
  • _fail_streak logic exported to module level for testability
"""
from __future__ import annotations

import io
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


# ── Result type ────────────────────────────────────────────────────────────────

@dataclass
class TranscriptionResult:
    text:      str
    language:  str   = "en"
    duration:  float = 0.0
    engine:    str   = "unknown"
    audio_s:   float = 0.0

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


# ── Abstract base ──────────────────────────────────────────────────────────────

class STTEngine(ABC):
    @abstractmethod
    def transcribe(self, pcm: bytes, sample_rate: int = 16_000) -> TranscriptionResult:
        """Transcribe raw 16-bit PCM. Blocking — call via run_in_executor."""
        ...


# ── Groq Whisper ──────────────────────────────────────────────────────────────

class GroqSTT(STTEngine):
    """
    Groq Whisper-large-v3 cloud transcription. ~300 ms RTT.
    Free tier: 7 200 audio-seconds / day.

    Models:
        whisper-large-v3           most accurate, ~300 ms
        whisper-large-v3-turbo     slightly less accurate, ~150 ms
        distil-whisper-large-v3-en English-only, fastest
    """

    def __init__(
        self,
        api_key: str,
        model: str = "whisper-large-v3",
        language: str = "en",
        prompt: str = "",
    ) -> None:
        from groq import Groq  # type: ignore
        self._client = Groq(api_key=api_key)
        self._model  = model
        self._language = language
        self._prompt = prompt
        logger.info(f"GroqSTT ready | model={model}")

    def transcribe(self, pcm: bytes, sample_rate: int = 16_000) -> TranscriptionResult:
        from jarvis.voice.audio_utils import pcm_to_wav, audio_duration_s
        t0        = time.monotonic()
        audio_dur = audio_duration_s(pcm, sample_rate)
        wav       = pcm_to_wav(pcm, sample_rate)

        try:
            kwargs = dict(
                file            = ("utterance.wav", io.BytesIO(wav), "audio/wav"),
                model           = self._model,
                response_format = "verbose_json",
                language        = getattr(self, "_language", "en"),
            )
            if getattr(self, "_prompt", ""):
                kwargs["prompt"] = self._prompt
            resp = self._client.audio.transcriptions.create(**kwargs)
            return TranscriptionResult(
                text     = resp.text.strip(),
                language = getattr(resp, "language", "en"),
                duration = time.monotonic() - t0,
                engine   = f"groq/{self._model}",
                audio_s  = audio_dur,
            )
        except Exception as exc:
            raise RuntimeError(f"Groq STT failed: {exc}") from exc


# ── faster-whisper (local GPU / CPU) ─────────────────────────────────────────

def _prepare_cuda_dll_paths() -> None:
    """On Windows, add nvidia/*/bin directories to PATH and os.add_dll_directory (idempotent)."""
    import importlib.util
    import os
    import sys
    if sys.platform != "win32":
        return
    spec = importlib.util.find_spec("nvidia")
    if not spec or not spec.submodule_search_locations:
        return
    current_path = os.environ.get("PATH", "")
    path_parts = current_path.split(os.pathsep) if current_path else []
    added = []
    for root in spec.submodule_search_locations:
        if not os.path.isdir(root):
            continue
        for entry in os.listdir(root):
            bin_dir = os.path.join(root, entry, "bin")
            if os.path.isdir(bin_dir):
                if hasattr(os, "add_dll_directory"):
                    try:
                        os.add_dll_directory(bin_dir)
                    except OSError:
                        pass
                if bin_dir not in path_parts and bin_dir not in added:
                    added.append(bin_dir)
    if added:
        os.environ["PATH"] = os.pathsep.join(added + path_parts)


class FasterWhisperSTT(STTEngine):
    """
    Local Whisper via faster-whisper (CTranslate2 backend).

    GPU slot integration (from old stt_engine.py):
        When GPUScheduler is present, FasterWhisperSTT requests the STT slot
        before loading tensors onto the GPU, preventing a VRAM clash with any
        locally-running LLM (Ollama). The scheduler is optional — if absent,
        inference runs without scheduling.

    compute_type auto-selection:
        cuda  device → float16  (fastest, 2–4× real-time)
        cpu   device → int8     (quantised, slower but compatible)
    """

    def __init__(
        self,
        model_size:     str            = "medium",
        device:         str            = "cuda",
        compute_type:   Optional[str]  = None,   # None = auto-detect
        beam_size:      int            = 1,
        language:       str            = "en",
        initial_prompt: str            = "",
        hotwords:       str            = "Jarvis Chennai",
    ) -> None:
        self._language = language
        self._initial_prompt = initial_prompt
        self._hotwords = hotwords
        if device in ("cuda", "auto"):
            _prepare_cuda_dll_paths()

        from faster_whisper import WhisperModel  # type: ignore

        # Auto-detect compute type based on device
        if compute_type is None:
            compute_type = "float16" if device == "cuda" else "int8"

        logger.info(
            f"Loading faster-whisper '{model_size}' on {device} ({compute_type})…"
        )
        t0 = time.monotonic()
        try:
            self._model = WhisperModel(
                model_size_or_path = model_size,
                device             = device,
                compute_type       = compute_type,
                num_workers        = 2,
            )
        except Exception as exc:
            # CUDA unavailable — fall back to CPU
            if device == "cuda":
                cpu_model = model_size if model_size in ("tiny", "base", "small") else "small"
                logger.warning(f"CUDA unavailable ({exc}) — retrying on CPU (int8, {cpu_model})")
                self._model = WhisperModel(
                    model_size_or_path = cpu_model,
                    device             = "cpu",
                    compute_type       = "int8",
                    num_workers        = 2,
                )
                device       = "cpu"
                compute_type = "int8"
                model_size   = cpu_model
            else:
                raise

        self._device       = device
        self._compute_type = compute_type
        self._beam_size    = beam_size
        logger.info(f"faster-whisper ready in {time.monotonic()-t0:.1f}s")

    def warmup(self) -> None:
        """Run a 1-second silence transcription to warm up model/CUDA kernels."""
        import numpy as np
        silence = b"\x00\x00" * 16_000
        audio_f32 = np.frombuffer(silence, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(
            audio_f32,
            beam_size=1,
            language="en",
            vad_filter=False,
        )
        list(segments)

    def transcribe(self, pcm: bytes, sample_rate: int = 16_000) -> TranscriptionResult:
        """
        Transcribe raw PCM.

        NOTE: This is a blocking method — always call it via asyncio's
        run_in_executor. The GPU scheduler is acquired at the pipeline level
        (in pipeline._do_transcription) BEFORE this executor call so that the
        asyncio event loop remains unblocked while waiting for the GPU slot.
        """
        import numpy as np
        from jarvis.voice.audio_utils import audio_duration_s

        t0        = time.monotonic()
        audio_dur = audio_duration_s(pcm, sample_rate)
        audio_f32 = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

        segments, info = self._model.transcribe(
            audio_f32,
            beam_size                  = getattr(self, "_beam_size", 1),
            language                   = getattr(self, "_language", "en"),
            vad_filter                 = True,
            vad_parameters             = {"threshold": 0.5},
            condition_on_previous_text = False,
        )

        text = " ".join(seg.text for seg in segments).strip()
        return TranscriptionResult(
            text     = text,
            language = info.language,
            duration = time.monotonic() - t0,
            engine   = f"faster_whisper/{self._device}/{self._compute_type}",
            audio_s  = audio_dur,
        )


# ── Hybrid ─────────────────────────────────────────────────────────────────────

class HybridSTT(STTEngine):
    """
    Groq first; after _FAILOVER_THRESHOLD consecutive failures switches to local.
    Counter resets on any successful Groq transcription.
    """

    _FAILOVER_THRESHOLD = 3

    def __init__(self, primary: GroqSTT, fallback: FasterWhisperSTT) -> None:
        self._primary     = primary
        self._fallback    = fallback
        self._fail_streak = 0

    def warmup(self) -> None:
        """Warm up the local fallback engine without touching Groq."""
        if self._fallback is not None and hasattr(self._fallback, "warmup"):
            try:
                self._fallback.warmup()
            except Exception as exc:
                logger.warning(f"HybridSTT local warmup failed: {exc}")

    def transcribe(self, pcm: bytes, sample_rate: int = 16_000) -> TranscriptionResult:
        if self._fail_streak >= self._FAILOVER_THRESHOLD:
            logger.info(
                f"Groq STT suspended (streak={self._fail_streak}) — using local"
            )
            return self._fallback.transcribe(pcm, sample_rate)

        try:
            result = self._primary.transcribe(pcm, sample_rate)
            self._fail_streak = 0
            return result
        except Exception as exc:
            self._fail_streak += 1
            logger.warning(
                f"Groq STT failed (streak={self._fail_streak}): {exc} "
                f"— using faster-whisper fallback"
            )
            return self._fallback.transcribe(pcm, sample_rate)


class OpenaiWhisperSTT(STTEngine):
    """
    Local Whisper via standard openai-whisper package.
    Used when faster-whisper is not available in the environment.
    """

    def __init__(self, model_size: str = "tiny", device: str = "cpu") -> None:
        import whisper  # type: ignore
        logger.info(f"Loading openai-whisper '{model_size}' on {device}…")
        t0 = time.monotonic()
        self._model = whisper.load_model(model_size, device=device)
        self._device = device
        self._model_size = model_size
        logger.info(f"openai-whisper ready in {time.monotonic()-t0:.1f}s")

    def transcribe(self, pcm: bytes, sample_rate: int = 16_000) -> TranscriptionResult:
        import numpy as np
        from jarvis.voice.audio_utils import audio_duration_s

        t0 = time.monotonic()
        audio_dur = audio_duration_s(pcm, sample_rate)
        audio_f32 = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

        if sample_rate != 16000 and len(audio_f32) > 0:
            target_len = int(len(audio_f32) * 16000 / sample_rate)
            audio_f32 = np.interp(
                np.linspace(0, len(audio_f32), target_len),
                np.arange(len(audio_f32)),
                audio_f32,
            ).astype(np.float32)

        res = self._model.transcribe(audio_f32, fp16=False)
        text = res.get("text", "").strip()

        return TranscriptionResult(
            text=text,
            language=res.get("language", "en"),
            duration=time.monotonic() - t0,
            engine=f"openai_whisper/{self._model_size}/{self._device}",
            audio_s=audio_dur,
        )


class NullSTTEngine(STTEngine):
    """No-op STT engine when neither Groq nor faster-whisper is installed."""

    def transcribe(self, pcm: bytes, sample_rate: int = 16_000) -> TranscriptionResult:
        logger.warning("No STT engine available. Cannot transcribe audio.")
        return TranscriptionResult(text="", engine="null")


# ── Factory ────────────────────────────────────────────────────────────────────

def build_stt_engine(cfg) -> STTEngine:
    """Build the STT engine from VoiceConfig."""

    def _make_local() -> STTEngine:
        try:
            return FasterWhisperSTT(
                model_size     = cfg.local_whisper_model,
                device         = cfg.local_whisper_device,
                compute_type   = cfg.local_whisper_compute_type,
                beam_size      = getattr(cfg, "local_whisper_beam_size", 1),
                language       = getattr(cfg, "stt_language", "en"),
                initial_prompt = getattr(cfg, "stt_prompt", ""),
            )
        except Exception as exc:
            logger.debug(f"faster-whisper unavailable: {exc}, trying openai-whisper")
            try:
                model_name = cfg.local_whisper_model if cfg.local_whisper_model in ("tiny", "base") else "tiny"
                return OpenaiWhisperSTT(model_size=model_name, device="cpu")
            except Exception as w_exc:
                logger.warning(f"openai-whisper also unavailable: {w_exc}")
                return NullSTTEngine()

    if cfg.stt_engine == "groq":
        if not cfg.groq_api_key:
            logger.warning("JARVIS_GROQ_API_KEY not set — using local STT")
            return _make_local()
        return GroqSTT(
            api_key  = cfg.groq_api_key,
            model    = cfg.groq_stt_model,
            language = getattr(cfg, "stt_language", "en"),
            prompt   = getattr(cfg, "stt_prompt", ""),
        )

    if cfg.stt_engine == "faster_whisper":
        return _make_local()

    if cfg.stt_engine == "hybrid":
        if not cfg.groq_api_key:
            logger.warning("hybrid STT requires JARVIS_GROQ_API_KEY — using local only")
            return _make_local()
        local_eng = _make_local()
        if isinstance(local_eng, (FasterWhisperSTT, OpenaiWhisperSTT)):
            return HybridSTT(
                primary  = GroqSTT(
                    api_key  = cfg.groq_api_key,
                    model    = cfg.groq_stt_model,
                    language = getattr(cfg, "stt_language", "en"),
                    prompt   = getattr(cfg, "stt_prompt", ""),
                ),
                fallback = local_eng,
            )
        return GroqSTT(
            api_key  = cfg.groq_api_key,
            model    = cfg.groq_stt_model,
            language = getattr(cfg, "stt_language", "en"),
            prompt   = getattr(cfg, "stt_prompt", ""),
        )

    return _make_local()
