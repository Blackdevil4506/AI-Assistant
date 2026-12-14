"""Interactive mic survey + gain test for Task 22."""
from __future__ import annotations

import numpy as np
import sounddevice as sd
from openwakeword.model import Model
from scipy.signal import resample

DEVICES = [
    (1, "MME Microphone Array"),
    (7, "DirectSound Microphone Array"),
    (14, "WASAPI Microphone Array"),
    (20, "WDM-KS Microphone Realtek"),
    (24, "WDM-KS Microphone Array"),
]

oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")


def wake_score(audio_i16: np.ndarray) -> float:
    oww.reset()
    max_s = 0.0
    for i in range(0, len(audio_i16), 1280):
        frame = audio_i16[i:i + 1280]
        if len(frame) < 1280:
            frame = np.pad(frame, (0, 1280 - len(frame)))
        for v in oww.predict(frame).values():
            max_s = max(max_s, float(v))
    return max_s


best_audio = None
best_rms = -1.0
results = []

for idx, label in DEVICES:
    input(f"\nPress Enter to test device {idx} ({label})...")
    try:
        info = sd.query_devices(idx)
        native_sr = int(info["default_samplerate"])
        print("SPEAK NOW: Hey Jarvis, what time is it", flush=True)
        rec = sd.rec(int(4 * native_sr), samplerate=native_sr, channels=1, dtype="float32", device=idx)
        sd.wait()
        arr = rec.flatten()
        if native_sr != 16000:
            arr = resample(arr, int(len(arr) * 16000 / native_sr)).astype(np.float32)
        peak = float(np.max(np.abs(arr)))
        rms = float(np.sqrt(np.mean(arr ** 2)))
        i16 = (np.clip(arr, -1.0, 1.0) * 32767).astype(np.int16)
        w = wake_score(i16)
        print(f"device {idx} ({label}): peak={peak:.4f} rms={rms:.4f} wake={w:.4f}")
        results.append((idx, label, peak, rms, w))
        if rms > best_rms:
            best_rms = rms
            best_audio = arr
    except Exception as exc:
        print(f"device {idx} ({label}) ERROR: {exc}")
        results.append((idx, label, -1.0, -1.0, -1.0))

if best_audio is not None:
    peak = float(np.max(np.abs(best_audio)))
    before = wake_score((np.clip(best_audio, -1.0, 1.0) * 32767).astype(np.int16))
    scaled = best_audio * (0.9 / peak) if peak > 0 else best_audio
    after = wake_score((np.clip(scaled, -1.0, 1.0) * 32767).astype(np.int16))
    print(f"\n=== GAIN TEST (best recording) ===")
    print(f"wake_before={before:.4f} wake_after_0.9_scale={after:.4f}")
