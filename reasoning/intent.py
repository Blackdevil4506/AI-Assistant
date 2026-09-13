"""
jarvis/reasoning/intent.py
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional

from jarvis.memory.types import MemoryContext

logger = logging.getLogger(__name__)

_FAST_PATH_THRESHOLD   = 0.75   # confidence below which LLM fallback fires
_CLARIFICATION_THRESHOLD = 0.40  # confidence below which clarification is requested


# ── Enums ─────────────────────────────────────────────────────────────────────

class IntentCategory(str, Enum):
    CONVERSATION     = "CONVERSATION"
    REASONING        = "REASONING"
    SYSTEM_CONTROL   = "SYSTEM_CONTROL"
    FILE_OPERATION   = "FILE_OPERATION"
    WEB_SEARCH       = "WEB_SEARCH"
    CODING           = "CODING"
    CYBERSECURITY    = "CYBERSECURITY"
    AUTOMATION       = "AUTOMATION"
    SCHEDULING       = "SCHEDULING"
    MEMORY_OPERATION = "MEMORY_OPERATION"
    VOICE_CONTROL    = "VOICE_CONTROL"
    COMMUNICATION    = "COMMUNICATION"
    VISION           = "VISION"     # reserved — no-op until VisionModule
    UNKNOWN          = "UNKNOWN"


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class IntentResult:
    intent:                 IntentCategory
    confidence:             float                  = 1.0
    sub_intents:            List[IntentCategory]   = field(default_factory=list)
    entities:               Dict[str, Any]         = field(default_factory=dict)
    requires_clarification: bool                   = False
    clarification_prompt:   Optional[str]          = None
    raw_text:               str                    = ""
    images:                 Optional[List[Any]]    = None



# ── Pattern definitions ───────────────────────────────────────────────────────
# Each entry: list of raw regex strings matched against lowercased input.
# entity_patterns: named groups extracted from the original (cased) text.

_PATTERN_SPECS: Dict[IntentCategory, Dict[str, Any]] = {
    IntentCategory.SYSTEM_CONTROL: {
        "patterns": [
            r"\b(open|launch|start|run)\s+\w+",
            r"\b(close|exit|quit)\s+\w+",
            r"\bset\s+(volume|brightness)\b",
            r"\b(volume\s+to|mute|unmute)\b",
            r"\b(take\s+a?\s*screenshot|screenshot)\b",
            r"\b(restart|reboot|shutdown|hibernate|sleep)\b",
            r"\blist\s+processes?\b",
            r"\bkill\s+process\b",
            r"\b(increase|decrease|raise|lower)\s+(volume|brightness)\b",
            r"\b(usb|usb\s+port|connected\s+devices?|peripherals?)\b",
            r"\b(audio\s+endpoints?|speakers?|microphones?|sound\s+devices?)\b",
            r"\b(battery\s+status|power\s+status|charging\s+status|ac\s+power)\b",
            r"\b(morning\s+briefing|daily\s+briefing|evening\s+summary|status\s+report|give\s+me\s+a?\s*briefing)\b",
            r"\b(activity\s+context|set\s+context|presentation\s+mode|gaming\s+mode|quiet\s+mode)\b",
        ],
        "entities": {
            "app_name": r"(?:open|launch|start|close|exit|quit)\s+(\w[\w\s]*?)(?:\s|$)",
        },
    },
    IntentCategory.FILE_OPERATION: {
        "patterns": [
            r"\b(find|search\s+for|look\s+for)\s+.*\bfile\b",
            r"\b(delete|remove|trash)\s+.*\b(file|folder)\b",
            r"\b(move|copy)\s+.*\b(file|folder)\b",
            r"\b(read|show|display)\s+.*\b(file|document)\b",
            r"\blist\s+(files?|folders?|directory)\b",
            r"\b(create|make|write\s+to)\s+.*\bfile\b",
            r"\brename\s+.*\bfile\b",
            r"\borganize\s+.*\b(downloads?|desktop|folder)\b",
            r"\bsummariz[ei]\s+.*\b(file|document)\b",
        ],
        "entities": {
            "file_path": (
                r"([A-Za-z]:[/\\][^\s\"\']+)"
                r"|([~.][/\\][^\s\"\']+)"
                r"|(\"[^\"]+\"|\'[^\']+\')"
            ),
        },
    },
    IntentCategory.WEB_SEARCH: {
        "patterns": [
            r"\bsearch\s+(for|online)\b",
            r"\blook\s+up\b",
            r"\bfind\s+information\s+(on|about)\b",
            r"\bwhat\s+is\s+\w+",
            r"\bwho\s+is\s+\w+",
            r"\bhow\s+does\s+\w+\s+(work|function)\b",
            r"\b(google|bing|search\s+the\s+web)\b",
            r"\b(latest|recent|current)\s+(news|updates?)\b",
            r"\bresearch\s+\w+",
        ],
        "entities": {
            "query": r"(?:search\s+for|look\s+up|about|research)\s+(.+?)(?:\.|$)",
        },
    },
    IntentCategory.CODING: {
        "patterns": [
            r"\b(write|create|generate)\s+(a\s+)?(python|javascript|typescript|bash|script|function|class|code)\b",
            r"\b(debug|fix)\s+(this\s+)?(code|bug|error|exception)\b",
            r"\bimplement\s+\w+",
            r"\bdef\s+\w+\(|class\s+\w+[:(]",
            r"\b(refactor|optimize|improve)\s+(the\s+)?(code|function|script)\b",
            r"\bhow\s+to\s+(code|implement|write|build)\b",
        ],
        "entities": {},
    },
    IntentCategory.CYBERSECURITY: {
        "patterns": [
            r"\b(nmap|scan\s+for|enumerat[ei])\b",
            r"\b(vulnerability|exploit|payload|reverse\s+shell)\b",
            r"\b(metasploit|burp\s+suite|wireshark|netcat)\b",
            r"\b(ctf|penetration\s+test(ing)?|pentest)\b",
            r"\bejpt\b",
            r"\b(sql\s+injection|xss|csrf|lfi|rfi)\b",
            r"\b(security\s+(audit|posture|check)|threat\s+analysis)\b",
            r"\bhow\s+to\s+(hack|exploit|bypass)\b",
        ],
        "entities": {},
    },
    IntentCategory.AUTOMATION: {
        "patterns": [
            r"\b(automate|automation)\b",
            r"\bevery\s+time\s+(i|you|it)\b",
            r"\bwhenever\s+\w+",
            r"\b(create|run|execute)\s+(a\s+)?workflow\b",
            r"\bbatch\s+(process|run|execute|convert)\b",
            r"\bmacro\s+\w+",
        ],
        "entities": {},
    },
    IntentCategory.SCHEDULING: {
        "patterns": [
            r"\bremind\s+me\b",
            r"\bset\s+a\s+reminder\b",
            r"\b(schedule|book|arrange)\s+\w+",
            r"\b(tomorrow|next\s+week|next\s+month)\b",
            r"\bevery\s+(day|week|month|hour|morning|evening|night)\b",
            r"\bat\s+\d{1,2}(:\d{2})?\s*(am|pm)?\b",
            r"\b(daily|weekly|monthly)\s+(reminder|task|check|meeting)\b",
            r"\bcreate\s+(an?\s+)?(event|appointment|meeting)\b",
        ],
        "entities": {
            "time": r"\bat\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\b",
        },
    },
    IntentCategory.MEMORY_OPERATION: {
        "patterns": [
            r"\bremember\s+that\b",
            r"\bnote\s+that\b",
            r"\bdon\'?t?\s+forget\b",
            r"\bremember\s+this\b",
            r"\bforget\s+(that|this|about)\b",
            r"\bwhat\s+do\s+you\s+remember\b",
            r"\brecall\s+\w+",
            r"\b(i\s+prefer|i\s+like|i\s+always|my\s+preference)\b",
            r"\bsearch\s+(my\s+)?memor(y|ies)\b",
        ],
        "entities": {},
    },
    IntentCategory.VOICE_CONTROL: {
        "patterns": [
            r"\bmute\s+yourself\b",
            r"\b(stop\s+talking|be\s+quiet|shut\s+up)\b",
            r"\bjarvis\s+(sleep|wake\s+up|go\s+to\s+sleep)\b",
            r"\bsleep\s+mode\b",
            r"\bstop\s+listening\b",
            r"\bjarvis\s+kill\s+yourself\b",
        ],
        "entities": {},
    },
    IntentCategory.REASONING: {
        "patterns": [
            r"\b(explain|analyze|analyse)\s+\w+",
            r"\bwhat\s+do\s+you\s+think\s+(about|of)\b",
            r"\b(compare|contrast)\s+\w+\s+(and|with|vs\.?)\b",
            r"\b(pros?\s+and\s+cons?|advantages?\s+and\s+disadvantages?)\b",
            r"\bshould\s+i\b",
            r"\bhelp\s+me\s+(understand|figure\s+out|think\s+through)\b",
            r"\bwhat\s+would\s+you\s+recommend\b",
        ],
        "entities": {},
    },
    IntentCategory.VISION: {
        "patterns": [
            r"\b(what\s+do\s+you\s+see|describe\s+(this\s+)?image|look\s+at\s+this|what\'?s\s+in\s+this\s+image)\b",
            r"\b(analyze|inspect)\s+(this\s+)?(image|photo|picture|screenshot)\b",
            r"\b(read|ocr)\s+(this\s+)?(image|screen|screenshot)\b",
        ],
        "entities": {},
    },
    IntentCategory.COMMUNICATION: {
        "patterns": [
            r"\b(send|draft|compose)\s+(a\s+)?(message|email|text|sms|whatsapp)\b",
            r"\b(email|message|text|whatsapp|dm|ping)\s+\w+",
            r"\b(tell|inform|remind|notify)\s+(appa|amma|dad|mom|father|mother|professor|him|her)\b",
            r"\b(check|read|list|get)\s+(my\s+)?(unread\s+)?(emails?|messages?|inbox|whatsapp)\b",
            r"\b(reply|respond)\s+(to\s+)?(that|this|him|her|them|the\s+email|the\s+message)\b",
            r"\b(call|phone|ring)\s+\w+",
            r"\bwhat(\'s|\s+is)\s+happening\s+in\s+my\s+(whatsapp|messages?|emails?)\b",
            r"\b(archive|delete)\s+(the\s+)?(email|message)\b",
        ],
        "entities": {
            "recipient": r"(?:to|tell|inform|email|message|text|call)\s+([A-Za-z0-9_\.\-]+)",
            "channel": r"\b(whatsapp|gmail|outlook|email|sms|telegram|discord)\b",
        },
    },
}

# Compiled pattern cache: {IntentCategory: [re.Pattern, ...]}
_COMPILED: Dict[IntentCategory, List[re.Pattern]] = {
    cat: [re.compile(p, re.IGNORECASE) for p in spec["patterns"]]
    for cat, spec in _PATTERN_SPECS.items()
}

# Unresolved pronouns that may require clarification
_PRONOUNS = re.compile(
    r"\b(it|that|this|those|these|the\s+thing|the\s+file|the\s+app)\b",
    re.IGNORECASE,
)

# Compound intent separators
_COMPOUND_SEP = re.compile(
    r"\s+(?:and\s+then|then|and\s+also|also|after\s+that|next,?|,\s+then)\s+",
    re.IGNORECASE,
)

# Deictic and visual reference patterns for on-demand bounded perception
_DEICTIC_RE = re.compile(
    r"\b(what\s+is\s+this|what\'?s\s+this|what\s+am\s+i\s+looking\s+at|what\'?s\s+on\s+my\s+screen|"
    r"what\s+app\s+am\s+i\s+using|what\s+is\s+open|what\'?s\s+open|what\s+am\s+i\s+working\s+on|"
    r"what\s+is\s+this\s+window|what\'?s\s+this\s+window|"
    r"look\s+at\s+this|click\s+that|summarize\s+this\s+error|describe\s+this\s+window)\b",
    re.IGNORECASE,
)




# ── Classifier ────────────────────────────────────────────────────────────────

LLMCall = Callable[[List[Dict[str, str]], int], Awaitable[str]]


class IntentClassifier:
    """
    Two-tier intent classifier.

    Tier 1: regex/keyword fast path (~70 % coverage, sub-10 ms).
    Tier 2: LLM fallback for ambiguous or compound requests.
    """

    def __init__(
        self,
        bus=None,
        llm_call: Optional[LLMCall] = None,
        situational_coordinator: Optional[Any] = None,
    ) -> None:
        self._bus                     = bus
        self._llm_call                = llm_call
        self._situational_coordinator = situational_coordinator

    # ── Public API ────────────────────────────────────────────────────────────

    async def classify(
        self,
        text:    str,
        context: MemoryContext,
    ) -> IntentResult:
        """
        Classify user text into an IntentResult.

        Steps:
          1. Split compound requests.
          2. Run fast-path on each segment.
          3. LLM fallback if primary confidence < threshold.
          4. Clarification check.
        """
        text = text.strip()

        segments = _COMPOUND_SEP.split(text)
        if len(segments) > 1:
            result = await self._classify_compound(text, segments, context)
        else:
            result = self._fast_path(text)
            if result.confidence < _FAST_PATH_THRESHOLD and self._llm_call:
                result = await self._llm_fallback(text, context, hint=result)

        # Situational Awareness Context Integration (Phase 10.2.16)
        # 1. Check if situational coordinator has an active live snapshot
        if self._situational_coordinator and hasattr(self._situational_coordinator, "current_snapshot"):
            snap = self._situational_coordinator.current_snapshot
            if snap:
                sit_summary = snap.to_compact_llm_context()
                result.entities["situational_awareness"] = snap.to_dict()
                result.entities["screen_context"] = sit_summary
                if not context.is_empty():
                    if not any(sit_summary in str(f) for f in context.relevant_facts):
                        context.relevant_facts.append(sit_summary)
                else:
                    context.relevant_facts = [sit_summary]

        # Bounded On-Demand Perception Escalation (Phase 10.2.15 / 10.2.16)
        # Escalate to fresh capture if deictic reference or GUI task requires latest visual state
        if not getattr(result, "images", None):
            is_deictic = bool(_DEICTIC_RE.search(text))
            is_gui_dependent = (result.intent in (IntentCategory.SYSTEM_CONTROL, IntentCategory.AUTOMATION) 
                                and any(kw in text.lower() for kw in ("window", "screen", "button", "app", "ui", "click", "menu", "tab")))
            if is_deictic or is_gui_dependent:
                try:
                    if self._situational_coordinator and hasattr(self._situational_coordinator, "request_tier_2_inspection"):
                        # Use coordinator's non-blocking UIA escalation if available
                        s_ctx = await self._situational_coordinator.request_tier_2_inspection(max_controls=15, timeout_s=1.5)
                        s_img = None
                    else:
                        from jarvis.agent.perception.screen_context import ScreenContextSynthesizer
                        from jarvis.agent.perception.uia_inspector import UIAInspector
                        synth = ScreenContextSynthesizer(uia_inspector=UIAInspector(default_timeout_s=1.5, max_nodes=15))
                        s_ctx, s_img = synth.capture_context(include_image=False, max_controls=15)

                    if s_ctx and s_ctx.summary_text:
                        # Limit to safe token budget (<500 tokens ~ 2000 chars)
                        summary = s_ctx.summary_text[:2000]
                        result.entities["screen_context"] = summary
                        if not context.is_empty():
                            context.relevant_facts.append(summary)
                        else:
                            context.relevant_facts = [summary]
                    if s_img:
                        result.images = [s_img]
                except Exception as p_exc:
                    logger.debug(f"[IntentClassifier] Bounded perception acquisition skipped/failed: {p_exc}")

        result = self._check_clarification(result, text, context)

        if self._bus:
            await self._bus.emit(
                "reasoning.intent_classified",
                intent     = result.intent.value,
                confidence = result.confidence,
            )

        return result

    async def refine(
        self,
        clarification_text: str,
        current:            IntentResult,
    ) -> IntentResult:
        """
        Re-classify after the user provides a clarification response.
        Merges the original text with the clarification before re-classifying.
        """
        combined = f"{current.raw_text} {clarification_text}".strip()
        result   = self._fast_path(combined)

        if result.confidence < _FAST_PATH_THRESHOLD and self._llm_call:
            result = await self._llm_fallback(
                combined,
                MemoryContext(recent_turns=[
                    {"role": "user",      "content": current.raw_text},
                    {"role": "assistant", "content": current.clarification_prompt or ""},
                    {"role": "user",      "content": clarification_text},
                ]),
                hint=current,
            )

        result.requires_clarification = False
        result.clarification_prompt   = None
        return result

    # ── Fast path ─────────────────────────────────────────────────────────────

    def _fast_path(self, text: str) -> IntentResult:
        scores: Dict[IntentCategory, float] = {}

        for category, patterns in _COMPILED.items():
            hits = sum(1 for p in patterns if p.search(text))
            if hits:
                scores[category] = hits / len(patterns)

        if not scores:
            return IntentResult(
                intent     = IntentCategory.CONVERSATION,
                confidence = 0.55,
                raw_text   = text,
            )

        best_cat   = max(scores, key=lambda c: scores[c])
        confidence = min(0.50 + scores[best_cat] * 2.0, 0.95)
        entities   = self._extract_entities(best_cat, text)

        return IntentResult(
            intent     = best_cat,
            confidence = confidence,
            entities   = entities,
            raw_text   = text,
        )

    def _extract_entities(
        self,
        category: IntentCategory,
        text:     str,
    ) -> Dict[str, Any]:
        entities: Dict[str, Any] = {}
        spec = _PATTERN_SPECS.get(category, {})
        for name, pattern in spec.get("entities", {}).items():
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                entities[name] = (m.group(1) or m.group(0)).strip().strip("\"'")
        return entities

    # ── Compound detection ────────────────────────────────────────────────────

    async def _classify_compound(
        self,
        full_text: str,
        segments:  List[str],
        context:   MemoryContext,
    ) -> IntentResult:
        primary = self._fast_path(segments[0].strip())
        sub_intents: List[IntentCategory] = []

        for seg in segments[1:]:
            seg_result = self._fast_path(seg.strip())
            if seg_result.intent != primary.intent:
                sub_intents.append(seg_result.intent)

        primary.sub_intents = sub_intents
        primary.raw_text    = full_text
        return primary

    # ── LLM fallback ──────────────────────────────────────────────────────────

    async def _llm_fallback(
        self,
        text:    str,
        context: MemoryContext,
        hint:    Optional[IntentResult] = None,
    ) -> IntentResult:
        categories = [c.value for c in IntentCategory if c != IntentCategory.UNKNOWN]

        history_lines = "\n".join(
            f"{m['role']}: {m['content'][:80]}"
            for m in context.recent_turns[-2:]
        ) if context.recent_turns else "(none)"

        hint_line = (
            f"Preliminary fast-path result: {hint.intent.value} "
            f"(confidence {hint.confidence:.2f})"
            if hint else ""
        )

        prompt = (
            f"Classify the following JARVIS voice command into exactly one category.\n"
            f"Available categories: {', '.join(categories)}\n\n"
            f"Command: {text}\n\n"
            f"Recent conversation:\n{history_lines}\n\n"
            f"{hint_line}\n\n"
            f"Return JSON only — no explanation:\n"
            f'{{"intent":"CATEGORY","confidence":0.0,'
            f'"entities":{{}},"sub_intents":[],'
            f'"requires_clarification":false,"clarification_prompt":null}}'
        )

        messages = [
            {
                "role":    "system",
                "content": (
                    "You are a JARVIS intent classifier. "
                    "Return only valid JSON matching the requested schema."
                ),
            },
            {"role": "user", "content": prompt},
        ]

        try:
            raw  = await self._llm_call(messages, 200)
            raw  = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
            data = json.loads(raw)

            try:
                intent = IntentCategory(data.get("intent", "UNKNOWN").upper())
            except ValueError:
                intent = IntentCategory.UNKNOWN

            sub_intents: List[IntentCategory] = []
            for s in data.get("sub_intents", []):
                try:
                    sub_intents.append(IntentCategory(s.upper()))
                except ValueError:
                    pass

            return IntentResult(
                intent                 = intent,
                confidence             = float(data.get("confidence", 0.60)),
                sub_intents            = sub_intents,
                entities               = data.get("entities", {}),
                requires_clarification = bool(data.get("requires_clarification", False)),
                clarification_prompt   = data.get("clarification_prompt"),
                raw_text               = text,
            )

        except Exception as exc:
            logger.warning(f"IntentClassifier LLM fallback failed: {exc}")
            if hint:
                return hint
            return IntentResult(
                intent     = IntentCategory.CONVERSATION,
                confidence = 0.50,
                raw_text   = text,
            )

    # ── Clarification detection ───────────────────────────────────────────────

    def _check_clarification(
        self,
        result:  IntentResult,
        text:    str,
        context: MemoryContext,
    ) -> IntentResult:
        if result.requires_clarification:
            return result

        if result.confidence < _CLARIFICATION_THRESHOLD:
            result.requires_clarification = True
            result.clarification_prompt   = (
                f"I'm not entirely sure what you mean, sir. "
                f"Could you clarify: \"{text[:80]}\"?"
            )
            return result

        # Unresolved pronouns with no conversation history to resolve them
        if _PRONOUNS.search(text) and not context.recent_turns:
            result.requires_clarification = True
            result.clarification_prompt   = (
                "Could you be more specific? "
                "I'm not sure what you're referring to, sir."
            )

        return result
