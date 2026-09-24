"""Ephemeral conversation turn state for Phase 10.2.19.

Maintained exclusively by AgentCore to track active plans, confirmations,
clarifications, and dwell windows without persistent bloat.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional


@dataclass
class ConversationTurnState:
    """Ephemeral conversation turn state tracking."""

    last_turn_id: Optional[str] = None
    last_user_text: Optional[str] = None
    last_response: Optional[str] = None
    active_plan_id: Optional[str] = None
    active_stream_id: Optional[str] = None
    awaiting_clarification: bool = False
    clarification_prompt: Optional[str] = None
    pending_confirmation_id: Optional[str] = None
    last_intent: Optional[str] = None
    last_turn_ts: float = 0.0
    turn_count: int = 0

    def clear_pending(self) -> None:
        """Clear all pending confirmation and clarification states."""
        self.awaiting_clarification = False
        self.clarification_prompt = None
        self.pending_confirmation_id = None

    def reset_for_new_turn(self) -> None:
        """Reset transient turn fields to prevent contamination across turns."""
        self.clear_pending()
        self.active_plan_id = None
        self.active_stream_id = None

    def set_pending_confirmation(self, action_id: str, action_desc: Optional[str] = None) -> None:
        """Set a pending action confirmation."""
        self.pending_confirmation_id = action_id

    def set_clarification_question(self, prompt: str) -> None:
        """Set an outstanding clarification question."""
        self.awaiting_clarification = True
        self.clarification_prompt = prompt

    @property
    def pending_clarification_prompt(self) -> Optional[str]:
        return self.clarification_prompt

    def is_in_follow_up_window(self, dwell_s: float = 8.0) -> bool:
        """Check if currently within the follow-up dwell window from the last turn."""
        if self.last_turn_ts <= 0:
            return False
        return (time.monotonic() - self.last_turn_ts) < dwell_s

