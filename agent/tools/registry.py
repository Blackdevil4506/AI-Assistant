"""
jarvis/agent/tools/registry.py
───────────────────────────────
Central tool registry for the JARVIS agent.

Tools are registered with the @tool() decorator. The registry generates
OpenAI-compatible function schemas consumed by Groq and Mistral tool-calling APIs.

Usage:
    from jarvis.agent.tools.registry import tool

    @tool(
        name="launch_app",
        description="Launch an application on the Windows workstation.",
        parameters={
            "type": "object",
            "properties": {
                "app_name": {"type": "string", "description": "App name or executable"}
            },
            "required": ["app_name"],
        },
    )
    async def launch_app(app_name: str) -> str:
        ...
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.agent.ai.vision import AIImage

logger = logging.getLogger(__name__)


# ── Tool definition ───────────────────────────────────────────────────────────

from enum import Enum

class ToolStatus(Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    DENIED = "denied"
    INVALID_ARGUMENTS = "invalid_arguments"

@dataclass
class ToolResult:
    """Standardized output for all JARVIS tools."""
    status: ToolStatus
    data: str
    error: Optional[str] = None
    tool_name: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    images: Optional[List["AIImage"]] = None


    @property
    def success(self) -> bool:
        return self.status == ToolStatus.SUCCESS

    def __str__(self) -> str:
        return self.data


@dataclass
class ToolDef:
    name:                   str
    description:            str
    parameters:             dict          # JSON Schema object
    func:                   Callable
    requires_confirmation:  bool | Callable[[Dict[str, Any]], bool]  = False
    category:               str   = "general"
    timeout_s:              Optional[float] = None


# ── Global registry ───────────────────────────────────────────────────────────

_REGISTRY: Dict[str, ToolDef] = {}


def register(td: ToolDef) -> None:
    if td.name in _REGISTRY:
        logger.warning(f"Tool '{td.name}' is being re-registered — overwriting.")
    _REGISTRY[td.name] = td
    logger.debug(f"Tool registered: {td.name}")


def get(name: str) -> Optional[ToolDef]:
    return _REGISTRY.get(name)


def all_tools() -> List[ToolDef]:
    return list(_REGISTRY.values())


CANONICAL_TOOL_NAMES: tuple[str, ...] = (
    "append_file", "browser_click", "browser_close", "browser_detect",
    "browser_download", "browser_extract", "browser_inspect", "browser_navigate",
    "browser_scroll", "browser_select", "browser_type", "cancel_mission",
    "click_ui_target", "close_window", "comm_archive", "comm_delete_message",
    "comm_draft_message", "comm_get_capability_matrix", "comm_get_thread",
    "comm_list_messages", "comm_mark_read", "comm_reply", "comm_resolve_contact",
    "comm_search", "comm_send_message", "comm_summarize", "delete_file",
    "fetch_page", "find_files", "find_ui_target", "forget_fact",
    "get_connected_devices", "get_daily_briefing", "get_datetime",
    "get_focused_window", "get_mission_progress", "get_mission_status",
    "get_monitor_info", "get_proactivity_status", "get_screen_context",
    "get_system_info", "get_system_power_status", "inspect_audio_endpoints",
    "inspect_window_controls", "kill_process", "launch_app",
    "list_active_missions", "list_directory", "list_processes", "list_windows",
    "mouse_move", "open_url", "pause_mission", "read_file", "remember_fact",
    "resume_mission", "run_command", "search_memories", "send_hotkey",
    "set_activity_context", "set_ui_target_value", "set_volume",
    "take_screenshot", "type_text", "update_user_preference", "web_search",
    "write_file",
)


def canonical_tools() -> List[ToolDef]:
    """Return only the canonical tools registered in the runtime."""
    return [td for td in _REGISTRY.values() if td.name in CANONICAL_TOOL_NAMES]


def get_schemas() -> List[dict]:
    """
    Return tool schemas in the OpenAI / Groq function-calling format.

        [
          {
            "type": "function",
            "function": {
              "name": "launch_app",
              "description": "...",
              "parameters": { ... }
            }
          },
          ...
        ]
    """
    return [
        {
            "type": "function",
            "function": {
                "name": td.name,
                "description": td.description,
                "parameters": td.parameters,
            },
        }
        for td in _REGISTRY.values()
    ]


# ── Registration decorator ────────────────────────────────────────────────────

def tool(
    name:                   str,
    description:            str,
    parameters:             dict,
    requires_confirmation:  bool = False,
    category:               str  = "general",
    timeout_s:              Optional[float] = None,
) -> Callable:
    """
    Decorator that registers an async function as a JARVIS tool.

    Args:
        name:                  Tool name used by the LLM (snake_case).
        description:           Clear description for the LLM to decide when to call.
        parameters:            JSON Schema for the function arguments.
        requires_confirmation: If True, the dispatcher will pause and ask the user
                                before executing (surfaced as a WebSocket event).
        category:              Logical grouping: system | files | web | memory | ...
        timeout_s:             Optional per-tool execution timeout in seconds.
    """
    def decorator(fn: Callable) -> Callable:
        register(ToolDef(
            name                  = name,
            description           = description,
            parameters            = parameters,
            func                  = fn,
            requires_confirmation = requires_confirmation,
            category              = category,
            timeout_s             = timeout_s,
        ))
        return fn
    return decorator
