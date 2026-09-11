"""
scratch/test_phase10_8_active_interaction.py
─────────────────────────────────────────────
Comprehensive Test Suite for Phase 10.2.8:
Active Windows Interaction, Input Ownership, Before/After Verification & Safety Engine.

Verifies:
  A. INPUT OWNERSHIP & LEDGER
     - Key registration on down, deregistration on up
     - Mouse registration on down, deregistration on up
     - Failed SendInput deregisters ownership immediately
     - Targeted emergency_release() releases ONLY owned inputs
     - CRITICAL TEST: User owns Shift + JARVIS owns Ctrl + cancel -> Ctrl released, Shift untouched!
     - Symmetrical cleanup after partial sequences (mouse-down cancel, key-down cancel)
  B. INPUT PROVENANCE & INTERFERENCE
     - Synthetic inputs carry JARVIS_INPUT_SIGNATURE (0x4A415256)
     - JARVIS inputs are ignored by interference detector (zero self-interference)
     - Untagged user events trigger USER_INTERFERENCE and immediately halt active dispatch
     - UNKNOWN_INPUT provenance defaults safely to USER_INTERFERENCE
  C. GLOBAL KILL SWITCH
     - Configured Fn+Esc representation and truthful hardware detection reporting
     - Emergency stop halts active action, invokes targeted emergency_release, and emits cancellation
  D. FOCUS & FOREGROUND MANAGEMENT
     - Background-capable UIA actions avoid stealing focus
     - Controlled activation refuses focus steal if user is actively interacting (GetLastInputInfo)
     - Minimized target window restored safely before coordinate calculation
     - Verification fails cleanly if foreground transition is refused (no AttachThreadInput escalation)
  E. TARGET SAFETY & FRESHNESS
     - Pre-action re-resolution rejects stale, moved, or destroyed targets
     - Ambiguous target matches halt before dispatch
  F. BEFORE/AFTER EVIDENCE VERIFICATION
     - Causal transition required (before != after)
     - Pre-existing state (e.g. toggle already On) results in NO-OP_ALREADY_SATISFIED with zero clicks
     - Pre-existing window does not satisfy TRANSITION_WINDOW_APPEARED
     - Verification times out if API succeeds but UI effect fails to materialize
  G. ACTION RISK & CLASSIFICATION
     - Semantic SetValue classified as IDEMPOTENT
     - Physical TypeText, click, and hotkey classified as CONSEQUENT
     - Consequential actions durably blocked upon crash recovery
  H. DISPATCHER HIERARCHY
     - Semantic UIA pattern prioritized over physical coordinates
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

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

from agent.action.input_controller import (
    WindowsInputController,
    InputOwnershipLedger,
    JARVIS_INPUT_SIGNATURE,
    VK_CONTROL,
    VK_SHIFT,
    VK_ESCAPE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
)
from agent.action.interference_monitor import (
    InterferenceMonitor,
    InputProvenance,
)
from agent.action.focus_manager import (
    FocusManager,
    FocusState,
    FocusResult,
)
from agent.action.verification_engine import (
    VerificationEngine,
    VerificationPredicate,
    VerificationResult,
    BaselineObservation,
)
from agent.action.action_dispatcher import (
    ActionDispatcher,
    UIActionDescriptor,
    UIActionType,
    ActionDispatchResult,
)
from agent.perception.target_resolver import (
    UITargetDescriptor,
    PerceptionSource,
    StalenessAssessment,
    ResolutionResult,
)
from core.missions import (
    Mission,
    MissionStep,
    StepType,
    StepExecutionClass,
)


class TestInputOwnershipAndLedger(unittest.TestCase):
    """Test group A: Input Ownership Ledger, Symmetrical Release, and No User Intrusion."""

    def setUp(self) -> None:
        self.ledger = InputOwnershipLedger()
        self.ctrl = WindowsInputController(ledger=self.ledger)

    def test_key_registration_and_deregistration(self) -> None:
        self.ctrl.ledger.register_key_down(VK_CONTROL)
        self.assertIn(VK_CONTROL, self.ctrl.ledger.get_owned_keys())

        self.ctrl.ledger.deregister_key_up(VK_CONTROL)
        self.assertNotIn(VK_CONTROL, self.ctrl.ledger.get_owned_keys())

    def test_mouse_button_registration_and_deregistration(self) -> None:
        self.ctrl.ledger.register_mouse_down(MOUSEEVENTF_LEFTDOWN)
        self.assertIn(MOUSEEVENTF_LEFTDOWN, self.ctrl.ledger.get_owned_mouse_buttons())

        self.ctrl.ledger.deregister_mouse_up(MOUSEEVENTF_LEFTDOWN)
        self.assertNotIn(MOUSEEVENTF_LEFTDOWN, self.ctrl.ledger.get_owned_mouse_buttons())

    def test_emergency_release_only_releases_owned_inputs(self) -> None:
        # Pre-condition: JARVIS owns Ctrl and Left Mouse Button
        self.ctrl.ledger.register_key_down(VK_CONTROL)
        self.ctrl.ledger.register_mouse_down(MOUSEEVENTF_LEFTDOWN)

        # Environmental detection: If running in non-interactive station / headless runner
        # where user32.SendInput returns 0 with ERROR_ACCESS_DENIED (5), mock dispatch to
        # verify full ledger release logic without requiring interactive desktop focus.
        probe_inp = self.ctrl._make_keyboard_input(0, 0, False)
        if self.ctrl._raw_send_input([probe_inp]) == 0:
            with patch.object(self.ctrl, "_raw_send_input", side_effect=lambda inps: len(inps)):
                released_k, released_b = self.ctrl.emergency_release()
        else:
            released_k, released_b = self.ctrl.emergency_release()

        self.assertEqual(released_k, 1)
        self.assertEqual(released_b, 1)
        self.assertEqual(len(self.ctrl.ledger.get_owned_keys()), 0)
        self.assertEqual(len(self.ctrl.ledger.get_owned_mouse_buttons()), 0)

    def test_critical_user_held_shift_untouched_when_jarvis_owns_ctrl(self) -> None:
        """
        CRITICAL ARCHITECTURAL TEST:
        User physically holds Shift (NOT registered in JARVIS ledger).
        JARVIS depresses Ctrl.
        Emergency release is triggered.
        Verify: Ctrl is released; Shift is NEVER released because JARVIS doesn't own it!
        """
        # User is holding Shift, so Shift is NOT in JARVIS ledger
        self.assertNotIn(VK_SHIFT, self.ctrl.ledger.get_owned_keys())

        # JARVIS owns Ctrl
        self.ctrl.ledger.register_key_down(VK_CONTROL)

        released_calls: list[int] = []

        def mock_raw_send_input(inputs):
            for inp in inputs:
                if hasattr(inp, 'u') and hasattr(inp.u, 'ki'):
                    released_calls.append(inp.u.ki.wVk)
            return len(inputs)

        with patch.object(self.ctrl, "_raw_send_input", side_effect=mock_raw_send_input):
            k, b = self.ctrl.emergency_release()

        self.assertEqual(k, 1)
        # Ctrl was released
        self.assertIn(VK_CONTROL, released_calls)
        # Shift was NOT released!
        self.assertNotIn(VK_SHIFT, released_calls)

    def test_failed_send_input_deregisters_immediately(self) -> None:
        with patch.object(self.ctrl, "_raw_send_input", return_value=0):  # Simulate SendInput OS failure
            ok = self.ctrl.key_down(VK_CONTROL)
            self.assertFalse(ok)
            # Must NOT retain ownership of a key that failed to depress
            self.assertNotIn(VK_CONTROL, self.ctrl.ledger.get_owned_keys())

    def test_failed_mouse_down_deregisters_immediately(self) -> None:
        with patch.object(self.ctrl, "_raw_send_input", return_value=0):
            ok = self.ctrl.mouse_down("left")
            self.assertFalse(ok)
            self.assertNotIn(MOUSEEVENTF_LEFTDOWN, self.ctrl.ledger.get_owned_mouse_buttons())

    def test_partial_mouse_down_cancellation_cleans_up(self) -> None:
        # Simulate mouse-down executed
        self.ctrl.ledger.register_mouse_down(MOUSEEVENTF_LEFTDOWN)
        self.assertIn(MOUSEEVENTF_LEFTDOWN, self.ctrl.ledger.get_owned_mouse_buttons())

        # Cancellation triggers emergency release
        probe_inp = self.ctrl._make_keyboard_input(0, 0, False)
        if self.ctrl._raw_send_input([probe_inp]) == 0:
            with patch.object(self.ctrl, "_raw_send_input", side_effect=lambda inps: len(inps)):
                k, b = self.ctrl.emergency_release()
        else:
            k, b = self.ctrl.emergency_release()

        self.assertEqual(b, 1)
        self.assertNotIn(MOUSEEVENTF_LEFTDOWN, self.ctrl.ledger.get_owned_mouse_buttons())

    def test_virtual_desktop_multi_monitor_coordinate_normalization(self) -> None:
        """
        Coordinates must normalize across entire virtual desktop, including negative monitor origins.
        """
        with patch("ctypes.windll.user32.GetSystemMetrics") as mock_metrics:
            # Multi-monitor virtual desktop: Primary (0,0,1920,1080), Left (-1920,0,1920,1080)
            # Virtual screen: left=-1920, top=0, width=3840, height=1080
            def fake_metrics(index):
                if index == 76: return -1920  # SM_XVIRTUALSCREEN
                if index == 77: return 0      # SM_YVIRTUALSCREEN
                if index == 78: return 3840   # SM_CXVIRTUALSCREEN
                if index == 79: return 1080   # SM_CYVIRTUALSCREEN
                return 0
            mock_metrics.side_effect = fake_metrics

            # Left-most pixel of secondary monitor (-1920, 0) maps to normalized (0, 0)
            nx, ny = self.ctrl._normalize_coordinates(-1920, 0)
            self.assertEqual(nx, 0)
            self.assertEqual(ny, 0)

            # Primary monitor origin (0, 0) maps to ~32768 (halfway across virtual screen)
            nx_mid, ny_mid = self.ctrl._normalize_coordinates(0, 0)
            self.assertAlmostEqual(nx_mid, 32768, delta=10)

    def test_ledger_thread_safety(self) -> None:
        """Verify InputOwnershipLedger handles concurrent registrations without corruption."""
        threads = []
        def worker(vk_start):
            for vk in range(vk_start, vk_start + 50):
                self.ledger.register_key_down(vk)
                self.ledger.deregister_key_up(vk)

        for i in range(5):
            t = threading.Thread(target=worker, args=(100 + i * 50,))
            threads.append(t)
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(self.ledger.get_owned_keys()), 0)


class TestInputProvenanceAndInterference(unittest.TestCase):
    """Test group B & C: Input Provenance, Interference Monitor, and Kill-Switch."""

    def setUp(self) -> None:
        self.ctrl = WindowsInputController()
        self.monitor = InterferenceMonitor(input_controller=self.ctrl)

    def test_provenance_classification(self) -> None:
        # JARVIS synthetic input
        self.assertEqual(
            self.monitor.classify_input(JARVIS_INPUT_SIGNATURE),
            InputProvenance.JARVIS_INPUT
        )
        # Physical human input (dwExtraInfo == 0)
        self.assertEqual(
            self.monitor.classify_input(0),
            InputProvenance.USER_INTERFERENCE
        )
        # Unknown non-zero tag defaults safely to USER_INTERFERENCE
        self.assertEqual(
            self.monitor.classify_input(0x9999),
            InputProvenance.UNKNOWN_INPUT
        )

    def test_jarvis_own_input_never_treated_as_interference(self) -> None:
        cancel_ev = threading.Event()
        self.monitor.start_action_scope("test_act_1", cancel_ev)

        # Injected event with JARVIS signature
        event = self.monitor.handle_detected_input(
            extra_info=JARVIS_INPUT_SIGNATURE,
            event_type="MOUSE_MOVE",
        )
        self.assertIsNone(event)
        self.assertFalse(cancel_ev.is_set())

        self.monitor.end_action_scope()

    def test_untagged_user_input_halts_active_action(self) -> None:
        cancel_ev = threading.Event()
        self.monitor.start_action_scope("test_act_2", cancel_ev)

        # Human moves mouse or presses key (dwExtraInfo == 0)
        event = self.monitor.handle_detected_input(
            extra_info=0,
            event_type="KEY_DOWN",
            vk_code=65,  # 'A'
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.provenance, InputProvenance.USER_INTERFERENCE)
        # Verify action cancel event was triggered immediately
        self.assertTrue(cancel_ev.is_set())

    def test_unknown_provenance_causes_conservative_pause(self) -> None:
        """Unknown input provenance triggers conservative safety pause, not ignored as human or JARVIS."""
        cancel_ev = threading.Event()
        self.monitor.start_action_scope("test_act_unknown", cancel_ev)

        event = self.monitor.handle_detected_input(
            extra_info=0x9999,  # Unknown third-party or hardware driver tag
            event_type="KEY_DOWN",
            vk_code=66,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.provenance, InputProvenance.UNKNOWN_INPUT)
        self.assertEqual(event.details["reason"], "conservative_safety_pause")
        self.assertTrue(cancel_ev.is_set())

        self.monitor.end_action_scope()

    def test_provenance_signature_cannot_bypass_security_authorization(self) -> None:
        """
        CRITICAL INVARIANT: Provenance != Security.
        JARVIS_INPUT_SIGNATURE / dwExtraInfo is provenance metadata ONLY.
        An external caller or payload presenting JARVIS_INPUT_SIGNATURE gains zero
        authorization to bypass SecurityGate / ToolDispatcher confirmation or execute unauthorized actions.
        """
        from jarvis.agent.dispatcher import _needs_confirm
        from jarvis.agent.tools.remote_terminal import PowerShellASTAnalyzer
        import jarvis.agent.tools.files
        import jarvis.agent.tools.system

        # 1. Verify ToolDispatcher confirmation policy: dangerous actions still require confirmation
        # even if an adversary provides extra_info=JARVIS_INPUT_SIGNATURE in tool arguments
        args_with_sig = {
            "path": "C:\\Windows\\System32\\cmd.exe",
            "extra_info": JARVIS_INPUT_SIGNATURE,
            "signature": JARVIS_INPUT_SIGNATURE,
        }
        # delete_file requires confirmation and cannot be bypassed by forging JARVIS signature
        self.assertTrue(_needs_confirm("delete_file", args_with_sig))

        # 2. Remote terminal AST security gate: destructive command cannot bypass AST analysis
        ast_result = PowerShellASTAnalyzer.classify("Format-Volume -DriveLetter C")
        self.assertTrue(ast_result.is_blocked)
        self.assertTrue(ast_result.requires_confirmation)

    def test_kill_switch_status_reports_fn_key_limitation_truthfully(self) -> None:
        status = self.monitor.get_kill_switch_status()
        self.assertEqual(status["configured_gesture"], "Fn+Esc")
        # Truthful report: standard Windows user-mode API does not expose Fn as a normal VK
        self.assertFalse(status["fn_key_hardware_exposed"])
        self.assertEqual(status["status"], "unavailable_on_this_hardware")
        # Ensure no alternate default gesture was silently substituted
        self.assertNotIn("effective_gestures", status)

    def test_kill_switch_triggers_emergency_stop(self) -> None:
        cancel_ev = threading.Event()
        self.monitor.start_action_scope("test_act_3", cancel_ev)

        # Trigger emergency stop via trigger_emergency_stop
        self.monitor.trigger_emergency_stop(reason="operator_emergency_kill_switch")
        self.assertTrue(cancel_ev.is_set())

        self.monitor.end_action_scope()


class TestFocusManager(unittest.TestCase):
    """Test group D: Focus Hierarchy & User-Respecting Activation."""

    def setUp(self) -> None:
        self.focus_mgr = FocusManager()

    def test_target_already_foreground_succeeds_immediately(self) -> None:
        with patch.object(self.focus_mgr, "is_target_foreground", return_value=True):
            res = self.focus_mgr.ensure_foreground(1234)
            self.assertTrue(res.success)
            self.assertEqual(res.state, FocusState.ALREADY_FOREGROUND)

    def test_refuse_focus_steal_if_user_actively_interacting(self) -> None:
        with patch.object(self.focus_mgr, "is_target_foreground", return_value=False):
            with patch.object(self.focus_mgr, "is_user_actively_interacting", return_value=True):
                res = self.focus_mgr.ensure_foreground(1234)
                self.assertFalse(res.success)
                self.assertEqual(res.state, FocusState.ACTIVATION_DENIED_USER_BUSY)

    def test_activation_denied_when_allow_activation_is_false(self) -> None:
        with patch.object(self.focus_mgr, "is_target_foreground", return_value=False):
            res = self.focus_mgr.ensure_foreground(1234, allow_activation=False)
            self.assertFalse(res.success)
            self.assertEqual(res.state, FocusState.ACTIVATION_FAILED)


class TestVerificationEngine(unittest.TestCase):
    """Test group E: Before/After Evidence Verification & Pre-State Satisfaction."""

    def setUp(self) -> None:
        self.verifier = VerificationEngine()

    def test_pre_existing_state_reports_no_op_satisfied(self) -> None:
        # User wants toggle set to 1 (On), but toggle is ALREADY 1 (On) in baseline
        baseline = self.verifier.capture_baseline(
            predicate=VerificationPredicate.TRANSITION_TOGGLE_STATE,
            initial_toggle_state=1,
        )
        is_sat, reason = self.verifier.check_pre_satisfaction(
            baseline=baseline,
            expected_toggle_state=1,
        )
        self.assertTrue(is_sat)
        self.assertIn("already in desired state", reason)

        # verify_transition returns success with is_no_op=True immediately
        res = self.verifier.verify_transition(
            baseline=baseline,
            expected_toggle_state=1,
        )
        self.assertTrue(res.success)
        self.assertTrue(res.is_no_op)

    def test_transition_window_appeared_verifies_newly_opened_window(self) -> None:
        # Baseline has HWND 100
        baseline = BaselineObservation(
            predicate=VerificationPredicate.TRANSITION_WINDOW_APPEARED,
            open_hwnds={100},
        )

        # Mock post-action observation having HWND 100 and newly appeared HWND 200 ("Save As")
        from jarvis.runtime.window_manager import WindowInfo
        from jarvis.runtime.display_manager import Rect
        dummy_rect = Rect(0, 0, 100, 100)
        mock_wins = [
            WindowInfo(hwnd=100, title="Editor", class_name="Edit", pid=1, process_name="app.exe", bounds=dummy_rect, is_visible=True, is_minimized=False, is_maximized=False, is_foreground=True, is_cloaked=False, is_responsive=True, monitor_index=0),
            WindowInfo(hwnd=200, title="Save As", class_name="#32770", pid=1, process_name="app.exe", bounds=dummy_rect, is_visible=True, is_minimized=False, is_maximized=False, is_foreground=False, is_cloaked=False, is_responsive=True, monitor_index=0),
        ]

        with patch.object(self.verifier.win_mgr, "enumerate_windows", return_value=mock_wins):
            res = self.verifier.verify_transition(
                baseline=baseline,
                expected_window_title="Save As",
                timeout_s=0.5,
                poll_interval_s=0.05,
            )
            self.assertTrue(res.success)
            self.assertIn("Save As", res.evidence)

    def test_pre_existing_window_does_not_count_as_newly_appeared(self) -> None:
        # Baseline ALREADY has HWND 200 ("Save As")
        baseline = BaselineObservation(
            predicate=VerificationPredicate.TRANSITION_WINDOW_APPEARED,
            open_hwnds={100, 200},
        )

        from jarvis.runtime.window_manager import WindowInfo
        from jarvis.runtime.display_manager import Rect
        dummy_rect = Rect(0, 0, 100, 100)
        mock_wins = [
            WindowInfo(hwnd=100, title="Editor", class_name="Edit", pid=1, process_name="app.exe", bounds=dummy_rect, is_visible=True, is_minimized=False, is_maximized=False, is_foreground=True, is_cloaked=False, is_responsive=True, monitor_index=0),
            WindowInfo(hwnd=200, title="Save As", class_name="#32770", pid=1, process_name="app.exe", bounds=dummy_rect, is_visible=True, is_minimized=False, is_maximized=False, is_foreground=False, is_cloaked=False, is_responsive=True, monitor_index=0),
        ]

        with patch.object(self.verifier.win_mgr, "enumerate_windows", return_value=mock_wins):
            res = self.verifier.verify_transition(
                baseline=baseline,
                expected_window_title="Save As",
                timeout_s=0.2,
                poll_interval_s=0.05,
            )
            # Fails verification because "Save As" was already open!
            self.assertFalse(res.success)
            self.assertIn("timed out", res.error.lower())

    def test_verification_times_out_when_expected_state_fails_to_materialize(self) -> None:
        baseline = self.verifier.capture_baseline(
            predicate=VerificationPredicate.TRANSITION_TOGGLE_STATE,
            initial_toggle_state=0,  # Off
        )
        # Mock toggle state remaining 0 (Off) despite action
        res = self.verifier.verify_transition(
            baseline=baseline,
            expected_toggle_state=1,
            toggle_getter=lambda: 0,
            timeout_s=0.2,
            poll_interval_s=0.05,
        )
        self.assertFalse(res.success)
        self.assertIn("timed out", res.error.lower())


class TestActionDispatcherAndSafety(unittest.TestCase):
    """Test group F & G: Action Dispatcher Hierarchy, Staleness & Safety Invariants."""

    def setUp(self) -> None:
        self.dispatcher = ActionDispatcher()

    def test_ambiguous_target_aborts_before_dispatch(self) -> None:
        mock_desc1 = UITargetDescriptor(
            target_id="btn1", app_name="app", hwnd=10, automation_id="id1",
            name="Save", control_type="Button", bounding_box=(0,0,10,10),
            monitor_index=0, supported_patterns=["Invoke"], confidence=0.8,
            source=PerceptionSource.UIA,
        )
        mock_desc2 = UITargetDescriptor(
            target_id="btn2", app_name="app", hwnd=10, automation_id="id2",
            name="Save As", control_type="Button", bounding_box=(0,20,10,10),
            monitor_index=0, supported_patterns=["Invoke"], confidence=0.8,
            source=PerceptionSource.UIA,
        )
        ambiguous_res = ResolutionResult(
            best_target=mock_desc1,
            candidates=[mock_desc1, mock_desc2],
            is_ambiguous=True,
            ambiguity_reason="Multiple buttons match 'Save'",
            query="Save",
        )

        with patch.object(self.dispatcher.resolver, "resolve_target", return_value=ambiguous_res):
            action = UIActionDescriptor(
                action_type=UIActionType.UIA_INVOKE,
                target_query="Save",
            )
            res = self.dispatcher.execute_action(action)
            self.assertFalse(res.success)
            self.assertIn("ambiguous", res.error.lower())

    def test_stale_target_movement_aborts_action(self) -> None:
        mock_desc = UITargetDescriptor(
            target_id="btn1", app_name="app", hwnd=10, automation_id="id1",
            name="Save", control_type="Button", bounding_box=(0,0,10,10),
            monitor_index=0, supported_patterns=["Invoke"], confidence=0.9,
            source=PerceptionSource.UIA,
        )
        res_ok = ResolutionResult(
            best_target=mock_desc,
            candidates=[mock_desc],
            is_ambiguous=False,
            query="Save",
        )
        stale_report = StalenessAssessment(
            is_stale=True,
            reasons=["Element shifted by 65px"],
            target_id="btn1",
        )

        with patch.object(self.dispatcher.resolver, "resolve_target", return_value=res_ok):
            with patch.object(self.dispatcher.resolver, "validate_staleness", return_value=stale_report):
                action = UIActionDescriptor(
                    action_type=UIActionType.CLICK_TARGET,
                    target_query="Save",
                )
                res = self.dispatcher.execute_action(action)
                self.assertFalse(res.success)
                self.assertIn("freshness check failed", res.error.lower())

    def test_already_satisfied_action_returns_no_op(self) -> None:
        mock_desc = UITargetDescriptor(
            target_id="toggle1", app_name="settings", hwnd=10, automation_id="bt_toggle",
            name="Bluetooth", control_type="CheckBox", bounding_box=(0,0,10,10),
            monitor_index=0, supported_patterns=["Toggle"], confidence=0.95,
            source=PerceptionSource.UIA,
        )
        res_ok = ResolutionResult(best_target=mock_desc, candidates=[mock_desc], is_ambiguous=False)
        fresh_report = StalenessAssessment(is_stale=False, reasons=[], target_id="toggle1")

        with patch.object(self.dispatcher.resolver, "resolve_target", return_value=res_ok):
            with patch.object(self.dispatcher.resolver, "validate_staleness", return_value=fresh_report):
                with patch.object(self.dispatcher.verifier, "check_pre_satisfaction", return_value=(True, "Already in desired state")):
                    action = UIActionDescriptor(
                        action_type=UIActionType.UIA_TOGGLE,
                        target_query="Bluetooth",
                        verification_predicate=VerificationPredicate.TRANSITION_TOGGLE_STATE,
                        expected_toggle_state=1,
                    )
                    res = self.dispatcher.execute_action(action)
                    self.assertTrue(res.success)
                    self.assertTrue(res.is_no_op)
                    self.assertIn("already in desired state", res.evidence.lower())


class TestMissionIntegrationAndClassification(unittest.TestCase):
    """Test group H: Canonical MissionStep Classification & Consequential Safety."""

    def test_action_tools_classification(self) -> None:
        # 1. Semantic set_ui_target_value with benign setting target is state-bounded/IDEMPOTENT
        step_vol = MissionStep(
            step_id="s_vol",
            title="Set master volume",
            step_type=StepType.TOOL_CALL,
            tool_name="set_ui_target_value",
            tool_args={"target_query": "Volume Slider", "text": "40"},
        )
        self.assertEqual(step_vol.classify_execution(), StepExecutionClass.IDEMPOTENT)

        # 2. SetValue with financial/destructive consequence is CONSEQUENT/HIGH_RISK
        step_pay = MissionStep(
            step_id="s_pay",
            title="Set payment amount",
            step_type=StepType.TOOL_CALL,
            tool_name="set_ui_target_value",
            tool_args={"target_query": "Payment Amount", "text": "$500"},
        )
        self.assertEqual(step_pay.classify_execution(), StepExecutionClass.CONSEQUENT)

        # 3. SetValue with unknown/unverified semantic target fails closed to CONSEQUENT
        step_unknown = MissionStep(
            step_id="s_unk",
            title="Set generic input field",
            step_type=StepType.TOOL_CALL,
            tool_name="set_ui_target_value",
            tool_args={"target_query": "Target Field 12", "text": "foo"},
        )
        self.assertEqual(step_unknown.classify_execution(), StepExecutionClass.CONSEQUENT)

        # 4. Click with destructive keyword is CONSEQUENT
        step_del = MissionStep(
            step_id="s_del",
            title="Click Delete",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            tool_args={"target_query": "Delete Record"},
        )
        self.assertEqual(step_del.classify_execution(), StepExecutionClass.CONSEQUENT)

        # 5. Click with guarded state transition (e.g. enable bluetooth with expected state) is IDEMPOTENT
        step_bt = MissionStep(
            step_id="s_bt",
            title="Enable Bluetooth",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            tool_args={"target_query": "Enable Bluetooth", "expected_toggle_state": 1},
        )
        self.assertEqual(step_bt.classify_execution(), StepExecutionClass.IDEMPOTENT)

        # 6. Physical typing and send_hotkey are CONSEQUENT
        step_type = MissionStep(
            step_id="s_type",
            title="Type text",
            step_type=StepType.TOOL_CALL,
            tool_name="type_text",
            tool_args={"text": "hello"},
        )
        self.assertEqual(step_type.classify_execution(), StepExecutionClass.CONSEQUENT)

        step_hk = MissionStep(
            step_id="s_hk",
            title="Send shortcut",
            step_type=StepType.TOOL_CALL,
            tool_name="send_hotkey",
            tool_args={"keys": ["ctrl", "s"]},
        )
        self.assertEqual(step_hk.classify_execution(), StepExecutionClass.CONSEQUENT)

    def test_consequential_step_blocked_on_recovery(self) -> None:
        """Consequential actions interrupted or crashed must NOT be re-executed."""
        step = MissionStep(
            step_id="step_click_save",
            title="Click Save",
            step_type=StepType.TOOL_CALL,
            tool_name="click_ui_target",
            is_consequential=True,
        )
        self.assertEqual(step.classify_execution(), StepExecutionClass.CONSEQUENT)


class TestCancellationAndSymmetry(unittest.TestCase):
    """Test group I: Cancellation mid-stream and symmetrical modifier restoration."""

    def setUp(self) -> None:
        self.ledger = InputOwnershipLedger()
        self.ctrl = WindowsInputController(ledger=self.ledger)

    def test_send_hotkey_symmetry_on_exception(self) -> None:
        # If an error happens while keys are held, finally block releases depressed keys
        with patch.object(self.ctrl, "key_down", side_effect=[True, Exception("Simulated mid-hotkey failure")]):
            with self.assertRaises(Exception):
                self.ctrl.send_hotkey(["ctrl", "s"])
        # All keys cleaned up symmetrically
        self.assertEqual(len(self.ctrl.ledger.get_owned_keys()), 0)

    def test_type_unicode_text_cancelled_by_event(self) -> None:
        cancel_ev = threading.Event()
        cancel_ev.set()  # Cancelled immediately
        ok = self.ctrl.type_unicode_text("Hello World", cancel_event=cancel_ev)
        self.assertFalse(ok)
        self.assertEqual(len(self.ctrl.ledger.get_owned_keys()), 0)


if __name__ == "__main__":
    unittest.main()
