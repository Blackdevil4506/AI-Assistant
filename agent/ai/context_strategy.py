"""
jarvis/agent/ai/context_strategy.py
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Awaitable, TYPE_CHECKING

from jarvis.agent.ai.provider import AIMessage, AIModelInfo

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager
    from jarvis.memory.types import MemoryContext

logger = logging.getLogger(__name__)

# Rough token estimator: 4 chars ≈ 1 token for English prose
_CHARS_PER_TOKEN = 4

# Safety margin: stay this far below the model's hard context ceiling
_CONTEXT_SAFETY_MARGIN = 0.90

SummarizeFn = Callable[[List[AIMessage]], Awaitable[str]]


# ── Enums ─────────────────────────────────────────────────────────────────────

class ContextStrategy(str, Enum):
    FULL            = "FULL"           # pass entire history; raise if it overflows
    SLIDING_WINDOW  = "SLIDING_WINDOW" # keep the N most-recent messages
    SUMMARIZE_OLDEST= "SUMMARIZE_OLDEST" # compress the oldest messages into one summary
    RETRIEVAL       = "RETRIEVAL"      # augment with memory context; trim to fit
    SPLIT           = "SPLIT"          # split oversized context into sequential chunks
    COMPRESS        = "COMPRESS"       # hook for future semantic compression
    AUTO            = "AUTO"           # choose strategy automatically per available headroom


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass
class ContextWindow:
    """
    Per-provider context window specification.
    Derived from AIModelInfo at build time; stored per provider name
    inside ContextManager so the same ContextManager works across many
    providers simultaneously without re-querying models() on every call.
    """
    provider_name:   str
    model_name:      str
    max_tokens:      int
    max_output:      int
    safe_budget:     int   = field(init=False)

    def __post_init__(self) -> None:
        self.safe_budget = int(self.max_tokens * _CONTEXT_SAFETY_MARGIN)

    def available_for_context(self, reserved_output: int = 0) -> int:
        return max(0, self.safe_budget - reserved_output)

    @classmethod
    def from_model_info(cls, info: AIModelInfo) -> "ContextWindow":
        return cls(
            provider_name = info.provider_name,
            model_name    = info.name,
            max_tokens    = info.context_window,
            max_output    = info.max_output_tokens,
        )

    @classmethod
    def default(cls, provider_name: str = "unknown") -> "ContextWindow":
        return cls(provider_name=provider_name, model_name="default",
                   max_tokens=8_000, max_output=2_048)


@dataclass
class ContextPlan:
    """
    Describes how messages were shaped for a specific provider call.
    Returned by ContextManager.build_context() so callers can log or
    react to the trimming strategy that was applied.
    """
    messages:         List[AIMessage]
    strategy_applied: ContextStrategy
    original_count:   int
    final_count:      int
    estimated_tokens: int
    budget_tokens:    int
    was_trimmed:      bool
    was_summarized:   bool
    rag_injected:     bool
    summary_text:     Optional[str]  = None

    @property
    def headroom_tokens(self) -> int:
        return max(0, self.budget_tokens - self.estimated_tokens)


# ── ContextManager ────────────────────────────────────────────────────────────

class ContextManager:
    """
    Provider-agnostic conversation context builder.

    Responsibilities:
      - Estimate how many tokens a message list will use.
      - Select a trimming/augmentation strategy that fits within the
        target provider's context window.
      - Execute that strategy, returning a ContextPlan.
      - Expose hooks for RAG injection (via MemoryManager) and
        LLM-driven summarization (via an injected async callable).

    None of the injected collaborators are required — ContextManager
    degrades gracefully to SLIDING_WINDOW trimming when they are absent.

    Usage:
        cm = ContextManager(
            summarize_fn  = my_llm_summarize,
            memory        = memory_manager,
            default_strategy = ContextStrategy.AUTO,
        )
        plan = await cm.build_context(messages, window, strategy=ContextStrategy.AUTO)
        response = await provider.generate(AIRequest(messages=plan.messages, ...))
    """

    def __init__(
        self,
        summarize_fn:     Optional[SummarizeFn]   = None,
        memory:           "Optional[MemoryManager]" = None,
        default_strategy: ContextStrategy           = ContextStrategy.AUTO,
        window_registry:  Optional[Dict[str, ContextWindow]] = None,
    ) -> None:
        self._summarize_fn    = summarize_fn
        self._memory          = memory
        self._default_strategy = default_strategy
        self._windows: Dict[str, ContextWindow] = window_registry or {}

    # ── Window registry ───────────────────────────────────────────────────────

    def register_window(self, window: ContextWindow) -> None:
        self._windows[window.provider_name] = window

    def register_from_model(self, model_info: AIModelInfo) -> None:
        self._windows[model_info.provider_name] = ContextWindow.from_model_info(model_info)

    def provider_context_limit(self, provider_name: str) -> int:
        w = self._windows.get(provider_name)
        return w.max_tokens if w else 8_000

    def _get_window(self, provider_name: str) -> ContextWindow:
        return self._windows.get(provider_name) or ContextWindow.default(provider_name)

    # ── Public API ────────────────────────────────────────────────────────────

    async def build_context(
        self,
        messages:         List[AIMessage],
        provider_name:    str,
        strategy:         Optional[ContextStrategy]   = None,
        reserved_output:  int                          = 512,
        query:            Optional[str]               = None,
        rag_top_k:        int                          = 3,
    ) -> ContextPlan:
        """
        Shape `messages` so they fit within `provider_name`'s context window.

        Args:
            messages:        Full conversation history including system prompt.
            provider_name:   Used to look up the registered ContextWindow.
            strategy:        Override; falls back to self._default_strategy → AUTO.
            reserved_output: Tokens reserved for the model's response.
            query:           Current user query — used by RETRIEVAL strategy for
                             semantic memory retrieval.
            rag_top_k:       How many memory chunks to inject in RETRIEVAL mode.

        Returns:
            ContextPlan with the final message list and metadata.
        """
        strat   = strategy or self._default_strategy
        window  = self._get_window(provider_name)
        budget  = window.available_for_context(reserved_output)
        orig    = len(messages)
        tokens  = self.estimate_tokens(messages)

        rag_injected = False

        # ── AUTO selection ────────────────────────────────────────────────────
        if strat == ContextStrategy.AUTO:
            strat = self._auto_select(tokens, budget)

        # ── RETRIEVAL — inject memory before trimming ─────────────────────────
        if strat == ContextStrategy.RETRIEVAL and query and self._memory:
            messages, rag_injected = await self._inject_rag(messages, query, rag_top_k, budget)
            tokens = self.estimate_tokens(messages)

        # ── SUMMARIZE_OLDEST ──────────────────────────────────────────────────
        summary_text: Optional[str] = None
        was_summarized = False
        if strat == ContextStrategy.SUMMARIZE_OLDEST and tokens > budget:
            messages, summary_text = await self._summarize_oldest(messages, budget)
            was_summarized = summary_text is not None
            tokens = self.estimate_tokens(messages)

        # ── SLIDING_WINDOW / fallback trim ────────────────────────────────────
        messages = self.trim_context(messages, budget)
        tokens   = self.estimate_tokens(messages)

        return ContextPlan(
            messages          = messages,
            strategy_applied  = strat,
            original_count    = orig,
            final_count       = len(messages),
            estimated_tokens  = tokens,
            budget_tokens     = budget,
            was_trimmed       = len(messages) < orig,
            was_summarized    = was_summarized,
            rag_injected      = rag_injected,
            summary_text      = summary_text,
        )

    def estimate_tokens(self, messages: List[AIMessage]) -> int:
        """Estimate token consumption for a list of messages including visual inputs."""
        total_chars = sum(len(m.content) + len(m.role) + 4 for m in messages)
        # Conservative token estimation for images (standard ~258 tokens per image for vision models)
        image_tokens = sum(len(m.images) * 258 for m in messages if m.images)
        return max(1, (total_chars // _CHARS_PER_TOKEN) + image_tokens)

    def trim_context(
        self,
        messages: List[AIMessage],
        budget:   int,
    ) -> List[AIMessage]:
        """
        Sliding-window trim: preserve the system message (first message if
        role=="system") and drop the oldest non-system messages until the
        history fits within `budget` tokens.
        """
        if self.estimate_tokens(messages) <= budget:
            return messages

        system: List[AIMessage] = [m for m in messages if m.role == "system"]
        rest:   List[AIMessage] = [m for m in messages if m.role != "system"]

        # Drop oldest from the non-system window
        while rest and self.estimate_tokens(system + rest) > budget:
            rest.pop(0)

        trimmed = system + rest
        logger.debug(
            f"[context] trimmed {len(messages)} → {len(trimmed)} messages "
            f"({self.estimate_tokens(trimmed)} / {budget} tokens)"
        )
        return trimmed

    async def summarize_context(
        self,
        messages: List[AIMessage],
    ) -> Optional[str]:
        """
        Compress `messages` into a single summary string via the injected
        summarize_fn. Returns None when no summarizer is available.
        """
        if not self._summarize_fn:
            return None
        if not messages:
            return None
        try:
            return await self._summarize_fn(messages)
        except Exception as exc:
            logger.warning(f"[context] summarize_fn failed: {exc}")
            return None

    def split_context(
        self,
        messages: List[AIMessage],
        budget:   int,
    ) -> List[List[AIMessage]]:
        """
        Divide `messages` into sequential chunks each fitting within `budget`
        tokens. Useful for multi-pass processing of very long conversations.
        Always includes the system message as the first entry of every chunk.
        """
        system = [m for m in messages if m.role == "system"]
        rest   = [m for m in messages if m.role != "system"]

        chunks:  List[List[AIMessage]] = []
        current: List[AIMessage]       = list(system)

        for msg in rest:
            probe = current + [msg]
            if self.estimate_tokens(probe) > budget and len(current) > len(system):
                chunks.append(current)
                current = list(system) + [msg]
            else:
                current = probe

        if current:
            chunks.append(current)

        return chunks

    def context_statistics(
        self,
        messages:      List[AIMessage],
        provider_name: str,
    ) -> Dict[str, Any]:
        window = self._get_window(provider_name)
        tokens = self.estimate_tokens(messages)
        return {
            "provider":       provider_name,
            "model":          window.model_name,
            "max_tokens":     window.max_tokens,
            "safe_budget":    window.safe_budget,
            "estimated_tokens": tokens,
            "headroom_tokens":  max(0, window.safe_budget - tokens),
            "utilization_pct":  round(tokens / window.max_tokens * 100, 1),
            "message_count":  len(messages),
            "system_messages": sum(1 for m in messages if m.role == "system"),
            "user_messages":   sum(1 for m in messages if m.role == "user"),
            "assistant_messages": sum(1 for m in messages if m.role == "assistant"),
        }

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _auto_select(self, tokens: int, budget: int) -> ContextStrategy:
        utilization = tokens / budget if budget else 1.0
        if utilization <= 0.75:
            return ContextStrategy.FULL
        if self._summarize_fn and utilization > 0.90:
            return ContextStrategy.SUMMARIZE_OLDEST
        if self._memory:
            return ContextStrategy.RETRIEVAL
        return ContextStrategy.SLIDING_WINDOW

    async def _inject_rag(
        self,
        messages: List[AIMessage],
        query:    str,
        top_k:    int,
        budget:   int,
    ) -> tuple[List[AIMessage], bool]:
        """Retrieve relevant memory chunks and prepend as a system context block."""
        try:
            ctx: "MemoryContext" = await self._memory.get_context(query)
            block = ctx.to_prompt_block()
            if not block.strip():
                return messages, False

            token_cost = len(block) // _CHARS_PER_TOKEN
            if self.estimate_tokens(messages) + token_cost > budget:
                return messages, False

            system_msg = AIMessage(
                role    = "system",
                content = f"[Retrieved context for this request]\n{block}",
            )
            # Insert after the primary system message if one exists, else prepend
            first_non_system = next(
                (i for i, m in enumerate(messages) if m.role != "system"), 0
            )
            augmented = messages[:first_non_system] + [system_msg] + messages[first_non_system:]
            return augmented, True

        except Exception as exc:
            logger.debug(f"[context] RAG injection failed: {exc}")
            return messages, False

    async def _summarize_oldest(
        self,
        messages: List[AIMessage],
        budget:   int,
    ) -> tuple[List[AIMessage], Optional[str]]:
        """Replace the oldest 20% of non-system messages with a summary entry."""
        system = [m for m in messages if m.role == "system"]
        rest   = [m for m in messages if m.role != "system"]

        n_to_summarize = max(1, int(len(rest) * 0.20))
        oldest   = rest[:n_to_summarize]
        remaining = rest[n_to_summarize:]

        summary_text = await self.summarize_context(oldest)
        if not summary_text:
            return messages, None

        summary_msg = AIMessage(
            role    = "system",
            content = f"[Earlier conversation summary]: {summary_text}",
        )
        rebuilt = system + [summary_msg] + remaining
        logger.info(
            f"[context] summarized {n_to_summarize} messages → 1 summary entry "
            f"({self.estimate_tokens(rebuilt)} tokens after)"
        )
        return rebuilt, summary_text
