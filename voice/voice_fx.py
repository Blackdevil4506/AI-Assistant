"""
jarvis/voice/voice_fx.py
Optional metallic/layered voice DSP post-filter (inspired by OpenUltron) and runtime voice settings.
"""
from __future__ import annotations

import numpy as np


def apply_voice_fx(audio: np.ndarray, sr: int, amount: float = 0.0) -> np.ndarray:
    """Apply optional metallic resonance + delay + low-pass + ring mod to float32 audio."""
    x = audio.mean(axis=1) if audio.ndim > 1 else audio
    x = x.astype(np.float32)
    if amount <= 0.0 or len(x) == 0:
        return x

    from scipy.signal import butter, lfilter

    d = max(1, int(sr * 0.0085))  # ~118 Hz comb
    a = np.zeros(d + 1, dtype=np.float32)
    a[0], a[d] = 1.0, -0.5
    comb = lfilter([1.0], a, x)

    delay_samples = int(sr * 0.021)
    late = np.concatenate([np.zeros(delay_samples, dtype=np.float32), x])[: len(x)]

    b, a2 = butter(2, min(0.99, 260.0 / (sr / 2.0)))
    low = lfilter(b, a2, x)

    t = np.arange(len(x), dtype=np.float32) / float(sr)
    ring = x * np.sin(2.0 * np.pi * 46.0 * t)

    y = x + amount * (0.32 * comb + 0.28 * late + 0.55 * low + 0.12 * ring)
    peak = float(np.max(np.abs(y))) or 1.0
    return (y / peak * 0.9).astype(np.float32)
