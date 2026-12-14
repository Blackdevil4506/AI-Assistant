import argparse
import pathlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS  # registers the lowercase "jarvis" alias (root __init__.py)

import numpy as np
import sounddevice as sd
from scipy.io import wavfile
from dotenv import load_dotenv

repo_root = Path(__file__).resolve().parent.parent
load_dotenv(repo_root / ".env", override=False)

from jarvis.core.config import get_config
from jarvis.voice.audio_devices import resolve_input_device
from jarvis.voice.wake_word import OpenWakeWordEngine


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wav", type=str, default=None, help="Optional WAV file to feed in 512-sample chunks")
    args = parser.parse_args()

    cfg = get_config()
    detections = {"count": 0}
    max_score_sec = {"val": 0.0}
    overall_max = {"val": 0.0}

    def on_detect(res):
        detections["count"] += 1
        print(f"  [CALLBACK] keyword={res.keyword!r} score={res.score:.3f}")

    wake = OpenWakeWordEngine(
        model_names=cfg.wake_words,
        threshold=cfg.wake_sensitivity,
    )
    wake.start(on_detect=on_detect)

    # Wrap underlying model.predict to record max score without modifying frozen wake_word.py
    orig_predict = wake._model.predict

    def wrapped_predict(audio_f32, *p_args, **p_kwargs):
        preds = orig_predict(audio_f32, *p_args, **p_kwargs)
        for s in preds.values():
            sf = float(s)
            if sf > max_score_sec["val"]:
                max_score_sec["val"] = sf
            if sf > overall_max["val"]:
                overall_max["val"] = sf
        return preds

    wake._model.predict = wrapped_predict

    if args.wav:
        sr, data = wavfile.read(args.wav)
        if data.ndim > 1:
            data = data[:, 0]
        data = data.astype(np.int16)
        chunk_size = 512
        for i in range(0, len(data) - chunk_size + 1, chunk_size):
            pcm = data[i : i + chunk_size].tobytes()
            wake.process_audio(pcm)
        wake.stop()
        print(f"WAV_CONTROL | file={args.wav} | overall_max={overall_max['val']:.3f} | detections={detections['count']}")
        return

    dev = resolve_input_device(cfg)
    print(f"Device={dev} sample_rate={cfg.sample_rate} chunk_frames={cfg.chunk_frames}")

    rms_list = []
    peak_list = []

    def callback(indata, frames, time_info, status):
        chunk = indata[:, 0].copy()
        pcm = chunk.tobytes()
        wake.process_audio(pcm)
        f32 = chunk.astype(np.float32) / 32768.0
        rms_list.append(float(np.sqrt(np.mean(f32 * f32))))
        peak_list.append(float(np.max(np.abs(f32))))

    prompts = {10: "SAY: Hey Jarvis", 25: "SAY: Hey Jarvis", 40: "SAY: Hey Jarvis"}
    start = time.monotonic()
    last_sec = -1

    with sd.InputStream(
        device=dev,
        samplerate=cfg.sample_rate,
        channels=1,
        dtype="int16",
        blocksize=cfg.chunk_frames,
        callback=callback,
    ):
        while True:
            elapsed = int(time.monotonic() - start)
            if elapsed >= 60:
                break
            if elapsed != last_sec:
                last_sec = elapsed
                if elapsed in prompts:
                    print(f"\n>>> {prompts[elapsed]} <<<")
                r = float(np.mean(rms_list)) if rms_list else 0.0
                p = float(np.max(peak_list)) if peak_list else 0.0
                print(
                    f"t={elapsed:2d}s | rms={r:.4f} | peak={p:.4f} | "
                    f"max_score={max_score_sec['val']:.3f} | detections={detections['count']}"
                )
                rms_list.clear()
                peak_list.clear()
                max_score_sec["val"] = 0.0
            time.sleep(0.05)

    wake.stop()
    print(f"\nDONE | overall_max={overall_max['val']:.3f} | total_detections={detections['count']}")


if __name__ == "__main__":
    main()
