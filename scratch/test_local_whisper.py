import sys
from pathlib import Path
_cwd = Path.cwd()
sys.path.insert(0, str(_cwd.parent))
if 'jarvis' not in sys.modules:
    sys.modules['jarvis'] = __import__(_cwd.name)

from jarvis.voice.stt import OpenaiWhisperSTT
import numpy as np

print("Initializing OpenaiWhisperSTT(model_size='tiny', device='cpu')...")
stt = OpenaiWhisperSTT(model_size='tiny', device='cpu')
print("Initialized successfully!")

# Test transcribing 1 second of silence
pcm = np.zeros(16000, dtype=np.int16).tobytes()
res = stt.transcribe(pcm, 16000)
print("Transcription result:", res)
