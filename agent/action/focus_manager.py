"""
jarvis/agent/action/focus_manager.py
───────────────────────────────────
Safe Window Focus & Foreground Management Subsystem.

Implements the strict Phase 10.2.8 focus hierarchy:
1. background-capable UIA operation (preferred; zero focus stealing)
2. operation requiring no focus
3. target already foreground (zero focus transition needed)
4. controlled activation only when required (never steals if user is actively working)
5. verify foreground explicitly
6. physical input permitted ONLY after successful foreground confirmation

Strictly avoids automatic AttachThreadInput escalation.
Restores minimized windows safely before coordinate computations.
Aborts physical dispatch if foreground shifts during preparation.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
import logging
import sys
import time
from typing import Dict, Optional, Tuple

from jarvis.runtime.window_manager import WindowInfo, WindowManager

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

SW_RESTORE = 9
SW_SHOWNORMAL = 1


class FocusState(str, Enum):
    ALREADY_FOREGROUND       = "ALREADY_FOREGROUND"
    ACTIVATED_SUCCESSFULLY   = "ACTIVATED_SUCCESSFULLY"
    ACTIVATION_DENIED_USER_BUSY = "ACTIVATION_DENIED_USER_BUSY"
    ACTIVATION_FAILED        = "ACTIVATION_FAILED"
    TARGET_MINIMIZED_RESTORED = "TARGET_MINIMIZED_RESTORED"
    TARGET_UNRESPONSIVE      = "TARGET_UNRESPONSIVE"


@dataclass
class FocusResult:
    success: bool
    state: FocusState
    target_hwnd: int
    current_fg_hwnd: int
    reason: Optional[str] = None


class FocusManager:
    """
    Manages window activation with respect for human user activity.
    """

    def __init__(
        self,
        window_manager: Optional[WindowManager] = None,
        user_idle_threshold_s: float = 1.0,
    ) -> None:
        self.win_mgr = window_manager or WindowManager()
        self.user_idle_threshold_s = user_idle_threshold_s

    def get_foreground_hwnd(self) -> int:
        """Returns the current foreground top-level window handle."""
        return self.win_mgr.get_foreground_hwnd()

    def is_target_foreground(self, target_hwnd: int) -> bool:
        """Checks if target_hwnd (or its root owner) currently holds foreground focus."""
        fg = self.get_foreground_hwnd()
        if fg == target_hwnd:
            return True
        if not IS_WINDOWS or not target_hwnd or not fg:
            return False

        # Also check root owner
        user32 = ctypes.windll.user32
        GA_ROOTOWNER = 3
        root_target = user32.GetAncestor(target_hwnd, GA_ROOTOWNER)
        root_fg = user32.GetAncestor(fg, GA_ROOTOWNER)
        return (root_target == fg) or (root_target == root_fg)

    def is_user_actively_interacting(self) -> bool:
        """
        Checks if the user has physically interacted with the system recently.
        Uses GetLastInputInfo to avoid stealing focus while the user is typing/clicking.
        """
        if not IS_WINDOWS:
            return False

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("dwTime", wintypes.DWORD),
            ]

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)

        if not user32.GetLastInputInfo(ctypes.byref(lii)):
            return False

        tick_count = kernel32.GetTickCount()
        elapsed_ms = (tick_count - lii.dwTime) & 0xFFFFFFFF
        elapsed_s = elapsed_ms / 1000.0

        return elapsed_s < self.user_idle_threshold_s

    def ensure_foreground(
        self,
        target_hwnd: int,
        allow_activation: bool = True,
        max_wait_s: float = 1.5,
    ) -> FocusResult:
        """
        Executes controlled foreground activation according to the safe hierarchy:
        - If target is already foreground -> ALREADY_FOREGROUND (success).
        - If user is actively typing/interacting elsewhere -> ACTIVATION_DENIED_USER_BUSY (refuses focus steal).
        - If minimized -> calls ShowWindow(SW_RESTORE).
        - Calls SetForegroundWindow(target_hwnd).
        - Polls and verifies GetForegroundWindow() == target_hwnd.
        - NEVER uses AttachThreadInput.
        """
        if not IS_WINDOWS:
            return FocusResult(
                success=True,
                state=FocusState.ALREADY_FOREGROUND,
                target_hwnd=target_hwnd,
                current_fg_hwnd=target_hwnd,
            )

        current_fg = self.get_foreground_hwnd()

        # 1. Check if already foreground
        if self.is_target_foreground(target_hwnd):
            return FocusResult(
                success=True,
                state=FocusState.ALREADY_FOREGROUND,
                target_hwnd=target_hwnd,
                current_fg_hwnd=current_fg,
            )

        # 2. If activation not allowed for this action type -> fail
        if not allow_activation:
            return FocusResult(
                success=False,
                state=FocusState.ACTIVATION_FAILED,
                target_hwnd=target_hwnd,
                current_fg_hwnd=current_fg,
                reason="Focus activation is disallowed for this action type.",
            )

        # 3. Check window responsiveness
        user32 = ctypes.windll.user32
        if user32.IsHungAppWindow(target_hwnd):
            return FocusResult(
                success=False,
                state=FocusState.TARGET_UNRESPONSIVE,
                target_hwnd=target_hwnd,
                current_fg_hwnd=current_fg,
                reason="Target window is hung/unresponsive.",
            )

        # 4. Check if user is actively interacting elsewhere
        if self.is_user_actively_interacting():
            logger.info(
                f"[FocusManager] Refusing to steal focus from HWND {current_fg}: user is actively interacting."
            )
            return FocusResult(
                success=False,
                state=FocusState.ACTIVATION_DENIED_USER_BUSY,
                target_hwnd=target_hwnd,
                current_fg_hwnd=current_fg,
                reason="User is actively interacting with another window. Aborting focus steal.",
            )

        # 5. Handle minimized window
        was_minimized = bool(user32.IsIconic(target_hwnd))
        if was_minimized:
            user32.ShowWindow(target_hwnd, SW_RESTORE)
            time.sleep(0.05)

        # 6. Attempt controlled SetForegroundWindow
        user32.SetForegroundWindow(target_hwnd)

        # 7. Bounded verification of foreground state
        deadline = time.monotonic() + max_wait_s
        while time.monotonic() < deadline:
            if self.is_target_foreground(target_hwnd):
                state = FocusState.TARGET_MINIMIZED_RESTORED if was_minimized else FocusState.ACTIVATED_SUCCESSFULLY
                return FocusResult(
                    success=True,
                    state=state,
                    target_hwnd=target_hwnd,
                    current_fg_hwnd=self.get_foreground_hwnd(),
                )
            time.sleep(0.05)

        # 8. Activation failed or blocked by OS LockSetForegroundWindow
        actual_fg = self.get_foreground_hwnd()
        return FocusResult(
            success=False,
            state=FocusState.ACTIVATION_FAILED,
            target_hwnd=target_hwnd,
            current_fg_hwnd=actual_fg,
            reason="SetForegroundWindow failed to transfer focus within timeout.",
        )
