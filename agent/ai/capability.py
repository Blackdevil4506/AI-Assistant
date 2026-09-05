"""
jarvis/agent/ai/capability.py
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple

from jarvis.agent.ai.provider import AIProvider
from jarvis.agent.ai.provider import CapabilitySet as ProviderCapabilitySet
from jarvis.agent.ai.provider import ProviderCapability

logger = logging.getLogger(__name__)


# ── Extended capability vocabulary ────────────────────────────────────────────
# Superset of provider.ProviderCapability — finer-grained, used internally
# by capability matching / scoring without altering the AIProvider contract.

class Capability(str, Enum):
    TEXT_GENERATION     = "TEXT_GENERATION"
    REASONING           = "REASONING"
    CODING              = "CODING"
    TOOL_CALLING        = "TOOL_CALLING"
    JSON_MODE           = "JSON_MODE"
    STREAMING           = "STREAMING"
    LONG_CONTEXT        = "LONG_CONTEXT"
    VISION              = "VISION"
    IMAGE_UNDERSTANDING = "IMAGE_UNDERSTANDING"
    IMAGE_GENERATION    = "IMAGE_GENERATION"     # reserved — future
    EMBEDDINGS          = "EMBEDDINGS"
    SPEECH_INPUT        = "SPEECH_INPUT"          # reserved — future
    SPEECH_OUTPUT       = "SPEECH_OUTPUT"         # reserved — future
    STRUCTURED_OUTPUT   = "STRUCTURED_OUTPUT"
    BATCH_INFERENCE     = "BATCH_INFERENCE"
    MULTIMODAL_INPUT    = "MULTIMODAL_INPUT"


# Bridges the existing AIProvider.capabilities() contract (provider.py,
# not modified) onto the richer Capability vocabulary used for matching.
_PROVIDER_TO_CAPABILITY: Dict[ProviderCapability, Set[Capability]] = {
    ProviderCapability.TOOL_CALLING:     {Capability.TOOL_CALLING},
    ProviderCapability.VISION:           {Capability.VISION, Capability.MULTIMODAL_INPUT},
    ProviderCapability.JSON_MODE:        {Capability.JSON_MODE, Capability.STRUCTURED_OUTPUT},
    ProviderCapability.STREAMING:        {Capability.STREAMING},
    ProviderCapability.LONG_CONTEXT:     {Capability.LONG_CONTEXT},
    ProviderCapability.EMBEDDINGS:       {Capability.EMBEDDINGS},
    ProviderCapability.REASONING:        {Capability.REASONING},
    ProviderCapability.CODING:           {Capability.CODING},
    ProviderCapability.IMAGE_GENERATION: {Capability.IMAGE_GENERATION},
    ProviderCapability.SPEECH:           {Capability.SPEECH_INPUT, Capability.SPEECH_OUTPUT},
}


# ── CapabilitySet ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CapabilitySet:
    """
    Richer capability description used by capability matching and scoring.
    Distinct from provider.CapabilitySet (the AIProvider contract type) —
    bridged via from_provider(), never replacing it.
    """

    supported:             Set[Capability] = field(default_factory=set)
    context_window_tokens: int             = 8_000
    max_output_tokens:     int             = 4_096
    supports_batch:        bool            = False

    def has(self, capability: Capability) -> bool:
        return capability in self.supported

    def has_all(self, required: Set[Capability]) -> bool:
        return required.issubset(self.supported)

    def has_any(self, required: Set[Capability]) -> bool:
        return bool(required & self.supported)

    def missing(self, required: Set[Capability]) -> Set[Capability]:
        return required - self.supported

    def supports_context(self, needed_tokens: int) -> bool:
        return self.context_window_tokens >= needed_tokens

    @classmethod
    def from_provider(
        cls,
        pcs:            ProviderCapabilitySet,
        supports_batch: bool = False,
    ) -> "CapabilitySet":
        """Bridge an AIProvider's native provider.CapabilitySet into this richer type."""
        expanded: Set[Capability] = {Capability.TEXT_GENERATION}
        for pc in pcs.supported:
            expanded |= _PROVIDER_TO_CAPABILITY.get(pc, set())
        return cls(
            supported             = expanded,
            context_window_tokens = pcs.context_window_tokens,
            max_output_tokens     = pcs.max_output_tokens,
            supports_batch        = supports_batch,
        )

    @classmethod
    def from_provider_instance(cls, provider: AIProvider) -> "CapabilitySet":
        return cls.from_provider(provider.capabilities())


# ── Requirement ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CapabilityRequirement:
    """
    What a caller (typically the future ProviderRouter) needs from a provider
    for a given request. `required` must all be present for compatibility;
    `preferred` are nice-to-have and only affect scoring, not eligibility.
    """

    required:                 Set[Capability] = field(default_factory=set)
    preferred:                Set[Capability] = field(default_factory=set)
    minimum_context_tokens:   int              = 0
    minimum_output_tokens:    int              = 0
    require_batch:            bool             = False

    @classmethod
    def none(cls) -> "CapabilityRequirement":
        """No specific requirements — every provider is trivially compatible."""
        return cls()

    @classmethod
    def for_tool_use(cls, minimum_context_tokens: int = 0) -> "CapabilityRequirement":
        return cls(
            required               = {Capability.TOOL_CALLING},
            minimum_context_tokens = minimum_context_tokens,
        )

    @classmethod
    def for_vision(cls) -> "CapabilityRequirement":
        return cls(required={Capability.VISION, Capability.MULTIMODAL_INPUT})

    @classmethod
    def for_coding(cls) -> "CapabilityRequirement":
        return cls(
            required  = {Capability.CODING},
            preferred = {Capability.LONG_CONTEXT, Capability.TOOL_CALLING},
        )


# ── Matcher ───────────────────────────────────────────────────────────────────

class CapabilityMatcher:
    """
    Stateless compatibility checking and scoring between a CapabilitySet
    and a CapabilityRequirement. Pure functions — no provider state, no
    network calls, fully reusable by the future ProviderRouter and by
    ProviderCapabilityMatrix below.
    """

    # ── Compatibility ─────────────────────────────────────────────────────────

    @staticmethod
    def is_compatible(
        capset:      CapabilitySet,
        requirement: CapabilityRequirement,
    ) -> bool:
        """
        Minimum-requirement matching: every `required` capability must be
        present, the context window and output token ceiling must meet the
        stated minimums, and batch support must match if required.
        """
        if not capset.has_all(requirement.required):
            return False
        if requirement.minimum_context_tokens and not capset.supports_context(
            requirement.minimum_context_tokens
        ):
            return False
        if requirement.minimum_output_tokens and capset.max_output_tokens < requirement.minimum_output_tokens:
            return False
        if requirement.require_batch and not capset.supports_batch:
            return False
        return True

    @staticmethod
    def is_exact_match(
        capset:      CapabilitySet,
        requirement: CapabilityRequirement,
    ) -> bool:
        """Strict matching: capset must support required AND ALL preferred capabilities."""
        return (
            CapabilityMatcher.is_compatible(capset, requirement)
            and capset.has_all(requirement.preferred)
        )

    @staticmethod
    def missing_for(
        capset:      CapabilitySet,
        requirement: CapabilityRequirement,
    ) -> Set[Capability]:
        """Required capabilities the capset lacks (empty set if fully compatible)."""
        return capset.missing(requirement.required)

    # ── Scoring ───────────────────────────────────────────────────────────────

    @staticmethod
    def score(
        capset:      CapabilitySet,
        requirement: CapabilityRequirement,
    ) -> float:
        """
        Compatibility score in [0.0, 1.0].

          0.0  — fails a hard requirement (missing required capability,
                 insufficient context/output window, or batch mismatch)
          0.6  — meets all hard requirements, no preferred capabilities met
          up to 1.0 — bonus for each preferred capability satisfied and
                 for context-window headroom beyond the stated minimum
        """
        if not CapabilityMatcher.is_compatible(capset, requirement):
            return 0.0

        score = 0.6

        if requirement.preferred:
            satisfied = len(requirement.preferred & capset.supported)
            score += 0.3 * (satisfied / len(requirement.preferred))
        else:
            score += 0.3   # no preferences stated — treat as fully satisfied

        if requirement.minimum_context_tokens:
            headroom = capset.context_window_tokens - requirement.minimum_context_tokens
            if headroom > 0:
                bonus = min(0.1, headroom / max(requirement.minimum_context_tokens, 1) * 0.1)
                score += bonus

        return round(min(1.0, score), 4)

    # ── Filtering / ranking (informational utilities — not selection) ─────────

    @staticmethod
    def filter(
        providers:   List[AIProvider],
        requirement: CapabilityRequirement,
    ) -> List[AIProvider]:
        """Return only providers whose capabilities satisfy `requirement`."""
        return [
            p for p in providers
            if CapabilityMatcher.is_compatible(
                CapabilitySet.from_provider_instance(p), requirement
            )
        ]

    @staticmethod
    def rank(
        providers:   List[AIProvider],
        requirement: CapabilityRequirement,
    ) -> List[Tuple[AIProvider, float]]:
        """
        Sort compatible providers by capability-match score, descending.
        Informational only — does not consider quota, health, latency, or
        cost. The future ProviderRouter/ProviderScorer combines this score
        with those other signals to make the final selection.
        """
        scored = [
            (p, CapabilityMatcher.score(CapabilitySet.from_provider_instance(p), requirement))
            for p in providers
        ]
        scored = [(p, s) for p, s in scored if s > 0.0]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored


# ── ProviderCapabilityMatrix ───────────────────────────────────────────────────

class ProviderCapabilityMatrix:
    """
    Aggregated view of capability sets across every known provider.
    Built once from a list of AIProvider instances (typically sourced
    from ProviderRegistry.list()) and queried repeatedly without
    re-deriving each provider's CapabilitySet on every call.

    Usage:
        matrix = ProviderCapabilityMatrix(registry.list())
        matrix.supports("claude", Capability.VISION)
        matrix.compare("claude", "groq")
        matrix.missing_capabilities("groq", CapabilityRequirement.for_vision())
        matrix.score("claude", CapabilityRequirement.for_coding())
    """

    def __init__(self, providers: Optional[List[AIProvider]] = None) -> None:
        self._capsets: Dict[str, CapabilitySet] = {}
        if providers:
            self.build_from_providers(providers)

    # ── Construction ──────────────────────────────────────────────────────────

    def build_from_providers(self, providers: List[AIProvider]) -> None:
        for provider in providers:
            try:
                self._capsets[provider.name] = CapabilitySet.from_provider_instance(provider)
            except Exception as exc:
                logger.warning(
                    f"[capability_matrix] could not derive capabilities for "
                    f"'{provider.name}': {exc}"
                )

    def add(self, provider: AIProvider) -> None:
        self._capsets[provider.name] = CapabilitySet.from_provider_instance(provider)

    def remove(self, provider_name: str) -> bool:
        return self._capsets.pop(provider_name, None) is not None

    # ── Queries ───────────────────────────────────────────────────────────────

    def supports(self, provider_name: str, capability: Capability) -> bool:
        capset = self._capsets.get(provider_name)
        return capset.has(capability) if capset else False

    def compare(self, provider_a: str, provider_b: str) -> Dict[str, object]:
        """
        Diff the capability sets of two providers.

        Returns:
            {
              "only_in_a":    {capability names unique to provider_a},
              "only_in_b":    {capability names unique to provider_b},
              "shared":       {capability names both support},
              "context_diff": context_window_a - context_window_b,
            }
        """
        a = self._capsets.get(provider_a)
        b = self._capsets.get(provider_b)
        if a is None or b is None:
            missing = provider_a if a is None else provider_b
            raise KeyError(f"Provider '{missing}' not present in capability matrix.")

        return {
            "only_in_a":    sorted(c.value for c in (a.supported - b.supported)),
            "only_in_b":    sorted(c.value for c in (b.supported - a.supported)),
            "shared":       sorted(c.value for c in (a.supported & b.supported)),
            "context_diff": a.context_window_tokens - b.context_window_tokens,
        }

    def missing_capabilities(
        self,
        provider_name: str,
        requirement:   CapabilityRequirement,
    ) -> Set[Capability]:
        capset = self._capsets.get(provider_name)
        if capset is None:
            return set(requirement.required)
        return CapabilityMatcher.missing_for(capset, requirement)

    def score(
        self,
        provider_name: str,
        requirement:   CapabilityRequirement,
    ) -> float:
        capset = self._capsets.get(provider_name)
        if capset is None:
            return 0.0
        return CapabilityMatcher.score(capset, requirement)

    def is_compatible(
        self,
        provider_name: str,
        requirement:   CapabilityRequirement,
    ) -> bool:
        capset = self._capsets.get(provider_name)
        if capset is None:
            return False
        return CapabilityMatcher.is_compatible(capset, requirement)

    def capability_set(self, provider_name: str) -> Optional[CapabilitySet]:
        return self._capsets.get(provider_name)

    # ── Introspection ─────────────────────────────────────────────────────────

    def providers_with(self, capability: Capability) -> List[str]:
        return [name for name, cs in self._capsets.items() if cs.has(capability)]

    def all_capabilities_present(self) -> Set[Capability]:
        result: Set[Capability] = set()
        for cs in self._capsets.values():
            result |= cs.supported
        return result

    def known_providers(self) -> List[str]:
        return list(self._capsets.keys())

    def __len__(self) -> int:
        return len(self._capsets)

    def __contains__(self, provider_name: str) -> bool:
        return provider_name in self._capsets

    def __repr__(self) -> str:
        return f"<ProviderCapabilityMatrix providers={len(self._capsets)}>"
