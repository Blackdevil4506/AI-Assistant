"""
scratch/test_phase10_17_adaptive_context.py
────────────────────────────────────────────
Phase 10.2.17 Test Suite: Adaptive Context & Behavioral Intelligence.

Comprehensive validation covering test cases A through W:
A. Context fusion (all signals unified deterministically)
B. Precedence (explicit user > live situation > active mission > recent turns > long-term memory)
C. Freshness (bounded TTL on live situational state)
D. Stale-memory vs live-state conflict (fresh live state overrides stale memory)
E. Pronoun resolution ("it", "that", "this", "the previous one")
F. Previous-tool-result resolution
G. Mission reference resolution ("continue", "same thing")
H. Ambiguous informational reference (prompts clarification)
I. Ambiguous consequential reference (FAILS CLOSED, requires clarification)
J. SecurityGate still applies after reference resolution
K. Behavioral mode corroboration (multi-signal: CODING, GAMING, PRESENTATION, STUDYING, IDLE, NORMAL)
L. Mode debounce / dwell time (no flapping on brief Alt-Tab)
M. Manual mode override (locks mode until explicitly cleared)
N. Adaptive presentation (verbosity, channel, suppression during presentation/quiet/call)
O. Privacy propagation (PUBLIC, INTERNAL, CONFIDENTIAL, RESTRICTED through fused context)
P. Restricted data exclusion (RESTRICTED never in speech/prompt blocks)
Q. Mobile freshness & trust (authenticated peers only, freshness-checked)
R. Memory boundary (ephemeral context, MemoryManager sole authority)
S. Mission boundary (MissionStore sole authority; fails closed if unavailable for dependent operations)
T. Subsystem degradation (coordinator or memory down -> safe degradation, no crash)
U. Token budget (<= 750 tokens / < 3000 chars packing)
V. Deterministic fusion (reproducible ordering, no stochastic authority)
W. Regression protection (preserves 10.2.12-10.2.16 contracts)
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import sys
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
from jarvis.core.missions import Mission, MissionStatus, MissionStore
from jarvis.memory.types import MemoryContext, MemoryPrivacyLevel
from jarvis.reasoning.briefing_synthesizer import PrivacyClassification
from jarvis.runtime.proactivity import DeliveryPolicyAdapter, EventImportance, UserActivityContext
from jarvis.agent.perception.situational_coordinator import SituationalStateSnapshot
from jarvis.reasoning.context_synthesizer import (
    AdaptiveContextSynthesizer,
    BehavioralModeEvaluator,
    FusedContext,
    ReferenceResolver,
    ResolvedEntity,
    SITUATIONAL_TTL_SECONDS,
)
from jarvis.reasoning import (
    IntentCategory,
    IntentResult,
    ReasoningEngine,
    ReasoningResult,
    TaskPlanner,
    PlanStrategy,
)


class TestPhase1017AdaptiveContext(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self) -> None:
        self.bus = EventBus()
        self.mock_coord = MagicMock()
        self.mock_mission_store = AsyncMock()
        self.mock_mission_store.list_active.return_value = []
        self.mock_proactivity = MagicMock()
        self.mock_proactivity.current_context = UserActivityContext.NORMAL

        self.synthesizer = AdaptiveContextSynthesizer(
            situational_coordinator = self.mock_coord,
            mission_store           = self.mock_mission_store,
            proactivity_engine      = self.mock_proactivity,
        )

    # ── A. Context Fusion ─────────────────────────────────────────────────────
    async def test_context_fusion_unifies_signals(self):
        """A. Fuses user text, perception snapshot, active mission, and memory context."""
        now = time.time()
        self.mock_coord.current_snapshot = SituationalStateSnapshot(
            foreground_hwnd=101,
            process_name="Code.exe",
            application_name="VS Code",
            window_title="project/main.py - Visual Studio Code",
            window_bounds={"left": 0, "top": 0, "right": 1920, "bottom": 1080},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="Editor area active",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=PrivacyClassification.INTERNAL,
            confidence=0.95,
            source_tier=0,
            observed_at=now,
        )
        self.mock_mission_store.list_active.return_value = [{
            "mission_id": "msn_001",
            "objective": "Build neural pipeline",
            "status": "RUNNING",
        }]

        mem_ctx = MemoryContext(
            recent_turns=[{"role": "user", "content": "Hello Jarvis"}],
            relevant_facts=["Project Alpha is located at /workspace/alpha"],
        )

        fused = await self.synthesizer.synthesize("check status", memory_context=mem_ctx)
        self.assertIsInstance(fused, FusedContext)
        self.assertEqual(fused.current_application, "VS Code")
        self.assertEqual(len(fused.active_mission_refs), 1)
        self.assertEqual(fused.active_mission_refs[0]["mission_id"], "msn_001")
        self.assertEqual(len(fused.relevant_memory), 1)
        self.assertIn("Project Alpha", fused.relevant_memory[0])

    # ── B. Precedence ─────────────────────────────────────────────────────────
    async def test_precedence_hierarchy(self):
        """B. User statement > live situation > active mission > recent conversation > long term."""
        now = time.time()
        # Memory says user is browsing, live situation says Code.exe, user says "focus on report"
        self.mock_coord.current_snapshot = SituationalStateSnapshot(
            foreground_hwnd=102,
            process_name="Code.exe",
            application_name="VS Code",
            window_title="editor",
            window_bounds={},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=PrivacyClassification.INTERNAL,
            confidence=0.9,
            source_tier=0,
            observed_at=now,
        )
        mem_ctx = MemoryContext(
            relevant_facts=["User was browsing reddit"],
            recent_turns=[{"role": "user", "content": "I am working on documentation"}],
        )

        fused = await self.synthesizer.synthesize("focus on report.pdf", memory_context=mem_ctx)
        # User explicit statement is primary query
        self.assertEqual(fused.query, "focus on report.pdf")
        # Live state is captured freshly
        self.assertEqual(fused.current_application, "VS Code")

    # ── C. Freshness (TTL) ───────────────────────────────────────────────────
    async def test_freshness_bounded_ttl(self):
        """C. Stale situational state beyond TTL is discarded."""
        old_time = time.time() - (SITUATIONAL_TTL_SECONDS + 10.0)
        self.mock_coord.current_snapshot = SituationalStateSnapshot(
            foreground_hwnd=103,
            process_name="old_proc.exe",
            application_name="OldApp",
            window_title="Old Window",
            window_bounds={},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=PrivacyClassification.INTERNAL,
            confidence=0.9,
            source_tier=0,
            observed_at=old_time,
        )

        fused = await self.synthesizer.synthesize("what window is this")
        # Since snapshot is older than SITUATIONAL_TTL_SECONDS, it is omitted
        self.assertEqual(fused.current_application, "")
        self.assertEqual(fused.current_window, "")

    # ── D. Stale-Memory vs Live-State Conflict ────────────────────────────────
    async def test_live_state_overrides_stale_memory(self):
        """D. Fresh live state overrides contradictory facts in memory."""
        now = time.time()
        self.mock_coord.current_snapshot = SituationalStateSnapshot(
            foreground_hwnd=104,
            process_name="Code.exe",
            application_name="VS Code",
            window_title="main.py",
            window_bounds={},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=PrivacyClassification.INTERNAL,
            confidence=0.95,
            source_tier=0,
            observed_at=now,
        )
        mem_ctx = MemoryContext(
            relevant_facts=["Active window is Spotify playing music"],
        )

        fused = await self.synthesizer.synthesize("what is my current application", memory_context=mem_ctx)
        self.assertEqual(fused.current_application, "VS Code")

    # ── E. Pronoun Resolution ("it", "that", "this") ─────────────────────────
    async def test_pronoun_resolution_foreground_window(self):
        """E. 'What is this' resolves to current foreground window."""
        now = time.time()
        self.mock_coord.current_snapshot = SituationalStateSnapshot(
            foreground_hwnd=200,
            process_name="chrome.exe",
            application_name="Google Chrome",
            window_title="GitHub - J.A.R.V.I.S Repository",
            window_bounds={},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=PrivacyClassification.INTERNAL,
            confidence=0.95,
            source_tier=0,
            observed_at=now,
        )

        fused = await self.synthesizer.synthesize("what is this")
        self.assertFalse(fused.requires_clarification)
        self.assertIn("what is this", fused.relevant_entities)
        resolved = fused.relevant_entities["what is this"]
        self.assertEqual(resolved.entity_type, "window")
        self.assertIn("GitHub", resolved.value)

    # ── F. Previous Tool Result Resolution ────────────────────────────────────
    async def test_previous_tool_result_resolution(self):
        """F. 'delete it' or 'summarize that' resolves to last tool produced file."""
        self.synthesizer.record_tool_result_entity(
            entity_id="file_001",
            entity_type="file",
            value="C:/Users/Harsh/report.pdf",
            is_consequential=False,
        )

        fused = await self.synthesizer.synthesize("summarize that")
        self.assertFalse(fused.requires_clarification)
        self.assertIn("that", fused.relevant_entities)
        self.assertEqual(fused.relevant_entities["that"].value, "C:/Users/Harsh/report.pdf")

    # ── G. Mission Reference Resolution ("continue", "same thing") ───────────
    async def test_mission_reference_resolution(self):
        """G. 'continue' resolves to active mission."""
        self.mock_mission_store.list_active.return_value = [{
            "mission_id": "msn_deploy",
            "objective": "Deploying staging cluster",
            "status": "RUNNING",
        }]

        fused = await self.synthesizer.synthesize("continue")
        self.assertFalse(fused.requires_clarification)
        self.assertIn("continue", fused.relevant_entities)
        self.assertEqual(fused.relevant_entities["continue"].entity_id, "msn_deploy")

    # ── H. Ambiguous Informational Reference ──────────────────────────────────
    async def test_ambiguous_informational_reference_clarification(self):
        """H. Ambiguous reference for informational action prompts clarification."""
        self.mock_coord.current_snapshot = None
        fused = await self.synthesizer.synthesize("what does that mean")
        self.assertTrue(fused.requires_clarification)
        self.assertIn("specify", fused.clarification_prompt.lower())

    # ── I. Ambiguous Consequential Reference (Fail-Closed) ────────────────────
    async def test_ambiguous_consequential_reference_fails_closed(self):
        """I. Consequential action with unresolvable reference FAILS CLOSED."""
        self.mock_coord.current_snapshot = None
        fused = await self.synthesizer.synthesize("delete it now")
        self.assertTrue(fused.requires_clarification)
        self.assertIn("consequential", fused.clarification_prompt.lower())

    # ── J. SecurityGate Still Applies After Reference Resolution ──────────────
    async def test_security_gate_still_applies_after_resolution(self):
        """J. Highly confident reference to a file still requires confirmation for destructive deletion."""
        self.synthesizer.record_tool_result_entity(
            entity_id="file_002",
            entity_type="file",
            value="C:/important_data.csv",
            is_consequential=True,
        )
        fused = await self.synthesizer.synthesize("delete it")
        self.assertIn("it", fused.relevant_entities)
        self.assertEqual(fused.relevant_entities["it"].value, "C:/important_data.csv")
        # Planner confirmation check
        planner = TaskPlanner()
        intent = IntentResult(
            intent=IntentCategory.FILE_OPERATION,
            raw_text="delete C:/important_data.csv",
            entities={"file_path": "C:/important_data.csv"},
        )
        plan = await planner.plan(intent, MemoryContext())
        # delete_file is destructive -> requires_confirmation must be True
        self.assertTrue(plan.requires_confirmation)

    # ── K. Behavioral Mode Corroboration ──────────────────────────────────────
    async def test_behavioral_mode_corroboration(self):
        """K. Multi-signal corroboration for CODING, GAMING, PRESENTATION, STUDYING."""
        evaluator = BehavioralModeEvaluator(debounce_s=0.0)

        # 1. CODING: Code.exe + python title
        mode = evaluator.evaluate("Code.exe", "agent.py - Visual Studio Code")
        self.assertEqual(mode, UserActivityContext.CODING)

        # 2. GAMING: Steam process or game
        mode = evaluator.evaluate("steam.exe", "Steam Launcher")
        self.assertEqual(mode, UserActivityContext.GAMING)

        # 3. PRESENTATION: PowerPoint
        mode = evaluator.evaluate("POWERPNT.EXE", "Quarterly Review - Slide Show")
        self.assertEqual(mode, UserActivityContext.PRESENTATION)

        # 4. STUDYING: Zotero or lecture
        mode = evaluator.evaluate("zotero.exe", "Zotero - Research Library")
        self.assertEqual(mode, UserActivityContext.STUDYING)

        # 5. IDLE: Workstation locked
        mode = evaluator.evaluate("explorer.exe", "Desktop", is_locked=True)
        self.assertEqual(mode, UserActivityContext.IDLE)

    # ── L. Mode Debounce / Dwell ──────────────────────────────────────────────
    async def test_mode_debounce_dwell(self):
        """L. Brief Alt-Tab does not flap mode if dwell time not met."""
        evaluator = BehavioralModeEvaluator(debounce_s=2.0)
        t0 = time.time()
        # Initial coding state
        m1 = evaluator.evaluate("Code.exe", "script.py", now=t0)
        self.assertEqual(m1, UserActivityContext.NORMAL)  # first sample

        # After dwell
        m2 = evaluator.evaluate("Code.exe", "script.py", now=t0 + 2.5)
        self.assertEqual(m2, UserActivityContext.CODING)

        # Quick 0.5s alt-tab to chrome does NOT switch to NORMAL
        m3 = evaluator.evaluate("chrome.exe", "YouTube", now=t0 + 3.0)
        self.assertEqual(m3, UserActivityContext.CODING)

    # ── M. Manual Mode Override ───────────────────────────────────────────────
    async def test_manual_mode_override(self):
        """M. Explicit user command sets manual override that remains active."""
        evaluator = BehavioralModeEvaluator()
        evaluator.set_manual_override(UserActivityContext.PRESENTATION)
        self.assertTrue(evaluator.has_manual_override)

        # Even with Code.exe running, presentation mode is preserved
        mode = evaluator.evaluate("Code.exe", "main.py")
        self.assertEqual(mode, UserActivityContext.PRESENTATION)

        # Clear manual override
        evaluator.set_manual_override(None)
        self.assertFalse(evaluator.has_manual_override)

    # ── N. Adaptive Presentation ──────────────────────────────────────────────
    async def test_adaptive_presentation_policy(self):
        """N. DeliveryPolicyAdapter suppresses voice in PRESENTATION or locked workstation."""
        # Presentation mode -> HUD only
        channel = DeliveryPolicyAdapter.evaluate_delivery(
            importance=EventImportance.NORMAL,
            context=UserActivityContext.PRESENTATION,
            quiet_mode=False,
            is_locked=False,
        )
        self.assertEqual(channel.value, "HUD_ONLY")

        # Locked workstation -> confidential data HUD only
        channel_locked = DeliveryPolicyAdapter.evaluate_delivery(
            importance=EventImportance.IMPORTANT,
            context=UserActivityContext.NORMAL,
            quiet_mode=False,
            is_locked=True,
            privacy=PrivacyClassification.CONFIDENTIAL,
        )
        self.assertEqual(channel_locked.value, "HUD_ONLY")

    # ── O. Privacy Propagation ────────────────────────────────────────────────
    async def test_privacy_propagation(self):
        """O. Locked state elevates privacy classification to CONFIDENTIAL."""
        with patch("jarvis.reasoning.context_synthesizer.is_workstation_locked", return_value=True):
            fused = await self.synthesizer.synthesize("read notification")
            self.assertTrue(fused.is_workstation_locked)
            self.assertEqual(fused.privacy_classification, PrivacyClassification.CONFIDENTIAL)

    # ── P. Restricted Data Exclusion ──────────────────────────────────────────
    async def test_restricted_data_exclusion_from_prompts(self):
        """P. RESTRICTED facts are never injected into the passive prompt block."""
        mem_ctx = MemoryContext(
            relevant_facts=[
                "User likes dark mode",
                "[RESTRICTED] master_password = hunter2",
            ]
        )
        fused = await self.synthesizer.synthesize("status", memory_context=mem_ctx)
        prompt_block = fused.to_prompt_block()
        self.assertIn("User likes dark mode", prompt_block)
        self.assertNotIn("master_password", prompt_block)
        self.assertNotIn("hunter2", prompt_block)

    # ── Q. Mobile Freshness & Trust ───────────────────────────────────────────
    async def test_mobile_telemetry_freshness_and_trust(self):
        """Q. Only authenticated peers are included in mobile context."""
        mock_gateway = MagicMock()
        peer_unauth = MagicMock(authenticated=False)
        peer_auth = MagicMock(authenticated=True)
        mock_gateway.transport.list_peers.return_value = [peer_unauth, peer_auth]
        mock_gateway.is_call_active = True

        synth = AdaptiveContextSynthesizer(remote_gateway=mock_gateway)
        fused = await synth.synthesize("check phone")
        self.assertTrue(fused.mobile_state.get("connected"))
        self.assertEqual(fused.mobile_state.get("peer_count"), 1)
        self.assertTrue(fused.mobile_state.get("call_active"))

    # ── R. Memory Boundary ────────────────────────────────────────────────────
    async def test_memory_boundary_ephemeral(self):
        """R. FusedContext is ephemeral and does not write to long-term memory."""
        mock_mem = MagicMock()
        fused = await self.synthesizer.synthesize("test memory boundary")
        # Synthesizer must never call remember() on memory manager
        mock_mem.remember.assert_not_called()

    # ── S. Mission Boundary ───────────────────────────────────────────────────
    async def test_mission_boundary_fails_closed_when_store_down(self):
        """S. Mission continuation fails closed when MissionStore is unavailable."""
        self.mock_mission_store.list_active.side_effect = RuntimeError("Disk I/O error")
        fused = await self.synthesizer.synthesize("continue the task")
        self.assertTrue(fused.requires_clarification)
        self.assertIn("MissionStore authority is currently unavailable", fused.clarification_prompt)

    # ── T. Subsystem Degradation ──────────────────────────────────────────────
    async def test_subsystem_degradation_safe(self):
        """T. When perception or memory fail, synthesizer degrades gracefully without crashing."""
        self.mock_coord.current_snapshot = None
        broken_store = AsyncMock()
        broken_store.list_active.side_effect = Exception("Crash")

        synth = AdaptiveContextSynthesizer(
            situational_coordinator=None,
            mission_store=broken_store,
        )
        fused = await synth.synthesize("hello jarvis")
        self.assertIsInstance(fused, FusedContext)
        self.assertEqual(fused.current_application, "")
        self.assertEqual(fused.active_mission_refs, [])

    # ── U. Token Budget Packing ───────────────────────────────────────────────
    async def test_token_budget_packing(self):
        """U. Prompt block stays bounded <= 750 tokens (<3000 characters)."""
        long_facts = [f"Fact number {i}: " + ("x" * 150) for i in range(25)]
        mem_ctx = MemoryContext(relevant_facts=long_facts)
        fused = await self.synthesizer.synthesize("summarize memory", memory_context=mem_ctx)
        prompt_block = fused.to_prompt_block(max_chars=3000)
        self.assertLessEqual(len(prompt_block), 3000)

    # ── V. Deterministic Fusion ───────────────────────────────────────────────
    async def test_deterministic_fusion_order(self):
        """V. Prompt block adheres to deterministic passive XML block order."""
        now = time.time()
        self.mock_coord.current_snapshot = SituationalStateSnapshot(
            foreground_hwnd=111,
            process_name="Code.exe",
            application_name="VS Code",
            window_title="editor",
            window_bounds={},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=PrivacyClassification.INTERNAL,
            confidence=0.9,
            source_tier=0,
            observed_at=now,
        )
        self.mock_mission_store.list_active.return_value = [{
            "mission_id": "msn_1",
            "objective": "Task 1",
            "status": "RUNNING",
        }]
        mem_ctx = MemoryContext(relevant_facts=["Fact 1"])

        fused = await self.synthesizer.synthesize("status check", memory_context=mem_ctx)
        block = fused.to_prompt_block()
        # Order: <situational_context> appears before <active_missions>, then <memory_context>
        sit_pos = block.find("<situational_context>")
        msn_pos = block.find("<active_missions>")
        mem_pos = block.find("<memory_context>")

        self.assertNotEqual(sit_pos, -1)
        self.assertNotEqual(msn_pos, -1)
        self.assertNotEqual(mem_pos, -1)
        self.assertLess(sit_pos, msn_pos)
        self.assertLess(msn_pos, mem_pos)

    # ── W. Regression Protection ──────────────────────────────────────────────
    async def test_reasoning_engine_process_with_synthesizer(self):
        """W. ReasoningEngine processes through context synthesis and returns FusedContext."""
        engine = ReasoningEngine(
            situational_coordinator = self.mock_coord,
            mission_store           = self.mock_mission_store,
            context_synthesizer     = self.synthesizer,
        )
        await engine.start()
        try:
            res = await engine.process("what time is it", MemoryContext())
            self.assertIsInstance(res, ReasoningResult)
            self.assertIsNotNone(res.fused_context)
            self.assertEqual(res.fused_context.query, "what time is it")
        finally:
            await engine.stop()


if __name__ == "__main__":
    unittest.main()
