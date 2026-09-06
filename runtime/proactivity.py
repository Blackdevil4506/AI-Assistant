"""
jarvis/runtime/proactivity.py
─────────────────────────────
ProactivityEngine — Context-aware, importance-filtered proactive intelligence.

Inputs:
  • System telemetry events (battery, RAM, disk, network, USB)
  • Activity & notification events (toasts, emails, messages)
  • Mission state transitions
  • Current user activity mode (NORMAL, CODING, GAMING, STUDYING, PRESENTATION, IDLE)

Importance Levels:
  • LOW       - Discard or log silently
  • NORMAL    - Deliver as subtle HUD feed item (no voice interruption)
  • IMPORTANT - Spoken aloud ONLY if not in quiet/meeting/presentation mode
  • CRITICAL  - Always alerts (both HUD and spoken) unless in full silent emergency lock

Interruption Policy:
  • Respects user activity context (e.g. zero spoken interruptions during PRESENTATION or GAMING)
  • Respects quiet / whisper / no-speaking mode
  • Dispatches spoken proactive announcements via VoicePipeline.speak()
"""
from __future__ import annotations

import asyncio
import logging
import time
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Enums ─────────────────────────────────────────────────────────────────────

class EventImportance(str, Enum):
    LOW       = "LOW"
    NORMAL    = "NORMAL"
    IMPORTANT = "IMPORTANT"
    CRITICAL  = "CRITICAL"


class UserActivityContext(str, Enum):
    NORMAL       = "NORMAL"
    CODING       = "CODING"
    GAMING       = "GAMING"
    STUDYING     = "STUDYING"
    PRESENTATION = "PRESENTATION"
    IDLE         = "IDLE"


# ── Proactivity Engine ────────────────────────────────────────────────────────

class ProactivityEngine(ServiceModule):
    """
    Subscribes to EventBus events, filters noise according to user context
    and importance rating, and triggers HUD updates or spoken voice announcements.
    """

    name       = "proactivity_engine"
    depends_on = ["event_bus"]

    def __init__(
        self,
        bus,
        voice_pipeline = None,
        default_context: UserActivityContext = UserActivityContext.NORMAL,
        quiet_mode: bool = False,
    ) -> None:
        self._bus            = bus
        self._voice_pipeline = voice_pipeline
        self._context        = default_context
        self._quiet_mode     = quiet_mode
        self._running        = False

        # History of generated proactive alerts for inspection / HUD
        self._alerts_history: List[Dict[str, Any]] = []

    def set_user_context(self, context: UserActivityContext) -> None:
        old = self._context
        self._context = context
        logger.info(f"Proactivity context shifted: {old.value} -> {context.value}")

    def set_quiet_mode(self, enabled: bool) -> None:
        self._quiet_mode = enabled
        logger.info(f"Proactivity quiet mode: {enabled}")

    @property
    def current_context(self) -> UserActivityContext:
        return self._context

    @property
    def is_quiet_mode(self) -> bool:
        return self._quiet_mode

    # ── ServiceModule Lifecycle ───────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        self._subscribe_events()
        logger.info("ProactivityEngine started.")

    async def stop(self) -> None:
        self._running = False
        logger.info("ProactivityEngine stopped.")

    async def health(self) -> HealthReport:
        return HealthReport(
            name       = self.name,
            phase      = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy    = self._running,
            message    = f"Context: {self._context.value} | Quiet: {self._quiet_mode} | Alerts: {len(self._alerts_history)}",
            details    = {
                "context": self._context.value,
                "quiet_mode": self._quiet_mode,
                "alerts_count": len(self._alerts_history),
            }
        )

    # ── Event Subscriptions ───────────────────────────────────────────────────

    def _subscribe_events(self) -> None:
        # 1. System health alerts
        @self._bus.on("system.battery.low")
        async def _on_batt_low(message: str = "", **_):
            await self.process_signal(
                title      = "Battery Critical",
                message    = message,
                importance = EventImportance.CRITICAL,
                category   = "hardware",
            )

        @self._bus.on("system.ram.high")
        async def _on_ram_high(message: str = "", **_):
            await self.process_signal(
                title      = "High Memory Load",
                message    = message,
                importance = EventImportance.IMPORTANT,
                category   = "hardware",
            )

        @self._bus.on("system.disk.low")
        async def _on_disk_low(message: str = "", **_):
            await self.process_signal(
                title      = "Low Disk Space",
                message    = message,
                importance = EventImportance.IMPORTANT,
                category   = "hardware",
            )

        @self._bus.on("system.usb.connected")
        async def _on_usb_in(message: str = "", **_):
            await self.process_signal(
                title      = "External Device Connected",
                message    = message,
                importance = EventImportance.NORMAL,
                category   = "device",
            )

        @self._bus.on("system.network.changed")
        async def _on_net(message: str = "", is_connected: bool = True, **_):
            imp = EventImportance.NORMAL if is_connected else EventImportance.IMPORTANT
            await self.process_signal(
                title      = "Network Status",
                message    = message,
                importance = imp,
                category   = "network",
            )

        # 2. Activity events (toasts, emails, messages)
        @self._bus.on("activity.event")
        async def _on_activity(title: str = "", content: str = "", provider: str = "", **_):
            await self.process_signal(
                title      = title,
                message    = content,
                importance = EventImportance.NORMAL,
                category   = f"activity.{provider}",
            )

        # 3. Persistent Scheduler triggers & daily briefings
        @self._bus.on("scheduler.triggered")
        async def _on_scheduler_trigger(name: str = "", objective: str = "", **_):
            await self.process_signal(
                title      = f"Scheduled Objective: {name}",
                message    = f"Initiating scheduled task '{name}': {objective}, sir.",
                importance = EventImportance.NORMAL,
                category   = "scheduler",
            )

    # ── Signal Processing & Interruption Evaluation ───────────────────────────

    async def process_signal(
        self,
        title: str,
        message: str,
        importance: EventImportance,
        category: str = "general",
    ) -> Dict[str, Any]:
        """
        Evaluates an inbound event against current activity context and interruption policies.
        Decides whether to speak, update HUD, or discard.
        """
        can_speak = self._can_interrupt_with_voice(importance)

        record = {
            "title":      title,
            "message":    message,
            "importance": importance.value,
            "category":   category,
            "spoken":     can_speak,
            "context":    self._context.value,
            "timestamp":  time.time(),
        }
        self._alerts_history.append(record)

        # 1. Always emit HUD visual alert for NORMAL or higher
        if importance in (EventImportance.NORMAL, EventImportance.IMPORTANT, EventImportance.CRITICAL):
            await self._bus.emit(
                "proactivity.alert",
                alert = record,
                title = title,
                message = message,
                importance = importance.value,
            )

        # 2. Speak if allowed by policy
        if can_speak and self._voice_pipeline and hasattr(self._voice_pipeline, "speak"):
            logger.info(f"Proactive spoken announcement: '{message}'")
            try:
                # Trigger TTS via VoicePipeline
                asyncio.create_task(self._voice_pipeline.speak(message))
            except Exception as exc:
                logger.error(f"Failed triggering proactive speech: {exc}")

        return record

    def _can_interrupt_with_voice(self, importance: EventImportance) -> bool:
        """Determines if voice synthesis is permissible under current constraints."""
        # LOW and NORMAL never speak aloud (visual HUD only)
        if importance in (EventImportance.LOW, EventImportance.NORMAL):
            return False

        # In quiet mode, never speak unless CRITICAL
        if self._quiet_mode and importance != EventImportance.CRITICAL:
            return False

        # In PRESENTATION context, never speak (strictly HUD or silent)
        if self._context == UserActivityContext.PRESENTATION:
            return False

        # In GAMING or STUDYING, only CRITICAL alerts can interrupt
        if self._context in (UserActivityContext.GAMING, UserActivityContext.STUDYING):
            return importance == EventImportance.CRITICAL

        # In CODING or NORMAL: IMPORTANT and CRITICAL are spoken
        return True
