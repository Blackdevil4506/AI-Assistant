"""
jarvis/reasoning/task_queue.py
"""
from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.reasoning.planner import ExecutionPlan
    from jarvis.reasoning.intent import IntentCategory

logger = logging.getLogger(__name__)

_DEFERRED_POLL_INTERVAL_S = 5.0
_DEFAULT_MAX_BACKGROUND   = 2


# ── Enums ─────────────────────────────────────────────────────────────────────

class TaskStatus(str, Enum):
    PENDING   = "PENDING"
    RUNNING   = "RUNNING"
    PAUSED    = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED    = "FAILED"
    CANCELLED = "CANCELLED"
    DEFERRED  = "DEFERRED"   # scheduled_at in the future, not yet eligible


# ── Summary ───────────────────────────────────────────────────────────────────

@dataclass
class TaskSummary:
    task_id:       str
    plan_id:       str
    intent:        str
    priority:      int
    status:        TaskStatus
    enqueued_at:   datetime
    started_at:    Optional[datetime] = None
    scheduled_for: Optional[datetime] = None
    parent_plan_id: Optional[str]     = None


# ── Internal entry wrapper ────────────────────────────────────────────────────

@dataclass(order=True)
class _QueueEntry:
    """
    Heap entry. Ordered by (priority, sequence) so that:
      - lower TaskPriority int value = dequeued first
      - FIFO within the same priority via monotonically increasing sequence
    """
    priority: int
    sequence: int
    task_id:  str = field(compare=False)
    plan:     Any = field(compare=False)


@dataclass
class _TaskRecord:
    task_id:        str
    plan:           "ExecutionPlan"
    status:         TaskStatus
    enqueued_at:    datetime
    started_at:     Optional[datetime] = None
    completed_at:   Optional[datetime] = None
    pause_event:    asyncio.Event      = field(default_factory=asyncio.Event)
    is_background:  bool               = False


# ── TaskQueue ─────────────────────────────────────────────────────────────────

class TaskQueue:
    """
    Priority-ordered task queue for ExecutionPlans.

    ARCHITECTURAL INVARIANT (Phase 10.2.12):
    TaskQueue is strictly an in-memory, transient queue for active/in-flight execution plans.
    It is SUBORDINATE to:
        PersistentScheduler (authority on trigger times / CRON / schedules)
        MissionStore        (canonical disk persistence authority for missions)
    TaskQueue must NOT be used as a persistent scheduling authority.
    Any deferred work must originate from or converge upon PersistentScheduler & MissionStore.

    Priority ordering:
        CRITICAL(1) > HIGH(2) > NORMAL(3) > LOW(4) > BACKGROUND(5)
        FIFO within the same priority level.
    """

    def __init__(
        self,
        bus:                Any = None,
        max_background:     int = _DEFAULT_MAX_BACKGROUND,
    ) -> None:
        self._bus               = bus
        self._max_background    = max_background

        self._heap:    List[_QueueEntry]            = []
        self._deferred: List[tuple]                 = []   # (scheduled_ts, seq, task_id)
        self._records: Dict[str, _TaskRecord]       = {}
        self._sequence_counter                      = itertools.count()
        self._background_running: set                = set()

        self._lock           = asyncio.Lock()
        self._not_empty      = asyncio.Event()
        self._deferred_task: Optional[asyncio.Task] = None
        self._running        = False

    # ── Lifecycle (used by Runtime ServiceModule wrapper) ─────────────────────

    async def start(self) -> None:
        self._running = True
        self._deferred_task = asyncio.create_task(
            self._deferred_promoter_loop(), name="task_queue_deferred"
        )

    async def stop(self) -> None:
        self._running = False
        if self._deferred_task and not self._deferred_task.done():
            self._deferred_task.cancel()
            try:
                await self._deferred_task
            except asyncio.CancelledError:
                pass

    # ── Public API ────────────────────────────────────────────────────────────

    async def enqueue(self, plan: "ExecutionPlan") -> str:
        """
        Add a plan to the queue. Returns a task_id.

        If plan.scheduled_at is set in the future, the task is held in
        the deferred heap instead of the active priority heap.
        """
        task_id = str(uuid.uuid4())
        now     = datetime.now(timezone.utc).replace(tzinfo=None)

        is_background = plan.priority.value == 5   # TaskPriority.BACKGROUND
        record = _TaskRecord(
            task_id       = task_id,
            plan          = plan,
            status        = TaskStatus.PENDING,
            enqueued_at   = now,
            is_background = is_background,
        )
        record.pause_event.set()   # not paused initially

        async with self._lock:
            self._records[task_id] = record

            if plan.scheduled_at and plan.scheduled_at > now:
                record.status = TaskStatus.DEFERRED
                seq = next(self._sequence_counter)
                heapq.heappush(
                    self._deferred,
                    (plan.scheduled_at.timestamp(), seq, task_id),
                )
                logger.info(
                    f"[task_queue] deferred task={task_id} "
                    f"until {plan.scheduled_at.isoformat()}"
                )
            else:
                self._push_ready(task_id, plan)

        await self._emit(
            "reasoning.task_queued",
            task_id=task_id, priority=plan.priority.value,
        )
        return task_id

    async def dequeue(self) -> Optional["ExecutionPlan"]:
        """
        Pop the highest-priority eligible plan.

        A plan is eligible when:
          - it is PENDING (not deferred, paused, or already running)
          - it has no parent_plan_id, OR its parent has COMPLETED
          - if BACKGROUND priority, fewer than max_background are running

        Returns None when nothing is eligible right now.
        """
        async with self._lock:
            skipped: List[_QueueEntry] = []
            result: Optional["ExecutionPlan"] = None
            task_id_out: Optional[str] = None

            while self._heap:
                entry  = heapq.heappop(self._heap)
                record = self._records.get(entry.task_id)

                if record is None or record.status != TaskStatus.PENDING:
                    continue   # stale entry (cancelled/paused since push)

                if not self._dependency_satisfied(record.plan):
                    skipped.append(entry)
                    continue

                if record.is_background and len(self._background_running) >= self._max_background:
                    skipped.append(entry)
                    continue

                result       = record.plan
                task_id_out  = entry.task_id
                break

            for s in skipped:
                heapq.heappush(self._heap, s)

            if result is not None and task_id_out is not None:
                record = self._records[task_id_out]
                record.status     = TaskStatus.RUNNING
                record.started_at = datetime.now(timezone.utc).replace(tzinfo=None)
                if record.is_background:
                    self._background_running.add(task_id_out)
                if not self._heap:
                    self._not_empty.clear()

                await self._emit(
                    "reasoning.task_started",
                    task_id=task_id_out, plan_id=result.plan_id,
                )

            return result

    async def cancel(self, task_id: str) -> bool:
        async with self._lock:
            record = self._records.get(task_id)
            if record is None:
                return False
            if record.status in (TaskStatus.COMPLETED, TaskStatus.CANCELLED, TaskStatus.FAILED):
                return False

            record.status = TaskStatus.CANCELLED
            self._background_running.discard(task_id)

        await self._emit("reasoning.task_cancelled", task_id=task_id, reason="cancelled")
        return True

    async def pause(self, task_id: str) -> bool:
        async with self._lock:
            record = self._records.get(task_id)
            if record is None or record.status not in (TaskStatus.PENDING, TaskStatus.RUNNING):
                return False
            record.status = TaskStatus.PAUSED
            record.pause_event.clear()
        return True

    async def resume(self, task_id: str) -> bool:
        async with self._lock:
            record = self._records.get(task_id)
            if record is None or record.status != TaskStatus.PAUSED:
                return False
            record.status = TaskStatus.PENDING
            record.pause_event.set()
            self._push_ready(task_id, record.plan)
        return True

    async def get_status(self, task_id: str) -> Optional[TaskStatus]:
        record = self._records.get(task_id)
        return record.status if record else None

    async def mark_completed(self, task_id: str, success: bool = True) -> None:
        """Called by the executing coroutine when a dequeued plan finishes."""
        async with self._lock:
            record = self._records.get(task_id)
            if record is None:
                return
            record.status       = TaskStatus.COMPLETED if success else TaskStatus.FAILED
            record.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
            self._background_running.discard(task_id)

    # ── Listing ───────────────────────────────────────────────────────────────

    async def list_pending(self) -> List[TaskSummary]:
        return [
            self._to_summary(r)
            for r in self._records.values()
            if r.status in (TaskStatus.PENDING, TaskStatus.DEFERRED)
        ]

    async def list_running(self) -> List[TaskSummary]:
        return [
            self._to_summary(r)
            for r in self._records.values()
            if r.status == TaskStatus.RUNNING
        ]

    async def list_background(self) -> List[TaskSummary]:
        return [
            self._to_summary(r)
            for r in self._records.values()
            if r.is_background and r.status in (TaskStatus.PENDING, TaskStatus.RUNNING)
        ]

    # ── Statistics ────────────────────────────────────────────────────────────

    def size(self) -> int:
        return sum(
            1 for r in self._records.values()
            if r.status in (TaskStatus.PENDING, TaskStatus.DEFERRED)
        )

    def is_idle(self) -> bool:
        return all(
            r.status not in (TaskStatus.PENDING, TaskStatus.RUNNING)
            for r in self._records.values()
        )

    def stats(self) -> Dict[str, int]:
        counts: Dict[str, int] = {s.value: 0 for s in TaskStatus}
        for r in self._records.values():
            counts[r.status.value] += 1
        counts["background_active"] = len(self._background_running)
        return counts

    # ── Health (consumed by Runtime HealthMonitor) ────────────────────────────

    def health_snapshot(self) -> Dict[str, Any]:
        running = sum(1 for r in self._records.values() if r.status == TaskStatus.RUNNING)
        return {
            "queue_depth":       self.size(),
            "running":           running,
            "background_active": len(self._background_running),
            "is_idle":           self.is_idle(),
        }

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _push_ready(self, task_id: str, plan: "ExecutionPlan") -> None:
        seq = next(self._sequence_counter)
        heapq.heappush(
            self._heap,
            _QueueEntry(priority=plan.priority.value, sequence=seq, task_id=task_id, plan=plan),
        )
        self._not_empty.set()

    def _dependency_satisfied(self, plan: "ExecutionPlan") -> bool:
        if not plan.parent_plan_id:
            return True
        parent = next(
            (r for r in self._records.values() if r.plan.plan_id == plan.parent_plan_id),
            None,
        )
        if parent is None:
            return True   # parent unknown — do not block indefinitely
        return parent.status == TaskStatus.COMPLETED

    def _to_summary(self, record: _TaskRecord) -> TaskSummary:
        plan = record.plan
        scheduled_for = (
            plan.scheduled_at if record.status == TaskStatus.DEFERRED else None
        )
        return TaskSummary(
            task_id        = record.task_id,
            plan_id        = plan.plan_id,
            intent         = getattr(plan.intent, "intent", None) and plan.intent.intent.value or "UNKNOWN",
            priority       = plan.priority.value,
            status         = record.status,
            enqueued_at    = record.enqueued_at,
            started_at     = record.started_at,
            scheduled_for  = scheduled_for,
            parent_plan_id = plan.parent_plan_id,
        )

    # ── Deferred → ready promotion loop ───────────────────────────────────────

    async def _deferred_promoter_loop(self) -> None:
        while self._running:
            await asyncio.sleep(_DEFERRED_POLL_INTERVAL_S)
            await self._promote_due_deferred()

    async def _promote_due_deferred(self) -> None:
        now_ts = time.time()
        promoted: List[str] = []

        async with self._lock:
            while self._deferred and self._deferred[0][0] <= now_ts:
                _, _, task_id = heapq.heappop(self._deferred)
                record = self._records.get(task_id)
                if record is None or record.status != TaskStatus.DEFERRED:
                    continue
                record.status = TaskStatus.PENDING
                self._push_ready(task_id, record.plan)
                promoted.append(task_id)

        for task_id in promoted:
            await self._emit("reasoning.task_promoted", task_id=task_id)

    # ── EventBus helper ───────────────────────────────────────────────────────

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[task_queue] bus emit failed for '{event}': {exc}")
