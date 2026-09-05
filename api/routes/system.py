"""
jarvis/api/routes/system.py
───────────────────────────
System-level REST endpoints.

GET  /api/status        — pipeline state, WS client count, engine info
GET  /api/health        — lightweight liveness probe (for Android reconnect logic)
GET  /api/devices       — enumerate audio input/output devices
GET  /api/settings      — current runtime config snapshot
PATCH /api/settings     — live-update selected config fields
POST /api/restart       — graceful pipeline restart (without server restart)
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from jarvis.api.auth import AuthRequired
from jarvis.api.schemas import (
    AudioDevice,
    DeviceListResponse,
    OKResponse,
    SettingsPatch,
    SettingsResponse,
    SystemStatus,
    PipelineStatus,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["system"])


# ── /api/health ───────────────────────────────────────────────────────────────

@router.get("/health", response_model=OKResponse, include_in_schema=False)
async def health():
    """Lightweight liveness probe — no auth required."""
    return OKResponse(message="JARVIS online")


# ── /api/status ───────────────────────────────────────────────────────────────

@router.get("/status", response_model=SystemStatus)
async def status(request: Request, _auth: AuthRequired):
    """Full system status — pipeline state, client count, active engines."""
    pipeline = request.app.state.pipeline
    hub      = request.app.state.hub
    cfg      = request.app.state.voice_cfg

    pipe_status = pipeline.status_dict()

    return SystemStatus(
        pipeline   = PipelineStatus(**pipe_status),
        ws_clients = hub.client_count,
        stt_engine = cfg.stt_engine,
        tts_engine = cfg.tts_engine,
        wake_engine = cfg.wake_engine,
    )


# ── /api/devices ──────────────────────────────────────────────────────────────

@router.get("/devices", response_model=DeviceListResponse)
async def list_devices(_auth: AuthRequired):
    """
    Enumerate available audio input and output devices via sounddevice.
    Use the returned 'index' values to set JARVIS_INPUT_DEVICE_INDEX in .env.
    """
    try:
        import sounddevice as sd  # type: ignore

        raw          = sd.query_devices()
        default_in   = sd.default.device[0]
        default_out  = sd.default.device[1]
        inputs, outputs = [], []

        for i, dev in enumerate(raw):
            if dev["max_input_channels"] > 0:
                inputs.append(AudioDevice(
                    index       = i,
                    name        = dev["name"],
                    channels    = dev["max_input_channels"],
                    sample_rate = dev["default_samplerate"],
                    is_default  = (i == default_in),
                ))
            if dev["max_output_channels"] > 0:
                outputs.append(AudioDevice(
                    index       = i,
                    name        = dev["name"],
                    channels    = dev["max_output_channels"],
                    sample_rate = dev["default_samplerate"],
                    is_default  = (i == default_out),
                ))
        return DeviceListResponse(inputs=inputs, outputs=outputs)

    except Exception as exc:
        logger.error(f"Device enumeration failed: {exc}")
        return DeviceListResponse(inputs=[], outputs=[])


# ── /api/settings ─────────────────────────────────────────────────────────────

@router.get("/settings", response_model=SettingsResponse)
async def get_settings(request: Request, _auth: AuthRequired):
    """Return a snapshot of the current runtime voice config."""
    cfg = request.app.state.voice_cfg
    return SettingsResponse(
        wake_sensitivity  = cfg.wake_sensitivity,
        vad_threshold     = cfg.vad_threshold,
        silence_timeout_s = cfg.silence_timeout_s,
        tts_engine        = cfg.tts_engine,
        stt_engine        = cfg.stt_engine,
        sounds_enabled    = cfg.sounds_enabled,
        edge_voice        = cfg.edge_voice,
    )


@router.patch("/settings", response_model=SettingsResponse)
async def patch_settings(
    body:    SettingsPatch,
    request: Request,
    _auth:   AuthRequired,
):
    """
    Live-update selected config fields without restarting JARVIS.

    Changes apply immediately to the pipeline's internal state.
    They are NOT persisted to .env — add them there for permanent effect.
    """
    cfg      = request.app.state.voice_cfg
    pipeline = request.app.state.pipeline
    changed  = []

    for field_name, value in body.model_dump(exclude_none=True).items():
        old = getattr(cfg, field_name, None)
        if old != value:
            setattr(cfg, field_name, value)
            changed.append(f"{field_name}: {old!r} → {value!r}")

    if changed:
        logger.info(f"Settings updated live: {', '.join(changed)}")
        # Propagate VAD threshold change to the live VAD engine
        if body.vad_threshold is not None and pipeline._vad:
            pipeline._vad._threshold = body.vad_threshold

    return await get_settings(request, _auth)


# ── /api/restart ──────────────────────────────────────────────────────────────

@router.post("/restart", response_model=OKResponse)
async def restart_pipeline(request: Request, _auth: AuthRequired):
    """
    Gracefully restart the voice pipeline (stop + re-init + start).
    Useful after changing the mic device or switching STT/TTS engine.
    All WebSocket clients remain connected.
    """
    import asyncio
    pipeline = request.app.state.pipeline
    task     = request.app.state.pipeline_task

    logger.info("Pipeline restart requested via REST")

    # Cancel existing pipeline task
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    await pipeline.stop()

    # Re-initialise and restart
    await pipeline._init_engines()
    request.app.state.pipeline_task = asyncio.create_task(pipeline.start())

    logger.info("Pipeline restarted successfully")
    return OKResponse(message="Pipeline restarted")
