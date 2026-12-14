import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS

import asyncio
import traceback
from unittest.mock import patch

from jarvis.core.config import get_config
from jarvis.voice.tts import EdgeTTS
from jarvis.voice.synthesis_pool import SpeechSynthesisWorkerPool
from jarvis.voice.audio_playback import InterruptiblePlayback


class FakeStream:
    writes = []
    total_samples = 0
    samplerate = None
    channels = None

    def __init__(self, samplerate=None, channels=None, *a, **kw):
        FakeStream.samplerate = samplerate
        FakeStream.channels = channels

    def start(self):
        pass

    def write(self, data):
        FakeStream.writes.append(len(data))
        FakeStream.total_samples += len(data)

    def stop(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


async def main():
    FakeStream.writes.clear()
    FakeStream.total_samples = 0
    cfg = get_config()
    tts = EdgeTTS(voice=cfg.edge_voice)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)

    try:
        with patch("sounddevice.OutputStream", FakeStream):
            await pool.start()
            await pool.submit_sentence("Systems online, sir.")
            await pool.submit_sentence("All diagnostics are green.")
            await pool.finish_input()

            pb = InterruptiblePlayback()
            ret = await pb.play_stream_chunks(pool.stream_audio_chunks())
            await pool.stop()

        dur = FakeStream.total_samples / FakeStream.samplerate if FakeStream.samplerate else 0.0
        print(
            f"EDGE_CHAIN | ret={ret} sr={FakeStream.samplerate} ch={FakeStream.channels} "
            f"dur={dur:.2f}s writes={len(FakeStream.writes)} total_samples={FakeStream.total_samples}"
        )
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())
