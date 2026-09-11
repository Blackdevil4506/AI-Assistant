"""
jarvis.voice
────────────
Conversational voice intelligence, full-duplex pipeline, audio playback, and acoustic spectrum analysis.
"""
from jarvis.voice.pipeline import VoicePipeline, PipelineState, PipelineContext
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.spectrum_analyzer import SpectrumAnalyzer
from jarvis.voice.wake_word import build_wake_engine, WakeResult
from jarvis.voice.vad import load_vad
from jarvis.voice.stt import build_stt_engine
from jarvis.voice.tts import build_tts_engine

__all__ = [
    "VoicePipeline",
    "PipelineState",
    "PipelineContext",
    "InterruptiblePlayback",
    "SpectrumAnalyzer",
    "build_wake_engine",
    "WakeResult",
    "load_vad",
    "build_stt_engine",
    "build_tts_engine",
]
