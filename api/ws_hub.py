"""
jarvis/api/ws_hub.py  (enhanced)
──────────────────────────────────
WebSocket connection manager and EventBus bridge.

New additions vs previous build (sourced from old core/websocket_hub.py):
  • JarvisEvent  — comprehensive str-enum of every standard system event
  • ConnectionType — enum tagging UI / mobile / internal connections
  • Per-connection type tracking + target_type filtering in broadcast()
  • on_event() helper for typed internal subscriptions
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

from fastapi import WebSocket, WebSocketDisconnect

from jarvis.api.schemas import WSMessage
from jarvis.core.events import EventBus

logger = logging.getLogger(__name__)


# ── Canonical event catalogue ─────────────────────────────────────────────────

class JarvisEvent(str, Enum):
    """
    Every standard JARVIS event string in one place.

    Usage:
        await hub.broadcast(JarvisEvent.TTS_START, {"text": "Hello, sir."})
        hub.on_event(JarvisEvent.WAKE_WORD_DETECTED, my_handler)

    All old-codebase modules that referenced core.websocket_hub.JarvisEvent
    can import this directly:
        from jarvis.api.ws_hub import JarvisEvent
    """
    # ── Voice ─────────────────────────────────────────────────────────────
    WAKE_WORD_DETECTED    = "wake_word.detected"
    STT_COMPLETE          = "stt.complete"
    TTS_START             = "tts.start"
    TTS_COMPLETE          = "tts.complete"
    TTS_INTERRUPTED       = "tts.interrupted"

    # ── Pipeline state ────────────────────────────────────────────────────
    PIPELINE_STATE        = "pipeline.state"
    PIPELINE_TRANSCRIPT   = "pipeline.transcript"
    PIPELINE_WAKE         = "pipeline.wake"
    PIPELINE_TTS_START    = "pipeline.tts_start"
    PIPELINE_TTS_END      = "pipeline.tts_end"

    # ── Commands ──────────────────────────────────────────────────────────
    COMMAND_RECEIVED      = "command.received"
    COMMAND_PROCESSING    = "command.processing"
    COMMAND_COMPLETE      = "command.complete"
    CONFIRMATION_NEEDED   = "confirmation.required"
    CONFIRMATION_RECEIVED = "confirmation.received"

    # ── Tasks / missions ──────────────────────────────────────────────────
    TASK_PLANNED          = "task.planned"
    TASK_STEP_START       = "task.step.start"
    TASK_STEP_COMPLETE    = "task.step.complete"
    TASK_FAILED           = "task.failed"
    TASK_SELF_CORRECTING  = "task.self_correcting"
    MISSION_STARTED       = "mission.started"
    MISSION_STEP_START    = "mission.step.start"
    MISSION_COMPLETE      = "mission.complete"

    # ── JARVIS lifecycle ──────────────────────────────────────────────────
    JARVIS_READY          = "jarvis.ready"
    JARVIS_SLEEPING       = "jarvis.sleeping"
    JARVIS_WAKING         = "jarvis.waking"
    JARVIS_SHUTDOWN       = "jarvis.shutdown"
    MODE_TO_LOCAL         = "mode.switch.local"
    MODE_TO_CLOUD         = "mode.switch.cloud"

    # ── Agent ─────────────────────────────────────────────────────────────
    AGENT_THINKING        = "agent.thinking"
    AGENT_RESPONSE        = "agent.response"
    AGENT_TOOL_CALLS      = "agent.tool_calls"
    AGENT_TOOL_RESULT     = "agent.tool_result"
    AGENT_MESSAGE_SENT    = "agent.message.sent"
    AGENT_STATUS_CHANGED  = "agent.status_changed"
    AGENT_CONFIRM_NEEDED  = "agent.confirm_required"

    # ── System monitors ───────────────────────────────────────────────────
    BATTERY_LOW           = "system.battery.low"
    RAM_HIGH              = "system.ram.high"
    USB_CONNECTED         = "system.usb.connected"
    USB_DISCONNECTED      = "system.usb.disconnected"
    NETWORK_LOST          = "network.lost"
    NETWORK_RESTORED      = "network.restored"
    SYSTEM_STATS          = "system.stats"
    THREAT_DETECTED       = "security.threat.detected"

    # ── Memory ────────────────────────────────────────────────────────────
    MEMORY_SAVED          = "memory.saved"
    MEMORY_ARCHIVED       = "memory.archived"
    PREFERENCE_LEARNED    = "memory.preference.learned"

    # ── Intelligence / SCOUT ─────────────────────────────────────────────
    INTELLIGENCE_ALERT    = "intelligence.alert"

    # ── Workflows ─────────────────────────────────────────────────────────
    WORKFLOW_STARTED      = "workflow.started"
    WORKFLOW_COMPLETE     = "workflow.complete"
    WORKFLOW_FAILED       = "workflow.failed"
    BRIEFING_READY        = "briefing.ready"

    # ── Vision / camera ───────────────────────────────────────────────────
    CAMERA_SESSION_STARTED = "vision.camera.session_started"
    CAMERA_SESSION_ENDED   = "vision.camera.session_ended"

    # ── WebSocket meta ────────────────────────────────────────────────────
    WS_CONNECTED          = "ws.connected"
    WS_DISCONNECTED       = "ws.disconnected"


# ── Connection type ────────────────────────────────────────────────────────────

class ConnectionType(str, Enum):
    """Tag each WebSocket connection so broadcasts can be targeted by client type."""
    UI       = "ui"        # Tauri desktop app
    MOBILE   = "mobile"    # Android / React Native app
    INTERNAL = "internal"  # Internal service (tests, scripts)


# ── Client record ─────────────────────────────────────────────────────────────

@dataclass
class WSClient:
    id:              str
    ws:              WebSocket
    connection_type: ConnectionType = ConnectionType.UI
    connected_at:    float          = field(default_factory=time.time)
    last_ping:       float          = field(default_factory=time.time)
    subscribed:      Set[str]       = field(default_factory=set)
    label:           str            = ""

    @property
    def is_subscribed_to_all(self) -> bool:
        return len(self.subscribed) == 0

    def wants(self, event_type: str) -> bool:
        return self.is_subscribed_to_all or event_type in self.subscribed


# ── Hub ────────────────────────────────────────────────────────────────────────

class WSHub:
    """
    WebSocket connection manager.

    Usage:
        hub = WSHub(max_clients=16)
        hub.attach_to_bus(bus)
        hub.set_command_handler(my_handler)
        await hub.accept(websocket, label="tauri", connection_type=ConnectionType.UI)
    """

    def __init__(self, max_clients: int = 16, heartbeat_s: float = 20.0) -> None:
        self._clients:    Dict[str, WSClient] = {}
        self._max         = max_clients
        self._heartbeat_s = heartbeat_s
        self._cmd_handler: Optional[Callable] = None
        self._event_handlers: Dict[str, List[Callable]] = {}
        self._lock        = asyncio.Lock()

    # ── Setup ─────────────────────────────────────────────────────────────

    def attach_to_bus(self, bus: EventBus) -> None:
        """Bridge every EventBus event to all connected WebSocket clients."""
        @bus.on("*")
        async def _bridge(_event: str, **data):
            await self.broadcast(_event, data)

        bus.on("ws.send", self._handle_direct_send)
        logger.info("WSHub attached to EventBus — broadcasting all events.")

    async def _handle_direct_send(
        self,
        client_id: Optional[str] = None,
        **data,
    ) -> None:
        msg_type = data.pop("type", "notification")
        if client_id:
            await self.send_to(client_id, msg_type, **data)
        else:
            await self.broadcast(msg_type, data)

    def set_command_handler(self, handler: Callable) -> None:
        """Register handler for client→server commands. Signature: async def(client, msg)."""
        self._cmd_handler = handler

    def on_event(self, event: "JarvisEvent | str", handler: Callable) -> None:
        """
        Register an internal handler that fires when a specific event is broadcast.
        Useful for internal services that want typed event subscriptions.
        """
        key = event.value if isinstance(event, JarvisEvent) else event
        self._event_handlers.setdefault(key, []).append(handler)

    # ── Connection lifecycle ──────────────────────────────────────────────

    async def accept(
        self,
        ws:              WebSocket,
        label:           str            = "",
        connection_type: ConnectionType = ConnectionType.UI,
    ) -> str:
        """Accept a new WebSocket connection. Returns the assigned client_id."""
        async with self._lock:
            if len(self._clients) >= self._max:
                from starlette.websockets import WebSocketState
                if ws.client_state != WebSocketState.CONNECTED:
                    await ws.accept()
                await ws.close(code=1013, reason="Max clients reached")
                raise RuntimeError("WSHub at max capacity")

            from starlette.websockets import WebSocketState
            if ws.client_state != WebSocketState.CONNECTED:
                await ws.accept()
            cid    = str(uuid.uuid4())[:8]
            client = WSClient(
                id=cid, ws=ws,
                connection_type=connection_type,
                label=label or cid,
            )
            self._clients[cid] = client

        logger.info(
            f"WS connected  id={cid}  type={connection_type.value}  "
            f"label={label}  total={len(self._clients)}"
        )
        await self.broadcast(
            JarvisEvent.WS_CONNECTED,
            {"client_id": cid, "type": connection_type.value, "total": len(self._clients)},
        )
        return cid

    def disconnect(self, client_id: str) -> None:
        removed = self._clients.pop(client_id, None)
        if removed:
            logger.info(f"WS disconnected  id={client_id}  total={len(self._clients)}")

    # ── Receive loop ──────────────────────────────────────────────────────

    async def listen(self, client_id: str) -> None:
        """Drive the receive loop for one client. Returns on disconnect."""
        client = self._clients.get(client_id)
        if client is None:
            return

        hb_task = asyncio.create_task(self._heartbeat(client_id))
        try:
            while True:
                raw = await client.ws.receive_text()
                await self._dispatch(client, raw)
        except WebSocketDisconnect:
            logger.debug(f"WS clean disconnect  id={client_id}")
        except Exception as exc:
            logger.warning(f"WS error  id={client_id}: {exc}")
        finally:
            hb_task.cancel()
            self.disconnect(client_id)

    async def _dispatch(self, client: WSClient, raw: str) -> None:
        try:
            payload = json.loads(raw)
            msg     = WSMessage(**payload)
        except Exception as exc:
            await self.send_to(client.id, "error", message=f"Invalid message: {exc}")
            return

        client.last_ping = time.time()

        match msg.type:
            case "ping":
                await self.send_to(client.id, "pong")
            case "subscribe":
                events = msg.data.get("events", [])
                client.subscribed = set(events)
                logger.debug(f"Client {client.id} subscribed to {events or 'all'}")
            case "label":
                client.label = msg.data.get("label", client.id)
            case _:
                if self._cmd_handler:
                    try:
                        await self._cmd_handler(client, msg)
                    except Exception as exc:
                        logger.error(f"Command handler error: {exc}", exc_info=True)
                        await self.send_to(client.id, "error", message=str(exc))

    # ── Heartbeat ─────────────────────────────────────────────────────────

    async def _heartbeat(self, client_id: str) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_s)
            client = self._clients.get(client_id)
            if client is None:
                break
            stale = time.time() - client.last_ping
            if stale > self._heartbeat_s * 2.5:
                logger.warning(f"WS heartbeat timeout  id={client_id} ({stale:.0f}s)")
                try:
                    await client.ws.close(code=1001)
                except Exception:
                    pass
                self.disconnect(client_id)
                break
            try:
                await client.ws.send_text(WSMessage.pong().to_json())
            except Exception:
                self.disconnect(client_id)
                break

    # ── Broadcast ─────────────────────────────────────────────────────────

    async def broadcast(
        self,
        event_type:  "JarvisEvent | str",
        data:        "dict | None"  = None,
        target_type: Optional[ConnectionType] = None,
        target_id:   Optional[str]            = None,
    ) -> None:
        """
        Broadcast an event to all matching clients.

        Args:
            event_type:  JarvisEvent enum value or raw string.
            data:        Payload dict.
            target_type: If set, only send to clients of this ConnectionType.
            target_id:   If set, only send to this specific client_id.
        """
        if not self._clients:
            return

        # Normalise event type
        evt_str = event_type.value if isinstance(event_type, JarvisEvent) else event_type
        msg     = WSMessage(type=evt_str, data=data or {}).to_json()
        dead: List[str] = []

        for cid, client in list(self._clients.items()):
            if target_id  and cid != target_id:
                continue
            if target_type and client.connection_type != target_type:
                continue
            if not client.wants(evt_str):
                continue
            try:
                await client.ws.send_text(msg)
            except Exception:
                dead.append(cid)

        for cid in dead:
            logger.debug(f"Removing dead WS client  id={cid}")
            self.disconnect(cid)

        # Notify internal event handlers
        for handler in self._event_handlers.get(evt_str, []):
            try:
                if inspect.iscoroutinefunction(handler):
                    await handler(data or {})
                else:
                    handler(data or {})
            except Exception as exc:
                logger.error(f"Internal event handler error [{evt_str}]: {exc}")

    async def send_to(
        self,
        client_id:  str,
        event_type: "JarvisEvent | str",
        **data,
    ) -> bool:
        """Send a targeted message to a single client. Returns False if not found."""
        client = self._clients.get(client_id)
        if client is None:
            return False
        evt_str = event_type.value if isinstance(event_type, JarvisEvent) else event_type
        try:
            msg = WSMessage(type=evt_str, data=data).to_json()
            await client.ws.send_text(msg)
            return True
        except Exception as exc:
            logger.warning(f"send_to failed  id={client_id}: {exc}")
            self.disconnect(client_id)
            return False

    # ── Introspection ─────────────────────────────────────────────────────

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def client_info(self) -> List[dict]:
        return [
            {
                "id":           c.id,
                "label":        c.label,
                "type":         c.connection_type.value,
                "connected_s":  round(time.time() - c.connected_at, 1),
                "subscribed":   list(c.subscribed) or ["*"],
            }
            for c in self._clients.values()
        ]

    def clients_by_type(self, connection_type: ConnectionType) -> List[WSClient]:
        return [c for c in self._clients.values() if c.connection_type == connection_type]


# ── Global singleton ──────────────────────────────────────────────────────────
hub = WSHub()
