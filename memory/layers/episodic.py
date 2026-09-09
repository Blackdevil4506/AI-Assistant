"""
jarvis/memory/layers/episodic.py
Layer 4 — Episodic Memory
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from jarvis.memory.types import LayerName, MemoryChunk, MAX_EPISODIC_JSON_ENTRIES

logger = logging.getLogger(__name__)

_MAX_EPISODES = MAX_EPISODIC_JSON_ENTRIES


class EpisodicMemory:
    """
    Timestamped JSON log of completed conversation turns.
    Persists across sessions.

    Recall uses keyword overlap in V1.
    Replace only recall() to upgrade to semantic search — the interface
    seen by MemoryManager stays identical.
    """

    def __init__(self, store_path: Path) -> None:
        self._path:     Path                  = store_path
        self._episodes: List[Dict[str, Any]]  = self._load()

    # ── Write ─────────────────────────────────────────────────────────────────

    def log_turn(self, user: str, response: str, tools: List[str]) -> None:
        self._episodes.append({
            "ts":       time.time(),
            "date":     datetime.now().isoformat(timespec="seconds"),
            "user":     user,
            "response": response[:500],
            "tools":    tools,
        })
        if len(self._episodes) > _MAX_EPISODES:
            self._episodes = self._episodes[-_MAX_EPISODES:]
        self._save()

    def get_recent_episodes(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Return the most recent N episodic turn entries."""
        return self._episodes[-limit:]

    # ── Read ──────────────────────────────────────────────────────────────────

    def recall(
        self,
        query:     str,
        days_back: int = 7,
        top_k:     int = 3,
    ) -> List[MemoryChunk]:
        cutoff      = time.time() - days_back * 86_400
        query_words = set(query.lower().split())
        scored: List[tuple[float, Dict[str, Any]]] = []

        for ep in self._episodes:
            if ep["ts"] < cutoff:
                continue
            ep_words = set((ep["user"] + " " + ep["response"]).lower().split())
            overlap  = len(query_words & ep_words)
            if overlap:
                scored.append(
                    (min(overlap / max(len(query_words), 1), 1.0), ep)
                )

        scored.sort(key=lambda x: x[0], reverse=True)

        return [
            MemoryChunk(
                content    = f"[{ep['date'][:10]}] You: {ep['user'][:120]}",
                source     = LayerName.EPISODIC,
                score      = score,
                created_at = datetime.fromtimestamp(ep["ts"]),
                metadata   = {"tools_used": ep.get("tools", [])},
            )
            for score, ep in scored[:top_k]
        ]

    def episode_count(self) -> int:
        return len(self._episodes)

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> List[Dict[str, Any]]:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning(f"EpisodicMemory: could not load {self._path}: {exc}")
        return []

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._episodes, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning(f"EpisodicMemory: could not save {self._path}: {exc}")
