"""Interactive mic repeat trials on device 1 (MME Microphone Array) for Task 25."""
from __future__ import annotations

import os, sys, statistics, importlib.util
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(".env")
_spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
_mod = importlib.util.module_from_spec(_spec); sys.modules["jarvis"] = _mod; _spec.loader.exec_module(_mod)

import numpy as np, sounddevice as sd, soundfile as sf
from scipy.signal import resample
from openwakeword.model import Model
from jarvis.core.config import get_config

THRESHOLD = get_config().wake_sensitivity
Path("scratch/takes").mkdir(parents=True, exist_ok=True)
oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")

TAKES = [
    ("wake", "Say: Hey Jarvis, what time is it", 5),
    ("nowake", "Say: what time is it, Javis is a nice name", 3),
    ("silence", "Stay quiet, normal room noise", 2),
]

wake_scores, nowake_scores, silence_scores = [], [], []
for label, prompt, count in TAKES:
    for n in range(1, count + 1):
        input(f"[Device 1 MME | {label} {n}/{count}] Press Enter, then {prompt}...")
        info = sd.query_devices(1)
        native_sr = int(info["default_samplerate"])
        rec = sd.rec(int(4 * native_sr), samplerate=native_sr, channels=1, dtype="float32", device=1)
        sd.wait()
        arr = rec.flatten()
        if native_sr != 16000:
            arr = resample(arr, int(len(arr) * 16000 / native_sr)).astype(np.float32)
        peak = float(np.max(np.abs(arr)))
        rms = float(np.sqrt(np.mean(arr ** 2)))
        i16 = (np.clip(arr, -1.0, 1.0) * 32767).astype(np.int16)
        sf.write(f"scratch/takes/1_{label}_{n}.wav", i16, 16000)
        oww.reset()
        max_s = 0.0
        for i in range(0, len(i16), 1280):
            f = i16[i:i + 1280]
            if len(f) < 1280: f = np.pad(f, (0, 1280 - len(f)))
            for v in oww.predict(f).values():
                max_s = max(max_s, float(v))
        print(f"  1_{label}_{n}: peak={peak:.4f} rms={rms:.4f} wake={max_s:.4f}")
        (wake_scores if label == "wake" else nowake_scores if label == "nowake" else silence_scores).append(max_s)

print(f"SUMMARY dev1: wake={sum(s>=THRESHOLD for s in wake_scores)}/5 nowake={sum(s>=THRESHOLD for s in nowake_scores)}/3 silence={sum(s>=THRESHOLD for s in silence_scores)}/2 min/med/max={min(wake_scores):.4f}/{statistics.median(wake_scores):.4f}/{max(wake_scores):.4f} max_nw/sil={max(nowake_scores):.4f}/{max(silence_scores):.4f}")
