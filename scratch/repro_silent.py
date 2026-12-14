import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS

import asyncio
import io
from unittest.mock import AsyncMock, MagicMock, patch
import numpy as np
from scipy.io import wavfile

from jarvis.agent.cognitive_stream import CognitiveStreamSession
from jarvis.core.config import get_config
from jarvis.core.events import EventBus
from jarvis.voice.pipeline import PipelineState, VoicePipeline


class FakeStream:
    writes = []

    def __init__(self, *a, **kw):
        pass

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


class FakeTTS:
    def __init__(self):
        t = np.linspace(0, 0.3, int(24000 * 0.3), dtype=np.float32)
        pcm16 = (0.1 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
        buf = io.BytesIO()
        wavfile.write(buf, 24000, pcm16)
        self._wav = buf.getvalue()

    async def synthesize(self, text: str, **kwargs) -> bytes:
        return self._wav

    def synthesize_sync(self, text: str, **kwargs) -> bytes:
        return self._wav


async def main():
    cfg = get_config()
    bus = EventBus()

    with patch("sounddevice.OutputStream", FakeStream):
        vp = VoicePipeline(cfg=cfg, bus=bus)
        vp._tts = FakeTTS()
        vp._loop = asyncio.get_running_loop()

        # (a) fresh pipeline _do_speak
        FakeStream.writes.clear()
        await vp._do_speak("Hello there.")
        print(f"(a) writes={len(FakeStream.writes)} state={vp._ctx.state.value} flag={vp._playback._interrupt_flag.is_set()}")

        # (b) interrupt then _do_speak
        FakeStream.writes.clear()
        vp.interrupt()
        await vp._do_speak("Hello there.")
        print(f"(b) writes={len(FakeStream.writes)} state={vp._ctx.state.value} flag={vp._playback._interrupt_flag.is_set()}")

        # (c) interrupt then _do_streaming_thinking
        FakeStream.writes.clear()
        vp.interrupt()

        class FakeAgent:
            async def handle_stream(self, transcript, transcript_ts=None):
                s = CognitiveStreamSession(turn_id="t1", bus=bus)
                await s.process_response_string("Hello there.")
                return s

        await vp._do_streaming_thinking(FakeAgent(), "hi")
        print(f"(c) writes={len(FakeStream.writes)} state={vp._ctx.state.value} flag={vp._playback._interrupt_flag.is_set()}")


if __name__ == "__main__":
    asyncio.run(main())
