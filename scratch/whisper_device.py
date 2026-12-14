import os, sys, logging, importlib.util
from dotenv import load_dotenv
load_dotenv(".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
mod = importlib.util.module_from_spec(spec); sys.modules["jarvis"] = mod; spec.loader.exec_module(mod)

from jarvis.core.config import get_config
from jarvis.voice.stt import build_stt_engine

cfg = get_config()
eng = build_stt_engine(cfg)
print("engine_type:", type(eng).__name__)
local = getattr(eng, "_fallback", eng)
print("local_type:", type(local).__name__, "device:", getattr(local, "_device", None), "compute_type:", getattr(local, "_compute_type", None))
