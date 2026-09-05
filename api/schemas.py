"""
jarvis/api/schemas.py
─────────────────────
Pydantic models for every REST request and response body, and the
canonical WebSocket message envelope used by all clients.

WebSocket message format (JSON):
    Server → Client (events):
        {"type": "pipeline.state",  "data": {"state": "listening", ...}, "ts": 1234.5}
        {"type": "pipeline.transcript", "data": {"text": "...", "engine": "..."}, "ts": ...}
        {"type": "pong", "data": {}, "ts": ...}

    Client → Server (commands):
        {"type": "chat",      "data": {"text": "open chrome"}}
        {"type": "speak",     "data": {"text": "Hello sir"}}
        {"type": "interrupt", "data": {}}
        {"type": "ping",      "data": {}}
        {"type": "subscribe", "data": {"events": ["pipeline.state"]}}
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ── WebSocket envelope ────────────────────────────────────────────────────────

class WSMessage(BaseModel):
    """Canonical message format for the JARVIS WebSocket protocol."""
    type: str                          # e.g. "pipeline.state", "chat"
    data: Dict[str, Any] = Field(default_factory=dict)
    ts:   float           = Field(default_factory=time.time)

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def event(cls, event_type: str, **data) -> "WSMessage":
        return cls(type=event_type, data=data)

    @classmethod
    def pong(cls) -> "WSMessage":
        return cls(type="pong", data={})

    @classmethod
    def error(cls, message: str, code: str = "error") -> "WSMessage":
        return cls(type="error", data={"message": message, "code": code})


# ── REST: /api/speak ──────────────────────────────────────────────────────────

class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=4096, description="Text for JARVIS to speak aloud")
    interrupt: bool = Field(False, description="Interrupt current speech if JARVIS is already speaking")


class SpeakResponse(BaseModel):
    queued: bool
    message: str = ""


# ── REST: /api/chat ───────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    text:   str  = Field(..., min_length=1, max_length=8192, description="Text command to send directly to the agent")
    speak:  bool = Field(True, description="Whether JARVIS should speak the response aloud")
    stream: bool = Field(False, description="Stream response tokens over WebSocket (future)")


class ChatResponse(BaseModel):
    response: str
    spoken:   bool
    duration_ms: float = 0.0


# ── REST: /api/status ─────────────────────────────────────────────────────────

class PipelineStatus(BaseModel):
    state:      str
    keyword:    str   = ""
    transcript: str   = ""
    uptime_s:   float = 0.0


class SystemStatus(BaseModel):
    pipeline:      PipelineStatus
    ws_clients:    int
    stt_engine:    str
    tts_engine:    str
    wake_engine:   str
    version:       str = "0.1.0"


# ── REST: /api/devices ────────────────────────────────────────────────────────

class AudioDevice(BaseModel):
    index:       int
    name:        str
    channels:    int
    sample_rate: float
    is_default:  bool = False


class DeviceListResponse(BaseModel):
    inputs:  List[AudioDevice]
    outputs: List[AudioDevice]


# ── REST: /api/settings ───────────────────────────────────────────────────────

class SettingsPatch(BaseModel):
    """Partial update — only the fields present in the request are changed."""
    wake_sensitivity:   Optional[float] = Field(None, ge=0.0, le=1.0)
    vad_threshold:      Optional[float] = Field(None, ge=0.0, le=1.0)
    silence_timeout_s:  Optional[float] = Field(None, gt=0.0)
    tts_engine:         Optional[str]   = None
    stt_engine:         Optional[str]   = None
    sounds_enabled:     Optional[bool]  = None
    edge_voice:         Optional[str]   = None


class SettingsResponse(BaseModel):
    wake_sensitivity:   float
    vad_threshold:      float
    silence_timeout_s:  float
    tts_engine:         str
    stt_engine:         str
    sounds_enabled:     bool
    edge_voice:         str


# ── REST: /api/system/metrics ───────────────────────────────────────────────────

class RAMMetrics(BaseModel):
    total_gb: float = 0.0
    used_gb:  float = 0.0
    percent:  float = 0.0


class BatteryMetrics(BaseModel):
    percent:       Optional[float] = None
    power_plugged: Optional[bool]  = None
    has_battery:   bool            = False


class SystemMetricsResponse(BaseModel):
    ram:         RAMMetrics
    battery:     BatteryMetrics
    cpu_percent: float = 0.0
    mode:        str   = "idle"
    uptime_s:    float = 0.0


# ── REST: /api/memory ─────────────────────────────────────────────────────────

class MemorySearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    limit: int = Field(10, ge=1, le=50)
    layer: Optional[str] = Field(None, description="working|short_term|long_term|episodic|all")


class MemoryEntry(BaseModel):
    id:         str
    content:    str
    layer:      str
    score:      float = 0.0
    created_at: float = 0.0


class MemorySearchResponse(BaseModel):
    results: List[MemoryEntry]
    total:   int


class MemorySummaryResponse(BaseModel):
    working_keys:      int  = 0
    short_term_turns:  int  = 0
    short_term_tokens: int  = 0
    episodes_stored:   int  = 0
    long_term_backend: str  = "None"
    long_term_healthy: bool = True


class MemoryRecentResponse(BaseModel):
    short_term: List[Dict[str, str]] = Field(default_factory=list)
    episodes:   List[Dict[str, Any]] = Field(default_factory=list)


# ── REST: generic responses ───────────────────────────────────────────────────

class OKResponse(BaseModel):
    ok:      bool  = True
    message: str   = "success"


class ErrorResponse(BaseModel):
    ok:      bool  = False
    message: str
    code:    str   = "error"
