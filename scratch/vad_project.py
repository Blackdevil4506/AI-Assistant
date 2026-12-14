"""Test project load_vad() and SileroVAD.is_speech() at 512 and 480-sample int16 frames."""
from __future__ import annotations

import logging
import os
import sys
import importlib.util
import numpy as np
import soundfile as sf
from scipy.signal import resample

logging.basicConfig(level=logging.DEBUG)
vad_logger = logging.getLogger("jarvis.voice.vad")

_spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
_mod = importlib.util.module_from_spec(_spec)
sys.modules["jarvis"] = _mod
_spec.loader.exec_module(_mod)

from jarvis.voice.vad import load_vad

class _CountHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.exc_count = 0
    def emit(self, record):
        if "inference error" in record.getMessage().lower():
            self.exc_count += 1

handler = _CountHandler()
vad_logger.addHandler(handler)

vad = load_vad(threshold=0.5)
print("Active VAD:", type(vad).__name__)

sr = 16000
silence = np.zeros(3 * sr, dtype=np.float32)
noise = (np.random.default_rng(42).normal(0, 1, 3 * sr) * 0.005).astype(np.float32)
sp_raw, s_sr = sf.read("scratch/tts_clip.mp3", dtype="float32")
if sp_raw.ndim > 1: sp_raw = sp_raw[:, 0]
if s_sr != sr: sp_raw = resample(sp_raw, int(len(sp_raw) * sr / s_sr)).astype(np.float32)
speech = np.pad(sp_raw, (0, max(0, 3 * sr - len(sp_raw))))[:3 * sr]

for label, arr in [("silence", silence), ("noise_0.005", noise), ("speech", speech)]:
    i16 = (np.clip(arr, -1.0, 1.0) * 32767).astype(np.int16)
    row = [label]
    for fsize in (512, 480):
        handler.exc_count = 0
        sp, tot = 0, 0
        for i in range(0, len(i16) - fsize + 1, fsize):
            tot += 1
            if vad.is_speech(i16[i:i + fsize].tobytes(), sr):
                sp += 1
        row.append(f"{sp}/{tot} ({sp/tot:.0%}) [exc={handler.exc_count}]")
    print(" | ".join(row))
