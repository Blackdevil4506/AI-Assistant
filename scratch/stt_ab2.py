import sys
from pathlib import Path
import numpy as np
from scipy.io import wavfile

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root.parent))

from jarvis.voice.stt import _prepare_cuda_dll_paths
_prepare_cuda_dll_paths()

from faster_whisper import WhisperModel

takes_dir = repo_root / "scratch" / "takes"
wavs = sorted(takes_dir.glob("*.wav"))
fw_model = WhisperModel("medium", device="cuda", compute_type="float16")

PROMPT = "Jarvis. Hey Jarvis. Chennai, Tamil Nadu, India."
HOTWORDS = "Jarvis Chennai"

print("take | label | L1 | L2 | L3")
wake_hits = {"L1": 0, "L2": 0, "L3": 0}
silence_nonempty = {"L1": 0, "L2": 0, "L3": 0}

for w in wavs:
    name = w.name
    if "_wake_" in name:
        label = "wake"
    elif "_nowake_" in name:
        label = "nowake"
    elif "_silence_" in name:
        label = "silence"
    else:
        label = "other"

    sr, data = wavfile.read(str(w))
    audio_f32 = data.astype(np.float32) / 32768.0

    common = dict(
        beam_size=1,
        language="en",
        vad_filter=True,
        vad_parameters={"threshold": 0.5},
        condition_on_previous_text=False,
    )
    s1, _ = fw_model.transcribe(audio_f32, **common)
    r1 = " ".join(s.text for s in s1).strip()

    s2, _ = fw_model.transcribe(audio_f32, initial_prompt=PROMPT, **common)
    r2 = " ".join(s.text for s in s2).strip()

    s3, _ = fw_model.transcribe(audio_f32, initial_prompt=PROMPT, hotwords=HOTWORDS, **common)
    r3 = " ".join(s.text for s in s3).strip()

    print(f"{name} | {label} | {r1!r} | {r2!r} | {r3!r}")

    for k, txt in [("L1", r1), ("L2", r2), ("L3", r3)]:
        if label == "wake" and "jarvis" in txt.lower():
            wake_hits[k] += 1
        if label == "silence" and txt != "":
            silence_nonempty[k] += 1

print("\nWAKE_HITS:", wake_hits)
print("SILENCE_NONEMPTY:", silence_nonempty)
