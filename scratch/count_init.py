"""Count VoicePipeline, InputStream, WhisperModel, and OpenWakeWord Model inits + VRAM."""
from __future__ import annotations

import os
import sys
import time
import asyncio
import logging
import subprocess
import traceback
import importlib.util
from dotenv import load_dotenv

load_dotenv(".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

spec = importlib.util.spec_from_file_location("jarvis", "__init__.py", submodule_search_locations=[os.getcwd()])
mod = importlib.util.module_from_spec(spec)
sys.modules["jarvis"] = mod
spec.loader.exec_module(mod)

import sounddevice as sd
import faster_whisper
import openwakeword.model
from jarvis.voice.pipeline import VoicePipeline

counts = {"VoicePipeline": 0, "InputStream": 0, "WhisperModel": 0, "OpenWakeWord": 0}

_orig_vp = VoicePipeline.__init__
def _wrap_vp(self, *a, **kw):
    counts["VoicePipeline"] += 1
    print(f"[COUNT] VoicePipeline #{counts['VoicePipeline']} from {traceback.extract_stack(limit=3)[-2].filename}:{traceback.extract_stack(limit=3)[-2].lineno}")
    return _orig_vp(self, *a, **kw)
VoicePipeline.__init__ = _wrap_vp

_orig_is = sd.InputStream.__init__
def _wrap_is(self, *a, **kw):
    counts["InputStream"] += 1
    print(f"[COUNT] InputStream #{counts['InputStream']} device={kw.get('device')}")
    return _orig_is(self, *a, **kw)
sd.InputStream.__init__ = _wrap_is

_orig_wm = faster_whisper.WhisperModel.__init__
def _wrap_wm(self, *a, **kw):
    counts["WhisperModel"] += 1
    print(f"[COUNT] WhisperModel #{counts['WhisperModel']} device={kw.get('device')}")
    return _orig_wm(self, *a, **kw)
faster_whisper.WhisperModel.__init__ = _wrap_wm

_orig_oww = openwakeword.model.Model.__init__
def _wrap_oww(self, *a, **kw):
    counts["OpenWakeWord"] += 1
    print(f"[COUNT] OpenWakeWord #{counts['OpenWakeWord']}")
    return _orig_oww(self, *a, **kw)
openwakeword.model.Model.__init__ = _wrap_oww

from jarvis.runtime.launcher import JARVISLauncher

async def main():
    l = JARVISLauncher()
    task = asyncio.create_task(l._run_async())
    await asyncio.sleep(10.0)
    print("COUNTS:", counts)
    print(subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv"], text=True).strip())
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

asyncio.run(main())
