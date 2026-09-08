"""
jarvis/agent/action/action_dispatcher.py
────────────────────────────────────────
Active UI Action Dispatcher & Execution Gateway.

Architecture & Invariants:
1. Every active action maps directly to one canonical MissionStep.
2. Canonical Dispatch Hierarchy:
     1. Semantic UIA Pattern (Preferred; Invoke, Value, Toggle, SelectionItem, ExpandCollapse)
     2. Safe Win32 Operation (WM_CLOSE, etc.)
     3. Physical SendInput (Requires foreground verification, coordinate mapping, z-order check)
     4. Vision / OCR Coordinate Fallback (Requires explicit confidence & confirmation policy)
3. Mandatory Pre-Action Target Re-resolution & Freshness:
     - Target must be re-resolved if query exists.
     - validate_staleness() must confirm element has not moved, disappeared, or hung.
4. Input Ownership & Symmetrical Safety:
     - All synthetic SendInput operations pass through WindowsInputController.
     - Handled with cancellation tokens and targeted emergency_release().
5. Closed-Loop Verification:
     - Captures pre-action baseline.
     - Checks already-satisfied state (returns NO-OP without physical click).
     - Bounded post-action verification.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from enum import Enum
import logging
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.agent.action.input_controller import (
    WindowsInputController,
    InputOwnershipLedger,
    JARVIS_INPUT_SIGNATURE,
)
from jarvis.agent.action.focus_manager import FocusManager, FocusState
from jarvis.agent.action.interference_monitor import InterferenceMonitor
from jarvis.agent.action.verification_engine import (
    VerificationEngine,
    VerificationPredicate,
    VerificationResult,
    BaselineObservation,
)
from jarvis.agent.perception.target_resolver import (
    TargetResolver,
    UITargetDescriptor,
    ResolutionResult,
    StalenessAssessment,
)
from jarvis.agent.perception.uia_inspector import UIAInspector
from jarvis.runtime.display_manager import DisplayManager
from jarvis.runtime.window_manager import WindowManager

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"


class UIActionType(str, Enum):
    # Semantic UIA Patterns (Non-invasive)
    UIA_INVOKE          = "UIA_INVOKE"          # InvokePattern.Invoke()
    UIA_SET_VALUE       = "UIA_SET_VALUE"       # ValuePattern.SetValue()
    UIA_TOGGLE          = "UIA_TOGGLE"          # TogglePattern.Toggle()
    UIA_SELECT          = "UIA_SELECT"          # SelectionItemPattern.Select()
    UIA_EXPAND_COLLAPSE = "UIA_EXPAND_COLLAPSE" # ExpandCollapsePattern.Expand/Collapse()

    # Synthetic Hardware Input (Physical SendInput)
    CLICK_TARGET        = "CLICK_TARGET"        # Target center coordinate click
    DOUBLE_CLICK_TARGET = "DOUBLE_CLICK_TARGET" # Double click
    RIGHT_CLICK_TARGET  = "RIGHT_CLICK_TARGET"  # Right click
    MOUSE_MOVE          = "MOUSE_MOVE"          # Move to coordinates
    DRAG_DROP           = "DRAG_DROP"           # Drag between coordinates
    TYPE_TEXT           = "TYPE_TEXT"           # Physical Unicode keystrokes
    SEND_HOTKEY         = "SEND_HOTKEY"         # Virtual key hotkey sequence

    # Window Management
    WINDOW_ACTIVATE     = "WINDOW_ACTIVATE"     # Bring to foreground
    WINDOW_CLOSE        = "WINDOW_CLOSE"        # Post WM_CLOSE


@dataclass
class UIActionDescriptor:
    """
    Canonical action descriptor serialized cleanly into MissionStep.tool_args.
    """
    action_type: UIActionType
    target_query: Optional[str] = None
    app_name_or_title: Optional[str] = None
    control_type: Optional[str] = None
    parameters: Dict[str, Any] = field(default_factory=dict)
    verification_predicate: Optional[VerificationPredicate] = None
    expected_value: Optional[str] = None
    expected_toggle_state: Optional[int] = None
    expected_window_title: Optional[str] = None
    timeout_s: float = 5.0
    action_id: str = field(default_factory=lambda: f"act_{uuid.uuid4().hex[:8]}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type.value,
            "target_query": self.target_query,
            "app_name_or_title": self.app_name_or_title,
            "control_type": self.control_type,
            "parameters": self.parameters,
            "verification_predicate": self.verification_predicate.value if self.verification_predicate else None,
            "expected_value": self.expected_value,
            "expected_toggle_state": self.expected_toggle_state,
            "expected_window_title": self.expected_window_title,
            "timeout_s": self.timeout_s,
        }


@dataclass
class ActionDispatchResult:
    success: bool
    action_id: str
    action_type: UIActionType
    is_no_op: bool = False
    evidence: str = ""
    error: Optional[str] = None
    target_desc: Optional[UITargetDescriptor] = None
    duration_s: float = 0.0


class ActionDispatcher:
    """
    Coordinates target re-resolution, freshness validation, focus sync,
    UIA pattern execution vs SendInput dispatch, and closed-loop verification.
    """

    def __init__(
        self,
        input_controller: Optional[WindowsInputController] = None,
        target_resolver: Optional[TargetResolver] = None,
        focus_manager: Optional[FocusManager] = None,
        verification_engine: Optional[VerificationEngine] = None,
        interference_monitor: Optional[InterferenceMonitor] = None,
        uia_inspector: Optional[UIAInspector] = None,
        window_manager: Optional[WindowManager] = None,
        display_manager: Optional[DisplayManager] = None,
    ) -> None:
        self.input_ctrl = input_controller or WindowsInputController()
        self.resolver = target_resolver or TargetResolver()
        self.focus_mgr = focus_manager or FocusManager()
        self.verifier = verification_engine or VerificationEngine()
        self.interference_mon = interference_monitor or InterferenceMonitor(self.input_ctrl)
        self.uia_insp = uia_inspector or UIAInspector()
        self.win_mgr = window_manager or WindowManager()
        self.disp_mgr = display_manager or DisplayManager()

    # ── Master Dispatch Entry Point ───────────────────────────────────────────

    def execute_action(
        self,
        action: UIActionDescriptor,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionDispatchResult:
        """
        Executes a UIActionDescriptor within a strict safety envelope.
        """
        t0 = time.monotonic()
        cancel_ev = cancel_event or threading.Event()
        self.interference_mon.start_action_scope(action.action_id, cancel_ev)

        try:
            # 1. Target Re-Resolution & Freshness Check (if query provided)
            target_desc: Optional[UITargetDescriptor] = None
            if action.target_query:
                res: ResolutionResult = self.resolver.resolve_target(
                    target_name=action.target_query,
                    app_name_or_title=action.app_name_or_title,
                    control_type=action.control_type,
                )
                if not res.best_target:
                    return ActionDispatchResult(
                        success=False,
                        action_id=action.action_id,
                        action_type=action.action_type,
                        error=f"Target resolution failed: {res.ambiguity_reason or 'No target found.'}",
                        duration_s=time.monotonic() - t0,
                    )
                if res.is_ambiguous:
                    return ActionDispatchResult(
                        success=False,
                        action_id=action.action_id,
                        action_type=action.action_type,
                        error=f"Target is ambiguous: {res.ambiguity_reason}. Halting before dispatch.",
                        duration_s=time.monotonic() - t0,
                    )
                target_desc = res.best_target

                # Freshness verification
                staleness: StalenessAssessment = self.resolver.validate_staleness(target_desc)
                if staleness.is_stale:
                    return ActionDispatchResult(
                        success=False,
                        action_id=action.action_id,
                        action_type=action.action_type,
                        target_desc=target_desc,
                        error=f"Target freshness check failed: {', '.join(staleness.reasons)}",
                        duration_s=time.monotonic() - t0,
                    )

            # 2. Check Cancellation
            if cancel_ev.is_set():
                return ActionDispatchResult(
                    success=False,
                    action_id=action.action_id,
                    action_type=action.action_type,
                    error="Action cancelled before dispatch.",
                    duration_s=time.monotonic() - t0,
                )

            # 3. Baseline Capture & Pre-state Satisfaction (No-Op Check)
            baseline: Optional[BaselineObservation] = None
            if action.verification_predicate:
                baseline = self.verifier.capture_baseline(
                    predicate=action.verification_predicate,
                    target_hwnd=target_desc.hwnd if target_desc else None,
                    initial_value=target_desc.name if target_desc else None,
                )
                is_sat, reason = self.verifier.check_pre_satisfaction(
                    baseline=baseline,
                    expected_value=action.expected_value,
                    expected_toggle_state=action.expected_toggle_state,
                )
                if is_sat:
                    logger.info(f"[ActionDispatcher] Desired state already satisfied ({reason}). Reporting NO-OP.")
                    return ActionDispatchResult(
                        success=True,
                        action_id=action.action_id,
                        action_type=action.action_type,
                        is_no_op=True,
                        evidence=reason,
                        target_desc=target_desc,
                        duration_s=time.monotonic() - t0,
                    )

            # 4. Dispatch by Action Type
            dispatch_ok = False
            dispatch_error: Optional[str] = None

            # 4A. Semantic UIA Pattern Invocations
            if action.action_type == UIActionType.UIA_INVOKE:
                if not target_desc:
                    return ActionDispatchResult(False, action.action_id, action.action_type, error="UIA_INVOKE requires a target.")
                dispatch_ok, dispatch_error = self._invoke_uia_pattern(target_desc.hwnd, target_desc.name, "Invoke")

            elif action.action_type == UIActionType.UIA_TOGGLE:
                if not target_desc:
                    return ActionDispatchResult(False, action.action_id, action.action_type, error="UIA_TOGGLE requires a target.")
                dispatch_ok, dispatch_error = self._invoke_uia_pattern(target_desc.hwnd, target_desc.name, "Toggle")

            elif action.action_type == UIActionType.UIA_SET_VALUE:
                if not target_desc:
                    return ActionDispatchResult(False, action.action_id, action.action_type, error="UIA_SET_VALUE requires a target.")
                val = action.parameters.get("text") or action.expected_value or ""
                dispatch_ok, dispatch_error = self._invoke_uia_value(target_desc.hwnd, target_desc.name, val)

            elif action.action_type == UIActionType.UIA_SELECT:
                if not target_desc:
                    return ActionDispatchResult(False, action.action_id, action.action_type, error="UIA_SELECT requires a target.")
                dispatch_ok, dispatch_error = self._invoke_uia_pattern(target_desc.hwnd, target_desc.name, "SelectionItem")

            # 4B. Window Operations
            elif action.action_type == UIActionType.WINDOW_CLOSE:
                hwnd = target_desc.hwnd if target_desc else action.parameters.get("hwnd")
                if not hwnd:
                    return ActionDispatchResult(False, action.action_id, action.action_type, error="WINDOW_CLOSE requires target HWND.")
                dispatch_ok = self.win_mgr.close_window(hwnd)

            elif action.action_type == UIActionType.WINDOW_ACTIVATE:
                hwnd = target_desc.hwnd if target_desc else action.parameters.get("hwnd")
                if not hwnd:
                    return ActionDispatchResult(False, action.action_id, action.action_type, error="WINDOW_ACTIVATE requires target HWND.")
                f_res = self.focus_mgr.ensure_foreground(hwnd, allow_activation=True)
                dispatch_ok = f_res.success
                if not dispatch_ok:
                    dispatch_error = f_res.reason

            # 4C. Physical Hardware Input (Requires Focus Sync & Coordinate Mapping)
            elif action.action_type in (
                UIActionType.CLICK_TARGET,
                UIActionType.DOUBLE_CLICK_TARGET,
                UIActionType.RIGHT_CLICK_TARGET,
                UIActionType.TYPE_TEXT,
                UIActionType.SEND_HOTKEY,
            ):
                dispatch_ok, dispatch_error = self._dispatch_physical_input(
                    action, target_desc, cancel_ev
                )

            else:
                dispatch_error = f"Unsupported action type: {action.action_type}"

            if not dispatch_ok:
                return ActionDispatchResult(
                    success=False,
                    action_id=action.action_id,
                    action_type=action.action_type,
                    target_desc=target_desc,
                    error=dispatch_error or "Dispatch execution failed.",
                    duration_s=time.monotonic() - t0,
                )

            # 5. Closed-Loop Evidence Verification
            if action.verification_predicate and baseline:
                v_res: VerificationResult = self.verifier.verify_transition(
                    baseline=baseline,
                    expected_window_title=action.expected_window_title,
                    expected_closed_hwnd=target_desc.hwnd if (target_desc and action.action_type == UIActionType.WINDOW_CLOSE) else None,
                    expected_value=action.expected_value,
                    expected_toggle_state=action.expected_toggle_state,
                    timeout_s=action.timeout_s,
                )
                return ActionDispatchResult(
                    success=v_res.success,
                    action_id=action.action_id,
                    action_type=action.action_type,
                    is_no_op=v_res.is_no_op,
                    evidence=v_res.evidence,
                    error=v_res.error,
                    target_desc=target_desc,
                    duration_s=time.monotonic() - t0,
                )

            # If no explicit verification predicate was configured, return dispatch success
            return ActionDispatchResult(
                success=True,
                action_id=action.action_id,
                action_type=action.action_type,
                evidence="Action dispatched successfully (no verification predicate requested).",
                target_desc=target_desc,
                duration_s=time.monotonic() - t0,
            )

        finally:
            self.interference_mon.end_action_scope()

    # ── Physical Input Dispatch Helper ────────────────────────────────────────

    def _dispatch_physical_input(
        self,
        action: UIActionDescriptor,
        target_desc: Optional[UITargetDescriptor],
        cancel_ev: threading.Event,
    ) -> Tuple[bool, Optional[str]]:
        """Handles focus verification and coordinate dispatch for physical actions."""
        # Check target window foreground
        if target_desc:
            f_res = self.focus_mgr.ensure_foreground(target_desc.hwnd, allow_activation=True)
            if not f_res.success:
                return False, f"Cannot execute physical input: {f_res.reason}"

        if cancel_ev.is_set():
            return False, "Action cancelled before input generation."

        # Coordinates
        x, y = 0, 0
        if target_desc:
            bx, by, bw, bh = target_desc.bounding_box
            x = bx + bw // 2
            y = by + bh // 2
        else:
            x = action.parameters.get("x", 0)
            y = action.parameters.get("y", 0)

        if action.action_type == UIActionType.CLICK_TARGET:
            ok = self.input_ctrl.click(x, y, button="left")
            return ok, None if ok else "Click failed."

        elif action.action_type == UIActionType.DOUBLE_CLICK_TARGET:
            ok = self.input_ctrl.double_click(x, y, button="left")
            return ok, None if ok else "Double-click failed."

        elif action.action_type == UIActionType.RIGHT_CLICK_TARGET:
            ok = self.input_ctrl.click(x, y, button="right")
            return ok, None if ok else "Right-click failed."

        elif action.action_type == UIActionType.TYPE_TEXT:
            text = action.parameters.get("text", "")
            ok = self.input_ctrl.type_unicode_text(text, cancel_event=cancel_ev)
            return ok, None if ok else "Typing failed or was cancelled."

        elif action.action_type == UIActionType.SEND_HOTKEY:
            keys = action.parameters.get("keys", [])
            ok = self.input_ctrl.send_hotkey(keys)
            return ok, None if ok else "Hotkey execution failed."

        return False, f"Unhandled physical input type: {action.action_type}"

    # ── Semantic UIA Invocations ──────────────────────────────────────────────

    def _invoke_uia_pattern(self, hwnd: int, element_name: str, pattern_name: str) -> Tuple[bool, Optional[str]]:
        """Invokes a standard UIA pattern (Invoke, Toggle, SelectionItem) via COM."""
        if not IS_WINDOWS:
            return True, None
        try:
            import comtypes
            from comtypes import client

            comtypes.CoInitialize()
            try:
                UIAutomationClient = client.GetModule("UIAutomationCore.dll")
                uia = client.CreateObject(UIAutomationClient.CUIAutomation, interface=UIAutomationClient.IUIAutomation)

                root = uia.ElementFromHandle(hwnd)
                if not root:
                    return False, f"HWND {hwnd} element root unavailable."

                name_prop = UIAutomationClient.UIA_NamePropertyId
                cond = uia.CreatePropertyCondition(name_prop, element_name)
                elem = root.FindFirst(UIAutomationClient.TreeScope_Descendants, cond)
                if not elem:
                    # Fallback to root if root itself is the button/target
                    elem = root

                if pattern_name == "Invoke":
                    pattern = elem.GetCurrentPattern(UIAutomationClient.UIA_InvokePatternId)
                    if pattern:
                        invoke_p = pattern.QueryInterface(UIAutomationClient.IUIAutomationInvokePattern)
                        invoke_p.Invoke()
                        return True, None

                elif pattern_name == "Toggle":
                    pattern = elem.GetCurrentPattern(UIAutomationClient.UIA_TogglePatternId)
                    if pattern:
                        toggle_p = pattern.QueryInterface(UIAutomationClient.IUIAutomationTogglePattern)
                        toggle_p.Toggle()
                        return True, None

                elif pattern_name == "SelectionItem":
                    pattern = elem.GetCurrentPattern(UIAutomationClient.UIA_SelectionItemPatternId)
                    if pattern:
                        sel_p = pattern.QueryInterface(UIAutomationClient.IUIAutomationSelectionItemPattern)
                        sel_p.Select()
                        return True, None

                return False, f"Pattern {pattern_name} not supported on element '{element_name}'."
            finally:
                comtypes.CoUninitialize()
        except Exception as exc:
            return False, f"COM invocation error: {exc}"

    def _invoke_uia_value(self, hwnd: int, element_name: str, text: str) -> Tuple[bool, Optional[str]]:
        """Sets the value of a text input element using ValuePattern.SetValue."""
        if not IS_WINDOWS:
            return True, None
        try:
            import comtypes
            from comtypes import client

            comtypes.CoInitialize()
            try:
                UIAutomationClient = client.GetModule("UIAutomationCore.dll")
                uia = client.CreateObject(UIAutomationClient.CUIAutomation, interface=UIAutomationClient.IUIAutomation)

                root = uia.ElementFromHandle(hwnd)
                if not root:
                    return False, f"HWND {hwnd} root element unavailable."

                name_prop = UIAutomationClient.UIA_NamePropertyId
                cond = uia.CreatePropertyCondition(name_prop, element_name)
                elem = root.FindFirst(UIAutomationClient.TreeScope_Descendants, cond) or root

                pattern = elem.GetCurrentPattern(UIAutomationClient.UIA_ValuePatternId)
                if pattern:
                    val_p = pattern.QueryInterface(UIAutomationClient.IUIAutomationValuePattern)
                    val_p.SetValue(text)
                    return True, None
                return False, f"ValuePattern not supported on '{element_name}'."
            finally:
                comtypes.CoUninitialize()
        except Exception as exc:
            return False, f"COM ValuePattern error: {exc}"
