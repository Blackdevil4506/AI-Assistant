"""
jarvis/memory/layers/short_term.py
Layer 2 — Short-Term Memory
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List

_CHARS_PER_TOKEN = 4


@dataclass
class _Turn:
    role:      str
    content:   str
    timestamp: float = field(default_factory=time.monotonic)


class ShortTermMemory:
    """
    Fixed-capacity deque of conversation turns supplied directly to the LLM.
    Never persisted. Cleared explicitly on fresh-topic requests.
    Token budget enforced by dropping oldest messages first.
    """

    def __init__(
        self,
        max_turns:    int = 10,
        token_budget: int = 8_000,
    ) -> None:
        self._buf:          deque[_Turn] = deque(maxlen=max_turns * 2)
        self._token_budget: int          = token_budget

    def add(self, role: str, content: str) -> None:
        self._buf.append(_Turn(role=role, content=content))
        self._trim_to_budget()

    def get_recent(self, n: int = 10) -> List[Dict[str, str]]:
        turns = list(self._buf)
        return [{"role": t.role, "content": t.content} for t in turns[-n:]]

    def get_all(self) -> List[Dict[str, str]]:
        return [{"role": t.role, "content": t.content} for t in self._buf]

    def clear(self) -> None:
        self._buf.clear()

    def token_count(self) -> int:
        return sum(len(t.content) for t in self._buf) // _CHARS_PER_TOKEN

    def __len__(self) -> int:
        return len(self._buf)

    def _trim_to_budget(self) -> None:
        while self.token_count() > self._token_budget and len(self._buf) > 2:
            self._buf.popleft()
