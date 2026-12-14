"""Probe sounddevice check_input_settings and actual InputStream open on devices 1, 7, 14, 24."""
from __future__ import annotations

import time
import sounddevice as sd

hostapis = sd.query_hostapis()
devices = sd.query_devices()

print("device | host API | channels | samplerate | check OK? | open OK?")
for idx in (1, 7, 14, 24):
    d = devices[idx]
    ha = hostapis[d["hostapi"]]["name"]
    native = int(d["default_samplerate"])
    srs = [16000] if native == 16000 else [16000, native]
    for sr in srs:
        for ch in (1, 2):
            chk = "PASS"
            try:
                sd.check_input_settings(device=idx, channels=ch, samplerate=sr, dtype="int16")
            except Exception as exc:
                chk = f"FAIL ({exc})"
            opn = "PASS"
            try:
                with sd.InputStream(device=idx, channels=ch, samplerate=sr, dtype="int16", blocksize=512):
                    time.sleep(0.3)
            except Exception as exc:
                opn = f"FAIL ({exc})"
            print(f"{idx} | {ha} | {ch} | {sr} | {chk} | {opn}")
