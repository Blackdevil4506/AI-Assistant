import sounddevice as sd
import numpy as np
import time

def test_dsound(dev_idx):
    print(f"Testing DirectSound device {dev_idx}...")
    sr = 16000
    t = np.linspace(0, 1, sr, endpoint=False)
    samples = (np.sin(2 * np.pi * 440 * t) * 0.1).astype(np.float32).reshape(-1, 1)
    samples = np.repeat(samples, 2, axis=1)

    s = sd.OutputStream(
        samplerate=sr,
        channels=2,
        dtype="float32",
        blocksize=512,
        device=dev_idx,
    )
    s.start()
    for _ in range(5):
        s.write(samples[:512])
    time.sleep(0.01)
    t0 = time.monotonic()
    s.abort()
    s.close()
    t1 = time.monotonic()
    print(f"DirectSound abort time: {(t1-t0)*1000.0:.3f} ms")

try:
    # 7 is DirectSound Speakers (2- Realtek(R) Audio)
    test_dsound(7)
except Exception as e:
    print(f"DirectSound failed: {e}")
