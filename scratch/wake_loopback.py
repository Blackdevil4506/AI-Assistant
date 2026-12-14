import os, sys, asyncio, importlib.util, traceback
from dotenv import load_dotenv
load_dotenv(".env")

spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
mod = importlib.util.module_from_spec(spec); sys.modules["jarvis"] = mod; spec.loader.exec_module(mod)

import numpy as np
from openwakeword.model import Model
from jarvis.core.config import get_config
from jarvis.voice.tts import build_tts_engine
from jarvis.voice.audio_utils import decode_audio

async def main():
    cfg = get_config()
    tts = build_tts_engine(cfg)
    raw = await tts.synthesize("Hey Jarvis")
    try:
        pcm, sr = decode_audio(raw)
        if pcm.ndim > 1:
            pcm = pcm[:, 0]
        if sr != 16000:
            from scipy.signal import resample
            pcm = resample(pcm, int(len(pcm) * 16000 / sr))
            sr = 16000
        if pcm.dtype != np.int16:
            pcm_i16 = (np.clip(pcm, -1.0, 1.0) * 32767).astype(np.int16)
        else:
            pcm_i16 = pcm
    except Exception:
        traceback.print_exc()
        return

    pad = np.zeros(16000, dtype=np.int16)
    audio = np.concatenate([pad, pcm_i16, pad])
    oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    max_score = 0.0
    max_t = 0.0
    chunk = 1280
    for idx, i in enumerate(range(0, len(audio), chunk)):
        frame = audio[i:i + chunk]
        if len(frame) < chunk:
            frame = np.pad(frame, (0, chunk - len(frame)))
        preds = oww.predict(frame)
        t_s = i / 16000.0
        for v in preds.values():
            fv = float(v)
            if fv > 0.05:
                print(f"frame={idx} t={t_s:.2f}s score={fv:.4f}")
            if fv > max_score:
                max_score = fv
                max_t = t_s
    print(f"max_score={max_score:.4f} at t={max_t:.2f}s")

asyncio.run(main())
