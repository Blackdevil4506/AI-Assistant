"""Warm CUDA Whisper timing (medium, cuda, float16) on scratch/tts_clip.mp3."""
from __future__ import annotations

import importlib.util
import os
import time
import numpy as np
import soundfile as sf
from scipy.signal import resample

dll_dirs = []
for pkg in ("nvidia.cublas", "nvidia.cudnn"):
    spec = importlib.util.find_spec(pkg)
    if spec and spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            b = os.path.join(loc, "bin")
            if os.path.isdir(b):
                dll_dirs.append(b)
                os.add_dll_directory(b)
os.environ["PATH"] = os.pathsep.join(dll_dirs) + os.pathsep + os.environ.get("PATH", "")

from faster_whisper import WhisperModel

audio, sr = sf.read("scratch/tts_clip.mp3", dtype="float32")
if audio.ndim > 1: audio = audio[:, 0]
if sr != 16000: audio = resample(audio, int(len(audio) * 16000 / sr)).astype(np.float32)

t0 = time.monotonic()
m = WhisperModel("medium", device="cuda", compute_type="float16", local_files_only=True)
print(f"model_load_s={time.monotonic() - t0:.2f}")

for beam in (5, 1):
    print(f"=== beam_size={beam} ===")
    for r in range(1, 6):
        t1 = time.monotonic()
        segs, _ = m.transcribe(audio, language="en", beam_size=beam)
        txt = " ".join(s.text.strip() for s in segs)
        print(f"  run {r}: {time.monotonic() - t1:.3f}s | {txt!r}")
