"""
jarvis/memory/security.py
─────────────────────────
Three-layer fail-closed secret protection, provenance enforcement, and prompt injection defense.
"""
from __future__ import annotations

import math
import re
import logging
from typing import Tuple, Optional, Dict, Any, List

logger = logging.getLogger(__name__)

# ── Layer 1: Deterministic Pattern Detection ──────────────────────────────────
_CREDENTIAL_PATTERNS = [
    # Common API Keys
    r"(?i)\b(?:sk|pk)_(?:live|test)_[0-9a-zA-Z]{24,}\b",
    r"(?i)\bgh[pousr]_[A-Za-z0-9_]{36,}\b",                 # GitHub tokens
    r"(?i)\bxox[baprs]-[0-9a-zA-Z]{10,48}\b",               # Slack tokens
    r"\bAIza[0-9A-Za-z-_]{35}\b",                           # Google API keys
    r"(?i)\b(?:aws|amzn)?[._-]?(?:access|secret)[._-]?(?:key|token)?\b[ \t]*[:=][ \t]*['\"][0-9a-zA-Z/+=]{16,40}['\"]",
    # Private Key Headers
    r"-----BEGIN\s+(?:RSA|OPENSSH|EC|DSA|PGP)?\s*PRIVATE\s+KEY-----",
    # Connection Strings
    r"(?i)\b(?:postgres|postgresql|mysql|mongodb|redis|amqp|mssql):\/\/[^\s:]+:[^\s@]+@[^\s]+",
    r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{20,}\b",
    # Financial / Credit Card (Basic Luhn candidates)
    r"\b(?:4[0-9]{12}(?:[0-9]{3})?|5[1-5][0-9]{14}|3[47][0-9]{13}|6(?:011|5[0-9]{2})[0-9]{12})\b",
]

_COMPILED_PATTERNS = [re.compile(p) for p in _CREDENTIAL_PATTERNS]

# ── Layer 3: Suspicious Key-Value Credential Assignment Context ────────────────
_CREDENTIAL_KEYWORDS = [
    r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret[_-]?key|password|passwd|pwd|private[_-]?key|client[_-]?secret)\b[ \t]*[:=][ \t]*[^\s,;]+",
    r"(?i)\b(?:bearer|authorization)\b[ \t]*:[ \t]*[^\s,;]+",
]
_COMPILED_KEYWORDS = [re.compile(p) for p in _CREDENTIAL_KEYWORDS]


def _shannon_entropy(data: str) -> float:
    """Calculate the Shannon entropy of a string."""
    if not data:
        return 0.0
    entropy = 0.0
    length = len(data)
    counts: Dict[str, int] = {}
    for char in data:
        counts[char] = counts.get(char, 0) + 1
    for count in counts.values():
        p_x = count / length
        if p_x > 0:
            entropy += - p_x * math.log2(p_x)
    return entropy


def is_secret_present(text: str) -> Tuple[bool, str]:
    """
    Three-layer secret scanner.
    Fails closed: if any suspicious token or credential pattern is detected, returns (True, reason).
    """
    if not text:
        return False, ""

    # Layer 1: Deterministic Pattern Detection
    for pattern in _COMPILED_PATTERNS:
        if pattern.search(text):
            return True, "Layer 1: Deterministic credential pattern match"

    # Layer 3: Structural assignment pattern check
    for pattern in _COMPILED_KEYWORDS:
        if pattern.search(text):
            return True, "Layer 3: Explicit credential assignment structure match"

    # Layer 2: High-Entropy Token Scanner
    # Extract candidate token words (length >= 16, no spaces)
    words = re.findall(r"[A-Za-z0-9_\-\.\+/=]{16,}", text)
    for word in words:
        # Ignore common non-secret tokens like long English words or URLs without credentials
        if word.startswith("http://") or word.startswith("https://"):
            continue
        entropy = _shannon_entropy(word)
        # Shannon entropy > 4.5 on 16+ chars indicates high randomness typical of secrets/hashes
        if entropy > 4.5:
            return True, f"Layer 2: High-entropy secret token detected (entropy={entropy:.2f})"

    return False, ""


def sanitize_for_prompt(text: str) -> str:
    """
    Sanitize text before rendering into <memory_context>.
    Escapes tag breakouts and neutralizes indirect injection instructions.
    """
    if not text:
        return ""
    # Strip closing tag breakout attempts
    clean = text.replace("</memory_context>", "[stripped-tag]")
    clean = clean.replace("<memory_context>", "[stripped-tag]")
    clean = clean.replace("[SYSTEM DIRECTIVE", "[DIRECTIVE-MASKED")
    return clean.strip()
