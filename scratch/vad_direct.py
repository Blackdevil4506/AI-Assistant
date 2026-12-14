"""Direct silero_vad (jit vs onnx) and webrtcvad comparison on 3s silence, noise, and speech."""
from __future__ import annotations

import numpy as np
import soundfile as sf
from scipy.signal import resample
from silero_vad import load_silero_vad
import torch
import webrtcvad

sr = 16000
silence = np.zeros(3 * sr, dtype=np.float32)
rng = np.random.default_rng(42)
noise = (rng.normal(0, 1, 3 * sr) * 0.005).astype(np.float32)

speech_raw, s_sr = sf.read("scratch/tts_clip.mp3", dtype="float32")
if speech_raw.ndim > 1:
    speech_raw = speech_raw[:, 0]
if s_sr != sr:
    speech_raw = resample(speech_raw, int(len(speech_raw) * sr / s_sr)).astype(np.float32)
if len(speech_raw) < 3 * sr:
    speech = np.pad(speech_raw, (0, 3 * sr - len(speech_raw)))
else:
    speech = speech_raw[:3 * sr]

datasets = [("silence", silence), ("noise_0.005", noise), ("speech", speech)]

for mode_name, use_onnx in [("jit", False), ("onnx", True)]:
    print(f"=== silero_vad ({mode_name}) ===")
    model = load_silero_vad(onnx=use_onnx)
    for label, arr in datasets:
        probs_per_sec = []
        for sec in range(3):
            chunk = arr[sec * sr:(sec + 1) * sr]
            probs = []
            for i in range(0, len(chunk) - 512 + 1, 512):
                t = torch.from_numpy(chunk[i:i + 512]).unsqueeze(0)
                with torch.no_grad():
                    probs.append(float(model(t, sr).item()))
            probs_per_sec.append(f"s{sec+1}:min={min(probs):.3f}/mean={np.mean(probs):.3f}/max={max(probs):.3f}")
        print(f"  {label:12s} | " + " | ".join(probs_per_sec))
    try:
        t480 = torch.from_numpy(silence[:480]).unsqueeze(0)
        with torch.no_grad():
            v480 = float(model(t480, sr).item())
        print(f"  480-sample frame: {v480:.4f}")
    except Exception as exc:
        print(f"  480-sample frame ERROR: {type(exc).__name__}: {exc}")

print("=== webrtcvad (mode 2, 30ms) ===")
vad = webrtcvad.Vad(2)
for label, arr in datasets:
    i16 = (np.clip(arr, -1.0, 1.0) * 32767).astype(np.int16)
    ratios = []
    for sec in range(3):
        chunk = i16[sec * sr:(sec + 1) * sr]
        sp, tot = 0, 0
        for i in range(0, len(chunk) - 480 + 1, 480):
            tot += 1
            if vad.is_speech(chunk[i:i + 480].tobytes(), sr):
                sp += 1
        ratios.append(f"s{sec+1}:{sp}/{tot}({sp/tot:.0%})")
    print(f"  {label:12s} | " + " | ".join(ratios))
