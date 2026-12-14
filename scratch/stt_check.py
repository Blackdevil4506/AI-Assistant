import os, sys, time, asyncio, importlib.util
from dotenv import load_dotenv
load_dotenv(".env")

spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
mod = importlib.util.module_from_spec(spec); sys.modules["jarvis"] = mod; spec.loader.exec_module(mod)

import soundfile as sf
from jarvis.core.config import get_config
from jarvis.voice.stt import build_stt_engine

async def main():
    cfg = get_config()
    stt = build_stt_engine(cfg)
    audio, sr = sf.read("scratch/mic_check.wav", dtype="float32")
    t0 = time.monotonic()
    res = stt.transcribe(audio, sample_rate=sr)
    dt = time.monotonic() - t0
    print(f"transcript={res.text!r} elapsed_s={dt:.2f}")

asyncio.run(main())
