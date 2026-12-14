"""Headset/auto-device wake repeat trials for Task 29."""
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
from openwakeword.model import Model
from groq import Groq
from jarvis.core.config import get_config
from jarvis.voice.audio_devices import resolve_input_device

cfg = get_config()
THRESHOLD = cfg.wake_sensitivity
dev_idx = resolve_input_device(cfg)
d = sd.query_devices(dev_idx, kind="input") if dev_idx is not None else sd.query_devices(kind="input")
ha = sd.query_hostapis(d["hostapi"])["name"]
sr = cfg.sample_rate
ch = 1
print(f"Chosen input device: [{dev_idx}] {d['name']} ({ha}) | sr={sr} ch={ch} threshold={THRESHOLD}")

Path("scratch/takes").mkdir(parents=True, exist_ok=True)
oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
groq_client = Groq(api_key=cfg.groq_api_key) if cfg.groq_api_key else None

TAKES = [
    ("wake", "Say: Hey Jarvis, what time is it", 5),
    ("nowake", "Say: what time is it, Javis is a nice name", 3),
    ("silence", "Stay quiet, normal room noise", 2),
]

wake_scores, wake_paths, nowake_scores, silence_scores = [], [], [], []
for label, prompt, count in TAKES:
    for n in range(1, count + 1):
        input(f"[{ha} | {label} {n}/{count}] Press Enter, then {prompt}...")
        rec = sd.rec(int(4 * sr), samplerate=sr, channels=ch, dtype="int16", device=dev_idx)
        sd.wait()
        i16 = rec.flatten()
        f32 = i16.astype(np.float32) / 32768.0
        peak = float(np.max(np.abs(f32)))
        rms = float(np.sqrt(np.mean(f32 ** 2)))
        wav_path = f"scratch/takes/hs_{label}_{n}.wav"
        sf.write(wav_path, i16, sr)

        oww.reset()
        max_s, max_t = 0.0, 0.0
        for i in range(0, len(i16), 1280):
            frame = i16[i:i + 1280]
            if len(frame) < 1280:
                frame = np.pad(frame, (0, 1280 - len(frame)))
            for v in oww.predict(frame).values():
                fv = float(v)
                if fv > max_s:
                    max_s, max_t = fv, i / sr
        print(f"  {wav_path}: peak={peak:.4f} rms={rms:.4f} wake={max_s:.4f}@{max_t:.2f}s")
        if label == "wake":
            wake_scores.append(max_s)
            wake_paths.append((max_s, wav_path))
        elif label == "nowake":
            nowake_scores.append(max_s)
        else:
            silence_scores.append(max_s)

med = statistics.median(wake_scores)
print("\n=== PER-DEVICE SUMMARY ===")
print("device | host_api | wake_trig | nowake_trig | silence_trig | wake(min/med/max) | max(nowake/silence)")
print(f"{dev_idx} | {ha} | {sum(s >= THRESHOLD for s in wake_scores)}/5 | {sum(s >= THRESHOLD for s in nowake_scores)}/3 | {sum(s >= THRESHOLD for s in silence_scores)}/2 | {min(wake_scores):.4f}/{med:.4f}/{max(wake_scores):.4f} | {max(nowake_scores):.4f}/{max(silence_scores):.4f}")

if groq_client and wake_paths:
    med_path = sorted(wake_paths, key=lambda x: x[0])[len(wake_paths) // 2][1]
    with open(med_path, "rb") as f:
        tr = groq_client.audio.transcriptions.create(file=(os.path.basename(med_path), f.read()), model="whisper-large-v3")
    print(f"\nGROQ TRANSCRIPT [{med_path}]: {tr.text!r}")
