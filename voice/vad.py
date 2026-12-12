"""
jarvis/voice/vad.py
───────────────────
Voice Activity Detection (VAD) — determines when the user is speaking
vs. silent, so the pipeline knows when to stop recording an utterance.

  SileroVAD      — Primary. Torch-based ONNX model, ~1 ms/frame on CPU.
                   pip install silero-vad
  WebRTCVAD      — Fallback. Google's WebRTC C library, no torch required.
                   pip install webrtcvad
  NullVAD        — Last-resort stub: treats every frame as speech.
                   Use only for debugging — will record until max_record_s.

load_vad(threshold) → best available backend.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)


# ── Abstract base ──────────────────────────────────────────────────────────────

class VADEngine(ABC):
    @abstractmethod
    def is_speech(self, pcm: bytes, sample_rate: int = 16_000) -> bool:
        """
        Return True if the PCM chunk contains human speech.

        Args:
            pcm:         Raw 16-bit signed PCM bytes.
            sample_rate: Must be 16 000 Hz for all current backends.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str: ...


# ── Silero VAD ─────────────────────────────────────────────────────────────────

class SileroVAD(VADEngine):
    """
    Silero VAD v5 — high-accuracy, low-latency speech detector.

    Expects 512-sample (32 ms) int16 chunks at 16 kHz.
    Returns a probability in [0, 1]; speech if score >= threshold.

    Model is loaded once and reused. First call triggers a ~200 ms download
    if the model isn't cached in torch hub (~1.8 MB total).
    """

    _warned_inference_error: bool = False

    def __init__(self, threshold: float = 0.5) -> None:
        self._threshold = threshold
        self._model     = None
        self._torch     = None
        self._load()

    def _load(self) -> None:
        try:
            import torch
            from silero_vad import load_silero_vad  # type: ignore
            self._torch = torch
            self._model = load_silero_vad()
            self._model.eval()
            logger.info("Silero VAD loaded (torch)")
        except ImportError as exc:
            logger.warning(f"silero_vad not available ({exc}) — will try WebRTC fallback")
            self._model = None

    @property
    def name(self) -> str:
        return "silero"

    def is_speech(self, pcm: bytes, sample_rate: int = 16_000) -> bool:
        if self._model is None:
            return True  # Fail open — assume speech

        try:
            arr    = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            if len(arr) < 512:
                arr = np.pad(arr, (0, 512 - len(arr)))
            tensor = self._torch.from_numpy(arr).unsqueeze(0)  # shape: (1, N)
            with self._torch.no_grad():
                score = float(self._model(tensor, sample_rate).item())
            return score >= self._threshold
        except Exception as exc:
            if not SileroVAD._warned_inference_error:
                SileroVAD._warned_inference_error = True
                logger.warning(f"Silero VAD inference error (failing open): {exc}")
            return True  # Fail open

    def reset_state(self) -> None:
        """Call between utterances to clear Silero's internal LSTM state."""
        if self._model is not None:
            try:
                self._model.reset_states()
            except AttributeError:
                pass  # Older silero-vad versions don't have this


# ── WebRTC VAD ─────────────────────────────────────────────────────────────────

class WebRTCVAD(VADEngine):
    """
    Google's WebRTC VAD — pure C, very fast, no ML required.

    Aggressiveness levels:
        0 = least aggressive (more false positives, catches quiet speech)
        1 = default
        2 = moderate
        3 = most aggressive (fewer false positives, may miss soft speech)

    Limitations vs Silero:
      • Frame sizes: strictly 10 ms, 20 ms, or 30 ms @ 16 kHz
                     = 160, 320, or 480 samples
        If chunk size doesn't match, we truncate.
      • Binary decision only (no confidence score).
    """

    # Valid WebRTC frame sizes in bytes (16-bit samples × 2 bytes)
    VALID_FRAME_BYTES = {320, 640, 960}  # 10 ms, 20 ms, 30 ms @ 16 kHz

    def __init__(self, aggressiveness: int = 2) -> None:
        self._aggressiveness = aggressiveness
        self._vad = None
        self._load()

    def _load(self) -> None:
        try:
            import webrtcvad  # type: ignore
            self._vad = webrtcvad.Vad(self._aggressiveness)
            logger.info(f"WebRTC VAD loaded (aggressiveness={self._aggressiveness})")
        except ImportError:
            logger.error("webrtcvad not installed — pip install webrtcvad")

    @property
    def name(self) -> str:
        return "webrtc"

    def is_speech(self, pcm: bytes, sample_rate: int = 16_000) -> bool:
        if self._vad is None:
            return True

        # Trim to nearest valid frame size
        target = max(f for f in self.VALID_FRAME_BYTES if f <= len(pcm)) \
                 if len(pcm) >= min(self.VALID_FRAME_BYTES) else None
        if target is None:
            return True  # Chunk too small — assume speech

        try:
            return self._vad.is_speech(pcm[:target], sample_rate)
        except Exception as exc:
            logger.debug(f"WebRTC VAD error: {exc}")
            return True


# ── Null VAD ──────────────────────────────────────────────────────────────────

class NullVAD(VADEngine):
    """
    Passthrough VAD — always returns True (speech).
    Use only for testing; the pipeline will record until max_record_s.
    """

    @property
    def name(self) -> str:
        return "null"

    def is_speech(self, pcm: bytes, sample_rate: int = 16_000) -> bool:
        return True


# ── Factory ───────────────────────────────────────────────────────────────────

def load_vad(threshold: float = 0.5) -> VADEngine:
    """
    Return the best available VAD engine.

    Priority:
        1. SileroVAD     (most accurate, requires torch + silero_vad)
        2. WebRTCVAD     (fast, no ML, requires webrtcvad C extension)
        3. NullVAD       (last resort — logs a clear warning)
    """
    # Try Silero
    vad = SileroVAD(threshold=threshold)
    if vad._model is not None:
        return vad

    # Try WebRTC
    webrtc = WebRTCVAD(aggressiveness=2)
    if webrtc._vad is not None:
        logger.info("Using WebRTC VAD (Silero unavailable)")
        return webrtc

    # Last resort
    logger.warning(
        "No VAD backend available. Recording will run until max_record_s. "
        "Install silero_vad:  pip install silero-vad torch torchaudio"
    )
    return NullVAD()
