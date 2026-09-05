"""
jarvis/agent/ai/router.py
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Dict, List, Optional, Set

from jarvis.agent.ai.provider import (
    AIProvider,
    AIProviderError,
    AIRateLimitError,
    AIRequest,
    AIResponse,
    AIStreamChunk,
    AITimeoutError,
    AIUnavailableError,
    ProviderCapability,
)
from jarvis.agent.ai.registry import ProviderRegistry
from jarvis.agent.ai.capability import (
    CapabilityMatcher,
    CapabilityRequirement,
    CapabilitySet,
)
from jarvis.agent.ai.quota_manager import QuotaManager
from jarvis.agent.ai.health_monitor import HealthMonitor, ProviderHealthStatus
from jarvis.agent.ai.metrics import MetricsCollector, ProviderScore

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_S    = 30.0
_DEFAULT_MAX_ATTEMPTS = 3
_RATE_LIMIT_COOLDOWN_S = 60.0
_LOCAL_PROVIDER_NAMES  = {"ollama"}   # extend as local providers are added


# ── Enums ─────────────────────────────────────────────────────────────────────

class RoutingStrategy(str, Enum):
    BEST_AVAILABLE      = "BEST_AVAILABLE"       # highest composite score
    LOWEST_LATENCY      = "LOWEST_LATENCY"       # minimize latency_score weight
    HIGHEST_QUALITY     = "HIGHEST_QUALITY"      # maximize capability_score weight
    FREE_FIRST          = "FREE_FIRST"           # prefer providers with quota headroom
    LOCAL_ONLY          = "LOCAL_ONLY"           # restrict to local providers (e.g. ollama)
    CLOUD_ONLY          = "CLOUD_ONLY"           # exclude local providers
    PREFERRED_PROVIDER  = "PREFERRED_PROVIDER"   # force one named provider, no fallback ranking
    ROUND_ROBIN         = "ROUND_ROBIN"          # cycle evenly across eligible providers
    FAILOVER            = "FAILOVER"             # ordered priority list, first healthy wins


# ── Request / decision dataclasses ────────────────────────────────────────────

@dataclass
class RoutingRequest:
    """
    Wraps an AIRequest with routing-specific preferences.
    This is the shape callers (AgentCore, ReasoningEngine) construct —
    AIRouter never receives a bare AIRequest without routing context.
    """
    ai_request:            AIRequest
    strategy:              RoutingStrategy            = RoutingStrategy.BEST_AVAILABLE
    required_capabilities: Set[ProviderCapability]     = field(default_factory=set)
    preferred_capabilities: Set[ProviderCapability]    = field(default_factory=set)
    preferred_provider:    Optional[str]               = None
    exclude_providers:     Set[str]                     = field(default_factory=set)
    timeout_s:             float                        = _DEFAULT_TIMEOUT_S
    max_attempts:          int                          = _DEFAULT_MAX_ATTEMPTS
    prefer_local:          bool                         = False

    def capability_requirement(self) -> CapabilityRequirement:
        from jarvis.agent.ai.capability import Capability, _PROVIDER_TO_CAPABILITY
        required: Set = set()
        preferred: Set = set()
        for pc in self.required_capabilities:
            required |= _PROVIDER_TO_CAPABILITY.get(pc, set())
        for pc in self.preferred_capabilities:
            preferred |= _PROVIDER_TO_CAPABILITY.get(pc, set())
        return CapabilityRequirement(required=required, preferred=preferred)


@dataclass
class RoutingDecision:
    """Result of AIRouter.route() — the selected provider and why."""
    selected_provider:  Optional[str]
    candidates:         List[str]                = field(default_factory=list)
    scores:             Dict[str, float]          = field(default_factory=dict)
    strategy_used:      RoutingStrategy           = RoutingStrategy.BEST_AVAILABLE
    reason:             str                       = ""
    excluded:           Dict[str, str]            = field(default_factory=dict)  # name -> exclusion reason
    decided_at:         float                     = field(default_factory=time.time)

    @property
    def has_candidate(self) -> bool:
        return self.selected_provider is not None


# ── AIRouter ──────────────────────────────────────────────────────────────────

class AIRouter:
    """
    Selects an AIProvider for a given RoutingRequest, executes the call
    with automatic retry/failover across ranked candidates, and records
    outcomes into QuotaManager / HealthMonitor / MetricsCollector.

    All collaborators are injected — AIRouter owns no provider instances
    itself and never imports a concrete provider adapter.

    Usage:
        router = AIRouter(registry, quota_manager, health_monitor, metrics)
        decision = await router.route(routing_request)
        response = await router.generate(routing_request)
    """

    def __init__(
        self,
        registry:       ProviderRegistry,
        quota_manager:  QuotaManager,
        health_monitor: HealthMonitor,
        metrics:        MetricsCollector,
        bus:            Any = None,
    ) -> None:
        self._registry = registry
        self._quota    = quota_manager
        self._health   = health_monitor
        self._metrics  = metrics
        self._bus      = bus

        self._round_robin_cursor: Dict[str, int] = {}   # strategy key -> index
        self._blacklist: Dict[str, str] = {}             # provider_name -> reason

    # ── Public API ────────────────────────────────────────────────────────────

    async def route(self, request: RoutingRequest) -> RoutingDecision:
        """
        Rank eligible providers for `request` without executing anything.
        Used by callers that want visibility into the decision before
        committing (and by generate()/stream() internally).
        """
        candidates, excluded = await self._eligible_candidates(request)

        if not candidates:
            return RoutingDecision(
                selected_provider = None,
                candidates        = [],
                strategy_used     = request.strategy,
                reason            = "no eligible providers",
                excluded          = excluded,
            )

        if request.strategy == RoutingStrategy.PREFERRED_PROVIDER:
            return self._decide_preferred(request, candidates, excluded)

        if request.strategy == RoutingStrategy.ROUND_ROBIN:
            return self._decide_round_robin(request, candidates, excluded)

        if request.strategy == RoutingStrategy.FAILOVER:
            return self._decide_failover(candidates, excluded, request.strategy)

        # Score-based strategies: BEST_AVAILABLE, LOWEST_LATENCY,
        # HIGHEST_QUALITY, FREE_FIRST, LOCAL_ONLY, CLOUD_ONLY
        return await self._decide_scored(request, candidates, excluded)

    async def generate(self, request: RoutingRequest) -> AIResponse:
        """
        Route and execute, retrying across ranked candidates on failure.
        Raises AIProviderError if every candidate is exhausted.
        """
        decision = await self.route(request)
        return await self.retry_with_fallback(request, decision)

    async def stream(self, request: RoutingRequest) -> AsyncIterator[AIStreamChunk]:
        """
        Route and execute a streaming call. Failover is only attempted
        before the first chunk is yielded — once streaming has begun,
        a mid-stream failure propagates to the caller rather than
        silently switching providers (which would corrupt partial output).
        """
        decision = await self.route(request)
        if not decision.has_candidate:
            raise AIUnavailableError("router", "no eligible providers for streaming request")

        ordered = [decision.selected_provider] + [
            c for c in decision.candidates if c != decision.selected_provider
        ]

        last_error: Optional[Exception] = None
        for name in ordered:
            provider = self._registry.get(name)
            if provider is None:
                continue
            first_chunk_yielded = False
            try:
                self._quota.record_request(name, request.ai_request.estimated_input_tokens())
                t0 = time.monotonic()
                async for chunk in provider.stream(request.ai_request):
                    first_chunk_yielded = True
                    yield chunk
                latency_ms = (time.monotonic() - t0) * 1000.0
                await self._health.record_success(name, latency_ms)
                self._metrics.record_response(name, latency_ms=latency_ms)
                self._quota.record_success(name)
                return
            except Exception as exc:
                if first_chunk_yielded:
                    raise   # mid-stream failure — do not silently retry
                last_error = exc
                await self._record_failure(name, exc)
                continue

        raise last_error or AIProviderError("router", "streaming failed for all candidates")

    async def retry_with_fallback(
        self,
        request:  RoutingRequest,
        decision: Optional[RoutingDecision] = None,
    ) -> AIResponse:
        """
        Attempt generation against the decision's ranked candidates in
        order, retrying up to request.max_attempts total across all
        candidates combined (not per-candidate).
        """
        if decision is None:
            decision = await self.route(request)

        if not decision.has_candidate:
            raise AIUnavailableError(
                "router",
                f"no eligible providers — excluded: {decision.excluded}",
            )

        ordered = [decision.selected_provider] + [
            c for c in decision.candidates if c != decision.selected_provider
        ]

        last_error: Optional[Exception] = None
        attempts = 0

        for name in ordered:
            if attempts >= request.max_attempts:
                break
            provider = self._registry.get(name)
            if provider is None:
                continue

            attempts += 1
            try:
                response = await self._call_with_timeout(provider, request)
                await self._record_success(name, response)
                await self._emit(
                    "ai.call_complete",
                    provider=name, attempts=attempts, strategy=decision.strategy_used.value,
                )
                return response

            except AIRateLimitError as exc:
                cooldown = exc.retry_after_s or _RATE_LIMIT_COOLDOWN_S
                self._quota.cooldown(name, cooldown, reason=str(exc))
                await self._record_failure(name, exc)
                last_error = exc
                continue

            except (AITimeoutError, AIUnavailableError, AIProviderError) as exc:
                await self._record_failure(name, exc)
                last_error = exc
                continue

            except Exception as exc:
                await self._record_failure(name, exc)
                last_error = exc
                continue

        await self._emit(
            "ai.call_failed",
            attempted=ordered[:attempts], strategy=decision.strategy_used.value,
            error=str(last_error) if last_error else "unknown",
        )
        raise last_error or AIProviderError("router", "all candidates exhausted")

    # ── Selection helpers ─────────────────────────────────────────────────────

    async def available_providers(self) -> List[str]:
        """Providers that are registered, enabled, and pass available()."""
        providers = await self._registry.list_available()
        return [p.name for p in providers]

    async def select_provider(self, request: RoutingRequest) -> Optional[str]:
        """Convenience wrapper — returns just the selected provider name."""
        decision = await self.route(request)
        return decision.selected_provider

    def provider_status(self, name: str) -> Dict[str, Any]:
        return {
            "registered":   self._registry.has(name),
            "enabled":      self._registry.is_enabled(name),
            "quota":        self._quota.provider_status(name),
            "health":       self._health.provider_status(name).value,
            "blacklisted":  name in self._blacklist,
            "blacklist_reason": self._blacklist.get(name),
        }

    def routing_statistics(self) -> Dict[str, Any]:
        return {
            "providers": {
                name: self.provider_status(name) for name in self._registry.names()
            },
            "blacklist": dict(self._blacklist),
            "metrics_summary": {
                name: m.to_dict()
                for name, m in self._metrics.all_provider_metrics().items()
            },
        }

    # ── Blacklisting ──────────────────────────────────────────────────────────

    def blacklist(self, name: str, reason: str = "") -> None:
        self._blacklist[name] = reason or "blacklisted"
        logger.warning(f"[router] blacklisted '{name}' — {self._blacklist[name]}")

    def unblacklist(self, name: str) -> bool:
        existed = self._blacklist.pop(name, None) is not None
        if existed:
            logger.info(f"[router] cleared blacklist for '{name}'")
        return existed

    # ── Eligibility resolution ────────────────────────────────────────────────

    async def _eligible_candidates(
        self,
        request: RoutingRequest,
    ) -> tuple[List[str], Dict[str, str]]:
        excluded: Dict[str, str] = {}
        available = await self._registry.list_available()

        eligible: List[str] = []
        requirement = request.capability_requirement()

        for provider in available:
            name = provider.name

            if name in request.exclude_providers:
                excluded[name] = "explicitly excluded by caller"
                continue
            if name in self._blacklist:
                excluded[name] = self._blacklist[name]
                continue
            if not self._quota.is_available(name):
                excluded[name] = "quota exhausted or in cooldown"
                continue
            if self._health.provider_status(name) == ProviderHealthStatus.UNHEALTHY:
                excluded[name] = "circuit open (unhealthy)"
                continue

            capset = CapabilitySet.from_provider_instance(provider)
            if not CapabilityMatcher.is_compatible(capset, requirement):
                missing = CapabilityMatcher.missing_for(capset, requirement)
                excluded[name] = f"missing capabilities: {sorted(c.value for c in missing)}"
                continue

            is_local = name in _LOCAL_PROVIDER_NAMES
            if request.strategy == RoutingStrategy.LOCAL_ONLY and not is_local:
                excluded[name] = "not a local provider"
                continue
            if request.strategy == RoutingStrategy.CLOUD_ONLY and is_local:
                excluded[name] = "local provider excluded by CLOUD_ONLY strategy"
                continue

            eligible.append(name)

        return eligible, excluded

    # ── Strategy implementations ──────────────────────────────────────────────

    def _decide_preferred(
        self,
        request:   RoutingRequest,
        candidates: List[str],
        excluded:  Dict[str, str],
    ) -> RoutingDecision:
        target = request.preferred_provider
        if target and target in candidates:
            return RoutingDecision(
                selected_provider = target,
                candidates        = [target],
                strategy_used     = RoutingStrategy.PREFERRED_PROVIDER,
                reason            = f"forced to preferred provider '{target}'",
                excluded          = excluded,
            )
        return RoutingDecision(
            selected_provider = None,
            candidates        = candidates,
            strategy_used     = RoutingStrategy.PREFERRED_PROVIDER,
            reason            = f"preferred provider '{target}' not eligible",
            excluded          = excluded,
        )

    def _decide_round_robin(
        self,
        request:    RoutingRequest,
        candidates: List[str],
        excluded:   Dict[str, str],
    ) -> RoutingDecision:
        key = ",".join(sorted(candidates))
        idx = self._round_robin_cursor.get(key, 0) % len(candidates)
        self._round_robin_cursor[key] = idx + 1
        ordered = candidates[idx:] + candidates[:idx]
        return RoutingDecision(
            selected_provider = ordered[0],
            candidates        = ordered,
            strategy_used     = RoutingStrategy.ROUND_ROBIN,
            reason            = f"round-robin index {idx}",
            excluded          = excluded,
        )

    def _decide_failover(
        self,
        candidates: List[str],
        excluded:   Dict[str, str],
        strategy:   RoutingStrategy,
    ) -> RoutingDecision:
        # Ordered priority — candidates already reflect registry insertion
        # order; first healthy/eligible entry wins.
        return RoutingDecision(
            selected_provider = candidates[0],
            candidates        = candidates,
            strategy_used     = strategy,
            reason            = "first eligible provider in priority order",
            excluded          = excluded,
        )

    async def _decide_scored(
        self,
        request:    RoutingRequest,
        candidates: List[str],
        excluded:   Dict[str, str],
    ) -> RoutingDecision:
        requirement = request.capability_requirement()
        scores: Dict[str, float] = {}

        for name in candidates:
            provider = self._registry.get(name)
            if provider is None:
                continue
            capset      = CapabilitySet.from_provider_instance(provider)
            cap_score   = CapabilityMatcher.score(capset, requirement)
            health_stat = self._health.provider_status(name)
            health_score = {
                ProviderHealthStatus.HEALTHY:  1.0,
                ProviderHealthStatus.DEGRADED: 0.6,
                ProviderHealthStatus.UNKNOWN:  0.7,
                ProviderHealthStatus.UNHEALTHY: 0.0,
            }.get(health_stat, 0.5)
            quota_remaining = self._quota.estimate_remaining(name)
            quota_score = self._quota_headroom_score(quota_remaining)

            score_obj = self._metrics.provider_score(
                name,
                capability_score = cap_score,
                health_score     = health_score,
                quota_score      = quota_score,
            )

            final = score_obj.final_score

            if request.strategy == RoutingStrategy.LOWEST_LATENCY:
                final = 0.7 * score_obj.latency_score + 0.3 * final
            elif request.strategy == RoutingStrategy.HIGHEST_QUALITY:
                final = 0.7 * cap_score + 0.3 * final
            elif request.strategy == RoutingStrategy.FREE_FIRST:
                final = 0.7 * quota_score + 0.3 * final

            if request.preferred_provider == name:
                final = min(1.0, final + 0.15)   # soft boost, not a hard override

            scores[name] = round(final, 4)

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        ranked_names = [name for name, _ in ranked]

        return RoutingDecision(
            selected_provider = ranked_names[0] if ranked_names else None,
            candidates        = ranked_names,
            scores            = scores,
            strategy_used     = request.strategy,
            reason            = f"scored ranking under {request.strategy.value}",
            excluded          = excluded,
        )

    @staticmethod
    def _quota_headroom_score(remaining: Dict[str, Optional[int]]) -> float:
        ratios = []
        for key in ("requests_today", "tokens_today"):
            val = remaining.get(key)
            if val is None:
                continue
            ratios.append(1.0 if val > 0 else 0.0)
        if not ratios:
            return 1.0   # unlimited / unconfigured — treat as full headroom
        return sum(ratios) / len(ratios)

    # ── Execution helper ──────────────────────────────────────────────────────

    async def _call_with_timeout(
        self,
        provider: AIProvider,
        request:  RoutingRequest,
    ) -> AIResponse:
        name = provider.name
        self._quota.record_request(name, request.ai_request.estimated_input_tokens())
        t0 = time.monotonic()
        try:
            response = await asyncio.wait_for(
                provider.generate(request.ai_request), timeout=request.timeout_s
            )
            response.latency_s = time.monotonic() - t0
            return response
        except asyncio.TimeoutError as exc:
            raise AITimeoutError(name, f"timed out after {request.timeout_s}s") from exc

    async def _record_success(self, name: str, response: AIResponse) -> None:
        latency_ms = response.latency_s * 1000.0
        await self._health.record_success(name, latency_ms)
        self._metrics.record_response(
            name,
            latency_ms = latency_ms,
            tokens_in  = response.prompt_tokens,
            tokens_out = response.completion_tokens,
        )
        self._quota.record_success(name, tokens_actual=response.total_tokens)

    async def _record_failure(self, name: str, exc: Exception) -> None:
        error_type = type(exc).__name__
        await self._health.record_failure(name, error=str(exc))
        self._metrics.record_failure(name, error_type=error_type)
        self._quota.record_failure(name, error_type=error_type)
        logger.warning(f"[router] '{name}' failed: {exc}")

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[router] bus emit failed for '{event}': {exc}")
