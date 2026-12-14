import os
import sys
from pathlib import Path
from dotenv import load_dotenv
import numpy as np
from scipy.io import wavfile

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root.parent))
load_dotenv(repo_root / ".env", override=False)

from jarvis.voice.stt import _prepare_cuda_dll_paths
_prepare_cuda_dll_paths()

from groq import Groq
from faster_whisper import WhisperModel

takes_dir = repo_root / "scratch" / "takes"
wavs = sorted(takes_dir.glob("*.wav"))

groq_client = Groq(api_key=os.environ.get("JARVIS_GROQ_API_KEY"))
fw_model = WhisperModel("medium", device="cuda", compute_type="float16")

PROMPT = "Jarvis. Hey Jarvis. Chennai, Tamil Nadu, India."
HOTWORDS = "Jarvis Chennai"

print("take | label | v1 | v3 | v5")
counts = {
    "wake_total": 0,
    "nowake_total": 0,
    "silence_total": 0,
    "wake_jarvis": {"v1": 0, "v3": 0, "v5": 0},
    "silence_nonempty": {"v1": 0, "v3": 0, "v5": 0},
    "nowake_jarvis": {"v1": 0, "v3": 0, "v5": 0},
    "prompt_echo": [],
}
silence_stats = []

for w in wavs:
    name = w.name
    if "_wake_" in name:
        label = "wake"
        counts["wake_total"] += 1
    elif "_nowake_" in name:
        label = "nowake"
        counts["nowake_total"] += 1
    elif "_silence_" in name:
        label = "silence"
        counts["silence_total"] += 1
    else:
        label = "other"

    with open(w, "rb") as f:
        r1 = groq_client.audio.transcriptions.create(file=(name, f.read()), model="whisper-large-v3").text.strip()
    with open(w, "rb") as f:
        resp3 = groq_client.audio.transcriptions.create(
            file=(name, f.read()), model="whisper-large-v3", language="en", prompt=PROMPT, response_format="verbose_json"
        )
        r3 = resp3.text.strip()
        if label == "silence":
            segs = getattr(resp3, "segments", None) or []
            nsp = [round(s.get("no_speech_prob", -1), 3) if isinstance(s, dict) else round(getattr(s, "no_speech_prob", -1), 3) for s in segs]
            alp = [round(s.get("avg_logprob", 0), 3) if isinstance(s, dict) else round(getattr(s, "avg_logprob", 0), 3) for s in segs]
            silence_stats.append((name, nsp, alp))

    sr, data = wavfile.read(str(w))
    audio_f32 = data.astype(np.float32) / 32768.0
    s5, _ = fw_model.transcribe(audio_f32, beam_size=1, language="en", initial_prompt=PROMPT, hotwords=HOTWORDS)
    r5 = " ".join(s.text for s in s5).strip()

    print(f"{name} | {label} | {r1!r} | {r3!r} | {r5!r}")

    for k, txt in [("v1", r1), ("v3", r3), ("v5", r5)]:
        low = txt.lower()
        if label == "wake" and "jarvis" in low:
            counts["wake_jarvis"][k] += 1
        if label == "silence" and txt != "":
            counts["silence_nonempty"][k] += 1
        if label == "nowake" and "jarvis" in low:
            counts["nowake_jarvis"][k] += 1
        if "chennai" in low or "tamil nadu" in low:
            counts["prompt_echo"].append((name, k, txt))

print("\nSUMMARY_COUNTS:", counts)
print("SILENCE_VERBOSE_JSON:", silence_stats)
