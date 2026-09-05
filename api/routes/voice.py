"""
jarvis/api/routes/voice.py
──────────────────────────
Voice-related REST endpoints and the main WebSocket endpoint.

POST /api/speak         — directly trigger TTS (proactive announcements)
POST /api/chat          — send text command to the agent (bypasses STT)
POST /api/interrupt     — interrupt current TTS playback
GET  /api/wake-words    — list configured wake words
WS   /ws               — WebSocket endpoint for real-time bidirectional comms
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, List, Optional

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect

from jarvis.api.auth import AuthRequired, verify_ws_token
from jarvis.api.schemas import (
    ChatRequest,
    ChatResponse,
    OKResponse,
    SpeakRequest,
    SpeakResponse,
    WSMessage,
)
from jarvis.api.ws_hub import WSClient

logger = logging.getLogger(__name__)
router = APIRouter(tags=["voice"])


# ── /api/speak ────────────────────────────────────────────────────────────────

@router.post("/api/speak", response_model=SpeakResponse)
async def speak(
    body:    SpeakRequest,
    request: Request,
    _auth:   AuthRequired,
):
    """
    Make JARVIS speak a sentence immediately.
    Used for proactive announcements (e.g. "Your build has failed, sir.").
    """
    pipeline = request.app.state.pipeline

    if body.interrupt and pipeline.is_speaking:
        # Signal the interrupt event so the playback loop stops early
        pipeline._interrupt.set()
        await asyncio.sleep(0.1)  # brief pause for the audio to stop

    asyncio.create_task(pipeline.speak(body.text))
    return SpeakResponse(queued=True, message="TTS queued")


# ── /api/chat ─────────────────────────────────────────────────────────────────

@router.post("/api/chat", response_model=ChatResponse)
async def chat(
    body:    ChatRequest,
    request: Request,
    _auth:   AuthRequired,
):
    """
    Send a text command directly to the JARVIS agent, bypassing STT.

    This is the programmatic equivalent of speaking a command.
    The agent's response is returned in the JSON body AND spoken aloud
    (unless speak=false).

    Useful for:
      • Android app text input
      • Scripted automations
      • Testing agent responses without a microphone
    """
    pipeline = request.app.state.pipeline
    t0       = time.monotonic()

    if pipeline._response_handler is None:
        return ChatResponse(
            response    = "No agent connected yet.",
            spoken      = False,
            duration_ms = 0.0,
        )

    try:
        response_text = await pipeline._response_handler(body.text)
    except Exception as exc:
        logger.error(f"Chat handler error: {exc}", exc_info=True)
        return ChatResponse(
            response    = f"Agent error: {exc}",
            spoken      = False,
            duration_ms = round((time.monotonic() - t0) * 1000, 1),
        )

    spoken = False
    if body.speak and response_text:
        asyncio.create_task(pipeline.speak(response_text))
        spoken = True

    return ChatResponse(
        response    = response_text or "",
        spoken      = spoken,
        duration_ms = round((time.monotonic() - t0) * 1000, 1),
    )


# ── /api/interrupt ────────────────────────────────────────────────────────────

@router.post("/api/interrupt", response_model=OKResponse)
async def interrupt(request: Request, _auth: AuthRequired):
    """
    Interrupt JARVIS mid-sentence.
    If not currently speaking, this is a no-op.
    """
    pipeline = request.app.state.pipeline
    if pipeline.is_speaking:
        pipeline._interrupt.set()
        return OKResponse(message="Interrupt signal sent")
    return OKResponse(message="Not speaking — no-op")


# ── /api/wake-words ───────────────────────────────────────────────────────────

@router.get("/api/wake-words")
async def wake_words(request: Request, _auth: AuthRequired) -> dict:
    """Return the list of configured wake words."""
    cfg = request.app.state.voice_cfg
    return {
        "words":  cfg.wake_words,
        "engine": cfg.wake_engine,
        "sensitivity": cfg.wake_sensitivity,
    }


# ── WebSocket endpoint ────────────────────────────────────────────────────────

@router.websocket("/ws")
async def websocket_endpoint(
    ws:    WebSocket,
    request: Request,
    token: Annotated[Optional[str], Query()] = None,
    label: Annotated[Optional[str], Query()] = None,
):
    """
    Main WebSocket endpoint.

    Connect: ws://localhost:8765/ws?token=<api_token>&label=tauri

    Server→client events (all EventBus events):
        pipeline.state       {"state": "listening|transcribing|thinking|speaking|idle"}
        pipeline.transcript  {"text": "...", "engine": "groq/whisper-large-v3"}
        pipeline.wake        {"keyword": "jarvis", "score": 0.93}
        pipeline.tts_start   {"text": "..."}
        pipeline.tts_end     {"duration_s": 1.4}
        agent.response       {"text": "..."}
        system.alert         {"level": "warning", "message": "..."}

    Client→server commands:
        ping                          → pong
        chat      {"text": "..."}    → invokes agent, fires agent.response
        speak     {"text": "..."}    → triggers TTS directly
        interrupt {}                 → stops current speech
        subscribe {"events": [...]}  → filter to specific event types
        label     {"label": "..."}   → set human-readable client name
    """
    if not await verify_ws_token(token):
        await ws.accept()
        await ws.send_text(WSMessage.error("Unauthorized", "auth_failed").to_json())
        await ws.close(code=4001)
        return

    hub      = request.app.state.hub
    pipeline = request.app.state.pipeline

    try:
        client_id = await hub.accept(ws, label=label or "")
    except RuntimeError as exc:
        logger.warning(f"WS accept rejected: {exc}")
        return

    # Register command handler for this hub (idempotent)
    hub.set_command_handler(_make_command_handler(pipeline))

    # Send a "welcome" snapshot so the client knows current state immediately
    await hub.send_to(
        client_id,
        "welcome",
        state      = pipeline.state.value,
        client_id  = client_id,
        wake_words = request.app.state.voice_cfg.wake_words,
    )

    # Send initial system telemetry snapshot
    try:
        import psutil
        mem = psutil.virtual_memory()
        batt = psutil.sensors_battery()
        await hub.send_to(
            client_id,
            "system.stats",
            ram={
                "total_gb": round(mem.total / (1024 ** 3), 2),
                "used_gb":  round(mem.used / (1024 ** 3), 2),
                "percent":  float(mem.percent),
            },
            battery={
                "percent":       float(batt.percent) if batt else None,
                "power_plugged": bool(batt.power_plugged) if batt else True,
                "has_battery":   batt is not None,
            },
            cpu_percent=float(psutil.cpu_percent(interval=None)),
            mode=pipeline.state.value if hasattr(pipeline, "state") else "idle",
            timestamp=time.time(),
        )
    except Exception as exc:
        logger.debug(f"Initial stats send failed: {exc}")


    # Block here until the client disconnects
    await hub.listen(client_id)


def _make_command_handler(pipeline):
    """
    Returns the command handler for client → server messages.
    Closed over the pipeline instance.
    """
    async def _handler(client: WSClient, msg: WSMessage) -> None:
        match msg.type:

            case "confirm":
                # User approving/denying a tool confirmation dialog
                action_id = msg.data.get("action_id", "")
                confirmed = bool(msg.data.get("confirmed", False))
                if action_id and hasattr(client.ws, "app"):
                    pass  # relay handled below via pipeline reference
                # Relay to dispatcher via agent stored on app.state
                # (pipeline holds a reference to the agent's dispatcher indirectly)
                from jarvis.core.events import bus as _bus
                await _bus.emit(
                    "agent.confirm_resolve",
                    action_id = action_id,
                    confirmed = confirmed,
                )

            case "chat":
                text = msg.data.get("text", "").strip()
                if not text:
                    return
                if pipeline._response_handler:
                    response = await pipeline._response_handler(text)
                    if response:
                        await pipeline.speak(response)
                        from jarvis.core.events import bus
                        await bus.emit("agent.response", text=response)

            case "speak":
                text = msg.data.get("text", "").strip()
                if text:
                    asyncio.create_task(pipeline.speak(text))

            case "interrupt":
                if pipeline.is_speaking:
                    pipeline._interrupt.set()

            case _:
                logger.debug(f"Unknown WS command from {client.id}: {msg.type}")

    return _handler
