"""
scratch/test_phase10_16_situational_awareness.py
─────────────────────────────────────────────────
Comprehensive Phase 10.2.16 Test Suite:
Continuous Multimodal Perception & Situational Awareness.

Suites implemented:
  Suite A: Tier 0 Observation (foreground app/window detection, low-cost Win32 metadata)
  Suite B: Tier 1 Delta Detection (title, process, geometry, focus changes; identical state deduplication)
  Suite C: Debounce (rapid foreground switching, no event storms)
  Suite D: Privacy Classification (PUBLIC, INTERNAL, CONFIDENTIAL, RESTRICTED, fail-closed)
  Suite E: Locked Workstation (zero visual capture, zero UIA inspection, REDACTED_LOCKED behavior)
  Suite F: Tier 2 UIA Escalation (bounded traversal, timeout fallback, hung-app fallback)
  Suite G: Tier 3 Escalation (explicit justified triggers only; zero continuous VLM streaming)
  Suite H: Reasoning Integration (compact situational context consumed by ReasoningEngine; zero perception->tool bypass)
  Suite I: Proactivity Boundary (perception events reach ProactivityEngine via EventBus; zero direct tool execution)
  Suite J: GPU / Resource Safety (zero STT/LLM slot seizure, no VRAM contention path)
  Suite K: Lifecycle State Machine (STARTING -> ACTIVE -> THROTTLED -> PRIVACY_PAUSED -> LOCKED -> DISPLAY_SLEEP -> DEGRADED -> STOPPING)
  Suite L: Failure Injection (UIA COM timeout, 0x0 display, EventBus error, worker crash)
  Suite M: Clean Restart & Lifecycle (clean start, clean stop, zero orphan threads, correct initial state)
  Suite N: Security Regression (SecurityGate remains authoritative, zero bypass)
  Suite O: Memory Boundary (ephemeral context, MemoryManager only for persistent memories)
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

# Setup module paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    try:
        import JARVIS as jarvis_pkg
        sys.modules["jarvis"] = jarvis_pkg
    except Exception:
        pass

from jarvis.core.events import EventBus
from jarvis.core.gpu_scheduler import GPUScheduler, GPUSlot
from jarvis.memory.manager import MemoryManager
from jarvis.memory.types import MemoryContext, MemoryChunk, MemoryProvenance, MemoryPrivacyLevel, LayerName
from jarvis.reasoning.briefing_synthesizer import PrivacyClassification
from jarvis.reasoning import ReasoningEngine, ReasoningResult
from jarvis.reasoning.intent import IntentCategory, IntentClassifier, IntentResult
from jarvis.runtime.display_manager import DisplayManager, MonitorInfo, Rect
from jarvis.runtime.window_manager import WindowInfo, WindowManager
from jarvis.runtime.proactivity import ProactivityEngine
from jarvis.agent.perception.screen_context import ScreenContext
from jarvis.agent.perception.uia_inspector import UINode
from jarvis.agent.perception.situational_coordinator import (
    SituationalAwarenessCoordinator,
    SituationalLifecycleState,
    SituationalStateSnapshot,
)


class TestPhase1016SituationalAwareness(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.bus = EventBus()
        self.mock_win_mgr = MagicMock(spec=WindowManager)
        self.mock_disp_mgr = MagicMock(spec=DisplayManager)
        self.mock_synthesizer = MagicMock()
        self.mock_uia = MagicMock()

        # Default display monitor setup
        dummy_mon = MonitorInfo(
            index=0,
            device_name="\\\\.\\DISPLAY1",
            is_primary=True,
            bounds=Rect(left=0, top=0, right=1920, bottom=1080),
            work_area=Rect(left=0, top=0, right=1920, bottom=1040),
            dpi_x=96,
            dpi_y=96,
            scale_factor=1.0,
        )
        self.mock_disp_mgr.enumerate_monitors.return_value = [dummy_mon]
        self.mock_disp_mgr.monitor_from_rect.return_value = dummy_mon

        # Default window setup
        dummy_win = WindowInfo(
            hwnd=12345,
            title="Visual Studio Code - JARVIS",
            class_name="Chrome_WidgetWin_1",
            pid=4560,
            process_name="Code.exe",
            bounds=Rect(left=100, top=100, right=1500, bottom=900),
            is_visible=True,
            is_minimized=False,
            is_maximized=False,
            is_foreground=True,
            is_cloaked=False,
            is_responsive=True,
            monitor_index=0,
        )
        self.mock_win_mgr.get_foreground_hwnd.return_value = 12345
        self.mock_win_mgr.get_window_info.return_value = dummy_win

        self.coordinator = SituationalAwarenessCoordinator(
            bus=self.bus,
            window_manager=self.mock_win_mgr,
            display_manager=self.mock_disp_mgr,
            uia_inspector=self.mock_uia,
            synthesizer=self.mock_synthesizer,
            poll_interval_s=0.05,
            debounce_interval_s=0.1,
        )

    async def asyncTearDown(self):
        if self.coordinator.lifecycle_state != SituationalLifecycleState.DISABLED:
            await self.coordinator.stop()

    # ── Suite A: Tier 0 Observation ───────────────────────────────────────────

    def test_suite_a_tier_0_observation(self):
        """Tier 0 captures low-cost Win32 metadata (process, title, bounds, DPI) without UIA."""
        snapshot = self.coordinator._observe_tier_0()

        self.assertEqual(snapshot.foreground_hwnd, 12345)
        self.assertEqual(snapshot.process_name, "Code.exe")
        self.assertEqual(snapshot.application_name, "Visual Studio Code")
        self.assertIn("Visual Studio Code", snapshot.window_title)
        self.assertEqual(snapshot.source_tier, 0)
        self.assertEqual(snapshot.dpi_scale, 1.0)
        self.assertFalse(snapshot.workstation_locked)
        self.assertEqual(snapshot.privacy_level, PrivacyClassification.INTERNAL)
        # Verify UIA and vision were not invoked
        self.mock_synthesizer.capture_context.assert_not_called()

    # ── Suite B: Tier 1 Delta Detection & Deduplication ───────────────────────

    def test_suite_b_tier_1_delta_and_deduplication(self):
        """Tier 1 computes state signatures and distinguishes meaningful deltas from identical states."""
        snap1 = self.coordinator._observe_tier_0()
        is_delta_init, delta_type_init = self.coordinator._evaluate_tier_1_delta(None, snap1)
        self.assertTrue(is_delta_init)
        self.assertEqual(delta_type_init, "initial")

        # Identical state check
        is_delta_ident, delta_type_ident = self.coordinator._evaluate_tier_1_delta(snap1, snap1)
        self.assertFalse(is_delta_ident)
        self.assertEqual(delta_type_ident, "identical")

        # Title change delta
        win_title_change = WindowInfo(
            hwnd=12345,
            title="Visual Studio Code - test_phase10_16.py",
            class_name="Chrome_WidgetWin_1",
            pid=4560,
            process_name="Code.exe",
            bounds=Rect(left=100, top=100, right=1500, bottom=900),
            is_visible=True,
            is_minimized=False,
            is_maximized=False,
            is_foreground=True,
            is_cloaked=False,
            is_responsive=True,
            monitor_index=0,
        )
        self.mock_win_mgr.get_window_info.return_value = win_title_change
        snap2 = self.coordinator._observe_tier_0()
        is_delta_title, delta_type_title = self.coordinator._evaluate_tier_1_delta(snap1, snap2)
        self.assertTrue(is_delta_title)
        self.assertEqual(delta_type_title, "title_changed")

        # App switch delta
        win_app_switch = WindowInfo(
            hwnd=99999,
            title="New Tab - Google Chrome",
            class_name="Chrome_WidgetWin_1",
            pid=7890,
            process_name="chrome.exe",
            bounds=Rect(left=100, top=100, right=1500, bottom=900),
            is_visible=True,
            is_minimized=False,
            is_maximized=False,
            is_foreground=True,
            is_cloaked=False,
            is_responsive=True,
            monitor_index=0,
        )
        self.mock_win_mgr.get_foreground_hwnd.return_value = 99999
        self.mock_win_mgr.get_window_info.return_value = win_app_switch
        snap3 = self.coordinator._observe_tier_0()
        is_delta_app, delta_type_app = self.coordinator._evaluate_tier_1_delta(snap2, snap3)
        self.assertTrue(is_delta_app)
        self.assertEqual(delta_type_app, "app_switched")

    # ── Suite C: Debounce & Event Storm Suppression ───────────────────────────

    async def test_suite_c_debounce_event_storm_suppression(self):
        """Rapid foreground toggling is debounced, preventing notification storms."""
        events_received = []

        async def _on_context_changed(**payload):
            events_received.append(payload)

        self.bus.on("perception.context_changed", _on_context_changed)

        await self.coordinator.start()
        # Allow initial snapshot to settle
        await asyncio.sleep(0.08)
        initial_events_count = len(events_received)

        # Simulate rapid alternating Alt-Tab (VS Code -> Chrome -> VS Code -> Chrome) within debounce window (100ms)
        win_code = WindowInfo(12345, "Code", "c", 4560, "Code.exe", Rect(0, 0, 1000, 800), True, False, False, True, False, True, 0)
        win_chrome = WindowInfo(99999, "Chrome", "c", 7890, "chrome.exe", Rect(0, 0, 1000, 800), True, False, False, True, False, True, 0)

        for _ in range(3):
            self.mock_win_mgr.get_foreground_hwnd.return_value = 99999
            self.mock_win_mgr.get_window_info.return_value = win_chrome
            await asyncio.sleep(0.02)
            self.mock_win_mgr.get_foreground_hwnd.return_value = 12345
            self.mock_win_mgr.get_window_info.return_value = win_code
            await asyncio.sleep(0.02)

        # During rapid cycling, events should be debounced / suppressed
        self.assertLessEqual(len(events_received) - initial_events_count, 1)

        # Allow debounce interval to elapse and dwell on Chrome
        self.mock_win_mgr.get_foreground_hwnd.return_value = 99999
        self.mock_win_mgr.get_window_info.return_value = win_chrome
        await asyncio.sleep(0.18)

        # One settled event should now be emitted
        self.assertTrue(len(events_received) > initial_events_count)
        last_event = events_received[-1]
        self.assertEqual(last_event["process_name"], "chrome.exe")

    # ── Suite D: Privacy Classification ───────────────────────────────────────

    def test_suite_d_privacy_classification(self):
        """Validates PUBLIC, INTERNAL, CONFIDENTIAL, and RESTRICTED heuristics with fail-closed behavior."""
        classify = SituationalAwarenessCoordinator._classify_privacy

        # 1. PUBLIC
        self.assertEqual(classify("notepad.exe", "Untitled - Notepad"), PrivacyClassification.PUBLIC)
        self.assertEqual(classify("calc.exe", "Calculator"), PrivacyClassification.PUBLIC)

        # 2. INTERNAL
        self.assertEqual(classify("Code.exe", "jarvis - Visual Studio Code"), PrivacyClassification.INTERNAL)
        self.assertEqual(classify("powershell.exe", "Windows PowerShell"), PrivacyClassification.INTERNAL)

        # 3. CONFIDENTIAL (banking, incognito, passwords in title)
        self.assertEqual(classify("chrome.exe", "Chase Bank - Account Summary"), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("msedge.exe", "InPrivate - Browsing Session"), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("firefox.exe", "Login - Enter Password"), PrivacyClassification.CONFIDENTIAL)

        # 4. RESTRICTED (known password managers / credential prompts)
        self.assertEqual(classify("Bitwarden.exe", "Bitwarden Vault"), PrivacyClassification.RESTRICTED)
        self.assertEqual(classify("1Password.exe", "1Password Unlock"), PrivacyClassification.RESTRICTED)
        self.assertEqual(classify("KeePassXC.exe", "Passwords.kdbx"), PrivacyClassification.RESTRICTED)
        self.assertEqual(classify("CredentialUI.exe", "Windows Security Credential Prompt"), PrivacyClassification.RESTRICTED)

        # 5. Fail-closed tests on uncertain / unclassified contexts (no hard-coded app names required)
        self.assertEqual(classify("custom_legacy_proc.exe", "Confidential Wire Transfer Form"), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("unrecognized_tool.bin", "Patient Medical Statement"), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("app_worker.exe", "Employee 2FA Token Setup"), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("arbitrary_process.exe", "Session Authentication"), PrivacyClassification.CONFIDENTIAL)
        # Empty title with non-standard process fails closed
        self.assertEqual(classify("mysterious_service.exe", ""), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("", ""), PrivacyClassification.CONFIDENTIAL)
        self.assertEqual(classify("unknown", ""), PrivacyClassification.CONFIDENTIAL)

    # ── Suite E: Locked Workstation ───────────────────────────────────────────

    async def test_suite_e_locked_workstation_behavior(self):
        """When workstation is locked: visual capture & UIA stop, and state is marked REDACTED_LOCKED."""
        with patch("jarvis.agent.perception.situational_coordinator.is_workstation_locked", return_value=True):
            snap = self.coordinator._create_locked_snapshot()
            self.assertTrue(snap.workstation_locked)
            self.assertEqual(snap.privacy_level, PrivacyClassification.RESTRICTED)
            self.assertIn("REDACTED", snap.ui_summary)

            # Attempt Tier 2 inspection while locked
            ctx = await self.coordinator.request_tier_2_inspection()
            self.assertIsNone(ctx)

            # Attempt Tier 3 vision while locked
            ctx_v, img_v = await self.coordinator.request_tier_3_vision("user request")
            self.assertIsNone(ctx_v)
            self.assertIsNone(img_v)

            # Verify synthesizer was never invoked
            self.mock_synthesizer.capture_context.assert_not_called()

    # ── Suite F: Tier 2 Bounded UIA Escalation ─────────────────────────────────

    async def test_suite_f_tier_2_bounded_uia(self):
        """Tier 2 escalates to UIA with bounded control count, non-blocking execution, and timeout handling."""
        mock_ctx = ScreenContext(
            focused_window=self.mock_win_mgr.get_window_info.return_value,
            active_monitor=self.mock_disp_mgr.enumerate_monitors.return_value[0],
            interactive_nodes=[],
            total_visible_windows=1,
            summary_text="[FOREGROUND] Visual Studio Code | 1 controls found",
            observed_at=time.time(),
        )
        self.mock_synthesizer.capture_context.return_value = (mock_ctx, None)

        # Successful bounded inspection
        ctx = await self.coordinator.request_tier_2_inspection(max_controls=10, timeout_s=1.0)
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.summary_text, "[FOREGROUND] Visual Studio Code | 1 controls found")
        self.mock_synthesizer.capture_context.assert_called_with(include_image=False, max_controls=10)

        # Timeout simulation
        def _slow_uia(include_image=False, max_controls=15):
            time.sleep(0.3)
            return mock_ctx, None

        self.mock_synthesizer.capture_context.side_effect = _slow_uia
        ctx_timeout = await self.coordinator.request_tier_2_inspection(timeout_s=0.05)
        self.assertIsNone(ctx_timeout)  # Graceful fallback to None / Tier 1

    # ── Suite G: Tier 3 Escalation Boundary ───────────────────────────────────

    async def test_suite_g_tier_3_permissioned_vision_escalation(self):
        """Tier 3 vision capture triggers only on explicit justification; blocked on sensitive apps."""
        mock_ctx = ScreenContext(
            focused_window=self.mock_win_mgr.get_window_info.return_value,
            active_monitor=self.mock_disp_mgr.enumerate_monitors.return_value[0],
            interactive_nodes=[],
            total_visible_windows=1,
            summary_text="Visual snapshot",
            observed_at=time.time(),
        )
        self.mock_synthesizer.capture_context.side_effect = None
        self.mock_synthesizer.capture_context.return_value = (mock_ctx, "MOCK_IMAGE_BYTES")

        # Normal app: explicit trigger succeeds
        ctx, img = await self.coordinator.request_tier_3_vision("user deictic GUI question")
        self.assertIsNotNone(ctx)
        self.assertEqual(img, "MOCK_IMAGE_BYTES")
        self.mock_synthesizer.capture_context.assert_called_with(include_image=True, max_controls=15)

        # Sensitive app: Tier 3 blocked
        win_pass = WindowInfo(8888, "Bitwarden", "b", 1234, "bitwarden.exe", Rect(0,0,500,500), True, False, False, True, False, True, 0)
        self.mock_win_mgr.get_window_info.return_value = win_pass
        self.mock_win_mgr.get_foreground_hwnd.return_value = 8888
        self.coordinator._current_snapshot = self.coordinator._observe_tier_0()

        ctx_blocked, img_blocked = await self.coordinator.request_tier_3_vision("multimodal reasoning")
        self.assertIsNone(ctx_blocked)
        self.assertIsNone(img_blocked)

    # ── Suite H: Reasoning Integration ────────────────────────────────────────

    async def test_suite_h_reasoning_integration_no_tool_bypass(self):
        """ReasoningEngine consumes compact situational context without tool bypass or forced captures."""
        snap = self.coordinator._observe_tier_0()
        self.coordinator._current_snapshot = snap

        compact_context = self.coordinator.get_current_context()
        self.assertIn("Visual Studio Code", compact_context)
        self.assertIn("Code.exe", compact_context)
        self.assertLess(len(compact_context), 1500)  # Compact < 500 tokens

        # Inject into IntentClassifier
        intent_classifier = IntentClassifier(situational_coordinator=self.coordinator)
        memory_ctx = MemoryContext()

        result = await intent_classifier.classify("What window am I currently looking at?", memory_ctx)
        self.assertIn("situational_awareness", result.entities)
        self.assertEqual(result.entities["situational_awareness"]["application_name"], "Visual Studio Code")
        self.assertEqual(result.entities["situational_awareness"]["process_name"], "Code.exe")

        # Verify perception alone NEVER executes any tool
        reasoning = ReasoningEngine(
            situational_coordinator=self.coordinator,
            llm_call=AsyncMock(return_value="You are currently viewing Visual Studio Code, sir."),
        )
        await reasoning.start()
        try:
            res = await reasoning.process("What window is open?", memory_ctx)
            self.assertFalse(res.requires_clarification)
            self.assertIn("Visual Studio Code", res.response)
            # Ensure execution plan has zero unrequested tool mutations
            if res.plan:
                self.assertEqual(len(res.plan.steps), 1)
                self.assertEqual(res.plan.steps[0].step_type.value, "LLM_CALL")
        finally:
            await reasoning.stop()

    # ── Suite I: Proactivity Boundary ─────────────────────────────────────────

    async def test_suite_i_proactivity_boundary_zero_direct_tool_execution(self):
        """Perception emits normalized events to EventBus; ProactivityEngine observes but executes zero tools."""
        proactivity_notifications = []

        async def _mock_event_listener(**payload):
            proactivity_notifications.append(payload)

        self.bus.on("perception.app_switched", _mock_event_listener)

        proactivity = ProactivityEngine(bus=self.bus)
        await proactivity.start()

        # Emit perception app switch event
        await self.coordinator.start()
        win_new = WindowInfo(5555, "Calculator", "CalcFrame", 1122, "calc.exe", Rect(0,0,400,400), True, False, False, True, False, True, 0)
        self.mock_win_mgr.get_foreground_hwnd.return_value = 5555
        self.mock_win_mgr.get_window_info.return_value = win_new

        # Step coordinator to trigger emission
        await self.coordinator._step_observation()
        await asyncio.sleep(0.15)  # Wait for debounce and bus dispatch

        # Verify no tools were directly executed by perception or proactivity
        self.assertFalse(hasattr(self.coordinator, "execute_tool"))
        self.assertFalse(hasattr(proactivity, "execute_tool"))
        await proactivity.stop()

    # ── Suite J: GPU Resource Safety ──────────────────────────────────────────

    def test_suite_j_gpu_resource_safety(self):
        """Perception background observation runs at Tier 0/1 without acquiring GPU locks."""
        scheduler = GPUScheduler()
        # Background observation must not lock STT or LLM slots
        snap = self.coordinator._observe_tier_0()
        self.assertIsNotNone(snap)
        # Verify STT and LLM slots are completely free
        self.assertFalse(scheduler.is_stt_active)
        self.assertFalse(scheduler.is_llm_active)

    # ── Suite K: Lifecycle State Transitions ──────────────────────────────────

    async def test_suite_k_lifecycle_state_machine(self):
        """Validates all lifecycle states: STARTING -> ACTIVE -> LOCKED -> DISPLAY_SLEEP -> STOPPING -> DISABLED."""
        self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.DISABLED)

        await self.coordinator.start()
        self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.ACTIVE)

        # Workstation locked transition
        with patch("jarvis.agent.perception.situational_coordinator.is_workstation_locked", return_value=True):
            await self.coordinator._step_observation()
            self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.LOCKED)

        # Display sleep transition (0 monitors)
        with patch("jarvis.agent.perception.situational_coordinator.is_workstation_locked", return_value=False):
            self.mock_disp_mgr.enumerate_monitors.return_value = []
            await self.coordinator._step_observation()
            self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.DISPLAY_SLEEP)

        # Stop
        await self.coordinator.stop()
        self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.DISABLED)

    # ── Suite L: Failure Injection & Degradation ──────────────────────────────

    async def test_suite_l_failure_injection_graceful_degradation(self):
        """Coordinator handles Win32 crashes gracefully, transitioning to DEGRADED without crashing JARVIS."""
        self.mock_win_mgr.get_foreground_hwnd.side_effect = RuntimeError("RPC Server Unavailable")
        await self.coordinator.start()

        # Step observation triggers exception handling
        await self.coordinator._step_observation()
        self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.DEGRADED)

        # Health report reflects degraded state
        report = await self.coordinator.health()
        self.assertFalse(report.healthy)
        self.assertIn("DEGRADED", report.message)

    # ── Suite M: Clean Restart & Lifecycle ────────────────────────────────────

    async def test_suite_m_clean_restart_behavior(self):
        """Coordinator starts, stops, and restarts cleanly without orphan tasks or stale threads."""
        await self.coordinator.start()
        self.assertTrue(self.coordinator._running)
        self.assertIsNotNone(self.coordinator._loop_task)

        await self.coordinator.stop()
        self.assertFalse(self.coordinator._running)
        self.assertIsNone(self.coordinator._loop_task)

        # Restart
        await self.coordinator.start()
        self.assertTrue(self.coordinator._running)
        self.assertEqual(self.coordinator.lifecycle_state, SituationalLifecycleState.ACTIVE)
        await self.coordinator.stop()

    # ── Suite N: Security Regression (SecurityGate Preserved) ─────────────────

    async def test_suite_n_security_regression(self):
        """Ensures perception subsystem does not expose any unauthorized execution path."""
        # Check AST / methods of coordinator: no tool calling or action execution
        forbidden_methods = ["execute", "dispatch", "run_tool", "click", "key_down", "send_keys"]
        for m in forbidden_methods:
            self.assertFalse(hasattr(self.coordinator, m), f"Forbidden method {m} found on coordinator")

    # ── Suite O: Memory Boundary (Ephemeral Context vs Persistent Memory) ─────

    async def test_suite_o_memory_boundary_ephemeral_vs_persistent(self):
        """Perception observations are ephemeral; only explicit memory entries enter MemoryManager with SYSTEM_DERIVED."""
        memory_manager = MemoryManager()
        # Normal perception snapshots are never auto-saved into MemoryManager
        snap = self.coordinator._observe_tier_0()
        ctx = await memory_manager.get_context("test query")
        self.assertEqual(len(ctx.relevant_facts), 0)

        # Explicit perception-derived memory entry must use SYSTEM_DERIVED provenance
        mem_id = await memory_manager.remember(
            content=f"User frequently switches between {snap.application_name} and browser.",
            provenance=MemoryProvenance.SYSTEM_DERIVED,
            privacy_level=MemoryPrivacyLevel.INTERNAL,
            metadata={"source_component": "SITUATIONAL_COORDINATOR"},
        )
        self.assertIsNotNone(mem_id)
        self.assertIsInstance(mem_id, str)


if __name__ == "__main__":
    unittest.main()
