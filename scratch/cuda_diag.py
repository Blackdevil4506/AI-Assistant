import time, traceback
from faster_whisper import WhisperModel

for dev, ctype in [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")]:
    print(f"=== ({dev}, {ctype}) ===")
    t0 = time.monotonic()
    try:
        m = WhisperModel("medium", device=dev, compute_type=ctype, local_files_only=True)
        print(f"SUCCESS in {time.monotonic() - t0:.2f}s")
        del m
    except Exception:
        traceback.print_exc()
