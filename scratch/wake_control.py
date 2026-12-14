import sys
from pathlib import Path
import numpy as np
from scipy.io import wavfile
from dotenv import load_dotenv

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root.parent))
load_dotenv(repo_root / ".env", override=False)

from openwakeword.model import Model
from jarvis.core.config import get_config
from jarvis.voice.wake_word import OpenWakeWordEngine

wav_path = repo_root / "scratch" / "takes" / "7_wake_4.wav"
sr, data = wavfile.read(str(wav_path))
print(f"WAV: sr={sr} shape={data.shape} dtype={data.dtype}")
assert sr == 16000 and data.ndim == 1 and data.dtype == np.int16

cfg = get_config()

# Path A: raw openwakeword.Model with 1280-sample int16 chunks
m_a = Model(wakeword_models=cfg.wake_words, inference_framework="onnx")
max_a = 0.0
for i in range(0, len(data) - 1280 + 1, 1280):
    preds = m_a.predict(data[i : i + 1280])
    for s in preds.values():
        if float(s) > max_a:
            max_a = float(s)

# Path B: project OpenWakeWordEngine fed 512-sample int16 bytes
cb_b = {"count": 0}
max_b = {"val": 0.0}
printed_b = {"done": False}
eng_b = OpenWakeWordEngine(model_names=cfg.wake_words, threshold=cfg.wake_sensitivity)
eng_b.start(on_detect=lambda res: cb_b.__setitem__("count", cb_b["count"] + 1))
orig_b = eng_b._model.predict

def wrap_b(arr, *a, **kw):
    if not printed_b["done"]:
        printed_b["done"] = True
        print(f"Path B inner predict input: dtype={arr.dtype} min={arr.min():.6f} max={arr.max():.6f} shape={arr.shape}")
    preds = orig_b(arr, *a, **kw)
    for s in preds.values():
        if float(s) > max_b["val"]:
            max_b["val"] = float(s)
    return preds

eng_b._model.predict = wrap_b
for i in range(0, len(data) - 512 + 1, 512):
    eng_b.process_audio(data[i : i + 512].tobytes())
eng_b.stop()

# Path C: same as B, but scale float back to int16
cb_c = {"count": 0}
max_c = {"val": 0.0}
eng_c = OpenWakeWordEngine(model_names=cfg.wake_words, threshold=cfg.wake_sensitivity)
eng_c.start(on_detect=lambda res: cb_c.__setitem__("count", cb_c["count"] + 1))
orig_c = eng_c._model.predict

def wrap_c(arr, *a, **kw):
    preds = orig_c((arr * 32768.0).astype(np.int16), *a, **kw)
    for s in preds.values():
        if float(s) > max_c["val"]:
            max_c["val"] = float(s)
    return preds

eng_c._model.predict = wrap_c
for i in range(0, len(data) - 512 + 1, 512):
    eng_c.process_audio(data[i : i + 512].tobytes())
eng_c.stop()

print(f"A_max={max_a:.4f}")
print(f"B_max={max_b['val']:.4f} callbacks={cb_b['count']}")
print(f"C_max={max_c['val']:.4f} callbacks={cb_c['count']}")
