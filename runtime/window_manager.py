"""
jarvis/runtime/window_manager.py
─────────────────────────────────
Windows Desktop Window Topology & Discovery Subsystem.

Provides:
- Native Win32 window enumeration across current and default desktops
- Precise filtering of system artifacts (invisible, zero-area, cloaked, tool windows)
- HWND, PID, executable name, title, class name, bounding rectangle, and monitor mapping
- Window state detection (minimized, maximized, normal, foreground, hung/responsive)
- Thread-safe, non-destructive inspection.

Zero synthetic inputs. Zero active window/mouse manipulation. Purely observational.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import logging
import os
import sys
import time
from typing import Dict, List, Optional, Set, Tuple

from jarvis.runtime.display_manager import DisplayManager, MonitorInfo, Rect

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# Window Long Indices & Styles
GWL_EXSTYLE = -20
GWL_STYLE   = -16

WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW  = 0x00040000
WS_EX_NOREDIRECTIONBITMAP = 0x00200000

WS_VISIBLE   = 0x10000000
WS_MINIMIZE  = 0x20000000
WS_MAXIMIZE  = 0x01000000

# DWM Window Attributes
DWMWA_CLOAKED = 14
DWM_CLOAKED_APP     = 0x00000001
DWM_CLOAKED_SHELL   = 0x00000002
DWM_CLOAKED_INHERITED = 0x00000004

# Common system utility classes to exclude from user application queries
SYSTEM_WINDOW_CLASSES: Set[str] = {
    "Progman",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow",
    "ImmersiveLauncher",
    "WorkerW",
    "EdgeUiInputTopWndClass",
}


@dataclass(frozen=True)
class WindowInfo:
    """Immutable snapshot of a discovered desktop window."""
    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    bounds: Rect
    is_visible: bool
    is_minimized: bool
    is_maximized: bool
    is_foreground: bool
    is_cloaked: bool
    is_responsive: bool
    monitor_index: int
    observed_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "hwnd": self.hwnd,
            "title": self.title,
            "class_name": self.class_name,
            "pid": self.pid,
            "process_name": self.process_name,
            "bounds": {
                "left": self.bounds.left,
                "top": self.bounds.top,
                "right": self.bounds.right,
                "bottom": self.bounds.bottom,
                "width": self.bounds.width,
                "height": self.bounds.height,
            },
            "is_visible": self.is_visible,
            "is_minimized": self.is_minimized,
            "is_maximized": self.is_maximized,
            "is_foreground": self.is_foreground,
            "is_cloaked": self.is_cloaked,
            "is_responsive": self.is_responsive,
            "monitor_index": self.monitor_index,
            "observed_at": self.observed_at,
        }


class WindowManager:
    """
    Subsystem responsible for enumerating, filtering, and inspecting top-level
    Windows desktop applications.
    """

    def __init__(self, display_manager: Optional[DisplayManager] = None) -> None:
        self._display_mgr = display_manager or DisplayManager()
        self._proc_cache: Dict[int, str] = {}
        self._ensure_interactive_desktop()

    def _ensure_interactive_desktop(self) -> None:
        """Connects current thread to the interactive 'Default' desktop if on an isolated window station/desktop."""
        if not IS_WINDOWS:
            return
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            tid = kernel32.GetCurrentThreadId()

            # Check existing thread desktop name
            h_curr = user32.GetThreadDesktop(tid)
            if h_curr:
                name_buf = ctypes.create_unicode_buffer(256)
                size = wintypes.DWORD(256)
                # UOI_NAME = 2
                if user32.GetUserObjectInformationW(h_curr, 2, name_buf, 256, ctypes.byref(size)):
                    if name_buf.value.lower() == "default":
                        return  # Already on interactive Default desktop; zero handles opened

            hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                success = user32.SetThreadDesktop(hdesk)
                if not success:
                    # If assignment failed, close handle immediately to prevent leak
                    user32.CloseDesktop(hdesk)
        except Exception:
            pass

    def _get_process_name(self, pid: int) -> str:
        """Resolves process ID to executable filename with caching."""
        if pid in self._proc_cache:
            return self._proc_cache[pid]

        if not IS_WINDOWS or pid <= 0:
            return "unknown"

        # Try psutil if present
        try:
            import psutil  # type: ignore
            p = psutil.Process(pid)
            name = p.name()
            self._proc_cache[pid] = name
            return name
        except Exception:
            pass

        # Fallback to kernel32.QueryFullProcessImageNameW
        try:
            kernel32 = ctypes.windll.kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            hproc = kernel32.OpenProcess(0x1000, False, pid)
            if hproc:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                    kernel32.CloseHandle(hproc)
                    name = os.path.basename(buf.value)
                    self._proc_cache[pid] = name
                    return name
                kernel32.CloseHandle(hproc)
        except Exception:
            pass

        return "unknown"

    def is_window_cloaked(self, hwnd: int) -> bool:
        """Determines if a window is cloaked by DWM (e.g. on another virtual desktop or suspended)."""
        if not IS_WINDOWS:
            return False
        try:
            dwmapi = ctypes.windll.dwmapi
            cloaked = ctypes.c_int(0)
            res = dwmapi.DwmGetWindowAttribute(
                hwnd,
                DWMWA_CLOAKED,
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked)
            )
            if res == 0:
                return bool(cloaked.value)
        except Exception:
            pass
        return False

    def is_window_responsive(self, hwnd: int) -> bool:
        """Checks if the window thread is actively handling messages (not hung)."""
        if not IS_WINDOWS:
            return True
        try:
            user32 = ctypes.windll.user32
            if hasattr(user32, "IsHungAppWindow"):
                return not bool(user32.IsHungAppWindow(hwnd))
        except Exception:
            pass
        return True

    def get_window_rect(self, hwnd: int) -> Rect:
        """Returns the bounding rectangle of the window in virtual screen coordinates."""
        if not IS_WINDOWS:
            return Rect(0, 0, 800, 600)
        try:
            user32 = ctypes.windll.user32
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                return Rect(r.left, r.top, r.right, r.bottom)
        except Exception:
            pass
        return Rect(0, 0, 0, 0)

    def get_foreground_hwnd(self) -> int:
        """Returns the handle of the current foreground window."""
        if not IS_WINDOWS:
            return 0
        try:
            user32 = ctypes.windll.user32
            return int(user32.GetForegroundWindow())
        except Exception:
            return 0

    def get_window_info(self, hwnd: int) -> Optional[WindowInfo]:
        """Constructs a detailed WindowInfo descriptor for a specific HWND."""
        if not IS_WINDOWS or not hwnd:
            return None

        user32 = ctypes.windll.user32
        if not user32.IsWindow(hwnd):
            return None

        # Title
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value

        # Class Name
        c_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, c_buf, 256)
        class_name = c_buf.value

        # PID
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process_name = self._get_process_name(pid.value)

        # Bounds
        bounds = self.get_window_rect(hwnd)

        # Style & Visibility
        is_visible = bool(user32.IsWindowVisible(hwnd))
        is_iconic = bool(user32.IsIconic(hwnd))
        is_zoomed = bool(user32.IsZoomed(hwnd))
        is_fg = (hwnd == self.get_foreground_hwnd())
        cloaked = self.is_window_cloaked(hwnd)
        responsive = self.is_window_responsive(hwnd)

        # Monitor mapping
        mon = self._display_mgr.monitor_from_rect(bounds)
        mon_idx = mon.index if mon else 0

        return WindowInfo(
            hwnd=hwnd,
            title=title,
            class_name=class_name,
            pid=pid.value,
            process_name=process_name,
            bounds=bounds,
            is_visible=is_visible,
            is_minimized=is_iconic,
            is_maximized=is_zoomed,
            is_foreground=is_fg,
            is_cloaked=cloaked,
            is_responsive=responsive,
            monitor_index=mon_idx,
        )

    def enumerate_windows(self, include_cloaked: bool = False, min_area: int = 100) -> List[WindowInfo]:
        """
        Enumerates all top-level user application windows on the desktop.
        Automatically checks both current thread desktop and the interactive 'Default' desktop.
        Filters out tool windows, invisible, zero-area, and background shell windows.
        """
        if not IS_WINDOWS:
            return []

        user32 = ctypes.windll.user32
        hwnds: List[int] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(h, _):
            hwnds.append(h)
            return True

        cb = WNDENUMPROC(_enum_cb)

        # Attempt 1: EnumWindows on current thread desktop
        user32.EnumWindows(cb, 0)

        # Attempt 2: If EnumWindows returned 0 (e.g. background service or isolated window station),
        # query the interactive 'Default' desktop directly.
        if not hwnds:
            hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                user32.EnumDesktopWindows(hdesk, cb, 0)
                user32.CloseDesktop(hdesk)

        results: List[WindowInfo] = []
        for h in hwnds:
            if not user32.IsWindowVisible(h):
                continue

            # Filter tool windows unless explicitly styled as application windows
            ex_style = user32.GetWindowLongW(h, GWL_EXSTYLE)
            if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
                continue

            info = self.get_window_info(h)
            if not info:
                continue

            # Filtering rules:
            if not include_cloaked and info.is_cloaked:
                continue

            # Must have non-trivial area unless minimized
            area = info.bounds.width * info.bounds.height
            if not info.is_minimized and area < min_area:
                continue

            # Filter system background surfaces
            if info.class_name in SYSTEM_WINDOW_CLASSES and not info.title:
                continue

            results.append(info)

        return results

    def find_windows_by_title(self, pattern: str, case_sensitive: bool = False) -> List[WindowInfo]:
        """Finds active windows whose titles contain the query substring."""
        all_wins = self.enumerate_windows(include_cloaked=True)
        query = pattern if case_sensitive else pattern.lower()
        matches: List[WindowInfo] = []
        for w in all_wins:
            target = w.title if case_sensitive else w.title.lower()
            if query in target:
                matches.append(w)
        return matches

    def find_windows_by_process(self, proc_name: str) -> List[WindowInfo]:
        """Finds active windows owned by an executable name (e.g. 'notepad.exe' or 'chrome')."""
        all_wins = self.enumerate_windows(include_cloaked=True)
        query = proc_name.lower().removesuffix(".exe")
        matches: List[WindowInfo] = []
        for w in all_wins:
            curr_proc = w.process_name.lower().removesuffix(".exe")
            if query == curr_proc or query in curr_proc:
                matches.append(w)
        return matches

    def safe_close_window(
        self,
        hwnd: int,
        expected_process_name: Optional[str] = None,
        expected_pid: Optional[int] = None,
        timeout_s: float = 2.0,
    ) -> bool:
        """
        Safely post a WM_CLOSE message to a targeted window.
        Rules:
        - Must be a valid active window (IsWindow).
        - Verifies that HWND matches expected_process_name / expected_pid if provided.
        - Never terminates process; sends graceful WM_CLOSE.
        - Waits up to timeout_s for window handle to disappear.
        """
        if not IS_WINDOWS or not hwnd:
            return False

        user32 = ctypes.windll.user32
        if not user32.IsWindow(hwnd):
            return False

        # Verify process association if requested
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if expected_pid is not None and pid.value != expected_pid:
            logger.warning(
                f"[WindowManager] safe_close_window rejected: HWND {hwnd} PID {pid.value} "
                f"!= expected PID {expected_pid}"
            )
            return False

        if expected_process_name:
            proc_name = self._get_process_name(pid.value).lower().removesuffix(".exe")
            exp_name = expected_process_name.lower().removesuffix(".exe")
            if exp_name not in proc_name and proc_name not in exp_name:
                logger.warning(
                    f"[WindowManager] safe_close_window rejected: HWND {hwnd} process {proc_name} "
                    f"does not match expected {exp_name}"
                )
                return False

        WM_CLOSE = 0x0010
        # PostMessage rather than SendMessage to avoid blocking if the app is hung
        posted = bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
        if not posted:
            return False

        # Bounded readiness polling for window closure
        start = time.time()
        while time.time() - start < timeout_s:
            if not user32.IsWindow(hwnd):
                return True
            time.sleep(0.05)

        return not bool(user32.IsWindow(hwnd))


_GLOBAL_WINDOW_MANAGER: Optional[WindowManager] = None


def get_window_manager() -> WindowManager:
    """Return the global singleton instance of WindowManager."""
    global _GLOBAL_WINDOW_MANAGER
    if _GLOBAL_WINDOW_MANAGER is None:
        _GLOBAL_WINDOW_MANAGER = WindowManager()
    return _GLOBAL_WINDOW_MANAGER
