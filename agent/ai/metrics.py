"""
jarvis/agent/ai/metrics.py
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_ROLLING_WINDOW   = 100   # samples kept per provider for rolling averages
_HISTORY_LIMIT    = 500   # total historical records per provider


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass
class RequestRecord:
    """Single call record stored in rolling history."""
    provider_name: str
    timestamp:     float
    latency_ms:    float
    tokens_in:     int
    tokens_out:    int
    success:       bool
    error_type:    Optional[str] = None


@dataclass
class ProviderMetrics:
    """
    Aggregated live metrics for a single provider.
    Updated on every record_request / record_response / record_failure call.
    """
    provider_name:          str
    total_requests:         int     = 0
    successful_requests:    int     = 0
    failed_requests:        int     = 0
    total_tokens_in:        int     = 0
    total_tokens_out:       int     = 0
    latency_samples:        Deque[float] = field(default_factory=lambda: deque(maxlen=_ROLLING_WINDOW))
    first_recorded_at:      Optional[float] = None
    last_recorded_at:       Optional[float] = None

    # ── Computed properties ───────────────────────────────────────────────────

    def success_rate(self) -> float:
        if self.total_requests == 0:
            return 0.0
        return round(self.successful_requests / self.total_requests, 4)

    def failure_rate(self) -> float:
        return round(1.0 - self.success_rate(), 4)

    def latency_avg_ms(self) -> float:
        samples = list(self.latency_samples)
        return round(sum(samples) / len(samples), 2) if samples else 0.0

    def latency_p50_ms(self) -> float:
        return self._percentile(50)

    def latency_p95_ms(self) -> float:
        return self._percentile(95)

    def latency_p99_ms(self) -> float:
        return self._percentile(99)

    def avg_tokens_per_request(self) -> float:
        total = self.total_tokens_in + self.total_tokens_out
        return round(total / self.total_requests, 1) if self.total_requests else 0.0

    def _percentile(self, pct: int) -> float:
        samples = sorted(self.latency_samples)
        if not samples:
            return 0.0
        idx = max(0, int(len(samples) * pct / 100) - 1)
        return round(samples[idx], 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_name":       self.provider_name,
            "total_requests":      self.total_requests,
            "successful_requests": self.successful_requests,
            "failed_requests":     self.failed_requests,
            "success_rate":        self.success_rate(),
            "failure_rate":        self.failure_rate(),
            "latency_avg_ms":      self.latency_avg_ms(),
            "latency_p50_ms":      self.latency_p50_ms(),
            "latency_p95_ms":      self.latency_p95_ms(),
            "latency_p99_ms":      self.latency_p99_ms(),
            "total_tokens_in":     self.total_tokens_in,
            "total_tokens_out":    self.total_tokens_out,
            "avg_tokens_per_req":  self.avg_tokens_per_request(),
            "first_recorded_at":   self.first_recorded_at,
            "last_recorded_at":    self.last_recorded_at,
        }


@dataclass
class ProviderScore:
    """
    Composite score for a provider at a given moment.
    All sub-scores are in [0.0, 1.0]; final is a weighted combination.
    """
    provider_name:    str
    capability_score: float = 0.0   # set externally by CapabilityMatcher
    health_score:     float = 0.0   # derived from consecutive failures / circuit state
    quota_score:      float = 0.0   # derived from remaining quota headroom
    latency_score:    float = 0.0   # derived from p95 vs. reference ceiling
    reliability_score: float = 0.0  # derived from success_rate
    final_score:      float = 0.0
    computed_at:      float = field(default_factory=time.time)

    # Weights — tunable without changing interface
    _W_CAPABILITY:   float = 0.25
    _W_HEALTH:       float = 0.25
    _W_QUOTA:        float = 0.20
    _W_LATENCY:      float = 0.15
    _W_RELIABILITY:  float = 0.15

    def compute(self) -> "ProviderScore":
        self.final_score = round(
            self.capability_score  * self._W_CAPABILITY  +
            self.health_score      * self._W_HEALTH       +
            self.quota_score       * self._W_QUOTA        +
            self.latency_score     * self._W_LATENCY      +
            self.reliability_score * self._W_RELIABILITY,
            4,
        )
        self.computed_at = time.time()
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_name":    self.provider_name,
            "capability_score": self.capability_score,
            "health_score":     self.health_score,
            "quota_score":      self.quota_score,
            "latency_score":    self.latency_score,
            "reliability_score": self.reliability_score,
            "final_score":      self.final_score,
            "computed_at":      self.computed_at,
        }


# ── MetricsCollector ──────────────────────────────────────────────────────────

class MetricsCollector:
    """
    Collects and aggregates per-provider AI call metrics.
    Pure in-memory. export_metrics() / import_metrics() provide
    persistence hooks for callers that want cross-restart continuity.

    Usage:
        mc = MetricsCollector()
        mc.record_request("groq", tokens_estimated=120)
        mc.record_response("groq", latency_ms=310, tokens_in=120, tokens_out=85)
        score = mc.provider_score("groq", capability_score=0.9, quota_score=0.8)
        ranking = mc.rank_providers()
    """

    # Ceiling used to normalize latency into a 0-1 score.
    # Requests faster than this score 1.0; at 2× this ceiling they score 0.0.
    _LATENCY_CEILING_MS: float = 2_000.0

    def __init__(self) -> None:
        self._metrics:  Dict[str, ProviderMetrics]      = {}
        self._history:  Dict[str, Deque[RequestRecord]] = {}
        self._pending:  Dict[str, float]                = {}  # name → request_start_ts

    # ── Recording ──────────────────────────────────────────────────────────────

    def record_request(
        self,
        provider_name:    str,
        tokens_estimated: int = 0,
    ) -> None:
        """Call immediately before a request is dispatched."""
        m = self._ensure(provider_name)
        m.total_requests += 1
        now = time.time()
        if m.first_recorded_at is None:
            m.first_recorded_at = now
        m.last_recorded_at = now
        m.total_tokens_in += tokens_estimated
        self._pending[provider_name] = time.monotonic()

    def record_response(
        self,
        provider_name: str,
        latency_ms:    Optional[float] = None,
        tokens_in:     int             = 0,
        tokens_out:    int             = 0,
    ) -> None:
        """Call after a successful response is received."""
        m = self._ensure(provider_name)
        m.successful_requests += 1
        m.total_tokens_in     += tokens_in
        m.total_tokens_out    += tokens_out
        m.last_recorded_at     = time.time()

        resolved_latency = latency_ms
        if resolved_latency is None:
            start = self._pending.pop(provider_name, None)
            resolved_latency = (time.monotonic() - start) * 1000.0 if start else 0.0
        else:
            self._pending.pop(provider_name, None)

        m.latency_samples.append(resolved_latency)
        self._append_history(provider_name, resolved_latency, tokens_in, tokens_out, success=True)

    def record_failure(
        self,
        provider_name: str,
        error_type:    Optional[str] = None,
    ) -> None:
        """Call when a request fails."""
        m = self._ensure(provider_name)
        m.failed_requests += 1
        m.last_recorded_at = time.time()
        self._pending.pop(provider_name, None)
        self._append_history(provider_name, 0.0, 0, 0, success=False, error_type=error_type)

    # ── Scoring ────────────────────────────────────────────────────────────────

    def provider_score(
        self,
        provider_name:    str,
        capability_score: float = 0.5,
        health_score:     float = 1.0,
        quota_score:      float = 1.0,
    ) -> ProviderScore:
        """
        Compute a composite ProviderScore.

        capability_score and health_score are passed in from
        CapabilityMatcher and HealthMonitor respectively — MetricsCollector
        only computes the metric-derived sub-scores (latency, reliability).
        """
        m = self._metrics.get(provider_name)

        latency_score = self._compute_latency_score(m)
        reliability   = m.success_rate() if m else 0.5

        return ProviderScore(
            provider_name     = provider_name,
            capability_score  = max(0.0, min(1.0, capability_score)),
            health_score      = max(0.0, min(1.0, health_score)),
            quota_score       = max(0.0, min(1.0, quota_score)),
            latency_score     = latency_score,
            reliability_score = reliability,
        ).compute()

    def rank_providers(
        self,
        provider_names:   Optional[List[str]]  = None,
        capability_scores: Optional[Dict[str, float]] = None,
        health_scores:     Optional[Dict[str, float]] = None,
        quota_scores:      Optional[Dict[str, float]] = None,
    ) -> List[Tuple[str, ProviderScore]]:
        """
        Return providers sorted by final_score descending.
        Any sub-score not provided defaults to 1.0 (neutral — does not penalize).
        """
        names = provider_names or list(self._metrics.keys())
        cs    = capability_scores or {}
        hs    = health_scores     or {}
        qs    = quota_scores      or {}

        scored = [
            (name, self.provider_score(
                name,
                capability_score = cs.get(name, 0.5),
                health_score     = hs.get(name, 1.0),
                quota_score      = qs.get(name, 1.0),
            ))
            for name in names
        ]
        scored.sort(key=lambda t: t[1].final_score, reverse=True)
        return scored

    # ── Queries ────────────────────────────────────────────────────────────────

    def provider_metrics(self, provider_name: str) -> Optional[ProviderMetrics]:
        return self._metrics.get(provider_name)

    def all_provider_metrics(self) -> Dict[str, ProviderMetrics]:
        return dict(self._metrics)

    def provider_history(
        self,
        provider_name: str,
        limit:         int = 50,
    ) -> List[RequestRecord]:
        hist = self._history.get(provider_name)
        if not hist:
            return []
        records = list(hist)
        return records[-limit:]

    # ── Persistence hooks ──────────────────────────────────────────────────────

    def export_metrics(self) -> Dict[str, Any]:
        """Serialize counters and latency samples for persistence."""
        return {
            name: {
                **m.to_dict(),
                "latency_samples": list(m.latency_samples),
            }
            for name, m in self._metrics.items()
        }

    def import_metrics(self, data: Dict[str, Any]) -> None:
        """Restore previously exported metrics."""
        for name, d in data.items():
            m = self._ensure(name)
            m.total_requests      = d.get("total_requests", 0)
            m.successful_requests = d.get("successful_requests", 0)
            m.failed_requests     = d.get("failed_requests", 0)
            m.total_tokens_in     = d.get("total_tokens_in", 0)
            m.total_tokens_out    = d.get("total_tokens_out", 0)
            m.first_recorded_at   = d.get("first_recorded_at")
            m.last_recorded_at    = d.get("last_recorded_at")
            for sample in d.get("latency_samples", []):
                m.latency_samples.append(float(sample))
        logger.info(f"[metrics] restored metrics for {len(data)} providers")

    def reset(self, provider_name: Optional[str] = None) -> None:
        """Reset counters for one provider or all providers."""
        if provider_name:
            self._metrics.pop(provider_name, None)
            self._history.pop(provider_name, None)
            self._pending.pop(provider_name, None)
        else:
            self._metrics.clear()
            self._history.clear()
            self._pending.clear()

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _ensure(self, name: str) -> ProviderMetrics:
        if name not in self._metrics:
            self._metrics[name] = ProviderMetrics(provider_name=name)
        if name not in self._history:
            self._history[name] = deque(maxlen=_HISTORY_LIMIT)
        return self._metrics[name]

    def _append_history(
        self,
        name:       str,
        latency_ms: float,
        tokens_in:  int,
        tokens_out: int,
        success:    bool,
        error_type: Optional[str] = None,
    ) -> None:
        self._history[name].append(RequestRecord(
            provider_name = name,
            timestamp     = time.time(),
            latency_ms    = latency_ms,
            tokens_in     = tokens_in,
            tokens_out    = tokens_out,
            success       = success,
            error_type    = error_type,
        ))

    def _compute_latency_score(self, m: Optional[ProviderMetrics]) -> float:
        if m is None or not m.latency_samples:
            return 0.5   # neutral — no data yet
        p95 = m.latency_p95_ms()
        if p95 <= 0:
            return 1.0
        ratio = p95 / self._LATENCY_CEILING_MS
        return round(max(0.0, min(1.0, 1.0 - ratio)), 4)
