"""
jarvis/api/auth.py
──────────────────
Token-based authentication, pairing engine, and device registry for JARVIS.

Architecture & Security:
  • Localhost (127.0.0.1) development remains zero-friction when remote access is disabled.
  • Remote / LAN mode enforces strict token verification for all non-public endpoints.
  • Cryptographically secure 6-digit bootstrap pairing code expires after 120s with 3-attempt
    lockout for 5 minutes.
  • Short-lived access tokens (HMAC signed) + long-lived hashed refresh credentials.
  • Dynamic device registration, active session tracking, and instant revocation.
  • Absolute separation of AI provider keys: provider credentials NEVER leave the Windows host.
  • Constant-time comparison for all secret verifications.
  • Zero secret leakage in logs (all diagnostics mask tokens and secrets).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import time
from typing import Annotated, Any, Dict, List, Optional, Tuple

from fastapi import Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from jarvis.core.api_config import get_api_config

logger = logging.getLogger(__name__)

# Data storage paths
_AUTH_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "auth"
_DEVICES_FILE = _AUTH_DIR / "paired_devices.json"
_SECRET_KEY_FILE = _AUTH_DIR / "auth_secret.key"


# ── Schemas ───────────────────────────────────────────────────────────────────

class DeviceRecord(BaseModel):
    device_id: str
    device_name: str
    created_at: float
    last_seen_at: float
    is_active: bool = True
    refresh_token_hash: str  # SHA-256 hash of refresh token


class SafeDeviceMetadata(BaseModel):
    device_id: str
    device_name: str
    created_at: float
    last_seen_at: float
    is_active: bool


class PairRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=128)
    device_name: str = Field(..., min_length=1, max_length=128)
    pairing_code: str = Field(..., min_length=6, max_length=6)


class PairResponse(BaseModel):
    ok: bool = True
    device_id: str
    access_token: str
    refresh_token: str
    expires_in: int
    token_type: str = "Bearer"


class RefreshRequest(BaseModel):
    device_id: str
    refresh_token: str


class RefreshResponse(BaseModel):
    ok: bool = True
    access_token: str
    expires_in: int
    token_type: str = "Bearer"


class RevokeRequest(BaseModel):
    device_id: str


# ── Key & Device Management ───────────────────────────────────────────────────

class AuthManager:
    """Singleton manager for device pairing, tokens, and revocation."""

    def __init__(self) -> None:
        _AUTH_DIR.mkdir(parents=True, exist_ok=True)
        self._secret_key: bytes = self._load_or_generate_secret_key()
        self._devices: Dict[str, DeviceRecord] = self._load_devices()
        
        # In-memory pairing state
        self._active_pairing_code: Optional[str] = None
        self._pairing_code_created_at: float = 0.0
        self._pairing_failed_attempts: int = 0
        self._pairing_locked_until: float = 0.0

    def _load_or_generate_secret_key(self) -> bytes:
        cfg = get_api_config()
        if cfg.auth_secret_key:
            return cfg.auth_secret_key.encode("utf-8")
        
        if _SECRET_KEY_FILE.exists():
            try:
                key = _SECRET_KEY_FILE.read_bytes().strip()
                if key:
                    return key
            except Exception as exc:
                logger.warning(f"Failed to read auth secret key file: {exc}")

        # Generate fresh 32-byte secret
        new_key = secrets.token_bytes(32)
        try:
            _SECRET_KEY_FILE.write_bytes(new_key)
        except Exception as exc:
            logger.warning(f"Failed to persist auth secret key file: {exc}")
        return new_key

    def _load_devices(self) -> Dict[str, DeviceRecord]:
        if not _DEVICES_FILE.exists():
            return {}
        try:
            raw = json.loads(_DEVICES_FILE.read_text(encoding="utf-8"))
            devices = {}
            for k, v in raw.items():
                devices[k] = DeviceRecord(**v)
            return devices
        except Exception as exc:
            logger.error(f"Failed to load paired devices file: {exc}")
            return {}

    def _save_devices(self) -> None:
        try:
            raw = {k: v.model_dump() for k, v in self._devices.items()}
            _DEVICES_FILE.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.error(f"Failed to persist paired devices file: {exc}")

    # ── Pairing PIN Lifecycle ─────────────────────────────────────────────────

    def generate_pairing_code(self) -> str:
        """
        Generate a secure 6-digit bootstrap pairing code.
        Never logged in plaintext.
        """
        now = time.time()
        if now < self._pairing_locked_until:
            remaining = int(self._pairing_locked_until - now)
            raise RuntimeError(f"Pairing locked. Try again in {remaining}s")

        # 6-digit cryptographically secure code
        code = f"{secrets.randbelow(1000000):06d}"
        self._active_pairing_code = code
        self._pairing_code_created_at = now
        self._pairing_failed_attempts = 0
        logger.info("New pairing PIN generated [EXPIRES_IN=120s]")
        return code

    def pair_device(
        self, device_id: str, device_name: str, code: str
    ) -> Tuple[str, str, int]:
        """
        Validates pairing code, registers device, issues access & refresh tokens.
        """
        cfg = get_api_config()
        now = time.time()

        if now < self._pairing_locked_until:
            logger.warning("Pairing attempt rejected: system locked out")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Pairing is temporarily locked due to multiple failed attempts.",
            )

        if not self._active_pairing_code or (
            now - self._pairing_code_created_at > cfg.pairing_code_timeout_s
        ):
            self._active_pairing_code = None
            logger.warning("Pairing attempt failed: PIN expired or missing")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Pairing PIN is invalid or has expired.",
            )

        # Constant-time comparison
        if not hmac.compare_digest(self._active_pairing_code, code.strip()):
            self._pairing_failed_attempts += 1
            logger.warning(
                f"Pairing failed: invalid PIN [ATTEMPT={self._pairing_failed_attempts}/{cfg.pairing_max_attempts}]"
            )
            if self._pairing_failed_attempts >= cfg.pairing_max_attempts:
                self._pairing_locked_until = now + cfg.pairing_lockout_s
                self._active_pairing_code = None
                logger.error("Pairing locked out for 5 minutes after maximum failed attempts")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid pairing code.",
            )

        # Pairing successful — consume PIN immediately
        self._active_pairing_code = None
        self._pairing_failed_attempts = 0

        # Generate refresh token (random 32 bytes hex)
        refresh_token = secrets.token_hex(32)
        refresh_hash = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()

        # Save/update device record
        rec = DeviceRecord(
            device_id=device_id,
            device_name=device_name,
            created_at=now,
            last_seen_at=now,
            is_active=True,
            refresh_token_hash=refresh_hash,
        )
        self._devices[device_id] = rec
        self._save_devices()

        access_token, expires_in = self.create_access_token(device_id)
        logger.info(f"PAIRING: SUCCESS [DEVICE_ID={device_id}]")
        return access_token, refresh_token, expires_in

    # ── Token Creation & Validation ───────────────────────────────────────────

    def create_access_token(self, device_id: str) -> Tuple[str, int]:
        cfg = get_api_config()
        expires_in = cfg.token_expire_minutes * 60
        exp = int(time.time() + expires_in)

        # Payload: {"sub": device_id, "exp": exp}
        payload = json.dumps({"sub": device_id, "exp": exp}, separators=(",", ":")).encode("utf-8")
        payload_b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")

        # Signature: HMAC-SHA256
        sig = hmac.new(self._secret_key, payload_b64.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")

        token = f"{payload_b64}.{sig_b64}"
        return token, expires_in

    def verify_access_token(self, token: Optional[str]) -> Tuple[bool, Optional[str]]:
        """
        Verifies access token HMAC signature, expiration, and active device status.
        Returns: (is_valid, device_id)
        """
        if not token:
            return False, None

        cfg = get_api_config()

        # Master static token check fallback if configured
        if cfg.api_token and hmac.compare_digest(cfg.api_token.strip(), token.strip()):
            return True, "master"

        parts = token.strip().split(".")
        if len(parts) != 2:
            return False, None

        payload_b64, sig_b64 = parts

        # Verify HMAC signature
        expected_sig = hmac.new(self._secret_key, payload_b64.encode("ascii"), hashlib.sha256).digest()
        expected_sig_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")

        if not hmac.compare_digest(expected_sig_b64, sig_b64):
            return False, None

        # Decode payload
        try:
            # Add padding back if necessary
            rem = len(payload_b64) % 4
            if rem > 0:
                payload_b64 += "=" * (4 - rem)
            payload_data = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
            device_id = payload_data.get("sub")
            exp = payload_data.get("exp", 0)
        except Exception:
            return False, None

        if time.time() > exp:
            logger.debug("Access token expired")
            return False, None

        # Check device registration & revocation status
        if device_id != "master":
            dev = self._devices.get(device_id)
            if not dev or not dev.is_active:
                logger.warning(f"Access token rejected: device revoked or unknown [DEVICE_ID={device_id}]")
                return False, None
            # Update last seen
            dev.last_seen_at = time.time()

        return True, device_id

    def refresh_access_token(self, device_id: str, refresh_token: str) -> Tuple[str, int]:
        dev = self._devices.get(device_id)
        if not dev or not dev.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Device revoked or not found.",
            )

        provided_hash = hashlib.sha256(refresh_token.strip().encode("utf-8")).hexdigest()
        if not hmac.compare_digest(dev.refresh_token_hash, provided_hash):
            logger.warning(f"Invalid refresh token for device [DEVICE_ID={device_id}]")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh token.",
            )

        dev.last_seen_at = time.time()
        self._save_devices()
        return self.create_access_token(device_id)

    def revoke_device(self, device_id: str) -> bool:
        if device_id in self._devices:
            self._devices[device_id].is_active = False
            self._save_devices()
            logger.info(f"Device revoked successfully [DEVICE_ID={device_id}]")
            return True
        return False

    def list_devices(self) -> List[SafeDeviceMetadata]:
        return [
            SafeDeviceMetadata(
                device_id=d.device_id,
                device_name=d.device_name,
                created_at=d.created_at,
                last_seen_at=d.last_seen_at,
                is_active=d.is_active,
            )
            for d in self._devices.values()
        ]


_auth_manager: Optional[AuthManager] = None


def get_auth_manager() -> AuthManager:
    global _auth_manager
    if _auth_manager is None:
        _auth_manager = AuthManager()
    return _auth_manager


# ── Dependency Helpers ────────────────────────────────────────────────────────

def is_loopback_client(client_host: Optional[str]) -> bool:
    """Check if client request originated from loopback interface."""
    if not client_host:
        return False
    return client_host in ("127.0.0.1", "localhost", "::1", "testclient")


async def require_auth(
    request: Request,
    authorization: Annotated[Optional[str], Header()] = None,
) -> None:
    """
    FastAPI dependency enforcing authentication on protected routes.
    - If remote_access_enabled is False AND client is loopback -> allow (frictionless desktop).
    - If client is non-loopback OR remote_access_enabled is True with auth configured -> enforce Bearer token.
    """
    cfg = get_api_config()
    auth_mgr = get_auth_manager()

    client_host = request.client.host if request.client else None
    is_local = is_loopback_client(client_host)

    # If remote access is disabled and request is from localhost -> permit
    if not cfg.remote_access_enabled and is_local and not cfg.api_token:
        return

    # Extract Bearer token
    token: Optional[str] = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()

    valid, dev_id = auth_mgr.verify_access_token(token)
    if not valid:
        logger.warning(f"REST auth failure — invalid or missing token [HOST={client_host}]")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def verify_ws_token(token: Optional[str]) -> Tuple[bool, Optional[str]]:
    """
    Validate a WebSocket token (used during auth message handshake or query param).
    Returns (is_valid, device_id).
    """
    if not token:
        cfg = get_api_config()
        if not cfg.remote_access_enabled and not cfg.api_token:
            return True, "localhost"
        return False, None

    auth_mgr = get_auth_manager()
    return auth_mgr.verify_access_token(token)


# Type alias for dependency injection
AuthRequired = Annotated[None, Depends(require_auth)]
