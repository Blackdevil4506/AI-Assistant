"""
jarvis/ui
─────────
J.A.R.V.I.S. Desktop UI, HUD supervision and Presence Module.
"""
from jarvis.ui.presence import (
    PresenceMode,
    InvocationClass,
    PresenceSnapshot,
    PresenceStateManager,
    presence_manager,
)
from jarvis.ui.hud_service import DesktopHUDService

__all__ = [
    "PresenceMode",
    "InvocationClass",
    "PresenceSnapshot",
    "PresenceStateManager",
    "presence_manager",
    "DesktopHUDService",
]
