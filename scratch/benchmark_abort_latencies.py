import time
import sounddevice as sd
import numpy as np

def measure(name, device, blocksize, sr):
    print(f"\n--- {name} (dev={device}, bs={blocksize}, sr={sr}) ---")
    t = np.linspace(0, 3, sr * 3, endpoint=False)
    samples = (np.sin(2 * np.pi * 440 * t) * 0.2).astype(np.float32).reshape(-1, 1)

    latencies = []
    stream = sd.OutputStream(
        samplerate=sr,
        channels=1,
        dtype='float32',
        device=device,
        blocksize=blocksize,
    )
    stream.start()

    for trial in range(10):
        # write 0.2s of audio
        stream.write(samples[:sr // 5])
        time.sleep(0.02)
        
        t_req = time.monotonic()
        # Abort halts the stream immediately without draining buffers
        stream.abort()
        t_abort = time.monotonic()
        stream.start() # restart for next trial
        lat_ms = (t_abort - t_req) * 1000.0
        latencies.append(lat_ms)

    stream.stop()
    stream.close()

    print(f"Min: {min(latencies):.2f} ms")
    print(f"Median: {np.median(latencies):.2f} ms")
    print(f"P95: {np.percentile(latencies, 95):.2f} ms")
    print(f"Max: {max(latencies):.2f} ms")

try:
    measure("MME", 3, 512, 16000)
except Exception as e:
    print("MME failed:", e)

try:
    measure("DirectSound", 7, 512, 16000)
except Exception as e:
    print("DirectSound failed:", e)

try:
    measure("WASAPI (48kHz)", 8, 480, 48000)
except Exception as e:
    print("WASAPI failed:", e)
