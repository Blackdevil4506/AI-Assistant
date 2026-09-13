"""Turn classification module for Phase 10.2.19.

Provides deterministic regex/keyword-based turn classification applied
before intent analysis and reasoning. Zero LLM calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from jarvis.agent.turn_state import ConversationTurnState


class TurnClassification(str, Enum):
    NEW_DIRECTIVE = "NEW_DIRECTIVE"
    INFORMATIONAL_QUERY = "INFORMATIONAL_QUERY"
    FOLLOW_UP = "FOLLOW_UP"
    MODIFIER = "MODIFIER"
    INTERRUPTION = "INTERRUPTION"
    CONFIRMATION = "CONFIRMATION"
    CANCELLATION = "CANCELLATION"
    ANSWER_TO_CLARIFICATION = "ANSWER_TO_CLARIFICATION"


@dataclass
class TurnClassificationResult:
    classification: TurnClassification
    confidence: float
    matched_reason: str
    is_affirmation: bool = False
    is_negation: bool = False


# Priority 1: Direct interruption / halt phrases
_INTERRUPTION_REGEX = re.compile(
    r"^(stop|halt|hold on|wait|be quiet|quiet|shut up|cancel|pause|silence|freeze|abort)(\s+please|\s+now)?[.!]?$",
    re.IGNORECASE,
)

# Priority 2/3: Affirmation and Negation patterns for confirmations/cancellations
_AFFIRMATION_REGEX = re.compile(
    r"^(yes|yep|yeah|sure|confirm|confirmed|proceed|go ahead|do it|approved|affirmative|sounds good|accept)\b",
    re.IGNORECASE,
)
_NEGATION_REGEX = re.compile(
    r"^(no|nope|cancel|cancel that|don't|do not|never mind|negative|stop that|abort|reject|dismiss)\b",
    re.IGNORECASE,
)

# Informational query pattern
_INFO_QUERY_REGEX = re.compile(
    r"^(what|where|who|when|why|how|which|tell me|explain|can you tell me|do you know)\b",
    re.IGNORECASE,
)

# Priority 5: Modifier phrases indicating revision of active/previous instruction
_MODIFIER_REGEX = re.compile(
    r"^(actually|wait no|change that to|instead of that|instead|rather|make it|switch to|scratch that|no wait)\b",
    re.IGNORECASE,
)


class TurnClassifier:
    """Deterministic, zero-LLM turn classifier."""

    def __init__(self, follow_up_dwell_s: float = 8.0) -> None:
        self.follow_up_dwell_s = follow_up_dwell_s

    def classify(
        self,
        text: str,
        turn_state: Optional[ConversationTurnState] = None,
        dwell_s: Optional[float] = None,
    ) -> TurnClassificationResult:
        raw_text = (text or "").strip()
        eff_dwell = dwell_s if dwell_s is not None else self.follow_up_dwell_s

        if not raw_text:
            return TurnClassificationResult(
                classification=TurnClassification.NEW_DIRECTIVE,
                confidence=1.0,
                matched_reason="empty_input",
            )

        # 1. Priority 1: Interruption
        if _INTERRUPTION_REGEX.match(raw_text):
            return TurnClassificationResult(
                classification=TurnClassification.INTERRUPTION,
                confidence=1.0,
                matched_reason="keyword:interruption",
            )

        is_affirm = bool(_AFFIRMATION_REGEX.match(raw_text))
        is_neg = bool(_NEGATION_REGEX.match(raw_text))

        # 2. Priority 2 & 3: Pending Confirmation / Clarification Resolution
        has_pending_confirm = bool(turn_state and turn_state.pending_confirmation_id)
        if has_pending_confirm:
            if is_neg:
                return TurnClassificationResult(
                    classification=TurnClassification.CANCELLATION,
                    confidence=0.95,
                    matched_reason="state:pending_confirmation_negated",
                    is_negation=True,
                )
            if is_affirm:
                return TurnClassificationResult(
                    classification=TurnClassification.CONFIRMATION,
                    confidence=0.95,
                    matched_reason="state:pending_confirmation_affirmed",
                    is_affirmation=True,
                )

        # 3. Priority 4: Awaiting clarification
        is_awaiting_clarification = bool(turn_state and turn_state.awaiting_clarification)
        if is_awaiting_clarification:
            return TurnClassificationResult(
                classification=TurnClassification.ANSWER_TO_CLARIFICATION,
                confidence=0.90,
                matched_reason="state:awaiting_clarification",
            )

        # Guardrail checks: Naked affirmation/negation without pending confirmation
        if is_affirm and not has_pending_confirm:
            # Naked "yes" without pending confirmation falls back to NEW_DIRECTIVE
            return TurnClassificationResult(
                classification=TurnClassification.NEW_DIRECTIVE,
                confidence=0.70,
                matched_reason="fallback:unbound_affirmation",
                is_affirmation=True,
            )

        # Check for standalone cancellation with active plan
        has_active_plan = bool(turn_state and turn_state.active_plan_id)
        if is_neg:
            if has_active_plan:
                return TurnClassificationResult(
                    classification=TurnClassification.CANCELLATION,
                    confidence=0.90,
                    matched_reason="state:active_plan_cancelled",
                    is_negation=True,
                )
            # Naked negation without pending confirmation or active plan
            return TurnClassificationResult(
                classification=TurnClassification.NEW_DIRECTIVE,
                confidence=0.70,
                matched_reason="fallback:unbound_negation",
                is_negation=True,
            )

        # 4. Priority 5: Modifier patterns
        if _MODIFIER_REGEX.search(raw_text):
            # Only treat as MODIFIER if there is recent active context
            if has_active_plan or (
                turn_state and turn_state.is_in_follow_up_window(eff_dwell)
            ):
                return TurnClassificationResult(
                    classification=TurnClassification.MODIFIER,
                    confidence=0.90,
                    matched_reason="pattern:modifier_with_context",
                )
            # Without context, modifier words can just begin a new directive
            return TurnClassificationResult(
                classification=TurnClassification.NEW_DIRECTIVE,
                confidence=0.75,
                matched_reason="fallback:modifier_without_context",
            )

        # 5. Priority 6: Follow-up within dwell window
        if turn_state and turn_state.is_in_follow_up_window(eff_dwell):
            # If user has an active plan, recent response, turn count, or recent timestamp
            if turn_state.active_plan_id or turn_state.last_response or turn_state.turn_count > 0 or turn_state.last_turn_ts > 0:
                return TurnClassificationResult(
                    classification=TurnClassification.FOLLOW_UP,
                    confidence=0.85,
                    matched_reason="state:follow_up_dwell_window",
                )


        # 6. Informational query detection
        if _INFO_QUERY_REGEX.match(raw_text):
            return TurnClassificationResult(
                classification=TurnClassification.INFORMATIONAL_QUERY,
                confidence=0.90,
                matched_reason="pattern:informational_query",
            )

        # 7. Priority 7: Default fallback
        return TurnClassificationResult(
            classification=TurnClassification.NEW_DIRECTIVE,
            confidence=0.80,
            matched_reason="default_directive",
        )
