"""
core/remote_agent_bridge.py
───────────────────────────
Remote Agent Bridge for J.A.R.V.I.S. Core.

Responsibilities:
  • Accept validated AGENT_DIRECTIVE requests from RemoteGatewayService.
  • Connect to existing AgentCore and ToolDispatcher without altering their internal contracts.
  • Manage asynchronous remote execution tasks and correlate IDs:
      client_command_id <-> correlation_id <-> mission_id <-> confirmation_id
  • Intercept and serialize tool confirmation gates (agent.confirm_required)
    into Phase 9 durable confirmation.required events for mobile endpoints.
  • Resume or cancel pending operations upon receiving user confirmation from mobile.
  • Survive remote mobile disconnection (background tasks continue uninterrupted).
  • Produce an immutable audit trail for all remote directives, authorization,
    confirmations, and completions.
  • Provide lock-screen and in-call privacy filtering helpers for mobile rendering.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.command_tracker import CommandRecord, CommandState, CommandTracker
from core.distributed_events import (
    EventPriority,
    JARVISEventEnvelope,
    SecurityClassification,
    create_event,
)
from core.missions import Mission, MissionStatus, MissionStore
try:
    from core.events import EventBus
except ImportError:
    from jarvis.core.events import EventBus

logger = logging.getLogger("core.remote_agent_bridge")


@dataclasses.dataclass
class AgentDirectiveReceipt:
    client_command_id: str
    correlation_id: str
    directive: str
    response: str
    mission_id: Optional[str] = None
    tools_used: List[str] = dataclasses.field(default_factory=list)
    security_classification: str = "INTERNAL"
    duration_s: float = 0.0
    timestamp: float = dataclasses.field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


def validate_agent_directive_payload(payload: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Validates and sanitizes an incoming AGENT_DIRECTIVE payload.
    Strips dangerous control characters, validates size and types.
    """
    if not isinstance(payload, dict):
        return None, "Payload must be a dictionary."

    directive = payload.get("directive")
    if not directive or not isinstance(directive, str):
        return None, "Missing or invalid 'directive' string in payload."

    if len(directive.encode("utf-8")) > 65536:
        return None, "Directive exceeds 64KB size limit."

    # Strip null bytes and ANSI control characters
    sanitized_directive = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", directive).strip()
    if not sanitized_directive:
        return None, "Directive is empty after sanitization."

    clean_payload = dict(payload)
    clean_payload["directive"] = sanitized_directive
    return clean_payload, None


def mask_for_mobile_context(
    response_text: str,
    classification: str = "INTERNAL",
    is_locked: bool = False,
    is_active_call: bool = False,
) -> str:
    """
    Applies lock-screen and active-call privacy filtering for remote agent responses.
    - If active call in progress: suppresses spoken response completely (returns empty string).
    - If lock screen active: masks CONFIDENTIAL and RESTRICTED responses with generic alert.
    - Otherwise returns response_text unmodified.
    """
    if is_active_call:
        return ""

    if is_locked and classification in ("CONFIDENTIAL", "RESTRICTED"):
        return "Sir, you have received confidential information on your workstation."

    return response_text


class RemoteAgentBridge:
    """
    Sovereign bridge between RemoteGatewayService and Core's AgentCore.
    """

    def __init__(
        self,
        agent_core: Any,
        mission_store: Optional[MissionStore] = None,
        bus: Optional[EventBus] = None,
        command_tracker: Optional[CommandTracker] = None,
        memory_manager: Optional[Any] = None,
    ) -> None:
        self.agent_core = agent_core
        self.mission_store = mission_store
        self.bus = bus
        self.command_tracker = command_tracker
        self.memory_manager = memory_manager or getattr(agent_core, "_memory", None)

        # In-flight directives: client_command_id -> asyncio.Task
        self._running_tasks: Dict[str, asyncio.Task] = {}

        # Pending confirmations: action_id / confirmation_id -> client_command_id
        self._action_to_command: Dict[str, str] = {}
        self._command_to_action: Dict[str, str] = {}

        # Audit trail: client_command_id -> List[Dict[str, Any]]
        self._audit_trail: Dict[str, List[Dict[str, Any]]] = {}

        # Subscribe to agent confirmation events if bus provided
        if self.bus:
            self._register_event_handlers()

    def _register_event_handlers(self) -> None:
        @self.bus.on("agent.confirm_required")
        async def _on_confirm_required(
            action_id: str = "",
            tool: str = "",
            arguments: Optional[Dict[str, Any]] = None,
            description: str = "",
            timeout_s: float = 30.0,
            **_
        ):
            cmd_id = self._action_to_command.get(action_id) or getattr(self, "_active_command_id", None)
            if cmd_id and self.command_tracker:
                conf_id = f"conf_{action_id}"
                self._action_to_command[action_id] = cmd_id
                self._command_to_action[cmd_id] = action_id
                self._record_audit(cmd_id, "CONFIRMATION_REQUIRED", {
                    "action_id": action_id,
                    "confirmation_id": conf_id,
                    "tool": tool,
                    "description": description,
                })
                self.command_tracker.transition_state(
                    cmd_id,
                    CommandState.CONFIRMATION_REQUIRED,
                    confirmation_id=conf_id,
                    authorization_decision="CONFIRM_REQUIRED",
                )

        @self.bus.on("mobile.conversation.turn")
        async def _on_mobile_conversation_turn(
            user_utterance: str = "",
            jarvis_response: str = "",
            source_device: str = "",
            **kwargs
        ):
            """
            Authoritative ingestion of mobile conversational turns into Core memory.
            Routes strictly through existing MemoryManager (ShortTermMemory + EpisodicMemory).
            This handler CANNOT mutate MissionStore, credentials, scheduler, or DeviceRegistry.
            """
            if not user_utterance and not jarvis_response:
                return

            mem = self.memory_manager or getattr(self.agent_core, "_memory", None)
            if mem and hasattr(mem, "on_turn_end"):
                try:
                    await mem.on_turn_end(
                        user_text=user_utterance,
                        response=jarvis_response,
                        tools_used=[],
                    )
                    logger.info(f"[RemoteAgentBridge] Ingested mobile turn from {source_device} into Core memory.")
                except Exception as e:
                    logger.warning(f"[RemoteAgentBridge] Failed to ingest mobile turn into memory: {e}")

    def _record_audit(self, client_command_id: str, action: str, details: Dict[str, Any]) -> None:
        if client_command_id not in self._audit_trail:
            self._audit_trail[client_command_id] = []
        entry = {
            "timestamp": time.time(),
            "action": action,
            "details": details,
        }
        self._audit_trail[client_command_id].append(entry)
        logger.info(f"[RemoteAgentBridge Audit] {client_command_id} - {action}: {details}")

    def get_audit_log(self, client_command_id: str) -> List[Dict[str, Any]]:
        return list(self._audit_trail.get(client_command_id, []))

    def set_gateway(self, gateway: Any) -> None:
        self._gateway = gateway

    async def query_core_availability(self) -> bool:
        """Deterministic check of Core's cognitive readiness."""
        if self._gateway is not None:
            if hasattr(self._gateway, "transport") and hasattr(self._gateway.transport, "is_running"):
                if not self._gateway.transport.is_running:
                    return False
        return self.agent_core is not None

    async def execute_directive(
        self,
        client_command_id: str,
        device_id: str,
        correlation_id: str,
        payload: Dict[str, Any],
        on_confirmation_required: Optional[Callable[[str, Dict[str, Any]], asyncio.Future]] = None,
    ) -> Tuple[bool, Dict[str, Any], Optional[str]]:
        """
        Executes an AGENT_DIRECTIVE through AgentCore.
        Returns: (success: bool, receipt: Dict[str, Any], error_message: Optional[str])
        """
        self._record_audit(client_command_id, "DIRECTIVE_REGISTERED", {
            "device_id": device_id,
            "correlation_id": correlation_id,
            "payload_summary": payload.get("directive", "")[:100],
        })

        if self.command_tracker:
            self.command_tracker.transition_state(client_command_id, CommandState.EXECUTING)

        self._record_audit(client_command_id, "AGENT_EXECUTING", {
            "device_id": device_id,
        })

        directive_text = payload.get("directive", "")
        t0 = time.monotonic()

        self._active_command_id = client_command_id
        # Link action ID for possible confirmation
        # AgentCore or ToolDispatcher will generate action_id
        action_id = f"act_{client_command_id[-8:]}"
        self._action_to_command[action_id] = client_command_id
        self._command_to_action[client_command_id] = action_id

        # Associate or create a mission record if requested or long-running
        prov_id = payload.get("provisional_mission_id") or payload.get("mission_id")
        mission_id = f"msn_{prov_id}" if prov_id and not prov_id.startswith("msn_") else prov_id
        if not mission_id and len(directive_text) > 40:
            mission_id = f"msn_rem_{client_command_id[-8:]}"

        if self.mission_store and mission_id:
            try:
                msn = await self.mission_store.load(mission_id)
                if not msn:
                    msn = Mission(
                        mission_id=mission_id,
                        objective=directive_text,
                        status=MissionStatus.RUNNING,
                        context={"originating_device": device_id, "client_command_id": client_command_id},
                    )
                    await self.mission_store.save(msn)
            except Exception as e:
                logger.warning(f"Could not initialize MissionStore for directive {client_command_id}: {e}")

        try:
            # Delegate to existing AgentCore.handle
            if hasattr(self.agent_core, "handle"):
                response_str = await self.agent_core.handle(directive_text)
            else:
                response_str = "AgentCore handle method not found."

            duration = time.monotonic() - t0

            # Inspect if confirmation was triggered
            record = self.command_tracker.get_command(client_command_id) if self.command_tracker else None
            if record and record.state == CommandState.CONFIRMATION_REQUIRED:
                # Return confirmation in-flight
                receipt = {
                    "client_command_id": client_command_id,
                    "correlation_id": correlation_id,
                    "status": "CONFIRMATION_REQUIRED",
                    "confirmation_id": record.confirmation_id,
                    "action_summary": directive_text,
                }
                return True, receipt, None

            # Completed successfully
            receipt = AgentDirectiveReceipt(
                client_command_id=client_command_id,
                correlation_id=correlation_id,
                directive=directive_text,
                response=response_str,
                mission_id=mission_id,
                duration_s=duration,
            ).to_dict()

            if self.mission_store and mission_id:
                try:
                    msn = await self.mission_store.load(mission_id)
                    if msn:
                        msn.status = MissionStatus.COMPLETED
                        await self.mission_store.save(msn)
                except Exception:
                    pass

            self._record_audit(client_command_id, "AGENT_COMPLETED", {
                "duration_s": duration,
                "response_preview": response_str[:120],
            })

            result_payload = dict(receipt)
            result_payload["receipt"] = receipt
            return True, result_payload, None

        except Exception as exc:
            duration = time.monotonic() - t0
            err_msg = f"AgentCore execution error: {str(exc)}"
            logger.error(err_msg, exc_info=True)

            self._record_audit(client_command_id, "AGENT_FAILED", {
                "error": str(exc),
                "duration_s": duration,
            })

            if self.mission_store and mission_id:
                try:
                    msn = await self.mission_store.load(mission_id)
                    if msn:
                        msn.status = MissionStatus.FAILED
                        await self.mission_store.save(msn)
                except Exception:
                    pass

            return False, {}, err_msg

        finally:
            self._action_to_command.pop(action_id, None)
            self._command_to_action.pop(client_command_id, None)

    async def resolve_remote_confirmation(
        self,
        client_command_id: str,
        confirmation_id: str,
        approved: bool,
    ) -> Tuple[bool, Optional[str]]:
        """
        Resolves an in-flight tool confirmation triggered during an AGENT_DIRECTIVE.
        Emits agent.confirm_resolve to resume ToolDispatcher / ReasoningEngine.
        """
        action_id = confirmation_id.replace("conf_", "")
        self._record_audit(client_command_id, "CONFIRMATION_RESOLVED", {
            "confirmation_id": confirmation_id,
            "approved": approved,
        })

        if self.bus:
            await self.bus.emit("agent.confirm_resolve", action_id=action_id, confirmed=approved)

        return True, None

    async def query_mission_status(self, mission_id: str) -> Optional[Dict[str, Any]]:
        """
        Allows remote devices (e.g. Android) to query the authoritative canonical
        mission state, progress, current step, and failure/recovery status.
        """
        if not self.mission_store:
            return None
        msn = await self.mission_store.load(mission_id)
        if not msn:
            return None
        steps_total = len(msn.steps)
        steps_completed = sum(1 for s in msn.steps if s.status.value == "COMPLETED")
        curr_step = next((s for s in msn.steps if s.status.value in ("RUNNING", "BLOCKED")), None)

        return {
            "mission_id": msn.mission_id,
            "objective": msn.objective,
            "status": msn.status.value,
            "steps_total": steps_total,
            "steps_completed": steps_completed,
            "progress_percent": round((steps_completed / steps_total * 100), 1) if steps_total > 0 else 0.0,
            "current_step": curr_step.title if curr_step else None,
            "current_step_status": curr_step.status.value if curr_step else None,
            "created_at": msn.created_at,
            "completed_at": msn.completed_at,
            "metadata": msn.metadata,
        }
