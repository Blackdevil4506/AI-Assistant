"""
jarvis/voice/pipeline.py  (enhanced)
──────────────────────────────────────
Full-duplex voice pipeline — state machine orchestrating all voice components.

New additions vs previous build (sourced from old voice/voice_session.py):
  • Sleep / wake mode  — pipeline goes dormant on kill phrase, wakes on command
  • Kill phrases       — "Jarvis kill yourself" stops services gracefully
  • Mute / unmute      — relay to TTS engine; pipeline keeps running
  • Mobile audio       — process_mobile_audio() for Android mic chunks
  • GPU scheduler      — acquires STT slot before local transcription
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, List, Optional, TYPE_CHECKING

import numpy as np
import sounddevice as sd  # type: ignore

if TYPE_CHECKING:
    from jarvis.core.config import VoiceConfig
    from jarvis.core.events import EventBus
    from jarvis.voice.wake_word import WakeWordEngine, WakeResult
    from jarvis.voice.vad import VADEngine
    from jarvis.voice.stt import STTEngine
    from jarvis.voice.tts import TTSEngine

logger = logging.getLogger(__name__)


# ── State machine ─────────────────────────────────────────────────────────────

class PipelineState(str, Enum):
    IDLE         = "idle"
    LISTENING    = "listening"
    TRANSCRIBING = "transcribing"
    THINKING     = "thinking"
    SPEAKING     = "speaking"
    SLEEPING     = "sleeping"   # NEW — dormant, wake word still monitored
    ERROR        = "error"


@dataclass
class PipelineContext:
    state:        PipelineState = PipelineState.IDLE
    entered_at:   float = field(default_factory=time.monotonic)
    wake_keyword: str   = ""
    transcript:   str   = ""
    last_error:   str   = ""

    def transition(self, new_state: PipelineState) -> None:
        elapsed = time.monotonic() - self.entered_at
        logger.info(
            f"[pipeline] {self.state.value:>12}  →  {new_state.value:<12}  "
            f"({elapsed:.2f}s)"
        )
        self.state      = new_state
        self.entered_at = time.monotonic()

    @property
    def is_busy(self) -> bool:
        return self.state not in (PipelineState.IDLE, PipelineState.SLEEPING)


# ── Kill / sleep phrase lists ──────────────────────────────────────────────────

_KILL_PHRASES = {
    "jarvis kill yourself",
    "kill yourself",
    "shutdown jarvis",
    "jarvis shutdown",
}

_SLEEP_PHRASES = {
    "jarvis sleep",
    "go to sleep",
    "sleep mode",
    "jarvis go to sleep",
}

_WAKE_PHRASES = {
    "jarvis wake up",
    "wake up",
    "i need you",
    "jarvis i need you",
}


# ── Pipeline ──────────────────────────────────────────────────────────────────

class VoicePipeline:
    """
    Full-duplex voice pipeline.

    Usage:
        pipeline = VoicePipeline(cfg, bus)
        pipeline.set_response_handler(agent.handle)
        await pipeline.start()
    """

    _PRE_ROLL_CHUNKS = 6   # ~200 ms of audio kept before wake word fires

    def __init__(self, cfg: "VoiceConfig", bus: "EventBus") -> None:
        self._cfg     = cfg
        self._bus     = bus
        self._ctx     = PipelineContext()

        # Thread → asyncio bridge
        self._chunk_q: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=512)
        self._pre_roll: List[np.ndarray] = []

        # State flags
        self._is_sleeping  = False
        self._is_muted     = False
        self._last_wake_ts = 0.0

        # Sub-engines (lazy-initialised)
        self._wake: Optional["WakeWordEngine"] = None
        self._vad:  Optional["VADEngine"]      = None
        self._stt:  Optional["STTEngine"]      = None
        self._tts:  Optional["TTSEngine"]      = None

        # sounddevice stream
        self._stream: Optional[sd.InputStream] = None

        # Agent callback
        self._response_handler: Optional[Callable] = None

        # Interrupt flag (checked by speak loop)
        self._interrupt = asyncio.Event()

        # Main loop reference
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ── Public API ────────────────────────────────────────────────────────

    def set_response_handler(self, handler: Callable) -> None:
        """Register the async agent: async def handler(text: str) → str."""
        self._response_handler = handler

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        await self._init_engines()
        self._open_mic_stream()
        logger.info(
            f"VoicePipeline ONLINE | "
            f"wake={self._cfg.wake_engine}  "
            f"stt={self._cfg.stt_engine}  "
            f"tts={self._cfg.tts_engine}"
        )
        await self._run_loop()

    async def stop(self) -> None:
        logger.info("VoicePipeline shutting down…")
        if self._stream:
            self._stream.stop()
            self._stream.close()
        if self._wake:
            self._wake.stop()

    async def speak(self, text: str) -> None:
        """Directly trigger TTS (for proactive announcements)."""
        await self._do_speak(text)

    # ── Sleep / wake / mute ───────────────────────────────────────────────

    async def sleep(self) -> None:
        """Enter sleep mode — mic stays open for wake phrase, all else ignored."""
        if self._is_sleeping:
            return
        self._is_sleeping = True
        self._ctx.transition(PipelineState.SLEEPING)
        await self._emit_state()
        if self._cfg.sounds_enabled:
            await self._play_sound_file(self._cfg.wake_sound)
        logger.info("Pipeline sleeping. Wake phrase: 'Jarvis wake up'")

    async def wake(self) -> None:
        """Exit sleep mode — resume normal voice interaction."""
        if not self._is_sleeping:
            return
        self._is_sleeping = False
        self._ctx.transition(PipelineState.IDLE)
        await self._emit_state()
        logger.info("Pipeline awake.")

    def mute(self) -> None:
        """Silence TTS output without stopping the pipeline."""
        self._is_muted = True
        if self._tts:
            self._tts.mute()
        logger.info("Pipeline muted (TTS silenced).")

    def unmute(self) -> None:
        self._is_muted = False
        if self._tts:
            self._tts.unmute()
        logger.info("Pipeline unmuted.")

    def toggle_mute(self) -> bool:
        if self._is_muted:
            self.unmute()
        else:
            self.mute()
        return self._is_muted

    # ── Engine initialisation ─────────────────────────────────────────────

    async def _init_engines(self) -> None:
        from jarvis.voice.wake_word import build_wake_engine
        from jarvis.voice.vad       import load_vad
        from jarvis.voice.stt       import build_stt_engine
        from jarvis.voice.tts       import build_tts_engine

        self._wake = build_wake_engine(self._cfg)
        self._wake.start(on_detect=self._on_wake_word_detected)
        self._vad  = load_vad(threshold=self._cfg.vad_threshold)
        self._stt  = build_stt_engine(self._cfg)
        self._tts  = build_tts_engine(self._cfg)
        logger.info(
            f"Engines ready | wake={type(self._wake).__name__}  "
            f"vad={self._vad.name}  "
            f"stt={type(self._stt).__name__}  "
            f"tts={type(self._tts).__name__}"
        )

    # ── Mic stream ────────────────────────────────────────────────────────

    def _open_mic_stream(self) -> None:
        loop = self._loop

        def _cb(indata: np.ndarray, frames: int, _time, status) -> None:
            if status:
                logger.debug(f"sd status: {status}")
            chunk = indata[:, 0].copy()
            self._pre_roll.append(chunk)
            if len(self._pre_roll) > self._PRE_ROLL_CHUNKS:
                self._pre_roll.pop(0)
            try:
                loop.call_soon_threadsafe(self._chunk_q.put_nowait, chunk)
            except asyncio.QueueFull:
                pass

        self._stream = sd.InputStream(
            samplerate=self._cfg.sample_rate,
            channels=1,
            dtype="int16",
            blocksize=self._cfg.chunk_frames,
            device=self._cfg.input_device_index,
            callback=_cb,
        )
        self._stream.start()
        logger.info(
            f"Mic stream open | "
            f"device={self._cfg.input_device_index or 'default'}  "
            f"rate={self._cfg.sample_rate} Hz"
        )

    # ── Wake word callback ────────────────────────────────────────────────

    def _on_wake_word_detected(self, result: "WakeResult") -> None:
        now = time.monotonic()
        if self._ctx.is_busy:
            return
        if now - self._last_wake_ts < self._cfg.wake_cooldown_s:
            return
        self._last_wake_ts = now
        logger.info(f"Wake word: '{result.keyword}'  score={result.score:.2f}")
        self._bus.emit_sync("pipeline.wake", keyword=result.keyword, score=result.score)
        if self._loop:
            self._loop.create_task(self._do_wake_sequence())

    # ── Main drain loop ───────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        while True:
            try:
                chunk = await asyncio.wait_for(self._chunk_q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue

            if self._ctx.state == PipelineState.IDLE:
                pcm = chunk.astype(np.int16).tobytes()
                self._wake.process_audio(pcm)
            elif self._ctx.state == PipelineState.SLEEPING:
                # Even when sleeping, feed wake engine to detect wake-up phrase
                pcm = chunk.astype(np.int16).tobytes()
                self._wake.process_audio(pcm)

    # ── Wake → Listening ──────────────────────────────────────────────────

    async def _do_wake_sequence(self) -> None:
        # If sleeping, only respond to explicit wake phrases
        if self._is_sleeping:
            # Will be checked after transcription
            pass

        self._ctx.transition(PipelineState.LISTENING)
        await self._emit_state()

        if self._cfg.sounds_enabled:
            await self._play_sound_file(self._cfg.wake_sound)

        utterance_pcm = await self._collect_utterance()

        if utterance_pcm is None:
            self._ctx.transition(
                PipelineState.SLEEPING if self._is_sleeping else PipelineState.IDLE
            )
            await self._emit_state()
            return

        await self._do_transcription(utterance_pcm)

    # ── Utterance collection ──────────────────────────────────────────────

    async def _collect_utterance(self) -> Optional[bytes]:
        frames: List[np.ndarray] = []
        if self._pre_roll:
            frames.extend(self._pre_roll)
            self._pre_roll.clear()

        silence_started: Optional[float] = None
        recording_start = time.monotonic()
        heard_speech    = False

        while True:
            elapsed = time.monotonic() - recording_start
            if elapsed > self._cfg.max_record_s:
                break
            if not heard_speech and elapsed > 5.0:
                return None

            try:
                chunk = await asyncio.wait_for(self._chunk_q.get(), timeout=0.3)
            except asyncio.TimeoutError:
                continue

            frames.append(chunk)
            pcm       = chunk.astype(np.int16).tobytes()
            is_speech = self._vad.is_speech(pcm, self._cfg.sample_rate)

            if is_speech:
                heard_speech    = True
                silence_started = None
            else:
                if silence_started is None and heard_speech:
                    silence_started = time.monotonic()
                elif silence_started and (
                    time.monotonic() - silence_started >= self._cfg.silence_timeout_s
                ):
                    break

        if not frames:
            return None

        audio = np.concatenate(frames).astype(np.int16).tobytes()
        from jarvis.voice.audio_utils import audio_duration_s
        if audio_duration_s(audio, self._cfg.sample_rate) < 0.4:
            return None
        return audio

    # ── Transcription ─────────────────────────────────────────────────────

    async def _do_transcription(self, audio: bytes) -> None:
        self._ctx.transition(PipelineState.TRANSCRIBING)
        await self._emit_state()

        try:
            # Use GPU scheduler if available (prevents STT + LLM VRAM clash)
            try:
                from jarvis.core.gpu_scheduler import gpu_scheduler
                async with gpu_scheduler.stt_context():
                    result = await asyncio.get_running_loop().run_in_executor(
                        None, self._stt.transcribe, audio, self._cfg.sample_rate
                    )
            except (ImportError, AttributeError):
                result = await asyncio.get_running_loop().run_in_executor(
                    None, self._stt.transcribe, audio, self._cfg.sample_rate
                )
        except Exception as exc:
            logger.error(f"STT error: {exc}", exc_info=True)
            await self._recover(str(exc))
            return

        if result.is_empty:
            self._ctx.transition(
                PipelineState.SLEEPING if self._is_sleeping else PipelineState.IDLE
            )
            await self._emit_state()
            return

        text = result.text.strip()

        # ── Sleep mode: only respond to explicit wake phrases ─────────────
        if self._is_sleeping:
            if any(wp in text.lower() for wp in _WAKE_PHRASES):
                await self.wake()
                from jarvis.voice.tts import TTSEngine
                await self._do_speak(
                    f"I'm back, {getattr(self._cfg, 'user_name', 'sir')}."
                )
            else:
                self._ctx.transition(PipelineState.SLEEPING)
                await self._emit_state()
            return

        # ── Kill phrases — shut down gracefully ───────────────────────────
        if any(kp in text.lower() for kp in _KILL_PHRASES):
            await self._do_speak(
                f"Shutting down all services, "
                f"{getattr(self._cfg, 'user_name', 'sir')}. "
                f"Call my name when you need me."
            )
            await self._bus.emit("pipeline.kill_requested")
            return

        # ── Sleep phrases ─────────────────────────────────────────────────
        if any(sp in text.lower() for sp in _SLEEP_PHRASES):
            await self._do_speak(
                f"Entering sleep mode, {getattr(self._cfg, 'user_name', 'sir')}. "
                f"Say 'Jarvis wake up' when you need me."
            )
            await self.sleep()
            return

        # ── Mute toggle ───────────────────────────────────────────────────
        if any(w in text.lower() for w in ("mute yourself", "stop talking", "be quiet")):
            if self._is_muted:
                self.unmute()
            else:
                self.mute()
            return

        self._ctx.transcript = text
        logger.info(f"Transcript: '{text}'  [{result.engine}, {result.duration:.2f}s]")
        await self._bus.emit("pipeline.transcript", text=text, engine=result.engine)
        await self._do_thinking(text)

    # ── Thinking (agent handoff) ──────────────────────────────────────────

    async def _do_thinking(self, transcript: str) -> None:
        self._ctx.transition(PipelineState.THINKING)
        await self._emit_state()

        if self._response_handler is None:
            response = f"Understood. You said: {transcript}. No agent is connected yet."
        else:
            try:
                response = await self._response_handler(transcript)
            except Exception as exc:
                logger.error(f"Agent handler error: {exc}", exc_info=True)
                await self._recover(str(exc))
                return

        if response and response.strip():
            await self._do_speak(response)
        else:
            self._ctx.transition(PipelineState.IDLE)
            await self._emit_state()

    # ── TTS playback ──────────────────────────────────────────────────────

    async def _do_speak(self, text: str) -> None:
        if self._is_muted:
            logger.debug(f"TTS muted — skipping: '{text[:60]}'")
            self._ctx.transition(PipelineState.IDLE)
            await self._emit_state()
            return

        self._ctx.transition(PipelineState.SPEAKING)
        await self._emit_state()
        await self._bus.emit("pipeline.tts_start", text=text)

        self._tts._is_speaking = True
        t0 = time.monotonic()
        try:
            audio_bytes = await self._tts.synthesize(text)
            await self._play_audio_bytes(audio_bytes)
        except Exception as exc:
            logger.error(f"TTS error: {exc}", exc_info=True)
        finally:
            self._tts._is_speaking = False

        await self._bus.emit("pipeline.tts_end", duration_s=time.monotonic() - t0)
        self._ctx.transition(PipelineState.IDLE)
        await self._emit_state()

    # ── Audio playback helpers ─────────────────────────────────────────────

    async def _play_audio_bytes(self, audio: bytes) -> None:
        from jarvis.voice.audio_utils import decode_audio
        loop    = asyncio.get_running_loop()
        samples, sr = await loop.run_in_executor(None, decode_audio, audio)
        self._interrupt.clear()
        await loop.run_in_executor(None, sd.play, samples, sr)
        await loop.run_in_executor(None, sd.wait)

    async def _play_sound_file(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            import soundfile as sf  # type: ignore
            loop = asyncio.get_running_loop()
            data, sr = await loop.run_in_executor(None, sf.read, str(path))
            await loop.run_in_executor(None, sd.play, data, sr)
            await loop.run_in_executor(None, sd.wait)
        except Exception as exc:
            logger.debug(f"Sound play failed: {exc}")

    # ── Mobile audio (Android app) ────────────────────────────────────────

    async def process_mobile_audio(self, audio_bytes: bytes) -> None:
        """
        Handle raw audio chunks sent from the Android app via WebSocket.
        Bypasses wake word detection — assumes the app already confirmed intent.
        """
        if not audio_bytes:
            return
        if self._ctx.is_busy:
            logger.debug("Mobile audio ignored — pipeline busy.")
            return

        self._ctx.transition(PipelineState.TRANSCRIBING)
        await self._emit_state()

        try:
            from jarvis.core.gpu_scheduler import gpu_scheduler
            async with gpu_scheduler.stt_context():
                result = await asyncio.get_running_loop().run_in_executor(
                    None, self._stt.transcribe, audio_bytes, self._cfg.sample_rate
                )
        except (ImportError, AttributeError):
            result = await asyncio.get_running_loop().run_in_executor(
                None, self._stt.transcribe, audio_bytes, self._cfg.sample_rate
            )
        except Exception as exc:
            logger.error(f"Mobile STT error: {exc}")
            await self._recover(str(exc))
            return

        if not result.is_empty:
            await self._bus.emit("pipeline.transcript", text=result.text, engine=result.engine)
            await self._do_thinking(result.text)
        else:
            self._ctx.transition(PipelineState.IDLE)
            await self._emit_state()

    # ── Error recovery ────────────────────────────────────────────────────

    async def _recover(self, error: str = "") -> None:
        self._ctx.last_error = error
        self._ctx.transition(PipelineState.ERROR)
        await self._emit_state()
        if self._cfg.sounds_enabled:
            await self._play_sound_file(self._cfg.error_sound)
        await asyncio.sleep(1.0)
        self._ctx.transition(PipelineState.IDLE)
        await self._emit_state()

    # ── Event emission helper ─────────────────────────────────────────────

    async def _emit_state(self) -> None:
        await self._bus.emit(
            "pipeline.state",
            state      = self._ctx.state.value,
            keyword    = self._ctx.wake_keyword,
            transcript = self._ctx.transcript,
            sleeping   = self._is_sleeping,
            muted      = self._is_muted,
        )

    # ── Introspection ─────────────────────────────────────────────────────

    @property
    def state(self) -> PipelineState:
        return self._ctx.state

    @property
    def is_speaking(self) -> bool:
        return self._ctx.state == PipelineState.SPEAKING

    @property
    def is_sleeping(self) -> bool:
        return self._is_sleeping

    @property
    def is_muted(self) -> bool:
        return self._is_muted

    def status_dict(self) -> dict:
        return {
            "state":      self._ctx.state.value,
            "keyword":    self._ctx.wake_keyword,
            "transcript": self._ctx.transcript,
            "sleeping":   self._is_sleeping,
            "muted":      self._is_muted,
            "uptime_s":   time.monotonic() - self._ctx.entered_at,
        }
