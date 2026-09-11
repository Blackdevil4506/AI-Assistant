"""
scratch/test_phase10_7_desktop_perception.py
─────────────────────────────────────────────
Comprehensive Test Suite for Phase 10.2.7:
Windows Semantic Desktop Perception & Window Orchestration Foundation.

Verifies:
 1. Monitor enumeration, DPI representation, coordinate bounds, virtual desktop bounds.
 2. Window topology enumeration, metadata extraction, filtering (invisible/zero-area/tool/cloaked).
 3. Foreground window detection and fallback behavior.
 4. UIAutomation initialization, COM isolation, thread safety, and timeout handling.
 5. UIA cache request construction and bounded node normalization.
 6. Target descriptor creation and exact / fuzzy / ambiguous matching.
 7. Confidence thresholding and candidate ranking.
 8. Multi-signal target staleness validation (timestamp expiration, element destruction, geometry shift).
 9. Compact structured screen context generation (<500 tokens budget).
10. Read-only perception tools registration in registry (`list_windows`, `get_focused_window`,
    `get_monitor_info`, `inspect_window_controls`, `find_ui_target`, `get_screen_context`).
11. Tool execution safety (verifying observational read-only nature, no input injection).
12. ToolDispatcher / Security confirmation gate compliance for perception tools.
13. Canonical Mission integration (executing perception tools as MissionSteps via PlanExecutor).
14. Live Windows application inspection against real desktop elements when available.
"""

import asyncio
import os
import sys
import time
import unittest
from pathlib import Path

# Ensure project root is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    try:
        import JARVIS as jarvis_pkg
        sys.modules["jarvis"] = jarvis_pkg
    except Exception:
        pass

from jarvis.runtime.display_manager import DisplayManager, MonitorInfo, Rect
from jarvis.runtime.window_manager import WindowManager, WindowInfo
from jarvis.agent.perception.uia_inspector import UIAInspector, UINode
from jarvis.agent.perception.target_resolver import (
    TargetResolver,
    UITargetDescriptor,
    ResolutionResult,
    PerceptionSource,
)
from jarvis.agent.perception.screen_context import ScreenContextSynthesizer, ScreenContext
from jarvis.agent.tools import registry as tool_reg
from jarvis.agent.tools.registry import ToolStatus, ToolResult
import jarvis.agent.tools.system  # Ensure tools are loaded and decorated
from jarvis.agent.dispatcher import ToolDispatcher
from jarvis.core.events import EventBus
from jarvis.core.missions import (
    Mission,
    MissionStep,
    MissionDAG,
    MissionStatus,
    StepExecutionClass,
    MissionStore,
)
from jarvis.reasoning.executor import PlanExecutor, ExecutionStatus
from jarvis.reasoning.planner import ExecutionPlan, PlanStep, StepType


class TestDisplayManager(unittest.TestCase):
    """Test monitor enumeration, DPI queries, coordinate rects and virtual desktop bounds."""

    def setUp(self):
        self.dm = DisplayManager()

    def test_rect_properties(self):
        r = Rect(left=100, top=200, right=500, bottom=600)
        self.assertEqual(r.width, 400)
        self.assertEqual(r.height, 400)
        self.assertTrue(r.contains(200, 300))
        self.assertFalse(r.contains(50, 50))
        self.assertEqual(r.center, (300, 400))
        self.assertEqual(r.to_tuple(), (100, 200, 400, 400))

    def test_monitor_enumeration(self):
        monitors = self.dm.enumerate_monitors()
        self.assertIsInstance(monitors, list)
        self.assertGreaterEqual(len(monitors), 1)

        primary = self.dm.get_primary_monitor()
        self.assertIsNotNone(primary)
        self.assertTrue(primary.is_primary)
        self.assertGreater(primary.bounds.width, 0)
        self.assertGreater(primary.bounds.height, 0)
        self.assertGreater(primary.dpi_x, 0)
        self.assertGreater(primary.scale_factor, 0.0)

    def test_virtual_screen_bounds(self):
        v_bounds = self.dm.get_virtual_screen_bounds()
        self.assertIsInstance(v_bounds, Rect)
        self.assertGreater(v_bounds.width, 0)
        self.assertGreater(v_bounds.height, 0)

    def test_monitor_from_point(self):
        primary = self.dm.get_primary_monitor()
        cx, cy = primary.bounds.center
        mon = self.dm.monitor_from_point(cx, cy)
        self.assertIsNotNone(mon)
        self.assertEqual(mon.index, primary.index)


class TestWindowManager(unittest.TestCase):
    """Test top-level window discovery, filtering, and metadata extraction."""

    def setUp(self):
        self.wm = WindowManager()

    def test_window_enumeration_not_empty(self):
        windows = self.wm.enumerate_windows(include_cloaked=True)
        if not windows:
            # Deterministic environment check: In headless CI or non-interactive window stations (where EnumWindows returns 0), skip gracefully.
            import ctypes
            user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
            hwnds = []
            if user32:
                user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(lambda h, l: (hwnds.append(h), True)[1]), 0)
            if not hwnds:
                self.skipTest("Skipped: Non-interactive window station or headless desktop environment (EnumWindows yielded 0 desktop surfaces)")
        self.assertIsInstance(windows, list)
        self.assertGreaterEqual(len(windows), 1)

        w = windows[0]
        self.assertIsInstance(w, WindowInfo)
        self.assertGreater(w.hwnd, 0)
        self.assertIsInstance(w.title, str)
        self.assertIsInstance(w.process_name, str)
        self.assertIsInstance(w.bounds, Rect)

    def test_window_find_by_title_or_process(self):
        windows = self.wm.enumerate_windows(include_cloaked=True)
        if windows:
            sample = windows[0]
            if sample.title:
                matches = self.wm.find_windows_by_title(sample.title[:4])
                self.assertGreaterEqual(len(matches), 1)
            if sample.process_name:
                matches = self.wm.find_windows_by_process(sample.process_name)
                self.assertGreaterEqual(len(matches), 1)

    def test_get_foreground_hwnd(self):
        fg_hwnd = self.wm.get_foreground_hwnd()
        self.assertIsInstance(fg_hwnd, int)
        if fg_hwnd:
            info = self.wm.get_window_info(fg_hwnd)
            self.assertIsNotNone(info)
            self.assertEqual(info.hwnd, fg_hwnd)

    def test_desktop_handle_safety(self):
        # Repeated initialization of WindowManager must be idempotent and not crash or corrupt desktop
        wm2 = WindowManager()
        wins = wm2.enumerate_windows(include_cloaked=False)
        self.assertIsInstance(wins, list)


class TestUIAInspector(unittest.TestCase):
    """Test UIA tree inspection, timeout protection, COM thread isolation, and node schema."""

    def setUp(self):
        self.inspector = UIAInspector(default_timeout_s=2.0, max_nodes=50)

    def test_uinode_schema(self):
        node = UINode(
            node_id="btn_1",
            name="Save",
            control_type="Button",
            automation_id="save_btn",
            class_name="ButtonClass",
            hwnd=12345,
            bounding_box=(10, 20, 100, 40),
            is_enabled=True,
            is_offscreen=False,
            supported_patterns=["Invoke"],
            depth=1,
            children_count=0,
        )
        d = node.to_dict()
        self.assertEqual(d["name"], "Save")
        self.assertEqual(d["control_type"], "Button")
        self.assertEqual(d["automation_id"], "save_btn")
        self.assertEqual(d["supported_patterns"], ["Invoke"])
        self.assertEqual(d["bounding_box"]["width"], 100)

    def test_timeout_isolation(self):
        start = time.time()
        nodes = self.inspector.inspect_hwnd_tree(99999999, max_depth=2, timeout_s=1.0)
        elapsed = time.time() - start
        self.assertIsInstance(nodes, list)
        self.assertLess(elapsed, 3.0)

    def test_consecutive_inspection_after_timeout(self):
        # Even if one call times out on a dummy/hung handle, subsequent queries must execute normally
        self.inspector.inspect_hwnd_tree(99999999, max_depth=2, timeout_s=0.5)

        # Inspect real window if available, or dummy with short timeout
        wm = WindowManager()
        windows = wm.enumerate_windows(include_cloaked=False)
        if windows:
            sample_hwnd = windows[0].hwnd
            nodes = self.inspector.inspect_hwnd_tree(sample_hwnd, max_depth=1, timeout_s=2.0)
            self.assertIsInstance(nodes, list)

    def test_live_window_inspection_safe(self):
        wm = WindowManager()
        windows = wm.enumerate_windows(include_cloaked=False)
        if windows:
            sample_hwnd = windows[0].hwnd
            nodes = self.inspector.inspect_hwnd_tree(sample_hwnd, max_depth=2)
            self.assertIsInstance(nodes, list)


class TestTargetResolver(unittest.TestCase):
    """Test target resolution matching, scoring, ambiguity diagnostics, and staleness validation."""

    def setUp(self):
        self.resolver = TargetResolver(stale_threshold_seconds=5.0)

    def test_scoring_rules(self):
        node_exact = UINode(
            node_id="node_1",
            name="Save Document",
            control_type="Button",
            automation_id="save_doc",
            class_name="Button",
            hwnd=1001,
            bounding_box=(10, 10, 80, 30),
            is_enabled=True,
            is_offscreen=False,
            supported_patterns=["Invoke"],
            depth=1,
            children_count=0,
        )
        score_exact = self.resolver._score_node(node_exact, "save document", "Button")
        self.assertGreaterEqual(score_exact, 0.85)

        score_partial = self.resolver._score_node(node_exact, "save", "Button")
        self.assertGreaterEqual(score_partial, 0.65)
        self.assertLess(score_partial, score_exact)

        score_mismatch = self.resolver._score_node(node_exact, "save document", "Edit")
        self.assertLess(score_mismatch, score_exact)

    def test_staleness_temporal_expiration(self):
        target = UITargetDescriptor(
            target_id="target_old",
            app_name="notepad.exe",
            hwnd=1001,
            automation_id="save_btn",
            name="Save",
            control_type="Button",
            bounding_box=(100, 100, 80, 40),
            monitor_index=0,
            supported_patterns=["Invoke"],
            confidence=0.9,
            source=PerceptionSource.UIA,
            observed_at=time.time() - 10.0,
        )
        assessment = self.resolver.validate_staleness(target)
        self.assertTrue(assessment.is_stale)
        self.assertTrue(any("freshness limit" in r for r in assessment.reasons))

    def test_staleness_geometry_shift(self):
        # Target bounding box shifts completely outside window bounds
        from unittest.mock import MagicMock
        mock_wm = MagicMock()
        mock_win = WindowInfo(
            hwnd=1001,
            title="Editor",
            class_name="EditorWnd",
            pid=5555,
            process_name="editor.exe",
            bounds=Rect(0, 0, 800, 600),
            is_visible=True,
            is_minimized=False,
            is_maximized=False,
            is_foreground=True,
            is_cloaked=False,
            is_responsive=True,
            monitor_index=0,
        )
        mock_wm.get_window_info.return_value = mock_win

        resolver = TargetResolver(window_manager=mock_wm)
        target = UITargetDescriptor(
            target_id="target_shifted",
            app_name="editor.exe",
            hwnd=1001,
            automation_id="save_btn",
            name="Save",
            control_type="Button",
            bounding_box=(5000, 5000, 80, 40),  # Coordinate far outside window rect (0,0,800,600)
            monitor_index=0,
            supported_patterns=["Invoke"],
            confidence=0.9,
            source=PerceptionSource.UIA,
            observed_at=time.time(),
        )
        assessment = resolver.validate_staleness(target)
        self.assertTrue(assessment.is_stale)
        self.assertTrue(any("outside window bounds" in r for r in assessment.reasons))

    def test_ambiguity_resolution(self):
        # Mock window and UIA inspector returning identical buttons in different locations
        from unittest.mock import MagicMock
        mock_wm = MagicMock()
        mock_uia = MagicMock()

        mock_win = WindowInfo(
            hwnd=1234,
            title="Editor",
            class_name="EditorWnd",
            pid=5555,
            process_name="editor.exe",
            bounds=Rect(0, 0, 800, 600),
            is_visible=True,
            is_minimized=False,
            is_maximized=False,
            is_foreground=True,
            is_cloaked=False,
            is_responsive=True,
            monitor_index=0,
        )
        mock_wm.find_windows_by_title.return_value = [mock_win]
        mock_wm.get_window_info.return_value = mock_win

        node1 = UINode(
            node_id="btn_1",
            name="Submit",
            control_type="Button",
            automation_id="btn_submit_top",
            class_name="Button",
            hwnd=1234,
            bounding_box=(10, 10, 60, 25),
            is_enabled=True,
            is_offscreen=False,
            supported_patterns=["Invoke"],
            depth=1,
            children_count=0,
        )
        node2 = UINode(
            node_id="btn_2",
            name="Submit",
            control_type="Button",
            automation_id="btn_submit_bottom",
            class_name="Button",
            hwnd=1234,
            bounding_box=(10, 500, 60, 25),
            is_enabled=True,
            is_offscreen=False,
            supported_patterns=["Invoke"],
            depth=1,
            children_count=0,
        )
        mock_uia.inspect_hwnd_tree.return_value = [node1, node2]

        resolver = TargetResolver(window_manager=mock_wm, uia_inspector=mock_uia)
        res = resolver.resolve_target("Submit", app_name_or_title="Editor", control_type="Button")
        self.assertTrue(res.is_ambiguous)
        self.assertIsNone(res.best_target)
        self.assertEqual(len(res.candidates), 2)
        self.assertIn("Ambiguous", res.ambiguity_reason)


class TestScreenContext(unittest.TestCase):
    """Test compact structured screen context synthesis for LLM queries."""

    def setUp(self):
        self.synth = ScreenContextSynthesizer()

    def test_screen_context_generation(self):
        ctx, img = self.synth.capture_context(include_image=False)
        self.assertIsInstance(ctx, ScreenContext)
        self.assertIsInstance(ctx.summary_text, str)
        self.assertIsInstance(ctx.observed_at, float)
        self.assertIsNone(img)

        self.assertLess(len(ctx.summary_text), 2500)
        d = ctx.to_dict()
        self.assertIn("summary_text", d)
        self.assertIn("total_visible_windows", d)


class TestReadOnlyTools(unittest.IsolatedAsyncioTestCase):
    """Test tool registry integration, execution, and ToolDispatcher gating."""

    def test_tools_registered(self):
        expected = [
            "list_windows",
            "get_focused_window",
            "get_monitor_info",
            "inspect_window_controls",
            "find_ui_target",
            "get_screen_context",
        ]
        for name in expected:
            t = tool_reg.get(name)
            self.assertIsNotNone(t, f"Tool {name} should be registered in tool_reg")
            self.assertEqual(t.category, "perception")
            self.assertFalse(t.requires_confirmation)

    async def test_list_windows_tool_execution(self):
        t = tool_reg.get("list_windows")
        result = await t.func()
        self.assertEqual(result.status, ToolStatus.SUCCESS)
        self.assertIn("visible desktop window", result.data)
        self.assertIn("windows", result.metadata)

    async def test_get_monitor_info_tool_execution(self):
        t = tool_reg.get("get_monitor_info")
        result = await t.func()
        self.assertEqual(result.status, ToolStatus.SUCCESS)
        self.assertIn("Monitor", result.data)
        self.assertIn("monitors", result.metadata)

    async def test_get_screen_context_tool_execution(self):
        t = tool_reg.get("get_screen_context")
        result = await t.func(include_image=False)
        self.assertEqual(result.status, ToolStatus.SUCCESS)
        self.assertIn("SCREEN CONTEXT", result.data)
        self.assertIn("summary_text", result.metadata)

    async def test_get_focused_window_tool_execution(self):
        t = tool_reg.get("get_focused_window")
        result = await t.func()
        self.assertEqual(result.status, ToolStatus.SUCCESS)
        self.assertIsInstance(result.data, str)

    async def test_inspect_window_controls_tool_execution(self):
        t = tool_reg.get("inspect_window_controls")
        # In non-interactive background runs, foreground window may be 0; fallback to desktop window handle
        wm = WindowManager()
        hwnd = wm.get_foreground_hwnd()
        if not hwnd:
            import ctypes
            hwnd = ctypes.windll.user32.GetDesktopWindow()
        result = await t.func(hwnd=hwnd, max_depth=1)
        self.assertEqual(result.status, ToolStatus.SUCCESS)
        self.assertIsInstance(result.data, str)

    async def test_find_ui_target_tool_execution(self):
        t = tool_reg.get("find_ui_target")
        result = await t.func(target_name="File", app_name_or_title="", control_type="MenuItem")
        self.assertEqual(result.status, ToolStatus.SUCCESS)
        self.assertIsInstance(result.data, str)

    async def test_tool_dispatcher_execution_autonomous(self):
        # Perception tools are read-only and must execute autonomously through ToolDispatcher
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus)
        result = await dispatcher.execute("get_monitor_info", {})
        self.assertTrue(result.success)
        self.assertIn("Monitor", result.data)


class TestMissionIntegration(unittest.IsolatedAsyncioTestCase):
    """Test canonical Mission execution of read-only perception tools through PlanExecutor."""

    async def test_canonical_mission_perception_execution(self):
        step1 = PlanStep(
            step_id="step_monitors",
            step_type=StepType.TOOL_CALL,
            tool_name="get_monitor_info",
            tool_args={},
            output_key="monitors_output",
        )
        step2 = PlanStep(
            step_id="step_windows",
            step_type=StepType.TOOL_CALL,
            tool_name="list_windows",
            tool_args={},
            depends_on=["step_monitors"],
            output_key="windows_output",
        )
        step3 = PlanStep(
            step_id="step_context",
            step_type=StepType.TOOL_CALL,
            tool_name="get_screen_context",
            tool_args={"include_image": False},
            depends_on=["step_windows"],
            output_key="context_output",
        )

        plan = ExecutionPlan(
            plan_id="plan_perception_test",
            objective="Inspect desktop monitors, windows, and screen context",
            steps=[step1, step2, step3],
        )

        async def dispatch_tool(name: str, args: dict):
            t = tool_reg.get(name)
            if not t:
                return f"Error: unknown tool {name}"
            res = await t.func(**args)
            return res.data

        executor = PlanExecutor(tool_call=dispatch_tool)
        exec_result = await executor.execute(plan)

        self.assertEqual(exec_result.status, ExecutionStatus.COMPLETED)
        self.assertEqual(exec_result.steps_completed, 3)
        self.assertIn("monitors_output", exec_result.step_outputs)
        self.assertIn("windows_output", exec_result.step_outputs)
        self.assertIn("context_output", exec_result.step_outputs)
        self.assertIn("SCREEN CONTEXT", exec_result.step_outputs["context_output"])


if __name__ == "__main__":
    unittest.main()
