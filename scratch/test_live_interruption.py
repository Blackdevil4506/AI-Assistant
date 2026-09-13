import asyncio
import time
import sounddevice as sd
import numpy as np
import sys
from pathlib import Path
_cwd = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_cwd.parent))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.voice.audio_playback import InterruptiblePlayback

async def run_measurement():
    playback = InterruptiblePlayback()
    sr = 16000
    
    async def infinite_chunks():
        t = np.linspace(0, 1, sr, endpoint=False)
        chunk = (np.sin(2 * np.pi * 440 * t) * 0.2).astype(np.float32)
        while True:
            yield (chunk, sr)
            await asyncio.sleep(0.01)

    latencies = []
    for trial in range(5):
        task = asyncio.create_task(playback.play_stream_chunks(infinite_chunks()))
        # wait until it's actively playing
        while not playback.is_playing or playback._active_stream is None:
            await asyncio.sleep(0.005)
        
        await asyncio.sleep(0.05) # playing audio through device
        
        t_detect = time.monotonic()
        lat = playback.interrupt(t_detect=t_detect)
        await task
        latencies.append(lat)
        print(f"Trial {trial}: interrupt() returned {lat:.3f} ms, req_to_stop={playback.last_interrupt_latency_ms:.3f} ms")
        await asyncio.sleep(0.05)

    print(f"\nResults across {len(latencies)} live trials:")
    print(f"Min: {min(latencies):.2f} ms")
    print(f"Median: {np.median(latencies):.2f} ms")
    print(f"P95: {np.percentile(latencies, 95):.2f} ms")
    print(f"Max: {max(latencies):.2f} ms")

if __name__ == "__main__":
    asyncio.run(run_measurement())
