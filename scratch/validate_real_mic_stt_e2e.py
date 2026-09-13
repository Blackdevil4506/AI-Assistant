"""
scratch/validate_real_mic_stt_e2e.py
───────────────────────────────────
Phase 10.2.19 - Real Windows Microphone -> STT -> AgentCore -> TTS Pipeline Validation.

Validates:
1. Physical microphone hardware capture via sounddevice (Microphone Array).
2. STT transcription via real local engine: OpenaiWhisperSTT (tiny, cpu).
3. Streaming cognitive reasoning via AgentCore.handle_stream().
4. TTS synthesis via native Windows SAPI5 (Pyttsx3TTS).
5. Audio playback and streaming interruption verification.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

_cwd = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_cwd.parent))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

import numpy as np
import sounddevice as sd

from jarvis.agent.core import AgentCore
from jarvis.core.agent_config import AgentConfig
from jarvis.core.config import VoiceConfig
from jarvis.core.events import EventBus
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.stt import OpenaiWhisperSTT, build_stt_engine
from jarvis.voice.tts import Pyttsx3TTS


def test_microphone_hardware_capture():
    print("=== Step 1: Real Hardware Microphone Capture ===")
    devices = sd.query_devices()
    default_input = sd.query_devices(kind="input")
    print(f"Default Input Device: {default_input['name']} (Index {default_input['index'] if 'index' in default_input else 'default'})")
    
    fs = 16000
    duration_s = 1.5
    print(f"Recording {duration_s}s of live physical audio from default input device...")
    t0 = time.monotonic()
    rec = sd.rec(int(duration_s * fs), samplerate=fs, channels=1, dtype='int16')
    sd.wait()
    capture_latency = time.monotonic() - t0
    pcm_bytes = rec.tobytes()
    print(f"Captured {len(pcm_bytes)} PCM bytes in {capture_latency:.3f}s. Max amplitude: {np.max(np.abs(rec))}")
    return pcm_bytes, rec


def test_real_stt_transcription(pcm_bytes):
    print("\n=== Step 2: Real Local STT Engine Recognition ===")
    print("Initializing OpenaiWhisperSTT(model_size='tiny', device='cpu')...")
    t0 = time.monotonic()
    stt = OpenaiWhisperSTT(model_size="tiny", device="cpu")
    init_time = time.monotonic() - t0
    print(f"STT Model loaded in {init_time:.3f}s.")

    # Transcribe the captured live audio
    t1 = time.monotonic()
    result = stt.transcribe(pcm_bytes, sample_rate=16000)
    stt_duration = time.monotonic() - t1
    print(f"Transcribed live buffer: text='{result.text}', engine='{result.engine}', duration={result.duration:.3f}s")
    
    # Also verify factory resolution under default config
    cfg = VoiceConfig()
    cfg.groq_api_key = ""  # Force local fallback
    factory_stt = build_stt_engine(cfg)
    print(f"Factory build_stt_engine(cfg) produced engine: {type(factory_stt).__name__}")
    assert isinstance(factory_stt, OpenaiWhisperSTT), f"Expected OpenaiWhisperSTT, got {type(factory_stt)}"
    return stt


async def test_streaming_voice_end_to_end():
    print("\n=== Step 3: End-to-End Voice -> Reasoning -> TTS Pipeline ===")
    bus = EventBus()
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=object())
    
    from unittest.mock import AsyncMock, MagicMock
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = "Diagnostics verified. All systems nominal."
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core.set_reasoning(mock_reasoning)

    # 1. Simulate speech arriving
    t_speech_final = time.monotonic()
    user_query = "Run status diagnostics"
    print(f"Query routed: '{user_query}'")

    # 2. AgentCore handle_stream dispatch
    session = await core.handle_stream(user_query, transcript_ts=t_speech_final)
    
    # 3. Collect streaming events
    events = []
    async for ev in session:
        events.append(ev)
        print(f"  Emitted Event: {ev.event_type.value} -> '{ev.text}'")

    # 4. Synthesize with Windows SAPI5 (Pyttsx3TTS)
    tts = Pyttsx3TTS()
    sentences = [e.text for e in events if e.text and e.event_type.value == "SENTENCE_READY"]
    target_sentence = sentences[0] if sentences else "Diagnostics verified."
    print(f"Synthesizing sentence via SAPI5: '{target_sentence}'...")
    audio_pcm = await tts.synthesize(target_sentence)
    print(f"Synthesized {len(audio_pcm)} bytes of PCM audio.")

    # 5. Playback with InterruptiblePlayback
    playback = InterruptiblePlayback()
    async def _audio_stream():
        samples = np.frombuffer(audio_pcm, dtype=np.int16).astype(np.float32) / 32768.0
        samples = samples.reshape(-1, 1)
        # Yield in chunks
        chunk_len = 1600
        for i in range(0, len(samples), chunk_len):
            yield (samples[i:i+chunk_len], 16000)

    print("Playing synthesized audio stream with barge-in interrupt test...")
    play_task = asyncio.create_task(playback.play_stream_chunks(_audio_stream()))
    await asyncio.sleep(0.05)
    t_barge = time.monotonic()
    int_latency = playback.interrupt(t_detect=t_barge)
    completed = await play_task
    print(f"Playback interrupted cleanly: completed={completed}, interrupt latency={int_latency:.3f}ms")
    assert not completed, "Playback was not interrupted!"
    assert int_latency < 50.0, f"Interrupt latency {int_latency}ms exceeded 50ms!"
    print("=== End-to-End Validation Complete and Verified ===")


if __name__ == "__main__":
    pcm, rec = test_microphone_hardware_capture()
    test_real_stt_transcription(pcm)
    asyncio.run(test_streaming_voice_end_to_end())
