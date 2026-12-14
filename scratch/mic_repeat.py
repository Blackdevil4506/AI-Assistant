"""Interactive mic repeat trials for Task 24."""
from __future__ import annotations

import os
import sys
import statistics
import importlib.util
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(".env")
_spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
_mod = importlib.util.module_from_spec(_spec)
sys.modules["jarvis"] = _mod
_spec.loader.exec_module(_mod)

import numpy as np
import sounddevice as sd
import soundfile as sf
from scipy.signal import resample
from openwakeword.model import Model
from groq import Groq
from jarvis.core.config import get_config

cfg = get_config()
THRESHOLD = cfg.wake_sensitivity
print(f"Configured wake threshold: wake_sensitivity = {THRESHOLD}")

DEVICES = [
    (7, "DirectSound"),
    (14, "WASAPI"),
    (24, "WDM-KS"),
]

TAKES = [
    ("wake", "Say: Hey Jarvis, what time is it", 5),
    ("nowake", "Say: what time is it, Javis is a nice name", 3),
    ("silence", "Stay quiet, normal room noise", 2),
]

Path("scratch/takes").mkdir(parents=True, exist_ok=True)
oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
groq_client = Groq(api_key=cfg.groq_api_key) if cfg.groq_api_key else None


def score_wake(audio_i16: np.ndarray) -> tuple[float, float]:
    oww.reset()
    max_s, max_t = 0.0, 0.0
    for i in range(0, len(audio_i16), 1280):
        frame = audio_i16[i:i + 1280]
        if len(frame) < 1280:
            frame = np.pad(frame, (0, 1280 - len(frame)))
        for v in oww.predict(frame).values():
            fv = float(v)
            if fv > max_s:
                max_s, max_t = fv, i / 16000.0
    return max_s, max_t


summary_rows = []
transcripts = []

for dev_idx, dev_name in DEVICES:
    print(f"\n=== Device {dev_idx} ({dev_name}) ===")
    wake_scores = []
    wake_paths = []
    nowake_scores = []
    silence_scores = []
    dev_failed = False

    for label, prompt, count in TAKES:
        if dev_failed:
            break
        for n in range(1, count + 1):
            input(f"[{dev_name} | {label} {n}/{count}] Press Enter, then {prompt}...")
            try:
                info = sd.query_devices(dev_idx)
                native_sr = int(info["default_samplerate"])
                rec = sd.rec(int(4 * native_sr), samplerate=native_sr, channels=1, dtype="float32", device=dev_idx)
                sd.wait()
                arr = rec.flatten()
                if native_sr != 16000:
                    arr = resample(arr, int(len(arr) * 16000 / native_sr)).astype(np.float32)
                peak = float(np.max(np.abs(arr)))
                rms = float(np.sqrt(np.mean(arr ** 2)))
                i16 = (np.clip(arr, -1.0, 1.0) * 32767).astype(np.int16)
                wav_path = f"scratch/takes/{dev_idx}_{label}_{n}.wav"
                sf.write(wav_path, i16, 16000)
                max_s, max_t = score_wake(i16)
                print(f"  {wav_path}: peak={peak:.4f} rms={rms:.4f} wake={max_s:.4f}@{max_t:.2f}s")
                if label == "wake":
                    wake_scores.append(max_s)
                    wake_paths.append((max_s, wav_path))
                elif label == "nowake":
                    nowake_scores.append(max_s)
                else:
                    silence_scores.append(max_s)
            except Exception as exc:
                print(f"  Device {dev_idx} ({dev_name}) ERROR: {exc}")
                dev_failed = True
                break

    if wake_scores:
        w_trig = sum(1 for s in wake_scores if s >= THRESHOLD)
        nw_trig = sum(1 for s in nowake_scores if s >= THRESHOLD)
        s_trig = sum(1 for s in silence_scores if s >= THRESHOLD)
        med = statistics.median(wake_scores)
        summary_rows.append((
            dev_idx, dev_name,
            f"{w_trig}/5", f"{nw_trig}/3", f"{s_trig}/2",
            f"{min(wake_scores):.4f}/{med:.4f}/{max(wake_scores):.4f}",
            f"{max(nowake_scores) if nowake_scores else 0:.4f}/{max(silence_scores) if silence_scores else 0:.4f}",
        ))
        if groq_client and wake_paths:
            med_path = sorted(wake_paths, key=lambda x: x[0])[len(wake_paths) // 2][1]
            with open(med_path, "rb") as f:
                tr = groq_client.audio.transcriptions.create(file=(os.path.basename(med_path), f.read()), model="whisper-large-v3")
            transcripts.append((dev_idx, dev_name, med_path, tr.text))

print("\n=== PER-DEVICE SUMMARY ===")
print("device | host_api | wake_trig | nowake_trig | silence_trig | wake(min/med/max) | max(nowake/silence)")
for r in summary_rows:
    print(" | ".join(str(x) for x in r))

print("\n=== GROQ TRANSCRIPTS (median wake take) ===")
for dev_idx, dev_name, path, txt in transcripts:
    print(f"device {dev_idx} ({dev_name}) [{path}]: {txt!r}")
