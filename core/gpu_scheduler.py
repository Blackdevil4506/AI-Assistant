"""
jarvis/core/gpu_scheduler.py
─────────────────────────────
Manages the GPU (RTX 3050A 4 GB VRAM) so faster-whisper (STT)
and Ollama / any local LLM never occupy it simultaneously.

Two named slots:
  STT_SLOT — acquired when recording / transcribing user speech
  LLM_SLOT — acquired when running local LLM inference

Any component that needs GPU must request its slot, wait if the
other slot is active, then release immediately after.

Sourced from old codebase gpu_scheduler.py — kept verbatim,
it is production-quality and has no equivalent in the new build.
"""
import asyncio
import logging
import time
from contextlib import asynccontextmanager
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)


class GPUSlot(str, Enum):
    STT = "stt"
    LLM = "llm"


class GPUScheduler:
    """
    Singleton GPU slot manager.

    Usage:
        async with gpu_scheduler.stt_context():
            # faster-whisper transcribes here
        async with gpu_scheduler.llm_context():
            # Ollama / local LLM runs here
    """

    _instance: Optional["GPUScheduler"] = None

    def __new__(cls) -> "GPUScheduler":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialised = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialised:
            return
        self._stt_lock         = asyncio.Lock()
        self._llm_lock         = asyncio.Lock()
        self._active_slot:     Optional[GPUSlot] = None
        self._slot_acquired_at: Optional[float]  = None
        self._initialised      = True
        logger.info("GPU Scheduler initialised.")

    # ── Context managers (preferred API) ─────────────────────────────────

    @asynccontextmanager
    async def stt_context(self):
        """Async context manager for the STT GPU slot."""
        await self._acquire(GPUSlot.STT)
        try:
            yield
        finally:
            await self._release(GPUSlot.STT)

    @asynccontextmanager
    async def llm_context(self):
        """Async context manager for the LLM GPU slot."""
        await self._acquire(GPUSlot.LLM)
        try:
            yield
        finally:
            await self._release(GPUSlot.LLM)

    # ── Acquire / release ─────────────────────────────────────────────────

    async def _acquire(self, slot: GPUSlot) -> None:
        lock       = self._stt_lock if slot == GPUSlot.STT else self._llm_lock
        other_lock = self._llm_lock if slot == GPUSlot.STT else self._stt_lock
        other_name = GPUSlot.LLM    if slot == GPUSlot.STT else GPUSlot.STT

        # Wait for the other slot to be free (max 30 s)
        if other_lock.locked():
            logger.debug(f"GPU: {slot.value} waiting — {other_name.value} slot active.")
            deadline = time.monotonic() + 30
            while other_lock.locked():
                if time.monotonic() > deadline:
                    logger.warning(
                        f"GPU: {slot.value} waited 30 s for {other_name.value} — proceeding."
                    )
                    break
                await asyncio.sleep(0.05)

        await lock.acquire()
        self._active_slot      = slot
        self._slot_acquired_at = time.monotonic()
        logger.debug(f"GPU slot acquired: {slot.value}")

    async def _release(self, slot: GPUSlot) -> None:
        lock = self._stt_lock if slot == GPUSlot.STT else self._llm_lock
        if lock.locked():
            held = (
                time.monotonic() - self._slot_acquired_at
                if self._slot_acquired_at else 0
            )
            lock.release()
            self._active_slot      = None
            self._slot_acquired_at = None
            logger.debug(f"GPU slot released: {slot.value} (held {held:.2f}s)")

    # ── Status ────────────────────────────────────────────────────────────

    @property
    def active_slot(self) -> Optional[GPUSlot]:
        return self._active_slot

    @property
    def is_stt_active(self) -> bool:
        return self._stt_lock.locked()

    @property
    def is_llm_active(self) -> bool:
        return self._llm_lock.locked()

    def status(self) -> dict:
        return {
            "active_slot":      self._active_slot.value if self._active_slot else None,
            "stt_busy":         self.is_stt_active,
            "llm_busy":         self.is_llm_active,
            "held_for_seconds": (
                round(time.monotonic() - self._slot_acquired_at, 2)
                if self._slot_acquired_at else 0
            ),
        }


# Module-level singleton
gpu_scheduler = GPUScheduler()
