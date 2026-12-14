import os, sys, time, asyncio, importlib.util
from dotenv import load_dotenv
load_dotenv(".env")

spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
mod = importlib.util.module_from_spec(spec); sys.modules["jarvis"] = mod; spec.loader.exec_module(mod)

from jarvis.core.config import get_config
from jarvis.voice.tts import build_tts_engine

async def main():
    cfg = get_config()
    tts = build_tts_engine(cfg)
    t0 = time.monotonic()
    audio = await tts.synthesize("Systems online, sir.")
    dt = time.monotonic() - t0
    print(f"tts_engine={type(tts).__name__} bytes={len(audio)} elapsed_s={dt:.2f}")

asyncio.run(main())
