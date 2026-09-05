"""
jarvis/agent/tools/memory.py
"""
import logging
from typing import Optional, List, Dict, Any

from jarvis.agent.tools.registry import tool, ToolResult, ToolStatus

logger = logging.getLogger(__name__)

_manager = None

def configure_memory_tools(manager) -> None:
    """Inject the MemoryManager instance to allow tools to persist facts."""
    global _manager
    _manager = manager


@tool(
    name="remember_fact",
    description="Persist an important fact or instruction into long-term memory. Use this when the user asks you to remember something, or when they tell you a fact that will be useful in the future.",
    parameters={
        "type": "object",
        "properties": {
            "content": {
                "type": "string",
                "description": "The fact to remember. Write it clearly and fully context-resolved."
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of string tags for categorization (e.g., 'preference', 'project_jarvis')."
            },
            "importance": {
                "type": "integer",
                "description": "Importance score from 1 to 10 (10 being most important).",
                "default": 5
            }
        },
        "required": ["content"]
    },
    requires_confirmation=False,
    category="memory"
)
async def remember_fact(content: str, tags: Optional[List[str]] = None, importance: int = 5) -> ToolResult:
    if not _manager:
        logger.warning("MemoryManager not configured for memory tools.")
        return ToolResult(status=ToolStatus.FAILURE, data="Failed: MemoryManager not available.")
    
    tags = tags or []
    metadata = {"importance": importance}
    
    # remember() will pass content, tags, metadata to long_term adapter
    memory_id = await _manager.remember(content, tags=tags, metadata=metadata)
    
    if memory_id:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Fact remembered successfully (ID: {memory_id}).")
    else:
        return ToolResult(status=ToolStatus.FAILURE, data="Failed to remember fact.")
