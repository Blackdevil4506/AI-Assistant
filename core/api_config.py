"""
jarvis/core/api_config.py
─────────────────────────
Configuration for the FastAPI + WebSocket server layer.
Env prefix: JARVIS_API_

Example .env additions:
    JARVIS_API_PORT=8765
    JARVIS_API_TOKEN=mysecrettoken
    JARVIS_API_CORS_ORIGINS=["tauri://localhost","http://localhost:1420"]
"""
from __future__ import annotations

import json
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class APIConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_prefix="JARVIS_API_",
        extra="ignore",
    )

    # ── Server ────────────────────────────────────────────────────────────────
    host: str = Field("0.0.0.0", description="Bind address. Use 127.0.0.1 for local-only.")
    port: int = Field(8765, description="HTTP / WebSocket port")
    log_level: str = Field("info", description="uvicorn log level: debug|info|warning|error")
    reload: bool = Field(False, description="Hot-reload on code change (dev only)")

    # ── Authentication ────────────────────────────────────────────────────────
    api_token: str = Field(
        "",
        description=(
            "Bearer token for REST and WebSocket auth. "
            "Leave empty to disable auth (LAN / dev use). "
            "For Android: set a strong random token and share it once."
        ),
    )

    # ── CORS ──────────────────────────────────────────────────────────────────
    cors_origins: List[str] = Field(
        default=[
            "tauri://localhost",         # Tauri desktop app
            "http://localhost:1420",     # Tauri dev server
            "http://localhost:5173",     # Vite dev server
            "http://localhost:3000",     # React / Next dev server
        ],
        description="Allowed CORS origins for browser clients",
    )

    # ── WebSocket ─────────────────────────────────────────────────────────────
    ws_heartbeat_s: float = Field(
        20.0, description="Interval between server→client ping frames (seconds)"
    )
    ws_max_clients: int = Field(
        16, description="Maximum simultaneous WebSocket connections"
    )

    # ── Validators ────────────────────────────────────────────────────────────
    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return [o.strip() for o in v.split(",")]
        return v


_api_config: Optional[APIConfig] = None


def get_api_config() -> APIConfig:
    global _api_config
    if _api_config is None:
        _api_config = APIConfig()
    return _api_config
