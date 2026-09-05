"""
jarvis/api/auth.py
──────────────────
Token-based authentication for REST endpoints and WebSocket connections.

If JARVIS_API_TOKEN is empty (the default), all auth checks pass.
This makes local development zero-friction while keeping the Android
connection secure once you set a token.

Usage in REST routes:
    @router.get("/secret")
    async def secret(auth: Annotated[bool, Depends(require_auth)]):
        ...

Usage for WebSocket:
    await verify_ws_token(token_from_query)
"""
from __future__ import annotations

import hmac
import logging
from typing import Annotated, Optional

from fastapi import Depends, Header, HTTPException, Query, status

from jarvis.core.api_config import get_api_config

logger = logging.getLogger(__name__)


def _token_ok(provided: Optional[str]) -> bool:
    """
    Constant-time comparison to prevent timing attacks.
    Returns True if auth is disabled (empty server token) OR tokens match.
    """
    server_token = get_api_config().api_token
    if not server_token:
        return True  # Auth disabled
    if not provided:
        return False
    return hmac.compare_digest(server_token.strip(), provided.strip())


# ── REST dependency ───────────────────────────────────────────────────────────

async def require_auth(
    authorization: Annotated[Optional[str], Header()] = None
) -> None:
    """
    FastAPI dependency for Bearer token authentication on REST routes.

    Client must send:  Authorization: Bearer <token>
    """
    token: Optional[str] = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()

    if not _token_ok(token):
        logger.warning("REST auth failure — invalid or missing token")
        raise HTTPException(
            status_code = status.HTTP_401_UNAUTHORIZED,
            detail      = "Invalid or missing token",
            headers     = {"WWW-Authenticate": "Bearer"},
        )


# ── WebSocket auth ────────────────────────────────────────────────────────────

async def verify_ws_token(token: Optional[str]) -> bool:
    """
    Validate a WebSocket connection token (passed as ?token= query param).
    Returns True if valid, False if rejected (caller should close the socket).
    """
    if _token_ok(token):
        return True
    logger.warning("WS auth failure — invalid or missing token")
    return False


# Type alias for dependency injection
AuthRequired = Annotated[None, Depends(require_auth)]
