import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS

import asyncio
import io
from unittest.mock import patch
import numpy as np
from scipy.io import wavfile

from jarvis.voice.synthesis_pool import SpeechSynthesisWorkerPool
from jarvis.voice.audio_playback import InterruptiblePlayback


class FakeTTS:
    def __init__(self):
        t = np.linspace(0, 0.3, int(24000 * 0.3), dtype=np.float32)
        pcm16 = (0.1 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
        buf = io.BytesIO()
        wavfile.write(buf, 24000, pcm16)
        self._wav = buf.getvalue()

    def synthesize_sync(self, text: str) -> bytes:
        return self._wav

    async def synthesize(self, text: str) -> bytes:
        return self._wav


class FakeStream:
    writes = []
    total_samples = 0

    def __init__(self, *a, **kw):
        pass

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

    pool = SpeechSynthesisWorkerPool(tts_engine=FakeTTS(), max_workers=2)
    with patch("sounddevice.OutputStream", FakeStream):
        await pool.start()
        await pool.submit_sentence("Sentence one.")
        await pool.submit_sentence("Sentence two.")
        await pool.finish_input()

        pb = InterruptiblePlayback()
        ret = await pb.play_stream_chunks(pool.stream_audio_chunks())
        await pool.stop()

    print(f"FAKE_CHAIN | ret={ret} writes={len(FakeStream.writes)} total_samples={FakeStream.total_samples}")


if __name__ == "__main__":
    asyncio.run(main())
