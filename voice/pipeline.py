"""
jarvis/voice/pipeline.py  (enhanced Phase 10.2.18)
──────────────────────────────────────────────────
Full-duplex conversational voice pipeline — state machine orchestrating all voice components.

Phase 10.2.18 Conversational Voice Intelligence & Full-Duplex Architecture:
  • Non-blocking interruptible audio playback (subordinate InterruptiblePlayback) with <50ms cut-off
  • Full-duplex microphone surveillance during SPEAKING
  • Multi-modal barge-in (Wake phrases + Interruption keywords + Confidence acoustic speech)
  • Self-speech acoustic protection & output reference gating
  • Conversational follow-up dwell window (4–6s) for natural multi-turn dialogue without wake-word repetition
  • Subordinate SpectrumAnalyzer emitting 16-band FFT and RMS energy @ <= 30 FPS over WebSocket
  • Adaptive vocal delivery (standard, quiet, whisper/hushed) reflecting user activity & delivery policies
  • Workstation lock privacy gate (no TTS, no barge-in, zero cloud leakage)
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, List, Optional, Set, TYPE_CHECKING

import numpy as np
import sounddevice as sd  # type: ignore

from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.spectrum_analyzer import SpectrumAnalyzer


def is_workstation_locked() -> bool:
    """Helper to safely query workstation lock state without circular imports."""
    try:
        from jarvis.runtime.daily_rhythm import is_workstation_locked as _lock_fn
        return _lock_fn()
    except Exception:
        return False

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
    FOLLOW_UP    = "follow_up"   # Conversational follow-up dwell window
    SLEEPING     = "sleeping"    # Dormant, wake word still monitored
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
            f"[pipeline] {self.state.value:>12}  ->  {new_state.value:<12}  "
            f"({elapsed:.2f}s)"
        )
        self.state      = new_state
        self.entered_at = time.monotonic()

    @property
    def is_busy(self) -> bool:
        # Note: FOLLOW_UP is conversational but ready to capture immediate speech
        return self.state in (PipelineState.LISTENING, PipelineState.TRANSCRIBING, PipelineState.THINKING)


# ── Kill / sleep / interruption phrase lists ───────────────────────────────────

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

_INTERRUPTION_KEYWORDS = {
    "stop",
    "wait",
    "hold on",
    "cancel",
    "quiet",
    "shut up",
    "halt",
    "enough",
}


# ── Pipeline ──────────────────────────────────────────────────────────────────

class VoicePipeline:
    """
    Full-duplex conversational voice pipeline.

    Sole voice interaction authority coordinating microphone capture,
    VAD, wake word detection, STT transcription, thinking, and
    non-blocking interruptible TTS output.
    """

    _PRE_ROLL_CHUNKS = 6   # ~200 ms of audio kept before wake word fires
    SPECTRUM_MIN_INTERVAL_S = 0.033  # Max 30 FPS for WebSocket HUD emissions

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
        self._running      = False

        # Sub-engines (lazy-initialised)
        self._wake: Optional["WakeWordEngine"] = None
        self._vad:  Optional["VADEngine"]      = None
        self._stt:  Optional["STTEngine"]      = None
        self._tts:  Optional["TTSEngine"]      = None

        # sounddevice stream
        self._stream: Optional[sd.InputStream] = None

        # Agent callback
        self._response_handler: Optional[Callable] = None

        # Subordinate components
        self._spectrum_analyzer = SpectrumAnalyzer(sample_rate=self._cfg.sample_rate)
        self._playback = InterruptiblePlayback(
            on_audio_chunk=self._on_playback_audio_chunk,
            default_sample_rate=self._cfg.sample_rate,
        )

        # Conversational dwell settings
        self._dwell_s: float = getattr(cfg, "follow_up_dwell_s", 5.0)
        self._dwell_task: Optional[asyncio.Task] = None

        # Barge-in settings & self-speech tracking
        self._last_barge_in_latency_ms: float = 0.0
        self._last_barge_in_metrics: dict = {}
        self._last_spectrum_emit_ts: float = 0.0
        self._recent_playback_energy: float = 0.0
        self._speech_started_ts: float = 0.0
        # Phase 10.2.19 Streaming Synthesis Pool & Session Tracking
        self._active_synth_pool = None
        self._active_cognitive_stream = None
        self._active_feeder_task: Optional[asyncio.Task] = None
        self._active_collect_task: Optional[asyncio.Task] = None
        self._last_speech_barge_in_ts: float = 0.0
        self._consecutive_speech_barge_in_frames: int = 0

        # Phase 10.2.32: Monotonic generation counters for race-condition protection
        # _turn_generation: incremented on every barge-in / new listening turn.
        # Playback/streaming finally-blocks capture a snapshot at entry; if the
        # snapshot no longer matches the current value the turn is stale and must
        # not clobber the active LISTENING/TRANSCRIBING state.
        self._turn_generation: int = 0
        # _dwell_generation: incremented when a FOLLOW_UP dwell period starts or
        # is cancelled.  The dwell worker captures a snapshot; only the matching
        # generation may emit follow_up_end or transition to IDLE.
        self._dwell_generation: int = 0

        # Main loop reference
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ── Public API ────────────────────────────────────────────────────────

    def set_response_handler(self, handler: Callable) -> None:
        """Register the async agent: async def handler(text: str) → str."""
        self._response_handler = handler

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._loop = asyncio.get_running_loop()
        await self._init_engines()
        self._open_mic_stream()
        logger.info(
            f"VoicePipeline ONLINE (Full-Duplex) | "
            f"wake={self._cfg.wake_engine}  "
            f"stt={self._cfg.stt_engine}  "
            f"tts={self._cfg.tts_engine}  "
            f"dwell={self._dwell_s}s"
        )
        self._loop.create_task(self._run_loop(), name="voice_pipeline_run_loop")

    async def stop(self) -> None:
        logger.info("VoicePipeline shutting down…")
        self._running = False
        self._cancel_dwell_timer()
        # Phase 10.2.33: Save reference to active collection task before interrupt() clears it
        collect_task = self._active_collect_task
        self.interrupt()
        if collect_task is not None and not collect_task.done():
            collect_task.cancel()
            try:
                await collect_task
            except (asyncio.CancelledError, Exception):
                pass
        self._active_collect_task = None
        self._ctx.transition(PipelineState.IDLE)
        await self._emit_state()

        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

        if self._wake:
            try:
                self._wake.stop()
            except Exception:
                pass

    def interrupt(self, t_detect: Optional[float] = None) -> float:
        """
        Instant barge-in cancellation. Aborts active TTS audio immediately.
        Instruments complete path: detection -> request -> PortAudio cessation.
        Target: < 50ms latency. Returns elapsed detection-to-stop latency in ms.
        """
        latency_ms = self._playback.interrupt(t_detect=t_detect)
        self._last_barge_in_latency_ms = latency_ms
        self._last_barge_in_metrics = dict(self._playback.last_barge_in_metrics)

        # Cancel active pipelined synthesis pool
        if self._active_synth_pool is not None:
            try:
                self._active_synth_pool.cancel()
            except Exception:
                pass

        # Cancel active streaming feeder task and schedule proper drain if running
        feeder = self._active_feeder_task
        self._active_feeder_task = None
        if feeder is not None and not feeder.done():
            try:
                feeder.cancel()
                if self._loop and self._loop.is_running():
                    async def _drain_feeder(t):
                        try:
                            await t
                        except (asyncio.CancelledError, Exception):
                            pass
                    self._loop.create_task(_drain_feeder(feeder))
            except Exception:
                pass

        # Cancel active cognitive stream session
        stream = self._active_cognitive_stream
        self._active_cognitive_stream = None
        if stream is not None:
            try:
                if hasattr(stream, "cancel"):
                    if self._loop and self._loop.is_running():
                        self._loop.create_task(stream.cancel("barge_in"))
            except Exception:
                pass

        # Phase 10.2.33: Cancel active collection/transcription task
        collect_task = self._active_collect_task
        self._active_collect_task = None
        if collect_task is not None and not collect_task.done():
            try:
                collect_task.cancel()
                if self._loop and self._loop.is_running():
                    async def _drain_collect(t):
                        try:
                            await t
                        except (asyncio.CancelledError, Exception):
                            pass
                    self._loop.create_task(_drain_collect(collect_task))
            except Exception:
                pass

        if self._tts:
            try:
                self._tts._set_interrupt(True)
                if hasattr(self._tts, "_is_speaking"):
                    self._tts._is_speaking = False
            except Exception:
                pass

        # Phase 10.2.32: Increment turn generation so any in-flight playback
        # finally-block that captures a stale generation knows it must not
        # clobber the new LISTENING/TRANSCRIBING state.
        self._turn_generation += 1

        # Ensure pipeline state cannot remain permanently stuck in SPEAKING after
        # interruption.  Only transition to IDLE here; barge-in callers
        # (_check_speaking_barge_in, _on_wake_word_detected) will immediately
        # transition to LISTENING right after this returns, so IDLE is a brief
        # transient.  Do NOT transition if already in LISTENING/TRANSCRIBING
        # (a previous fast barge-in may have already moved the state forward).
        if self._ctx.state == PipelineState.SPEAKING:
            self._ctx.transition(PipelineState.IDLE)
            if self._loop and self._loop.is_running():
                self._loop.create_task(self._emit_state())

        return latency_ms

    @property
    def _interrupt(self) -> Any:
        """Compatibility property for legacy or external callers expecting an Event-like interrupt trigger."""
        class _InterruptAdapter:
            def __init__(self, pipeline: "VoicePipeline"):
                self._p = pipeline
            def set(self) -> None:
                self._p.interrupt()
            def is_set(self) -> bool:
                return not self._p.is_speaking
        return _InterruptAdapter(self)

    def set_follow_up_dwell(self, seconds: float) -> None:
        """Configure conversational follow-up dwell window (typically 4-6s)."""
        self._dwell_s = max(0.0, float(seconds))

    def is_in_follow_up(self) -> bool:
        """Returns True if the pipeline is actively dwelling in FOLLOW_UP state."""
        return self._ctx.state == PipelineState.FOLLOW_UP

    async def _set_state(self, new_state: PipelineState) -> None:
        """Explicit state transition helper."""
        self._ctx.transition(new_state)
        await self._emit_state()

    async def speak(self, text: str, *, rate: Optional[str] = None, pitch: Optional[str] = None, volume: Optional[str] = None) -> None:
        """Directly trigger TTS with optional vocal modulation (for proactive announcements)."""
        logger.info(f"[tts] speak source=proactive text={text[:120]!r}")
        await self._do_speak(text, rate=rate, pitch=pitch, volume=volume)

    # ── Sleep / wake / mute ───────────────────────────────────────────────

    async def sleep(self) -> None:
        """Enter sleep mode — mic stays open for wake phrase, all else ignored."""
        if self._is_sleeping:
            return
        self._cancel_dwell_timer()
        self.interrupt()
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
        self.interrupt()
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
        if hasattr(self._stt, "warmup"):
            import threading
            def _bg_warmup() -> None:
                try:
                    self._stt.warmup()
                except Exception as exc:
                    logger.warning(f"STT warmup failed: {exc}")
            threading.Thread(target=_bg_warmup, daemon=True, name="stt_warmup").start()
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
            except (asyncio.QueueFull, AttributeError):
                pass

        try:
            from jarvis.voice.audio_devices import resolve_input_device
            dev_idx = resolve_input_device(self._cfg)
            try:
                self._stream = sd.InputStream(
                    samplerate=self._cfg.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=self._cfg.chunk_frames,
                    device=dev_idx,
                    callback=_cb,
                )
            except sd.PortAudioError as exc:
                logger.warning(f"[VoicePipeline] PortAudioError on device={dev_idx} ({exc}); retrying with device=None")
                self._stream = sd.InputStream(
                    samplerate=self._cfg.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=self._cfg.chunk_frames,
                    device=None,
                    callback=_cb,
                )
            self._stream.start()
            logger.info(
                f"Mic stream open | "
                f"device={self._cfg.input_device_index or 'default'}  "
                f"rate={self._cfg.sample_rate} Hz"
            )
        except Exception as exc:
            logger.warning(f"[VoicePipeline] Failed to open microphone stream: {exc}")
            self._stream = None

    # ── Wake word callback ────────────────────────────────────────────────

    def _on_wake_word_detected(self, result: "WakeResult") -> None:
        now = time.monotonic()

        # Check workstation lock privacy boundary
        if is_workstation_locked():
            logger.debug("[VoicePipeline] Wake word ignored: Workstation is locked.")
            return

        # Barge-in during SPEAKING
        if self._ctx.state == PipelineState.SPEAKING:
            # Wake-word during speech arbitration:
            # Wake word is distinct from JARVIS's voice, but verify confidence threshold if provided
            score = getattr(result, "score", 1.0)
            if score < 0.55:
                logger.debug(f"[VoicePipeline] Wake barge-in ignored due to low confidence: {score:.2f}")
                return

            t_detect = getattr(result, "timestamp", None) or now
            logger.info(f"[VoicePipeline] Wake-word barge-in triggered: '{result.keyword}' (score={score:.2f})")
            latency_ms = self.interrupt(t_detect=t_detect)
            self._loop.create_task(
                self._bus.emit(
                    "pipeline.barge_in",
                    reason="wake_word",
                    keyword=result.keyword,
                    latency_ms=latency_ms,
                    metrics=self._last_barge_in_metrics,
                )
            )
            self._last_wake_ts = now
            if self._loop:
                self._active_collect_task = self._loop.create_task(self._do_wake_sequence(barge_in=True))
            return

        if self._ctx.is_busy:
            return
        if now - self._last_wake_ts < self._cfg.wake_cooldown_s:
            return
        self._last_wake_ts = now
        
        # Phase 10.2.20: Dual-Mode Wake Classification
        from jarvis.voice.wake_word import classify_invocation
        inv_class = getattr(result, "invocation_class", None) or classify_invocation(
            result.keyword,
            normal_phrases=getattr(self._cfg, "normal_wake_phrases", None),
            full_presence_phrases=getattr(self._cfg, "full_presence_wake_phrases", None),
            stand_down_phrases=getattr(self._cfg, "fullscreen_exit_phrases", None),
        )
        logger.info(f"Wake word: '{result.keyword}' (class={inv_class}) score={result.score:.2f}")

        if inv_class == "FULL_PRESENCE_WAKE":
            try:
                from jarvis.ui.presence import presence_manager
                if self._loop:
                    self._loop.create_task(presence_manager.enter_full_presence(trigger=f"wake:{result.keyword}"))
            except Exception as exc:
                logger.debug(f"[VoicePipeline] Full presence transition notice: {exc}")

        self._bus.emit_sync("pipeline.wake", keyword=result.keyword, score=result.score, invocation_class=inv_class)
        if self._loop:
            self._active_collect_task = self._loop.create_task(self._do_wake_sequence())

    # ── Main drain loop ───────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        while self._running:
            try:
                chunk = await asyncio.wait_for(self._chunk_q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue

            pcm = chunk.astype(np.int16).tobytes()

            # Emit live microphone audio spectrum if not currently outputting TTS
            if self._ctx.state != PipelineState.SPEAKING:
                self._emit_spectrum(pcm, source="mic")

            # Evaluate state-dependent audio processing
            if self._ctx.state in (PipelineState.IDLE, PipelineState.SLEEPING):
                if self._wake:
                    self._wake.process_audio(pcm)

            elif self._ctx.state == PipelineState.FOLLOW_UP:
                # In FOLLOW_UP, any valid human speech immediately starts listening turn
                if self._vad and self._vad.is_speech(pcm, self._cfg.sample_rate):
                    logger.info("[VoicePipeline] Speech detected in FOLLOW_UP — starting new turn without wake word")
                    self._cancel_dwell_timer()
                    self._ctx.transition(PipelineState.LISTENING)
                    await self._emit_state()
                    self._active_collect_task = asyncio.create_task(self._do_collect_and_transcribe())
                elif self._wake:
                    # Wake word can also fire
                    self._wake.process_audio(pcm)

            elif self._ctx.state == PipelineState.SPEAKING:
                # Full-duplex barge-in surveillance during TTS playback
                await self._check_speaking_barge_in(pcm, chunk)

    # ── Full-duplex Barge-In Surveillance ─────────────────────────────────

    async def _check_speaking_barge_in(self, pcm: bytes, chunk: np.ndarray) -> None:
        """
        Multi-signal full-duplex arbitration while SPEAKING:
        - playback state/reference (is_playing, recent playback energy)
        - VAD confidence / speech presence
        - wake-word confidence
        - cooldown / debounce (ignores transients within initial 150ms of speech output)
        - playback energy vs microphone energy dynamic ratio

        Acceptance targets:
        - No self-interruption loops from JARVIS's own acoustic echo
        - User "stop" / wake interruption remains reliably detectable
        """
        if is_workstation_locked():
            return

        t_now = time.monotonic()

        # 1. Wake word evaluation (processed by wake engine; wake word is phonetically distinct)
        if self._wake:
            self._wake.process_audio(pcm)

        # 2. VAD confidence & speech presence
        if not self._vad:
            self._consecutive_speech_barge_in_frames = 0
            return

        is_speech = self._vad.is_speech(pcm, self._cfg.sample_rate)
        if not is_speech:
            self._consecutive_speech_barge_in_frames = 0
            return

        # Debounce: avoid interruption within first 120ms of speech playback initiation
        if self._speech_started_ts > 0 and (t_now - self._speech_started_ts) < 0.12:
            self._consecutive_speech_barge_in_frames = 0
            return

        # Cooldown between acoustic speech barge-in triggers to prevent self-interruption loops
        if (t_now - self._last_speech_barge_in_ts) < 0.80:
            self._consecutive_speech_barge_in_frames = 0
            return

        # Calculate microphone input energy
        mic_rms, _ = self._spectrum_analyzer.analyze(pcm)

        # Playback energy reference
        playback_energy = self._recent_playback_energy
        playback_active = self._playback.is_playing or (self._ctx.state == PipelineState.SPEAKING)

        # Multi-signal arbitration:
        # Case A: Self-Speech Echo Protection
        # When speakers are active without headphones, mic picks up echo.
        # If mic energy is dominated by or comparable to speaker output, suppress barge-in.
        if playback_active and playback_energy > 0.05:
            # Echo boundary: mic_rms must exceed playback_energy * 1.30 to prove external user voice
            if mic_rms < (playback_energy * 1.30) or mic_rms < 0.35:
                self._consecutive_speech_barge_in_frames = 0
                return
        elif playback_active and playback_energy <= 0.05:
            # TTS is in soft passage or paused frame; user voice needs to exceed noise floor
            # Require mic_rms >= 0.35 to avoid room noise tripping barge-in
            if mic_rms < 0.35:
                self._consecutive_speech_barge_in_frames = 0
                return

        # Increment consecutive speech frame counter (~32ms per chunk)
        self._consecutive_speech_barge_in_frames += 1
        # Require minimum 3 consecutive speech frames (~100ms) before triggering barge-in
        if self._consecutive_speech_barge_in_frames < 3:
            return

        # Case B: Verified User Acoustic Break-in
        self._consecutive_speech_barge_in_frames = 0
        t_detect = t_now
        logger.info(
            f"[VoicePipeline] Acoustic speech barge-in triggered "
            f"(mic_rms={mic_rms:.2f}, playback_energy={playback_energy:.2f})"
        )
        self._last_speech_barge_in_ts = t_now
        latency_ms = self.interrupt(t_detect=t_detect)
        await self._bus.emit(
            "pipeline.barge_in",
            reason="acoustic_speech",
            keyword="voice",
            latency_ms=latency_ms,
            metrics=self._last_barge_in_metrics,
        )
        self._ctx.transition(PipelineState.LISTENING)
        await self._emit_state()
        self._active_collect_task = asyncio.create_task(self._do_collect_and_transcribe())

    # ── Wake → Listening ──────────────────────────────────────────────────

    async def _do_wake_sequence(self, barge_in: bool = False) -> None:
        wake_gen = self._turn_generation
        self._cancel_dwell_timer()
        self._ctx.transition(PipelineState.LISTENING)
        await self._emit_state()

        if self._cfg.sounds_enabled and not barge_in:
            await self._play_sound_file(self._cfg.wake_sound)

        # Phase 10.2.34: Abort if turn generation was invalidated or superseded
        # while waiting for the wake sound chime to finish playing.
        if self._turn_generation != wake_gen:
            logger.debug(
                f"[VoicePipeline] Wake sequence pre-empted/superseded during sound chime "
                f"(expected turn={wake_gen}, current turn={self._turn_generation}). Aborting collection."
            )
            return

        await self._do_collect_and_transcribe()

    async def _do_collect_and_transcribe(self) -> None:
        # Phase 10.2.33: Register active collection task and snapshot turn generation
        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_collect_task = current_task
        turn_gen = self._turn_generation

        try:
            utterance_pcm = await self._collect_utterance()

            # Verify generation before transitioning or processing
            if self._turn_generation != turn_gen:
                logger.debug(
                    f"[VoicePipeline] Collection completed for stale turn "
                    f"(expected={turn_gen}, current={self._turn_generation}) — ignored."
                )
                return

            if utterance_pcm is None:
                self._ctx.transition(
                    PipelineState.SLEEPING if self._is_sleeping else PipelineState.IDLE
                )
                await self._emit_state()
                return

            await self._do_transcription(utterance_pcm, expected_turn_gen=turn_gen)
        finally:
            if self._active_collect_task is current_task:
                self._active_collect_task = None

    # ── Utterance collection ──────────────────────────────────────────────

    async def _collect_utterance(self) -> Optional[bytes]:
        frames: List[np.ndarray] = []
        if self._pre_roll:
            frames.extend(self._pre_roll)
            self._pre_roll.clear()

        silence_started: Optional[float] = None
        recording_start = time.monotonic()
        heard_speech    = False
        initial_timeout_s = float(getattr(self._cfg, "initial_speech_timeout_s", 6.0))

        while self._running:
            elapsed = time.monotonic() - recording_start
            if elapsed > self._cfg.max_record_s:
                break
            if not heard_speech and elapsed > initial_timeout_s:
                return None

            try:
                chunk = await asyncio.wait_for(self._chunk_q.get(), timeout=0.3)
            except asyncio.TimeoutError:
                continue

            if chunk is None or len(chunk) == 0:
                continue

            frames.append(chunk)
            pcm       = chunk.astype(np.int16).tobytes()
            is_speech = self._vad.is_speech(pcm, self._cfg.sample_rate) if self._vad else True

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

    async def _do_transcription(self, audio: bytes, *, expected_turn_gen: Optional[int] = None) -> None:
        # Phase 10.2.33: Verify turn generation before advancing state to TRANSCRIBING
        if expected_turn_gen is not None and expected_turn_gen != self._turn_generation:
            logger.debug(
                f"[VoicePipeline] Transcription aborted: stale turn gen "
                f"(expected={expected_turn_gen}, current={self._turn_generation})."
            )
            return

        if is_workstation_locked():
            logger.debug("[VoicePipeline] Transcription aborted: Workstation locked.")
            self._ctx.transition(PipelineState.IDLE)
            await self._emit_state()
            return

        self._ctx.transition(PipelineState.TRANSCRIBING)
        await self._emit_state()

        try:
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

        # Phase 10.2.33: Verify turn generation after async STT execution before touching state
        if expected_turn_gen is not None and expected_turn_gen != self._turn_generation:
            logger.debug(
                f"[VoicePipeline] STT result discarded: stale turn gen "
                f"(expected={expected_turn_gen}, current={self._turn_generation})."
            )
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
                await self._do_speak(f"I'm back, {getattr(self._cfg, 'user_name', 'sir')}.")
            else:
                self._ctx.transition(PipelineState.SLEEPING)
                await self._emit_state()
            return

        # ── Kill phrases ──────────────────────────────────────────────────
        if any(kp in text.lower() for kp in _KILL_PHRASES):
            await self._do_speak(
                f"Shutting down all services, {getattr(self._cfg, 'user_name', 'sir')}. Call my name when you need me."
            )
            await self._bus.emit("pipeline.kill_requested")
            return

        # ── Sleep phrases ─────────────────────────────────────────────────
        if any(sp in text.lower() for sp in _SLEEP_PHRASES):
            await self._do_speak(
                f"Entering sleep mode, {getattr(self._cfg, 'user_name', 'sir')}. Say 'Jarvis wake up' when you need me."
            )
            await self.sleep()
            return

        # ── Interruption keywords check ("stop", "quiet", "cancel") ───────
        clean_text = text.lower().strip(".,!?;:")
        if clean_text in _INTERRUPTION_KEYWORDS:
            logger.info(f"[VoicePipeline] Interruption keyword acknowledged: '{clean_text}'")
            self.interrupt()
            self._ctx.transition(PipelineState.IDLE)
            await self._emit_state()
            return

        # ── Phase 10.2.20: Canonical Semantic Invocation Classification ──────────
        from jarvis.voice.wake_word import classify_invocation
        inv_class = classify_invocation(
            text,
            normal_phrases=getattr(self._cfg, "normal_wake_phrases", None),
            full_presence_phrases=getattr(self._cfg, "full_presence_wake_phrases", None),
            stand_down_phrases=getattr(self._cfg, "fullscreen_exit_phrases", None),
        )

        if inv_class == "STAND_DOWN":
            logger.info(f"[VoicePipeline] Canonical stand-down classified from speech: '{text}'")
            try:
                from jarvis.ui.presence import presence_manager
                await presence_manager.exit_full_presence(trigger=f"speech:{text}")
            except Exception as exc:
                logger.debug(f"[VoicePipeline] Stand-down transition note: {exc}")
            await self._do_speak(f"Standing down, {getattr(self._cfg, 'user_name', 'sir')}.")
            return
        elif inv_class == "FULL_PRESENCE_WAKE":
            logger.info(f"[VoicePipeline] Canonical full-presence classified from speech: '{text}'")
            try:
                from jarvis.ui.presence import presence_manager
                await presence_manager.enter_full_presence(trigger=f"speech:{text}")
            except Exception as exc:
                logger.debug(f"[VoicePipeline] Full presence transition note: {exc}")

        # ── Mute toggle ───────────────────────────────────────────────────
        if any(w in text.lower() for w in ("mute yourself", "stop talking", "be quiet")):
            if self._is_muted:
                self.unmute()
            else:
                self.mute()
            return

        # Phase 10.2.33: Verify turn generation before mutating transcript, emitting event, or triggering thinking
        if expected_turn_gen is not None and expected_turn_gen != self._turn_generation:
            logger.debug(
                f"[VoicePipeline] Transcript and thinking suppressed: stale turn gen "
                f"(expected={expected_turn_gen}, current={self._turn_generation})."
            )
            return

        self._ctx.transcript = text
        transcript_ts = getattr(result, "timestamp", None) or time.monotonic()
        logger.info(f"Transcript: '{text}'  [{result.engine}, {result.duration:.2f}s]")
        await self._bus.emit("pipeline.transcript", text=text, engine=result.engine)
        await self._do_thinking(text, transcript_ts=transcript_ts)

    # ── Thinking (agent handoff) ──────────────────────────────────────────

    async def _do_thinking(self, transcript: str, transcript_ts: Optional[float] = None) -> None:
        import re
        alnum = re.sub(r"[^a-zA-Z0-9]", "", transcript)
        norm = re.sub(r"[^\w\s]", "", transcript).strip().lower()
        _HALLUCINATIONS = {"thank you", "you", "bye", "thanks for watching"}
        if len(alnum) < 2 or norm in _HALLUCINATIONS:
            logger.info(f"[stt] dropped transcript: {transcript!r}")
            self._enter_follow_up_or_idle()
            return

        self._ctx.transition(PipelineState.THINKING)
        await self._emit_state()

        if self._response_handler is None:
            response = f"Understood. You said: {transcript}. No agent is connected yet."
            await self._do_speak(response)
            return

        # Check if connected agent supports streaming handle_stream
        agent = getattr(self._response_handler, "__self__", None)
        if agent is not None and hasattr(agent, "handle_stream"):
            try:
                await self._do_streaming_thinking(agent, transcript, transcript_ts=transcript_ts)
                return
            except Exception as exc:
                logger.error(f"Streaming thinking error, falling back to unary: {exc}", exc_info=True)

        try:
            response = await self._response_handler(transcript)
        except Exception as exc:
            logger.error(f"Agent handler error: {exc}", exc_info=True)
            await self._recover(str(exc))
            return

        if response and response.strip():
            logger.info(f"[reply] {response.strip()[:200]}")
            await self._do_speak(response)
        else:
            self._enter_follow_up_or_idle()

    async def _do_streaming_thinking(
        self, agent: Any, transcript: str, transcript_ts: Optional[float] = None
    ) -> None:
        """Full-duplex pipelined execution connecting CognitiveStreamSession -> SynthesisWorkerPool -> InterruptiblePlayback."""
        from jarvis.voice.synthesis_pool import SynthesisWorkerPool
        from jarvis.agent.cognitive_stream import StreamEventType

        # Phase 10.2.32: Snapshot turn generation so the post-playback block can
        # detect if a barge-in has superseded this streaming session.
        _stream_turn_gen = self._turn_generation

        self._playback.clear_interrupt()
        session = await agent.handle_stream(transcript, transcript_ts=transcript_ts)
        self._active_cognitive_stream = session

        # Adaptive vocal delivery parameters
        synth_rate = None
        synth_pitch = None
        synth_volume = None
        try:
            from jarvis.runtime.launcher import get_service
            proactivity = get_service("proactivity")
            if proactivity:
                if getattr(proactivity, "is_whisper_mode", False) or getattr(proactivity, "is_quiet_mode", False):
                    synth_rate = "-10%"
                    synth_pitch = "-10Hz"
                    synth_volume = "-40%"
        except Exception:
            pass

        pool = SynthesisWorkerPool(
            tts_engine=self._tts,
            rate=synth_rate,
            pitch=synth_pitch,
            volume=synth_volume,
        )
        self._active_synth_pool = pool

        async def _feed_sentences_to_pool():
            n_sentences = 0
            try:
                async for event in session:
                    if pool.is_cancelled:
                        break
                    if event.event_type in (
                        StreamEventType.ACKNOWLEDGMENT,
                        StreamEventType.SENTENCE,
                        StreamEventType.MILESTONE,
                    ):
                        if event.text and event.text.strip():
                            s = event.text.strip()
                            logger.info(f"[reply] {s[:200]}")
                            n_sentences += 1
                            await pool.submit_sentence(s)
            finally:
                logger.info(f"[reply] stream ended, sentences={n_sentences}")
                await pool.finish_input()

        feeder_task = asyncio.create_task(_feed_sentences_to_pool(), name=f"TTS-Feeder-{session.session_id}")
        self._active_feeder_task = feeder_task

        def _on_first_audio_frame(pcm_ts: float):
            # Transition to SPEAKING state when audio actually reaches the output device
            if self._ctx.state != PipelineState.SPEAKING:
                self._ctx.transition(PipelineState.SPEAKING)
                if self._loop and self._loop.is_running():
                    self._loop.create_task(self._emit_state())
            if hasattr(session, "record_first_audio_frame"):
                try:
                    session.record_first_audio_frame(pcm_ts)
                except Exception:
                    pass

        completed_normally = False
        try:
            if self._tts:
                self._tts._is_speaking = True
            # Single open PortAudio stream across contiguous sentence chunks
            completed_normally = await self._playback.play_stream_chunks(
                pool.stream_audio_chunks(),
                on_first_frame=_on_first_audio_frame,
            )
        except Exception as exc:
            logger.error(f"[VoicePipeline] Streaming playback error: {exc}", exc_info=True)
        finally:
            if self._tts:
                self._tts._is_speaking = False
            self._active_synth_pool = None
            self._active_cognitive_stream = None
            self._active_feeder_task = None
            pool.cancel()
            feeder_task.cancel()
            try:
                await feeder_task
            except asyncio.CancelledError:
                pass
            await pool.stop()

        if completed_normally:
            self._enter_follow_up_or_idle(expected_turn_gen=_stream_turn_gen)
        else:
            if self._ctx.state in (PipelineState.SPEAKING, PipelineState.THINKING):
                self._enter_follow_up_or_idle(expected_turn_gen=_stream_turn_gen)

    # ── TTS playback & Adaptive Vocal Delivery ────────────────────────────

    async def _do_speak(
        self,
        text: str,
        *,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
    ) -> None:
        if is_workstation_locked():
            logger.info(f"[VoicePipeline] Spoken output suppressed: Workstation locked.")
            self._ctx.transition(PipelineState.IDLE)
            await self._emit_state()
            return

        if self._is_muted:
            logger.debug(f"TTS muted — skipping: '{text[:60]}'")
            self._enter_follow_up_or_idle()
            return

        self._playback.clear_interrupt()

        self._ctx.transition(PipelineState.SPEAKING)
        await self._emit_state()
        await self._bus.emit("pipeline.tts_start", text=text)

        # Phase 10.2.32: Snapshot turn generation at entry so the finally-block
        # can detect if a barge-in has superseded this playback task.
        _speak_turn_gen = self._turn_generation
        if self._tts is None:
            await self._init_engines()
        if self._tts is not None:
            self._tts._is_speaking = True
        t0 = time.monotonic()
        completed_normally = False

        try:
            # Capability-aware adaptive vocal delivery
            # If rate/pitch/volume not explicitly given, check delivery context
            synth_rate = rate
            synth_pitch = pitch
            synth_volume = volume

            try:
                from jarvis.runtime.launcher import get_service
                proactivity = get_service("proactivity")
                if proactivity:
                    # In whisper mode or studying mode, modulate pitch/rate/volume
                    if getattr(proactivity, "is_whisper_mode", False) or getattr(proactivity, "is_quiet_mode", False):
                        synth_rate = synth_rate or "-10%"
                        synth_pitch = synth_pitch or "-10Hz"
                        synth_volume = synth_volume or "-40%"
            except Exception:
                pass

            if self._tts is not None:
                audio_bytes = await self._tts.synthesize(
                    text, rate=synth_rate, pitch=synth_pitch, volume=synth_volume
                )
                self._speech_started_ts = time.monotonic()
                completed_normally = await self._playback.play_audio_bytes(audio_bytes)

        except Exception as exc:
            logger.error(f"TTS error: {exc}", exc_info=True)
            await self._recover(str(exc))
            return
        finally:
            if self._tts is not None:
                self._tts._is_speaking = False
            self._recent_playback_energy = 0.0
            self._speech_started_ts = 0.0

        await self._bus.emit("pipeline.tts_end", duration_s=time.monotonic() - t0, interrupted=not completed_normally)

        # Phase 10.2.32: Transition logic guarded by turn generation.
        # The generation was captured at entry to _do_speak (see caller site).
        if completed_normally:
            self._enter_follow_up_or_idle(expected_turn_gen=_speak_turn_gen)
        else:
            # Interrupted / barged-in: if state wasn't updated by caller, safely revert to follow up or idle
            if self._ctx.state == PipelineState.SPEAKING:
                self._enter_follow_up_or_idle(expected_turn_gen=_speak_turn_gen)

    def _resolve_vocal_modulation(self) -> dict:
        """Helper to resolve active vocal pitch/rate/volume modulation based on context."""
        mod = {"rate": None, "pitch": None, "volume": None}
        try:
            from jarvis.runtime.launcher import get_service
            proactivity = get_service("proactivity")
            if proactivity:
                if getattr(proactivity, "is_whisper_mode", False):
                    mod["rate"] = "-15%"
                    mod["pitch"] = "-10Hz"
                    mod["volume"] = "-35%"
                elif getattr(proactivity, "is_quiet_mode", False):
                    mod["rate"] = "-5%"
                    mod["volume"] = "-25%"
        except Exception:
            pass
        return mod

    def _enter_follow_up_or_idle(self, *, expected_turn_gen: Optional[int] = None) -> None:
        """Transitions into FOLLOW_UP dwell window or IDLE.

        Phase 10.2.32: When called from a playback finally-block, the caller
        passes the *turn generation captured at the start of that playback*.
        If that snapshot no longer matches ``self._turn_generation`` a barge-in
        has superseded the playback task and we must NOT clobber the active
        LISTENING / TRANSCRIBING state.
        """
        # Stale turn: a newer barge-in has already taken over — do nothing.
        if expected_turn_gen is not None and expected_turn_gen != self._turn_generation:
            logger.debug(
                f"[VoicePipeline] _enter_follow_up_or_idle: stale turn gen "
                f"(expected={expected_turn_gen}, current={self._turn_generation}) — skipped."
            )
            return

        if self._is_sleeping:
            self._ctx.transition(PipelineState.SLEEPING)
            if self._loop:
                self._loop.create_task(self._emit_state())
            return

        # If a barge-in already changed state to LISTENING or TRANSCRIBING, do not clobber
        if self._ctx.state in (PipelineState.LISTENING, PipelineState.TRANSCRIBING):
            logger.debug(f"[VoicePipeline] Skipping follow_up transition; state is already {self._ctx.state.value}")
            return

        if self._dwell_s > 0.05:
            self._ctx.transition(PipelineState.FOLLOW_UP)
            if self._loop:
                self._loop.create_task(self._emit_state())
            self._start_dwell_timer()
        else:
            self._ctx.transition(PipelineState.IDLE)
            if self._loop:
                self._loop.create_task(self._emit_state())

    # ── Conversational Dwell Timer ────────────────────────────────────────

    def _start_dwell_timer(self) -> None:
        self._cancel_dwell_timer()
        # Phase 10.2.32: Increment generation so any previously-scheduled worker
        # that hasn't fired yet knows it is now stale.
        self._dwell_generation += 1
        my_gen = self._dwell_generation

        async def _dwell_worker(gen: int):
            try:
                await self._bus.emit("pipeline.follow_up_start", dwell_s=self._dwell_s)
                await asyncio.sleep(self._dwell_s)
                # Guard 1: another dwell period has started (or been cancelled)
                if self._dwell_generation != gen:
                    logger.debug(
                        f"[VoicePipeline] Dwell worker gen={gen} stale "
                        f"(current={self._dwell_generation}) — aborting."
                    )
                    return
                # Guard 2: state must still be FOLLOW_UP
                if self._ctx.state == PipelineState.FOLLOW_UP:
                    logger.info("[VoicePipeline] Conversational follow-up dwell expired -> IDLE")
                    self._ctx.transition(PipelineState.IDLE)
                    await self._emit_state()
                    await self._bus.emit("pipeline.follow_up_end", reason="timeout")
            except asyncio.CancelledError:
                pass

        self._dwell_task = asyncio.create_task(_dwell_worker(my_gen), name=f"dwell_timer_g{my_gen}")

    def _cancel_dwell_timer(self) -> None:
        # Phase 10.2.32: Increment generation first so any running worker
        # immediately sees it is stale, even before the asyncio cancel propagates.
        self._dwell_generation += 1
        if self._dwell_task and not self._dwell_task.done():
            self._dwell_task.cancel()
            self._dwell_task = None

    # ── Audio Callback & Spectrum HUD Emission ────────────────────────────

    def _on_playback_audio_chunk(self, chunk: np.ndarray, sr: int) -> None:
        """Callback from InterruptiblePlayback for outgoing TTS audio."""
        self._emit_spectrum(chunk, source="tts")

    def _emit_spectrum(self, audio_data: bytes | np.ndarray, source: str) -> None:
        """Analyzes spectrum and throttles WebSocket emissions to <= 30 FPS."""
        now = time.monotonic()
        if now - self._last_spectrum_emit_ts < self.SPECTRUM_MIN_INTERVAL_S:
            return
        self._last_spectrum_emit_ts = now

        try:
            rms, bands = self._spectrum_analyzer.analyze(audio_data)
            if source == "tts":
                self._recent_playback_energy = rms

            # Emit via EventBus for WebSocket Hub distribution
            if self._bus:
                self._bus.emit_sync(
                    "pipeline.audio_spectrum",
                    source  = source,
                    rms     = rms,
                    bands   = bands,
                    energy  = rms,
                )
                self._bus.emit_sync(
                    "pipeline.audio_energy",
                    source = source,
                    energy = rms,
                )
        except Exception as exc:
            logger.debug(f"[VoicePipeline] Spectrum emit error: {exc}")

    async def _play_sound_file(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            import soundfile as sf  # type: ignore
            loop = asyncio.get_running_loop()
            data, sr = await loop.run_in_executor(None, sf.read, str(path))
            await self._playback.play_audio_bytes(path.read_bytes())
        except Exception as exc:
            logger.debug(f"Sound play failed: {exc}")

    # ── Mobile audio (Android app) ────────────────────────────────────────

    async def process_mobile_audio(self, audio_bytes: bytes) -> None:
        """Handle raw audio chunks sent from the Android app via WebSocket."""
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
            self._enter_follow_up_or_idle()

    # ── Error recovery ────────────────────────────────────────────────────

    async def _recover(self, error: str = "") -> None:
        self._ctx.last_error = error
        self._ctx.transition(PipelineState.ERROR)
        await self._emit_state()
        if error and self._bus:
            try:
                await self._bus.emit("system.alert", message=f"Voice pipeline error: {error}", level="warning")
            except Exception:
                pass
        if self._cfg.sounds_enabled:
            await self._play_sound_file(self._cfg.error_sound)
        await asyncio.sleep(0.5)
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

    @property
    def last_barge_in_latency_ms(self) -> float:
        return self._last_barge_in_latency_ms

    def status_dict(self) -> dict:
        return {
            "state":                   self._ctx.state.value,
            "keyword":                 self._ctx.wake_keyword,
            "transcript":              self._ctx.transcript,
            "sleeping":                self._is_sleeping,
            "muted":                   self._is_muted,
            "uptime_s":                time.monotonic() - self._ctx.entered_at,
            "last_barge_in_latency_ms": self._last_barge_in_latency_ms,
            "dwell_s":                 self._dwell_s,
        }
