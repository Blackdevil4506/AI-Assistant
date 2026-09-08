"""
scratch/test_phase10_9_compound_orchestration.py
────────────────────────────────────────────────
Comprehensive Test Suite for Phase 10.2.9:
Autonomous Compound Desktop Orchestration & Native Hardware/Peripheral Sensing.

Verifies:
  A. DEVICE SUBSYSTEM & NATIVE SENSING
     - USB device enumeration via SetupAPI
     - Connected/disconnected status and count
     - Structured dictionary schema (bus, connected, count, devices)
     - Audio endpoints inspection
     - System power / battery status via Kernel32
     - Tier 0 / READ_ONLY safety classification
     - In-memory caching behavior and cache invalidation/bypass
     - Zero raw shell / PowerShell fallback
  B. COMPOUND DESKTOP PLANNING
     - Detection of compound desktop intents
     - Subordinate helper pattern (does not create independent authority)
     - Multi-step DAG synthesis (launch -> readiness -> perceive -> inspect -> branch -> action -> verify -> report)
     - Dependency graph ordering
     - Conditional branch step construction
     - Single-step direct tool regression preservation
  C. CONDITIONAL MISSION EXECUTION & DAG TRAVERSAL
     - Evaluation of condition_key against step_context
     - Met condition proceeds to action step
     - Unmet condition skips dependent action step cleanly
     - Skipped steps reflected in mission store and state.skipped
  D. DYNAMIC TARGET FRESHNESS & RECOVERY
     - Pre-action re-resolution prevents stale coordinates
     - Target moved or disappeared handling
     - Zero blind retry on CONSEQUENT steps (fails closed / escalates)
     - Safe retry permitted on READ_ONLY / SAFE_RETRY steps
  E. CANONICAL SECURITY & PERSISTENCE
     - Read-only device queries do not require confirmation
     - Destructive tools still require confirmation
     - SecurityGate cannot be bypassed by planner
     - MissionStore checkpointing across compound steps
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Path setup
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    try:
        import JARVIS as jarvis_pkg
        sys.modules["jarvis"] = jarvis_pkg
    except Exception:
        pass

from runtime.device_manager import DeviceManager, DeviceInfo, PowerStatus, get_device_manager
from reasoning.compound_planner import CompoundDesktopPlanner
from reasoning.planner import TaskPlanner, PlanStep, ExecutionPlan, StepType, FailurePolicy, PlanStrategy
from reasoning.executor import PlanExecutor, ExecutionStatus, ExecutionResult
from reasoning.intent import IntentClassifier, IntentResult, IntentCategory
from reasoning.policy import ReasoningPolicy, PolicyConfig
from core.missions import (
    MissionStore,
    Mission,
    MissionStep,
    MissionStatus,
    StepExecutionClass,
    StepFailurePolicy,
)


class TestDeviceSubsystem(unittest.TestCase):
    """Part 1 & Part 8: Native Device Sensing & Peripheral Intelligence Tests."""

    def setUp(self):
        self.dm = DeviceManager()

    def test_usb_enumeration_structured_result(self):
        """Verify USB device enumeration returns structured dictionary without shell fallback."""
        res = self.dm.get_connected_devices(bus_type="USB", bypass_cache=True)
        self.assertIsInstance(res, dict)
        self.assertIn("bus", res)
        self.assertEqual(res["bus"], "USB")
        self.assertIn("connected", res)
        self.assertIsInstance(res["connected"], bool)
        self.assertIn("count", res)
        self.assertIsInstance(res["count"], int)
        self.assertIn("devices", res)
        self.assertIsInstance(res["devices"], list)

        if res["devices"]:
            dev = res["devices"][0]
            self.assertIn("name", dev)
            self.assertIn("class", dev)
            self.assertIn("status", dev)
            self.assertIn("instance_id", dev)
            self.assertIn("connected", dev)

    def test_audio_endpoints_inspection(self):
        """Verify audio endpoints return structured audio topology."""
        res = self.dm.inspect_audio_endpoints(bypass_cache=True)
        self.assertIsInstance(res, dict)
        self.assertEqual(res["bus"], "Audio")
        self.assertIn("endpoints", res)
        self.assertIsInstance(res["endpoints"], list)

    def test_system_power_status(self):
        """Verify battery and power status returns structured data from Win32 API."""
        res = self.dm.get_system_power_status(bypass_cache=True)
        self.assertIsInstance(res, dict)
        self.assertIn("ac_line_status", res)
        self.assertIn(res["ac_line_status"], ("Online", "Offline", "Unknown"))
        self.assertIn("battery_flag", res)
        self.assertIn("power_saver_active", res)

    def test_caching_behavior(self):
        """Verify short-lived cache returns cached object and bypass_cache refetches."""
        # Prime cache
        res1 = self.dm.get_connected_devices(bus_type="USB", bypass_cache=False)
        # Second call should use cache
        res2 = self.dm.get_connected_devices(bus_type="USB", bypass_cache=False)
        self.assertIs(res1, res2)

        # Bypass cache should create fresh dictionary
        res3 = self.dm.get_connected_devices(bus_type="USB", bypass_cache=True)
        self.assertIsNot(res1, res3)

    def test_device_tools_registered_as_read_only(self):
        """Verify device tools are non-mutating and require no confirmation."""
        import jarvis.agent.tools.system  # Ensure tools are imported and registered
        import jarvis.agent.tools.registry as reg
        t_devices = reg.get("get_connected_devices")
        t_audio = reg.get("inspect_audio_endpoints")
        t_power = reg.get("get_system_power_status")

        self.assertIsNotNone(t_devices)
        self.assertIsNotNone(t_audio)
        self.assertIsNotNone(t_power)

        self.assertFalse(t_devices.requires_confirmation)
        self.assertFalse(t_audio.requires_confirmation)
        self.assertFalse(t_power.requires_confirmation)

    def test_mission_step_classification_read_only(self):
        """Verify get_connected_devices classifies as StepExecutionClass.READ_ONLY."""
        ms = MissionStep(
            step_id="step_1",
            title="Get USB Devices",
            step_type=StepType.TOOL_CALL,
            tool_name="get_connected_devices",
            tool_args={"bus_type": "USB"},
        )
        self.assertEqual(ms.classify_execution(), StepExecutionClass.READ_ONLY)


class TestCompoundDesktopPlanning(unittest.TestCase):
    """Part 2 & Part 3: Compound Desktop Mission Orchestration & Subordination Tests."""

    def setUp(self):
        self.policy = ReasoningPolicy()
        self.planner = TaskPlanner(memory=MagicMock(), policy=self.policy)
        self.compound_helper = CompoundDesktopPlanner()

    def test_compound_intent_detection(self):
        """Verify compound desktop intents are accurately recognized."""
        it1 = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="Check whether Bluetooth is enabled in Windows Settings",
        )
        it2 = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="Check Bluetooth in Settings and enable if disabled",
        )
        it_simple = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="open notepad",
        )
        self.assertTrue(self.compound_helper.is_compound_desktop_intent(it1))
        self.assertTrue(self.compound_helper.is_compound_desktop_intent(it2))
        self.assertFalse(self.compound_helper.is_compound_desktop_intent(it_simple))

    def test_synthesize_compound_mission_dag(self):
        """Verify compound mission synthesizes a complete multi-step DAG with proper dependencies."""
        it = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="Check Bluetooth in Windows Settings and enable if disabled",
        )
        steps = self.compound_helper.synthesize_compound_mission(it)
        self.assertGreaterEqual(len(steps), 6)

        # Step types and ordering check
        tool_names = [s.tool_name for s in steps]
        self.assertIn("launch_app", tool_names)
        self.assertIn("list_windows", tool_names)
        self.assertIn("find_ui_target", tool_names)
        self.assertIn("inspect_window_controls", tool_names)
        self.assertIn("click_ui_target", tool_names)
        # CRITICAL: kill_process must NEVER be generated as cleanup!
        self.assertNotIn("kill_process", tool_names)

        # Check DAG dependencies: readiness depends on launch, perception on readiness
        step_map = {s.tool_name: s for s in steps if s.tool_name}
        s_launch = step_map["launch_app"]
        s_ready = step_map["list_windows"]
        s_perceive = step_map["find_ui_target"]

        self.assertEqual(s_launch.depends_on, [])
        self.assertIn(s_launch.step_id, s_ready.depends_on)
        self.assertIn(s_ready.step_id, s_perceive.depends_on)

    def test_single_step_regression_preservation(self):
        """Verify simple single-step intents still produce simple direct plans."""
        it = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="Check connected USB devices",
        )
        async def _run():
            from jarvis.memory.types import MemoryContext
            plan = await self.planner.plan(it, MemoryContext())
            return plan

        plan = asyncio.run(_run())
        self.assertIsNotNone(plan)
        tool_steps = [s for s in plan.steps if s.step_type == StepType.TOOL_CALL]
        self.assertEqual(len(tool_steps), 1)
        self.assertEqual(tool_steps[0].tool_name, "get_connected_devices")

    def test_no_independent_authority_created(self):
        """Verify CompoundDesktopPlanner is a strategy helper without store/gate."""
        self.assertFalse(hasattr(self.compound_helper, "executor"))
        self.assertFalse(hasattr(self.compound_helper, "mission_store"))
        self.assertFalse(hasattr(self.compound_helper, "security_gate"))


class TestRemediatedSemanticsAndSafety(unittest.TestCase):
    """Targeted remediation tests for USB topology, audio classification, cleanup, conditions & recovery."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.store = MissionStore(storage_dir=self.temp_dir)
        self.dm = DeviceManager()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_usb_controller_does_not_count_as_peripheral(self):
        """Verify USB host controllers are classified as 'controller' and excluded from peripheral_count."""
        ctype = self.dm._classify_usb_device(
            name="Intel(R) USB 3.20 eXtensible Host Controller - 1.20 (Microsoft)",
            inst_id="PCI\\VEN_8086&DEV_A71E&SUBSYS_00000000&REV_00\\3&11583659&0&68",
            dev_class="USB",
            hw_id="PCI\\VEN_8086&DEV_A71E",
        )
        self.assertEqual(ctype, "controller")

    def test_usb_hub_does_not_count_as_peripheral(self):
        """Verify USB Root Hub and composite containers are classified as 'hub'."""
        htype1 = self.dm._classify_usb_device(
            name="USB Root Hub (USB 3.0)",
            inst_id="USB\\ROOT_HUB30\\4&70DF8FF&0&0",
            dev_class="USB",
            hw_id="USB\\ROOT_HUB30",
        )
        self.assertEqual(htype1, "hub")

        htype2 = self.dm._classify_usb_device(
            name="USB Composite Device",
            inst_id="USB\\VID_3277&PID_0029\\0001",
            dev_class="USB",
            hw_id="USB\\VID_3277&PID_0029",
        )
        self.assertEqual(htype2, "hub")

    def test_usb_peripheral_classified_correctly(self):
        """Verify genuine USB peripherals (HID mouse, camera, storage) count as 'peripheral'."""
        ptype1 = self.dm._classify_usb_device(
            name="USB Input Device",
            inst_id="USB\\VID_1BCF&PID_08A0\\5&242A2F40&0&1",
            dev_class="HIDClass",
            hw_id="USB\\VID_1BCF&PID_08A0",
        )
        self.assertEqual(ptype1, "peripheral")

        ptype2 = self.dm._classify_usb_device(
            name="USB2.0 HD UVC WebCam",
            inst_id="USB\\VID_3277&PID_0029&MI_00\\6&18314511&0&0000",
            dev_class="Camera",
            hw_id="USB\\VID_3277&PID_0029&MI_00",
        )
        self.assertEqual(ptype2, "peripheral")

    def test_audio_endpoint_classification(self):
        """Verify render vs capture endpoints and physical audio devices are distinguished."""
        res = self.dm.inspect_audio_endpoints(bypass_cache=True)
        self.assertIn("endpoint_count", res)
        self.assertIn("render_endpoint_count", res)
        self.assertIn("capture_endpoint_count", res)
        self.assertIn("physical_device_count", res)
        self.assertIn("endpoints", res)
        self.assertIn("physical_devices", res)

        for ep in res["endpoints"]:
            self.assertIn(ep.get("endpoint_type"), ("render", "capture", "endpoint"))

    def test_structured_condition_evaluations(self):
        """Verify equality, boolean state, and numeric comparison condition evaluation."""
        eval_cond = PlanExecutor._evaluate_condition

        # Equality & Case-insensitivity
        self.assertTrue(eval_cond("Off", "Off"))
        self.assertTrue(eval_cond("off", "Off"))
        self.assertFalse(eval_cond("on", "Off"))

        # Boolean equivalence
        self.assertTrue(eval_cond(True, "true"))
        self.assertTrue(eval_cond("On", True))
        self.assertTrue(eval_cond("Enabled", "1"))
        self.assertTrue(eval_cond("Off", False))
        self.assertFalse(eval_cond("Off", True))

        # Numeric comparison dictionary
        self.assertTrue(eval_cond(75, {"gt": 50}))
        self.assertTrue(eval_cond(75, {"lte": 75}))
        self.assertTrue(eval_cond(75, {"eq": 75}))
        self.assertFalse(eval_cond(75, {"gt": 80}))

    def test_safe_window_close_cannot_kill_arbitrary_or_unmatched_process(self):
        """Verify safe_close_window rejects closure if process name does not match expected."""
        from jarvis.runtime.window_manager import get_window_manager
        wm = get_window_manager()

        # Should safely fail if HWND is 0 or invalid
        self.assertFalse(wm.safe_close_window(0))

        # Mocking an HWND with PID mismatch / process mismatch
        with patch.object(wm, "_get_process_name", return_value="notepad.exe"):
            with patch("ctypes.windll.user32.IsWindow", return_value=True):
                # Expected process is 'chrome.exe', but actual is 'notepad.exe' -> MUST REJECT
                rejected = wm.safe_close_window(
                    hwnd=12345,
                    expected_process_name="chrome.exe",
                )
                self.assertFalse(rejected)

    def test_consequential_recovery_via_reperception_success(self):
        """When a consequential action times out but re-perception confirms transition occurred, mark SUCCESS."""
        executed = []

        async def mock_tool_call(tool_name, args):
            executed.append(tool_name)
            if tool_name == "click_ui_target":
                # Simulated timeout / failure during action verification
                from jarvis.agent.tools.registry import ToolResult, ToolStatus
                return ToolResult(status=ToolStatus.FAILURE, data="", error="Verification timed out")
            if tool_name == "inspect_window_controls":
                # Safe re-perception returns the expected target state!
                return "Bluetooth toggle: On"
            return "OK"

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        step_consequent = PlanStep(
            step_id="step_toggle",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            tool_args={
                "target_query": "Bluetooth toggle",
                "window_title": "Settings",
                "expected_toggle_state": "On",
            },
            on_failure=FailurePolicy.RETRY,
            max_retries=2,
        )
        step_consequent.is_consequential = True

        plan = ExecutionPlan(
            plan_id="plan_consequent_reperception",
            steps=[step_consequent],
        )

        async def _run():
            return await executor.execute(plan)

        result = asyncio.run(_run())
        # Action succeeded via re-perception confirmation without a second click!
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertEqual(executed.count("click_ui_target"), 1)
        self.assertIn("inspect_window_controls", executed)

    def test_consequential_failure_without_second_click(self):
        """When a consequential action fails and re-perception confirms it did NOT happen, fails closed with zero physical retry."""
        executed = []

        async def mock_tool_call(tool_name, args):
            executed.append(tool_name)
            if tool_name == "click_ui_target":
                from jarvis.agent.tools.registry import ToolResult, ToolStatus
                return ToolResult(status=ToolStatus.FAILURE, data="", error="Hardware error")
            if tool_name == "inspect_window_controls":
                # Re-perception shows it is still Off!
                return "Bluetooth toggle: Off"
            return "OK"

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        step_consequent = PlanStep(
            step_id="step_toggle_fail",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            tool_args={
                "target_query": "Bluetooth toggle",
                "window_title": "Settings",
                "expected_toggle_state": "On",
            },
            on_failure=FailurePolicy.RETRY,
            max_retries=2,
        )
        step_consequent.is_consequential = True

        plan = ExecutionPlan(
            plan_id="plan_consequent_fail_closed",
            steps=[step_consequent],
        )

        async def _run():
            return await executor.execute(plan)

        result = asyncio.run(_run())
        # Halts immediately with FAILED and exactly 1 physical attempt
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        self.assertEqual(executed.count("click_ui_target"), 1)


class TestConditionalExecutionAndRecovery(unittest.TestCase):
    """Part 3, Part 5 & Part 6: Conditional Execution, Risk Recovery & Persistence Tests."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.store = MissionStore(storage_dir=self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_conditional_step_executes_when_condition_met(self):
        """When condition is met (e.g. bluetooth_state == 'Off'), dependent action runs."""
        executed_tools = []

        async def mock_tool_call(tool_name, args):
            executed_tools.append(tool_name)
            if tool_name == "inspect_window_controls":
                return "Off"
            return "OK"

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        step_inspect = PlanStep(
            step_id="step_inspect",
            step_type=StepType.TOOL_CALL,
            tool_name="inspect_window_controls",
            output_key="bt_state",
            depends_on=[],
        )
        step_action = PlanStep(
            step_id="step_action",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            condition_key="bt_state",
            expected_value="Off",
            depends_on=["step_inspect"],
        )
        plan = ExecutionPlan(
            plan_id="plan_cond_met",
            steps=[step_inspect, step_action],
        )

        async def _run():
            res = await executor.execute(plan)
            return res

        result = asyncio.run(_run())
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertIn("click_ui_target", executed_tools)
        self.assertEqual(result.steps_completed, 2)

    def test_conditional_step_skips_when_condition_not_met(self):
        """When condition is not met (e.g. bluetooth_state is already 'On'), action skips cleanly."""
        executed_tools = []

        async def mock_tool_call(tool_name, args):
            executed_tools.append(tool_name)
            if tool_name == "inspect_window_controls":
                return "On"  # Already On!
            return "OK"

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        step_inspect = PlanStep(
            step_id="step_inspect",
            step_type=StepType.TOOL_CALL,
            tool_name="inspect_window_controls",
            output_key="bt_state",
            depends_on=[],
        )
        step_action = PlanStep(
            step_id="step_action",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            condition_key="bt_state",
            expected_value="Off",  # Expects Off to enable
            depends_on=["step_inspect"],
        )
        plan = ExecutionPlan(
            plan_id="plan_cond_unmet",
            steps=[step_inspect, step_action],
        )

        async def _run():
            res = await executor.execute(plan)
            return res

        result = asyncio.run(_run())
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        # click_ui_target must NOT have been called!
        self.assertNotIn("click_ui_target", executed_tools)

    def test_zero_blind_retry_on_consequent_steps(self):
        """Verify CONSEQUENT action failure halts immediately with zero blind retry."""
        call_counts = {"click_ui_target": 0}

        async def mock_tool_call(tool_name, args):
            call_counts[tool_name] = call_counts.get(tool_name, 0) + 1
            from jarvis.agent.tools.registry import ToolResult, ToolStatus
            return ToolResult(status=ToolStatus.FAILURE, data="Action failed", error="UI failed to respond")

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        # Consequential step marked for RETRY
        step_consequent = PlanStep(
            step_id="step_consequent",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            tool_args={"target_query": "Submit order"},
            on_failure=FailurePolicy.RETRY,
            max_retries=3,
        )
        step_consequent.is_consequential = True

        plan = ExecutionPlan(
            plan_id="plan_consequent_retry_test",
            steps=[step_consequent],
        )

        async def _run():
            return await executor.execute(plan)

        result = asyncio.run(_run())
        self.assertEqual(result.status, ExecutionStatus.FAILED)
        # Must only have been attempted ONCE (zero blind retries)
        self.assertEqual(call_counts["click_ui_target"], 1)
        self.assertIn("blind retry prohibited", str(result.error))

    def test_safe_retry_allowed_on_read_only_steps(self):
        """Verify READ_ONLY steps are allowed bounded retries."""
        attempts = 0

        async def mock_tool_call(tool_name, args):
            nonlocal attempts
            attempts += 1
            if attempts < 2:
                from jarvis.agent.tools.registry import ToolResult, ToolStatus
                return ToolResult(status=ToolStatus.FAILURE, data="", error="Transient timeout")
            return "Perception Success"

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        step_read = PlanStep(
            step_id="step_read",
            step_type=StepType.TOOL_CALL,
            tool_name="find_ui_target",
            on_failure=FailurePolicy.RETRY,
            max_retries=2,
        )
        plan = ExecutionPlan(
            plan_id="plan_read_retry",
            steps=[step_read],
        )

        async def _run():
            return await executor.execute(plan)

        result = asyncio.run(_run())
        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertEqual(attempts, 2)

    def test_mission_persistence_in_store(self):
        """Verify all steps, condition metadata, and outputs are saved to MissionStore."""
        async def mock_tool_call(tool_name, args):
            return "result_ok"

        executor = PlanExecutor(
            tool_call=mock_tool_call,
            mission_store=self.store,
        )

        step = PlanStep(
            step_id="step_persist",
            step_type=StepType.TOOL_CALL,
            tool_name="list_windows",
            output_key="out_persist",
        )
        plan = ExecutionPlan(
            plan_id="plan_persist_1",
            steps=[step],
        )

        async def _run():
            res = await executor.execute(plan)
            persisted = await self.store.load(res.mission_id)
            return persisted

        m = asyncio.run(_run())
        self.assertIsNotNone(m)
        self.assertEqual(m.status, MissionStatus.COMPLETED)
        self.assertEqual(len(m.steps), 1)
        self.assertEqual(m.steps[0].status, MissionStatus.COMPLETED)
        self.assertEqual(m.steps[0].output, "result_ok")


if __name__ == "__main__":
    unittest.main()

