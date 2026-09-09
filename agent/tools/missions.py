"""
jarvis/agent/tools/missions.py
───────────────────────────────
Conversational Mission Control Tools for Level-4 Autonomy.

Exposes user-facing mission control functions directly into the ToolRegistry:
- list_active_missions: Lists in-flight missions with their statuses and priorities.
- get_mission_status: Retrieves detailed state and execution graph summary for a mission.
- get_mission_progress: Returns step-by-step progress, completion percentage, and evidence.
- pause_mission: Conservatively pauses an active mission.
- resume_mission: Resumes a paused mission.
- cancel_mission: Cancels a mission, preventing recovered work from automatically restarting.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from jarvis.agent.tools.registry import ToolResult, ToolStatus, tool
from jarvis.core.missions import MissionStatus, mission_store

logger = logging.getLogger(__name__)


_active_store = None

def set_mission_store(store: Any) -> None:
    """Sets the active MissionStore used by conversational mission tools."""
    global _active_store
    _active_store = store

def _get_store() -> Any:
    """Returns configured MissionStore or falls back to global mission_store singleton."""
    return _active_store if _active_store is not None else mission_store


@tool(
    name="list_active_missions",
    description="List all active, pending, paused, or blocked missions on the system.",
    parameters={
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "description": "Maximum number of active missions to return (default 10)",
                "default": 10,
            }
        },
    },
)
async def list_active_missions(limit: int = 10) -> ToolResult:
    """Lists non-terminal missions from the canonical MissionStore."""
    try:
        active = await _get_store().list_active()
        results = []
        for m in active[:limit]:
            completed_steps = sum(1 for s in m.steps if s.status == MissionStatus.COMPLETED)
            total_steps = len(m.steps)
            results.append({
                "mission_id":      m.mission_id,
                "objective":       m.objective,
                "status":          m.status.value,
                "priority":        m.priority.name if hasattr(m.priority, "name") else str(m.priority),
                "steps_completed": completed_steps,
                "steps_total":     total_steps,
                "created_at":      m.created_at,
            })
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=str(results),
            tool_name="list_active_missions",
            metadata={"count": len(results), "missions": results},
        )
    except Exception as exc:
        logger.error(f"[missions_tool] list_active_missions error: {exc}")
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="",
            error=str(exc),
            tool_name="list_active_missions",
        )


@tool(
    name="get_mission_status",
    description="Get the detailed status, current step, and error details of a specific mission.",
    parameters={
        "type": "object",
        "properties": {
            "mission_id": {
                "type": "string",
                "description": "The unique ID of the mission to inspect",
            }
        },
        "required": ["mission_id"],
    },
)
async def get_mission_status(mission_id: str) -> ToolResult:
    """Inspects a mission from the canonical MissionStore."""
    try:
        mission = await _get_store().load(mission_id)
        if not mission:
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Mission '{mission_id}' not found.",
                tool_name="get_mission_status",
            )
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Mission {mission_id}: {mission.status.value}, objective: {mission.objective}",
            tool_name="get_mission_status",
            metadata=mission.to_dict(),
        )
    except Exception as exc:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="",
            error=str(exc),
            tool_name="get_mission_status",
        )


@tool(
    name="get_mission_progress",
    description="Get the detailed progress of steps, outputs, and verification states for a mission.",
    parameters={
        "type": "object",
        "properties": {
            "mission_id": {
                "type": "string",
                "description": "The unique ID of the mission",
            }
        },
        "required": ["mission_id"],
    },
)
async def get_mission_progress(mission_id: str) -> ToolResult:
    """Returns step-by-step progress, verification evidence, and completion %."""
    try:
        mission = await _get_store().load(mission_id)
        if not mission:
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Mission '{mission_id}' not found.",
                tool_name="get_mission_progress",
            )
        total = len(mission.steps)
        completed = sum(1 for s in mission.steps if s.status == MissionStatus.COMPLETED)
        pct = (completed / total * 100) if total > 0 else 0.0
        data = {
            "mission_id": mission_id,
            "completion_percentage": round(pct, 1),
            "status": mission.status.value,
            "steps": [
                {
                    "step_id": s.step_id,
                    "title": s.title,
                    "status": s.status.value,
                    "execution_state": getattr(s, "execution_state", None) and s.execution_state.value,
                    "verification_state": getattr(s, "verification_state", None) and s.verification_state.value,
                    "evidence": getattr(s, "verification_evidence", {}),
                    "error": s.error,
                }
                for s in mission.steps
            ]
        }
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Mission {mission_id} progress: {completed}/{total} steps ({round(pct, 1)}%)",
            tool_name="get_mission_progress",
            metadata=data,
        )
    except Exception as exc:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="",
            error=str(exc),
            tool_name="get_mission_progress",
        )


@tool(
    name="pause_mission",
    description="Pause an active mission, saving state safely.",
    parameters={
        "type": "object",
        "properties": {
            "mission_id": {
                "type": "string",
                "description": "The unique ID of the mission to pause",
            }
        },
        "required": ["mission_id"],
    },
)
async def pause_mission(mission_id: str) -> ToolResult:
    """Transitions a non-terminal mission to PAUSED."""
    try:
        mission = await _get_store().load(mission_id)
        if not mission:
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Mission '{mission_id}' not found.",
                tool_name="pause_mission",
            )
        if mission.status in (MissionStatus.COMPLETED, MissionStatus.FAILED, MissionStatus.CANCELLED):
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Cannot pause mission in terminal state '{mission.status.value}'.",
                tool_name="pause_mission",
            )
        mission.status = MissionStatus.PAUSED
        await _get_store().save(mission)
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Mission '{mission_id}' paused successfully.",
            tool_name="pause_mission",
            metadata={"mission_id": mission_id, "status": "PAUSED"},
        )
    except Exception as exc:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="",
            error=str(exc),
            tool_name="pause_mission",
        )


@tool(
    name="resume_mission",
    description="Resume a paused mission.",
    parameters={
        "type": "object",
        "properties": {
            "mission_id": {
                "type": "string",
                "description": "The unique ID of the mission to resume",
            }
        },
        "required": ["mission_id"],
    },
)
async def resume_mission(mission_id: str) -> ToolResult:
    """Transitions a paused mission back to PENDING/RUNNING."""
    try:
        mission = await _get_store().load(mission_id)
        if not mission:
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Mission '{mission_id}' not found.",
                tool_name="resume_mission",
            )
        if mission.status not in (MissionStatus.PAUSED, MissionStatus.BLOCKED):
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Mission '{mission_id}' is in status '{mission.status.value}', not PAUSED.",
                tool_name="resume_mission",
            )
        mission.status = MissionStatus.PENDING
        await _get_store().save(mission)
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Mission '{mission_id}' resumed to PENDING.",
            tool_name="resume_mission",
            metadata={"mission_id": mission_id, "status": "PENDING"},
        )
    except Exception as exc:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="",
            error=str(exc),
            tool_name="resume_mission",
        )


@tool(
    name="cancel_mission",
    description="Cancel an active, pending, or paused mission. Prevents recovery from restarting it.",
    parameters={
        "type": "object",
        "properties": {
            "mission_id": {
                "type": "string",
                "description": "The unique ID of the mission to cancel",
            },
            "reason": {
                "type": "string",
                "description": "Optional cancellation reason",
                "default": "User requested cancellation",
            }
        },
        "required": ["mission_id"],
    },
)
async def cancel_mission(mission_id: str, reason: str = "User requested cancellation") -> ToolResult:
    """Cancels a mission and records the cancellation reason."""
    try:
        mission = await _get_store().load(mission_id)
        if not mission:
            return ToolResult(
                status=ToolStatus.FAILURE,
                data="",
                error=f"Mission '{mission_id}' not found.",
                tool_name="cancel_mission",
            )
        mission.status = MissionStatus.CANCELLED
        mission.metadata["cancellation_reason"] = reason
        # Mark all pending or running steps as cancelled
        for s in mission.steps:
            if s.status in (MissionStatus.PENDING, MissionStatus.RUNNING, MissionStatus.BLOCKED):
                s.status = MissionStatus.CANCELLED
                s.error = f"Mission cancelled: {reason}"
        await _get_store().save(mission)
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Mission '{mission_id}' cancelled successfully.",
            tool_name="cancel_mission",
            metadata={"mission_id": mission_id, "status": "CANCELLED", "reason": reason},
        )
    except Exception as exc:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="",
            error=str(exc),
            tool_name="cancel_mission",
        )
