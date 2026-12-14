import sys
import time
from pathlib import Path
import numpy as np
from scipy.io import wavfile
from dotenv import load_dotenv

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root.parent))
load_dotenv(repo_root / ".env", override=False)

from openwakeword.model import Model
from jarvis.core.config import get_config
from jarvis.voice.wake_word import OpenWakeWordEngine, WakeResult


class PatchedEngine(OpenWakeWordEngine):
    def process_audio(self, pcm: bytes):
        if self._model is None:
            return None

        chunk = np.frombuffer(pcm, dtype=np.int16)
        self._buf.append(chunk)
        self._buf_size += len(chunk)

        if self._buf_size < self.OWW_FRAME_SIZE:
            return None

        combined = np.concatenate(self._buf)
        frame = combined[: self.OWW_FRAME_SIZE]
        rem = combined[self.OWW_FRAME_SIZE :]
        self._buf = [rem] if len(rem) > 0 else []
        self._buf_size = len(rem)

        preds = self._model.predict(frame)

        for name, score in preds.items():
            if score >= self._threshold:
                result = WakeResult(keyword=name, score=float(score), timestamp=time.monotonic())
                if self._on_detect:
                    self._on_detect(result)
                return result
        return None


def run_engine(eng_cls, data, cfg, use_wrap=True):
    cb = {"count": 0}
    mx = {"val": 0.0}
    eng = eng_cls(model_names=cfg.wake_words, threshold=cfg.wake_sensitivity)
    eng.start(on_detect=lambda res: cb.__setitem__("count", cb["count"] + 1))
    if use_wrap:
        orig = eng._model.predict
        def wrap(arr, *a, **kw):
            preds = orig(arr, *a, **kw)
            for s in preds.values():
                if float(s) > mx["val"]:
                    mx["val"] = float(s)
            return preds
        eng._model.predict = wrap
    for i in range(0, len(data) - 512 + 1, 512):
        eng.process_audio(data[i : i + 512].tobytes())
    eng.stop()
    return mx["val"], cb["count"]


def main():
    cfg = get_config()
    takes_dir = repo_root / "scratch" / "takes"
    wavs = sorted(takes_dir.glob("*.wav"))

    print(f"Threshold={cfg.wake_sensitivity}")
    print("take | label | a_max(cb) | b_max(cb) | c_max(cb)")

    wake_det = {"a": 0, "b": 0, "c": 0, "total": 0}
    false_det = {"a": 0, "b": 0, "c": 0, "total": 0}
    neg_chunks = []

    for w in wavs:
        name = w.name
        if "_wake_" in name:
            label = "wake"
            wake_det["total"] += 1
        elif "_nowake_" in name:
            label = "nowake"
            false_det["total"] += 1
        elif "_silence_" in name:
            label = "silence"
            false_det["total"] += 1
        else:
            label = "other"

        sr, data = wavfile.read(str(w))
        if data.ndim > 1:
            data = data[:, 0]
        data = data.astype(np.int16)

        if label in ("nowake", "silence"):
            neg_chunks.append(data)

        ma, ca = run_engine(OpenWakeWordEngine, data, cfg)
        mb, cb = run_engine(PatchedEngine, data, cfg)

        m_c = Model(wakeword_models=cfg.wake_words, inference_framework="onnx")
        mc, cc = 0.0, 0
        for i in range(0, len(data) - 1280 + 1, 1280):
            preds = m_c.predict(data[i : i + 1280])
            for s in preds.values():
                sf = float(s)
                if sf > mc:
                    mc = sf
                if sf >= cfg.wake_sensitivity:
                    cc += 1

        print(f"{name} | {label} | {ma:.3f}({ca}) | {mb:.3f}({cb}) | {mc:.3f}({cc})")
        if label == "wake":
            if ca > 0: wake_det["a"] += 1
            if cb > 0: wake_det["b"] += 1
            if cc > 0: wake_det["c"] += 1
        elif label in ("nowake", "silence"):
            if ca > 0: false_det["a"] += 1
            if cb > 0: false_det["b"] += 1
            if cc > 0: false_det["c"] += 1

    print("\nWAKE_DETECTIONS:", wake_det)
    print("FALSE_DETECTIONS:", false_det)

    # 5 minutes (300 s * 16000 = 4,800,000 samples) of concatenated nowake+silence
    neg_all = np.concatenate(neg_chunks)
    reps = (4_800_000 // len(neg_all)) + 1
    five_min = np.tile(neg_all, reps)[:4_800_000]
    m5, c5 = run_engine(PatchedEngine, five_min, cfg)
    print(f"FIVE_MIN_NEG: max_score={m5:.4f} false_detections={c5}")


if __name__ == "__main__":
    main()
