"""
jarvis/reasoning/communication_planner.py
─────────────────────────────────────────
Subordinate Communication Planning & Decomposition Helper.

Architectural Rule:
• TaskPlanner remains the single, authoritative planning authority.
• CommunicationPlanner is strictly a subordinate helper invoked by TaskPlanner.
• It MUST NOT:
    - Execute tools directly
    - Make final security decisions or bypass SecurityGate
    - Own missions independently
    - Override TaskPlanner decisions

Responsibilities:
• Determines if an incoming user intent or instruction relates to communication.
• Decomposes complex multi-step communication requests into canonical PlanStep DAGs:
    1. Resolve contact identity & channel via comm_resolve_contact (ambiguity-safe).
    2. Read/verify attachment (if file operation involved).
    3. Stage message draft via comm_draft_message (anti-hallucination, factual preservation).
    4. Gated dispatch via comm_send_message / comm_reply.
    5. Causal verification and idempotency token association.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from jarvis.core.contacts import relationship_graph
from jarvis.reasoning.intent import IntentCategory, IntentResult
from jarvis.reasoning.planner import FailurePolicy, PlanStep, StepType

logger = logging.getLogger(__name__)

COMMUNICATION_TRIGGER_KEYWORDS = {
    "email", "message", "text", "whatsapp", "sms", "telegram", "discord",
    "tell appa", "tell amma", "tell dad", "tell mom", "tell father", "tell mother",
    "tell him", "tell her", "inform", "notify", "send message", "send email",
    "draft email", "draft message", "reply to", "check emails", "unread emails",
    "unread messages", "inbox", "my emails", "my messages"
}


class CommunicationPlanner:
    """
    Subordinate communication decomposition helper for TaskPlanner.
    """

    def is_communication_intent(self, intent: IntentResult) -> bool:
        """Determines if the intent requires communication decomposition."""
        if intent.intent == IntentCategory.COMMUNICATION:
            return True

        text_low = intent.raw_text.lower()
        if any(k in text_low for k in COMMUNICATION_TRIGGER_KEYWORDS):
            return True

        # Check sub-intents
        return any(sub == IntentCategory.COMMUNICATION for sub in intent.sub_intents)

    def synthesize_communication_mission(
        self,
        intent: IntentResult,
        context: Optional[Dict[str, Any]] = None,
    ) -> List[PlanStep]:
        """
        Decomposes a communication instruction into sequential canonical PlanSteps.
        Preserves explicit user facts without fabricating hallucinated details.
        """
        text = intent.raw_text.strip()
        text_low = text.lower()
        steps: List[PlanStep] = []

        # 1. Detect Read / List / Summarize intent
        is_read_intent = any(k in text_low for k in ("read", "check", "list", "get", "summarize", "what's happening in")) and not any(k in text_low for k in ("send", "reply", "tell"))
        if is_read_intent:
            channel = "gmail"  # default
            if "whatsapp" in text_low:
                channel = "whatsapp"
            elif "outlook" in text_low:
                channel = "outlook"
            elif "sms" in text_low:
                channel = "sms"

            if "summarize" in text_low or "summary" in text_low:
                steps.append(PlanStep(
                    step_id        = "step_comm_summarize",
                    step_type      = StepType.TOOL_CALL,
                    tool_name      = "comm_summarize",
                    tool_args      = {"channel": channel},
                    on_failure     = FailurePolicy.ABORT,
                ))
            else:
                steps.append(PlanStep(
                    step_id        = "step_comm_list",
                    step_type      = StepType.TOOL_CALL,
                    tool_name      = "comm_list_messages",
                    tool_args      = {"channel": channel, "limit": 10, "unread_only": True},
                    on_failure     = FailurePolicy.ABORT,
                ))
            return steps

        # 2. Extract recipient & channel
        recipient_query = self._extract_recipient_query(text)
        channel = self._extract_channel(text_low)
        body_text = self._extract_message_body(text)

        # Step A: Resolve Contact (Ambiguity Protected)
        if recipient_query and not ("@" in recipient_query or recipient_query.startswith("+")):
            steps.append(PlanStep(
                step_id        = "step_resolve_contact",
                step_type      = StepType.TOOL_CALL,
                tool_name      = "comm_resolve_contact",
                tool_args      = {"query": recipient_query, "preferred_channel": channel},
                on_failure     = FailurePolicy.ABORT,
            ))

        # Step B: Check for File Attachment requirement
        attachment_paths: List[str] = []
        if any(k in text_low for k in ("report", "file", "document", "pdf", "attachment", "attach")):
            # If explicit path in text or context
            file_match = re.search(r"([A-Za-z]:[/\\][^\s\"\']+\.\w+)", text)
            if file_match:
                attachment_paths.append(file_match.group(1))

        # Step C: Stage Message Draft
        target_recip = recipient_query if recipient_query else "unknown"
        steps.append(PlanStep(
            step_id        = "step_draft_message",
            step_type      = StepType.TOOL_CALL,
            tool_name      = "comm_draft_message",
            tool_args      = {
                "recipient": target_recip,
                "channel": channel,
                "body": body_text,
                "subject": "Update from Harsh" if channel in ("gmail", "outlook", "email") else "",
                "attachment_paths": attachment_paths,
            },
            on_failure     = FailurePolicy.ABORT,
        ))

        # Step D: Transmit Message (Gated by SecurityGate & TrustedPolicy)
        steps.append(PlanStep(
            step_id        = "step_send_message",
            step_type      = StepType.TOOL_CALL,
            tool_name      = "comm_send_message",
            tool_args      = {
                "recipient": target_recip,
                "channel": channel,
                "body": body_text,
            },
            on_failure     = FailurePolicy.ABORT,
        ))

        return steps

    def _extract_recipient_query(self, text: str) -> Optional[str]:
        """Extracts candidate recipient name/alias from instruction."""
        m = re.search(r"\b(?:to|tell|inform|email|message|text|notify)\s+([A-Za-z0-9_\.\-]+)", text, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip()
            if candidate.lower() not in ("that", "this", "my", "the", "a", "an", "all"):
                return candidate
        # Common aliases directly
        for alias in ("appa", "amma", "dad", "mom", "father", "mother", "professor"):
            if re.search(rf"\b{alias}\b", text, re.IGNORECASE):
                return alias.capitalize()
        return None

    def _extract_channel(self, text_low: str) -> str:
        """Extracts channel preference."""
        if "whatsapp" in text_low:
            return "whatsapp"
        if "outlook" in text_low:
            return "outlook"
        if "sms" in text_low or "text" in text_low:
            return "sms"
        if "telegram" in text_low:
            return "telegram"
        if "discord" in text_low:
            return "discord"
        if "email" in text_low or "mail" in text_low:
            return "gmail"
        return "whatsapp"  # default personal channel

    def _extract_message_body(self, text: str) -> str:
        """
        Extracts intended message body while strictly preserving user facts.
        Never invents excuses, dates, or commitments.
        """
        # Look for explicit quote or "saying <body...>"
        quote_match = re.search(r"[\"']([^\"']+)[\"']", text)
        if quote_match:
            return quote_match.group(1).strip()

        saying_match = re.search(r"\b(?:saying|that)\s+(.+)$", text, re.IGNORECASE)
        if saying_match:
            return saying_match.group(1).strip()

        # "Tell Appa I'll be home late" -> "I'll be home late"
        tell_match = re.search(r"\btell\s+\w+\s+(.+)$", text, re.IGNORECASE)
        if tell_match:
            return tell_match.group(1).strip()

        return text
