"""
jarvis/runtime/display_manager.py
──────────────────────────────────
Windows Display & Multi-Monitor Topology Subsystem.

Provides:
- Process-level Per-Monitor V2 DPI Awareness initialization
- Physical monitor enumeration (Device, Bounds, Work Area, Primary status)
- Per-monitor DPI scaling factors (Effective DPI and Scale Percent)
- Virtual desktop bounding geometry
- Coordinate conversion utilities (Monitor <-> Virtual Desktop)

Zero synthetic inputs. Zero active window/mouse manipulation. Purely observational.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import logging
import sys
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# DPI Awareness Context Constants (Windows 10 1703+)
# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE    = ctypes.c_void_p(-3)
DPI_AWARENESS_CONTEXT_SYSTEM_AWARE         = ctypes.c_void_p(-2)
DPI_AWARENESS_CONTEXT_UNAWARE              = ctypes.c_void_p(-1)

# Monitor DPI Types (ShellScalingApi.h)
MDT_EFFECTIVE_DPI = 0
MDT_ANGULAR_DPI   = 1
MDT_RAW_DPI       = 2
MDT_DEFAULT       = MDT_EFFECTIVE_DPI


@dataclass(frozen=True)
class Rect:
    """Immutable rectangle representing screen or client coordinates."""
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> Tuple[int, int]:
        return (self.left + self.width // 2, self.top + self.height // 2)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def to_tuple(self) -> Tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)


@dataclass(frozen=True)
class MonitorInfo:
    """Structured descriptor for a physical or virtual display monitor."""
    index: int
    device_name: str
    is_primary: bool
    bounds: Rect
    work_area: Rect
    dpi_x: int
    dpi_y: int
    scale_factor: float  # e.g., 1.0 = 100%, 1.25 = 125%, 1.5 = 150%

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "device_name": self.device_name,
            "is_primary": self.is_primary,
            "bounds": {
                "left": self.bounds.left,
                "top": self.bounds.top,
                "right": self.bounds.right,
                "bottom": self.bounds.bottom,
                "width": self.bounds.width,
                "height": self.bounds.height,
            },
            "work_area": {
                "left": self.work_area.left,
                "top": self.work_area.top,
                "right": self.work_area.right,
                "bottom": self.work_area.bottom,
                "width": self.work_area.width,
                "height": self.work_area.height,
            },
            "dpi": {"x": self.dpi_x, "y": self.dpi_y},
            "scale_factor": round(self.scale_factor, 2),
            "scale_percent": int(round(self.scale_factor * 100)),
        }


class DisplayManager:
    """
    Subsystem responsible for Windows multi-monitor geometry, DPI scaling,
    and virtual screen boundary calculations.
    """

    _dpi_initialized: bool = False

    def __init__(self) -> None:
        if IS_WINDOWS:
            self.init_dpi_awareness()

    @classmethod
    def init_dpi_awareness(cls) -> bool:
        """
        Sets process DPI awareness to Per-Monitor V2.
        Falls back to Per-Monitor V1 or System Aware if unsupported.
        """
        if cls._dpi_initialized or not IS_WINDOWS:
            return True

        # Try user32.SetProcessDpiAwarenessContext (Windows 10 1703+)
        try:
            user32 = ctypes.windll.user32
            if hasattr(user32, "SetProcessDpiAwarenessContext"):
                user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
                user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
                res = user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
                if res:
                    cls._dpi_initialized = True
                    logger.debug("[DisplayManager] Initialized Per-Monitor V2 DPI awareness.")
                    return True
        except Exception as e:
            logger.debug(f"[DisplayManager] SetProcessDpiAwarenessContext V2 failed: {e}")

        # Fallback to shcore.SetProcessDpiAwareness (Windows 8.1+)
        try:
            shcore = ctypes.windll.shcore
            if hasattr(shcore, "SetProcessDpiAwareness"):
                # 2 = PROCESS_PER_MONITOR_DPI_AWARE
                res = shcore.SetProcessDpiAwareness(2)
                if res == 0:
                    cls._dpi_initialized = True
                    logger.debug("[DisplayManager] Initialized Per-Monitor V1 DPI awareness.")
                    return True
        except Exception as e:
            logger.debug(f"[DisplayManager] SetProcessDpiAwareness V1 failed: {e}")

        # Fallback to user32.SetProcessDPIAware (Windows Vista+)
        try:
            user32 = ctypes.windll.user32
            if hasattr(user32, "SetProcessDPIAware"):
                user32.SetProcessDPIAware()
                cls._dpi_initialized = True
                logger.debug("[DisplayManager] Initialized System DPI awareness.")
                return True
        except Exception as e:
            logger.debug(f"[DisplayManager] SetProcessDPIAware failed: {e}")

        cls._dpi_initialized = True
        return False

    def get_virtual_screen_bounds(self) -> Rect:
        """Returns the bounding rectangle covering all active monitors combined."""
        if not IS_WINDOWS:
            return Rect(0, 0, 1920, 1080)

        user32 = ctypes.windll.user32
        # SM_XVIRTUALSCREEN = 76, SM_YVIRTUALSCREEN = 77
        # SM_CXVIRTUALSCREEN = 78, SM_CYVIRTUALSCREEN = 79
        x = user32.GetSystemMetrics(76)
        y = user32.GetSystemMetrics(77)
        w = user32.GetSystemMetrics(78)
        h = user32.GetSystemMetrics(79)

        if w == 0 or h == 0:
            # Fallback to primary screen metrics if virtual screen metrics are zero
            w = user32.GetSystemMetrics(0) # SM_CXSCREEN
            h = user32.GetSystemMetrics(1) # SM_CYSCREEN
            return Rect(0, 0, w, h)

        return Rect(x, y, x + w, y + h)

    def enumerate_monitors(self) -> List[MonitorInfo]:
        """Discovers all connected physical/virtual display monitors and their DPIs."""
        if not IS_WINDOWS:
            # Synthetic single monitor fallback for headless/non-Windows testing
            return [
                MonitorInfo(
                    index=0,
                    device_name="DISPLAY1",
                    is_primary=True,
                    bounds=Rect(0, 0, 1920, 1080),
                    work_area=Rect(0, 0, 1920, 1040),
                    dpi_x=96,
                    dpi_y=96,
                    scale_factor=1.0,
                )
            ]

        user32 = ctypes.windll.user32
        shcore = getattr(ctypes.windll, "shcore", None)

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        monitors_raw: List[int] = []

        def _enum_proc(hmonitor, hdc, lprect, lparam):
            monitors_raw.append(hmonitor)
            return True

        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_bool,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM
        )

        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_enum_proc), 0)

        results: List[MonitorInfo] = []
        for idx, hmon in enumerate(monitors_raw):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                continue

            bounds = Rect(
                info.rcMonitor.left,
                info.rcMonitor.top,
                info.rcMonitor.right,
                info.rcMonitor.bottom
            )
            work_area = Rect(
                info.rcWork.left,
                info.rcWork.top,
                info.rcWork.right,
                info.rcWork.bottom
            )
            is_primary = bool(info.dwFlags & 1)

            # Query DPI via GetDpiForMonitor (Windows 8.1+)
            dpi_x = 96
            dpi_y = 96
            if shcore and hasattr(shcore, "GetDpiForMonitor"):
                cx = ctypes.c_uint()
                cy = ctypes.c_uint()
                try:
                    if shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(cx), ctypes.byref(cy)) == 0:
                        dpi_x = cx.value
                        dpi_y = cy.value
                except Exception:
                    pass

            scale_factor = dpi_x / 96.0

            results.append(
                MonitorInfo(
                    index=idx,
                    device_name=str(info.szDevice),
                    is_primary=is_primary,
                    bounds=bounds,
                    work_area=work_area,
                    dpi_x=dpi_x,
                    dpi_y=dpi_y,
                    scale_factor=scale_factor,
                )
            )

        if not results:
            # Safe baseline if no monitors returned
            v_rect = self.get_virtual_screen_bounds()
            results.append(
                MonitorInfo(
                    index=0,
                    device_name="PRIMARY",
                    is_primary=True,
                    bounds=v_rect,
                    work_area=v_rect,
                    dpi_x=96,
                    dpi_y=96,
                    scale_factor=1.0,
                )
            )

        return results

    def get_primary_monitor(self) -> MonitorInfo:
        """Returns the primary display monitor."""
        monitors = self.enumerate_monitors()
        for m in monitors:
            if m.is_primary:
                return m
        return monitors[0]

    def monitor_from_point(self, x: int, y: int) -> Optional[MonitorInfo]:
        """Finds the monitor that contains the given virtual screen coordinates."""
        for m in self.enumerate_monitors():
            if m.bounds.contains(x, y):
                return m
        return self.get_primary_monitor()

    def monitor_from_rect(self, rect: Rect) -> Optional[MonitorInfo]:
        """Finds the monitor containing the center point of the given rectangle."""
        cx, cy = rect.center
        return self.monitor_from_point(cx, cy)
