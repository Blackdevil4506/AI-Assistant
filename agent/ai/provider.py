"""
jarvis/agent/ai/provider.py
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import (
    Any,
    AsyncIterator,
    Dict,
    List,
    Optional,
    Set,
    TYPE_CHECKING,
    Union,
)

if TYPE_CHECKING:
    from jarvis.agent.ai.vision import AIImage



# ── Capability system ──────────────────────────────────────────────────────────

class ProviderCapability(str, Enum):
    TOOL_CALLING      = "TOOL_CALLING"
    VISION            = "VISION"
    JSON_MODE         = "JSON_MODE"
    STREAMING         = "STREAMING"
    LONG_CONTEXT      = "LONG_CONTEXT"
    EMBEDDINGS        = "EMBEDDINGS"
    REASONING         = "REASONING"
    CODING            = "CODING"
    IMAGE_GENERATION  = "IMAGE_GENERATION"   # reserved — future
    SPEECH            = "SPEECH"             # reserved — future


@dataclass(frozen=True)
class CapabilitySet:
    """
    Immutable declaration of what a provider/model can do.
    Constructed once per provider at registration time.
    """

    supported:             Set[ProviderCapability] = field(default_factory=set)
    context_window_tokens: int                      = 8_000
    max_output_tokens:     int                       = 4_096

    def has(self, capability: ProviderCapability) -> bool:
        return capability in self.supported

    def has_all(self, required: Set[ProviderCapability]) -> bool:
        return required.issubset(self.supported)

    def has_any(self, required: Set[ProviderCapability]) -> bool:
        return bool(required & self.supported)

    def missing(self, required: Set[ProviderCapability]) -> Set[ProviderCapability]:
        return required - self.supported

    def supports_long_context(self, needed_tokens: int) -> bool:
        return self.context_window_tokens >= needed_tokens


# ── Model metadata ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class AIModelInfo:
    """
    Static metadata for a single model offered by a provider.
    A provider may expose multiple models (e.g. claude-opus, claude-sonnet)
    each with its own AIModelInfo.
    """

    name:                 str
    provider_name:        str
    context_window:       int
    max_output_tokens:    int
    capabilities:         CapabilitySet
    cost_per_1k_input:    float = 0.0
    cost_per_1k_output:   float = 0.0
    currency:             str   = "USD"
    is_default:           bool  = False
    deprecated:           bool  = False


# ── Request / response shapes ─────────────────────────────────────────────────

@dataclass
class AIToolDefinition:
    """Provider-agnostic tool schema — mirrors OpenAI-style function calling."""
    name:        str
    description: str
    parameters:  Dict[str, Any] = field(default_factory=dict)


@dataclass
class AIToolCall:
    id:        str
    name:      str
    arguments: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AIMessage:
    role:    str    # "system" | "user" | "assistant" | "tool"
    content: str
    name:    Optional[str]                                  = None   # tool result attribution
    images:  Optional[List[Union["AIImage", bytes]]]        = None   # vision input
    tool_call_id: Optional[str]                             = None   # tool result correlation
    tool_calls: Optional[List[AIToolCall]]                  = None   # assistant tool calls

    def __post_init__(self) -> None:
        if self.images:
            from jarvis.agent.ai.vision import AIImage, VisionPreprocessor
            normalized = []
            for img in self.images:
                if isinstance(img, AIImage):
                    normalized.append(img)
                elif isinstance(img, (bytes, bytearray)):
                    normalized.append(VisionPreprocessor.preprocess(bytes(img)))
                else:
                    normalized.append(img)
            self.images = normalized


@dataclass
class AIRequest:
    """
    Provider-agnostic request. Built once by the caller (router/AgentCore)
    and adapted internally by each provider adapter into its own SDK shape.
    """

    messages:        List[AIMessage]
    model:           Optional[str]                  = None   # explicit override
    tools:           Optional[List[AIToolDefinition]] = None
    max_tokens:      int                              = 1024
    temperature:     float                            = 0.7
    json_mode:       bool                              = False
    stream:          bool                              = False
    stop_sequences:  Optional[List[str]]               = None
    metadata:        Dict[str, Any]                    = field(default_factory=dict)

    def required_capabilities(self) -> Set[ProviderCapability]:
        """Infer the capability set this request needs from a provider."""
        required: Set[ProviderCapability] = set()
        if self.tools:
            required.add(ProviderCapability.TOOL_CALLING)
        if self.json_mode:
            required.add(ProviderCapability.JSON_MODE)
        if self.stream:
            required.add(ProviderCapability.STREAMING)
        if any(m.images for m in self.messages):
            required.add(ProviderCapability.VISION)
        return required

    def estimated_input_tokens(self) -> int:
        """Rough estimate — 4 chars per token heuristic, replaced per-provider if needed."""
        total_chars = sum(len(m.content) for m in self.messages)
        return max(1, total_chars // 4)


@dataclass
class AICostEstimate:
    input_cost:  float
    output_cost: float
    total_cost:  float
    currency:    str = "USD"


@dataclass
class AIResponse:
    """
    Provider-agnostic response. Every concrete provider adapter is
    responsible for normalizing its SDK's native response into this shape.
    """

    text:               str
    provider_name:      str
    model_used:         str
    tool_calls:         List[AIToolCall]    = field(default_factory=list)
    prompt_tokens:      int                 = 0
    completion_tokens:  int                 = 0
    latency_s:          float               = 0.0
    cost_estimate:      Optional[AICostEstimate] = None
    finish_reason:      str                  = "stop"
    raw:                Optional[Any]        = None

    @property
    def has_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class AIStreamChunk:
    """
    Normalized streaming unit. Every provider's native SSE/streaming
    format is translated into this single shape before reaching callers.
    """

    delta_text:       str                       = ""
    tool_call_delta:  Optional[AIToolCall]       = None
    finish_reason:    Optional[str]              = None
    is_final:         bool                       = False
    provider_name:    str                        = ""
    model_used:       str                        = ""
    raw:              Optional[Any]              = None


@dataclass
class AIHealth:
    provider_name: str
    healthy:       bool
    latency_ms:    float                     = 0.0
    message:       str                       = ""
    checked_at:    datetime                  = field(default_factory=datetime.utcnow)
    details:       Dict[str, Any]            = field(default_factory=dict)


# ── Errors ────────────────────────────────────────────────────────────────────

class AIProviderError(Exception):
    """Base exception for all provider-layer failures."""

    def __init__(self, provider_name: str, message: str) -> None:
        self.provider_name = provider_name
        super().__init__(f"[{provider_name}] {message}")


class AIRateLimitError(AIProviderError):
    """Raised when a provider reports a rate-limit / quota-exceeded condition."""

    def __init__(
        self,
        provider_name:  str,
        message:        str,
        retry_after_s:  Optional[float] = None,
    ) -> None:
        self.retry_after_s = retry_after_s
        super().__init__(provider_name, message)


class AITimeoutError(AIProviderError):
    """Raised when a provider call exceeds its allotted timeout."""
    pass


class AIUnavailableError(AIProviderError):
    """Raised when a provider is unreachable or has no valid credentials."""
    pass


# ── AIProvider contract ────────────────────────────────────────────────────────

class AIProvider(ABC):
    """
    Abstract contract every concrete provider adapter must implement.

    Subclasses live in agent/ai/providers/ (claude.py, openai.py, groq.py, …)
    and translate their vendor SDK into this shape. Nothing outside
    agent/ai/ ever imports a concrete subclass directly — only this
    interface, via ProviderRegistry and ProviderRouter.

    Example:
        class GroqProvider(AIProvider):
            name = "groq"

            async def generate(self, request: AIRequest) -> AIResponse:
                ...

            async def stream(self, request: AIRequest) -> AsyncIterator[AIStreamChunk]:
                ...
    """

    name: str = "unnamed"

    # ── Core generation ───────────────────────────────────────────────────────

    @abstractmethod
    async def generate(self, request: AIRequest) -> AIResponse:
        """
        Run a synchronous (non-streaming) generation call.
        Must raise AIRateLimitError / AITimeoutError / AIUnavailableError /
        AIProviderError on failure rather than returning a malformed response.
        """
        ...

    @abstractmethod
    async def stream(self, request: AIRequest) -> AsyncIterator[AIStreamChunk]:
        """
        Run a streaming generation call.
        Yields normalized AIStreamChunk objects; the final chunk must have
        is_final=True and finish_reason set.
        """
        ...
        yield  # pragma: no cover — abstract generator marker

    # ── Liveness / availability ───────────────────────────────────────────────

    @abstractmethod
    async def health(self) -> AIHealth:
        """
        Perform a lightweight liveness check (e.g. a minimal API ping).
        Should not consume meaningful quota. Called periodically by
        ProviderHealthMonitor, not on the hot request path.
        """
        ...

    @abstractmethod
    async def available(self) -> bool:
        """
        Fast synchronous-feeling check: are credentials present and is
        this provider currently enabled for use? Does not necessarily
        perform a network call — health() is the network-verifying check.
        """
        ...

    # ── Capability / model introspection ──────────────────────────────────────

    @abstractmethod
    def capabilities(self) -> CapabilitySet:
        """
        Return the capability set for this provider's default/primary model.
        Used by CapabilityMatcher before this provider is even considered
        as a candidate for a given AIRequest.
        """
        ...

    @abstractmethod
    def models(self) -> List[AIModelInfo]:
        """Return every model this provider offers, with per-model metadata."""
        ...

    # ── Cost ──────────────────────────────────────────────────────────────────

    @abstractmethod
    def estimate_cost(self, request: AIRequest) -> AICostEstimate:
        """
        Estimate the cost of fulfilling this request before sending it.
        Used by ProviderScorer to factor cost into provider ranking, and
        by QuotaManager to project free-tier consumption.
        """
        ...

    # ── Shared helpers (not abstract — available to all subclasses) ──────────

    def supports(self, capability: ProviderCapability) -> bool:
        return self.capabilities().has(capability)

    def default_model(self) -> Optional[AIModelInfo]:
        for m in self.models():
            if m.is_default:
                return m
        models = self.models()
        return models[0] if models else None

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name!r}>"
