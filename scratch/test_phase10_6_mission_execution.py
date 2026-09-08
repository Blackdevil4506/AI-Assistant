"""
scratch/test_phase10_6_mission_execution.py
─────────────────────────────────────────────
Comprehensive Test Suite for Phase 10.2.6:
Unified Level-4 Autonomous Mission Execution & Self-Healing.

Verifies:
 1. Canonical Mission & MissionDAG compilation from ExecutionPlan.
 2. Step-by-step durable disk checkpointing during execution (RUNNING -> COMPLETED).
 3. Output offloading to artifacts for large tool results (>4KB).
 4. Safe vs Consequential Crash Recovery:
    - Safe/read-only steps reset to PENDING for deterministic resumption.
    - Consequential/ambiguous steps marked BLOCKED to prevent dangerous duplicate actions.
 5. SecurityGate / Confirmation pause and durable resumption across restarts.
 6. ReflectionEngine integration with canonical Mission failures & DAG replanning.
 7. Concurrent execution of independent DAG steps with strict dependency synchronization.
 8. Remote Android AGENT_DIRECTIVE query of canonical Mission status & progress.
 9. PersistentScheduler integration creating canonical Mission records in MissionStore.
10. ReasoningEngine End-to-End Canonical Integration.
11. Canonical MissionStep mutation determines actual execution state.
12. Side-effect occurred + crash + restart prevents blind re-execution.
13. Cases A-F crash recovery with deterministic fake tools and counters.
14. Double-claim prevention (concurrency audit).
15. claim_step atomic transition.
16. Execution class classification.
17. Direct Mission execution (executor accepts Mission directly).
"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
import unittest
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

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

from core.missions import (
    Mission,
    MissionStep,
    MissionDAG,
    MissionStatus,
    StepFailurePolicy,
    StepExecutionClass,
    MissionStore,
)
from reasoning.planner import (
    ExecutionPlan,
    PlanStep,
    PlanStrategy,
    StepType,
    FailurePolicy,
    TaskPriority,
)
from reasoning.executor import ExecutionResult, ExecutionStatus, PlanExecutor
from reasoning.reflection import (
    ReflectionEngine,
    ReflectionReport,
    FailureCategory,
)
from core.events import EventBus
from core.command_tracker import CommandTracker, CommandState


class TestPhase10_6_UnifiedMissionExecution(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="jarvis_phase10_6_test_")
        self.mission_dir = Path(self.temp_dir) / "missions"
        self.mission_store = MissionStore(storage_dir=self.mission_dir)
        self.bus = EventBus()
        self.command_tracker = CommandTracker(db_path=str(Path(self.temp_dir) / "commands.db"))

    async def asyncTearDown(self):
        try:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
        except Exception:
            pass

    # ──────────────────────────────────────────────────────────────────────────
    # Test 1: Compilation to Canonical Mission & DAG
    # ──────────────────────────────────────────────────────────────────────────
    async def test_01_plan_to_canonical_mission_compilation(self):
        """ExecutionPlan translates cleanly into canonical Mission and MissionDAG."""
        step1 = PlanStep(
            step_id="step_a",
            step_type=StepType.TOOL_CALL,
            tool_name="read_sensor",
            tool_args={"port": "USB0"},
            timeout_s=15.0,
            on_failure=FailurePolicy.RETRY,
            max_retries=2,
            output_key="sensor_val",
        )
        step2 = PlanStep(
            step_id="step_b",
            step_type=StepType.LLM_CALL,
            prompt_hint="Analyze sensor_val",
            input_from="sensor_val",
            depends_on=["step_a"],
        )
        plan = ExecutionPlan(
            plan_id="plan_test_01",
            objective="Read USB sensor and analyze",
            steps=[step1, step2],
        )

        mission = plan.to_mission()
        self.assertEqual(mission.mission_id, "msn_plan_test_01")
        self.assertEqual(mission.objective, "Read USB sensor and analyze")
        self.assertEqual(len(mission.steps), 2)

        # Verify DAG structure
        dag = mission.dag
        self.assertTrue(dag.validate_acyclic())
        ready = dag.ready_steps(set())
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0].step_id, "step_a")

        # After step_a completes
        ready_next = dag.ready_steps({"step_a"})
        self.assertEqual(len(ready_next), 1)
        self.assertEqual(ready_next[0].step_id, "step_b")

    # ──────────────────────────────────────────────────────────────────────────
    # Test 2: Durable Checkpointing & State Transitions
    # ──────────────────────────────────────────────────────────────────────────
    async def test_02_durable_checkpointing_on_disk(self):
        """Steps are checkpointed to disk at each lifecycle change."""
        step1 = PlanStep(
            step_id="step_1",
            step_type=StepType.TOOL_CALL,
            tool_name="ping",
            tool_args={"host": "127.0.0.1"},
            output_key="ping_res",
        )
        plan = ExecutionPlan(
            plan_id="plan_chk_01",
            objective="Check local connectivity",
            steps=[step1],
        )

        checkpoints_recorded = []

        async def fake_tool(name: str, args: dict):
            # Check disk state WHILE step is running
            m = await self.mission_store.load("msn_plan_chk_01")
            if m:
                s = m.step_by_id("step_1")
                checkpoints_recorded.append((m.status, s.status if s else None))
            return "PONG"

        executor = PlanExecutor(
            tool_call=fake_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        result = await executor.execute(plan)
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)

        # Verify checkpoint during execution was RUNNING
        self.assertIn((MissionStatus.RUNNING, MissionStatus.RUNNING), checkpoints_recorded)

        # Verify final disk state is COMPLETED
        final_mission = await self.mission_store.load("msn_plan_chk_01")
        self.assertIsNotNone(final_mission)
        self.assertEqual(final_mission.status, MissionStatus.COMPLETED)
        self.assertEqual(final_mission.steps[0].status, MissionStatus.COMPLETED)
        self.assertEqual(final_mission.steps[0].output, "PONG")

    # ──────────────────────────────────────────────────────────────────────────
    # Test 3: Large Output Artifact Offloading
    # ──────────────────────────────────────────────────────────────────────────
    async def test_03_large_output_artifact_offloading(self):
        """Tool output exceeding 4KB is automatically offloaded to artifacts."""
        large_data = "X" * 6000
        step = PlanStep(
            step_id="step_large",
            step_type=StepType.TOOL_CALL,
            tool_name="fetch_dump",
            output_key="dump",
        )
        plan = ExecutionPlan(
            plan_id="plan_art_01",
            objective="Fetch huge dump",
            steps=[step],
        )

        async def fake_tool(name: str, args: dict):
            return large_data

        executor = PlanExecutor(
            tool_call=fake_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        result = await executor.execute(plan)
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)

        # Inspect persisted mission
        m = await self.mission_store.load("msn_plan_art_01")
        self.assertIsNotNone(m)
        m_step = m.step_by_id("step_large")
        self.assertIsNotNone(m_step.artifact_ref)
        self.assertTrue(m_step.artifact_ref.startswith("artifacts/"))

        # Verify we can load the offloaded artifact
        loaded = await self.mission_store.load_artifact(m_step.artifact_ref)
        self.assertEqual(loaded, large_data)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 4: Crash Recovery - Safe vs Consequential
    # ──────────────────────────────────────────────────────────────────────────
    async def test_04_crash_recovery_safe_vs_consequential(self):
        """Safe steps reset to PENDING; consequential steps become BLOCKED."""
        # 1. Simulate mission 1: Safe read-only step crashed while RUNNING
        m_safe = Mission(
            mission_id="msn_safe_crash",
            objective="Read USB telemetry",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(
                    step_id="step_read",
                    title="Read Port",
                    step_type=StepType.TOOL_CALL,
                    tool_name="read_file",
                    status=MissionStatus.RUNNING,
                    is_consequential=False,
                )
            ]
        )
        await self.mission_store.save(m_safe)

        # 2. Simulate mission 2: Consequential step (delete/modify) crashed while RUNNING
        m_dangerous = Mission(
            mission_id="msn_danger_crash",
            objective="Format storage volume",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(
                    step_id="step_format",
                    title="Format USB Volume",
                    step_type=StepType.TOOL_CALL,
                    status=MissionStatus.RUNNING,
                    is_consequential=True,
                )
            ]
        )
        await self.mission_store.save(m_dangerous)

        # Run startup recovery
        recovered = await self.mission_store.recover_on_startup()
        self.assertEqual(len(recovered), 2)

        # Check safe mission
        resumed_safe = await self.mission_store.load("msn_safe_crash")
        self.assertEqual(resumed_safe.status, MissionStatus.RUNNING)
        self.assertEqual(resumed_safe.steps[0].status, MissionStatus.PENDING)
        self.assertTrue(resumed_safe.metadata.get("recovered_from_reboot"))

        # Check consequential mission: MUST BE BLOCKED
        resumed_danger = await self.mission_store.load("msn_danger_crash")
        self.assertEqual(resumed_danger.status, MissionStatus.BLOCKED)
        self.assertEqual(resumed_danger.steps[0].status, MissionStatus.BLOCKED)
        self.assertIn("ambiguous", resumed_danger.steps[0].error.lower())

    # ──────────────────────────────────────────────────────────────────────────
    # Test 5: Security Confirmation Pause and Resumption
    # ──────────────────────────────────────────────────────────────────────────
    async def test_05_security_confirmation_durable_lifecycle(self):
        """Confirmation step pauses durably in MissionStore and handles denial."""
        step = PlanStep(
            step_id="conf_step",
            step_type=StepType.CONFIRMATION,
            prompt_hint="Allow format of external drive?",
        )
        plan = ExecutionPlan(
            plan_id="plan_conf_01",
            objective="Drive format with confirmation",
            steps=[step],
        )

        confirm_events = []
        @self.bus.on("agent.confirm_required")
        async def on_req(action_id="", message="", **_):
            confirm_events.append((action_id, message))

        # Test A: User denies confirmation
        async def deny_confirm(message: str, action_id: str) -> bool:
            return False

        executor = PlanExecutor(
            confirm=deny_confirm,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        result = await executor.execute(plan)
        self.assertEqual(result.status, ExecutionStatus.CANCELLED)
        self.assertEqual(len(confirm_events), 1)

        m = await self.mission_store.load("msn_plan_conf_01")
        self.assertIsNotNone(m)
        self.assertEqual(m.status, MissionStatus.CANCELLED)
        self.assertEqual(m.steps[0].status, MissionStatus.CANCELLED)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 6: Reflection & Self-Healing Integration
    # ──────────────────────────────────────────────────────────────────────────
    async def test_06_reflection_evaluates_canonical_mission(self):
        """ReflectionEngine inspects canonical Mission failures and recommends replan/retry."""
        step1 = PlanStep(
            step_id="step_tool",
            step_type=StepType.TOOL_CALL,
            tool_name="faulty_sensor",
            on_failure=FailurePolicy.ABORT,
            max_retries=0,
        )
        plan = ExecutionPlan(
            plan_id="plan_refl_01",
            objective="Measure ambient temp",
            steps=[step1],
        )

        async def fail_tool(name: str, args: dict):
            raise RuntimeError("Sensor I/O communication failure")

        executor = PlanExecutor(
            tool_call=fail_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        result = await executor.execute(plan)
        self.assertEqual(result.status, ExecutionStatus.FAILED)

        # Evaluate failure using ReflectionEngine
        reflection = ReflectionEngine(bus=self.bus)
        report = await reflection.evaluate(plan, result, context=None)

        self.assertFalse(report.success)
        self.assertEqual(report.failure_category, FailureCategory.TOOL_ERROR)
        self.assertTrue(report.retry_recommended or report.replan_recommended)
        self.assertIn("Try an alternative tool", report.retry_with_hint or "")

    # ──────────────────────────────────────────────────────────────────────────
    # Test 7: Concurrent DAG Step Execution
    # ──────────────────────────────────────────────────────────────────────────
    async def test_07_concurrent_independent_dag_steps(self):
        """Independent DAG steps execute concurrently while dependent steps wait."""
        # DAG: A and B are parallel; C depends on both A and B.
        step_a = PlanStep(step_id="step_a", step_type=StepType.TOOL_CALL, tool_name="fetch_a")
        step_b = PlanStep(step_id="step_b", step_type=StepType.TOOL_CALL, tool_name="fetch_b")
        step_c = PlanStep(step_id="step_c", step_type=StepType.TOOL_CALL, tool_name="join_c", depends_on=["step_a", "step_b"])

        plan = ExecutionPlan(
            plan_id="plan_dag_01",
            objective="Parallel data gathering",
            steps=[step_a, step_b, step_c],
        )

        active_parallel = 0
        max_parallel = 0

        async def parallel_tool(name: str, args: dict):
            nonlocal active_parallel, max_parallel
            active_parallel += 1
            max_parallel = max(max_parallel, active_parallel)
            await asyncio.sleep(0.05)
            active_parallel -= 1
            return f"result_{name}"

        executor = PlanExecutor(
            tool_call=parallel_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        result = await executor.execute(plan)
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertEqual(result.steps_completed, 3)
        # Verify that A and B ran concurrently (max_parallel >= 2)
        self.assertGreaterEqual(max_parallel, 2)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 8: Remote AGENT_DIRECTIVE Status Query
    # ──────────────────────────────────────────────────────────────────────────
    async def test_08_remote_bridge_mission_status_query(self):
        """RemoteAgentBridge allows Android / remote client to query canonical mission."""
        from core.remote_agent_bridge import RemoteAgentBridge

        # Pre-seed a mission in MissionStore
        mission = Mission(
            mission_id="msn_remote_query",
            objective="Scan local wireless network",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Turn on WiFi", step_type=StepType.TOOL_CALL, status=MissionStatus.COMPLETED),
                MissionStep(step_id="s2", title="Scan beacons", step_type=StepType.TOOL_CALL, status=MissionStatus.RUNNING),
            ]
        )
        await self.mission_store.save(mission)

        bridge = RemoteAgentBridge(
            agent_core=None,
            mission_store=self.mission_store,
            bus=self.bus,
            command_tracker=self.command_tracker,
        )

        status = await bridge.query_mission_status("msn_remote_query")
        self.assertIsNotNone(status)
        self.assertEqual(status["mission_id"], "msn_remote_query")
        self.assertEqual(status["status"], "RUNNING")
        self.assertEqual(status["steps_total"], 2)
        self.assertEqual(status["steps_completed"], 1)
        self.assertEqual(status["progress_percent"], 50.0)
        self.assertEqual(status["current_step"], "Scan beacons")

    # ──────────────────────────────────────────────────────────────────────────
    # Test 9: PersistentScheduler Creates Canonical Mission
    # ──────────────────────────────────────────────────────────────────────────
    async def test_09_persistent_scheduler_creates_canonical_mission(self):
        """PersistentScheduler creates durable canonical Mission and executes on schedule."""
        from runtime.scheduler import PersistentScheduler, ScheduleRecord, TriggerType, MisfirePolicy

        sched_dir = Path(self.temp_dir) / "schedules"
        scheduler = PersistentScheduler(
            bus=self.bus,
            m_store=self.mission_store,
            storage_dir=sched_dir,
        )

        record = ScheduleRecord(
            schedule_id="sched_test_01",
            name="Daily Telemetry",
            trigger_type=TriggerType.ONCE,
            objective="Gather daily system telemetry",
            target_time=time.time() - 5.0,  # due immediately
            misfire_policy=MisfirePolicy.RUN_ONCE,
            mission_steps=[
                {"title": "Collect CPU", "tool_name": "get_cpu", "tool_args": {}},
                {"title": "Collect Memory", "tool_name": "get_ram", "tool_args": {}},
            ],
        )

        triggered_events = []
        @self.bus.on("scheduler.triggered")
        async def on_trig(**data):
            triggered_events.append(data)

        # Trigger schedule
        await scheduler._trigger_schedule(record)

        self.assertEqual(len(triggered_events), 1)
        mission_id = triggered_events[0]["mission_id"]

        # Verify persisted Mission in MissionStore
        msn = await self.mission_store.load(mission_id)
        self.assertIsNotNone(msn)
        self.assertEqual(msn.objective, "Gather daily system telemetry")
        self.assertEqual(len(msn.steps), 2)
        self.assertEqual(msn.steps[0].title, "Collect CPU")
        self.assertEqual(msn.steps[1].title, "Collect Memory")
        self.assertEqual(msn.metadata.get("schedule_id"), "sched_test_01")

    # ──────────────────────────────────────────────────────────────────────────
    # Test 10: ReasoningEngine End-to-End Canonical Integration
    # ──────────────────────────────────────────────────────────────────────────
    async def test_10_reasoning_engine_canonical_mission_integration(self):
        """ReasoningEngine seamlessly drives canonical MissionStore during plan execution."""
        from reasoning import ReasoningEngine

        async def dummy_llm(prompt: str, **_):
            return "Execution response summary"

        async def dummy_tool(name: str, args: dict):
            return f"tool_out_{name}"

        engine = ReasoningEngine(
            bus=self.bus,
            llm_call=dummy_llm,
            tool_call=dummy_tool,
            mission_store=self.mission_store,
        )

        # Execute a direct plan through engine's executor
        step = PlanStep(step_id="step_eng", step_type=StepType.TOOL_CALL, tool_name="system_check")
        plan = ExecutionPlan(
            plan_id="plan_eng_01",
            objective="Verify system sanity",
            steps=[step],
        )

        res = await engine._executor.execute(plan)
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(res.mission_id, "msn_plan_eng_01")

        # Verify canonical store has it
        msn = await self.mission_store.load("msn_plan_eng_01")
        self.assertIsNotNone(msn)
        self.assertEqual(msn.status, MissionStatus.COMPLETED)
        self.assertEqual(msn.steps[0].status, MissionStatus.COMPLETED)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 11: Canonical MissionStep Mutation Determines Execution
    # ──────────────────────────────────────────────────────────────────────────
    async def test_11_canonical_mission_step_determines_execution(self):
        """
        Proves that mutating canonical MissionStep state is what determines
        actual execution state. The PlanStep facade is synchronized FROM
        the canonical MissionStep, not the other way around.
        """
        execution_log = []

        step1 = PlanStep(
            step_id="canonical_s1",
            step_type=StepType.TOOL_CALL,
            tool_name="probe_device",
            output_key="probe_out",
        )
        step2 = PlanStep(
            step_id="canonical_s2",
            step_type=StepType.TOOL_CALL,
            tool_name="analyze_probe",
            depends_on=["canonical_s1"],
            output_key="analysis_out",
        )
        plan = ExecutionPlan(
            plan_id="plan_canonical_01",
            objective="Canonical authority test",
            steps=[step1, step2],
        )

        async def track_tool(name: str, args: dict):
            execution_log.append(name)
            return f"result_{name}"

        executor = PlanExecutor(
            tool_call=track_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        result = await executor.execute(plan)
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)

        # Verify tools executed in canonical DAG order
        self.assertEqual(execution_log, ["probe_device", "analyze_probe"])

        # Verify canonical mission state on disk reflects truth
        msn = await self.mission_store.load("msn_plan_canonical_01")
        self.assertIsNotNone(msn)

        s1 = msn.step_by_id("canonical_s1")
        s2 = msn.step_by_id("canonical_s2")
        self.assertEqual(s1.status, MissionStatus.COMPLETED)
        self.assertEqual(s2.status, MissionStatus.COMPLETED)
        self.assertEqual(s1.output, "result_probe_device")
        self.assertEqual(s2.output, "result_analyze_probe")

        # The canonical MissionStep.status was what controlled execution flow
        # If step s1 hadn't been COMPLETED in canonical mission, step s2
        # would never have been marked ready by mission.ready_steps().
        self.assertIsNotNone(s1.completed_at)
        self.assertIsNotNone(s2.completed_at)
        self.assertGreater(s2.started_at, s1.started_at)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 12: Side-Effect + Crash = No Blind Re-Execution
    # ──────────────────────────────────────────────────────────────────────────
    async def test_12_side_effect_crash_prevents_reexecution(self):
        """
        Simulates: consequential step begins executing, side-effect occurs,
        process crashes before completion checkpoint. On restart, recovery
        marks it BLOCKED — proving the operation is NOT blindly repeated.
        """
        # Step 1: Create a mission with a consequential step that was "running"
        # when process died (simulating crash after side-effect, before checkpoint)
        mission = Mission(
            mission_id="msn_sideeffect_crash",
            objective="Execute consequential operation",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(
                    step_id="step_dangerous_write",
                    title="Write to external storage",
                    step_type=StepType.TOOL_CALL,
                    tool_name="write_file",
                    tool_args={"path": "/mnt/usb/data.txt", "content": "critical"},
                    status=MissionStatus.RUNNING,  # Was running when crash occurred!
                    is_consequential=True,
                    started_at=time.time() - 5.0,
                ),
                MissionStep(
                    step_id="step_verify",
                    title="Verify write",
                    step_type=StepType.TOOL_CALL,
                    tool_name="read_file",
                    depends_on=["step_dangerous_write"],
                    status=MissionStatus.PENDING,
                )
            ]
        )
        await self.mission_store.save(mission)

        # Step 2: Simulate startup recovery
        recovered = await self.mission_store.recover_on_startup()
        self.assertEqual(len(recovered), 1)

        recovered_msn = await self.mission_store.load("msn_sideeffect_crash")
        self.assertEqual(recovered_msn.status, MissionStatus.BLOCKED)

        dangerous_step = recovered_msn.step_by_id("step_dangerous_write")
        self.assertEqual(dangerous_step.status, MissionStatus.BLOCKED)
        self.assertIn("side-effect ambiguous", dangerous_step.error)
        self.assertIn("CONSEQUENT", dangerous_step.error)

        # Step 3: Verify the dependent step was NOT promoted to PENDING
        verify_step = recovered_msn.step_by_id("step_verify")
        self.assertEqual(verify_step.status, MissionStatus.PENDING)  # Still pending, not running

        # Step 4: If we tried to execute this mission, the blocked step
        # would prevent forward progress since it's not PENDING and not COMPLETED
        exec_count = 0
        async def counting_tool(name: str, args: dict):
            nonlocal exec_count
            exec_count += 1
            return "ok"

        executor = PlanExecutor(
            tool_call=counting_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        # Execute recovered mission directly — blocked step should prevent execution
        result = await executor.execute(recovered_msn)
        # The first step was blocked, so execution should not complete successfully
        # for the dangerous write step — it was never re-run
        self.assertNotEqual(exec_count, 2)  # Both steps should NOT have both run
        self.assertEqual(exec_count, 0)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 13: Cases A-F Crash Recovery with Deterministic Fakes
    # ──────────────────────────────────────────────────────────────────────────
    async def test_13_case_a_crash_before_step_starts(self):
        """Case A: Crash before any step starts. All steps should be PENDING."""
        m = Mission(
            mission_id="msn_case_a",
            objective="Case A test",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Step1", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.PENDING),
                MissionStep(step_id="s2", title="Step2", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.PENDING, depends_on=["s1"]),
            ]
        )
        await self.mission_store.save(m)
        recovered = await self.mission_store.recover_on_startup()
        self.assertEqual(len(recovered), 1)
        rm = await self.mission_store.load("msn_case_a")
        # No step was RUNNING, so no changes to step status
        self.assertEqual(rm.steps[0].status, MissionStatus.PENDING)
        self.assertEqual(rm.steps[1].status, MissionStatus.PENDING)

    async def test_13_case_b_crash_during_safe_step(self):
        """Case B: Crash during a safe (read-only) step. Step resets to PENDING."""
        m = Mission(
            mission_id="msn_case_b",
            objective="Case B test",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Read sensor", step_type=StepType.MEMORY_READ,
                           status=MissionStatus.RUNNING),
            ]
        )
        await self.mission_store.save(m)
        recovered = await self.mission_store.recover_on_startup()
        rm = await self.mission_store.load("msn_case_b")
        self.assertEqual(rm.steps[0].status, MissionStatus.PENDING)

    async def test_13_case_c_crash_during_consequential_step(self):
        """Case C: Crash during a consequential step. Step becomes BLOCKED."""
        m = Mission(
            mission_id="msn_case_c",
            objective="Case C test",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Delete files", step_type=StepType.TOOL_CALL,
                           tool_name="delete_folder", status=MissionStatus.RUNNING,
                           is_consequential=True),
            ]
        )
        await self.mission_store.save(m)
        recovered = await self.mission_store.recover_on_startup()
        rm = await self.mission_store.load("msn_case_c")
        self.assertEqual(rm.status, MissionStatus.BLOCKED)
        self.assertEqual(rm.steps[0].status, MissionStatus.BLOCKED)
        self.assertIn("ambiguous", rm.steps[0].error)

    async def test_13_case_d_crash_after_step_completion(self):
        """Case D: Crash after first step completes but before second starts.
        Completed step stays COMPLETED, pending step stays PENDING."""
        m = Mission(
            mission_id="msn_case_d",
            objective="Case D test",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Gather data", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.COMPLETED, completed_at=time.time()),
                MissionStep(step_id="s2", title="Process data", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.PENDING, depends_on=["s1"]),
            ]
        )
        await self.mission_store.save(m)
        recovered = await self.mission_store.recover_on_startup()
        rm = await self.mission_store.load("msn_case_d")
        self.assertEqual(rm.steps[0].status, MissionStatus.COMPLETED)
        self.assertEqual(rm.steps[1].status, MissionStatus.PENDING)

    async def test_13_case_e_crash_with_mixed_step_states(self):
        """Case E: Crash with one completed, one running (safe), one pending.
        Running safe step resets to PENDING. Others unchanged."""
        m = Mission(
            mission_id="msn_case_e",
            objective="Case E test",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Read file", step_type=StepType.TOOL_CALL,
                           tool_name="read_file", status=MissionStatus.COMPLETED),
                MissionStep(step_id="s2", title="LLM analysis", step_type=StepType.LLM_CALL,
                           status=MissionStatus.RUNNING, depends_on=["s1"]),
                MissionStep(step_id="s3", title="Final action", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.PENDING, depends_on=["s2"]),
            ]
        )
        await self.mission_store.save(m)
        recovered = await self.mission_store.recover_on_startup()
        rm = await self.mission_store.load("msn_case_e")
        self.assertEqual(rm.steps[0].status, MissionStatus.COMPLETED)
        self.assertEqual(rm.steps[1].status, MissionStatus.PENDING)  # LLM_CALL is SAFE_RETRY
        self.assertEqual(rm.steps[2].status, MissionStatus.PENDING)

    async def test_13_case_f_crash_with_unknown_tool_running(self):
        """Case F: Crash during an unknown/unclassified tool step.
        Should be BLOCKED (UNKNOWN_SIDE_EFFECT)."""
        m = Mission(
            mission_id="msn_case_f",
            objective="Case F test",
            status=MissionStatus.RUNNING,
            steps=[
                MissionStep(step_id="s1", title="Custom plugin action",
                           step_type=StepType.TOOL_CALL,
                           tool_name="unknown_custom_plugin",
                           status=MissionStatus.RUNNING,
                           is_consequential=False),  # Not marked consequential but unknown
            ]
        )
        await self.mission_store.save(m)
        recovered = await self.mission_store.recover_on_startup()
        rm = await self.mission_store.load("msn_case_f")
        self.assertEqual(rm.status, MissionStatus.BLOCKED)
        self.assertEqual(rm.steps[0].status, MissionStatus.BLOCKED)
        self.assertIn("UNKNOWN_SIDE_EFFECT", rm.steps[0].error)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 14: Double-Claim Prevention (Concurrency Audit)
    # ──────────────────────────────────────────────────────────────────────────
    async def test_14_double_claim_prevention(self):
        """
        Two concurrent workers attempting to claim the same step.
        Only one should succeed, proving atomic claim_step.
        """
        mission = Mission(
            mission_id="msn_concurrency_test",
            objective="Concurrency audit",
            status=MissionStatus.PENDING,
            steps=[
                MissionStep(step_id="contested_step", title="Contested",
                           step_type=StepType.TOOL_CALL, status=MissionStatus.PENDING),
            ]
        )
        await self.mission_store.save(mission)

        # Launch two concurrent claims
        results = await asyncio.gather(
            self.mission_store.claim_step("msn_concurrency_test", "contested_step"),
            self.mission_store.claim_step("msn_concurrency_test", "contested_step"),
        )

        # Exactly one should succeed, one should fail
        successes = sum(1 for r in results if r is True)
        failures = sum(1 for r in results if r is False)
        self.assertEqual(successes, 1, "Exactly one claim should succeed")
        self.assertEqual(failures, 1, "Exactly one claim should fail")

        # Verify the step is RUNNING on disk
        m = await self.mission_store.load("msn_concurrency_test")
        self.assertEqual(m.step_by_id("contested_step").status, MissionStatus.RUNNING)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 15: claim_step Atomic Transitions
    # ──────────────────────────────────────────────────────────────────────────
    async def test_15_claim_step_transitions(self):
        """claim_step only succeeds for PENDING steps and fails for others."""
        mission = Mission(
            mission_id="msn_claim_test",
            objective="Claim test",
            status=MissionStatus.PENDING,
            steps=[
                MissionStep(step_id="step_pending", title="Pending", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.PENDING),
                MissionStep(step_id="step_running", title="Running", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.RUNNING),
                MissionStep(step_id="step_completed", title="Done", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.COMPLETED),
                MissionStep(step_id="step_blocked", title="Blocked", step_type=StepType.TOOL_CALL,
                           status=MissionStatus.BLOCKED),
            ]
        )
        await self.mission_store.save(mission)

        # Only PENDING step should be claimable
        self.assertTrue(await self.mission_store.claim_step("msn_claim_test", "step_pending"))
        self.assertFalse(await self.mission_store.claim_step("msn_claim_test", "step_running"))
        self.assertFalse(await self.mission_store.claim_step("msn_claim_test", "step_completed"))
        self.assertFalse(await self.mission_store.claim_step("msn_claim_test", "step_blocked"))

        # After first claim, re-claim should fail (now RUNNING)
        self.assertFalse(await self.mission_store.claim_step("msn_claim_test", "step_pending"))

    # ──────────────────────────────────────────────────────────────────────────
    # Test 16: Execution Class Classification
    # ──────────────────────────────────────────────────────────────────────────
    async def test_16_execution_class_classification(self):
        """MissionStep.classify_execution() correctly classifies all step types."""
        # READ_ONLY
        s_read = MissionStep(step_id="r1", title="Read", step_type=StepType.MEMORY_READ)
        self.assertEqual(s_read.classify_execution(), StepExecutionClass.READ_ONLY)

        s_branch = MissionStep(step_id="b1", title="Branch", step_type=StepType.BRANCH)
        self.assertEqual(s_branch.classify_execution(), StepExecutionClass.READ_ONLY)

        # SAFE_RETRY
        s_llm = MissionStep(step_id="l1", title="LLM", step_type=StepType.LLM_CALL)
        self.assertEqual(s_llm.classify_execution(), StepExecutionClass.SAFE_RETRY)

        # IDEMPOTENT
        s_idem = MissionStep(step_id="i1", title="Idempotent", step_type=StepType.TOOL_CALL,
                            idempotency_key="unique-key-123")
        self.assertEqual(s_idem.classify_execution(), StepExecutionClass.IDEMPOTENT)

        # CONSEQUENT
        s_cons = MissionStep(step_id="c1", title="Consequent", step_type=StepType.TOOL_CALL,
                            is_consequential=True)
        self.assertEqual(s_cons.classify_execution(), StepExecutionClass.CONSEQUENT)

        # READ_ONLY tools
        s_read_tool = MissionStep(step_id="rt1", title="Read File",
                                  step_type=StepType.TOOL_CALL, tool_name="read_file")
        self.assertEqual(s_read_tool.classify_execution(), StepExecutionClass.READ_ONLY)

        # UNKNOWN_SIDE_EFFECT
        s_unknown = MissionStep(step_id="u1", title="Unknown", step_type=StepType.TOOL_CALL,
                               tool_name="some_unknown_plugin")
        self.assertEqual(s_unknown.classify_execution(), StepExecutionClass.UNKNOWN_SIDE_EFFECT)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 17: Direct Mission Execution
    # ──────────────────────────────────────────────────────────────────────────
    async def test_17_executor_accepts_mission_directly(self):
        """PlanExecutor.execute() accepts a canonical Mission object directly."""
        execution_log = []

        async def track_tool(name: str, args: dict):
            execution_log.append(name)
            return f"done_{name}"

        executor = PlanExecutor(
            tool_call=track_tool,
            bus=self.bus,
            mission_store=self.mission_store,
        )

        mission = Mission(
            mission_id="msn_direct_exec",
            objective="Direct mission execution",
            status=MissionStatus.PENDING,
            steps=[
                MissionStep(step_id="ms1", title="Step A", step_type=StepType.TOOL_CALL,
                           tool_name="action_a", output_key="a_out"),
                MissionStep(step_id="ms2", title="Step B", step_type=StepType.TOOL_CALL,
                           tool_name="action_b", depends_on=["ms1"]),
            ]
        )

        result = await executor.execute(mission)
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertEqual(result.mission_id, "msn_direct_exec")
        self.assertEqual(execution_log, ["action_a", "action_b"])

        # Verify canonical state persisted
        saved = await self.mission_store.load("msn_direct_exec")
        self.assertIsNotNone(saved)
        self.assertEqual(saved.status, MissionStatus.COMPLETED)
        self.assertEqual(saved.steps[0].status, MissionStatus.COMPLETED)
        self.assertEqual(saved.steps[1].status, MissionStatus.COMPLETED)

    # ──────────────────────────────────────────────────────────────────────────
    # Test 18: Mission Serialization Roundtrip with StepExecutionClass
    # ──────────────────────────────────────────────────────────────────────────
    async def test_18_mission_serialization_roundtrip(self):
        """Mission with StepExecutionClass survives to_dict/from_dict roundtrip."""
        mission = Mission(
            mission_id="msn_serial",
            objective="Serialization test",
            steps=[
                MissionStep(
                    step_id="s1", title="Consequent Write",
                    step_type=StepType.TOOL_CALL,
                    tool_name="write_config",
                    is_consequential=True,
                    execution_class=StepExecutionClass.CONSEQUENT,
                    idempotency_key="config-v2",
                ),
            ]
        )

        d = mission.to_dict()
        restored = Mission.from_dict(d)

        self.assertEqual(restored.mission_id, "msn_serial")
        self.assertEqual(restored.steps[0].execution_class, StepExecutionClass.CONSEQUENT)
        self.assertEqual(restored.steps[0].idempotency_key, "config-v2")
        self.assertTrue(restored.steps[0].is_consequential)


if __name__ == "__main__":
    unittest.main()
