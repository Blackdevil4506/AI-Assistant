import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS

import argparse
import asyncio
import traceback
from unittest.mock import patch
import sounddevice as sd
from dotenv import load_dotenv

load_dotenv(pathlib.Path(__file__).resolve().parent.parent / ".env", override=False)

from jarvis.core.config import get_config
from jarvis.voice.tts import build_tts_engine
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.synthesis_pool import SpeechSynthesisWorkerPool


class FakeStream:
    writes = []
    sr = None
    ch = None

    def __init__(self, samplerate=None, channels=None, *a, **kw):
        FakeStream.sr = samplerate
        FakeStream.ch = channels

    def start(self):
        pass

    def write(self, data):
        FakeStream.writes.append(len(data))

    def stop(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true", help="Use fake OutputStream (no speakers)")
    args = parser.parse_args()

    cfg = get_config()
    tts = build_tts_engine(cfg)
    pb = InterruptiblePlayback()

    out_idx = sd.default.device[1]
    dev_info = sd.query_devices(out_idx)
    ha_info = sd.query_hostapis(dev_info["hostapi"])
    print(f"Output device: [{out_idx}] {dev_info['name']} ({ha_info['name']})")

    try:
        pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)
        if args.dry:
            with patch("sounddevice.OutputStream", FakeStream):
                await pool.start()
                await pool.submit_sentence("Systems online, sir.")
                await pool.finish_input()
                ret = await pb.play_stream_chunks(pool.stream_audio_chunks())
                await pool.stop()
            print(f"DRY_OK | engine={type(tts).__name__} ret={ret} sr={FakeStream.sr} ch={FakeStream.ch} writes={len(FakeStream.writes)}")
        else:
            await pool.start()
            await pool.submit_sentence("Systems online, sir.")
            await pool.finish_input()
            ret = await pb.play_stream_chunks(pool.stream_audio_chunks())
            await pool.stop()
            print(f"AUDIBLE_OK | engine={type(tts).__name__} ret={ret}")
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())
