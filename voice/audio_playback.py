"""
jarvis/voice/audio_playback.py
──────────────────────────────
Subordinate non-blocking, interruptible audio playback engine for VoicePipeline.

Features:
  • Non-blocking / cooperative playback using sounddevice.OutputStream or chunked callbacks
  • Sub-50ms deterministic audio cancellation on interrupt()
  • Stale audio queue clearing
  • Live audio chunk callback for real-time acoustic spectrum/RMS analysis
  • Graceful degradation on missing or faulty sound output devices
"""
from __future__ import annotations

import asyncio
import io
import logging
import threading
import time
from typing import Callable, Optional, Tuple
import numpy as np

logger = logging.getLogger(__name__)


class InterruptiblePlayback:
    """
    Subordinate audio playback worker.
    Manages non-blocking audio output with deterministic sub-50ms cancellation.
    """

    CHUNK_SIZE = 1024  # ~64ms at 16kHz, ~23ms at 44.1kHz

    def __init__(
        self,
        on_audio_chunk: Optional[Callable[[np.ndarray, int], None]] = None,
        default_sample_rate: int = 16_000,
    ) -> None:
        self._on_audio_chunk = on_audio_chunk
        self._default_sr = default_sample_rate

        self._is_playing = False
        self._interrupt_flag = threading.Event()
        self._playback_lock = threading.Lock()
        self._active_stream = None
        self._last_interrupt_latency_ms: float = 0.0
        self._last_t_detect: float = 0.0
        self._last_t_req: float = 0.0
        self._last_t_stop_confirmed: float = 0.0
        self._last_detection_to_stop_ms: float = 0.0

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def last_interrupt_latency_ms(self) -> float:
        return self._last_interrupt_latency_ms

    @property
    def last_barge_in_metrics(self) -> dict:
        return {
            "t_detect": self._last_t_detect,
            "t_req": self._last_t_req,
            "t_stop_confirmed": self._last_t_stop_confirmed,
            "detection_to_stop_ms": self._last_detection_to_stop_ms,
            "req_to_stop_ms": self._last_interrupt_latency_ms,
        }

    def interrupt(self, t_detect: Optional[float] = None) -> float:
        """
        Interrupt any currently playing audio immediately.
        Instruments the complete path:
          detection timestamp (t_detect)
          → interrupt request timestamp (t_req)
          → confirmed PortAudio output cessation (t_stop_confirmed).
        Returns the elapsed latency in milliseconds from detection (or request if t_detect is None)
        to confirmed output cessation.
        """
        t_req = time.monotonic()
        if t_detect is not None and isinstance(t_detect, (int, float)):
            effective_detect = float(t_detect)
        else:
            effective_detect = t_req
        self._interrupt_flag.set()

        with self._playback_lock:
            stream = self._active_stream
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception as exc:
                    logger.debug(f"[Playback] Stop error on stream: {exc}")
                finally:
                    self._active_stream = None

        t_stop_confirmed = time.monotonic()
        req_to_stop_ms = (t_stop_confirmed - t_req) * 1000.0
        detection_to_stop_ms = (t_stop_confirmed - effective_detect) * 1000.0

        self._last_t_detect = effective_detect
        self._last_t_req = t_req
        self._last_t_stop_confirmed = t_stop_confirmed
        self._last_interrupt_latency_ms = req_to_stop_ms
        self._last_detection_to_stop_ms = detection_to_stop_ms
        self._is_playing = False

        logger.debug(
            f"[Playback] Interrupted: detect->stop={detection_to_stop_ms:.3f}ms, "
            f"req->stop={req_to_stop_ms:.3f}ms"
        )
        return detection_to_stop_ms

    async def play_audio_bytes(
        self,
        audio_bytes: bytes,
        *,
        on_progress: Optional[Callable[[float], None]] = None,
    ) -> bool:
        """
        Plays audio bytes asynchronously.
        Returns True if played to completion, False if interrupted or error.
        """
        if not audio_bytes:
            return True

        self._interrupt_flag.clear()
        loop = asyncio.get_running_loop()

        # Run playback on dedicated thread to ensure non-blocking asyncio loop
        completed = await loop.run_in_executor(
            None, self._play_sync, audio_bytes, on_progress
        )
        return completed

    def _play_sync(
        self,
        audio_bytes: bytes,
        on_progress: Optional[Callable[[float], None]] = None,
    ) -> bool:
        """Synchronous chunked playback executing in an executor thread."""
        from jarvis.voice.audio_utils import decode_audio
        try:
            samples, sr = decode_audio(audio_bytes)
        except Exception as exc:
            logger.warning(f"[Playback] Audio decode failed: {exc}")
            return False

        if samples is None or len(samples) == 0:
            return True

        # Ensure 2D shape for sounddevice: (frames, channels)
        if samples.ndim == 1:
            samples = samples.reshape(-1, 1)

        total_frames = samples.shape[0]
        channels = samples.shape[1]

        import sounddevice as sd

        self._is_playing = True
        current_frame = 0

        try:
            with self._playback_lock:
                if self._interrupt_flag.is_set():
                    self._is_playing = False
                    return False

                stream = sd.OutputStream(
                    samplerate=sr,
                    channels=channels,
                    dtype="float32",
                    blocksize=self.CHUNK_SIZE,
                )
                stream.start()
                self._active_stream = stream

            while current_frame < total_frames:
                if self._interrupt_flag.is_set():
                    logger.debug("[Playback] Interrupted mid-stream")
                    return False

                end_frame = min(current_frame + self.CHUNK_SIZE, total_frames)
                chunk = samples[current_frame:end_frame]

                # Pass chunk to acoustic spectrum analyzer callback
                if self._on_audio_chunk:
                    try:
                        self._on_audio_chunk(chunk[:, 0], sr)
                    except Exception:
                        pass

                try:
                    stream.write(chunk)
                except Exception as write_exc:
                    logger.warning(f"[Playback] Output write error: {write_exc}")
                    return False

                current_frame = end_frame
                if on_progress:
                    try:
                        on_progress(current_frame / total_frames)
                    except Exception:
                        pass

            # Final check
            if self._interrupt_flag.is_set():
                return False

            return True

        except Exception as exc:
            logger.warning(f"[Playback] Audio output device failed: {exc}")
            return False

        finally:
            with self._playback_lock:
                if self._active_stream is not None:
                    try:
                        self._active_stream.stop()
                        self._active_stream.close()
                    except Exception:
                        pass
                    self._active_stream = None
            self._is_playing = False
