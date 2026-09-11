"""
jarvis/voice/tts.py  (enhanced)
────────────────────────────────
Text-to-Speech engines — triple-fallback chain.

  ElevenLabsTTS  — Premium cloud. Best quality, ~200 ms first-chunk latency.
  EdgeTTS        — Free Microsoft cloud. No API key. British male "Ryan".
  PiperTTS       — Fully offline. piper.exe + ONNX voice model.
                   Zero network dependency. Activated automatically when
                   both cloud engines fail OR when JARVIS_TTS_ENGINE=piper.

All engines share a common mute / interrupt / is_speaking interface from
the TTSEngine base class, sourced from old tts_engine.py.

New additions vs previous build
────────────────────────────────
  • PiperTTS class             (from old tts_engine.py)
  • mute / unmute / toggle_mute on all engines
  • is_muted / is_speaking properties
  • adapt_length() — trim spoken response for yes/no questions
  • HybridTTS now chains: ElevenLabs → Edge → Piper
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import threading
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import AsyncIterator, Optional

logger = logging.getLogger(__name__)

# ── Piper paths (offline TTS) ─────────────────────────────────────────────────
_BASE_DIR    = Path(__file__).resolve().parent.parent.parent
PIPER_EXE    = _BASE_DIR / "data" / "tts_cache" / "piper.exe"
PIPER_MODEL  = _BASE_DIR / "data" / "tts_cache" / "en_GB-alan-medium.onnx"


# ── Abstract base ──────────────────────────────────────────────────────────────

class TTSEngine(ABC):
    """
    Abstract TTS engine.

    Concrete engines implement synthesize(); the mute/interrupt/state interface
    is provided here so the pipeline and monitors can control any engine uniformly.
    """

    def __init__(self) -> None:
        self._is_muted:    bool  = False
        self._is_speaking: bool  = False
        self._interrupt_flag     = False
        self._interrupt_lock     = threading.Lock()

    # ── Abstract ──────────────────────────────────────────────────────────

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        *,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        """Convert text to speech. Returns MP3 or WAV audio bytes."""
        ...

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        """Stream audio chunks. Default: buffer then yield all at once."""
        audio = await self.synthesize(text)
        yield audio

    # ── Mute controls ─────────────────────────────────────────────────────

    def mute(self) -> None:
        self._is_muted = True
        logger.info(f"TTS [{type(self).__name__}] muted.")

    def unmute(self) -> None:
        self._is_muted = False
        logger.info(f"TTS [{type(self).__name__}] unmuted.")

    def toggle_mute(self) -> bool:
        self._is_muted = not self._is_muted
        return self._is_muted

    @property
    def is_muted(self) -> bool:
        return self._is_muted

    @property
    def is_speaking(self) -> bool:
        return self._is_speaking

    # ── Interrupt ─────────────────────────────────────────────────────────

    def _set_interrupt(self, value: bool) -> None:
        with self._interrupt_lock:
            self._interrupt_flag = value

    def _get_interrupt(self) -> bool:
        with self._interrupt_lock:
            return self._interrupt_flag

    async def interrupt(self) -> None:
        """Signal the engine to stop mid-speech. Subclasses may override."""
        self._set_interrupt(True)
        await asyncio.sleep(0.05)

    # ── Helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def adapt_length(text: str, command: str) -> str:
        """
        Trim a long LLM response to a single sentence when the question
        expects a yes/no or brief answer (from old tts_engine.py).
        """
        short_starters = (
            "is ", "are ", "do ", "does ", "can ", "will ",
            "should ", "has ", "have ", "was ", "were ", "did ",
        )
        cmd_lower = command.lower().strip()
        if any(cmd_lower.startswith(t) for t in short_starters):
            sentences = text.split(". ")
            if len(sentences) > 1:
                return sentences[0] + "."
        return text


# ── Edge TTS ──────────────────────────────────────────────────────────────────

class EdgeTTS(TTSEngine):
    """
    Microsoft Edge TTS — free, no API key.
    Best JARVIS voice: en-GB-RyanNeural (deep, clear British male).
    """

    def __init__(
        self,
        voice: str = "en-GB-RyanNeural",
        rate:  str = "+5%",
        pitch: str = "-5Hz",
    ) -> None:
        super().__init__()
        self._voice = voice
        self._rate  = rate
        self._pitch = pitch
        logger.info(f"EdgeTTS initialised | voice={voice}")

    async def synthesize(
        self,
        text: str,
        *,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        import edge_tts  # type: ignore
        buf = io.BytesIO()
        actual_rate = rate or self._rate
        actual_pitch = pitch or self._pitch
        actual_volume = volume or "+0%"
        communicate = edge_tts.Communicate(
            text=text, voice=self._voice, rate=actual_rate, pitch=actual_pitch, volume=actual_volume
        )
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                buf.write(chunk["data"])
        audio = buf.getvalue()
        if not audio:
            raise RuntimeError("Edge TTS returned empty audio")
        return audio

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        import edge_tts  # type: ignore
        communicate = edge_tts.Communicate(
            text=text, voice=self._voice, rate=self._rate, pitch=self._pitch
        )
        async for chunk in communicate.stream():
            if chunk["type"] == "audio" and chunk["data"]:
                yield chunk["data"]

    @staticmethod
    async def list_voices() -> list:
        import edge_tts  # type: ignore
        voices = await edge_tts.list_voices()
        return [v for v in voices if v["Locale"].startswith("en")]


# ── ElevenLabs ─────────────────────────────────────────────────────────────────

class ElevenLabsTTS(TTSEngine):
    """
    ElevenLabs eleven_turbo_v2_5 — highest quality, ~200 ms first-chunk latency.
    Free tier: 10,000 chars/month.
    Best voice for JARVIS: Adam (pNInz6obpgDQGcFmaJgB) — deep, calm, authoritative.
    """

    MODEL  = "eleven_turbo_v2_5"
    FORMAT = "mp3_44100_128"

    def __init__(self, api_key: str, voice_id: str) -> None:
        super().__init__()
        from elevenlabs.client import ElevenLabs  # type: ignore
        self._client   = ElevenLabs(api_key=api_key)
        self._voice_id = voice_id
        logger.info(f"ElevenLabsTTS initialised | voice={voice_id[:8]}…")

    async def synthesize(
        self,
        text: str,
        *,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_synthesize, text)

    def _sync_synthesize(self, text: str) -> bytes:
        generator = self._client.text_to_speech.convert(
            voice_id=self._voice_id, text=text,
            model_id=self.MODEL, output_format=self.FORMAT,
        )
        return b"".join(generator)

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        loop  = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()

        def _producer() -> None:
            try:
                for chunk in self._client.text_to_speech.convert(
                    voice_id=self._voice_id, text=text,
                    model_id=self.MODEL, output_format=self.FORMAT, stream=True,
                ):
                    if chunk:
                        loop.call_soon_threadsafe(queue.put_nowait, chunk)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        loop.run_in_executor(None, _producer)
        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            yield chunk


# ── PiperTTS — fully offline ───────────────────────────────────────────────────

class PiperTTS(TTSEngine):
    """
    Piper TTS — zero network dependency, runs entirely on-device.

    Requirements:
        1. Download piper.exe from https://github.com/rhasspy/piper/releases
        2. Download en_GB-alan-medium.onnx from the same releases page
        3. Place both in <project_root>/data/tts_cache/
    """

    def __init__(
        self,
        piper_exe:   Path = PIPER_EXE,
        model_path:  Path = PIPER_MODEL,
        speaker_id:  int  = 0,
    ) -> None:
        super().__init__()
        self._exe        = piper_exe
        self._model      = model_path
        self._speaker_id = speaker_id

        if self.is_available:
            logger.info(f"PiperTTS initialised | model={model_path.name}")
        else:
            logger.info("PiperTTS not available (exe or model missing) — will fallback.")

    @property
    def is_available(self) -> bool:
        return self._exe.exists() and self._model.exists()

    async def synthesize(
        self,
        text: str,
        *,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        if not self.is_available:
            raise RuntimeError(
                f"Piper TTS not installed. Place piper.exe and model in "
                f"{self._exe.parent}"
            )
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._sync_synthesize, text)

    def _sync_synthesize(self, text: str) -> bytes:
        import subprocess

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_wav = f.name

        try:
            cmd = [
                str(self._exe),
                "--model",  str(self._model),
                "--output_file", tmp_wav,
                "--speaker", str(self._speaker_id),
            ]
            result = subprocess.run(
                cmd,
                input=text.encode("utf-8"),
                capture_output=True,
                timeout=30,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"Piper process failed (code {result.returncode}): "
                    f"{result.stderr.decode()}"
                )

            wav_path = Path(tmp_wav)
            if wav_path.exists() and wav_path.stat().st_size > 0:
                return wav_path.read_bytes()
            raise RuntimeError("Piper produced no audio output")

        finally:
            try:
                Path(tmp_wav).unlink(missing_ok=True)
            except Exception:
                pass


# ── Hybrid — ElevenLabs → Edge → Piper ────────────────────────────────────────

class HybridTTS(TTSEngine):
    """
    Triple-fallback chain:
      1. ElevenLabs (premium, cloud)
      2. Edge TTS   (free, cloud)
      3. Piper TTS  (free, offline — always available when installed)

    Transparent failover — callers never need to know which engine answered.
    """

    def __init__(
        self,
        primary:    ElevenLabsTTS,
        secondary:  EdgeTTS,
        tertiary:   Optional[PiperTTS] = None,
    ) -> None:
        super().__init__()
        self._primary   = primary
        self._secondary = secondary
        self._tertiary  = tertiary

    async def synthesize(
        self,
        text: str,
        *,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        for engine in self._engines():
            try:
                return await engine.synthesize(text, rate=rate, pitch=pitch, volume=volume, **kwargs)
            except Exception as exc:
                logger.warning(
                    f"{type(engine).__name__} failed ({exc}) — "
                    f"trying next fallback…"
                )
        raise RuntimeError("All TTS engines failed — no audio produced.")

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        for engine in self._engines():
            try:
                async for chunk in engine.synthesize_stream(text):
                    yield chunk
                return
            except Exception as exc:
                logger.warning(f"{type(engine).__name__} stream failed ({exc})")
        # Final fallback: buffer + yield
        audio = await self.synthesize(text)
        yield audio

    def _engines(self) -> list:
        chain = [self._primary, self._secondary]
        if self._tertiary and self._tertiary.is_available:
            chain.append(self._tertiary)
        return chain

    # Propagate mute to all engines
    def mute(self) -> None:
        super().mute()
        for e in [self._primary, self._secondary, self._tertiary]:
            if e:
                e._is_muted = True

    def unmute(self) -> None:
        super().unmute()
        for e in [self._primary, self._secondary, self._tertiary]:
            if e:
                e._is_muted = False


# ── Factory ───────────────────────────────────────────────────────────────────

def build_tts_engine(cfg) -> TTSEngine:
    """
    Build the TTS engine from VoiceConfig.
    Engine options (JARVIS_TTS_ENGINE):
      edge       — Microsoft Edge TTS only (free, default)
      elevenlabs — ElevenLabs only (requires API key)
      piper      — Piper TTS only (offline, requires local install)
      hybrid     — ElevenLabs → Edge → Piper (recommended for production)
    """
    edge  = EdgeTTS(voice=cfg.edge_voice, rate=cfg.tts_rate, pitch=cfg.tts_pitch)
    piper = PiperTTS()  # gracefully handles missing exe/model

    if cfg.tts_engine == "edge":
        return edge

    if cfg.tts_engine == "piper":
        if not piper.is_available:
            logger.warning("Piper not installed — falling back to Edge TTS")
            return edge
        return piper

    if cfg.tts_engine == "elevenlabs":
        if not cfg.elevenlabs_api_key:
            logger.warning("JARVIS_ELEVENLABS_API_KEY not set — using Edge TTS")
            return edge
        return ElevenLabsTTS(
            api_key=cfg.elevenlabs_api_key, voice_id=cfg.elevenlabs_voice_id
        )

    if cfg.tts_engine == "hybrid":
        if not cfg.elevenlabs_api_key:
            logger.warning("hybrid TTS requires JARVIS_ELEVENLABS_API_KEY — using Edge+Piper")
            # Edge → Piper two-engine chain
            class _EdgePiperHybrid(HybridTTS):
                def _engines(self):
                    chain = [self._secondary]
                    if self._tertiary and self._tertiary.is_available:
                        chain.append(self._tertiary)
                    return chain
            return _EdgePiperHybrid(
                primary=ElevenLabsTTS.__new__(ElevenLabsTTS),
                secondary=edge,
                tertiary=piper,
            )
        return HybridTTS(
            primary   = ElevenLabsTTS(
                api_key=cfg.elevenlabs_api_key, voice_id=cfg.elevenlabs_voice_id
            ),
            secondary = edge,
            tertiary  = piper,
        )

    logger.warning(f"Unknown tts_engine='{cfg.tts_engine}' — defaulting to Edge TTS")
    return edge
