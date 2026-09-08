"""
jarvis/runtime/daily_rhythm.py
──────────────────────────────
DailyRhythmManager — Subordinate diurnal cycle & activity rhythm coordinator.

Responsibilities:
  • Morning window eligibility (e.g. 06:00 to 11:00)
  • Evening window eligibility (e.g. 18:00 to 22:00)
  • First meaningful workstation-activity detection (unlock / substantial foreground activity)
  • Trivial mouse movement suppression & debouncing (minimum 120s between activity assessments)
  • Persistent daily idempotency (data/daily_rhythm.json) surviving workstation restarts
  • Requesting approved proactive briefing events via ProactivityEngine

Architectural Hierarchy:
  DailyRhythmManager is SUBORDINATE to ProactivityEngine.
  It computes eligibility and detects activity; it submits candidate briefing requests
  to ProactivityEngine for policy, privacy, and delivery arbitration.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from jarvis.reasoning.briefing_synthesizer import BriefingType, SituationalBriefing
from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Windows Lock State Detector ───────────────────────────────────────────────

def is_workstation_locked() -> bool:
    """
    Reliable native Windows desktop lock detector.
    Attempts to open the input desktop with DESKTOP_SWITCHDESKTOP (0x0100) or
    DESKTOP_READOBJECTS (0x0001). If OpenInputDesktop returns NULL or fails,
    the active session is on the secure Winlogon desktop (workstation locked).
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.User32
        h_desk = user32.OpenInputDesktop(0, False, 0x0001)
        if not h_desk:
            return True
        user32.CloseDesktop(h_desk)
        return False
    except Exception as exc:
        logger.debug(f"Lock state check error: {exc}")
        return False


# ── Rhythm Persistence Record ─────────────────────────────────────────────────

@dataclass
class DailyRhythmState:
    current_date:               str                    = "" # "YYYY-MM-DD"
    morning_briefing_delivered: bool                   = False
    morning_delivered_at:       Optional[float]        = None
    evening_summary_delivered:  bool                   = False
    evening_delivered_at:       Optional[float]        = None
    last_meaningful_activity:   float                  = field(default_factory=time.time)
    consecutive_activity_hits:  int                    = 0
    history:                    List[Dict[str, Any]]   = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "current_date":               self.current_date,
            "morning_briefing_delivered": self.morning_briefing_delivered,
            "morning_delivered_at":       self.morning_delivered_at,
            "evening_summary_delivered":  self.evening_summary_delivered,
            "evening_delivered_at":       self.evening_delivered_at,
            "last_meaningful_activity":   self.last_meaningful_activity,
            "consecutive_activity_hits":  self.consecutive_activity_hits,
            "history":                    self.history[-14:], # keep last 14 days
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DailyRhythmState":
        return cls(
            current_date               = data.get("current_date", ""),
            morning_briefing_delivered = bool(data.get("morning_briefing_delivered", False)),
            morning_delivered_at       = data.get("morning_delivered_at"),
            evening_summary_delivered  = bool(data.get("evening_summary_delivered", False)),
            evening_delivered_at       = data.get("evening_delivered_at"),
            last_meaningful_activity   = float(data.get("last_meaningful_activity", time.time())),
            consecutive_activity_hits  = int(data.get("consecutive_activity_hits", 0)),
            history                    = data.get("history", []),
        )


# ── Daily Rhythm Manager ──────────────────────────────────────────────────────

class DailyRhythmManager(ServiceModule):
    """
    Tracks daily circadian cadence and orchestrates briefing delivery triggers.
    Subordinate to ProactivityEngine.
    """

    name       = "daily_rhythm_manager"
    depends_on = ["event_bus", "proactivity_engine"]

    def __init__(
        self,
        bus,
        proactivity_engine,
        state_file: Optional[Path] = None,
        poll_interval_s: float = 30.0,
        morning_start_hour: int = 6,
        morning_end_hour: int = 12,
        evening_start_hour: int = 18,
        evening_end_hour: int = 22,
        activity_debounce_s: float = 60.0,
        morning_window: Optional[Tuple[int, int]] = None,
        evening_window: Optional[Tuple[int, int]] = None,
    ) -> None:
        self._bus                 = bus
        self._proactivity_engine = proactivity_engine
        self._poll_interval_s     = poll_interval_s
        self._morning_window      = morning_window or (morning_start_hour, morning_end_hour)
        self._evening_window      = evening_window or (evening_start_hour, evening_end_hour)
        self._activity_debounce_s = activity_debounce_s

        self._state_file = state_file or (Path(__file__).resolve().parent.parent.parent / "data" / "daily_rhythm.json")
        self._state_file.parent.mkdir(parents=True, exist_ok=True)

        self._state: DailyRhythmState = self._load_state()
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    # ── State Persistence ─────────────────────────────────────────────────────

    def _load_state(self) -> DailyRhythmState:
        today_str = datetime.now().strftime("%Y-%m-%d")
        if self._state_file.exists():
            try:
                data = json.loads(self._state_file.read_text(encoding="utf-8"))
                state = DailyRhythmState.from_dict(data)
                # If day changed, roll over today's state
                if state.current_date != today_str:
                    if state.current_date:
                        # Archive old day
                        state.history.append({
                            "date": state.current_date,
                            "morning": state.morning_briefing_delivered,
                            "evening": state.evening_summary_delivered,
                        })
                    state.current_date = today_str
                    state.morning_briefing_delivered = False
                    state.morning_delivered_at = None
                    state.evening_summary_delivered = False
                    state.evening_delivered_at = None
                    state.consecutive_activity_hits = 0
                return state
            except Exception as exc:
                logger.warning(f"Failed loading daily rhythm state: {exc}. Starting fresh.")

        return DailyRhythmState(current_date=today_str)

    def _save_state(self) -> None:
        try:
            tmp_fd, tmp_path = tempfile.mkstemp(dir=str(self._state_file.parent), prefix="rhythm_tmp_")
            with open(tmp_fd, "w", encoding="utf-8") as f:
                json.dump(self._state.to_dict(), f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self._state_file)
        except Exception as exc:
            logger.error(f"Error saving daily rhythm state: {exc}")

    # ── ServiceModule Lifecycle ───────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        self._subscribe_events()
        self._task = asyncio.create_task(self._cadence_loop(), name="daily_rhythm_loop")
        logger.info(
            f"DailyRhythmManager started. Date: {self._state.current_date} | "
            f"Morning Delivered: {self._state.morning_briefing_delivered} | "
            f"Evening Delivered: {self._state.evening_summary_delivered}"
        )

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        self._save_state()
        logger.info("DailyRhythmManager stopped.")

    async def health(self) -> HealthReport:
        return HealthReport(
            name    = self.name,
            phase   = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy = self._running,
            message = (
                f"Date: {self._state.current_date} | "
                f"Morning: {'DONE' if self._state.morning_briefing_delivered else 'PENDING'} | "
                f"Evening: {'DONE' if self._state.evening_summary_delivered else 'PENDING'}"
            ),
            details = self._state.to_dict(),
        )

    # ── Event Subscriptions ───────────────────────────────────────────────────

    def _subscribe_events(self) -> None:
        @self._bus.on("user.interaction")
        async def _on_user_interaction(**_):
            # Direct speech/command to JARVIS is 100% meaningful interaction
            await self.register_meaningful_activity(source="jarvis_interaction", weight=2)

        @self._bus.on("workstation.unlocked")
        async def _on_unlock(**_):
            await self.register_meaningful_activity(source="session_unlock", weight=2)

        @self._bus.on("scheduler.triggered")
        async def _on_sched_trigger(name: str = "", **_):
            # If persistent scheduler triggers morning/evening slot directly
            if "morning" in name.lower():
                await self.evaluate_and_trigger(BriefingType.MORNING, force_reason="scheduler")
            elif "evening" in name.lower():
                await self.evaluate_and_trigger(BriefingType.EVENING, force_reason="scheduler")

    # ── Activity Assessment ───────────────────────────────────────────────────

    async def register_meaningful_activity(self, source: str = "activity", weight: int = 1) -> None:
        """
        Registers a verified workstation activity event.
        Debounced to avoid rapid multi-firing.
        """
        now = time.time()
        async with self._lock:
            if now - self._state.last_meaningful_activity < self._activity_debounce_s:
                return

            self._state.last_meaningful_activity = now
            self._state.consecutive_activity_hits += weight
            self._save_state()

        logger.debug(f"Meaningful activity registered from {source} (hits={self._state.consecutive_activity_hits})")

        # After meaningful activity, evaluate if morning briefing is due
        hour = datetime.fromtimestamp(now).hour
        if self._morning_window[0] <= hour < self._morning_window[1]:
            if not self._state.morning_briefing_delivered:
                # Check if locked
                if not is_workstation_locked():
                    await self.evaluate_and_trigger(BriefingType.MORNING, force_reason=f"meaningful_activity_{source}")

    # ── Cadence Loop ──────────────────────────────────────────────────────────

    async def _cadence_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self._poll_interval_s)
                if not self._running:
                    break

                now = time.time()
                dt = datetime.fromtimestamp(now)
                today_str = dt.strftime("%Y-%m-%d")

                # 1. Day Rollover check
                if self._state.current_date != today_str:
                    async with self._lock:
                        self._state.history.append({
                            "date": self._state.current_date,
                            "morning": self._state.morning_briefing_delivered,
                            "evening": self._state.evening_summary_delivered,
                        })
                        self._state.current_date = today_str
                        self._state.morning_briefing_delivered = False
                        self._state.morning_delivered_at = None
                        self._state.evening_summary_delivered = False
                        self._state.evening_delivered_at = None
                        self._state.consecutive_activity_hits = 0
                        self._save_state()
                    logger.info(f"DailyRhythm rolled over to new day: {today_str}")

                # 2. Window eligibility evaluations
                hour = dt.hour
                is_locked = is_workstation_locked()

                # Morning Window
                if self._morning_window[0] <= hour < self._morning_window[1]:
                    if not self._state.morning_briefing_delivered and not is_locked:
                        # Require at least one meaningful interaction or substantial foreground activity
                        if self._state.consecutive_activity_hits >= 1:
                            await self.evaluate_and_trigger(BriefingType.MORNING, force_reason="cadence_active")

                # Evening Window
                elif self._evening_window[0] <= hour < self._evening_window[1]:
                    if not self._state.evening_summary_delivered and not is_locked:
                        if self._state.consecutive_activity_hits >= 1:
                            await self.evaluate_and_trigger(BriefingType.EVENING, force_reason="cadence_active")

            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Error in daily rhythm cadence loop: {exc}", exc_info=True)

    # ── Evaluation & ProactivityEngine Request ────────────────────────────────

    async def evaluate_and_trigger(
        self,
        briefing_type: BriefingType,
        force_reason: str = "manual",
        force: bool = False,
    ) -> bool:
        """
        Evaluates eligibility and requests a proactive briefing through ProactivityEngine.
        Returns True if delivered/accepted, False if denied by idempotency or policy.
        """
        async with self._lock:
            now = time.time()
            if not force:
                if briefing_type == BriefingType.MORNING and self._state.morning_briefing_delivered:
                    logger.debug(f"Morning briefing already delivered today ({self._state.current_date}). Skipping.")
                    return False
                if briefing_type == BriefingType.EVENING and self._state.evening_summary_delivered:
                    logger.debug(f"Evening summary already delivered today ({self._state.current_date}). Skipping.")
                    return False

            # Mark delivered in state to guarantee idempotency across tasks
            if briefing_type == BriefingType.MORNING:
                self._state.morning_briefing_delivered = True
                self._state.morning_delivered_at = now
            elif briefing_type == BriefingType.EVENING:
                self._state.evening_summary_delivered = True
                self._state.evening_delivered_at = now
            self._save_state()

        logger.info(f"Triggering {briefing_type.value} briefing (reason: {force_reason}) via ProactivityEngine.")

        # Delegate execution & delivery to ProactivityEngine
        if hasattr(self._proactivity_engine, "dispatch_situational_briefing"):
            res = await self._proactivity_engine.dispatch_situational_briefing(briefing_type=briefing_type)
            return res is not None
        else:
            logger.warning("ProactivityEngine lacks dispatch_situational_briefing method.")
            return False

    # ── Public Queries ────────────────────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        return {
            "date":                       self._state.current_date,
            "morning_delivered":          self._state.morning_briefing_delivered,
            "morning_delivered_at":       self._state.morning_delivered_at,
            "evening_delivered":          self._state.evening_summary_delivered,
            "evening_delivered_at":       self._state.evening_delivered_at,
            "is_locked":                  is_workstation_locked(),
            "consecutive_activity_hits":  self._state.consecutive_activity_hits,
            "last_meaningful_activity":   self._state.last_meaningful_activity,
        }
