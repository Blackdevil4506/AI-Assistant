"""
jarvis/ui/presence.py
─────────────────────
Dual-Mode Desktop Presence State Machine for J.A.R.V.I.S. (Phase 10.2.20).

Establishes the canonical state model and transitions for JARVIS's persistent desktop
presence:
  • NORMAL_PRESENCE: Persistent, unobtrusive small HUD.
  • ENTERING_FULL_PRESENCE: Transitory state while expanding to immersive fullscreen.
  • FULL_PRESENCE: Immersive borderless tactical presence on primary display.
  • EXITING_FULL_PRESENCE: Transitory state returning to normal presence.

Invariants:
  1. Backend Authority: Core is authoritative; frontend HUD presentation strictly reflects
     state emitted by PresenceStateManager.
  2. Indefinite Fullscreen: Fullscreen NEVER automatically times out; it remains active
     until an explicit stand-down command or gesture is received.
  3. Safe Recovery: Degrades gracefully if UI disconnected or Tauri window crashes.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


# ── Presence State Enum ────────────────────────────────────────────────────────

class PresenceMode(str, Enum):
    NORMAL_PRESENCE         = "NORMAL_PRESENCE"
    ENTERING_FULL_PRESENCE  = "ENTERING_FULL_PRESENCE"
    FULL_PRESENCE           = "FULL_PRESENCE"
    EXITING_FULL_PRESENCE   = "EXITING_FULL_PRESENCE"


class InvocationClass(str, Enum):
    NORMAL_WAKE        = "NORMAL_WAKE"
    FULL_PRESENCE_WAKE = "FULL_PRESENCE_WAKE"
    STAND_DOWN         = "STAND_DOWN"
    UNKNOWN            = "UNKNOWN"


# ── Presence Snapshot Dataclass ───────────────────────────────────────────────

@dataclass
class PresenceSnapshot:
    mode: PresenceMode = PresenceMode.NORMAL_PRESENCE
    is_fullscreen: bool = False
    last_transition_ts: float = field(default_factory=time.monotonic)
    trigger: str = "initial"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode.value,
            "is_fullscreen": self.is_fullscreen,
            "last_transition_ts": self.last_transition_ts,
            "trigger": self.trigger,
            "metadata": self.metadata,
        }


# ── Presence State Machine ───────────────────────────────────────────────────

class PresenceStateManager:
    """
    Canonical authority for JARVIS Desktop Presence state.
    Bridges voice pipeline wake-word / stand-down directives and UI presentation surface.
    """

    def __init__(self, bus: Optional[Any] = None) -> None:
        self._bus = bus
        self._mode = PresenceMode.NORMAL_PRESENCE
        self._last_transition_ts = time.monotonic()
        self._lock = asyncio.Lock()
        self._transition_listeners: List[Callable[[PresenceMode, PresenceMode, str], None]] = []

    @property
    def mode(self) -> PresenceMode:
        return self._mode

    @property
    def current_mode(self) -> PresenceMode:
        return self._mode

    @property
    def is_fullscreen(self) -> bool:
        return self._mode in (PresenceMode.FULL_PRESENCE, PresenceMode.ENTERING_FULL_PRESENCE)

    def get_snapshot(self) -> PresenceSnapshot:
        return PresenceSnapshot(
            mode=self._mode,
            is_fullscreen=self.is_fullscreen,
            last_transition_ts=self._last_transition_ts,
        )

    def snapshot(self) -> PresenceSnapshot:
        return self.get_snapshot()

    def register_listener(self, cb: Callable[[PresenceMode, PresenceMode, str], None]) -> None:
        self._transition_listeners.append(cb)

    async def transition_to(self, target_mode: PresenceMode, trigger: str = "") -> PresenceSnapshot:
        """
        Idempotent transition to target presence mode.
        Emits 'presence.mode_changed' and 'presence.state' on the canonical EventBus.
        """
        async with self._lock:
            old_mode = self._mode
            if old_mode == target_mode:
                return self.get_snapshot()

            logger.info(f"[Presence] Transition: {old_mode.value} -> {target_mode.value} (trigger='{trigger}')")
            self._mode = target_mode
            self._last_transition_ts = time.monotonic()

            snapshot = PresenceSnapshot(
                mode=self._mode,
                is_fullscreen=self.is_fullscreen,
                last_transition_ts=self._last_transition_ts,
                trigger=trigger,
            )

            # Notify listeners
            for listener in self._transition_listeners:
                try:
                    res = listener(old_mode, target_mode, trigger)
                    if asyncio.iscoroutine(res):
                        asyncio.create_task(res)
                except Exception as exc:
                    logger.debug(f"[Presence] Listener error: {exc}")

            if self._bus:
                try:
                    await self._bus.emit(
                        "presence.mode_changed",
                        old_mode=old_mode.value,
                        new_mode=target_mode.value,
                        is_fullscreen=snapshot.is_fullscreen,
                        trigger=trigger,
                    )
                    await self._bus.emit("presence.state", **snapshot.to_dict())
                except Exception as exc:
                    logger.debug(f"[Presence] Bus emit error: {exc}")

            return snapshot

    async def enter_full_presence(self, trigger: str = "voice_command") -> PresenceSnapshot:
        """Transitions into immersive full-presence."""
        await self.transition_to(PresenceMode.ENTERING_FULL_PRESENCE, trigger=trigger)
        # Settle to FULL_PRESENCE
        return await self.transition_to(PresenceMode.FULL_PRESENCE, trigger=trigger)

    async def exit_full_presence(self, trigger: str = "stand_down") -> PresenceSnapshot:
        """Transitions out of fullscreen back to normal persistent presence."""
        await self.transition_to(PresenceMode.EXITING_FULL_PRESENCE, trigger=trigger)
        # Settle to NORMAL_PRESENCE
        return await self.transition_to(PresenceMode.NORMAL_PRESENCE, trigger=trigger)


# Global singleton
presence_manager = PresenceStateManager()
