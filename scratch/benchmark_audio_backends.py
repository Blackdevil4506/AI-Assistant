import time
import sounddevice as sd
import numpy as np

def test_interruption(api_name, dev_idx, use_callback=False):
    print(f"\n--- Testing API: {api_name}, Device: {dev_idx}, Callback={use_callback} ---")
    sr = 16000
    blocksize = 512 # ~32ms
    t = np.linspace(0, 5, sr * 5, endpoint=False)
    audio = (np.sin(2 * np.pi * 440 * t) * 0.2).astype(np.float32).reshape(-1, 1)

    latencies = []
    for trial in range(5):
        if not use_callback:
            try:
                stream = sd.OutputStream(
                    samplerate=sr,
                    channels=1,
                    dtype='float32',
                    device=dev_idx,
                    blocksize=blocksize,
                )
                stream.start()
            except Exception as e:
                print(f"Failed to open stream: {e}")
                return

            # write 0.5s of audio
            chunk_size = blocksize
            stream.write(audio[:sr//2])
            time.sleep(0.05) # playing
            
            t_req = time.monotonic()
            # Interruption:
            stream.abort()
            stream.close()
            t_done = time.monotonic()
            lat_ms = (t_done - t_req) * 1000.0
            latencies.append(lat_ms)
        else:
            # Callback based
            pos = 0
            stopped = False
            def cb(outdata, frames, time_info, status):
                nonlocal pos, stopped
                if stopped:
                    raise sd.CallbackAbort
                end = min(pos + frames, len(audio))
                chunk = audio[pos:end]
                if len(chunk) < frames:
                    outdata[:len(chunk)] = chunk
                    outdata[len(chunk):] = 0
                else:
                    outdata[:] = chunk
                pos += frames

            try:
                stream = sd.OutputStream(
                    samplerate=sr,
                    channels=1,
                    dtype='float32',
                    device=dev_idx,
                    blocksize=blocksize,
                    callback=cb,
                )
                stream.start()
            except Exception as e:
                print(f"Failed to open callback stream: {e}")
                return

            time.sleep(0.1) # playing
            t_req = time.monotonic()
            stopped = True
            stream.abort()
            stream.close()
            t_done = time.monotonic()
            lat_ms = (t_done - t_req) * 1000.0
            latencies.append(lat_ms)

    print(f"Latencies (ms): min={min(latencies):.2f}, median={np.median(latencies):.2f}, max={max(latencies):.2f}")

test_interruption("MME (default)", 3, use_callback=False)
test_interruption("DirectSound", 7, use_callback=False)
test_interruption("WASAPI", 8, use_callback=False)
test_interruption("WASAPI (callback)", 8, use_callback=True)
