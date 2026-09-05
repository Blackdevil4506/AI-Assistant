"""
jarvis/memory/manager.py
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from jarvis.memory.types import (
    LongTermStorageAdapter,
    MemoryChunk,
    MemoryContext,
)
from jarvis.memory.layers.working    import WorkingMemory
from jarvis.memory.layers.short_term import ShortTermMemory
from jarvis.memory.layers.episodic   import EpisodicMemory

logger = logging.getLogger(__name__)


# ── Default no-op adapter ─────────────────────────────────────────────────────

class NullLongTermAdapter(LongTermStorageAdapter):
    """
    No-op backend used when no real adapter is injected.
    remember() / forget() / search() are callable but do not persist.
    Replace by passing a real adapter to MemoryManager(long_term=...).
    """

    async def store(
        self,
        content: str,
        tags: List[str],
        metadata: Optional[Dict[str, Any]] = None
    ) -> str:
        return ""

    async def retrieve(self, memory_id: str) -> Optional[Dict[str, Any]]:
        return None

    async def delete(self, memory_id: str) -> bool:
        return False

    async def search(self, query: str, top_k: int = 5) -> List[MemoryChunk]:
        return []

    async def health_check(self) -> bool:
        return True


# ── MemoryManager ─────────────────────────────────────────────────────────────

class MemoryManager:
    """
    Single entry point for all memory operations.
    AgentCore imports only this class — never individual layers.

    Args:
        store_dir:    Directory for episodic JSON log.
                      Defaults to <project_root>/data/memory.
        long_term:    LongTermStorageAdapter backend.
                      Defaults to NullLongTermAdapter (no-op).
        max_turns:    Short-term conversation window size in exchanges.
        token_budget: Token cap for short-term context.
    """

    def __init__(
        self,
        store_dir:    Optional[Path]               = None,
        long_term:    Optional[LongTermStorageAdapter] = None,
        max_turns:    int                           = 10,
        token_budget: int                           = 8_000,
    ) -> None:
        _dir = store_dir or _default_store_dir()
        _dir.mkdir(parents=True, exist_ok=True)

        self._working   = WorkingMemory()
        self._short     = ShortTermMemory(max_turns=max_turns, token_budget=token_budget)
        self._episodic  = EpisodicMemory(_dir / "episodes.json")
        self._long_term = long_term or NullLongTermAdapter()

        logger.info(
            f"MemoryManager ready | "
            f"backend={type(self._long_term).__name__} "
            f"store={_dir}"
        )

    # ── Turn lifecycle ────────────────────────────────────────────────────────

    async def on_turn_start(self, user_text: str) -> None:
        self._working.set("input", user_text)
        self._working.set("turn_start", time.monotonic())

    async def on_turn_end(
        self,
        user_text:  str,
        response:   str,
        tools_used: List[str],
    ) -> None:
        self._short.add("user",      user_text)
        self._short.add("assistant", response)
        self._episodic.log_turn(user_text, response, tools_used)
        self._working.clear()

    # ── Context retrieval ─────────────────────────────────────────────────────

    async def get_context(self, query: str) -> MemoryContext:
        """
        Returns a MemoryContext for the current query.

        recent_turns   → ShortTermMemory   (last 10 messages, pre-current turn)
        relevant_facts → LongTermAdapter   (adapter.search; empty with NullAdapter)
        past_episodes  → EpisodicMemory    (keyword recall, last 7 days)
        user_profile   → empty until KnowledgeGraph is wired in
        active_missions→ empty until MissionMemory is wired in
        """
        recent   = self._short.get_recent(10)
        facts    = await self._long_term.search(query, top_k=5)
        episodes = self._episodic.recall(query, days_back=7, top_k=3)

        return MemoryContext(
            recent_turns    = recent,
            relevant_facts  = [c.content for c in facts],
            past_episodes   = [c.content for c in episodes],
            user_profile    = {},
            active_missions = [],
        )

    # ── Long-term interface ───────────────────────────────────────────────────

    async def remember(
        self,
        content: str,
        tags:    Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        # Pass metadata through to adapter
        return await self._long_term.store(content, tags or [], metadata=metadata)

    async def forget(
        self,
        memory_id: str,
    ) -> Literal["deleted", "not_found"]:
        deleted = await self._long_term.delete(memory_id)
        return "deleted" if deleted else "not_found"

    async def search(
        self,
        query: str,
        top_k: int = 5,
        filter_metadata: Optional[Dict[str, Any]] = None,
    ) -> List[MemoryChunk]:
        return await self._long_term.search(query, top_k=top_k, filter_metadata=filter_metadata)

    # ── Health / status ───────────────────────────────────────────────────────

    async def health(self) -> Dict[str, Any]:
        lt_ok = await self._long_term.health_check()
        return {
            "working_keys":      len(self._working),
            "short_term_turns":  len(self._short) // 2,
            "short_term_tokens": self._short.token_count(),
            "episodes_stored":   self._episodic.episode_count(),
            "long_term_backend": type(self._long_term).__name__,
            "long_term_healthy": lt_ok,
        }

    def status(self) -> Dict[str, Any]:
        return {
            "working_keys":      len(self._working),
            "short_term_turns":  len(self._short) // 2,
            "short_term_tokens": self._short.token_count(),
            "episodes_stored":   self._episodic.episode_count(),
            "long_term_backend": type(self._long_term).__name__,
        }

    # ── Internal ──────────────────────────────────────────────────────────────

    def _flush_session(self) -> None:
        self._working.clear()
        self._short.clear()


# ── Runtime service adapter ───────────────────────────────────────────────────
# Imports the real ServiceModule when the runtime layer exists on disk.
# Falls back to an inline protocol so memory/ is importable independently.

try:
    from jarvis.runtime.lifecycle import (
        HealthReport,
        ServiceModule  as _ServiceBase,
        ServicePhase,
    )
    _RUNTIME_AVAILABLE = True
except ImportError:
    from abc import ABC, abstractmethod as _abstractmethod

    class _ServiceBase(ABC):  # type: ignore[no-redef]
        name:       str       = "unnamed"
        depends_on: List[str] = []

        @_abstractmethod
        async def start(self) -> None: ...

        @_abstractmethod
        async def stop(self) -> None: ...

        async def health(self) -> Dict[str, Any]:
            return {"healthy": True}

    HealthReport = dict       # type: ignore[assignment,misc]
    ServicePhase = None       # type: ignore[assignment]
    _RUNTIME_AVAILABLE = False


class MemoryLayerService(_ServiceBase):
    """
    Runtime lifecycle adapter.
    depends_on = ["event_bus"] so it starts before AgentCore or VoicePipeline.
    """

    name       = "memory_layer"
    depends_on = ["event_bus"]

    def __init__(self, manager: MemoryManager) -> None:
        self._manager = manager

    async def start(self) -> None:
        h = await self._manager.health()
        logger.info(
            f"MemoryLayerService started | "
            f"backend={h['long_term_backend']} "
            f"episodes={h['episodes_stored']}"
        )

    async def stop(self) -> None:
        self._manager._flush_session()
        logger.info("MemoryLayerService stopped.")

    async def health(self):  # type: ignore[override]
        h     = await self._manager.health()
        ok    = h.get("long_term_healthy", True)
        msg   = (
            f"short_term={h['short_term_turns']} turns  "
            f"episodes={h['episodes_stored']}  "
            f"backend={h['long_term_backend']}"
        )
        if _RUNTIME_AVAILABLE:
            return HealthReport(
                name    = self.name,
                phase   = ServicePhase.RUNNING if ok else ServicePhase.ERROR,
                healthy = ok,
                message = msg,
                details = h,
            )
        return {**h, "healthy": ok, "message": msg}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _default_store_dir() -> Path:
    env = os.getenv("JARVIS_DATA_DIR")
    if env:
        return Path(env) / "memory"
    return Path(__file__).resolve().parent.parent.parent / "data" / "memory"
