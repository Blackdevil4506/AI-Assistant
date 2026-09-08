"""
jarvis/agent/action/input_controller.py
───────────────────────────────────────
Windows User-Mode SendInput Controller with Strict Input Ownership.

Implements:
- 64-bit Windows INPUT, MOUSEINPUT, KEYBDINPUT, HARDWAREINPUT ctypes structs.
- Thread-safe InputOwnershipLedger:
    CRITICAL INVARIANT: JARVIS tracks every key and mouse button it explicitly
    depresses. JARVIS may release ONLY keys and buttons that JARVIS itself owns.
    NEVER uses GetAsyncKeyState() to blindly release all modifiers or buttons.
- Every synthetic INPUT carries a stable JARVIS signature (0x4A415256 = 'JARV')
  in dwExtraInfo for provenance disambiguation.
- Mouse movement, left/right/middle click, double click, mouse drag with
  virtual desktop coordinate normalization.
- Unicode keyboard typing and virtual-key hotkeys with symmetrical down/up.
- Cancellation and targeted emergency_release() guaranteeing zero stuck inputs.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import logging
import sys
import threading
import time
from typing import List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# ── Stable JARVIS Input Signature ─────────────────────────────────────────────
# Injected into dwExtraInfo for all synthetic mouse and keyboard inputs
JARVIS_INPUT_SIGNATURE = 0x4A415256  # ASCII for 'JARV' (1245794902)

# ── Windows SendInput Constants ───────────────────────────────────────────────
INPUT_MOUSE    = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

# Mouse flags
MOUSEEVENTF_MOVE        = 0x0001
MOUSEEVENTF_LEFTDOWN    = 0x0002
MOUSEEVENTF_LEFTUP      = 0x0004
MOUSEEVENTF_RIGHTDOWN   = 0x0008
MOUSEEVENTF_RIGHTUP     = 0x0010
MOUSEEVENTF_MIDDLEDOWN  = 0x0020
MOUSEEVENTF_MIDDLEUP    = 0x0040
MOUSEEVENTF_ABSOLUTE    = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

# Keyboard flags
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP       = 0x0002
KEYEVENTF_UNICODE     = 0x0004
KEYEVENTF_SCANCODE    = 0x0008

# Standard Virtual Key Codes
VK_SHIFT   = 0x10
VK_CONTROL = 0x11
VK_MENU    = 0x12  # Alt
VK_LWIN    = 0x5B
VK_RWIN    = 0x5C
VK_ESCAPE  = 0x1B
VK_RETURN  = 0x0D
VK_SPACE   = 0x20
VK_TAB     = 0x09
VK_BACK    = 0x08

# Named mapping for hotkeys
KEY_NAME_TO_VK = {
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "shift": VK_SHIFT,
    "alt": VK_MENU,
    "win": VK_LWIN,
    "windows": VK_LWIN,
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
    "enter": VK_RETURN,
    "return": VK_RETURN,
    "tab": VK_TAB,
    "space": VK_SPACE,
    "backspace": VK_BACK,
}
for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    KEY_NAME_TO_VK[c.lower()] = ord(c)
for i in range(1, 13):
    KEY_NAME_TO_VK[f"f{i}"] = 0x6F + i  # VK_F1 = 0x70


# ── Windows ctypes Structures (64-bit safe) ───────────────────────────────────

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

if IS_WINDOWS:
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("u", _INPUT_UNION),
        ]
else:
    # Stub structures for non-windows testing/syntax validation
    class INPUT:  # type: ignore
        pass


# ── Input Ownership Ledger ────────────────────────────────────────────────────

@dataclass
class InputOwnershipLedger:
    """
    Thread-safe ledger strictly tracking inputs depressed by JARVIS.
    JARVIS may release ONLY keys and buttons registered here.
    """
    owned_pressed_keys: Set[int] = field(default_factory=set)
    owned_pressed_mouse_buttons: Set[int] = field(default_factory=set)
    active_sequence_id: Optional[str] = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def register_key_down(self, vk: int) -> None:
        with self._lock:
            self.owned_pressed_keys.add(vk)

    def deregister_key_up(self, vk: int) -> None:
        with self._lock:
            self.owned_pressed_keys.discard(vk)

    def register_mouse_down(self, button_flag: int) -> None:
        with self._lock:
            self.owned_pressed_mouse_buttons.add(button_flag)

    def deregister_mouse_up(self, button_flag: int) -> None:
        with self._lock:
            self.owned_pressed_mouse_buttons.discard(button_flag)

    def get_owned_keys(self) -> Set[int]:
        with self._lock:
            return set(self.owned_pressed_keys)

    def get_owned_mouse_buttons(self) -> Set[int]:
        with self._lock:
            return set(self.owned_pressed_mouse_buttons)

    def clear(self) -> None:
        with self._lock:
            self.owned_pressed_keys.clear()
            self.owned_pressed_mouse_buttons.clear()
            self.active_sequence_id = None


# ── Windows Input Controller ──────────────────────────────────────────────────

class WindowsInputController:
    """
    Direct Windows user-mode input controller with guaranteed symmetrical release.
    """

    def __init__(self, ledger: Optional[InputOwnershipLedger] = None) -> None:
        self.ledger = ledger or InputOwnershipLedger()
        self._send_input_fn = None
        if IS_WINDOWS:
            self._user32 = ctypes.windll.user32
            self._send_input_fn = self._user32.SendInput
            self._send_input_fn.argtypes = [
                wintypes.UINT,
                ctypes.POINTER(INPUT),
                ctypes.c_int,
            ]
            self._send_input_fn.restype = wintypes.UINT

    def _raw_send_input(self, inputs: List[INPUT]) -> int:
        """Invokes Win32 SendInput with ctypes array."""
        if not IS_WINDOWS or not self._send_input_fn or not inputs:
            return len(inputs)
        n = len(inputs)
        arr = (INPUT * n)(*inputs)
        sent = self._send_input_fn(n, arr, ctypes.sizeof(INPUT))
        return sent

    # ── Emergency Release ─────────────────────────────────────────────────────

    def emergency_release(self) -> Tuple[int, int]:
        """
        Releases ONLY currently owned JARVIS inputs.
        Guarantees:
        - NEVER calls GetAsyncKeyState()
        - NEVER releases user's physically held keys (e.g. Shift)
        - Clears stuck keys if a sequence was interrupted or cancelled
        Returns (released_keys_count, released_buttons_count).
        """
        owned_keys = self.ledger.get_owned_keys()
        owned_buttons = self.ledger.get_owned_mouse_buttons()

        released_k = 0
        released_b = 0

        # Release mouse buttons
        for btn in list(owned_buttons):
            up_flag = 0
            if btn == MOUSEEVENTF_LEFTDOWN:
                up_flag = MOUSEEVENTF_LEFTUP
            elif btn == MOUSEEVENTF_RIGHTDOWN:
                up_flag = MOUSEEVENTF_RIGHTUP
            elif btn == MOUSEEVENTF_MIDDLEDOWN:
                up_flag = MOUSEEVENTF_MIDDLEUP

            if up_flag:
                inp = self._make_mouse_input(0, 0, up_flag, is_absolute=False)
                if self._raw_send_input([inp]) > 0:
                    released_b += 1
            self.ledger.deregister_mouse_up(btn)

        # Release keyboard keys
        for vk in list(owned_keys):
            inp = self._make_keyboard_input(vk=vk, is_down=False)
            if self._raw_send_input([inp]) > 0:
                released_k += 1
            self.ledger.deregister_key_up(vk)

        self.ledger.clear()
        if released_k > 0 or released_b > 0:
            logger.info(f"[WindowsInputController] Emergency release completed: {released_k} keys, {released_b} buttons.")
        return released_k, released_b

    # ── Input Structure Builders ──────────────────────────────────────────────

    @staticmethod
    def _make_mouse_input(dx: int, dy: int, flags: int, data: int = 0, is_absolute: bool = False) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        if is_absolute:
            flags |= (MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)
        inp.u.mi.dx = dx
        inp.u.mi.dy = dy
        inp.u.mi.mouseData = data
        inp.u.mi.dwFlags = flags
        inp.u.mi.time = 0
        inp.u.mi.dwExtraInfo = JARVIS_INPUT_SIGNATURE
        return inp

    @staticmethod
    def _make_keyboard_input(vk: int = 0, scan: int = 0, is_down: bool = True, is_unicode: bool = False) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        flags = 0
        if not is_down:
            flags |= KEYEVENTF_KEYUP
        if is_unicode:
            flags |= KEYEVENTF_UNICODE

        inp.u.ki.wVk = 0 if is_unicode else vk
        inp.u.ki.wScan = scan if is_unicode else 0
        inp.u.ki.dwFlags = flags
        inp.u.ki.time = 0
        inp.u.ki.dwExtraInfo = JARVIS_INPUT_SIGNATURE
        return inp

    # ── Mouse Operations ──────────────────────────────────────────────────────

    @staticmethod
    def _normalize_coordinates(x: int, y: int) -> Tuple[int, int]:
        """
        Normalizes physical screen pixel coordinates across virtual desktop to [0..65535].
        Handles multi-monitor setups and negative origins correctly.
        """
        if not IS_WINDOWS:
            return x, y
        user32 = ctypes.windll.user32
        SM_XVIRTUALSCREEN = 76
        SM_YVIRTUALSCREEN = 77
        SM_CXVIRTUALSCREEN = 78
        SM_CYVIRTUALSCREEN = 79

        v_left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        v_top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        v_width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        v_height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)

        if v_width <= 1 or v_height <= 1:
            return x, y

        norm_x = int(((x - v_left) * 65535) / (v_width - 1))
        norm_y = int(((y - v_top) * 65535) / (v_height - 1))
        return norm_x, norm_y

    def move_mouse(self, x: int, y: int) -> bool:
        """Moves mouse cursor to absolute physical pixel position (x, y)."""
        nx, ny = self._normalize_coordinates(x, y)
        inp = self._make_mouse_input(nx, ny, MOUSEEVENTF_MOVE, is_absolute=True)
        return self._raw_send_input([inp]) > 0

    def mouse_down(self, button: str = "left") -> bool:
        """Depresses a mouse button and registers ownership."""
        btn_map = {
            "left": MOUSEEVENTF_LEFTDOWN,
            "right": MOUSEEVENTF_RIGHTDOWN,
            "middle": MOUSEEVENTF_MIDDLEDOWN,
        }
        flag = btn_map.get(button.lower(), MOUSEEVENTF_LEFTDOWN)
        self.ledger.register_mouse_down(flag)
        inp = self._make_mouse_input(0, 0, flag, is_absolute=False)
        sent = self._raw_send_input([inp])
        if sent == 0:
            self.ledger.deregister_mouse_up(flag)
            return False
        return True

    def mouse_up(self, button: str = "left") -> bool:
        """Releases a mouse button and removes ownership."""
        down_map = {
            "left": MOUSEEVENTF_LEFTDOWN,
            "right": MOUSEEVENTF_RIGHTDOWN,
            "middle": MOUSEEVENTF_MIDDLEDOWN,
        }
        up_map = {
            "left": MOUSEEVENTF_LEFTUP,
            "right": MOUSEEVENTF_RIGHTUP,
            "middle": MOUSEEVENTF_MIDDLEUP,
        }
        down_flag = down_map.get(button.lower(), MOUSEEVENTF_LEFTDOWN)
        up_flag = up_map.get(button.lower(), MOUSEEVENTF_LEFTUP)

        inp = self._make_mouse_input(0, 0, up_flag, is_absolute=False)
        sent = self._raw_send_input([inp])
        self.ledger.deregister_mouse_up(down_flag)
        return sent > 0

    def click(self, x: Optional[int] = None, y: Optional[int] = None, button: str = "left", delay_ms: int = 25) -> bool:
        """Clicks specified mouse button with small settle delay between down and up."""
        if x is not None and y is not None:
            if not self.move_mouse(x, y):
                return False
            time.sleep(0.01)

        if not self.mouse_down(button):
            return False
        time.sleep(delay_ms / 1000.0)
        return self.mouse_up(button)

    def double_click(self, x: Optional[int] = None, y: Optional[int] = None, button: str = "left") -> bool:
        """Performs a standard double-click."""
        if not self.click(x, y, button=button, delay_ms=20):
            return False
        time.sleep(0.05)
        return self.click(button=button, delay_ms=20)

    def drag(self, start_x: int, start_y: int, end_x: int, end_y: int, steps: int = 5) -> bool:
        """Performs a controlled mouse drag from (start_x, start_y) to (end_x, end_y)."""
        if not self.move_mouse(start_x, start_y):
            return False
        time.sleep(0.02)
        if not self.mouse_down("left"):
            return False
        try:
            for i in range(1, steps + 1):
                cur_x = int(start_x + (end_x - start_x) * (i / steps))
                cur_y = int(start_y + (end_y - start_y) * (i / steps))
                self.move_mouse(cur_x, cur_y)
                time.sleep(0.015)
            return True
        finally:
            self.mouse_up("left")

    # ── Keyboard Operations ───────────────────────────────────────────────────

    def key_down(self, vk: int) -> bool:
        """Depresses virtual key vk and records in ownership ledger."""
        self.ledger.register_key_down(vk)
        inp = self._make_keyboard_input(vk=vk, is_down=True)
        sent = self._raw_send_input([inp])
        if sent == 0:
            self.ledger.deregister_key_up(vk)
            return False
        return True

    def key_up(self, vk: int) -> bool:
        """Releases virtual key vk and removes from ownership ledger."""
        inp = self._make_keyboard_input(vk=vk, is_down=False)
        sent = self._raw_send_input([inp])
        self.ledger.deregister_key_up(vk)
        return sent > 0

    def send_hotkey(self, keys: List[str], settle_ms: int = 30) -> bool:
        """
        Executes a hotkey sequence (e.g. ['ctrl', 's']).
        Depresses modifiers in order, taps final key, releases modifiers in reverse.
        Guarantees symmetrical release if an exception or cancellation occurs.
        """
        vks: List[int] = []
        for k in keys:
            norm = k.strip().lower()
            vk = KEY_NAME_TO_VK.get(norm)
            if vk is None and len(norm) == 1:
                vk = ord(norm.upper())
            if vk is None:
                logger.warning(f"[WindowsInputController] Unknown key in hotkey: {k}")
                return False
            vks.append(vk)

        if not vks:
            return False

        depressed_vks: List[int] = []
        try:
            # Depress keys in sequence
            for vk in vks:
                if not self.key_down(vk):
                    return False
                depressed_vks.append(vk)
                time.sleep(0.01)

            time.sleep(settle_ms / 1000.0)
            return True
        finally:
            # Release all depressed keys in reverse order
            for vk in reversed(depressed_vks):
                self.key_up(vk)
                time.sleep(0.005)

    def type_unicode_text(self, text: str, char_delay_ms: int = 15, cancel_event: Optional[threading.Event] = None) -> bool:
        """
        Types a Unicode string sequentially using KEYEVENTF_UNICODE.
        Supports mid-stream cancellation without leaving keys depressed.
        """
        for ch in text:
            if cancel_event and cancel_event.is_set():
                logger.info("[WindowsInputController] type_unicode_text cancelled by event.")
                return False

            code = ord(ch)
            down = self._make_keyboard_input(scan=code, is_down=True, is_unicode=True)
            up = self._make_keyboard_input(scan=code, is_down=False, is_unicode=True)

            # Send Down + Up pair
            sent = self._raw_send_input([down, up])
            if sent < 2:
                return False
            if char_delay_ms > 0:
                time.sleep(char_delay_ms / 1000.0)
        return True
