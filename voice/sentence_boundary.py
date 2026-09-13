"""Intelligent sentence boundary detection for streamed output in Phase 10.2.19.

Buffers streamed text fragments and segments them into clean, speakable sentences
and clauses while safely handling abbreviations, numbers, code blocks, and quotes.
"""

from __future__ import annotations

import re
from typing import List, Optional

# Standard honorifics and abbreviations that should not trigger sentence boundaries
_ABBREVIATIONS = {
    "mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.", "vs.",
    "etc.", "i.e.", "e.g.", "fig.", "dept.", "est.", "approx.",
    "no.", "st.", "gen.", "col.", "sgt.", "capt.", "lt.",
}

# Regex for sentence-terminating punctuation followed by whitespace or quote
_BOUNDARY_REGEX = re.compile(r"([.!?]+)([\"')\]]?)(?:\s+|$)")

# Regex to detect code block boundaries
_CODE_BLOCK_FENCE = re.compile(r"```")


class SentenceBoundaryDetector:
    """Deterministic sentence and clause boundary detector for streaming text."""

    def __init__(
        self,
        *,
        max_clause_chars: int = 200,
        min_clause_chars: int = 5,
    ) -> None:
        self.max_clause_chars = max_clause_chars
        self.min_clause_chars = min_clause_chars
        self._buffer: str = ""
        self._in_code_block: bool = False


    def reset(self) -> None:
        """Clear internal buffer state."""
        self._buffer = ""
        self._in_code_block = False

    def segment(self, text: str) -> List[str]:
        """Segment a complete text string into speakable sentences/clauses."""
        self.reset()
        ready = self.feed(text)
        flushed = self.flush()
        if flushed:
            ready.append(flushed)
        return [c for c in ready if c.strip()]

    def feed(self, fragment: str) -> List[str]:
        """Feed a streamed text fragment and return any newly completed clauses."""
        if not fragment:
            return []

        self._buffer += fragment
        clauses: List[str] = []

        while self._buffer:
            boundary_idx = self._find_next_boundary(self._buffer)
            if boundary_idx == -1:
                # No boundary found yet. Check if buffer has grown beyond max_clause_chars
                if len(self._buffer) >= self.max_clause_chars and not self._in_code_block:
                    split_idx = self._find_fallback_split(self._buffer)
                    if split_idx > 0:
                        clause = self._buffer[:split_idx].strip()
                        self._buffer = self._buffer[split_idx:].lstrip()
                        if clause:
                            clauses.append(clause)
                        continue
                break

            clause = self._buffer[:boundary_idx].strip()
            self._buffer = self._buffer[boundary_idx:].lstrip()

            # Enforce min_clause_chars: if too short and buffer still has content or more can come,
            # wait unless buffer was completely exhausted.
            if len(clause) < self.min_clause_chars and self._buffer:
                # Re-prepend and wait for next boundary
                self._buffer = clause + " " + self._buffer
                break

            if clause:
                clauses.append(clause)

        return clauses

    def feed_text(self, fragment: str) -> List[str]:
        """Alias for feed."""
        return self.feed(fragment)

    def flush(self) -> Optional[str]:
        """Flush and return any remaining buffered content as a final clause."""
        remaining = self._buffer.strip()
        self._buffer = ""
        self._in_code_block = False
        return remaining if remaining else None

    def _find_next_boundary(self, text: str) -> int:
        """Find the index where the first valid sentence ends in text, or -1."""
        for match in _BOUNDARY_REGEX.finditer(text):
            punct_end = match.end()
            prefix = text[:punct_end].strip()

            # Check for code blocks
            fence_count = len(_CODE_BLOCK_FENCE.findall(prefix))
            if fence_count % 2 == 1:
                self._in_code_block = True
                continue
            else:
                self._in_code_block = False

            # Check if this matches a known abbreviation
            tokens = prefix.split()
            if tokens:
                last_token = tokens[-1].lower().rstrip(",;:-")
                if last_token in _ABBREVIATIONS:
                    continue

            # Check for decimal numbers (e.g. 3.14 or v10.2)
            # Look at character right before and after punct
            start_p = match.start(1)
            if start_p > 0 and start_p < len(text) - 1:
                before = text[start_p - 1]
                after = text[start_p + 1]
                if before.isdigit() and (after.isdigit() or after.isalpha()):
                    continue

            # Check for ellipsis without uppercase continuation
            if "..." in match.group(1):
                remainder = text[punct_end:].lstrip()
                if remainder and not remainder[0].isupper():
                    continue

            return punct_end

        return -1

    def _find_fallback_split(self, text: str) -> int:
        """Find a natural comma, semicolon, dash, or whitespace break near max_clause_chars."""
        target = min(len(text), self.max_clause_chars)
        window = text[:target]

        # Try secondary punctuation first
        for sep in [";", "—", "-", ","]:
            idx = window.rfind(sep)
            if idx > self.min_clause_chars:
                return idx + 1

        # Fall back to last whitespace
        ws_idx = window.rfind(" ")
        if ws_idx > self.min_clause_chars:
            return ws_idx + 1

        return target
