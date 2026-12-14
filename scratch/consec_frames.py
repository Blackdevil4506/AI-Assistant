import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS

import numpy as np
from scipy.io import wavfile
from dotenv import load_dotenv

repo_root = pathlib.Path(__file__).resolve().parent.parent
load_dotenv(repo_root / ".env", override=False)

from jarvis.core.config import get_config
from jarvis.voice.wake_word import OpenWakeWordEngine

cfg = get_config()
takes_dir = repo_root / "scratch" / "takes"
wavs = sorted(takes_dir.glob("*.wav"))

print("take | label | max_score | callbacks | max_consec")
stats = {"wake": {}, "neg": {"c1": 0, "c2": 0, "c3": 0, "total": 0}}

for w in wavs:
    name = w.name
    dev = name.split("_")[0]
    if "_wake_" in name:
        label = "wake"
        stats["wake"].setdefault(dev, {"c1": 0, "c2": 0, "c3": 0, "total": 0})
        stats["wake"][dev]["total"] += 1
    elif "_nowake_" in name:
        label = "nowake"
        stats["neg"]["total"] += 1
    elif "_silence_" in name:
        label = "silence"
        stats["neg"]["total"] += 1
    else:
        label = "other"

    sr, data = wavfile.read(str(w))
    if data.ndim > 1:
        data = data[:, 0]
    data = data.astype(np.int16)

    eng = OpenWakeWordEngine(model_names=cfg.wake_words, threshold=0.5)
    cbs = {"n": 0}
    eng.start(on_detect=lambda r: cbs.__setitem__("n", cbs["n"] + 1))
    orig = eng._model.predict
    mx = {"val": 0.0}
    cur_run = {"val": 0}
    max_run = {"val": 0}

    def wrap(arr, *a, **kw):
        preds = orig(arr, *a, **kw)
        hit = False
        for s in preds.values():
            sf = float(s)
            if sf > mx["val"]:
                mx["val"] = sf
            if sf >= 0.5:
                hit = True
        if hit:
            cur_run["val"] += 1
            if cur_run["val"] > max_run["val"]:
                max_run["val"] = cur_run["val"]
        else:
            cur_run["val"] = 0
        return preds

    eng._model.predict = wrap
    for i in range(0, len(data) - 512 + 1, 512):
        eng.process_audio(data[i : i + 512].tobytes())
    eng.stop()

    print(f"{name} | {label} | {mx['val']:.3f} | {cbs['n']} | {max_run['val']}")
    if label == "wake":
        if max_run["val"] >= 1: stats["wake"][dev]["c1"] += 1
        if max_run["val"] >= 2: stats["wake"][dev]["c2"] += 1
        if max_run["val"] >= 3: stats["wake"][dev]["c3"] += 1
    elif label in ("nowake", "silence"):
        if max_run["val"] >= 1: stats["neg"]["c1"] += 1
        if max_run["val"] >= 2: stats["neg"]["c2"] += 1
        if max_run["val"] >= 3: stats["neg"]["c3"] += 1

print("\nWAKE_BY_DEVICE:", stats["wake"])
print("NEG_TOTAL:", stats["neg"])
