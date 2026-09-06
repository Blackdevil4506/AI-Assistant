"""
jarvis/runtime/scheduler.py
───────────────────────────
Canonical Persistent Scheduler for JARVIS.

Integrates with Phase 7 MissionStore:
  • WHEN: PersistentScheduler computes triggers (ONCE, INTERVAL, CRON) and schedules.
  • WHAT: When triggered, instantiates and checkpoints an actionable canonical Mission
    in MissionStore, submitting it to PlanExecutor.
  • Reboot & Misfire Safe: Persists schedule records to data/schedules/{schedule_id}.json.
    Survives system restart, workstation sleep, and timezone shifts.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from jarvis.core.missions import Mission, MissionStatus, MissionStep, MissionStore, mission_store
from jarvis.reasoning.intent import IntentCategory
from jarvis.reasoning.planner import StepType, TaskPriority
from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Trigger & Misfire Policies ────────────────────────────────────────────────

class TriggerType(str, Enum):
    ONCE     = "ONCE"       # Fires at a single target timestamp
    INTERVAL = "INTERVAL"   # Fires every N seconds
    CRON     = "CRON"       # Fires on minute/hour/day matching


class MisfirePolicy(str, Enum):
    RUN_ONCE = "RUN_ONCE"   # If missed during reboot/sleep within threshold, execute once on startup
    SKIP     = "SKIP"       # Skip missed execution and advance to next due window


# ── Schedule Record ───────────────────────────────────────────────────────────

@dataclass
class ScheduleRecord:
    schedule_id:    str
    name:           str
    trigger_type:   TriggerType
    objective:      str                                  # Canonical mission objective
    target_time:    Optional[float]      = None          # Epoch for ONCE
    interval_s:     Optional[float]      = None          # Seconds for INTERVAL
    cron_hour:      Optional[int]        = None          # 0-23 for daily recurring
    cron_minute:    Optional[int]        = None          # 0-59
    misfire_policy: MisfirePolicy        = MisfirePolicy.RUN_ONCE
    misfire_thresh_s: float              = 14400.0       # 4-hour max misfire window
    next_fire_at:   Optional[float]      = None
    last_fired_at:  Optional[float]      = None
    is_active:      bool                 = True
    total_runs:     int                  = 0
    mission_steps:  List[Dict[str, Any]] = field(default_factory=list)
    created_at:     float                = field(default_factory=time.time)

    def calculate_next_fire(self, from_time: Optional[float] = None) -> Optional[float]:
        """Calculates next epoch timestamp when this schedule should fire."""
        now = from_time or time.time()

        if self.trigger_type == TriggerType.ONCE:
            if self.target_time and self.target_time > now:
                return self.target_time
            return None

        elif self.trigger_type == TriggerType.INTERVAL:
            if self.interval_s and self.interval_s > 0:
                return now + self.interval_s
            return None

        elif self.trigger_type == TriggerType.CRON:
            # Simple daily cron (e.g. 08:00 morning briefing)
            if self.cron_hour is not None and self.cron_minute is not None:
                dt_now = datetime.fromtimestamp(now)
                target = dt_now.replace(hour=self.cron_hour, minute=self.cron_minute, second=0, microsecond=0)
                if target.timestamp() <= now:
                    # Move to next day
                    import datetime as d_mod
                    target += d_mod.timedelta(days=1)
                return target.timestamp()

        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schedule_id":      self.schedule_id,
            "name":             self.name,
            "trigger_type":     self.trigger_type.value,
            "objective":        self.objective,
            "target_time":      self.target_time,
            "interval_s":       self.interval_s,
            "cron_hour":        self.cron_hour,
            "cron_minute":      self.cron_minute,
            "misfire_policy":   self.misfire_policy.value,
            "misfire_thresh_s": self.misfire_thresh_s,
            "next_fire_at":     self.next_fire_at,
            "last_fired_at":    self.last_fired_at,
            "is_active":        self.is_active,
            "total_runs":       self.total_runs,
            "mission_steps":    self.mission_steps,
            "created_at":       self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ScheduleRecord:
        return cls(
            schedule_id      = data["schedule_id"],
            name             = data["name"],
            trigger_type     = TriggerType(data["trigger_type"]),
            objective        = data["objective"],
            target_time      = data.get("target_time"),
            interval_s       = data.get("interval_s"),
            cron_hour        = data.get("cron_hour"),
            cron_minute      = data.get("cron_minute"),
            misfire_policy   = MisfirePolicy(data.get("misfire_policy", "RUN_ONCE")),
            misfire_thresh_s = data.get("misfire_thresh_s", 14400.0),
            next_fire_at     = data.get("next_fire_at"),
            last_fired_at    = data.get("last_fired_at"),
            is_active        = data.get("is_active", True),
            total_runs       = data.get("total_runs", 0),
            mission_steps    = data.get("mission_steps", []),
            created_at       = data.get("created_at", time.time()),
        )


# ── Persistent Scheduler Service ──────────────────────────────────────────────

class PersistentScheduler(ServiceModule):
    """
    Background scheduler engine.
    Persists schedules to data/schedules/ and dispatches canonical missions.
    """

    name       = "persistent_scheduler"
    depends_on = ["event_bus"]

    def __init__(
        self,
        bus,
        m_store: Optional[MissionStore] = None,
        storage_dir: Optional[Path] = None,
        poll_interval_s: float = 2.0,
    ) -> None:
        self._bus       = bus
        self._m_store   = m_store or mission_store
        self._poll_s    = poll_interval_s
        self._running   = False
        self._task: Optional[asyncio.Task] = None

        if storage_dir is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            self._dir = base_dir / "data" / "schedules"
        else:
            self._dir = Path(storage_dir)

        self._dir.mkdir(parents=True, exist_ok=True)
        self._schedules: Dict[str, ScheduleRecord] = {}
        self._load_all()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load_all(self) -> None:
        for p in self._dir.glob("*.json"):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    rec = ScheduleRecord.from_dict(json.load(f))
                    self._schedules[rec.schedule_id] = rec
            except Exception as exc:
                logger.error(f"Failed loading schedule file {p.name}: {exc}")

    def _save_record(self, record: ScheduleRecord) -> None:
        filepath = self._dir / f"{record.schedule_id}.json"
        data_str = json.dumps(record.to_dict(), indent=2)
        fd, tmp_path = tempfile.mkstemp(dir=self._dir, prefix="tmp_sched_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data_str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, filepath)

    # ── ServiceModule Lifecycle ───────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        await self._recover_on_startup()
        self._task = asyncio.create_task(self._scheduler_loop(), name="scheduler_loop")
        logger.info(f"PersistentScheduler started with {len(self._schedules)} schedule(s).")

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        logger.info("PersistentScheduler stopped.")

    async def health(self) -> HealthReport:
        active_cnt = sum(1 for s in self._schedules.values() if s.is_active)
        return HealthReport(
            name    = self.name,
            phase   = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy = self._running,
            message = f"Active schedules: {active_cnt} / Total: {len(self._schedules)}",
            details = {
                "active_schedules": active_cnt,
                "total_schedules":  len(self._schedules),
            }
        )

    # ── Startup & Misfire Recovery ────────────────────────────────────────────

    async def _recover_on_startup(self) -> None:
        """Inspects schedules after reboot/downtime and executes misfire policies."""
        now = time.time()
        for s in self._schedules.values():
            if not s.is_active:
                continue

            # Check if next_fire was missed during downtime
            if s.next_fire_at and s.next_fire_at <= now:
                elapsed_miss = now - s.next_fire_at
                if s.misfire_policy == MisfirePolicy.RUN_ONCE and elapsed_miss <= s.misfire_thresh_s:
                    logger.info(
                        f"Schedule '{s.name}' misfired {int(elapsed_miss)}s ago during downtime. "
                        f"Executing RUN_ONCE recovery."
                    )
                    await self._trigger_schedule(s)
                else:
                    logger.warning(
                        f"Schedule '{s.name}' misfire elapsed {int(elapsed_miss)}s exceeds threshold. Skipping."
                    )
                    s.next_fire_at = s.calculate_next_fire(from_time=now)
                    self._save_record(s)
            elif s.next_fire_at is None:
                s.next_fire_at = s.calculate_next_fire(from_time=now)
                self._save_record(s)

    # ── Scheduling Engine Loop ────────────────────────────────────────────────

    async def _scheduler_loop(self) -> None:
        while self._running:
            try:
                now = time.time()
                for s in list(self._schedules.values()):
                    if s.is_active and s.next_fire_at and s.next_fire_at <= now:
                        await self._trigger_schedule(s)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Error in scheduler tick: {exc}", exc_info=True)

            try:
                await asyncio.sleep(self._poll_s)
            except asyncio.CancelledError:
                break

    async def _trigger_schedule(self, record: ScheduleRecord) -> None:
        """Instantiates a canonical Mission and emits EventBus alerts."""
        now = time.time()
        record.last_fired_at = now
        record.total_runs += 1

        # Advance next fire
        if record.trigger_type == TriggerType.ONCE:
            record.is_active = False
            record.next_fire_at = None
        else:
            record.next_fire_at = record.calculate_next_fire(from_time=now)

        self._save_record(record)

        # ── MissionStore Convergence ──────────────────────────────────────────
        mission_id = f"msn_sched_{record.schedule_id}_{int(now)}"
        steps = []
        for i, s_data in enumerate(record.mission_steps):
            steps.append(
                MissionStep(
                    step_id    = f"step_{i+1}",
                    title      = s_data.get("title", f"Step {i+1}"),
                    step_type  = StepType.TOOL_CALL,
                    tool_name  = s_data.get("tool_name"),
                    tool_args  = s_data.get("tool_args", {}),
                    depends_on = [f"step_{i}"] if i > 0 else [],
                )
            )

        mission = Mission(
            mission_id      = mission_id,
            objective       = record.objective,
            intent_category = IntentCategory.AUTOMATION,
            priority        = TaskPriority.NORMAL,
            status          = MissionStatus.PENDING,
            steps           = steps,
            metadata        = {"schedule_id": record.schedule_id, "schedule_name": record.name},
        )
        await self._m_store.save(mission)

        logger.info(
            f"Scheduler triggered '{record.name}' -> Created Mission {mission_id} ({len(steps)} steps)"
        )
        await self._bus.emit(
            "scheduler.triggered",
            schedule_id = record.schedule_id,
            name        = record.name,
            mission_id  = mission_id,
            objective   = record.objective,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    async def add_schedule(self, record: ScheduleRecord) -> None:
        if record.next_fire_at is None:
            record.next_fire_at = record.calculate_next_fire()
        self._schedules[record.schedule_id] = record
        self._save_record(record)
        logger.info(f"Registered persistent schedule '{record.name}' (next fire: {record.next_fire_at})")

    async def cancel_schedule(self, schedule_id: str) -> bool:
        if schedule_id in self._schedules:
            self._schedules[schedule_id].is_active = False
            self._save_record(self._schedules[schedule_id])
            logger.info(f"Cancelled schedule {schedule_id}")
            return True
        return False

    def list_schedules(self) -> List[ScheduleRecord]:
        return list(self._schedules.values())
