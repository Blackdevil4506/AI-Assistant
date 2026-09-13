"""
jarvis/voice/audio_utils.py
───────────────────────────
Low-level audio helpers used across the voice pipeline:

  RingBuffer   — fixed-size pre-roll buffer (keeps last N frames before wake word)
  pcm_to_wav   — wrap raw 16-bit PCM bytes in a WAV container (for STT APIs)
  decode_audio — decode MP3 or WAV bytes → float32 numpy array (for playback)
  resample_to_16k — downsample/upsample PCM to 16 kHz
"""
from __future__ import annotations

import io
import wave
from collections import deque
from math import gcd
from typing import Tuple

import numpy as np


# ── Ring Buffer ────────────────────────────────────────────────────────────────

class RingBuffer:
    """
    Thread-safe FIFO ring buffer for audio pre-roll.

    Keeps the last `max_frames` audio chunks so that when the wake word fires,
    we don't clip the first syllable of the user's command.

    Usage:
        ring = RingBuffer(max_frames=10)  # keep last 10 × 512-sample chunks
        ring.put(chunk)                   # call in audio callback
        pre_roll = ring.drain()           # call right after wake-word fires
    """

    def __init__(self, max_frames: int) -> None:
        self._buf: deque[np.ndarray] = deque(maxlen=max_frames)

    def put(self, chunk: np.ndarray) -> None:
        self._buf.append(chunk.copy())

    def drain(self) -> np.ndarray:
        """Return all buffered frames concatenated, and clear the buffer."""
        if not self._buf:
            return np.array([], dtype=np.int16)
        data = np.concatenate(list(self._buf))
        self._buf.clear()
        return data.astype(np.int16)

    @property
    def frame_count(self) -> int:
        return len(self._buf)


# ── Format Conversion ─────────────────────────────────────────────────────────

def pcm_to_wav(pcm: bytes, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    """
    Wrap raw 16-bit signed PCM bytes in a WAV container.

    Required by Groq's transcription API (and most other STT APIs).
    Does not re-encode audio — just prepends a WAV header.
    """
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)         # 16-bit = 2 bytes per sample
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def decode_audio(audio_bytes: bytes) -> Tuple[np.ndarray, int]:
    """
    Decode MP3, WAV, OGG, or FLAC bytes into (float32 samples, sample_rate).

    Strategy:
      1. soundfile  — fast, handles WAV/FLAC/OGG natively
      2. pydub      — fallback for MP3 (requires ffmpeg or libav on PATH)

    Returns:
        (samples: np.ndarray float32, sample_rate: int)
        Mono: shape (N,)   Stereo: shape (N, 2)
    """
    # Try soundfile first (no subprocess overhead)
    try:
        import soundfile as sf
        data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32")
        return data, sr
    except Exception:
        pass

    # Try standard library wave module (zero dependencies, native WAV support)
    try:
        import wave
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            sr = wf.getframerate()
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
            if sampwidth == 2:
                data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                if n_channels == 2:
                    data = data.reshape(-1, 2)
                return data, sr
    except Exception:
        pass

    # Fallback: pydub supports MP3 via ffmpeg
    try:
        from pydub import AudioSegment
        seg = AudioSegment.from_file(io.BytesIO(audio_bytes))
        sr  = seg.frame_rate
        raw = np.array(seg.get_array_of_samples(), dtype=np.float32) / 32768.0
        if seg.channels == 2:
            raw = raw.reshape(-1, 2).mean(axis=1)  # stereo → mono
        return raw, sr
    except Exception as exc:
        raise RuntimeError(
            f"Cannot decode audio bytes (tried soundfile + pydub): {exc}"
        ) from exc


def resample_to_16k(pcm_int16: bytes, src_rate: int) -> bytes:
    """
    Resample raw 16-bit PCM to 16 kHz using polyphase filtering.
    Returns raw 16-bit PCM at 16 kHz.
    No-op if src_rate == 16_000.
    """
    if src_rate == 16_000:
        return pcm_int16

    from scipy.signal import resample_poly

    arr = np.frombuffer(pcm_int16, dtype=np.int16).astype(np.float32)
    g   = gcd(16_000, src_rate)
    up, down = 16_000 // g, src_rate // g
    resampled = resample_poly(arr, up, down)
    return resampled.astype(np.int16).tobytes()


def audio_duration_s(pcm: bytes, sample_rate: int = 16_000) -> float:
    """Return the duration of raw 16-bit PCM audio in seconds."""
    n_samples = len(pcm) // 2  # 2 bytes per int16 sample
    return n_samples / sample_rate


def int16_to_float32(pcm: bytes) -> np.ndarray:
    """Convert raw 16-bit PCM bytes to a float32 numpy array in [-1, 1]."""
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def float32_to_int16(arr: np.ndarray) -> bytes:
    """Convert a float32 array in [-1, 1] to raw 16-bit PCM bytes."""
    clipped = np.clip(arr, -1.0, 1.0)
    return (clipped * 32767).astype(np.int16).tobytes()
