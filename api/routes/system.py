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
from typing import Any, Dict, List

from fastapi import APIRouter, Request

from jarvis.api.auth import (
    AuthRequired,
    PairRequest,
    PairResponse,
    RefreshRequest,
    RefreshResponse,
    RevokeRequest,
    SafeDeviceMetadata,
    get_auth_manager,
)
from jarvis.api.schemas import (
    AudioDevice,
    BatteryMetrics,
    DeviceListResponse,
    MemoryEntry,
    MemoryRecentResponse,
    MemorySearchResponse,
    MemorySummaryResponse,
    OKResponse,
    RAMMetrics,
    SettingsPatch,
    SettingsResponse,
    SystemMetricsResponse,
    SystemStatus,
    PipelineStatus,
)


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["system"])


# ── /api/health ───────────────────────────────────────────────────────────────

@router.get("/health", response_model=OKResponse, include_in_schema=False)
async def health():
    """Lightweight liveness probe — publicly accessible."""
    return OKResponse(message="JARVIS online")


# ── /api/auth Endpoints ───────────────────────────────────────────────────────

@router.post("/auth/pair-code", response_model=Dict[str, Any])
async def generate_pairing_code(request: Request, _auth: AuthRequired):
    """
    Generate a 6-digit bootstrap pairing code.
    Protected endpoint: can only be called from authenticated local host or manager.
    """
    auth_mgr = get_auth_manager()
    code = auth_mgr.generate_pairing_code()
    # Code is returned to local caller to display on desktop HUD / terminal
    return {"ok": True, "pairing_code": code, "expires_in": 120}


@router.post("/auth/pair", response_model=PairResponse)
async def pair_device(body: PairRequest):
    """
    Public registration endpoint.
    Client submits 6-digit PIN + device details to bootstrap authentication.
    """
    auth_mgr = get_auth_manager()
    access_token, refresh_token, expires_in = auth_mgr.pair_device(
        device_id=body.device_id,
        device_name=body.device_name,
        code=body.pairing_code,
    )
    return PairResponse(
        device_id=body.device_id,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


@router.post("/auth/refresh", response_model=RefreshResponse)
async def refresh_token(body: RefreshRequest):
    """Exchange valid refresh token for a new short-lived access token."""
    auth_mgr = get_auth_manager()
    access_token, expires_in = auth_mgr.refresh_access_token(
        device_id=body.device_id,
        refresh_token=body.refresh_token,
    )
    return RefreshResponse(
        access_token=access_token,
        expires_in=expires_in,
    )


@router.get("/auth/devices", response_model=List[SafeDeviceMetadata])
async def list_devices_endpoint(_auth: AuthRequired):
    """Enumerate registered devices and their status. Never exposes secrets."""
    auth_mgr = get_auth_manager()
    return auth_mgr.list_devices()


@router.post("/auth/revoke", response_model=OKResponse)
async def revoke_device_endpoint(body: RevokeRequest, _auth: AuthRequired):
    """Immediately invalidate a device's authorization."""
    auth_mgr = get_auth_manager()
    ok = auth_mgr.revoke_device(body.device_id)
    if not ok:
        return OKResponse(ok=False, message="Device not found")
    return OKResponse(ok=True, message=f"Device {body.device_id} revoked")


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


# ── /api/system/metrics ───────────────────────────────────────────────────────

@router.get("/system/metrics", response_model=SystemMetricsResponse)
async def get_system_metrics(request: Request):
    """
    Real-time system hardware telemetry (RAM, Battery, Mode, Uptime)
    for the Phase 6 Desktop HUD status bar.
    """
    import psutil
    import time

    start_time = getattr(request.app.state, "start_time", time.time())
    uptime = max(0.0, time.time() - start_time)

    # RAM metrics via psutil
    try:
        mem = psutil.virtual_memory()
        ram = RAMMetrics(
            total_gb = round(mem.total / (1024 ** 3), 2),
            used_gb  = round(mem.used / (1024 ** 3), 2),
            percent  = float(mem.percent),
        )
    except Exception as exc:
        logger.warning(f"Failed to read RAM metrics: {exc}")
        ram = RAMMetrics()

    # Battery metrics via psutil
    try:
        batt = psutil.sensors_battery()
        if batt is not None:
            battery = BatteryMetrics(
                percent       = float(batt.percent),
                power_plugged = bool(batt.power_plugged),
                has_battery   = True,
            )
        else:
            battery = BatteryMetrics(percent=None, power_plugged=True, has_battery=False)
    except Exception as exc:
        logger.warning(f"Failed to read battery metrics: {exc}")
        battery = BatteryMetrics(percent=None, power_plugged=True, has_battery=False)

    pipeline = getattr(request.app.state, "pipeline", None)
    mode = pipeline.state.value if pipeline and hasattr(pipeline, "state") else "idle"
    cpu = psutil.cpu_percent(interval=None)

    return SystemMetricsResponse(
        ram         = ram,
        battery     = battery,
        cpu_percent = float(cpu),
        mode        = mode,
        uptime_s    = round(uptime, 1),
    )


# ── /api/memory/summary ───────────────────────────────────────────────────────

@router.get("/memory/summary", response_model=MemorySummaryResponse)
async def get_memory_summary(request: Request, _auth: AuthRequired):
    """Return memory health and layer statistics for the HUD Memory Viewer."""
    agent = getattr(request.app.state, "agent", None)
    mem   = getattr(agent, "memory", None) if agent else None

    if mem is None:
        return MemorySummaryResponse(
            long_term_backend = "Unconfigured",
            long_term_healthy = False,
        )

    try:
        status_dict = mem.status() if hasattr(mem, "status") else {}
        health_dict = await mem.health() if hasattr(mem, "health") else {}
        return MemorySummaryResponse(
            working_keys      = status_dict.get("working_keys", 0),
            short_term_turns  = status_dict.get("short_term_turns", 0),
            short_term_tokens = status_dict.get("short_term_tokens", 0),
            episodes_stored   = status_dict.get("episodes_stored", 0),
            long_term_backend = status_dict.get("long_term_backend", "None"),
            long_term_healthy = health_dict.get("long_term_healthy", True),
        )
    except Exception as exc:
        logger.error(f"Error querying memory summary: {exc}")
        return MemorySummaryResponse(
            long_term_backend = "Error",
            long_term_healthy = False,
        )


# ── /api/memory/search ────────────────────────────────────────────────────────

@router.get("/memory/search", response_model=MemorySearchResponse)
async def search_memory(
    request: Request,
    _auth:   AuthRequired,
    query:   str = "",
    top_k:   int = 10,
):
    """Search long-term semantic memory chunks for the HUD Settings panel."""
    if not query.strip():
        return MemorySearchResponse(results=[], total=0)

    agent = getattr(request.app.state, "agent", None)
    mem   = getattr(agent, "memory", None) if agent else None
    if mem is None or not hasattr(mem, "search"):
        return MemorySearchResponse(results=[], total=0)

    try:
        chunks = await mem.search(query, top_k=top_k)
        entries = [
            MemoryEntry(
                id         = getattr(c, "id", f"mem-{idx}"),
                content    = getattr(c, "content", str(c)),
                layer      = getattr(c, "layer", "long_term"),
                score      = float(getattr(c, "score", 0.0)),
                created_at = float(getattr(c, "created_at", 0.0)),
            )
            for idx, c in enumerate(chunks)
        ]
        return MemorySearchResponse(results=entries, total=len(entries))
    except Exception as exc:
        logger.error(f"Memory search failed: {exc}")
        return MemorySearchResponse(results=[], total=0)


# ── /api/memory/recent ────────────────────────────────────────────────────────

@router.get("/memory/recent", response_model=MemoryRecentResponse)
async def get_recent_memory(
    request: Request,
    _auth:   AuthRequired,
    limit:   int = 10,
):
    """Retrieve recent conversation turns and episodic log entries."""
    agent = getattr(request.app.state, "agent", None)
    mem   = getattr(agent, "memory", None) if agent else None
    if mem is None:
        return MemoryRecentResponse()

    short_turns = []
    episodes    = []

    try:
        if hasattr(mem, "_short") and hasattr(mem._short, "get_recent"):
            short_turns = mem._short.get_recent(limit)
        if hasattr(mem, "_episodic") and hasattr(mem._episodic, "_episodes"):
            episodes = list(mem._episodic._episodes[-limit:])
    except Exception as exc:
        logger.error(f"Error fetching recent memories: {exc}")

    return MemoryRecentResponse(short_term=short_turns, episodes=episodes)
