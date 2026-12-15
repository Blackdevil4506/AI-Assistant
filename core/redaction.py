"""
jarvis/core/redaction.py
Centralized secret, credential, and PII redaction for tool outputs, logs, and LLM inputs.
"""
from __future__ import annotations

import os
import re
from typing import List

HIDDEN = "[REDACTED]"

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"(Bearer\s+[A-Za-z0-9\-._~+/]+=*)", re.IGNORECASE),
]

_LABELLED = re.compile(
    r"(?i)\b(password|passcode|passwd|pwd|pin|cvv|cvc|secret|api[ _-]?key|access[ _-]?token|auth[ _-]?token)"
    r"(\s*(?:is|:|=|-)\s*)(\S+)"
)

_OTP = re.compile(
    r"(?i)\b(otp|one[- ]time|verification|security|login|sign[- ]?in|auth\w*|confirmation)\b"
    r"([^.\n\d]{0,40}?)\b(\d{4,8})\b"
)

_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total, alt = total + d, not alt
    return total % 10 == 0


def _env_secrets() -> List[str]:
    words = ("KEY", "TOKEN", "PASSWORD", "SECRET", "_ICS")
    return sorted(
        {
            v.strip()
            for k, v in os.environ.items()
            if any(w in k.upper() for w in words) and len(v.strip()) >= 8
        },
        key=len,
        reverse=True,
    )


def redact_secrets(text: str) -> str:
    """Scrub API keys, tokens, passwords, OTPs, Luhn-valid cards, and env secrets."""
    if not text:
        return text
    out = text
    for pat in _PATTERNS:
        out = pat.sub(HIDDEN, out)
    out = _LABELLED.sub(rf"\1\2{HIDDEN}", out)
    out = _OTP.sub(rf"\1\2{HIDDEN}", out)
    out = _CARD.sub(
        lambda m: HIDDEN if _luhn(re.sub(r"\D", "", m.group(0))) else m.group(0),
        out,
    )
    for secret in _env_secrets():
        if secret in out:
            out = out.replace(secret, HIDDEN)
    return out
