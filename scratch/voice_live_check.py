"""Interactive live voice verification script for human-in-the-loop testing."""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
import sys
import time
import traceback
from dotenv import load_dotenv

load_dotenv(".env")
_spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
_mod = importlib.util.module_from_spec(_spec)
sys.modules["jarvis"] = _mod
_spec.loader.exec_module(_mod)

import numpy as np
import sounddevice as sd
import soundfile as sf


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", type=int, default=None, help="Input device index")
    args = parser.parse_args()
    summary: list[tuple[str, str, str]] = []

    # 1. Devices
    try:
        hostapis = sd.query_hostapis()
        for i, d in enumerate(sd.query_devices()):
            ha = hostapis[d["hostapi"]]["name"]
            print(f"{i:2d}: {d['name']} | {ha} | in={d['max_input_channels']} out={d['max_output_channels']}")
        print("default in/out:", sd.default.device)
        summary.append(("devices", "OK", f"default={sd.default.device}"))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("devices", "FAIL", str(exc)))

    # 2. Record 6s
    audio = None
    try:
        for n in (3, 2, 1):
            print(f"{n}...", flush=True)
            time.sleep(1)
        print("SPEAK NOW: say 'Hey Jarvis, what time is it'", flush=True)
        chunks = []
        for sec in range(6):
            rec = sd.rec(16000, samplerate=16000, channels=1, dtype="int16", device=args.device)
            sd.wait()
            arr = rec.flatten().astype(np.float32) / 32768.0
            peak = float(np.max(np.abs(arr)))
            rms = float(np.sqrt(np.mean(arr ** 2)))
            bar = "#" * int(min(30, peak * 30))
            print(f"  sec {sec+1}: peak={peak:.4f} rms={rms:.4f} |{bar:<30}|")
            chunks.append(rec.flatten())
        audio = np.concatenate(chunks)
        sf.write("scratch/live_check.wav", audio, 16000)
        summary.append(("mic", "OK", "6s saved to scratch/live_check.wav"))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("mic", "FAIL", str(exc)))

    # 3. Playback
    try:
        if audio is not None:
            print("You should hear yourself now", flush=True)
            sd.play(audio, 16000)
            sd.wait()
            summary.append(("playback", "OK", "played 6s"))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("playback", "FAIL", str(exc)))

    # 4. Wake word
    try:
        from openwakeword.model import Model
        oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
        max_s, max_t = 0.0, 0.0
        for i in range(0, len(audio), 1280):
            frame = audio[i:i + 1280]
            if len(frame) < 1280:
                frame = np.pad(frame, (0, 1280 - len(frame)))
            for v in oww.predict(frame).values():
                fv = float(v)
                if fv > 0.05:
                    print(f"  wake t={i/16000:.2f}s score={fv:.4f}")
                if fv > max_s:
                    max_s, max_t = fv, i / 16000.0
        print(f"wake max_score={max_s:.4f} at t={max_t:.2f}s")
        summary.append(("wake", "OK", f"max={max_s:.4f}@{max_t:.2f}s"))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("wake", "FAIL", str(exc)))

    # 5. VAD
    try:
        from jarvis.voice.vad import load_vad
        vad = load_vad()
        speech_frames, total_frames = 0, 0
        for i in range(0, len(audio), 512):
            frame = audio[i:i + 512]
            if len(frame) < 512:
                break
            total_frames += 1
            if vad.is_speech(frame.astype(np.float32) / 32768.0):
                speech_frames += 1
        ratio = speech_frames / max(1, total_frames)
        print(f"VAD speech ratio: {speech_frames}/{total_frames} ({ratio:.2%})")
        summary.append(("vad", "OK", f"{ratio:.2%}"))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("vad", "FAIL", str(exc)))

    # 6. STT
    try:
        from jarvis.core.config import get_config
        from jarvis.voice.stt import GroqSTT, FasterWhisperSTT
        cfg = get_config()
        f32 = audio.astype(np.float32) / 32768.0
        for name, fn in [
            ("GroqSTT", lambda: GroqSTT(api_key=cfg.groq_api_key, model=cfg.groq_stt_model)),
            ("FasterWhisperSTT", lambda: FasterWhisperSTT(model_size=cfg.local_whisper_model, device=cfg.local_whisper_device, compute_type=cfg.local_whisper_compute_type)),
        ]:
            t0 = time.monotonic()
            try:
                res = fn().transcribe(f32, sample_rate=16000)
                dt = time.monotonic() - t0
                print(f"{name}: {res.text!r} ({dt:.2f}s)")
                summary.append((name, "OK", f"{dt:.2f}s"))
            except Exception as exc:
                traceback.print_exc()
                summary.append((name, "FAIL", str(exc)))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("stt", "FAIL", str(exc)))

    # 7. TTS
    try:
        from jarvis.core.config import get_config
        from jarvis.voice.tts import build_tts_engine
        from jarvis.voice.audio_utils import decode_audio
        cfg = get_config()
        tts = build_tts_engine(cfg)
        raw = asyncio.run(tts.synthesize("Systems online, sir."))
        pcm, sr = decode_audio(raw)
        dur = len(pcm) / sr
        print(f"TTS engine={type(tts).__name__} bytes={len(raw)} duration={dur:.2f}s")
        sd.play(pcm, sr)
        sd.wait()
        ans = input("Did you hear it clearly? (y/n): ").strip()
        print("User heard:", ans)
        summary.append(("tts", "OK", f"bytes={len(raw)} dur={dur:.2f}s heard={ans}"))
    except Exception as exc:
        traceback.print_exc()
        summary.append(("tts", "FAIL", str(exc)))

    # 8. Summary
    print("\n=== SUMMARY ===")
    for stage, res, info in summary:
        print(f"{stage:18s} | {res:4s} | {info}")


if __name__ == "__main__":
    main()
