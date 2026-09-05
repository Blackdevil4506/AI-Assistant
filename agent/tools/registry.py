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
    """
    def decorator(fn: Callable) -> Callable:
        register(ToolDef(
            name                  = name,
            description           = description,
            parameters            = parameters,
            func                  = fn,
            requires_confirmation = requires_confirmation,
            category              = category,
        ))
        return fn
    return decorator
