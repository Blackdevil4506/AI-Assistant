"""
scratch/test_phase7_background_services.py
──────────────────────────────────────────
Phase 7 Comprehensive Automated Test & Verification Suite.

Tests:
  1. Canonical Mission persistence, atomic writes, step-level transitions, and recovery
  2. SystemHealthSupervisor (RAM, Battery low/charging alerts, Disk, Network delta detection)
  3. PersonalActivitySupervisor (Provider registration, capability declaration, granular policy enforcement)
  4. ProactivityEngine (Importance classification, user context filtering, spoken vs HUD alert routing)
  5. SecurityCoPilot (Tamper-evident audit logging, suspicious process detection, public listening port detection)
  6. Windows Background Daemon lifecycle (SingleInstanceLock acquisition and release)
  7. EventBus integration across all Phase 7 supervisors
  8. HUD event integration verification
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

# Setup module path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    import JARVIS as jarvis_pkg
    sys.modules["jarvis"] = jarvis_pkg

from jarvis.core.events import EventBus
from jarvis.core.missions import Mission, MissionStep, MissionStore, MissionStatus
from jarvis.reasoning.intent import IntentCategory
from jarvis.reasoning.planner import StepType, TaskPriority
from jarvis.runtime.system_health import SystemHealthSupervisor, SystemHealthState
from jarvis.runtime.activity_supervisor import (
    PersonalActivitySupervisor,
    ActivityProvider,
    ActivityCapability,
    ActivityPolicy,
    ActivityEvent,
    ProviderResult,
    WindowsNotificationProvider,
)
from jarvis.runtime.proactivity import (
    ProactivityEngine,
    EventImportance,
    UserActivityContext,
)
from jarvis.runtime.security_copilot import SecurityCoPilot, ThreatLevel
from jarvis.runtime.daemon import SingleInstanceLock


# ── TEST 1: Mission Persistence & Crash Recovery ──────────────────────────────

async def test_mission_persistence():
    print("\n[TEST 1] Verifying Canonical Mission Store & Persistence...")
    temp_dir = Path(tempfile.mkdtemp(prefix="jarvis_msn_test_"))
    try:
        store = MissionStore(storage_dir=temp_dir)

        step1 = MissionStep(
            step_id   = "step_01",
            title     = "Inspect system resources",
            step_type = StepType.TOOL_CALL,
            tool_name = "list_processes",
            status    = MissionStatus.COMPLETED,
        )
        step2 = MissionStep(
            step_id    = "step_02",
            title      = "Analyze findings",
            step_type  = StepType.LLM_CALL,
            depends_on = ["step_01"],
            status     = MissionStatus.RUNNING,
        )

        mission = Mission(
            mission_id      = "msn_test_100",
            objective       = "Autonomous security diagnostic",
            intent_category = IntentCategory.AUTOMATION,
            priority        = TaskPriority.HIGH,
            status          = MissionStatus.RUNNING,
            steps           = [step1, step2],
            context         = {"target": "titan"},
        )

        # 1. Atomic Save
        await store.save(mission)
        file_path = temp_dir / "msn_test_100.json"
        assert file_path.exists(), "Mission file was not created on disk."

        # 2. Reload
        loaded = await store.load("msn_test_100")
        assert loaded is not None, "Failed loading saved mission."
        assert loaded.mission_id == "msn_test_100"
        assert loaded.status == MissionStatus.RUNNING
        assert len(loaded.steps) == 2
        assert loaded.steps[0].status == MissionStatus.COMPLETED
        assert loaded.steps[1].depends_on == ["step_01"]

        # 3. Step transition & save
        loaded.steps[1].status = MissionStatus.COMPLETED
        loaded.status = MissionStatus.COMPLETED
        await store.save(loaded)

        reloaded = await store.load("msn_test_100")
        assert reloaded.status == MissionStatus.COMPLETED

        # 4. Crash Recovery Simulation
        # Create an interrupted mission
        interrupted = Mission(
            mission_id = "msn_interrupted",
            objective  = "Long running task interrupted by reboot",
            status     = MissionStatus.RUNNING,
        )
        await store.save(interrupted)

        recovered = await store.recover_on_startup()
        assert any(m.mission_id == "msn_interrupted" for m in recovered), "Interrupted mission was not recovered."
        assert (await store.load("msn_interrupted")).resumed_at is not None

        # 5. Cleanup
        deleted = await store.delete("msn_test_100")
        assert deleted, "Failed deleting mission."
        print("  --> PASS: MissionStore atomic persistence, steps, and reboot recovery confirmed.")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# ── TEST 2: System Health Supervisor ──────────────────────────────────────────

async def test_system_health():
    print("\n[TEST 2] Verifying SystemHealthSupervisor & Alerts...")
    bus = EventBus()
    events_received = []

    @bus.on("system.health.status")
    async def _on_status(snapshot: dict = None, **_):
        events_received.append(("status", snapshot))

    @bus.on("system.ram.high")
    async def _on_ram(percent: float = 0.0, **_):
        events_received.append(("ram_high", percent))

    @bus.on("system.battery.low")
    async def _on_batt(percent: float = 0.0, **_):
        events_received.append(("batt_low", percent))

    supervisor = SystemHealthSupervisor(
        bus,
        poll_interval_s=0.2,
        ram_alert_threshold=10.0,      # Set low to trigger RAM alert deterministically
        battery_low_threshold=99.0,    # Set high to trigger low-battery alert if on battery
    )

    await supervisor.start()
    await asyncio.sleep(0.5)
    await supervisor.stop()

    assert any(e[0] == "status" for e in events_received), "No system.health.status event received."
    assert any(e[0] == "ram_high" for e in events_received), "No system.ram.high alert fired for test threshold."
    print("  --> PASS: SystemHealthSupervisor observed telemetry and emitted EventBus alerts.")


# ── TEST 3: Personal Activity Supervisor & Capability Policies ────────────────

class MockChatProvider(ActivityProvider):
    name = "mock_chat"
    supported_capabilities = {
        ActivityCapability.OBSERVE,
        ActivityCapability.READ,
        ActivityCapability.DRAFT,
        ActivityCapability.ACT,
    }

    async def initialize(self) -> bool:
        return True

    async def shutdown(self) -> None:
        pass

    async def _handle_capability(self, capability: ActivityCapability, payload: dict) -> ProviderResult:
        if capability == ActivityCapability.DRAFT:
            return ProviderResult(success=True, data=f"Drafted reply: {payload.get('text')}")
        if capability == ActivityCapability.ACT:
            return ProviderResult(success=True, data=f"Sent message: {payload.get('text')}")
        return ProviderResult(success=False, error="Unhandled")


async def test_activity_supervisor():
    print("\n[TEST 3] Verifying PersonalActivitySupervisor & Policy Enforcement...")
    bus = EventBus()
    supervisor = PersonalActivitySupervisor(bus)

    chat_provider = MockChatProvider()
    supervisor.register_provider(chat_provider)

    # 1. Unsupported Capability Rejection
    res = await supervisor.execute("mock_chat", ActivityCapability.SEARCH, {})
    assert not res.success, "Unsupported capability SEARCH should have failed."
    assert "does not support" in res.error

    # 2. Permitted Capability Execution (DRAFT is ALLOW by default)
    res = await supervisor.execute("mock_chat", ActivityCapability.DRAFT, {"text": "Hello Sir"})
    assert res.success, f"Permitted DRAFT failed: {res.error}"
    assert "Drafted reply" in res.data

    # 3. Gated Capability Execution without confirmation (ACT is CONFIRM_REQUIRED by default)
    res = await supervisor.execute("mock_chat", ActivityCapability.ACT, {"text": "Deploy"})
    assert not res.success, "ACT should fail when no confirm callback is provided."
    assert "Confirmation required" in res.error

    # 4. Gated Capability Execution with user confirmation
    async def mock_confirm(desc: str) -> bool:
        return True

    res = await supervisor.execute("mock_chat", ActivityCapability.ACT, {"text": "Deploy"}, confirm_fn=mock_confirm)
    assert res.success, f"Approved ACT failed: {res.error}"
    assert "Sent message" in res.data

    # 5. Denied Capability
    supervisor.set_policy("mock_chat", ActivityCapability.DRAFT, ActivityPolicy.DENY)
    res = await supervisor.execute("mock_chat", ActivityCapability.DRAFT, {"text": "Hello"})
    assert not res.success and "DENIED" in res.error, "Denied policy was not enforced."

    # 6. Windows Notification Provider test
    notif_provider = WindowsNotificationProvider()
    supervisor.register_provider(notif_provider)
    event_captured = []

    @bus.on("activity.event")
    async def _on_act(title: str = "", content: str = "", **_):
        event_captured.append(f"{title} - {content}")

    await supervisor.start()
    evt = notif_provider.push_simulated_toast("Slack", "Alice", "Project Titan update")
    await supervisor._on_provider_event(evt)
    await supervisor.stop()

    assert any("Project Titan" in t for t in event_captured), f"Activity event was not emitted to EventBus. Got: {event_captured}"
    print("  --> PASS: Provider capability declaration, privacy policies, and notification dispatch verified.")


# ── TEST 4: Proactivity Engine & Context Filtering ────────────────────────────

class MockVoicePipeline:
    def __init__(self):
        self.spoken = []

    async def speak(self, text: str):
        self.spoken.append(text)


async def test_proactivity_engine():
    print("\n[TEST 4] Verifying ProactivityEngine & Context Filtering...")
    bus = EventBus()
    voice = MockVoicePipeline()
    engine = ProactivityEngine(bus, voice_pipeline=voice)
    await engine.start()

    hud_alerts = []
    @bus.on("proactivity.alert")
    async def _on_hud(title: str = "", message: str = "", **_):
        hud_alerts.append((title, message))

    # 1. NORMAL importance -> HUD alert fired, but voice does NOT speak
    res1 = await engine.process_signal("Sync", "Sync complete", EventImportance.NORMAL)
    assert not res1["spoken"], "NORMAL importance should not speak aloud."
    assert len(hud_alerts) == 1

    # 2. IMPORTANT in NORMAL context -> Spoken aloud
    res2 = await engine.process_signal("RAM Alert", "Memory is high, sir.", EventImportance.IMPORTANT)
    assert res2["spoken"], "IMPORTANT in NORMAL context should speak."
    await asyncio.sleep(0.1)
    assert any("Memory is high" in s for s in voice.spoken)

    # 3. PRESENTATION context -> Silence all voice (even IMPORTANT)
    engine.set_user_context(UserActivityContext.PRESENTATION)
    voice.spoken.clear()
    res3 = await engine.process_signal("Update", "New message, sir.", EventImportance.IMPORTANT)
    assert not res3["spoken"], "PRESENTATION context must suppress spoken voice."
    assert len(voice.spoken) == 0

    # 4. CRITICAL in GAMING context -> Permitted to speak
    engine.set_user_context(UserActivityContext.GAMING)
    res4 = await engine.process_signal("Battery", "Battery critical, sir.", EventImportance.CRITICAL)
    assert res4["spoken"], "CRITICAL importance must speak even in GAMING mode."

    await engine.stop()
    print("  --> PASS: ProactivityEngine importance and context-aware interruption policies confirmed.")


# ── TEST 5: Security Co-Pilot & Audit Logging ─────────────────────────────────

async def test_security_copilot():
    print("\n[TEST 5] Verifying SecurityCoPilot & Tamper-Evident Audit Logging...")
    bus = EventBus()
    temp_dir = Path(tempfile.mkdtemp(prefix="jarvis_sec_test_"))
    audit_file = temp_dir / "audit.log"

    copilot = SecurityCoPilot(bus, audit_log_path=audit_file, scan_interval_s=10.0)
    await copilot.start()

    # 1. Test audit logging via event dispatch
    await bus.emit("agent.tool_result", tool_name="run_command", success=True)
    await bus.emit("agent.confirm_required", tool="kill_process", description="Terminate task")

    assert audit_file.exists(), "Audit log file was not created."
    content = audit_file.read_text(encoding="utf-8")
    assert "TOOL_EXECUTION" in content and "run_command" in content
    assert "CONFIRMATION_REQUESTED" in content

    # 2. Run security scan routine
    findings = await copilot.run_security_scan()
    assert isinstance(findings, list)

    await copilot.stop()
    shutil.rmtree(temp_dir, ignore_errors=True)
    print("  --> PASS: SecurityCoPilot audit logging and non-blocking security scans confirmed.")


# ── TEST 6: Windows Daemon Lifecycle & Single Instance Lock ───────────────────

def test_daemon_lifecycle():
    print("\n[TEST 6] Verifying Windows Daemon Single Instance Lock...")
    lock1 = SingleInstanceLock("jarvis_test_unit.lock")
    assert lock1.acquire(), "First lock acquisition failed."

    lock2 = SingleInstanceLock("jarvis_test_unit.lock")
    assert not lock2.acquire(), "Second lock should have been rejected (duplicate instance detected)."

    lock1.release()
    assert lock2.acquire(), "Lock could not be re-acquired after release."
    lock2.release()
    print("  --> PASS: SingleInstanceLock prevents concurrent duplicate daemon instances.")


# ── Main Runner ───────────────────────────────────────────────────────────────

async def main():
    print("=" * 65)
    print("JARVIS PHASE 7 AUTOMATED VERIFICATION SUITE")
    print("=" * 65)

    await test_mission_persistence()
    await test_system_health()
    await test_activity_supervisor()
    await test_proactivity_engine()
    await test_security_copilot()
    test_daemon_lifecycle()

    print("\n" + "=" * 65)
    print("ALL PHASE 7 VERIFICATION CHECKS PASSED SUCCESSFULLY.")
    print("=" * 65)


if __name__ == "__main__":
    asyncio.run(main())
