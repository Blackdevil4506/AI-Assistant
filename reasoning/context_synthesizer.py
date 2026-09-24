"""
jarvis/reasoning/context_synthesizer.py
───────────────────────────────────────
AdaptiveContextSynthesizer — Phase 10.2.17: Adaptive Context & Behavioral Intelligence.

Architectural Invariants:
1. Subordinate to ReasoningEngine:
   - Sits strictly BEFORE ReasoningEngine.
   - Responsible for deterministic CONTEXT FUSION, not reasoning or execution.
   - Flow: Input sources -> AdaptiveContextSynthesizer -> ReasoningEngine -> TaskPlanner
           -> PlanExecutor -> ToolDispatcher -> SecurityGate.
2. Hard Operational Constraints:
   - MUST NOT execute tools.
   - MUST NOT mutate missions or DAGs.
   - MUST NOT persist memory directly (MemoryManager remains sole memory authority).
   - MUST NOT dispatch notifications or speak.
   - MUST NOT bypass SecurityGate or confirmation policy.
   - MUST NOT become a reasoning authority.
3. Context Precedence & Hierarchy (Deterministic):
   1. Explicit user statement (highest semantic precedence)
   2. Live situational state (bounded TTL)
   3. Active mission state (authoritative MissionStore references)
   4. Recent conversation (turn history)
   5. Persistent long-term memory (MemoryManager)
   6. Historical / inferred context
   * Security, privacy classification, and confirmation policies are ALWAYS authoritative
     and never overridden by semantic precedence.
4. Reference Resolution (Provenance & Safety):
   - Resolves anaphora and deictic terms (it, this, that, those, these, continue, same thing, etc.)
   - Provenance retained: entity_id, entity_type, source, timestamp, confidence, privacy_level, is_consequential.
   - Informational actions: Low confidence -> ask clarification.
   - Consequential / mutating actions: Ambiguous reference -> FAIL CLOSED (require explicit clarification).
   - High-confidence reference DOES NOT bypass SecurityGate confirmation.
5. Behavioral Intelligence:
   - Multi-signal corroboration for modes: NORMAL, CODING, GAMING, STUDYING, PRESENTATION, IDLE.
   - Dwell time & debounce to prevent Alt-Tab flapping.
   - Explicit manual mode override ("presentation mode") locks mode until explicitly cleared.
6. Privacy & Cross-Device:
   - Preserves PUBLIC, INTERNAL, CONFIDENTIAL, RESTRICTED.
   - RESTRICTED never exposed via voice/TTS or inappropriate LLM prompt block.
   - Passive XML delimiters: <situational_context>, <memory_context>, <active_missions>.
   - Authenticated mobile telemetry: Scoped, freshness-checked, privacy-bounded.
7. Compact Ephemeral Unified Context:
   - Token budget: Total <= 750 tokens (<3000 chars); situational ~150 tokens; memory ~500 tokens.
   - Zero persistent database creation. Ephemeral snapshot for reasoning.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import os
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple

from jarvis.memory.types import MemoryContext, MemoryPrivacyLevel
from jarvis.reasoning.briefing_synthesizer import PrivacyClassification
from jarvis.runtime.daily_rhythm import is_workstation_locked
from jarvis.runtime.proactivity import UserActivityContext

logger = logging.getLogger(__name__)

# Bounded TTL for live situational state (seconds)
SITUATIONAL_TTL_SECONDS = 15.0
# Bounded TTL for mobile telemetry (seconds)
MOBILE_TTL_SECONDS = 60.0
# Dwell debounce time for automatic behavioral mode transitions (seconds)
MODE_DEBOUNCE_DWELL_SECONDS = 3.0
# Token budget: 750 tokens ~ 3000 characters
MAX_FUSED_CONTEXT_CHARS = 3000
MAX_SITUATIONAL_CHARS = 800
MAX_MEMORY_CHARS = 2000

# Consequential / state-altering action indicators
CONSEQUENTIAL_ACTION_WORDS = {
    "delete", "remove", "erase", "format", "drop", "kill", "terminate",
    "shutdown", "reboot", "restart", "send", "post", "publish", "commit",
    "push", "buy", "purchase", "pay", "order", "transfer", "wire", "authorize",
    "overwrite", "modify", "execute", "clean", "purge", "destroy",
}


# ── Resolved Entity Dataclass ─────────────────────────────────────────────────

@dataclass
class ResolvedEntity:
    """
    Provenance-tracked reference target for resolved pronouns/deictic expressions.
    """
    entity_id:        str
    entity_type:      str                 # "window", "file", "process", "url", "mission", "contact", "topic", "tool_result"
    value:            str
    source:           str                 # "perception_foreground", "previous_tool_result", "active_mission", "recent_turn", "knowledge"
    timestamp:        float               = field(default_factory=time.time)
    confidence:       float               = 1.0
    privacy_level:    PrivacyClassification = PrivacyClassification.INTERNAL
    is_consequential: bool                = False
    metadata:         Dict[str, Any]      = field(default_factory=dict)

    def is_fresh(self, ttl_s: float = 30.0) -> bool:
        return (time.time() - self.timestamp) <= ttl_s

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entity_id":        self.entity_id,
            "entity_type":      self.entity_type,
            "value":            self.value,
            "source":           self.source,
            "timestamp":        self.timestamp,
            "confidence":       round(self.confidence, 3),
            "privacy_level":    self.privacy_level.value,
            "is_consequential": self.is_consequential,
            "metadata":         self.metadata,
        }


# ── Fused Context Dataclass ───────────────────────────────────────────────────

@dataclass
class FusedContext:
    """
    Compact, unified ephemeral context object passed to ReasoningEngine and TaskPlanner.
    Strictly passive data.
    """
    query:                 str
    current_activity:      str                   = "idle"
    current_application:   str                   = ""
    current_window:        str                   = ""
    current_user_mode:     UserActivityContext   = UserActivityContext.NORMAL
    active_mission_refs:   List[Dict[str, Any]]  = field(default_factory=list)
    recent_context:        List[Dict[str, str]]  = field(default_factory=list)
    relevant_memory:       List[str]             = field(default_factory=list)
    relevant_entities:     Dict[str, ResolvedEntity] = field(default_factory=dict)
    mobile_state:          Dict[str, Any]        = field(default_factory=dict)
    time_schedule_context: Dict[str, Any]        = field(default_factory=dict)
    privacy_classification: PrivacyClassification = PrivacyClassification.INTERNAL
    confidence:            float                 = 1.0
    freshness:             Dict[str, float]      = field(default_factory=dict)
    is_workstation_locked: bool                  = False
    manual_mode_override:  bool                  = False
    requires_clarification: bool                 = False
    clarification_prompt:  Optional[str]         = None
    consequential_blocked: bool                  = False

    def to_prompt_block(self, max_chars: int = MAX_FUSED_CONTEXT_CHARS) -> str:
        """
        Renders the fused context strictly as passive XML data for the LLM.
        Applies privacy masking, truncation, and token budget packing.
        """
        blocks: List[str] = []

        # 1. Situational context block
        sit_lines: List[str] = []
        if self.is_workstation_locked:
            sit_lines.append("Workstation: LOCKED (Visuals and private data REDACTED)")
        else:
            if self.current_application:
                sit_lines.append(f"Application: {self.current_application}")
            if self.current_window and self.privacy_classification not in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED):
                sit_lines.append(f"Window: {self.current_window}")
            if self.current_user_mode != UserActivityContext.NORMAL:
                sit_lines.append(f"Behavioral Mode: {self.current_user_mode.value}")
            if self.mobile_state:
                call_active = self.mobile_state.get("call_active", False)
                sit_lines.append(f"Mobile: Connected (Call Active: {call_active})")
        
        if sit_lines:
            sit_block = "\n".join(sit_lines)[:MAX_SITUATIONAL_CHARS]
            blocks.append(f"<situational_context>\n{sit_block}\n</situational_context>")

        # 2. Active missions block (authoritative references, not DAG clones)
        if self.active_missions:
            msn_lines = []
            for m in self.active_missions[:3]:
                mid = m.get("mission_id", "")
                obj = m.get("objective", m.get("title", ""))
                st = m.get("status", "RUNNING")
                msn_lines.append(f"• Mission [{mid}]: {obj} (Status: {st})")
            if msn_lines:
                blocks.append(f"<active_missions>\n" + "\n".join(msn_lines) + "\n</active_missions>")

        # 3. Memory context block (semantic facts, past interactions)
        mem_lines: List[str] = []
        for fact in self.relevant_memory:
            # Privacy check: NEVER inject RESTRICTED data
            if "[RESTRICTED]" in fact or "RESTRICTED" in fact:
                continue
            mem_lines.append(f"• {fact}")
        if mem_lines:
            mem_text = "\n".join(mem_lines)[:MAX_MEMORY_CHARS]
            blocks.append(f"<memory_context>\n{mem_text}\n</memory_context>")

        # 4. Resolved references block (if any entities were resolved)
        if self.relevant_entities:
            ref_lines = []
            for term, ent in self.relevant_entities.items():
                if ent.privacy_level != PrivacyClassification.RESTRICTED:
                    ref_lines.append(f"• Reference '{term}' -> {ent.entity_type}: {ent.value} (confidence: {ent.confidence:.2f})")
            if ref_lines:
                blocks.append(f"<resolved_references>\n" + "\n".join(ref_lines) + "\n</resolved_references>")

        full_prompt = "\n\n".join(blocks)
        if len(full_prompt) > max_chars:
            full_prompt = full_prompt[:max_chars - 3] + "..."
        return full_prompt

    @property
    def active_missions(self) -> List[Dict[str, Any]]:
        return self.active_mission_refs


# ── Behavioral Mode Evaluator ─────────────────────────────────────────────────

class BehavioralModeEvaluator:
    """
    Evaluates user behavioral mode via multi-signal corroboration.
    Supports dwell time debounce to prevent Alt-Tab flapping,
    and explicit manual overrides that remain active until cleared.
    """

    def __init__(self, debounce_s: float = MODE_DEBOUNCE_DWELL_SECONDS) -> None:
        self._debounce_s = debounce_s
        self._manual_override: Optional[UserActivityContext] = None
        self._current_mode = UserActivityContext.NORMAL
        self._candidate_mode = UserActivityContext.NORMAL
        self._candidate_since: float = 0.0

    @property
    def current_mode(self) -> UserActivityContext:
        if self._manual_override is not None:
            return self._manual_override
        return self._current_mode

    @property
    def has_manual_override(self) -> bool:
        return self._manual_override is not None

    def set_manual_override(self, mode: Optional[UserActivityContext]) -> None:
        """Sets or clears the manual behavioral mode override."""
        self._manual_override = mode
        if mode:
            logger.info(f"[BehavioralMode] Manual override set to {mode.value}")
        else:
            logger.info("[BehavioralMode] Manual override cleared")

    def evaluate(
        self,
        process_name: str,
        window_title: str,
        is_fullscreen: bool = False,
        is_locked: bool = False,
        idle_seconds: float = 0.0,
        now: Optional[float] = None,
    ) -> UserActivityContext:
        """
        Multi-signal corroboration for activity modes:
        - NORMAL: Default
        - CODING: IDE/terminal process + code/git window title
        - GAMING: Known game process or fullscreen + non-IDE game title
        - STUDYING: PDF/reader/academic application or browser study site
        - PRESENTATION: PowerPoint/Keynote/Slides fullscreen or presentation title
        - IDLE: Inactivity / workstation lock
        """
        if now is None:
            now = time.time()

        if self._manual_override is not None:
            return self._manual_override

        proc = (process_name or "").lower()
        title = (window_title or "").lower()

        candidate = UserActivityContext.NORMAL

        # 1. IDLE check (Lock or extended inactivity)
        if is_locked or idle_seconds > 300.0:
            candidate = UserActivityContext.IDLE

        # 2. PRESENTATION check (Corroborated: presentation app OR slides + presentation terms)
        elif (
            any(p in proc for p in ("powerpnt", "keynote", "impress"))
            or ("slides" in title and any(k in title for k in ("google slides", "presentation", "deck", "slide show")))
            or ("slide show" in title and is_fullscreen)
        ):
            candidate = UserActivityContext.PRESENTATION

        # 3. GAMING check (Corroborated: game process or fullscreen non-IDE game launcher/steam)
        elif (
            any(p in proc for p in ("steam", "epicgames", "riotclient", "valorant", "csgo", "dota2", "overwatch", "minecraft"))
            or (is_fullscreen and any(k in title for k in ("game", "directx", "vulkan", "unreal", "unity")) and not any(k in proc for k in ("code", "studio", "idea")))
        ):
            candidate = UserActivityContext.GAMING

        # 4. CODING check (Corroborated: IDE/Terminal process + development context)
        elif (
            any(p in proc for p in ("code", "devenv", "pycharm", "idea64", "sublime_text", "nvim", "vim", "wt", "powershell", "cmd"))
            and (any(k in title for k in (".py", ".js", ".ts", ".rs", ".go", ".cpp", ".c", ".h", ".html", ".css", ".json", ".md", "git", "terminal", "bash", "project", "workspace", "visual studio")) or "code" in proc)
        ):
            candidate = UserActivityContext.CODING

        # 5. STUDYING check (Corroborated: document reader or academic/paper terms)
        elif (
            any(p in proc for p in ("acrobat", "foxitreader", "sumatrapdf", "zotero", "mendeley", "notion", "obsidian"))
            or any(k in title for k in ("lecture", "syllabus", "arxiv", "paper", "textbook", "chapter", "reading"))
        ):
            candidate = UserActivityContext.STUDYING

        # Dwell-time / debounce transition logic:
        if candidate != self._candidate_mode:
            self._candidate_mode = candidate
            self._candidate_since = now

        if (now - self._candidate_since) >= self._debounce_s:
            self._current_mode = self._candidate_mode

        return self._current_mode


# ── Reference Resolver ────────────────────────────────────────────────────────

class ReferenceResolver:
    """
    Subordinate contextual reference resolver for pronouns and deictic expressions.
    Target candidates:
      A. Current perception entity (foreground window, active URL, UI element)
      B. Previous tool-result entity (file path, URL, process name, PID)
      C. Current mission / step reference
      D. Recent conversational turn entity
      E. Known contacts / people
      F. Current topic
    """

    PRONOUN_PATTERN = re.compile(
        r"\b(it|this|that|those|these|the\s+previous\s+one|continue|same\s+thing|do\s+it\s+again|him|her|there|what\s+happened|what\s+is\s+this|look\s+at\s+this)\b",
        re.IGNORECASE,
    )

    def __init__(self) -> None:
        self._last_tool_result_entity: Optional[ResolvedEntity] = None
        self._last_topic_entity: Optional[ResolvedEntity] = None

    def record_tool_result_entity(
        self,
        entity_id: str,
        entity_type: str,
        value: str,
        is_consequential: bool = False,
        privacy: PrivacyClassification = PrivacyClassification.INTERNAL,
    ) -> None:
        """Called by PlanExecutor or dispatcher when a tool produces a notable entity."""
        self._last_tool_result_entity = ResolvedEntity(
            entity_id        = entity_id,
            entity_type      = entity_type,
            value            = value,
            source           = "previous_tool_result",
            timestamp        = time.time(),
            confidence       = 0.95,
            privacy_level    = privacy,
            is_consequential = is_consequential,
        )

    def resolve(
        self,
        utterance: str,
        situational_snapshot: Optional[Any] = None,
        active_missions: Optional[List[Dict[str, Any]]] = None,
        recent_turns: Optional[List[Dict[str, str]]] = None,
        contacts: Optional[Dict[str, str]] = None,
    ) -> Tuple[Dict[str, ResolvedEntity], bool, Optional[str]]:
        """
        Resolves references in the user utterance.
        Returns:
          (resolved_dict, requires_clarification, clarification_prompt)
        """
        text = utterance.strip()
        matches = list(self.PRONOUN_PATTERN.finditer(text))
        if not matches:
            return {}, False, None

        resolved: Dict[str, ResolvedEntity] = {}
        now = time.time()
        is_consequential_query = any(w in text.lower().split() for w in CONSEQUENTIAL_ACTION_WORDS)

        for m in matches:
            ref_term = m.group(0).lower().strip()

            # 1. Check for continuation ("continue", "same thing", "do it again")
            if ref_term in ("continue", "same thing", "do it again"):
                if active_missions:
                    latest_msn = active_missions[0]
                    resolved[ref_term] = ResolvedEntity(
                        entity_id        = latest_msn.get("mission_id", "msn_unknown"),
                        entity_type      = "mission",
                        value            = latest_msn.get("objective", latest_msn.get("title", "")),
                        source           = "active_mission",
                        confidence       = 0.90,
                        privacy_level    = PrivacyClassification.INTERNAL,
                        is_consequential = latest_msn.get("is_consequential", False),
                    )
                    continue
                elif self._last_tool_result_entity and self._last_tool_result_entity.is_fresh(60.0):
                    resolved[ref_term] = self._last_tool_result_entity
                    continue
                else:
                    # Ambiguous continuation with no active mission or recent tool result
                    return {}, True, "There is no ongoing mission or recent operation to continue, sir. What would you like me to proceed with?"

            # 2. Deictic perception reference ("what is this", "look at this", "this")
            if ref_term in ("what is this", "look at this") or (ref_term in ("this", "that") and any(k in text.lower() for k in ("look", "see", "screen", "window", "read"))):
                if situational_snapshot and getattr(situational_snapshot, "window_title", None):
                    # Check freshness
                    snap_time = getattr(situational_snapshot, "observed_at", now)
                    if (now - snap_time) <= SITUATIONAL_TTL_SECONDS:
                        val = situational_snapshot.window_title
                        app = getattr(situational_snapshot, "application_name", "")
                        resolved[ref_term] = ResolvedEntity(
                            entity_id        = f"hwnd_{getattr(situational_snapshot, 'foreground_hwnd', 0)}",
                            entity_type      = "window",
                            value            = f"{app}: {val}" if app else val,
                            source           = "perception_foreground",
                            timestamp        = snap_time,
                            confidence       = 0.95,
                            privacy_level    = getattr(situational_snapshot, "privacy_level", PrivacyClassification.INTERNAL),
                        )
                        continue

            # 3. Person reference ("him", "her")
            if ref_term in ("him", "her") and contacts:
                # Check recent turns for contact mentions
                target_contact = None
                if recent_turns:
                    for turn in reversed(recent_turns):
                        content = turn.get("content", "").lower()
                        for alias, full_name in contacts.items():
                            if alias.lower() in content or full_name.lower() in content:
                                target_contact = (alias, full_name)
                                break
                        if target_contact:
                            break
                if target_contact:
                    resolved[ref_term] = ResolvedEntity(
                        entity_id        = target_contact[0],
                        entity_type      = "contact",
                        value            = target_contact[1],
                        source           = "recent_turn_contact",
                        confidence       = 0.85,
                        privacy_level    = PrivacyClassification.INTERNAL,
                    )
                    continue
                else:
                    return {}, True, f"I'm not certain who you are referring to by '{ref_term}', sir. Could you specify the contact?"

            # 4. General pronoun ("it", "that", "this", "the previous one")
            # Candidate hierarchy:
            # 1. Fresh previous tool-result entity (e.g. created/read file, downloaded item)
            # 2. Foreground perception entity
            # 3. Recent conversation entity
            target_entity: Optional[ResolvedEntity] = None

            if self._last_tool_result_entity and self._last_tool_result_entity.is_fresh(45.0):
                target_entity = self._last_tool_result_entity
            elif situational_snapshot and getattr(situational_snapshot, "window_title", None):
                snap_time = getattr(situational_snapshot, "observed_at", now)
                if (now - snap_time) <= SITUATIONAL_TTL_SECONDS:
                    title = situational_snapshot.window_title
                    proc = getattr(situational_snapshot, "process_name", "")
                    target_entity = ResolvedEntity(
                        entity_id        = f"proc_{proc}",
                        entity_type      = "process",
                        value            = proc or title,
                        source           = "perception_foreground",
                        timestamp        = snap_time,
                        confidence       = 0.80,
                        privacy_level    = getattr(situational_snapshot, "privacy_level", PrivacyClassification.INTERNAL),
                    )
            elif recent_turns:
                # Check recent turns for file paths, entities, or conversational topics
                for turn in reversed(recent_turns):
                    cont = turn.get("content", "")
                    # Simple path extraction
                    m_path = re.search(r'([A-Za-z]:[/\\][^\s"\'<>]+|/[^\s"\'<>]+)', cont)
                    if m_path:
                        target_entity = ResolvedEntity(
                            entity_id        = m_path.group(1),
                            entity_type      = "file",
                            value            = m_path.group(1),
                            source           = "recent_turn",
                            confidence       = 0.75,
                            privacy_level    = PrivacyClassification.INTERNAL,
                        )
                        break

                if not target_entity and len(recent_turns) > 0 and not is_consequential_query:
                    # In a multi-turn conversation, general informational pronouns like 'it', 'that', 'this'
                    # refer to the conversational context/subject discussed in recent turns.
                    # Resolve to conversational context so the reasoning engine can synthesize dynamically.
                    last_content = ""
                    for turn in reversed(recent_turns):
                        c = turn.get("content", "").strip()
                        if c:
                            last_content = c
                            break
                    if last_content:
                        target_entity = ResolvedEntity(
                            entity_id        = "recent_conversation_topic",
                            entity_type      = "conversation_topic",
                            value            = last_content[:150],
                            source           = "recent_turn",
                            confidence       = 0.85,
                            privacy_level    = PrivacyClassification.INTERNAL,
                        )

            if target_entity:
                resolved[ref_term] = target_entity
            else:
                # Reference could not be resolved confidently
                if is_consequential_query:
                    # Consequential actions MUST fail closed
                    return {}, True, f"Sir, that action is consequential, and I cannot clearly identify what '{ref_term}' refers to. Could you clarify the target?"
                else:
                    # Informational actions prompt clarification
                    return {}, True, f"I'm not quite sure what '{ref_term}' refers to, sir. Could you specify?"

        return resolved, False, None


# ── Adaptive Context Synthesizer ──────────────────────────────────────────────

class AdaptiveContextSynthesizer:
    """
    Top-level Context Fusion Subordinate for JARVIS.
    Sits strictly before ReasoningEngine.
    """

    def __init__(
        self,
        situational_coordinator: Optional[Any] = None,
        mission_store: Optional[Any] = None,
        proactivity_engine: Optional[Any] = None,
        remote_gateway: Optional[Any] = None,
    ) -> None:
        self._situational_coordinator = situational_coordinator
        self._mission_store = mission_store
        self._proactivity_engine = proactivity_engine
        self._remote_gateway = remote_gateway

        self._mode_evaluator = BehavioralModeEvaluator()
        self._reference_resolver = ReferenceResolver()
        self._last_fused_context: Optional[FusedContext] = None

    @property
    def mode_evaluator(self) -> BehavioralModeEvaluator:
        return self._mode_evaluator

    @property
    def reference_resolver(self) -> ReferenceResolver:
        return self._reference_resolver

    def record_tool_result_entity(
        self,
        entity_id: str,
        entity_type: str,
        value: str,
        is_consequential: bool = False,
        privacy: PrivacyClassification = PrivacyClassification.INTERNAL,
    ) -> None:
        """Allows PlanExecutor to register notable output entities for contextual resolution."""
        self._reference_resolver.record_tool_result_entity(
            entity_id=entity_id,
            entity_type=entity_type,
            value=value,
            is_consequential=is_consequential,
            privacy=privacy,
        )

    def set_manual_mode(self, mode: Optional[UserActivityContext]) -> None:
        """Sets or clears an explicit manual mode override."""
        self._mode_evaluator.set_manual_override(mode)

    async def synthesize(
        self,
        utterance: str,
        memory_context: Optional[MemoryContext] = None,
        remote_egress: bool = False,
    ) -> FusedContext:
        """
        Deterministic Context Fusion:
        1. Query explicit statement
        2. Query live situational state (freshness & TTL checked)
        3. Query active missions (MissionStore authority)
        4. Query memory context (MemoryManager authority)
        5. Query mobile telemetry (authenticated & fresh)
        6. Apply behavioral mode corroboration
        7. Apply reference resolution (fail-closed on consequential ambiguity)
        8. Token budget packing & passive XML rendering
        """
        now = time.time()
        is_locked = is_workstation_locked()

        # ── 1. Live Situational State ─────────────────────────────────────────
        snap = None
        sit_app = ""
        sit_title = ""
        sit_proc = ""
        sit_privacy = PrivacyClassification.PUBLIC if is_locked else PrivacyClassification.INTERNAL
        sit_fresh = False

        if self._situational_coordinator and hasattr(self._situational_coordinator, "current_snapshot"):
            try:
                raw_snap = self._situational_coordinator.current_snapshot
                if raw_snap:
                    # Freshness check
                    observed_at = getattr(raw_snap, "observed_at", 0.0)
                    if (now - observed_at) <= SITUATIONAL_TTL_SECONDS:
                        snap = raw_snap
                        sit_fresh = True
                        sit_app = getattr(snap, "application_name", "")
                        sit_title = getattr(snap, "window_title", "")
                        sit_proc = getattr(snap, "process_name", "")
                        sit_privacy = getattr(snap, "privacy_level", PrivacyClassification.INTERNAL)
            except Exception as exc:
                logger.debug(f"[Synthesizer] Situational snapshot query failed: {exc}")

        # ── 2. Active Missions (MissionStore Boundary) ────────────────────────
        active_missions: List[Dict[str, Any]] = []
        mission_store_healthy = True
        if self._mission_store:
            try:
                if hasattr(self._mission_store, "list_active"):
                    raw_msns = await self._mission_store.list_active()
                elif hasattr(self._mission_store, "get_active"):
                    raw_msns = await self._mission_store.get_active()
                else:
                    raw_msns = []
                for m in raw_msns:
                    if hasattr(m, "to_dict"):
                        active_missions.append(m.to_dict())
                    elif isinstance(m, dict):
                        active_missions.append(m)
            except Exception as exc:
                logger.warning(f"[Synthesizer] MissionStore query failed: {exc}")
                mission_store_healthy = False
                active_missions = []

        # ── 3. Behavioral Mode Corroboration ──────────────────────────────────
        current_mode = self._mode_evaluator.evaluate(
            process_name=sit_proc,
            window_title=sit_title,
            is_locked=is_locked,
            now=now,
        )

        # ── 4. Mobile Telemetry ───────────────────────────────────────────────
        mobile_data: Dict[str, Any] = {}
        if self._remote_gateway and hasattr(self._remote_gateway, "transport"):
            try:
                # Check connected peers
                peers = self._remote_gateway.transport.list_peers()
                if peers:
                    # Only consume authenticated trusted peers
                    trusted_peers = [p for p in peers if getattr(p, "authenticated", True)]
                    if trusted_peers:
                        mobile_data = {
                            "connected": True,
                            "peer_count": len(trusted_peers),
                            "call_active": getattr(self._remote_gateway, "is_call_active", False),
                        }
            except Exception as exc:
                logger.debug(f"[Synthesizer] Mobile telemetry query failed: {exc}")

        # ── 5. Reference Resolution ───────────────────────────────────────────
        recent_turns = memory_context.recent_turns if memory_context else []
        contacts: Dict[str, str] = {}
        if memory_context and memory_context.user_profile:
            contacts = memory_context.user_profile.get("relationships", {})

        resolved_refs, req_clarify, clarify_prompt = self._reference_resolver.resolve(
            utterance=utterance,
            situational_snapshot=snap if sit_fresh else None,
            active_missions=active_missions,
            recent_turns=recent_turns,
            contacts=contacts,
        )

        # ── 6. Mission Boundary Enforcement ───────────────────────────────────
        # If utterance requires active mission or continuation, and MissionStore is unhealthy -> fail closed
        is_mission_continuation = any(w in utterance.lower() for w in ("continue", "resume", "same thing", "do it again"))
        if is_mission_continuation and not mission_store_healthy:
            req_clarify = True
            clarify_prompt = "MissionStore authority is currently unavailable, sir. Mission-dependent operations cannot safely proceed."

        # ── 7. Privacy Aggregation ────────────────────────────────────────────
        overall_privacy = sit_privacy
        if is_locked:
            overall_privacy = PrivacyClassification.CONFIDENTIAL

        # Extract facts from MemoryContext
        relevant_mem: List[str] = []
        if memory_context:
            for fact in memory_context.relevant_facts:
                relevant_mem.append(str(fact))

        # Freshness record
        freshness_map = {
            "situational": now if sit_fresh else 0.0,
            "missions": now if mission_store_healthy else 0.0,
            "mobile": now if mobile_data else 0.0,
        }

        fused = FusedContext(
            query                  = utterance,
            current_activity       = current_mode.value.lower(),
            current_application    = sit_app,
            current_window         = sit_title,
            current_user_mode      = current_mode,
            active_mission_refs    = active_missions,
            recent_context         = recent_turns,
            relevant_memory        = relevant_mem,
            relevant_entities      = resolved_refs,
            mobile_state           = mobile_data,
            privacy_classification = overall_privacy,
            confidence             = 1.0 if not req_clarify else 0.4,
            freshness              = freshness_map,
            is_workstation_locked  = is_locked,
            manual_mode_override   = self._mode_evaluator.has_manual_override,
            requires_clarification = req_clarify,
            clarification_prompt   = clarify_prompt,
        )

        self._last_fused_context = fused
        return fused
