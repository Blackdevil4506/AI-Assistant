"""
jarvis/memory/types.py
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class LayerName(str, Enum):
    WORKING    = "working"
    SHORT_TERM = "short_term"
    LONG_TERM  = "long_term"
    EPISODIC   = "episodic"
    AGENT      = "agent"
    MISSION    = "mission"
    KNOWLEDGE  = "knowledge"


@dataclass
class MemoryChunk:
    content:    str
    source:     LayerName
    score:      float          = 1.0
    created_at: datetime       = field(default_factory=datetime.utcnow)
    metadata:   Dict[str, Any] = field(default_factory=dict)


@dataclass
class MemoryContext:
    recent_turns:    List[Dict[str, str]] = field(default_factory=list)
    relevant_facts:  List[str]            = field(default_factory=list)
    past_episodes:   List[str]            = field(default_factory=list)
    user_profile:    Dict[str, Any]       = field(default_factory=dict)
    active_missions: List[Dict[str, Any]] = field(default_factory=list)

    def to_prompt_block(self) -> str:
        parts: List[str] = []
        if self.relevant_facts:
            lines = "\n".join(f"  • {f}" for f in self.relevant_facts[:5])
            parts.append(f"Remembered facts:\n{lines}")
        if self.past_episodes:
            lines = "\n".join(f"  • {e}" for e in self.past_episodes[:3])
            parts.append(f"Past interactions:\n{lines}")
        if self.active_missions:
            lines = "\n".join(
                f"  • {m['title']} (step {m.get('step', 0)}/{m.get('total_steps', 1)})"
                for m in self.active_missions[:2]
            )
            parts.append(f"Active missions:\n{lines}")
        return "\n\n".join(parts)

    def is_empty(self) -> bool:
        return (
            not self.relevant_facts
            and not self.past_episodes
            and not self.active_missions
        )


class LongTermStorageAdapter(ABC):
    """
    Contract for any long-term persistence backend.
    Swap MySQL / ChromaDB / Neo4j by injecting a different implementation —
    MemoryManager and AgentCore never change.
    """

    @abstractmethod
    async def store(
        self,
        content: str,
        tags: List[str],
        metadata: Optional[Dict[str, Any]] = None
    ) -> str:
        """Persist a memory. Returns the assigned ID."""
        ...

    @abstractmethod
    async def retrieve(self, memory_id: str) -> Optional[Dict[str, Any]]:
        """Return one memory by ID, or None if not found."""
        ...

    @abstractmethod
    async def delete(self, memory_id: str) -> bool:
        """Remove or soft-delete a memory. Returns True on success."""
        ...

    @abstractmethod
    async def search(self, query: str, top_k: int = 5) -> List[MemoryChunk]:
        """Return memories relevant to query, ranked by score."""
        ...

    @abstractmethod
    async def health_check(self) -> bool:
        """True if the backend is reachable."""
        ...
