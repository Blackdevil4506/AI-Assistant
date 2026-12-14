import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch
import numpy as np

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root.parent))

from jarvis.voice.audio_playback import InterruptiblePlayback


async def _chunks():
    t = np.linspace(0, 0.3, int(24000 * 0.3), dtype=np.float32)
    sine = (0.1 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    for _ in range(2):
        yield (sine, 24000)


async def main():
    writes = []

    class FakeStream:
        def __init__(self, *a, **kw):
            pass
        def start(self):
            pass
        def write(self, data):
            writes.append(len(data))
        def stop(self):
            pass
        def close(self):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    with patch("sounddevice.OutputStream", FakeStream):
        pb = InterruptiblePlayback()

        writes.clear()
        r_a = await pb.play_stream_chunks(_chunks())
        print(f"a) ret={r_a} writes={len(writes)} flag={pb._interrupt_flag.is_set()}")

        pb.interrupt()
        print(f"b) after interrupt() flag={pb._interrupt_flag.is_set()}")
        writes.clear()
        r_b = await pb.play_stream_chunks(_chunks())
        print(f"b) play_stream_chunks ret={r_b} writes={len(writes)} flag={pb._interrupt_flag.is_set()}")


if __name__ == "__main__":
    asyncio.run(main())
