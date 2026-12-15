"""
jarvis/core/config.py
─────────────────────
Central configuration for the JARVIS voice module.
All fields are overridable via environment variables prefixed with JARVIS_.

Example .env:
    JARVIS_PORCUPINE_ACCESS_KEY=abc123
    JARVIS_GROQ_API_KEY=gsk_...
    JARVIS_TTS_ENGINE=hybrid
    JARVIS_ELEVENLABS_API_KEY=sk_...
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # repo root


class VoiceConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_prefix="JARVIS_",
        extra="ignore",
    )

    # ── Wake Word ──────────────────────────────────────────────────────────────
    wake_engine: str = Field(
        "porcupine",
        description="porcupine | openwakeword | hybrid"
    )
    wake_words: List[str] = Field(
        default=["jarvis"],
        description=(
            "Built-in Porcupine keywords (e.g. 'jarvis') need no extra files.\n"
            "Custom keywords ('hey jarvis', 'jarvis daddys home') require .ppn\n"
            "files generated at console.picovoice.ai — place them in\n"
            "models/wake_words/ and list their stems here."
        ),
    )
    normal_wake_phrases: List[str] = Field(
        default=["jarvis", "hey jarvis"],
        description="Normal wake words that activate conversational turns without fullscreen takeover."
    )
    full_presence_wake_phrases: List[str] = Field(
        default=["jarvis dads home", "jarvis dad's home", "jarvis i'm back", "jarvis im back", "dads home", "dad's home"],
        description="Arrival and full-presence invocation phrases that activate immersive fullscreen mode."
    )
    fullscreen_exit_phrases: List[str] = Field(
        default=["jarvis stand down", "stand down", "jarvis go back", "go back", "jarvis return to normal", "return to normal", "exit fullscreen"],
        description="Stand-down phrases that return JARVIS from fullscreen to normal persistent presence."
    )
    wake_custom_ppn_dir: Path = Field(
        BASE_DIR / "models" / "wake_words",
        description="Directory scanned for custom .ppn wake-word models",
    )
    porcupine_access_key: str = Field(
        "", description="Free API key from console.picovoice.ai"
    )
    wake_sensitivity: float = Field(0.7, ge=0.0, le=1.0)
    wake_cooldown_s: float = Field(
        2.0,
        description="Seconds to suppress re-triggering after a wake event",
    )

    # ── Desktop HUD Lifecycle & Visualizer ─────────────────────────────────────
    hud_enabled: bool = Field(True, description="Enable persistent Tauri Desktop HUD supervision")
    hud_headless: bool = Field(False, description="Run JARVIS in headless mode without launching graphical HUD")
    hud_fps: int = Field(30, ge=1, le=60, description="Target update rate for visual telemetry")

    # ── Audio Hardware ─────────────────────────────────────────────────────────
    sample_rate: int = Field(16_000, description="Must be 16 kHz for Porcupine & Whisper")
    channels: int = 1
    chunk_frames: int = Field(
        512,
        description="Frames per audio callback chunk (~32 ms @ 16 kHz). "
                    "Porcupine requires exactly 512.",
    )
    input_device_index: Optional[int] = Field(
        None, description="sounddevice device index; None = OS default"
    )
    input_device_name: str = Field(
        "auto", description="'auto' or comma-separated input device name hints (JARVIS_INPUT_DEVICE_NAME)"
    )
    input_host_api_order: List[str] = Field(
        default=["Windows DirectSound", "MME", "Windows WASAPI"],
        description="Host API preference order when matching input_device_name",
    )

    # ── VAD ───────────────────────────────────────────────────────────────────
    vad_threshold: float = Field(0.5, ge=0.0, le=1.0)
    silence_timeout_s: float = Field(
        1.5, description="Seconds of silence that closes an utterance"
    )
    max_record_s: float = Field(
        30.0, description="Hard cap on utterance length before forced cut-off"
    )
    pre_roll_ms: int = Field(
        200,
        description="Milliseconds of audio kept before the wake-word fires "
                    "(avoids clipping the first word of the command)",
    )

    # ── STT ───────────────────────────────────────────────────────────────────
    stt_engine: str = Field(
        "groq",
        description="groq | faster_whisper | hybrid  "
                    "(hybrid = Groq first, faster_whisper on network failure)",
    )
    groq_api_key: str = ""
    groq_stt_model: str = Field(
        "whisper-large-v3",
        description="Groq audio model; whisper-large-v3-turbo is faster but less accurate",
    )
    local_whisper_model: str = Field(
        "medium",
        description="faster-whisper model size: tiny | base | small | medium | large-v3",
    )
    local_whisper_device: str = Field("cuda", description="cuda | cpu")
    local_whisper_compute_type: str = Field(
        "float16", description="float16 (GPU) | int8 (CPU/low-VRAM)"
    )
    local_whisper_beam_size: int = Field(1, ge=1, description="Beam size for faster-whisper")
    stt_language: str = Field("en", description="STT language code (JARVIS_STT_LANGUAGE)")
    stt_prompt: str = Field(
        "Jarvis. Hey Jarvis. Chennai, Tamil Nadu, India.",
        description="STT vocabulary/context prompt (JARVIS_STT_PROMPT)",
    )

    # ── TTS ───────────────────────────────────────────────────────────────────
    tts_engine: str = Field(
        "edge",
        description="edge | elevenlabs | hybrid  "
                    "(hybrid = ElevenLabs first, Edge TTS on failure)",
    )
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = Field(
        "pNInz6obpgDQGcFmaJgB",
        description="Adam voice — deep, calm, authoritative. "
                    "Find others at elevenlabs.io/voice-library",
    )
    edge_voice: str = Field(
        "en-GB-RyanNeural",
        description="Microsoft Edge TTS voice. "
                    "Alternatives: en-US-GuyNeural, en-GB-SoniaNeural",
    )
    tts_rate: str = Field("+5%", description="Speaking rate offset for Edge TTS")
    tts_pitch: str = Field("-5Hz", description="Pitch offset for Edge TTS (lower = deeper)")
    tts_fx_amount: float = Field(0.0, ge=0.0, le=2.0, description="Optional metallic voice DSP amount (0=clean, 1=default)")

    # ── UX Sounds ─────────────────────────────────────────────────────────────
    sounds_enabled: bool = True
    proactive_speech_enabled: bool = Field(
        True,
        description="Allow proactive spoken alerts (JARVIS_PROACTIVE_SPEECH_ENABLED)",
    )
    wake_sound: Path = BASE_DIR / "assets" / "sounds" / "wake_ding.wav"
    error_sound: Path = BASE_DIR / "assets" / "sounds" / "error.wav"

    # ── Validators ────────────────────────────────────────────────────────────
    @field_validator("wake_words", mode="before")
    @classmethod
    def _parse_wake_words(cls, v):
        """Allow JARVIS_WAKE_WORDS='["jarvis","hey jarvis"]' in .env."""
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return [v.strip()]
        return v


# Singleton — import and reuse across modules
_config: Optional[VoiceConfig] = None


def get_config() -> VoiceConfig:
    global _config
    if _config is None:
        _config = VoiceConfig()
    return _config
