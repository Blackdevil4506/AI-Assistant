"""Deterministic acknowledgment policy for Phase 10.2.19.

Provides pre-defined zero-LLM immediate vocal feedback based on turn classification
and intent hints to bridge latency gaps for multi-step reasoning.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from jarvis.reasoning.turn_classifier import TurnClassification

_ACKNOWLEDGMENTS: Dict[TurnClassification, List[str]] = {
    TurnClassification.NEW_DIRECTIVE: [
        "Right away, sir.",
        "One moment, sir.",
        "On it, sir.",
    ],
    TurnClassification.FOLLOW_UP: [
        "Understood, sir.",
        "Of course, sir.",
    ],
    TurnClassification.MODIFIER: [
        "Adjusting, sir.",
        "Noted, modifying now.",
    ],
    TurnClassification.CONFIRMATION: [
        "Proceeding, sir.",
        "Confirmed, sir.",
    ],
    TurnClassification.CANCELLATION: [
        "Cancelled, sir.",
        "Understood, standing down.",
    ],
    TurnClassification.ANSWER_TO_CLARIFICATION: [
        "Got it, sir.",
        "Understood.",
    ],
    TurnClassification.INTERRUPTION: [],  # Silent stop
}


class AcknowledgmentPolicy:
    """Deterministic, round-robin acknowledgment policy."""

    def __init__(self) -> None:
        self._indices: Dict[TurnClassification, int] = {
            c: 0 for c in TurnClassification
        }

    def get_acknowledgment(
        self,
        classification: TurnClassification,
        intent_hint: Optional[str] = None,
    ) -> Optional[str]:
        """Return a deterministic acknowledgment string or None.

        Conversational / pure Q&A queries bypass acknowledgments so the direct
        response can be spoken immediately without artificial fillers.
        """
        # Conversational / reasoning intents do not get acknowledgments
        if intent_hint and intent_hint.upper() in (
            "CONVERSATION", "REASONING", "GREETING", "QUERY", "QUESTION_ANSWER", "QUESTION", "QA", "CHAT"
        ):
            return None

        # Interruptions are strictly silent
        if classification == TurnClassification.INTERRUPTION:
            return None

        phrases = _ACKNOWLEDGMENTS.get(classification, [])
        if not phrases:
            return None

        idx = self._indices[classification] % len(phrases)
        self._indices[classification] += 1
        return phrases[idx]
