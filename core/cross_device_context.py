"""
Cross-Device Context Subsystem for J.A.R.V.I.S.
Correlates intent spoken on remote endpoints (e.g. Android phone) with
workstation host state:
- Resolves "continue what I was doing" -> recent mission / active window
- Resolves "open that PDF" -> recently accessed files
- Resolves "message him" -> relationship graph / last conversation
- Resolves "what's happening on my computer" -> system health snapshot
"""

from __future__ import annotations
import dataclasses
import datetime
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("core.cross_device_context")


@dataclasses.dataclass
class ResolvedRemoteContext:
    query: str
    source_device_id: str
    target_device_id: str
    resolved_intent: str
    confidence: float
    entity_references: Dict[str, Any]
    action_hint: Optional[str] = None


class CrossDeviceContextResolver:
    """
    Resolves entity references and temporal cross-device commands
    without creating an independent Android context engine.
    Core host remains the single authoritative context arbiter.
    """

    def __init__(
        self,
        mission_store: Optional[Any] = None,
        contacts_graph: Optional[Any] = None,
        activity_supervisor: Optional[Any] = None
    ) -> None:
        self.mission_store = mission_store
        self.contacts_graph = contacts_graph
        self.activity_supervisor = activity_supervisor

    def resolve(
        self,
        query: str,
        source_device_id: str,
        endpoint_telemetry: Optional[Dict[str, Any]] = None
    ) -> ResolvedRemoteContext:
        """
        Parses remote natural language queries and resolves cross-device references.
        """
        q_clean = query.strip().lower()

        # 1. "continue what I was doing" / "resume task"
        if any(phrase in q_clean for phrase in ["continue what i was doing", "resume task", "continue the task"]):
            active_mission = None
            if self.mission_store and hasattr(self.mission_store, "list_active_missions"):
                active = self.mission_store.list_active_missions()
                if active:
                    active_mission = active[0]

            return ResolvedRemoteContext(
                query=query,
                source_device_id=source_device_id,
                target_device_id="device_win_primary",
                resolved_intent="RESUME_MISSION",
                confidence=0.9 if active_mission else 0.5,
                entity_references={
                    "mission_id": getattr(active_mission, "mission_id", None) if active_mission else None,
                    "mission_title": getattr(active_mission, "title", None) if active_mission else None,
                },
                action_hint="Resume executing active mission DAG on primary host."
            )

        # 2. "what's happening on my computer" / "status of my pc"
        if any(phrase in q_clean for phrase in ["what's happening on my computer", "status of my pc", "pc status"]):
            return ResolvedRemoteContext(
                query=query,
                source_device_id=source_device_id,
                target_device_id="device_win_primary",
                resolved_intent="SYSTEM_TELEMETRY_SNAPSHOT",
                confidence=0.95,
                entity_references={"scope": "HOST_SYSTEM_HEALTH"},
                action_hint="Capture and stream CPU/RAM/Battery/Process telemetry to mobile."
            )

        # 3. "shut down my pc" / "turn off computer"
        if any(phrase in q_clean for phrase in ["shut down my pc", "turn off computer", "sleep my pc"]):
            return ResolvedRemoteContext(
                query=query,
                source_device_id=source_device_id,
                target_device_id="device_win_primary",
                resolved_intent="POWER_STATE_MUTATION",
                confidence=0.95,
                entity_references={"action": "SHUTDOWN", "requires_gated_confirm": True},
                action_hint="Dispatch consequential shutdown request requiring biometric/2FA confirmation."
            )

        # Default general cross-device query
        return ResolvedRemoteContext(
            query=query,
            source_device_id=source_device_id,
            target_device_id="device_win_primary",
            resolved_intent="GENERAL_CORE_QUERY",
            confidence=0.7,
            entity_references={"telemetry": endpoint_telemetry or {}},
            action_hint="Pass query to sovereign Core reasoning engine."
        )
