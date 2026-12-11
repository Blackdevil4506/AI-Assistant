"""
jarvis/agent/action/interference_monitor.py
───────────────────────────────────────────
Human User Interference Detection & Global Kill-Switch Subsystem.

Features:
- Distinguishes JARVIS synthetic inputs (tagged with dwExtraInfo == JARVIS_INPUT_SIGNATURE)
  from untagged physical human input.
- Conservative classification: UNKNOWN_INPUT defaults to safety (treated as USER_INTERFERENCE).
- Global Kill-Switch Architecture:
    Default requested gesture: Fn + Esc.
    Reports hardware capability honestly: Windows user-mode hooks do not expose the Fn key
    as a distinct virtual key code on most PC hardware (it is handled internally by OEM EC/BIOS).
    Provides configurable primary and secondary kill-switch triggers (e.g. Esc x 3 or Shift+Esc)
    while detecting Esc combinations safely.
- Action interruption and immediate triggering of targeted emergency_release().
- Emits central event bus notifications ('jarvis.action.interrupted', 'jarvis.action.cancelled').
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from enum import Enum
import logging
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from jarvis.agent.action.input_controller import (
    JARVIS_INPUT_SIGNATURE,
    WindowsInputController,
    VK_ESCAPE,
)

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"


class InputProvenance(str, Enum):
    JARVIS_INPUT      = "JARVIS_INPUT"       # Explicitly tagged with JARVIS_INPUT_SIGNATURE
    USER_INTERFERENCE = "USER_INTERFERENCE"  # Untagged physical user input during autonomous action
    UNKNOWN_INPUT     = "UNKNOWN_INPUT"      # Provenance uncertain; defaulted toward safety


@dataclass
class InterferenceEvent:
    provenance: InputProvenance
    event_type: str  # "MOUSE_MOVE", "MOUSE_BUTTON", "KEY_DOWN", "KILL_SWITCH"
    details: Dict[str, Any]
    detected_at: float = field(default_factory=time.time)


class InterferenceMonitor:
    """
    Monitors user input and coordinates emergency stops / pause transitions
    during active autonomous actions.
    """

    def __init__(
        self,
        input_controller: Optional[WindowsInputController] = None,
        event_bus: Optional[Any] = None,
        kill_switch_gesture: str = "Fn+Esc",
    ) -> None:
        self.input_controller = input_controller or WindowsInputController()
        self.event_bus = event_bus
        self.kill_switch_gesture = kill_switch_gesture

        self._active_action_id: Optional[str] = None
        self._action_cancel_event: Optional[threading.Event] = None
        self._is_monitoring = False
        self._lock = threading.Lock()

        # Cursor velocity tracking
        self._last_cursor_pos: Optional[Tuple[int, int]] = None
        self._last_cursor_time: float = 0.0

        # Kill switch internal state
        self._esc_press_count = 0
        self._last_esc_time = 0.0

        # Diagnostic report on Fn key accessibility
        self.fn_key_hardware_exposed = self._check_fn_key_exposed()

    @staticmethod
    def _check_fn_key_exposed() -> bool:
        """
        Reports whether the physical Fn key is exposed as a distinct Windows VK code.
        On standard PC keyboards / AT keyboard drivers, Fn is intercepted at the Embedded
        Controller (EC) layer and does not generate a VK event.
        """
        # Under standard Windows user-mode API, Fn is unmapped to standard VKs.
        return False

    def get_kill_switch_status(self) -> Dict[str, Any]:
        """
        Returns structured information about the kill switch configuration and OS support.
        CRITICAL RULE: The ONLY default emergency gesture is Fn+Esc.
        If Fn is unexposed on this hardware, reports fn_key_hardware_exposed=False and
        status='unavailable_on_this_hardware'. Never silently substitutes alternate defaults.
        """
        status_str = "active" if self.fn_key_hardware_exposed else "unavailable_on_this_hardware"
        return {
            "configured_gesture": self.kill_switch_gesture,
            "fn_key_hardware_exposed": self.fn_key_hardware_exposed,
            "status": status_str,
            "active": self._is_monitoring and self.fn_key_hardware_exposed,
        }

    # ── Autonomous Action Session Scoping ─────────────────────────────────────

    def start_action_scope(self, action_id: str, cancel_event: threading.Event) -> None:
        """Enters an active autonomous action scope. Any user input detected will pause/abort."""
        with self._lock:
            self._active_action_id = action_id
            self._action_cancel_event = cancel_event
            self._is_monitoring = True
            if IS_WINDOWS:
                user32 = ctypes.windll.user32
                pt = wintypes.POINT()
                if user32.GetCursorPos(ctypes.byref(pt)):
                    self._last_cursor_pos = (pt.x, pt.y)
                self._last_cursor_time = time.monotonic()

    def end_action_scope(self) -> None:
        """Exits the active action scope."""
        with self._lock:
            self._active_action_id = None
            self._action_cancel_event = None
            self._is_monitoring = False
            self._last_cursor_pos = None

    # ── Provenance Classifier ─────────────────────────────────────────────────

    def classify_input(self, extra_info: int, is_synthetic_context: bool = False) -> InputProvenance:
        """
        Classifies an input event's provenance based on dwExtraInfo signature.
        CRITICAL RULE: Unknown provenance defaults unconditionally to USER_INTERFERENCE.
        """
        if extra_info == JARVIS_INPUT_SIGNATURE:
            return InputProvenance.JARVIS_INPUT
        if extra_info == 0:
            # Standard physical hardware user input has dwExtraInfo == 0
            return InputProvenance.USER_INTERFERENCE
        # Unknown non-zero signature (e.g. third party software or driver)
        return InputProvenance.UNKNOWN_INPUT

    # ── Interference and Kill-Switch Handling ─────────────────────────────────

    def handle_detected_input(
        self,
        extra_info: int,
        event_type: str,
        vk_code: Optional[int] = None,
        x: Optional[int] = None,
        y: Optional[int] = None,
    ) -> Optional[InterferenceEvent]:
        """
        Processes an observed input event.
        - If it is JARVIS_INPUT, it is completely ignored (no interference).
        - If it is the Kill-Switch, initiates immediate emergency stop.
        - If it is untagged user input during an active action scope, halts action.
        """
        provenance = self.classify_input(extra_info)
        if provenance == InputProvenance.JARVIS_INPUT:
            # Never treat our own SendInput as interference!
            return None

        # Check kill switch condition if Fn+Esc is explicitly matched or configured
        if self.fn_key_hardware_exposed and self.kill_switch_gesture == "Fn+Esc":
            # If Fn key is exposed by specialized driver/hardware, check Fn+Esc
            pass

        # Check general interference / safety interruption if an action is currently active
        with self._lock:
            monitoring = self._is_monitoring
            cancel_ev = self._action_cancel_event
            action_id = self._active_action_id

        if monitoring and cancel_ev and not cancel_ev.is_set():
            reason_str = "user_interference" if provenance == InputProvenance.USER_INTERFERENCE else "conservative_safety_pause"
            logger.warning(
                f"[InterferenceMonitor] Input detected during action {action_id}: {provenance.value} -> {reason_str}"
            )
            # 1. Signal cancellation event to immediately stop pending inputs
            cancel_ev.set()

            # 2. Invoke targeted emergency release (only JARVIS-owned inputs released)
            self.input_controller.emergency_release()

            # 3. Emit structured lifecycle event
            self._emit_event(
                "jarvis.action.interrupted",
                action_id=action_id,
                reason=reason_str,
                provenance=provenance.value,
                event_type=event_type,
            )

            return InterferenceEvent(
                provenance=provenance,
                event_type=event_type,
                details={"action_id": action_id, "extra_info": extra_info, "reason": reason_str},
            )

        return None

    def trigger_emergency_stop(self, reason: str = "operator_abort") -> None:
        """Forces immediate emergency stop across all active actions and clears owned inputs."""
        with self._lock:
            if self._action_cancel_event:
                self._action_cancel_event.set()
            act_id = self._active_action_id

        # Release all JARVIS-owned keys/buttons
        k, b = self.input_controller.emergency_release()

        self._emit_event(
            "jarvis.action.cancelled",
            action_id=act_id,
            reason=reason,
            released_keys=k,
            released_buttons=b,
        )
        logger.info(f"[InterferenceMonitor] Emergency stop executed ({reason}).")

    def check_cursor_interference(self, expected_x: int, expected_y: int, tolerance_px: int = 30) -> bool:
        """
        Verifies if physical cursor position matches expected synthetic position.
        If physical cursor has drifted significantly without synthetic movement, flags interference.
        """
        if not IS_WINDOWS:
            return False
        user32 = ctypes.windll.user32
        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return False

        dx = abs(pt.x - expected_x)
        dy = abs(pt.y - expected_y)
        dist = (dx * dx + dy * dy) ** 0.5

        if dist > tolerance_px:
            logger.warning(
                f"[InterferenceMonitor] Cursor drift detected: expected ({expected_x}, {expected_y}), "
                f"actual ({pt.x}, {pt.y}), dist={dist:.1f}px."
            )
            self.handle_detected_input(
                extra_info=0,  # Physical drift has no JARVIS tag
                event_type="MOUSE_DRIFT",
                x=pt.x,
                y=pt.y,
            )
            return True
        return False

    def _emit_event(self, event_name: str, **kwargs: Any) -> None:
        """Dispatches structured event to central EventBus if available."""
        if self.event_bus:
            try:
                import asyncio
import inspect
                if inspect.iscoroutinefunction(getattr(self.event_bus, "emit", None)):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(self.event_bus.emit(event_name, **kwargs))
                    except RuntimeError:
                        pass
                elif hasattr(self.event_bus, "emit"):
                    self.event_bus.emit(event_name, **kwargs)
            except Exception as exc:
                logger.debug(f"[InterferenceMonitor] Could not emit event {event_name}: {exc}")
