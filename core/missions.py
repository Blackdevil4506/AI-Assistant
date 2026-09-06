"""
jarvis/core/missions.py
───────────────────────
Canonical Mission & MissionStep State Contract.

As defined in the JARVIS Master Specification (Section 6.1):
Level-4 autonomous execution, background tasks, and reboot recovery all
depend on this single, canonical, disk-persisted state model.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from jarvis.agent.tools.registry import ToolResult, ToolStatus
from jarvis.reasoning.intent import IntentCategory
from jarvis.reasoning.planner import StepType, TaskPriority

logger = logging.getLogger(__name__)


# ── Mission Status Enum ───────────────────────────────────────────────────────

class MissionStatus(str, Enum):
    DRAFT     = "DRAFT"
    PENDING   = "PENDING"
    RUNNING   = "RUNNING"
    PAUSED    = "PAUSED"
    BLOCKED   = "BLOCKED"      # Waiting on confirmation or dependency
    COMPLETED = "COMPLETED"
    FAILED    = "FAILED"
    CANCELLED = "CANCELLED"


# ── Mission Step Dataclass ────────────────────────────────────────────────────

@dataclass
class MissionStep:
    step_id:      str
    title:        str
    step_type:    StepType
    tool_name:    Optional[str]        = None
    tool_args:    Dict[str, Any]       = field(default_factory=dict)
    depends_on:   List[str]            = field(default_factory=list)
    status:       MissionStatus        = MissionStatus.PENDING
    result:       Optional[ToolResult] = None
    retry_count:  int                  = 0
    max_retries:  int                  = 3
    error:        Optional[str]        = None
    started_at:   Optional[float]      = None
    completed_at: Optional[float]      = None
    output_key:   Optional[str]        = None

    def is_ready(self, completed_step_ids: set[str]) -> bool:
        return all(dep in completed_step_ids for dep in self.depends_on)

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "step_id":      self.step_id,
            "title":        self.title,
            "step_type":    self.step_type.value if isinstance(self.step_type, StepType) else str(self.step_type),
            "tool_name":    self.tool_name,
            "tool_args":    self.tool_args,
            "depends_on":   self.depends_on,
            "status":       self.status.value if isinstance(self.status, MissionStatus) else str(self.status),
            "retry_count":  self.retry_count,
            "max_retries":  self.max_retries,
            "error":        self.error,
            "started_at":   self.started_at,
            "completed_at": self.completed_at,
            "output_key":   self.output_key,
        }
        if self.result:
            data["result"] = {
                "status":    self.result.status.value,
                "data":      self.result.data,
                "error":     self.result.error,
                "tool_name": self.result.tool_name,
                "metadata":  self.result.metadata,
            }
        else:
            data["result"] = None
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> MissionStep:
        res_data = data.get("result")
        res = None
        if res_data:
            res = ToolResult(
                status    = ToolStatus(res_data.get("status", "success")),
                data      = res_data.get("data", ""),
                error     = res_data.get("error"),
                tool_name = res_data.get("tool_name"),
                metadata  = res_data.get("metadata"),
            )

        step_type = data.get("step_type", "TOOL_CALL")
        if isinstance(step_type, str):
            try:
                step_type = StepType(step_type)
            except ValueError:
                step_type = StepType.TOOL_CALL

        status = data.get("status", "PENDING")
        if isinstance(status, str):
            try:
                status = MissionStatus(status)
            except ValueError:
                status = MissionStatus.PENDING

        return cls(
            step_id      = data["step_id"],
            title        = data.get("title", data["step_id"]),
            step_type    = step_type,
            tool_name    = data.get("tool_name"),
            tool_args    = data.get("tool_args", {}),
            depends_on   = data.get("depends_on", []),
            status       = status,
            result       = res,
            retry_count  = data.get("retry_count", 0),
            max_retries  = data.get("max_retries", 3),
            error        = data.get("error"),
            started_at   = data.get("started_at"),
            completed_at = data.get("completed_at"),
            output_key   = data.get("output_key"),
        )


# ── Mission Dataclass ─────────────────────────────────────────────────────────

@dataclass
class Mission:
    mission_id:      str
    objective:       str
    intent_category: IntentCategory      = IntentCategory.AUTOMATION
    priority:        TaskPriority        = TaskPriority.NORMAL
    status:          MissionStatus       = MissionStatus.PENDING
    steps:           List[MissionStep]   = field(default_factory=list)
    context:         Dict[str, Any]      = field(default_factory=dict)
    created_at:      float               = field(default_factory=time.time)
    updated_at:      float               = field(default_factory=time.time)
    resumed_at:      Optional[float]     = None
    metadata:        Dict[str, Any]      = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mission_id":      self.mission_id,
            "objective":       self.objective,
            "intent_category": self.intent_category.value if isinstance(self.intent_category, IntentCategory) else str(self.intent_category),
            "priority":        self.priority.value if isinstance(self.priority, TaskPriority) else int(self.priority),
            "status":          self.status.value if isinstance(self.status, MissionStatus) else str(self.status),
            "steps":           [s.to_dict() for s in self.steps],
            "context":         self.context,
            "created_at":      self.created_at,
            "updated_at":      self.updated_at,
            "resumed_at":      self.resumed_at,
            "metadata":        self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Mission:
        intent = data.get("intent_category", "AUTOMATION")
        if isinstance(intent, str):
            try:
                intent = IntentCategory(intent)
            except ValueError:
                intent = IntentCategory.AUTOMATION

        priority = data.get("priority", 3)
        if isinstance(priority, int):
            try:
                priority = TaskPriority(priority)
            except ValueError:
                priority = TaskPriority.NORMAL

        status = data.get("status", "PENDING")
        if isinstance(status, str):
            try:
                status = MissionStatus(status)
            except ValueError:
                status = MissionStatus.PENDING

        steps = [MissionStep.from_dict(s) for s in data.get("steps", [])]

        return cls(
            mission_id      = data["mission_id"],
            objective       = data.get("objective", ""),
            intent_category = intent,
            priority        = priority,
            status          = status,
            steps           = steps,
            context         = data.get("context", {}),
            created_at      = data.get("created_at", time.time()),
            updated_at      = data.get("updated_at", time.time()),
            resumed_at      = data.get("resumed_at"),
            metadata        = data.get("metadata", {}),
        )


# ── Canonical Mission Store ───────────────────────────────────────────────────

class MissionStore:
    """
    Disk-persisted, atomic, thread-safe and async-safe store for Missions.
    Persists mission state to data/missions/{mission_id}.json.
    """

    def __init__(self, storage_dir: Optional[Path] = None) -> None:
        if storage_dir is None:
            # Default to repo_root/data/missions
            base_dir = Path(__file__).resolve().parent.parent.parent
            self._dir = base_dir / "data" / "missions"
        else:
            self._dir = Path(storage_dir)

        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._cache: Dict[str, Mission] = {}
        logger.info(f"MissionStore initialized at: {self._dir}")

    @property
    def storage_dir(self) -> Path:
        return self._dir

    async def save(self, mission: Mission) -> None:
        """
        Atomically saves a mission to disk using a temporary file and atomic replace.
        Updates cache and timestamps.
        """
        async with self._lock:
            mission.updated_at = time.time()
            self._cache[mission.mission_id] = copy.deepcopy(mission)
            filepath = self._dir / f"{mission.mission_id}.json"

            data_str = json.dumps(mission.to_dict(), indent=2)

            def _sync_atomic_write():
                # Write to temp file in same directory for atomic replace
                fd, tmp_path = tempfile.mkstemp(dir=self._dir, prefix="tmp_msn_", suffix=".json")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(data_str)
                    f.flush()
                    os.fsync(f.fileno())
                # Atomic replace
                os.replace(tmp_path, filepath)

            await asyncio.to_thread(_sync_atomic_write)
            logger.debug(f"Saved mission {mission.mission_id} ({mission.status.value})")

    async def load(self, mission_id: str) -> Optional[Mission]:
        """Loads a mission from cache or disk."""
        async with self._lock:
            if mission_id in self._cache:
                return copy.deepcopy(self._cache[mission_id])

            filepath = self._dir / f"{mission_id}.json"
            if not filepath.exists():
                return None

            def _sync_read():
                with open(filepath, "r", encoding="utf-8") as f:
                    return json.load(f)

            try:
                data = await asyncio.to_thread(_sync_read)
                mission = Mission.from_dict(data)
                self._cache[mission_id] = copy.deepcopy(mission)
                return mission
            except Exception as exc:
                logger.error(f"Failed to load mission {mission_id}: {exc}")
                return None

    async def list_active(self) -> List[Mission]:
        """Lists all missions in non-terminal states (PENDING, RUNNING, PAUSED, BLOCKED)."""
        all_missions = await self.list_all()
        active_statuses = {
            MissionStatus.PENDING,
            MissionStatus.RUNNING,
            MissionStatus.PAUSED,
            MissionStatus.BLOCKED,
        }
        return [m for m in all_missions if m.status in active_statuses]

    async def list_all(self) -> List[Mission]:
        """Lists all missions present in storage."""
        async with self._lock:
            def _sync_scan():
                items = []
                for p in self._dir.glob("*.json"):
                    try:
                        with open(p, "r", encoding="utf-8") as f:
                            items.append(json.load(f))
                    except Exception as err:
                        logger.warning(f"Could not read {p.name}: {err}")
                return items

            data_items = await asyncio.to_thread(_sync_scan)
            missions = []
            for d in data_items:
                try:
                    m = Mission.from_dict(d)
                    self._cache[m.mission_id] = copy.deepcopy(m)
                    missions.append(m)
                except Exception as exc:
                    logger.warning(f"Failed parsing mission payload: {exc}")
            return sorted(missions, key=lambda m: m.created_at, reverse=True)

    async def recover_on_startup(self) -> List[Mission]:
        """
        Inspects the store for interrupted missions (RUNNING, BLOCKED)
        and marks them ready for resumption.
        """
        active = await self.list_active()
        recovered = []
        now = time.time()
        for m in active:
            if m.status in (MissionStatus.RUNNING, MissionStatus.BLOCKED):
                m.resumed_at = now
                m.metadata["recovered_from_reboot"] = True
                await self.save(m)
                recovered.append(m)
                logger.info(f"Recovered mission {m.mission_id} ('{m.objective}') from restart.")
        return recovered

    async def delete(self, mission_id: str) -> bool:
        """Removes a mission from cache and disk."""
        async with self._lock:
            self._cache.pop(mission_id, None)
            filepath = self._dir / f"{mission_id}.json"
            if filepath.exists():
                try:
                    await asyncio.to_thread(os.remove, filepath)
                    return True
                except OSError as exc:
                    logger.error(f"Failed to delete {mission_id}: {exc}")
                    return False
            return False


# Global singleton instance
mission_store = MissionStore()
