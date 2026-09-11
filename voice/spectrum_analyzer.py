"""
jarvis/voice/spectrum_analyzer.py
──────────────────────────────────
Subordinate local acoustic spectrum & energy analyzer using NumPy.

Calculates:
  • RMS energy normalized in [0.0, 1.0]
  • 16 logarithmic frequency bands normalized in [0.0, 1.0]

Pure local calculation with zero cloud dependencies.
Zero persistence: audio and spectrum vectors are ephemeral.
"""
from __future__ import annotations

import math
from typing import List, Tuple
import numpy as np


class SpectrumAnalyzer:
    """
    Subordinate FFT & RMS feature extractor for VoicePipeline.

    Splits frequency domain into 16 logarithmically spaced frequency bands
    from ~80 Hz to ~8000 Hz (suitable for human speech analysis at 16 kHz sample rate).
    """

    NUM_BANDS = 16
    MIN_FREQ_HZ = 80.0
    MAX_FREQ_HZ = 7800.0

    def __init__(self, sample_rate: int = 16_000, num_bands: int = 16) -> None:
        self.sample_rate = sample_rate
        self.num_bands = num_bands or self.NUM_BANDS
        self._band_indices = self._compute_band_indices()

    def _compute_band_indices(self) -> List[Tuple[int, int]]:
        """Precomputes frequency bin boundaries for logarithmic bands."""
        fft_size = 512
        bin_width_hz = self.sample_rate / fft_size

        log_min = math.log10(max(10.0, self.MIN_FREQ_HZ))
        log_max = math.log10(min(self.sample_rate / 2.0, self.MAX_FREQ_HZ))

        band_edges_hz = np.logspace(log_min, log_max, self.num_bands + 1)
        indices = []
        for i in range(self.num_bands):
            f_low = band_edges_hz[i]
            f_high = band_edges_hz[i + 1]

            low_bin = int(f_low / bin_width_hz)
            high_bin = max(low_bin + 1, int(f_high / bin_width_hz))
            indices.append((low_bin, min(high_bin, (fft_size // 2) + 1)))

        return indices

    def analyze(self, pcm_data: bytes | np.ndarray) -> Tuple[float, List[float]]:
        """
        Analyze PCM audio and return (rms_energy, 16_bands).

        Args:
            pcm_data: Raw 16-bit signed integer PCM bytes or float32/int16 numpy array.

        Returns:
            (rms: float [0..1], bands: List[float [0..1]] of length 16)
        """
        if pcm_data is None or len(pcm_data) == 0:
            return 0.0, [0.0] * self.num_bands

        if isinstance(pcm_data, bytes):
            # int16 buffer
            samples = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
        elif isinstance(pcm_data, np.ndarray):
            if pcm_data.dtype == np.int16:
                samples = pcm_data.astype(np.float32) / 32768.0
            else:
                samples = pcm_data.astype(np.float32)
        else:
            return 0.0, [0.0] * self.num_bands

        if len(samples) == 0:
            return 0.0, [0.0] * self.num_bands

        # 1. Compute RMS energy
        rms_raw = float(np.sqrt(np.mean(samples ** 2)))
        # Scale to human speech perceptual dynamic range (~0.001 to ~0.35 typical RMS)
        rms = float(np.clip(rms_raw * 3.5, 0.0, 1.0))

        # 2. Compute 16 logarithmic frequency bands via rfft
        n = len(samples)
        if n < 32:
            return rms, [rms] * self.num_bands

        # Pad or slice to 512 samples for deterministic FFT resolution
        if n > 512:
            chunk = samples[-512:]
        else:
            chunk = np.pad(samples, (0, 512 - n), mode="constant")

        # Windowing to prevent spectral leakage
        windowed = chunk * np.hanning(512)
        fft_vals = np.abs(np.fft.rfft(windowed))

        bands: List[float] = []
        for low_bin, high_bin in self._band_indices:
            if low_bin >= len(fft_vals):
                bands.append(0.0)
                continue
            slice_vals = fft_vals[low_bin:min(high_bin, len(fft_vals))]
            if len(slice_vals) == 0:
                band_energy = 0.0
            else:
                band_energy = float(np.mean(slice_vals))

            # Normalize band energy to [0, 1] using soft saturation
            norm_val = float(np.clip(band_energy * 0.15, 0.0, 1.0))
            bands.append(round(norm_val, 4))

        return round(rms, 4), bands
