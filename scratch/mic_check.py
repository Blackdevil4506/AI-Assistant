import sounddevice as sd
import soundfile as sf
import numpy as np

print("SPEAK NOW", flush=True)
audio = sd.rec(int(4 * 16000), samplerate=16000, channels=1, dtype="int16")
sd.wait()
arr = audio.flatten().astype(np.float32) / 32768.0
peak = float(np.max(np.abs(arr)))
rms = float(np.sqrt(np.mean(arr ** 2)))
print(f"peak={peak:.4f} rms={rms:.4f}")
sf.write("scratch/mic_check.wav", audio, 16000)
print("saved scratch/mic_check.wav")
