"""
jarvis/agent/tools/memory.py
"""
import logging
from typing import Optional, List, Dict, Any

from jarvis.agent.tools.registry import tool, ToolResult, ToolStatus
from jarvis.memory.types import MemoryProvenance, MemoryPrivacyLevel

logger = logging.getLogger(__name__)

_manager = None

def configure_memory_tools(manager) -> None:
    """Inject the MemoryManager instance to allow tools to interact with persistent memory."""
    global _manager
    _manager = manager


@tool(
    name="remember_fact",
    description="Persist an important fact, instruction, or preference into long-term memory with authenticated explicit user intent.",
    parameters={
        "type": "object",
        "properties": {
            "content": {
                "type": "string",
                "description": "The durable fact or preference to remember. Must be context-resolved without secrets or credentials."
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of string tags for categorization (e.g. 'preference', 'project_jarvis')."
            },
            "importance": {
                "type": "integer",
                "description": "Importance score from 1 to 10 (10 being most important).",
                "default": 5
            },
            "privacy_level": {
                "type": "string",
                "enum": ["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"],
                "description": "Privacy classification of the stored fact. Defaults to INTERNAL.",
                "default": "INTERNAL"
            }
        },
        "required": ["content"]
    },
    requires_confirmation=False,
    category="memory"
)
async def remember_fact(
    content: str,
    tags: Optional[List[str]] = None,
    importance: int = 5,
    privacy_level: str = "INTERNAL",
) -> ToolResult:
    if not _manager:
        logger.warning("MemoryManager not configured for memory tools.")
        return ToolResult(status=ToolStatus.FAILURE, data="Failed: MemoryManager not available.")

    tags = tags or []
    metadata = {"importance": importance}

    try:
        priv = MemoryPrivacyLevel(privacy_level.upper())
    except ValueError:
        priv = MemoryPrivacyLevel.INTERNAL

    # Explicit user memory tool always carries USER_EXPLICIT provenance
    memory_id = await _manager.remember(
        content=content,
        tags=tags,
        metadata=metadata,
        provenance=MemoryProvenance.USER_EXPLICIT,
        privacy_level=priv,
    )

    if memory_id:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Fact remembered successfully (ID: {memory_id}).")
    else:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="Failed to remember fact: Content was rejected by security scanner, anti-resurrection policy, or storage backend."
        )


@tool(
    name="search_memories",
    description="Search persistent long-term memories using hybrid semantic and metadata filtering.",
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Natural language query or keywords to search for."
            },
            "top_k": {
                "type": "integer",
                "description": "Maximum number of memories to return (1-20).",
                "default": 5
            },
            "privacy_level": {
                "type": "string",
                "enum": ["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"],
                "description": "Optional maximum privacy level filter."
            }
        },
        "required": ["query"]
    },
    requires_confirmation=False,
    category="memory"
)
async def search_memories(
    query: str,
    top_k: int = 5,
    privacy_level: Optional[str] = None,
) -> ToolResult:
    if not _manager:
        return ToolResult(status=ToolStatus.FAILURE, data="Failed: MemoryManager not available.")

    bounded_k = max(1, min(20, top_k))
    filter_meta: Dict[str, Any] = {}
    if privacy_level:
        filter_meta["privacy_level"] = privacy_level.upper()

    chunks = await _manager.search(
        query=query,
        top_k=bounded_k,
        filter_metadata=filter_meta if filter_meta else None,
        active_only=True,
    )

    if not chunks:
        return ToolResult(status=ToolStatus.SUCCESS, data="No matching memories found.")

    results = []
    for c in chunks:
        results.append({
            "id": c.memory_id,
            "content": c.content,
            "score": round(c.score, 3),
            "provenance": c.provenance.value if hasattr(c.provenance, "value") else str(c.provenance),
            "privacy": c.privacy_level.value if hasattr(c.privacy_level, "value") else str(c.privacy_level),
        })

    return ToolResult(status=ToolStatus.SUCCESS, data=results)


@tool(
    name="forget_fact",
    description="Authoritatively delete or soft-tombstone a memory, ensuring it is excluded from retrieval and anti-resurrected during distillation.",
    parameters={
        "type": "object",
        "properties": {
            "memory_id": {
                "type": "string",
                "description": "The exact ID of the memory to forget."
            },
            "content_pattern": {
                "type": "string",
                "description": "Optional keyword pattern to match and forget if memory_id is unknown."
            }
        }
    },
    requires_confirmation=False,
    category="memory"
)
async def forget_fact(
    memory_id: Optional[str] = None,
    content_pattern: Optional[str] = None,
) -> ToolResult:
    if not _manager:
        return ToolResult(status=ToolStatus.FAILURE, data="Failed: MemoryManager not available.")

    if memory_id:
        res = await _manager.forget(memory_id)
        if res == "deleted":
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Memory {memory_id} forgotten and tombstoned successfully.")
        return ToolResult(status=ToolStatus.FAILURE, data=f"Memory {memory_id} not found.")

    if content_pattern:
        count = await _manager.forget_matching(content_pattern)
        if count > 0:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Successfully forgot and tombstoned {count} matching memories.")
        return ToolResult(status=ToolStatus.SUCCESS, data=f"No active memories found matching '{content_pattern}'.")

    return ToolResult(status=ToolStatus.FAILURE, data="Must provide either memory_id or content_pattern.")


@tool(
    name="update_user_preference",
    description="Update a canonical user preference key (e.g., 'coding_language', 'theme', 'editor').",
    parameters={
        "type": "object",
        "properties": {
            "key": {
                "type": "string",
                "description": "The canonical preference name (e.g. 'dark_mode', 'editor', 'language')."
            },
            "value": {
                "type": "string",
                "description": "The preference value to set."
            }
        },
        "required": ["key", "value"]
    },
    requires_confirmation=False,
    category="memory"
)
async def update_user_preference(key: str, value: str) -> ToolResult:
    if not _manager:
        return ToolResult(status=ToolStatus.FAILURE, data="Failed: MemoryManager not available.")

    mem_id = await _manager.update_user_preference(
        key=key,
        value=value,
        provenance=MemoryProvenance.USER_EXPLICIT,
    )
    if mem_id:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"User preference '{key}' set to '{value}' (ID: {mem_id}).")
    return ToolResult(status=ToolStatus.FAILURE, data=f"Failed to set user preference '{key}'.")

