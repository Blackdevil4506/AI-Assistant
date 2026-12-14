import os, sys, time, asyncio, importlib.util, traceback
from dotenv import load_dotenv
load_dotenv(".env")

spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
mod = importlib.util.module_from_spec(spec); sys.modules["jarvis"] = mod; spec.loader.exec_module(mod)

import numpy as np
from jarvis.core.config import get_config
from jarvis.voice.tts import build_tts_engine
from jarvis.voice.stt import GroqSTT, FasterWhisperSTT
from jarvis.voice.audio_utils import decode_audio

async def main():
    cfg = get_config()
    tts = build_tts_engine(cfg)
    raw = await tts.synthesize("Testing one two three, what time is it")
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
        audio_f32 = pcm_i16.astype(np.float32) / 32768.0
        print(f"decoded: samples={len(audio_f32)} sr={sr}")
    except Exception:
        traceback.print_exc()
        return

    for label, cls_fn in [
        ("GroqSTT", lambda: GroqSTT(api_key=cfg.groq_api_key, model=cfg.groq_stt_model)),
        ("FasterWhisperSTT", lambda: FasterWhisperSTT(model_size=cfg.local_whisper_model, device=cfg.local_whisper_device, compute_type=cfg.local_whisper_compute_type)),
    ]:
        print(f"=== {label} ===")
        t0 = time.monotonic()
        try:
            eng = cls_fn()
            res = eng.transcribe(audio_f32, sample_rate=16000)
            print(f"transcript={res.text!r} elapsed_s={time.monotonic()-t0:.2f} engine={res.engine}")
        except Exception:
            traceback.print_exc()

asyncio.run(main())
