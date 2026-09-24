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
    host: str = Field("127.0.0.1", description="Bind address. Default is 127.0.0.1 for local security. Use 0.0.0.0 only when remote_access_enabled=True.")
    port: int = Field(8765, description="HTTP / WebSocket port")
    log_level: str = Field("info", description="uvicorn log level: debug|info|warning|error")
    reload: bool = Field(False, description="Hot-reload on code change (dev only)")

    # ── Remote Access & Authentication ────────────────────────────────────────
    remote_access_enabled: bool = Field(
        False,
        description="Master switch for LAN/remote access. When false, only loopback clients (127.0.0.1) are accepted.",
    )
    api_token: str = Field(
        "",
        description=(
            "Static master token for REST and WebSocket auth fallback. "
            "Leave empty to rely on dynamic device pairing."
        ),
    )
    auth_secret_key: str = Field(
        "",
        description="HMAC secret key used to sign session tokens. Auto-generated and persisted if empty.",
    )
    token_expire_minutes: int = Field(
        60,
        description="Lifespan of short-lived session access tokens in minutes.",
    )
    refresh_token_expire_days: int = Field(
        30,
        description="Lifespan of long-lived device refresh tokens in days.",
    )
    pairing_code_timeout_s: float = Field(
        120.0,
        description="Lifetime of 6-digit bootstrap pairing PINs in seconds.",
    )
    pairing_lockout_s: float = Field(
        300.0,
        description="Lockout duration in seconds after exhausting pairing attempts.",
    )
    pairing_max_attempts: int = Field(
        3,
        description="Maximum failed pairing attempts before lockout.",
    )

    # ── CORS ──────────────────────────────────────────────────────────────────
    cors_origins: List[str] = Field(
        default=[
            "tauri://localhost",         # Tauri desktop app
            "http://localhost:1420",     # Tauri dev server
            "http://localhost:5173",     # Vite dev server
            "http://localhost:3000",     # React / Next dev server
            "http://127.0.0.1:1420",
            "http://127.0.0.1:5173",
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
