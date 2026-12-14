"""180s continuous false-trigger soak test v2 with 10s level/wake stats and WAV save."""
from __future__ import annotations

import os
import sys
import time
import importlib.util
from pathlib import Path
import numpy as np
import sounddevice as sd
import soundfile as sf
from openwakeword.model import Model

_spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
_mod = importlib.util.module_from_spec(_spec)
sys.modules["jarvis"] = _mod
_spec.loader.exec_module(_mod)

from jarvis.core.config import get_config
from jarvis.voice.audio_devices import resolve_input_device

cfg = get_config()
dev_idx = resolve_input_device(cfg)
if dev_idx is None:
    print("WARNING: no device resolved, using system default")
    sys.exit(0)
d = sd.query_devices(dev_idx, kind="input")
ha = sd.query_hostapis(d["hostapi"])["name"]
print(f"Chosen input device: [{dev_idx}] {d['name']} ({ha})")

sr = cfg.sample_rate
frame_samples = int(0.08 * sr)
oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")

Path("scratch/takes").mkdir(parents=True, exist_ok=True)
ts = time.strftime("%Y%m%d_%H%M%S")
wav_path = f"scratch/takes/soak_{ts}.wav"

print(f"SOAK START (180s on device {dev_idx}, 1ch/{sr}Hz, int16) — speak normally, say NO wake phrase.", flush=True)
hits_02, hits_03, hits_05 = [], [], []
max_score = 0.0
total_frames = int(180 / 0.08)
frames_per_10s = int(10 / 0.08)

all_chunks = []
zero_frames = 0
win_chunks = []
win_max_wake = 0.0
win_above_02 = 0

with sd.InputStream(samplerate=sr, channels=1, dtype="int16", blocksize=frame_samples, device=dev_idx) as stream:
    for idx in range(total_frames):
        indata, _ = stream.read(frame_samples)
        i16 = indata[:, 0].copy()
        all_chunks.append(i16)
        win_chunks.append(i16)

        f32 = i16.astype(np.float32) / 32768.0
        if float(np.max(np.abs(f32))) == 0.0:
            zero_frames += 1

        t_s = idx * 0.08
        for v in oww.predict(i16).values():
            fv = float(v)
            if fv > max_score:
                max_score = fv
            if fv > win_max_wake:
                win_max_wake = fv
            if fv > 0.2:
                win_above_02 += 1
            if fv > 0.5:
                hits_05.append((t_s, fv))
                print(f"  >0.5 at t={t_s:.2f}s score={fv:.4f}", flush=True)
            elif fv > 0.3:
                hits_03.append((t_s, fv))
            elif fv > 0.2:
                hits_02.append((t_s, fv))

        if (idx + 1) % frames_per_10s == 0:
            w_arr = np.concatenate(win_chunks).astype(np.float32) / 32768.0
            w_peak = float(np.max(np.abs(w_arr)))
            w_rms = float(np.sqrt(np.mean(w_arr ** 2)))
            print(f"  t={(idx + 1) * 0.08:5.1f}s | rms={w_rms:.4f} peak={w_peak:.4f} | win_max_wake={win_max_wake:.4f} >0.2={win_above_02}", flush=True)
            win_chunks.clear()
            win_max_wake = 0.0
            win_above_02 = 0

full_i16 = np.concatenate(all_chunks)
sf.write(wav_path, full_i16, sr)
full_f32 = full_i16.astype(np.float32) / 32768.0
overall_peak = float(np.max(np.abs(full_f32)))
overall_rms = float(np.sqrt(np.mean(full_f32 ** 2)))

print(f"\nSOAK DONE: saved={wav_path}")
print(f"  overall_rms={overall_rms:.4f} overall_peak={overall_peak:.4f} zero_frames={zero_frames}/{total_frames} ({zero_frames/total_frames:.2%})")
print(f"  max_score={max_score:.4f} | >0.2={len(hits_02)} >0.3={len(hits_03)} >0.5={len(hits_05)} timestamps={[round(t,2) for t,_ in hits_05]}")
if overall_peak < 0.005:
    print("WARNING: signal near zero — mic muted or stream silent")
