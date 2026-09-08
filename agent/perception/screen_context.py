"""
jarvis/agent/perception/screen_context.py
─────────────────────────────────────────
Structured Screen Context Synthesizer for "What am I looking at?".

Provides:
- Compact, LLM-ready summary (< 500 estimated tokens) of the active desktop state
- Structured capture of:
    1. Focused application & window title
    2. Active monitor geometry & DPI scale
    3. Primary interactive UIA controls (Buttons, Text, Edits, Menus)
    4. Optional foreground-cropped visual fallback (AIImage)
- Zero continuous polling; executed strictly on-demand.

Zero synthetic inputs. Zero active mouse/keyboard manipulation. Purely observational.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import io
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from jarvis.agent.perception.uia_inspector import UIAInspector, UINode
from jarvis.runtime.display_manager import DisplayManager, MonitorInfo, Rect
from jarvis.runtime.window_manager import WindowInfo, WindowManager

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScreenContext:
    """Compact summary of the current desktop and focused window state."""
    focused_window: Optional[WindowInfo]
    active_monitor: Optional[MonitorInfo]
    interactive_nodes: List[UINode]
    total_visible_windows: int
    summary_text: str
    observed_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "focused_window": self.focused_window.to_dict() if self.focused_window else None,
            "active_monitor": self.active_monitor.to_dict() if self.active_monitor else None,
            "interactive_controls": [n.to_dict() for n in self.interactive_nodes],
            "total_visible_windows": self.total_visible_windows,
            "summary_text": self.summary_text,
            "observed_at": self.observed_at,
        }


class ScreenContextSynthesizer:
    """
    Synthesizes active screen context on-demand for AgentCore and multimodal LLM queries.
    """

    def __init__(
        self,
        window_manager: Optional[WindowManager] = None,
        display_manager: Optional[DisplayManager] = None,
        uia_inspector: Optional[UIAInspector] = None,
    ) -> None:
        self.win_mgr = window_manager or WindowManager()
        self.disp_mgr = display_manager or DisplayManager()
        self.uia_insp = uia_inspector or UIAInspector(default_timeout_s=2.0, max_nodes=50)

    def capture_context(self, include_image: bool = False, max_controls: int = 15) -> Tuple[ScreenContext, Optional[Any]]:
        """
        Captures structured screen context.
        Returns: (ScreenContext, optional AIImage cropped to foreground window)
        """
        visible_windows = self.win_mgr.enumerate_windows(include_cloaked=False)
        total_visible = len(visible_windows)

        fg_hwnd = self.win_mgr.get_foreground_hwnd()
        fg_win = self.win_mgr.get_window_info(fg_hwnd) if fg_hwnd else None

        active_mon = None
        interactive_nodes: List[UINode] = []

        if fg_win:
            active_mon = self.disp_mgr.monitor_from_rect(fg_win.bounds)
            # Query UIA nodes under focused window
            raw_nodes = self.uia_insp.inspect_hwnd_tree(fg_win.hwnd, max_depth=3)
            # Filter to prominent interactive controls or text with non-empty names
            for node in raw_nodes:
                if node.name.strip() and not node.is_offscreen:
                    if node.control_type in ("Button", "Edit", "MenuItem", "TabItem", "Text", "Hyperlink", "ComboBox"):
                        interactive_nodes.append(node)
                        if len(interactive_nodes) >= max_controls:
                            break

        # Synthesize concise text summary
        lines = ["[SCREEN CONTEXT]"]
        if fg_win:
            lines.append(f"Focused Application: {fg_win.process_name} ({fg_win.title})")
            lines.append(f"Window Geometry: {fg_win.bounds.width}x{fg_win.bounds.height} at ({fg_win.bounds.left}, {fg_win.bounds.top})")
            if active_mon:
                lines.append(f"Monitor: {active_mon.device_name} (DPI {active_mon.dpi_x}x{active_mon.dpi_y}, Scale {active_mon.scale_factor:.2f})")
            if interactive_nodes:
                lines.append("Key Controls:")
                for n in interactive_nodes[:10]:
                    lines.append(f"  - [{n.control_type}] \"{n.name}\"")
        else:
            lines.append("No user application currently in foreground.")

        lines.append(f"Active Top-Level Windows: {total_visible}")
        summary_text = "\n".join(lines)

        ai_image = None
        if include_image and fg_win and fg_win.bounds.width > 0 and fg_win.bounds.height > 0:
            try:
                import PIL.ImageGrab as ImageGrab
                from jarvis.agent.ai.vision import VisionPreprocessor
                # Crop screenshot to foreground window bounds
                box = (fg_win.bounds.left, fg_win.bounds.top, fg_win.bounds.right, fg_win.bounds.bottom)
                crop_img = ImageGrab.grab(bbox=box)
                ai_image = VisionPreprocessor.preprocess(crop_img, mime_type="image/png")
            except Exception as e:
                logger.debug(f"[ScreenContext] Image crop capture failed: {e}")

        context = ScreenContext(
            focused_window=fg_win,
            active_monitor=active_mon,
            interactive_nodes=interactive_nodes,
            total_visible_windows=total_visible,
            summary_text=summary_text,
        )

        return context, ai_image
