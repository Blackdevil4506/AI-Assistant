import soundfile as sf
import numpy as np
from openwakeword.model import Model

audio, sr = sf.read("scratch/mic_check.wav", dtype="int16")
oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
max_score = 0.0
chunk = 1280
for i in range(0, len(audio), chunk):
    frame = audio[i:i + chunk]
    if len(frame) < chunk:
        frame = np.pad(frame, (0, chunk - len(frame)))
    preds = oww.predict(frame)
    for k, v in preds.items():
        if v > max_score:
            max_score = float(v)
print(f"max_score={max_score:.4f}")
