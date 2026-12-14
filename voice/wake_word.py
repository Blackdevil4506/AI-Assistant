"""
jarvis/voice/wake_word.py
─────────────────────────
Wake word detection with two engine options:

  PorcupineEngine    — Primary. Picovoice Porcupine, highest accuracy.
                       Built-in keyword: "jarvis" (no files needed).
                       Custom keywords ("hey jarvis", "jarvis daddys home")
                       → generate .ppn files free at console.picovoice.ai

  OpenWakeWordEngine — Fallback / no-API-key option. Open source, ONNX.
                       Available models: hey_mycroft, alexa, hey_rhasspy, ok_nabu
                       NOTE: does not have a native "jarvis" model.

  build_wake_engine(cfg) → correct engine based on config.

How keyword resolution works in PorcupineEngine
───────────────────────────────────────────────
1. If a keyword string is in PORCUPINE_BUILTIN_KEYWORDS → use built-in model.
2. Otherwise → look for a matching .ppn file in cfg.wake_custom_ppn_dir.
   File name pattern: {keyword_slug}_windows.ppn  (underscores, lowercase)
   e.g.  "hey jarvis"          → hey_jarvis_windows.ppn
         "jarvis daddys home"  → jarvis_daddys_home_windows.ppn
"""
from __future__ import annotations

import logging
import struct
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

import numpy as np

logger = logging.getLogger(__name__)


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass
class WakeResult:
    keyword:          str
    score:            float
    timestamp:        float  # monotonic clock
    invocation_class: str = "NORMAL_WAKE"  # "NORMAL_WAKE" | "FULL_PRESENCE_WAKE" | "STAND_DOWN"


def classify_invocation(
    keyword_or_text: str,
    normal_phrases: Optional[List[str]] = None,
    full_presence_phrases: Optional[List[str]] = None,
    stand_down_phrases: Optional[List[str]] = None,
    exit_phrases: Optional[List[str]] = None,
) -> str:
    """
    Classifies a wake phrase or transcript into NORMAL_WAKE, FULL_PRESENCE_WAKE, or STAND_DOWN.
    Uses clean lowercased string matching without requiring rigid formatting.
    """
    cleaned = keyword_or_text.lower().replace("'", "").replace(",", "").strip()
    
    # Defaults if not provided
    effective_exits = stand_down_phrases or exit_phrases or [
        "jarvis stand down", "stand down", "jarvis go back", "go back", "jarvis return to normal", "return to normal", "exit fullscreen"
    ]
    stand_down = [p.lower().replace("'", "").replace(",", "").strip() for p in effective_exits]
    
    full_presence = [p.lower().replace("'", "").replace(",", "").strip() for p in (full_presence_phrases or [
        "jarvis dads home", "jarvis dad is home", "jarvis im back", "jarvis i am back", "dads home", "dad is home", "im back", "i am back"
    ])]

    # 1. Stand-down takes precedence
    if any(sd in cleaned for sd in stand_down):
        return "STAND_DOWN"

    # 2. Full-presence / arrival
    if any(fp in cleaned for fp in full_presence):
        return "FULL_PRESENCE_WAKE"

    # 3. Default to Normal wake
    return "NORMAL_WAKE"


# ── Abstract base ──────────────────────────────────────────────────────────────

class WakeWordEngine(ABC):
    """Common interface for all wake-word backends."""

    @abstractmethod
    def start(self, on_detect: Callable[[WakeResult], None]) -> None:
        """Initialise the model and register the detection callback."""
        ...

    @abstractmethod
    def process_audio(self, pcm: bytes) -> Optional[WakeResult]:
        """
        Feed one chunk of 16-bit PCM audio.
        Called on every audio frame while in IDLE state.
        Returns a WakeResult if triggered, else None.
        Side-effect: also calls on_detect if triggered.
        """
        ...

    @abstractmethod
    def stop(self) -> None:
        """Release model resources."""
        ...


# ── Porcupine engine ──────────────────────────────────────────────────────────

class PorcupineEngine(WakeWordEngine):
    """
    Picovoice Porcupine wake-word engine.

    Free tier: unlimited detections, requires a free access key.
    Get yours at: https://console.picovoice.ai/

    Built-in keywords (no .ppn file required):
        americano, blueberry, bumblebee, computer, grapefruit, grasshopper,
        hey barista, hey google, hey siri, jarvis ✓, ok google, picovoice,
        porcupine, terminator
    """

    PORCUPINE_BUILTIN_KEYWORDS = {
        "americano", "blueberry", "bumblebee", "computer", "grapefruit",
        "grasshopper", "hey barista", "hey google", "hey siri", "jarvis",
        "ok google", "picovoice", "porcupine", "terminator",
    }

    def __init__(
        self,
        access_key:       str,
        keywords:         List[str],
        ppn_dir:          Path,
        sensitivities:    Optional[List[float]] = None,
    ) -> None:
        self._access_key   = access_key
        self._keywords     = keywords
        self._ppn_dir      = ppn_dir
        self._sensitivities = sensitivities or [0.7] * len(keywords)
        self._porcupine    = None
        self._frame_length = 512
        self._on_detect:   Optional[Callable] = None

    def start(self, on_detect: Callable[[WakeResult], None]) -> None:
        import pvporcupine  # type: ignore

        self._on_detect = on_detect

        builtin_kws: List[str] = []
        custom_paths: List[str] = []
        custom_sensitivities: List[float] = []
        builtin_sensitivities: List[float] = []

        for i, kw in enumerate(self._keywords):
            sensitivity = self._sensitivities[i] if i < len(self._sensitivities) else 0.7

            if kw.lower() in self.PORCUPINE_BUILTIN_KEYWORDS:
                builtin_kws.append(kw.lower())
                builtin_sensitivities.append(sensitivity)
            else:
                # Look for matching .ppn file
                slug = kw.lower().replace(" ", "_").replace("'", "")
                ppn = self._ppn_dir / f"{slug}_windows.ppn"
                if ppn.exists():
                    custom_paths.append(str(ppn))
                    custom_sensitivities.append(sensitivity)
                    logger.info(f"Loaded custom wake word: '{kw}' from {ppn.name}")
                else:
                    logger.warning(
                        f"No .ppn file found for '{kw}' at {ppn}. "
                        f"Generate one at console.picovoice.ai and place it in "
                        f"{self._ppn_dir}"
                    )

        kwargs: dict = {"access_key": self._access_key}

        if builtin_kws:
            kwargs["keywords"]     = builtin_kws
            kwargs["sensitivities"] = builtin_sensitivities
        if custom_paths:
            kwargs.setdefault("keyword_paths", [])
            kwargs["keyword_paths"].extend(custom_paths)
            kwargs.setdefault("sensitivities", [])
            kwargs["sensitivities"].extend(custom_sensitivities)

        if not builtin_kws and not custom_paths:
            raise RuntimeError(
                "No valid wake words found. Add at least 'jarvis' to wake_words, "
                "or provide .ppn files for custom keywords."
            )

        self._porcupine = pvporcupine.create(**kwargs)
        self._frame_length = self._porcupine.frame_length

        active = builtin_kws + [Path(p).stem.replace("_windows", "") for p in custom_paths]
        logger.info(f"Porcupine started | active keywords: {active}")

    def process_audio(self, pcm: bytes) -> Optional[WakeResult]:
        if self._porcupine is None:
            return None

        # Porcupine requires exactly frame_length int16 samples
        expected = self._frame_length * 2  # bytes
        if len(pcm) < expected:
            return None

        frame = struct.unpack_from(f"{self._frame_length}h", pcm)
        idx   = self._porcupine.process(frame)

        if idx >= 0:
            kw = self._keywords[idx] if idx < len(self._keywords) else f"keyword_{idx}"
            result = WakeResult(keyword=kw, score=1.0, timestamp=time.monotonic())
            if self._on_detect:
                self._on_detect(result)
            return result
        return None

    def stop(self) -> None:
        if self._porcupine:
            self._porcupine.delete()
            self._porcupine = None
        logger.info("Porcupine stopped")


# ── OpenWakeWord engine ───────────────────────────────────────────────────────

class OpenWakeWordEngine(WakeWordEngine):
    """
    Open-source wake-word engine using ONNX models.
    No API key required.

    Available pre-trained models:
        hey_mycroft, alexa, hey_rhasspy, ok_nabu, timer

    Note: OpenWakeWord processes 1280-sample frames (80 ms @ 16 kHz).
    We internally buffer 512-sample chunks to produce the right frame size.
    """

    OWW_FRAME_SIZE = 1280  # samples per OWW frame

    def __init__(self, model_names: List[str], threshold: float = 0.6) -> None:
        self._model_names = model_names
        self._threshold   = threshold
        self._model       = None
        self._buf: List[np.ndarray] = []
        self._buf_size = 0
        self._on_detect: Optional[Callable] = None

    def start(self, on_detect: Callable[[WakeResult], None]) -> None:
        from openwakeword.model import Model  # type: ignore
        self._on_detect = on_detect
        self._model = Model(
            wakeword_models=self._model_names,
            inference_framework="onnx",
        )
        logger.info(f"OpenWakeWord started | models: {self._model_names}")

    def process_audio(self, pcm: bytes) -> Optional[WakeResult]:
        if self._model is None:
            return None

        chunk = np.frombuffer(pcm, dtype=np.int16)
        self._buf.append(chunk)
        self._buf_size += len(chunk)

        # Only predict when we have a full OWW frame
        if self._buf_size < self.OWW_FRAME_SIZE:
            return None

        combined = np.concatenate(self._buf)
        frame = combined[: self.OWW_FRAME_SIZE]
        rem = combined[self.OWW_FRAME_SIZE :]
        self._buf = [rem] if len(rem) > 0 else []
        self._buf_size = len(rem)

        preds = self._model.predict(frame)

        for name, score in preds.items():
            if score >= self._threshold:
                result = WakeResult(keyword=name, score=float(score), timestamp=time.monotonic())
                if self._on_detect:
                    self._on_detect(result)
                return result
        return None

    def stop(self) -> None:
        self._model = None
        logger.info("OpenWakeWord stopped")


class NullWakeWordEngine(WakeWordEngine):
    """No-op wake word engine when no external library is available."""

    def __init__(self) -> None:
        self._on_detect: Optional[Callable[[WakeResult], None]] = None

    def start(self, on_detect: Callable[[WakeResult], None]) -> None:
        self._on_detect = on_detect

    def process_audio(self, pcm: bytes) -> Optional[WakeResult]:
        return None

    def stop(self) -> None:
        pass


# ── Factory ───────────────────────────────────────────────────────────────────

def build_wake_engine(cfg) -> WakeWordEngine:
    """
    Create the appropriate wake-word engine from config.

    Decision tree:
      1. 'porcupine' + access key present  → PorcupineEngine (recommended)
      2. 'openwakeword'                    → OpenWakeWordEngine
      3. 'hybrid'                          → PorcupineEngine with OWW as hot-spare
                                             (future: run both and pick first)
      4. No key / fallback                 → OpenWakeWordEngine or NullWakeWordEngine
    """
    if cfg.wake_engine in ("porcupine", "hybrid") and cfg.porcupine_access_key:
        try:
            return PorcupineEngine(
                access_key  = cfg.porcupine_access_key,
                keywords    = cfg.wake_words,
                ppn_dir     = cfg.wake_custom_ppn_dir,
                sensitivities = [cfg.wake_sensitivity] * len(cfg.wake_words),
            )
        except Exception as exc:
            logger.warning(f"Porcupine initialisation failed: {exc}")

    try:
        import openwakeword
        if cfg.wake_engine in ("openwakeword", "oww"):
            return OpenWakeWordEngine(
                model_names = cfg.wake_words,
                threshold   = cfg.wake_sensitivity,
            )
        return OpenWakeWordEngine(model_names=["hey_mycroft"], threshold=0.6)
    except ImportError:
        logger.warning(
            "Neither Porcupine nor OpenWakeWord is installed. "
            "Wake word detection will be disabled (manual trigger / follow-up only)."
        )
        return NullWakeWordEngine()
