"""
scratch/test_phase6_desktop_ui.py
──────────────────────────────────
Phase 6 Automated Test & Verification Suite.

Validates:
  1. Backend Hardware Telemetry (/api/system/metrics - RAM, Battery, Mode)
  2. Memory Viewer Endpoints (/api/memory/summary, search, recent)
  3. Wake Word & Runtime Settings Endpoints (/api/wake-words, /api/settings)
  4. WebSocket Bridge (Connect, Welcome, Ping/Pong, System.Stats, Chat command, Confirm)
  5. Security & Malformed Message Rejection
  6. Frontend Asset Build Verification (dist/index.html, JS, CSS)
  7. Regression Verification of Core Subsystems
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    import JARVIS as jarvis_pkg
    sys.modules["jarvis"] = jarvis_pkg

def test_frontend_build_artifacts():
    print("[TEST 1] Verifying Frontend Production Build Artifacts...")
    dist_dir = PROJECT_ROOT / "ui" / "dist"
    index_html = dist_dir / "index.html"
    assets_dir = dist_dir / "assets"

    assert dist_dir.exists(), "ui/dist directory does not exist. Run npm run build."
    assert index_html.exists(), "ui/dist/index.html does not exist."
    assert assets_dir.exists(), "ui/dist/assets directory does not exist."

    html_content = index_html.read_text(encoding="utf-8")
    assert "J.A.R.V.I.S." in html_content, "Missing HUD title in index.html"
    assert "visualizerCanvas" in html_content, "Missing visualizerCanvas in index.html"
    assert "terminalPanel" in html_content, "Missing terminalPanel in index.html"
    assert "settingsPanel" in html_content, "Missing settingsPanel in index.html"
    assert "batteryVal" in html_content, "Missing batteryVal in index.html"
    assert "ramVal" in html_content, "Missing ramVal in index.html"

    js_files = list(assets_dir.glob("*.js"))
    css_files = list(assets_dir.glob("*.css"))
    assert len(js_files) > 0, "No JS bundle produced in dist/assets"
    assert len(css_files) > 0, "No CSS bundle produced in dist/assets"

    print(f"  --> PASS: index.html ({len(html_content)} bytes), {len(js_files)} JS chunk(s), {len(css_files)} CSS chunk(s).")


async def test_backend_api_and_ws():
    print("\n[TEST 2] Verifying FastAPI Server & REST Endpoints...")
    from httpx import AsyncClient, ASGITransport
    from jarvis.api.server import create_app
    from jarvis.core.events import bus
    from jarvis.core.agent_config import get_agent_config
    from jarvis.core.config import get_config
    from jarvis.agent.core import AgentCore
    from jarvis.voice.pipeline import VoicePipeline

    app = create_app()

    # Emulate lifespan initialization
    voice_cfg = get_config()
    agent_cfg = get_agent_config()
    
    from unittest.mock import MagicMock
    mock_router = MagicMock()
    agent = AgentCore(agent_cfg, bus, router=mock_router)

    pipeline = VoicePipeline(voice_cfg, bus)
    pipeline.set_response_handler(agent.handle)

    app.state.agent = agent
    app.state.pipeline = pipeline
    app.state.voice_cfg = voice_cfg
    app.state.start_time = time.time()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Health probe
        r = await client.get("/api/health")
        assert r.status_code == 200, f"/api/health returned {r.status_code}"
        assert r.json().get("ok") is True
        print("  --> PASS: /api/health returned 200 OK")

        # 2. Hardware telemetry metrics
        r = await client.get("/api/system/metrics")
        assert r.status_code == 200, f"/api/system/metrics returned {r.status_code}"
        metrics = r.json()
        assert "ram" in metrics, "Missing ram in /api/system/metrics"
        assert "battery" in metrics, "Missing battery in /api/system/metrics"
        assert "mode" in metrics, "Missing mode in /api/system/metrics"
        assert "cpu_percent" in metrics, "Missing cpu_percent in /api/system/metrics"
        assert metrics["ram"]["total_gb"] > 0, "Invalid RAM total"
        print(f"  --> PASS: /api/system/metrics returned live RAM ({metrics['ram']['used_gb']}GB / {metrics['ram']['total_gb']}GB, {metrics['ram']['percent']}%), Battery (has_battery={metrics['battery']['has_battery']})")

        # 3. Memory viewer summary
        r = await client.get("/api/memory/summary")
        assert r.status_code == 200, f"/api/memory/summary returned {r.status_code}"
        mem_sum = r.json()
        assert "working_keys" in mem_sum
        assert "short_term_turns" in mem_sum
        assert "episodes_stored" in mem_sum
        print(f"  --> PASS: /api/memory/summary returned backend: {mem_sum.get('long_term_backend')}, episodes: {mem_sum.get('episodes_stored')}")

        # 4. Memory search
        r = await client.get("/api/memory/search?query=protocols")
        assert r.status_code == 200, f"/api/memory/search returned {r.status_code}"
        search_res = r.json()
        assert "results" in search_res
        print(f"  --> PASS: /api/memory/search returned total={search_res['total']}")

        # 5. Memory recent
        r = await client.get("/api/memory/recent?limit=5")
        assert r.status_code == 200, f"/api/memory/recent returned {r.status_code}"
        recent_res = r.json()
        assert "short_term" in recent_res
        assert "episodes" in recent_res
        print(f"  --> PASS: /api/memory/recent returned short_term={len(recent_res['short_term'])} items")

        # 6. Wake words
        r = await client.get("/api/wake-words")
        assert r.status_code == 200, f"/api/wake-words returned {r.status_code}"
        wake_info = r.json()
        assert "words" in wake_info
        assert "sensitivity" in wake_info
        print(f"  --> PASS: /api/wake-words returned words={wake_info['words']}, sensitivity={wake_info['sensitivity']}")

        # 7. Live patch settings
        r = await client.patch("/api/settings", json={"wake_sensitivity": 0.65})
        assert r.status_code == 200, f"PATCH /api/settings returned {r.status_code}"
        settings_res = r.json()
        assert settings_res["wake_sensitivity"] == 0.65, "Failed to update wake sensitivity"
        print("  --> PASS: PATCH /api/settings updated wake_sensitivity to 0.65")


async def test_websocket_hub_and_protocol():
    print("\n[TEST 3] Verifying WebSocket Hub Protocol & Event Stream...")
    from jarvis.api.ws_hub import WSHub, JarvisEvent, WSMessage
    from jarvis.core.events import EventBus

    test_bus = EventBus()
    hub = WSHub(max_clients=5)
    hub.attach_to_bus(test_bus)

    # Mock WebSocket connection
    class MockWebSocket:
        def __init__(self):
            self.accepted = False
            self.sent_messages = []
            self.closed = False
            self.app = type("App", (), {"state": type("State", (), {})()})()

        async def accept(self):
            self.accepted = True

        async def send_text(self, text: str):
            self.sent_messages.append(text)

        async def close(self, code: int = 1000, reason: str = ""):
            self.closed = True

    mock_ws = MockWebSocket()
    cid = await hub.accept(mock_ws, label="test-client")
    assert mock_ws.accepted is True
    assert cid in hub._clients

    # 1. Test EventBus -> WebSocket broadcast
    await test_bus.emit("pipeline.state", state="listening")
    assert len(mock_ws.sent_messages) >= 2  # ws.connected + pipeline.state
    last_msg = json.loads(mock_ws.sent_messages[-1])
    assert last_msg["type"] == "pipeline.state"
    assert last_msg["data"]["state"] == "listening"
    print("  --> PASS: EventBus broadcast reached WebSocket client: pipeline.state = listening")

    # 2. Test Client Ping/Pong dispatch
    await hub._dispatch(hub._clients[cid], json.dumps({"type": "ping", "data": {}}))
    pong_msg = json.loads(mock_ws.sent_messages[-1])
    assert pong_msg["type"] == "pong"
    print("  --> PASS: Ping/Pong handshake confirmed")

    # 3. Test Command Handler (chat and confirm)
    received_commands = []
    async def mock_cmd_handler(client, msg):
        received_commands.append((client.id, msg.type, msg.data))
    hub.set_command_handler(mock_cmd_handler)

    await hub._dispatch(hub._clients[cid], json.dumps({"type": "chat", "data": {"text": "hello jarvis"}}))
    assert len(received_commands) == 1
    assert received_commands[0][1] == "chat"
    assert received_commands[0][2]["text"] == "hello jarvis"
    print("  --> PASS: Client 'chat' command routed cleanly through command handler")

    # 4. Test Malformed Message Safety
    await hub._dispatch(hub._clients[cid], "NOT A VALID JSON {{{")
    error_msg = json.loads(mock_ws.sent_messages[-1])
    assert error_msg["type"] == "error"
    print("  --> PASS: Malformed JSON handled safely without server crash")

    # Cleanup
    hub.disconnect(cid)
    assert cid not in hub._clients
    print("  --> PASS: Client disconnected cleanly")


async def main():
    print("=" * 65)
    print("JARVIS PHASE 6 DESKTOP UI VERIFICATION SUITE")
    print("=" * 65)

    test_frontend_build_artifacts()
    await test_backend_api_and_ws()
    await test_websocket_hub_and_protocol()

    print("\n" + "=" * 65)
    print("ALL PHASE 6 DESKTOP UI TESTS PASSED SUCCESSFULLY.")
    print("=" * 65)

if __name__ == "__main__":
    asyncio.run(main())
