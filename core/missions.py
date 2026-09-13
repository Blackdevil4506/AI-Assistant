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
from typing import Any, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.agent.tools.registry import ToolResult, ToolStatus
from jarvis.reasoning.intent import IntentCategory
from jarvis.reasoning.planner import StepType, TaskPriority

logger = logging.getLogger(__name__)


# ── Mission Status Enum ───────────────────────────────────────────────────────

class MissionStatus(str, Enum):
    DRAFT              = "DRAFT"
    PENDING            = "PENDING"
    CLAIMED            = "CLAIMED"
    RUNNING            = "RUNNING"
    PRE_ACTION_LOGGED  = "PRE_ACTION_LOGGED"
    DISPATCHED         = "DISPATCHED"
    EXECUTED           = "EXECUTED"
    RECOVERY_REQUIRED  = "RECOVERY_REQUIRED"
    RECONCILING        = "RECONCILING"
    UNKNOWN            = "UNKNOWN"
    PAUSED             = "PAUSED"
    BLOCKED            = "BLOCKED"      # Waiting on confirmation or dependency or ambiguous action
    COMPLETED          = "COMPLETED"
    FAILED             = "FAILED"
    CANCELLED          = "CANCELLED"


class StepExecutionState(str, Enum):
    PENDING            = "PENDING"
    CLAIMED            = "CLAIMED"
    PRE_ACTION_LOGGED  = "PRE_ACTION_LOGGED"
    DISPATCHED         = "DISPATCHED"
    EXECUTED           = "EXECUTED"
    RECOVERY_REQUIRED  = "RECOVERY_REQUIRED"
    RECONCILING        = "RECONCILING"
    UNKNOWN            = "UNKNOWN"
    BLOCKED            = "BLOCKED"
    COMPLETED          = "COMPLETED"
    FAILED             = "FAILED"
    CANCELLED          = "CANCELLED"


class StepVerificationState(str, Enum):
    UNVERIFIED          = "UNVERIFIED"
    VERIFYING           = "VERIFYING"
    VERIFIED_SUCCESS    = "VERIFIED_SUCCESS"
    VERIFIED_ABSENT     = "VERIFIED_ABSENT"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


class StepFailurePolicy(str, Enum):
    RETRY   = "RETRY"
    SKIP    = "SKIP"
    ABORT   = "ABORT"
    REPLAN  = "REPLAN"


class StepExecutionClass(str, Enum):
    READ_ONLY             = "READ_ONLY"
    SAFE_RETRY            = "SAFE_RETRY"
    IDEMPOTENT            = "IDEMPOTENT"
    CONSEQUENT            = "CONSEQUENT"
    UNKNOWN_SIDE_EFFECT   = "UNKNOWN_SIDE_EFFECT"


# ── Mission Step Dataclass ────────────────────────────────────────────────────

@dataclass
class MissionStep:
    step_id:               str
    title:                 str
    step_type:             StepType
    tool_name:             Optional[str]                  = None
    tool_args:             Dict[str, Any]                 = field(default_factory=dict)
    prompt_hint:           Optional[str]                  = None
    depends_on:            List[str]                      = field(default_factory=list)
    status:                MissionStatus                  = MissionStatus.PENDING
    execution_state:       StepExecutionState             = StepExecutionState.PENDING
    verification_state:    StepVerificationState          = StepVerificationState.UNVERIFIED
    verification_method:   Optional[str]                  = None
    verified_at:           Optional[float]                = None
    verification_evidence: Optional[Dict[str, Any]]       = None
    result:                Optional[ToolResult]           = None
    retry_count:           int                            = 0
    max_retries:           int                            = 3
    timeout_s:             float                          = 30.0
    on_failure:            StepFailurePolicy              = StepFailurePolicy.RETRY
    error:                 Optional[str]                  = None
    started_at:            Optional[float]                = None
    completed_at:          Optional[float]                = None
    output_key:            Optional[str]                  = None
    input_from:            Optional[str]                  = None
    condition_key:         Optional[str]                  = None
    expected_value:        Optional[Any]                  = None
    idempotency_key:       Optional[str]                  = None
    is_consequential:      bool                           = False
    execution_class:       StepExecutionClass             = StepExecutionClass.READ_ONLY
    artifact_ref:          Optional[str]                  = None
    user_facing_summary:   Optional[str]                  = None


    def classify_execution(self) -> StepExecutionClass:
        """
        Classifies step execution safety:
        - READ_ONLY: Read-only observation, zero system state modification.
        - SAFE_RETRY: Idempotent and safe to retry without external side-effects.
        - IDEMPOTENT: Explicitly guarded by an idempotency_key.
        - CONSEQUENT: State-altering operation causing side-effects.
        - UNKNOWN_SIDE_EFFECT: Unclassified tool or ambiguous external action.
        """
        if self.step_type in (StepType.MEMORY_READ, StepType.BRANCH):
            return StepExecutionClass.READ_ONLY
        if self.step_type == StepType.LLM_CALL:
            return StepExecutionClass.SAFE_RETRY
        if self.idempotency_key:
            return StepExecutionClass.IDEMPOTENT
        if self.is_consequential:
            return StepExecutionClass.CONSEQUENT
        read_only_tools = {
            "read_file", "find_files", "list_directory", "take_screenshot",
            "get_system_metrics", "get_battery_status", "ping_device",
            "list_windows", "get_focused_window", "get_monitor_info",
            "inspect_window_controls", "find_ui_target", "get_screen_context",
            "get_connected_devices", "inspect_audio_endpoints", "get_system_power_status",
            "browser_detect", "browser_inspect", "browser_extract",
            "comm_resolve_contact", "comm_list_messages", "comm_search", "comm_get_thread", "comm_summarize",
        }
        if self.tool_name in read_only_tools:
            return StepExecutionClass.READ_ONLY

        # Graceful close_window with verified HWND is state-bounded and idempotent
        if self.tool_name in ("close_window", "browser_close", "browser_scroll", "comm_archive", "comm_mark_read"):
            return StepExecutionClass.IDEMPOTENT

        # Draft message & Browser Navigation: safe retry
        if self.tool_name in ("browser_navigate", "comm_draft_message"):
            return StepExecutionClass.SAFE_RETRY

        # Consequential file and communication actions (zero blind physical retries)
        if self.tool_name in ("comm_send_message", "comm_reply", "comm_delete_message", "delete_file", "write_file", "edit_file", "execute_code"):
            return StepExecutionClass.CONSEQUENT

        # Browser Download: Effect-aware based on file extension
        if self.tool_name == "browser_download":
            fname = str(self.tool_args.get("filename", "")).lower()
            if any(fname.endswith(ext) for ext in (".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".jar")):
                return StepExecutionClass.CONSEQUENT
            return StepExecutionClass.SAFE_RETRY

        # Active GUI actions & Browser DOM interactions: effect-aware classification
        # We do NOT classify solely by physical mechanism.
        # A click is not inherently CONSEQUENT; a SetValue is not inherently IDEMPOTENT.
        if self.tool_name in ("click_ui_target", "set_ui_target_value", "type_text", "send_hotkey", "mouse_move",
                              "browser_click", "browser_type", "browser_select"):
            target_q = str(self.tool_args.get("target_query", "")).lower()
            text_val = str(self.tool_args.get("text", "") or self.tool_args.get("value", "")).lower()

            # Effect-aware semantic classification
            # Do NOT classify actions solely by physical mechanism.
            # A click is not inherently CONSEQUENT; a SetValue operation is not inherently IDEMPOTENT.
            # Classification must consider: semantic target, intended effect, current state,
            # desired state, reversibility, side effects, and destructive/financial/security consequences.

            # 1. Destructive, financial, or security keywords immediately trigger CONSEQUENT / HIGH_RISK
            consequential_keywords = {
                "buy", "purchase", "pay", "order", "submit", "checkout", "billing", "invoice",
                "delete", "remove", "drop", "erase", "format", "shutdown", "restart", "reboot",
                "transfer", "wire", "deposit", "withdraw", "send money", "confirm payment",
                "authorize", "grant", "revoke", "modify permission", "terminate", "kill",
                "send message", "post", "publish", "commit", "push", "upload"
            }
            if any(k in target_q or k in text_val for k in consequential_keywords):
                return StepExecutionClass.CONSEQUENT

            # 2. Check SetValue semantics
            if self.tool_name == "set_ui_target_value":
                # Known safe/benign bounded settings (e.g. volume, brightness, zoom, search query filter, toggle threshold)
                benign_setting_indicators = {
                    "volume", "brightness", "contrast", "zoom", "filter", "search",
                    "font size", "speed", "timeout", "delay", "language", "theme"
                }
                if any(b in target_q for b in benign_setting_indicators):
                    return StepExecutionClass.IDEMPOTENT

                # If the target is an explicit state transition with known target or idempotency key
                if self.idempotency_key:
                    return StepExecutionClass.IDEMPOTENT

                # If the system cannot determine the semantic effect safely, fail closed or treat as CONSEQUENT
                # rather than assuming low risk.
                return StepExecutionClass.CONSEQUENT

            # 3. Check Click semantics
            if self.tool_name == "click_ui_target":
                # Benign guarded state transitions (e.g., enable/disable toggle when desired state is specified)
                state_transition_indicators = {"enable", "disable", "turn on", "turn off", "toggle", "mute", "unmute"}
                if any(ind in target_q for ind in state_transition_indicators):
                    if self.idempotency_key or "expected_toggle_state" in self.tool_args or "expected_window_appeared" in self.tool_args:
                        return StepExecutionClass.IDEMPOTENT
                    return StepExecutionClass.CONSEQUENT

                # If target is explicitly state-bounded with an idempotency key
                if self.idempotency_key:
                    return StepExecutionClass.IDEMPOTENT

                # Clicks with unverified or ambiguous effects default to CONSEQUENT
                return StepExecutionClass.CONSEQUENT

            # 4. Physical typing and hotkeys are sequential and modify cursor/buffer state
            if self.tool_name in ("type_text", "send_hotkey"):
                return StepExecutionClass.CONSEQUENT

            # 5. Non-modifying mouse movement
            if self.tool_name == "mouse_move":
                return StepExecutionClass.IDEMPOTENT

            # Fallback: if semantic effect cannot be determined safely, fail closed to CONSEQUENT
            return StepExecutionClass.CONSEQUENT

        consequent_gui_tools = {
            "close_window", "submit_form", "delete_item", "drag_and_drop",
        }
        if self.tool_name in consequent_gui_tools:
            return StepExecutionClass.CONSEQUENT

        return StepExecutionClass.CONSEQUENT if self.is_consequential else StepExecutionClass.UNKNOWN_SIDE_EFFECT

    def is_ready(self, completed_step_ids: set[str]) -> bool:
        return all(dep in completed_step_ids for dep in self.depends_on)

    def can_retry(self) -> bool:
        return self.retry_count < self.max_retries

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "step_id":               self.step_id,
            "title":                 self.title,
            "step_type":             getattr(self.step_type, 'value', None) or str(self.step_type).split('.')[-1],
            "tool_name":             self.tool_name,
            "tool_args":             self.tool_args,
            "prompt_hint":           self.prompt_hint,
            "depends_on":            self.depends_on,
            "status":                getattr(self.status, 'value', None) or str(self.status).split('.')[-1],
            "execution_state":       getattr(self.execution_state, 'value', None) or str(self.execution_state).split('.')[-1],
            "verification_state":    getattr(self.verification_state, 'value', None) or str(self.verification_state).split('.')[-1],
            "verification_method":   self.verification_method,
            "verified_at":           self.verified_at,
            "verification_evidence": self.verification_evidence,
            "retry_count":           self.retry_count,
            "max_retries":           self.max_retries,
            "timeout_s":             self.timeout_s,
            "on_failure":            getattr(self.on_failure, 'value', None) or str(self.on_failure).split('.')[-1],
            "error":                 self.error,
            "started_at":            self.started_at,
            "completed_at":          self.completed_at,
            "output_key":            self.output_key,
            "input_from":            self.input_from,
            "condition_key":         self.condition_key,
            "expected_value":        self.expected_value,
            "idempotency_key":       self.idempotency_key,
            "is_consequential":      self.is_consequential,
            "execution_class":       getattr(self.execution_class, 'value', None) or str(self.execution_class).split('.')[-1],
            "artifact_ref":          self.artifact_ref,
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

        exec_state_str = data.get("execution_state")
        if exec_state_str:
            try:
                exec_state = StepExecutionState(exec_state_str)
            except Exception:
                exec_state = StepExecutionState(status.value) if status.value in StepExecutionState.__members__ else StepExecutionState.PENDING
        else:
            try:
                exec_state = StepExecutionState(status.value)
            except Exception:
                exec_state = StepExecutionState.PENDING

        verif_state_str = data.get("verification_state", "UNVERIFIED")
        try:
            verif_state = StepVerificationState(verif_state_str)
        except Exception:
            verif_state = StepVerificationState.UNVERIFIED

        on_failure = data.get("on_failure", "RETRY")
        if isinstance(on_failure, str):
            try:
                on_failure = StepFailurePolicy(on_failure)
            except ValueError:
                on_failure = StepFailurePolicy.RETRY

        exec_class_str = data.get("execution_class", "READ_ONLY")
        try:
            exec_class = StepExecutionClass(exec_class_str)
        except Exception:
            exec_class = StepExecutionClass.READ_ONLY

        return cls(
            step_id               = data["step_id"],
            title                 = data.get("title", data["step_id"]),
            step_type             = step_type,
            tool_name             = data.get("tool_name"),
            tool_args             = data.get("tool_args", {}),
            prompt_hint           = data.get("prompt_hint"),
            depends_on            = data.get("depends_on", []),
            status                = status,
            execution_state       = exec_state,
            verification_state    = verif_state,
            verification_method   = data.get("verification_method"),
            verified_at           = data.get("verified_at"),
            verification_evidence = data.get("verification_evidence"),
            result                = res,
            retry_count           = data.get("retry_count", 0),
            max_retries           = data.get("max_retries", 3),
            timeout_s             = float(data.get("timeout_s", 30.0)),
            on_failure            = on_failure,
            error                 = data.get("error"),
            started_at            = data.get("started_at"),
            completed_at          = data.get("completed_at"),
            output_key            = data.get("output_key"),
            input_from            = data.get("input_from"),
            condition_key         = data.get("condition_key"),
            expected_value        = data.get("expected_value"),
            idempotency_key       = data.get("idempotency_key"),
            is_consequential      = bool(data.get("is_consequential", False)),
            execution_class       = exec_class,
            artifact_ref          = data.get("artifact_ref"),
        )


# ── Mission DAG ───────────────────────────────────────────────────────────────

class MissionDAG:
    """
    DAG helper for inspecting and navigating a Mission's dependency graph.
    """

    def __init__(self, steps: List[MissionStep]) -> None:
        self.steps = steps
        self._by_id: Dict[str, MissionStep] = {s.step_id: s for s in steps}

    def get_step(self, step_id: str) -> Optional[MissionStep]:
        return self._by_id.get(step_id)

    def ready_steps(self, completed_or_skipped: set[str]) -> List[MissionStep]:
        ready = []
        for s in self.steps:
            if s.step_id not in completed_or_skipped and s.status == MissionStatus.PENDING:
                if s.is_ready(completed_or_skipped):
                    ready.append(s)
        return ready

    def all_step_ids(self) -> set[str]:
        return set(self._by_id.keys())

    def validate_acyclic(self) -> bool:
        visited: set[str] = set()
        rec_stack: set[str] = set()

        def _has_cycle(curr: str) -> bool:
            visited.add(curr)
            rec_stack.add(curr)
            step = self._by_id.get(curr)
            if step:
                for dep in step.depends_on:
                    if dep not in visited:
                        if _has_cycle(dep):
                            return True
                    elif dep in rec_stack:
                        return True
            rec_stack.remove(curr)
            return False

        for sid in self._by_id:
            if sid not in visited:
                if _has_cycle(sid):
                    return False
        return True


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
    completed_at:    Optional[float]     = None
    metadata:        Dict[str, Any]      = field(default_factory=dict)

    @property
    def dag(self) -> MissionDAG:
        return MissionDAG(self.steps)

    def step_by_id(self, step_id: str) -> Optional[MissionStep]:
        return next((s for s in self.steps if s.step_id == step_id), None)

    def ready_steps(self, completed_or_skipped: set[str]) -> List[MissionStep]:
        return self.dag.ready_steps(completed_or_skipped)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mission_id":      self.mission_id,
            "objective":       self.objective,
            "intent_category": getattr(self.intent_category, 'value', None) or str(self.intent_category).split('.')[-1],
            "priority":        getattr(self.priority, 'value', None) or int(self.priority),
            "status":          getattr(self.status, 'value', None) or str(self.status).split('.')[-1],
            "steps":           [s.to_dict() for s in self.steps],
            "context":         self.context,
            "created_at":      self.created_at,
            "updated_at":      self.updated_at,
            "resumed_at":      self.resumed_at,
            "completed_at":    self.completed_at,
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
            completed_at    = data.get("completed_at"),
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

    # ── Internal non-locking helpers (caller MUST hold _lock) ────────────────

    async def _save_unlocked(self, mission: Mission) -> None:
        """Saves a mission to disk WITHOUT acquiring _lock. Caller must hold the lock."""
        mission.updated_at = time.time()
        self._cache[mission.mission_id] = copy.deepcopy(mission)
        filepath = self._dir / f"{mission.mission_id}.json"

        data_str = json.dumps(mission.to_dict(), indent=2)

        def _sync_atomic_write():
            self._dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=self._dir, prefix="tmp_msn_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data_str)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, filepath)

        await asyncio.to_thread(_sync_atomic_write)
        logger.debug(f"Saved mission {mission.mission_id} ({mission.status.value})")

    def _load_from_cache_unlocked(self, mission_id: str) -> Optional[Mission]:
        """Returns a deep copy from cache WITHOUT acquiring _lock. Caller must hold the lock."""
        if mission_id in self._cache:
            return copy.deepcopy(self._cache[mission_id])
        return None

    async def _load_unlocked(self, mission_id: str) -> Optional[Mission]:
        """Loads a mission from cache or disk WITHOUT acquiring _lock. Caller must hold the lock."""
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

    # ── Public API ────────────────────────────────────────────────────────────

    async def save(self, mission: Mission) -> None:
        """
        Atomically saves a mission to disk using a temporary file and atomic replace.
        Updates cache and timestamps.
        """
        async with self._lock:
            await self._save_unlocked(mission)

    async def load(self, mission_id: str) -> Optional[Mission]:
        """Loads a mission from cache or disk."""
        async with self._lock:
            return await self._load_unlocked(mission_id)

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
        and evaluates each mission and its steps for safe resumption.

        Safety & Idempotency Rules:
        - If a step was left in RUNNING when the process crashed:
          - If the step is marked is_consequential=True, it cannot be safely retried blindly:
            mark the step BLOCKED (requiring user/operator confirmation) and mission BLOCKED.
          - If safe (read-only/idempotent), reset the step to PENDING so it resumes cleanly.
        - Preserves pending confirmations and recovers them durably.
        """
        active = await self.list_active()
        recovered = []
        now = time.time()
        for m in active:
            if m.status in (MissionStatus.RUNNING, MissionStatus.BLOCKED):
                m.resumed_at = now
                m.metadata["recovered_from_reboot"] = True
                # Step-level audit
                has_ambiguous_consequential_step = False
                for step in m.steps:
                    if step.status == MissionStatus.RUNNING:
                        e_class = step.classify_execution()
                        if e_class in (StepExecutionClass.CONSEQUENT, StepExecutionClass.UNKNOWN_SIDE_EFFECT) or step.is_consequential:
                            # External side-effect might have occurred! Mark blocked
                            step.status = MissionStatus.BLOCKED
                            step.error = f"Interrupted during execution ({e_class.value}); side-effect ambiguous"
                            has_ambiguous_consequential_step = True
                            logger.warning(
                                f"[missions] Step {step.step_id} in mission {m.mission_id} was RUNNING and {e_class.value}. "
                                f"Marked BLOCKED for operator verification."
                            )
                        else:
                            # Safe read-only / idempotent operation; reset to PENDING for clean retry
                            step.status = MissionStatus.PENDING
                            logger.info(
                                f"[missions] Step {step.step_id} in mission {m.mission_id} was RUNNING but {e_class.value}. "
                                f"Reset to PENDING for resumption."
                            )

                if has_ambiguous_consequential_step:
                    m.status = MissionStatus.BLOCKED

                await self.save(m)
                recovered.append(m)
                logger.info(f"Recovered mission {m.mission_id} ('{m.objective}') from restart with status {m.status.value}.")
        return recovered

    async def claim_step(self, mission_id: str, step_id: str) -> bool:
        """
        Atomically transition a step from PENDING to RUNNING under the store lock.
        Returns True if claimed successfully, False if already claimed or not ready.
        Guarantees that two concurrent workers cannot both claim the same step.
        """
        async with self._lock:
            mission = await self._load_unlocked(mission_id)
            if not mission:
                return False
            step = mission.step_by_id(step_id)
            if not step or step.status != MissionStatus.PENDING:
                return False

            step.status = MissionStatus.RUNNING
            step.started_at = time.time()
            if mission.status == MissionStatus.PENDING:
                mission.status = MissionStatus.RUNNING
            await self._save_unlocked(mission)
            return True

    async def save_artifact(self, mission_id: str, artifact_name: str, data: Any) -> str:
        """
        Saves large tool output or artifact out-of-band under data/missions/artifacts/{mission_id}_{name}.json
        Returns the relative artifact reference string.
        """
        art_dir = self._dir / "artifacts"
        art_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{mission_id}_{artifact_name}.json"
        filepath = art_dir / filename
        data_str = json.dumps(data)

        def _sync_write_art():
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(data_str)

        await asyncio.to_thread(_sync_write_art)
        return f"artifacts/{filename}"

    async def load_artifact(self, artifact_ref: str) -> Optional[Any]:
        """Loads out-of-band artifact data by reference."""
        filepath = self._dir / artifact_ref
        if not filepath.exists():
            return None

        def _sync_read_art():
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
                try:
                    return json.loads(content)
                except Exception:
                    return content

        try:
            return await asyncio.to_thread(_sync_read_art)
        except Exception:
            return None

    def get_journal(self, mission_id: str) -> Any:
        """Returns a MissionJournal instance for the given mission_id."""
        from jarvis.core.mission_journal import MissionJournal
        journals_dir = self._dir / "journals"
        return MissionJournal(mission_id=mission_id, journals_dir=journals_dir)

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
