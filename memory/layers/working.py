"""
jarvis/memory/layers/working.py
Layer 1 — Working Memory
"""
from __future__ import annotations

from typing import Any, Dict


class WorkingMemory:
    """
    In-process key-value store for the current turn only.
    Cleared unconditionally at the end of every on_turn_end() call.
    Never persisted.
    """

    def __init__(self) -> None:
        self._store: Dict[str, Any] = {}

    def set(self, key: str, value: Any) -> None:
        self._store[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self._store.get(key, default)

    def clear(self) -> None:
        self._store.clear()

    def snapshot(self) -> Dict[str, Any]:
        return dict(self._store)

    def __len__(self) -> int:
        return len(self._store)

    def __contains__(self, key: str) -> bool:
        return key in self._store
