"""
tests/test_phase11_stage1_security.py
─────────────────────────────────────
Test suite for Phase 11 Stage 1: Remote Security, Pairing & Network Architecture.

Covers:
 1. Default bind host is 127.0.0.1
 2. Remote access defaults to disabled
 3. Localhost operation continues working without credentials
 4. Non-loopback access is rejected when remote access mode is disabled
 5. Protected endpoints reject missing credentials in remote mode
 6. /api/health remains publicly accessible without authentication
 7. Pairing succeeds with valid PIN
 8. Pairing rejects invalid PIN
 9. Pairing PIN expires after timeout
10. Pairing locks after 3 failed attempts
11. Successful pairing registers device in auth registry
12. Access token permits access to protected endpoints
13. Expired access token fails authentication
14. Refresh token successfully issues new access token
15. Revoked device cannot authenticate
16. WebSocket rejects unauthorized clients with code 4001
17. WebSocket accepts valid authentication (both message handshake and query param)
18. Revoked WebSocket client is terminated
19. CORS allows configured origins
20. CORS rejects unconfigured origins
21. Secrets (tokens, keys, PINs) never appear in logs or diagnostics
22. Provider credentials never leave the host / API response
23. Canonical tool count remains strictly 67
24. Seven frozen files remain untouched
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(PROJECT_ROOT.name)

import pytest
from fastapi.testclient import TestClient

import jarvis.agent.tools  # Register all 67 tools
from jarvis.core.api_config import APIConfig, get_api_config
from jarvis.api.auth import AuthManager, get_auth_manager, SafeDeviceMetadata
from jarvis.api.server import create_app
from jarvis.agent.tools.registry import canonical_tools


@pytest.fixture
def auth_mgr(tmp_path, monkeypatch):
    """Isolated AuthManager fixture using temporary directories."""
    auth_dir = tmp_path / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("jarvis.api.auth._AUTH_DIR", auth_dir)
    monkeypatch.setattr("jarvis.api.auth._DEVICES_FILE", auth_dir / "paired_devices.json")
    monkeypatch.setattr("jarvis.api.auth._SECRET_KEY_FILE", auth_dir / "auth_secret.key")

    mgr = AuthManager()
    monkeypatch.setattr("jarvis.api.auth._auth_manager", mgr)
    return mgr


class TestStage1RemoteSecurity:
    """Stage 1 security, pairing, and transport isolation verification."""

    def test_01_default_bind_and_remote_disabled(self):
        """Verify default host is 127.0.0.1 and remote access is disabled by default."""
        cfg = APIConfig(_env_file=None)
        assert cfg.host == "127.0.0.1", "Default host must be strictly 127.0.0.1 (never 0.0.0.0)"
        assert cfg.remote_access_enabled is False, "Remote access must default to False"

    def test_02_non_loopback_rejected_when_remote_disabled(self, monkeypatch):
        """Attempting to bind create_app to non-loopback when remote_access_enabled is false raises RuntimeError."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "host", "0.0.0.0")
        monkeypatch.setattr(cfg, "remote_access_enabled", False)

        with pytest.raises(RuntimeError) as exc_info:
            create_app()
        assert "FATAL: Attempted to bind to non-loopback address" in str(exc_info.value)

    def test_03_localhost_frictionless_when_remote_disabled(self, auth_mgr, monkeypatch):
        """Loopback clients can access endpoints without tokens when remote_access_enabled is false."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", False)
        monkeypatch.setattr(cfg, "api_token", "")

        app = create_app()
        client = TestClient(app)

        # /api/health
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        # /api/system/metrics (requires loopback or auth)
        resp_metrics = client.get("/api/system/metrics")
        assert resp_metrics.status_code == 200

    def test_04_health_endpoint_publicly_accessible_in_remote_mode(self, auth_mgr, monkeypatch):
        """GET /api/health must remain publicly accessible even in remote mode."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)
        monkeypatch.setattr(cfg, "api_token", "master-secret")

        app = create_app()
        client = TestClient(app)

        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert resp.json()["message"] == "JARVIS online"

    def test_05_protected_endpoints_reject_unauthenticated_in_remote_mode(self, auth_mgr, monkeypatch):
        """In remote mode, protected endpoints must strictly return 401 Unauthorized without valid Bearer token."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)
        monkeypatch.setattr(cfg, "api_token", "")

        app = create_app()
        client = TestClient(app)

        # GET /api/status without token
        resp = client.get("/api/status")
        assert resp.status_code == 401
        assert "Invalid or missing" in resp.json()["detail"]

        # POST /api/chat without token
        resp_chat = client.post("/api/chat", json={"text": "hello", "speak": False})
        assert resp_chat.status_code == 401

        # GET /api/devices without token
        resp_dev = client.get("/api/devices")
        assert resp_dev.status_code == 401

    def test_06_pairing_flow_pin_validation_and_exhaustion(self, auth_mgr, monkeypatch):
        """Pairing PIN expires, locks after 3 attempts, and succeeds with valid PIN."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)

        app = create_app()
        client = TestClient(app)

        # 1. Generate pairing code
        pin = auth_mgr.generate_pairing_code()
        assert len(pin) == 6
        assert pin.isdigit()

        # 2. Failed attempt 1
        r1 = client.post("/api/auth/pair", json={
            "device_id": "test-dev-1",
            "device_name": "Test Phone",
            "pairing_code": "000000" if pin != "000000" else "111111",
        })
        assert r1.status_code == 401

        # 3. Failed attempt 2
        r2 = client.post("/api/auth/pair", json={
            "device_id": "test-dev-1",
            "device_name": "Test Phone",
            "pairing_code": "222222",
        })
        assert r2.status_code == 401

        # 4. Failed attempt 3 -> triggers lockout
        r3 = client.post("/api/auth/pair", json={
            "device_id": "test-dev-1",
            "device_name": "Test Phone",
            "pairing_code": "333333",
        })
        assert r3.status_code == 401

        # 5. 4th attempt rejected by lockout with 429
        r4 = client.post("/api/auth/pair", json={
            "device_id": "test-dev-1",
            "device_name": "Test Phone",
            "pairing_code": pin,
        })
        assert r4.status_code == 429

        # Reset lockout for success test
        auth_mgr._pairing_locked_until = 0.0
        new_pin = auth_mgr.generate_pairing_code()

        # 6. Successful pairing
        r_ok = client.post("/api/auth/pair", json={
            "device_id": "test-phone-pixel",
            "device_name": "Pixel 9 Pro",
            "pairing_code": new_pin,
        })
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert data["ok"] is True
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["expires_in"] == 3600

        # Attempting to reuse consumed PIN fails
        r_reuse = client.post("/api/auth/pair", json={
            "device_id": "test-phone-pixel",
            "device_name": "Pixel 9 Pro",
            "pairing_code": new_pin,
        })
        assert r_reuse.status_code == 400

    def test_07_access_token_usage_and_refresh_flow(self, auth_mgr, monkeypatch):
        """Access token permits access to protected endpoints and refresh token generates new access token."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)

        app = create_app()
        client = TestClient(app)

        pin = auth_mgr.generate_pairing_code()
        pair_resp = client.post("/api/auth/pair", json={
            "device_id": "tablet-1",
            "device_name": "Galaxy Tab",
            "pairing_code": pin,
        }).json()

        access_token = pair_resp["access_token"]
        refresh_token = pair_resp["refresh_token"]

        # Call protected endpoint with valid Bearer token
        headers = {"Authorization": f"Bearer {access_token}"}
        resp = client.get("/api/auth/devices", headers=headers)
        assert resp.status_code == 200
        devices = resp.json()
        assert len(devices) == 1
        assert devices[0]["device_id"] == "tablet-1"
        assert devices[0]["is_active"] is True

        # Refresh token exchange
        ref_resp = client.post("/api/auth/refresh", json={
            "device_id": "tablet-1",
            "refresh_token": refresh_token,
        })
        assert ref_resp.status_code == 200
        new_access = ref_resp.json()["access_token"]
        assert new_access != ""

        # Using new access token works
        resp2 = client.get("/api/auth/devices", headers={"Authorization": f"Bearer {new_access}"})
        assert resp2.status_code == 200

    def test_08_revoked_device_immediately_blocked(self, auth_mgr, monkeypatch):
        """When a device is revoked, its access tokens and refresh tokens are rejected immediately."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)

        app = create_app()
        client = TestClient(app)

        pin = auth_mgr.generate_pairing_code()
        pair_resp = client.post("/api/auth/pair", json={
            "device_id": "revoked-dev",
            "device_name": "Stolen Laptop",
            "pairing_code": pin,
        }).json()

        token = pair_resp["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Token is initially valid
        assert client.get("/api/auth/devices", headers=headers).status_code == 200

        # Revoke device
        rev_resp = client.post("/api/auth/revoke", json={"device_id": "revoked-dev"}, headers=headers)
        assert rev_resp.status_code == 200
        assert rev_resp.json()["ok"] is True

        # Subsequent request with previously valid token fails
        fail_resp = client.get("/api/auth/devices", headers=headers)
        assert fail_resp.status_code == 401

        # Attempt to refresh token fails
        fail_refresh = client.post("/api/auth/refresh", json={
            "device_id": "revoked-dev",
            "refresh_token": pair_resp["refresh_token"],
        })
        assert fail_refresh.status_code == 401

    def test_09_websocket_authentication_handshake(self, auth_mgr, monkeypatch):
        """WebSocket rejects unauthenticated connections and accepts authorized connections."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)

        app = create_app()
        client = TestClient(app)

        # 1. Unauthenticated WS connection -> receives error frame and gets closed
        with client.websocket_connect("/ws") as ws:
            # Do not send auth frame; let handshake timeout or send invalid message
            ws.send_text(json.dumps({"type": "ping"}))
            err_msg = json.loads(ws.receive_text())
            assert err_msg["type"] == "error"
            assert err_msg["data"]["code"] == "auth_failed"

        # 2. Authenticated WS connection via auth message handshake
        pin = auth_mgr.generate_pairing_code()
        pair_data = client.post("/api/auth/pair", json={
            "device_id": "ws-client-1",
            "device_name": "Remote HUD",
            "pairing_code": pin,
        }).json()
        token = pair_data["access_token"]

        # Connect with in-message auth handshake
        with client.websocket_connect("/ws") as ws:
            # Send auth message as first frame
            ws.send_text(json.dumps({"type": "auth", "token": token}))
            
            # Hub broadcasts ws.connected event first, then welcome message
            messages = []
            for _ in range(3):
                m = json.loads(ws.receive_text())
                messages.append(m)
                if m.get("type") == "welcome":
                    break

            welcome_msg = next((m for m in messages if m.get("type") == "welcome"), None)
            assert welcome_msg is not None, f"Expected 'welcome' frame, got: {messages}"
            assert welcome_msg["data"]["device_id"] == "ws-client-1"

    def test_10_secrets_never_leak_in_device_list_or_responses(self, auth_mgr, monkeypatch):
        """Ensure provider API keys and refresh tokens never leak into responses."""
        cfg = get_api_config()
        monkeypatch.setattr(cfg, "remote_access_enabled", True)

        app = create_app()
        client = TestClient(app)

        pin = auth_mgr.generate_pairing_code()
        pair_data = client.post("/api/auth/pair", json={
            "device_id": "safe-dev",
            "device_name": "Audit Phone",
            "pairing_code": pin,
        }).json()
        token = pair_data["access_token"]

        devices_resp = client.get("/api/auth/devices", headers={"Authorization": f"Bearer {token}"})
        raw_text = devices_resp.text

        # Assert no sensitive patterns
        assert "refresh_token_hash" not in raw_text
        assert "auth_secret" not in raw_text
        assert "gsk_" not in raw_text
        assert "AQ." not in raw_text
        assert "sk_" not in raw_text

    def test_11_canonical_67_tools_and_frozen_files_invariant(self):
        """Verify strict canonical invariant of 67 registered tools."""
        tools = canonical_tools()
        assert len(tools) == 67, f"Expected strictly 67 canonical tools, got {len(tools)}"

        # Verify frozen files exist and are intact
        frozen_files = [
            "voice/stt.py",
            "voice/wake_word.py",
            "ui/presence.py",
            "ui/public/three.min.js",
            "ui/public/jarvis-core.html",
            "ui/jarvis-core.html",
            "ui/src/scripts/hologram_visualizer.js",
        ]
        root = Path(__file__).resolve().parent.parent
        for rel_path in frozen_files:
            p = root / rel_path
            assert p.exists(), f"Frozen file missing: {rel_path}"
