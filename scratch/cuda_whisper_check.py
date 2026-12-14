import importlib.util
import os
import time
import traceback

dll_dirs = []
for pkg in ("nvidia.cublas", "nvidia.cudnn"):
    spec = importlib.util.find_spec(pkg)
    if spec and spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            bin_dir = os.path.join(loc, "bin")
            if os.path.isdir(bin_dir):
                dll_dirs.append(bin_dir)
                os.add_dll_directory(bin_dir)

os.environ["PATH"] = os.pathsep.join(dll_dirs) + os.pathsep + os.environ.get("PATH", "")
for d in dll_dirs:
    files = [(f, os.path.getsize(os.path.join(d, f))) for f in os.listdir(d) if f.lower().endswith(".dll")]
    print(f"DLLs in {d}: {files}")

import ctranslate2
from faster_whisper import WhisperModel
import soundfile as sf
from scipy.signal import resample

print("cuda_device_count:", ctranslate2.get_cuda_device_count())
audio, sr = sf.read("scratch/tts_clip.mp3", dtype="float32")
if audio.ndim > 1:
    audio = audio[:, 0]
if sr != 16000:
    audio = resample(audio, int(len(audio) * 16000 / sr)).astype(np.float32) if False else resample(audio, int(len(audio) * 16000 / sr)).astype("float32")

for model_sz, dev, ctype in [("medium", "cuda", "float16"), ("small", "cpu", "int8")]:
    print(f"=== ({model_sz}, {dev}, {ctype}) ===")
    try:
        t0 = time.monotonic()
        m = WhisperModel(model_sz, device=dev, compute_type=ctype, local_files_only=True)
        t_load = time.monotonic() - t0
        t1 = time.monotonic()
        segs, _ = m.transcribe(audio, language="en")
        text = " ".join(s.text.strip() for s in segs)
        t_tr = time.monotonic() - t1
        print(f"load_s={t_load:.2f} transcribe_s={t_tr:.2f} text={text!r}")
        del m
    except Exception:
        traceback.print_exc()
