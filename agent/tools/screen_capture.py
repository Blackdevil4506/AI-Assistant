"""
jarvis/agent/tools/screen_capture.py
Privacy-aware live screen capture tool for multimodal vision queries.
"""
from __future__ import annotations

import base64
import io
import logging
from typing import Any, Dict

from jarvis.agent.tools.registry import ToolResult

logger = logging.getLogger(__name__)


def capture_screen_base64(is_locked_fn=None) -> ToolResult:
    """Capture the primary screen as a base64 PNG, respecting workstation lock."""
    if is_locked_fn is not None and is_locked_fn():
        return ToolResult(
            status="denied",
            data="Screen capture blocked: workstation is locked.",
            error="Workstation locked",
        )

    try:
        from PIL import ImageGrab
        img = ImageGrab.grab()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return ToolResult(
            status="success",
            data=f"Captured screen ({img.width}x{img.height}).",
            images=[b64],
        )
    except Exception as exc:
        logger.warning(f"Screen capture failed: {exc}")
        return ToolResult(
            status="error",
            data=f"Screen capture failed: {exc}",
            error=str(exc),
        )
