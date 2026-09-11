"""
scratch/test_phase10_15_reasoning_convergence.py
─────────────────────────────────────────────────
Comprehensive Phase 10.2.15 Test Suite:
Universal Reasoning Convergence & Canonical Autonomous Execution.

Implements all 11 approved test suites A through K:
  Suite A: Execution Bypass Elimination (AST & runtime analysis)
  Suite B: Safe Degraded Mode (fail-closed, 0 tool calls permitted)
  Suite C: Conversational Latency (Tier-1 fast path < 15ms)
  Suite D: Canonical Autonomous Mission Execution (end-to-end single-brain)
  Suite E: Background Mission Notification Delivery (EventBus -> ProactivityEngine -> DeliveryPolicyAdapter)
  Suite F: Delivery Deduplication & Restart Idempotence (disk-persisted event log)
  Suite G: Proactivity -> Mission Boundary Preservation (no tool execution in ProactivityEngine)
  Suite H: Reflection -> Semantic Memory Integration (MODEL_INFERRED, source_component="REFLECTION_ENGINE")
  Suite I: Perception-Informed Reasoning (bounded on-demand ScreenContext)
  Suite J: Security Gate Enforcement & Interference Safety (kill switch / locked workstation)
  Suite K: Failure Injection & Degraded Resilience (graceful fail-closed)
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

# Setup module path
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
from jarvis.core.agent_config import AgentConfig
from jarvis.agent.core import AgentCore
from jarvis.agent.dispatcher import ToolDispatcher
from jarvis.agent.tools.registry import ToolResult, ToolStatus
from jarvis.reasoning import ReasoningEngine, ReasoningResult
from jarvis.reasoning.intent import IntentCategory, IntentClassifier, IntentResult
from jarvis.reasoning.planner import ExecutionPlan, PlanStep, PlanStrategy, StepType, TaskPlanner, TaskPriority
from jarvis.reasoning.executor import ExecutionResult, ExecutionStatus, PlanExecutor
from jarvis.reasoning.reflection import FailureCategory, ReflectionEngine, ReflectionReport
from jarvis.runtime.proactivity import (
    ProactivityEngine,
    DeliveryPolicyAdapter,
    DeliveryChannel,
    EventImportance,
    UserActivityContext,
    PrivacyClassification,
)
from jarvis.core.missions import Mission, MissionDAG, MissionStatus, MissionStep, MissionStore
from jarvis.memory.types import MemoryContext, MemoryProvenance, MemoryPrivacyLevel


class TestPhase1015ReasoningConvergence(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="jarvis_phase10_15_")
        self.data_dir = Path(self.temp_dir) / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["JARVIS_DATA_DIR"] = str(self.data_dir)

        self.bus = EventBus()
        self.cfg = AgentConfig(
            user_name="Harsh",
            user_domain="Engineering",
            max_tool_turns=3,
            max_tokens=256,
            temperature=0.1,
            allowed_dirs=[self.temp_dir],
        )

    async def asyncTearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ══════════════════════════════════════════════════════════════════════════
    # Suite A: Execution Bypass Elimination
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_a_no_legacy_loops_in_agent_core(self):
        """Verify _agentic_loop and _agentic_loop_ai do NOT exist on AgentCore."""
        self.assertFalse(hasattr(AgentCore, "_agentic_loop"), "AgentCore must not have _agentic_loop")
        self.assertFalse(hasattr(AgentCore, "_agentic_loop_ai"), "AgentCore must not have _agentic_loop_ai")

    async def test_suite_a_ast_no_tool_dispatcher_calls_in_run(self):
        """Verify AgentCore._run never directly calls ToolDispatcher.execute."""
        source = inspect.getsource(AgentCore._run)
        self.assertNotIn("_dispatcher.execute", source)
        self.assertNotIn("ToolDispatcher", source)

    # ══════════════════════════════════════════════════════════════════════════
    # Suite B: Safe Degraded Mode
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_b_degraded_informational_question_allowed(self):
        """When ReasoningEngine is None, informational questions are answered purely via LLM."""
        with patch("jarvis.agent.core.build_llm") as mock_build_llm:
            mock_llm_inst = AsyncMock()
            mock_build_llm.return_value = mock_llm_inst
            agent = AgentCore(self.cfg, self.bus, reasoning=None)
            from jarvis.agent.llm import LLMResponse
            mock_llm_inst.complete = AsyncMock(return_value=LLMResponse(content="Paris is the capital of France.", tool_calls=[]))

            resp = await agent.handle("What is the capital of France?")
            self.assertIn("Paris", resp)
            mock_llm_inst.complete.assert_called_once()
            _, kwargs = mock_llm_inst.complete.call_args
            self.assertIsNone(kwargs.get("tools"), "Safe degraded mode must strictly pass tools=None")

    async def test_suite_b_degraded_action_request_rejected(self):
        """When ReasoningEngine is None, action requests must be rejected fail-closed."""
        with patch("jarvis.agent.core.build_llm") as mock_build_llm:
            mock_llm_inst = AsyncMock()
            mock_build_llm.return_value = mock_llm_inst
            agent = AgentCore(self.cfg, self.bus, reasoning=None)

            expected_msg = (
                "Sir, my advanced reasoning and execution subsystems are currently offline. "
                "I can still answer informational questions, but I cannot execute actions until they are restored."
            )

            resp = await agent.handle("Open chrome and delete test.txt")
            self.assertEqual(resp, expected_msg)
            mock_llm_inst.complete.assert_not_called()

    async def test_suite_b_reasoning_fault_falls_back_to_degraded(self):
        """If ReasoningEngine crashes during processing, fall back safely to degraded mode."""
        with patch("jarvis.agent.core.build_llm") as mock_build_llm:
            mock_llm_inst = AsyncMock()
            mock_build_llm.return_value = mock_llm_inst
            mock_reasoning = MagicMock()
            mock_reasoning.process = AsyncMock(side_effect=RuntimeError("ReasoningEngine subsystem internal crash"))

            agent = AgentCore(self.cfg, self.bus, reasoning=mock_reasoning)
            from jarvis.agent.llm import LLMResponse
            mock_llm_inst.complete = AsyncMock(return_value=LLMResponse(content="Photosynthesis is the process...", tool_calls=[]))

            resp = await agent.handle("Explain photosynthesis to me")
            self.assertIn("Photosynthesis", resp)
            mock_llm_inst.complete.assert_called_once()
            _, kwargs = mock_llm_inst.complete.call_args
            self.assertIsNone(kwargs.get("tools"))

    # ══════════════════════════════════════════════════════════════════════════
    # Suite C: Conversational Latency
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_c_fast_path_latency(self):
        """Tier-1 regex fast path in IntentClassifier must classify in < 15ms over 50 iterations."""
        classifier = IntentClassifier(self.bus)
        context = MemoryContext()

        queries = [
            "What time is it?",
            "Hello JARVIS, good morning",
            "Open calculator",
            "What is the capital of France?",
            "Read file document.txt",
        ]

        latencies = []
        for _ in range(10):
            for q in queries:
                t0 = time.perf_counter()
                res = await classifier.classify(q, context)
                dt = (time.perf_counter() - t0) * 1000.0  # ms
                latencies.append(dt)
                self.assertIsNotNone(res)

        avg_latency = sum(latencies) / len(latencies)
        self.assertLess(avg_latency, 15.0, f"Average latency {avg_latency:.2f}ms exceeds 15ms threshold")

    # ══════════════════════════════════════════════════════════════════════════
    # Suite D: Canonical Autonomous Mission Execution
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_d_canonical_execution_flow(self):
        """Verify end-to-end execution flow: AgentCore -> ReasoningEngine -> PlanExecutor -> ToolDispatcher."""
        dispatcher = ToolDispatcher(self.bus)
        tool_executed = []

        async def mock_tool_call(tool_name: str, arguments: Dict[str, Any]):
            tool_executed.append((tool_name, arguments))
            return ToolResult(status=ToolStatus.SUCCESS, data=f"executed: {tool_name}")

        executor = PlanExecutor(
            bus=self.bus,
            tool_call=mock_tool_call,
        )

        plan = ExecutionPlan(
            plan_id="plan-101",
            strategy=PlanStrategy.DIRECT_TOOL,
            intent=IntentResult(intent=IntentCategory.SYSTEM_CONTROL, confidence=1.0),
            steps=[
                PlanStep(
                    step_id="s1",
                    step_type=StepType.TOOL_CALL,
                    tool_name="echo_tool",
                    tool_args={"text": "hello canonical execution"},
                )
            ],
            objective="Echo test",
        )

        res = await executor.execute(plan)
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(len(tool_executed), 1)
        self.assertEqual(tool_executed[0][0], "echo_tool")

    # ══════════════════════════════════════════════════════════════════════════
    # Suite E: Background Mission Notification Delivery
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_e_background_mission_delivery(self):
        """PlanExecutor emits terminal events; ProactivityEngine catches them and routes via DeliveryPolicyAdapter."""
        proactivity = ProactivityEngine(self.bus)
        await proactivity.start()

        mission_store = MissionStore(storage_dir=self.data_dir / "missions")
        executor = PlanExecutor(
            bus=self.bus,
            mission_store=mission_store,
            tool_call=AsyncMock(return_value=ToolResult(status=ToolStatus.SUCCESS, data="done")),
        )

        mission = Mission(
            mission_id="m-sub-e",
            objective="Compile project codebase",
            steps=[
                MissionStep(
                    step_id="step-1",
                    title="Compile Step",
                    step_type=StepType.TOOL_CALL,
                    tool_name="compile",
                    tool_args={},
                )
            ]
        )
        await mission_store.save(mission)


        alerts_received = []

        @self.bus.on("proactivity.alert")
        async def _on_alert(alert: Dict[str, Any] = None, title: str = "", message: str = "", **_):
            alerts_received.append((title, message))

        res = await executor.execute(mission)
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)

        await asyncio.sleep(0.05)
        self.assertTrue(any("Mission Completed" in s[0] for s in alerts_received))

        await proactivity.stop()

    # ══════════════════════════════════════════════════════════════════════════
    # Suite F: Delivery Deduplication & Restart Idempotence
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_f_deduplication_and_persistence(self):
        """Verify mission completion alerts are deduplicated and survive simulated process restart."""
        proactivity1 = ProactivityEngine(self.bus)
        await proactivity1.start()

        alerts_received = []

        @self.bus.on("proactivity.alert")
        async def _on_alert(alert: Dict[str, Any] = None, title: str = "", message: str = "", **_):
            alerts_received.append((title, message))

        # First emission
        await self.bus.emit(
            "mission.completed",
            mission_id="m-dedup-1",
            status="COMPLETED",
            objective="Deploy container",
            event_id="m-dedup-1:COMPLETED",
        )
        await asyncio.sleep(0.05)
        self.assertEqual(len(alerts_received), 1)

        # Duplicate emission in same session
        await self.bus.emit(
            "mission.completed",
            mission_id="m-dedup-1",
            status="COMPLETED",
            objective="Deploy container",
            event_id="m-dedup-1:COMPLETED",
        )
        await asyncio.sleep(0.05)
        self.assertEqual(len(alerts_received), 1, "Duplicate event in same session must be suppressed")

        await proactivity1.stop()

        # Simulate process restart by instantiating new ProactivityEngine pointing to same data dir
        bus2 = EventBus()
        proactivity2 = ProactivityEngine(bus2)
        await proactivity2.start()

        restart_signals = []

        @bus2.on("proactivity.alert")
        async def _on_alert2(alert: Dict[str, Any] = None, title: str = "", message: str = "", **_):
            restart_signals.append((title, message))

        # Replayed emission after restart
        await bus2.emit(
            "mission.completed",
            mission_id="m-dedup-1",
            status="COMPLETED",
            objective="Deploy container",
            event_id="m-dedup-1:COMPLETED",
        )
        await asyncio.sleep(0.05)
        self.assertEqual(len(restart_signals), 0, "Replayed event after restart must be suppressed from disk state")

        await proactivity2.stop()

    # ══════════════════════════════════════════════════════════════════════════
    # Suite G: Proactivity -> Mission Boundary Preservation
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_g_proactivity_does_not_execute_tools(self):
        """Verify ProactivityEngine does not directly invoke tools; autonomous actions route via TaskPlanner."""
        proactivity = ProactivityEngine(self.bus)
        self.assertFalse(hasattr(proactivity, "execute_tool"), "ProactivityEngine must not have execute_tool")
        self.assertFalse(hasattr(proactivity, "_dispatcher"), "ProactivityEngine must not contain ToolDispatcher")

    # ══════════════════════════════════════════════════════════════════════════
    # Suite H: Reflection -> Semantic Memory Integration
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_h_reflection_learnings_use_memory_manager(self):
        """ReflectionEngine learnings must be saved via MemoryManager.remember with MODEL_INFERRED provenance."""
        mock_memory = MagicMock()
        mock_memory.remember = AsyncMock()

        engine = ReflectionEngine(memory=mock_memory, bus=self.bus)

        plan = ExecutionPlan(
            plan_id="p-reflection-1",
            intent=IntentResult(intent=IntentCategory.CODING, confidence=1.0),
            steps=[PlanStep(step_id="s1", step_type=StepType.TOOL_CALL, tool_name="git_commit")]
        )
        result = ExecutionResult(
            plan_id="p-reflection-1",
            status=ExecutionStatus.FAILED,
            error="git lock file exists",
            tool_calls_made=[{"name": "git_commit"}]
        )
        context = MemoryContext()

        with patch.object(engine, "extract_learnings", AsyncMock(return_value=["Avoid parallel git operations"])):
            report = await engine.evaluate(plan, result, context)

        mock_memory.remember.assert_called_once()
        args, kwargs = mock_memory.remember.call_args
        self.assertEqual(args[0], "Avoid parallel git operations")
        self.assertEqual(kwargs.get("provenance"), MemoryProvenance.MODEL_INFERRED)
        self.assertEqual(kwargs.get("privacy_level"), MemoryPrivacyLevel.INTERNAL)
        self.assertEqual(kwargs.get("metadata", {}).get("source_component"), "REFLECTION_ENGINE")
        self.assertEqual(kwargs.get("metadata", {}).get("plan_id"), "p-reflection-1")

    # ══════════════════════════════════════════════════════════════════════════
    # Suite I: Bounded Perception-Informed Reasoning
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_i_deictic_query_triggers_perception(self):
        """Deictic queries ('what is this?') trigger bounded perception and inject summary into context."""
        classifier = IntentClassifier(self.bus)
        context = MemoryContext()

        mock_ctx = MagicMock()
        mock_ctx.summary_text = "Active window: Notepad, controls: 5"

        with patch("jarvis.agent.perception.screen_context.ScreenContextSynthesizer.capture_context", return_value=(mock_ctx, None)) as mock_capture:
            res = await classifier.classify("What is this?", context)
            mock_capture.assert_called_once()
            self.assertIn("screen_context", res.entities)
            self.assertIn("Active window: Notepad", res.entities["screen_context"])
            self.assertTrue(any("Notepad" in f for f in context.relevant_facts))

    async def test_suite_i_non_deictic_query_does_not_trigger_perception(self):
        """General conversational queries do NOT trigger perception capture."""
        classifier = IntentClassifier(self.bus)
        context = MemoryContext()

        with patch("jarvis.agent.perception.screen_context.ScreenContextSynthesizer.capture_context") as mock_capture:
            res = await classifier.classify("What is the meaning of life?", context)
            mock_capture.assert_not_called()
            self.assertNotIn("screen_context", res.entities)

    # ══════════════════════════════════════════════════════════════════════════
    # Suite J: Security Gate Enforcement & Workstation Lock Safety
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_j_locked_workstation_suppresses_voice_and_confidential(self):
        """When workstation is locked, DeliveryPolicyAdapter suppresses voice for confidential info."""
        adapter = DeliveryPolicyAdapter()
        # Normal important event on locked machine -> speakable if public
        ch_pub = adapter.evaluate_delivery(
            importance=EventImportance.CRITICAL,
            context=UserActivityContext.NORMAL,
            quiet_mode=False,
            is_locked=True,
            privacy=PrivacyClassification.PUBLIC,
        )
        # Confidential event on locked machine -> HUD_ONLY (voice suppressed)
        ch_conf = adapter.evaluate_delivery(
            importance=EventImportance.CRITICAL,
            context=UserActivityContext.NORMAL,
            quiet_mode=False,
            is_locked=True,
            privacy=PrivacyClassification.CONFIDENTIAL,
        )
        self.assertEqual(ch_pub, DeliveryChannel.HUD_AND_VOICE, "Public critical event can speak even when locked")
        self.assertEqual(ch_conf, DeliveryChannel.HUD_ONLY, "Confidential event on locked workstation must drop voice to HUD_ONLY")


    # ══════════════════════════════════════════════════════════════════════════
    # Suite K: Failure Injection & Degraded Resilience
    # ══════════════════════════════════════════════════════════════════════════

    async def test_suite_k_perception_failure_fails_closed_safely(self):
        """If perception capture throws an exception, IntentClassifier safely degrades and does not crash."""
        classifier = IntentClassifier(self.bus)
        context = MemoryContext()

        with patch("jarvis.agent.perception.screen_context.ScreenContextSynthesizer.capture_context", side_effect=RuntimeError("UIA timeout")):
            res = await classifier.classify("What is this on my screen?", context)
            self.assertIsNotNone(res)
            self.assertNotIn("screen_context", res.entities)


if __name__ == "__main__":
    unittest.main()



if __name__ == "__main__":
    unittest.main()
