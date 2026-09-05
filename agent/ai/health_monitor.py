"""
jarvis/agent/ai/health_monitor.py
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from jarvis.agent.ai.provider import AIProvider, AIHealth

logger = logging.getLogger(__name__)

_DEFAULT_INTERVAL_S      = 60.0
_DEFAULT_TIMEOUT_S       = 5.0
_CIRCUIT_OPEN_THRESHOLD  = 3      # consecutive failures before circuit opens
_CIRCUIT_HALF_OPEN_S     = 30.0   # seconds before a circuit tries recovery


# ── Enums ─────────────────────────────────────────────────────────────────────

class ProviderHealthStatus(str, Enum):
    HEALTHY    = "HEALTHY"
    DEGRADED   = "DEGRADED"     # partial failures or elevated latency
    UNHEALTHY  = "UNHEALTHY"    # circuit open — excluded from routing
    UNKNOWN    = "UNKNOWN"      # never checked yet


class CircuitState(str, Enum):
    CLOSED    = "CLOSED"        # normal operation
    OPEN      = "OPEN"          # failing — requests blocked
    HALF_OPEN = "HALF_OPEN"     # probing for recovery


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass
class HealthCheckResult:
    provider_name:  str
    healthy:        bool
    latency_ms:     float
    message:        str            = ""
    checked_at:     float          = field(default_factory=time.time)
    error:          Optional[str]  = None


@dataclass
class HealthMetrics:
    provider_name:       str
    total_checks:        int     = 0
    successful_checks:   int     = 0
    failed_checks:       int     = 0
    consecutive_failures: int    = 0
    consecutive_successes: int   = 0
    latency_samples:     List[float] = field(default_factory=list)
    uptime_start:        float   = field(default_factory=time.time)
    last_success_at:     Optional[float] = None
    last_failure_at:     Optional[float] = None
    circuit_state:       CircuitState    = CircuitState.CLOSED
    circuit_opened_at:   Optional[float] = None

    # Latency statistics
    def latency_avg_ms(self) -> float:
        return sum(self._last_n(50)) / len(self._last_n(50)) if self._last_n(50) else 0.0

    def latency_p95_ms(self) -> float:
        samples = sorted(self._last_n(50))
        if not samples:
            return 0.0
        idx = max(0, int(len(samples) * 0.95) - 1)
        return samples[idx]

    def success_rate(self) -> float:
        return round(self.successful_checks / self.total_checks, 4) if self.total_checks else 0.0

    def uptime_s(self) -> float:
        return time.time() - self.uptime_start

    def _last_n(self, n: int) -> List[float]:
        return self.latency_samples[-n:]


# ── HealthMonitor ─────────────────────────────────────────────────────────────

class HealthMonitor:
    """
    Periodic health monitor for AI providers.

    Implements a circuit-breaker per provider:
      CLOSED     → normal polling; consecutive failures open the circuit
      OPEN       → provider excluded from routing; reopens to HALF_OPEN after
                   CIRCUIT_HALF_OPEN_S seconds
      HALF_OPEN  → single probe attempt; success → CLOSED, failure → OPEN again

    Runtime lifecycle: start() / stop() are compatible with the
    ServiceModule pattern used throughout the project (no direct
    dependency — the Runtime ServiceModule wrapper can be added
    externally the same way MemoryLayerService wraps MemoryManager).

    EventBus is optional — all events are no-ops when bus=None.
    """

    def __init__(
        self,
        bus:             Any            = None,
        interval_s:      float          = _DEFAULT_INTERVAL_S,
        timeout_s:       float          = _DEFAULT_TIMEOUT_S,
        open_threshold:  int            = _CIRCUIT_OPEN_THRESHOLD,
        half_open_s:     float          = _CIRCUIT_HALF_OPEN_S,
    ) -> None:
        self._bus            = bus
        self._interval_s     = interval_s
        self._timeout_s      = timeout_s
        self._open_threshold = open_threshold
        self._half_open_s    = half_open_s

        self._providers: Dict[str, AIProvider] = {}
        self._metrics:   Dict[str, HealthMetrics] = {}
        self._last:      Dict[str, HealthCheckResult] = {}

        self._running    = False
        self._task: Optional[asyncio.Task] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self.check_all()
        self._task = asyncio.create_task(self._poll_loop(), name="ai_health_monitor")
        logger.info(f"[health_monitor] started | interval={self._interval_s}s providers={list(self._providers)}")

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("[health_monitor] stopped")

    # ── Provider registration ─────────────────────────────────────────────────

    def register_provider(self, provider: AIProvider) -> None:
        self._providers[provider.name] = provider
        if provider.name not in self._metrics:
            self._metrics[provider.name] = HealthMetrics(provider_name=provider.name)
        logger.debug(f"[health_monitor] registered '{provider.name}'")

    def unregister_provider(self, name: str) -> bool:
        existed = self._providers.pop(name, None) is not None
        if existed:
            logger.debug(f"[health_monitor] unregistered '{name}'")
        return existed

    # ── Active checks ─────────────────────────────────────────────────────────

    async def check_provider(self, name: str) -> HealthCheckResult:
        """
        Perform a single health check against one provider.
        Respects circuit state — returns a synthetic failure immediately
        for OPEN circuits that have not yet reached the half-open window.
        """
        provider = self._providers.get(name)
        if provider is None:
            return HealthCheckResult(
                provider_name=name, healthy=False,
                latency_ms=0.0, error="provider not registered",
            )

        metrics = self._get_or_create_metrics(name)

        # Circuit breaker gate
        if metrics.circuit_state == CircuitState.OPEN:
            if (metrics.circuit_opened_at is not None and
                    time.monotonic() - metrics.circuit_opened_at >= self._half_open_s):
                metrics.circuit_state = CircuitState.HALF_OPEN
                logger.info(f"[health_monitor] '{name}' circuit → HALF_OPEN (probing)")
            else:
                return HealthCheckResult(
                    provider_name=name, healthy=False, latency_ms=0.0,
                    message="circuit open", error="circuit open",
                )

        t0 = time.monotonic()
        try:
            health: AIHealth = await asyncio.wait_for(
                provider.health(), timeout=self._timeout_s
            )
            latency_ms = (time.monotonic() - t0) * 1000.0
            result = HealthCheckResult(
                provider_name = name,
                healthy       = health.healthy,
                latency_ms    = latency_ms,
                message       = health.message,
            )
        except asyncio.TimeoutError:
            latency_ms = self._timeout_s * 1000.0
            result = HealthCheckResult(
                provider_name=name, healthy=False,
                latency_ms=latency_ms, error=f"timed out after {self._timeout_s}s",
            )
        except Exception as exc:
            latency_ms = (time.monotonic() - t0) * 1000.0
            result = HealthCheckResult(
                provider_name=name, healthy=False,
                latency_ms=latency_ms, error=str(exc),
            )

        self._last[name] = result
        await self._update_metrics(name, result)
        return result

    async def check_all(self) -> Dict[str, HealthCheckResult]:
        results: Dict[str, HealthCheckResult] = {}
        for name in list(self._providers):
            results[name] = await self.check_provider(name)
        return results

    # ── Passive recording (called by router without a network check) ──────────

    async def record_success(self, name: str, latency_ms: float = 0.0) -> None:
        result = HealthCheckResult(
            provider_name=name, healthy=True, latency_ms=latency_ms
        )
        self._last[name] = result
        await self._update_metrics(name, result)

    async def record_failure(self, name: str, error: str = "") -> None:
        result = HealthCheckResult(
            provider_name=name, healthy=False, latency_ms=0.0, error=error
        )
        self._last[name] = result
        await self._update_metrics(name, result)

    # ── Queries ───────────────────────────────────────────────────────────────

    def provider_health(self, name: str) -> Optional[HealthCheckResult]:
        return self._last.get(name)

    def all_provider_health(self) -> Dict[str, HealthCheckResult]:
        return dict(self._last)

    def provider_status(self, name: str) -> ProviderHealthStatus:
        metrics = self._metrics.get(name)
        if metrics is None:
            return ProviderHealthStatus.UNKNOWN
        if metrics.circuit_state == CircuitState.OPEN:
            return ProviderHealthStatus.UNHEALTHY
        last = self._last.get(name)
        if last is None:
            return ProviderHealthStatus.UNKNOWN
        if not last.healthy:
            return ProviderHealthStatus.UNHEALTHY
        if metrics.consecutive_failures > 0 or metrics.latency_p95_ms() > 3000:
            return ProviderHealthStatus.DEGRADED
        return ProviderHealthStatus.HEALTHY

    def healthy_providers(self) -> List[str]:
        return [n for n in self._providers if self.provider_status(n) == ProviderHealthStatus.HEALTHY]

    def unhealthy_providers(self) -> List[str]:
        return [n for n in self._providers if self.provider_status(n) == ProviderHealthStatus.UNHEALTHY]

    def degraded_providers(self) -> List[str]:
        return [n for n in self._providers if self.provider_status(n) == ProviderHealthStatus.DEGRADED]

    def provider_metrics(self, name: str) -> Optional[HealthMetrics]:
        return self._metrics.get(name)

    def summary(self) -> Dict[str, Any]:
        return {
            "healthy":   self.healthy_providers(),
            "degraded":  self.degraded_providers(),
            "unhealthy": self.unhealthy_providers(),
            "metrics": {
                name: {
                    "status":            self.provider_status(name).value,
                    "circuit":           m.circuit_state.value,
                    "success_rate":      m.success_rate(),
                    "latency_avg_ms":    round(m.latency_avg_ms(), 1),
                    "latency_p95_ms":    round(m.latency_p95_ms(), 1),
                    "consecutive_fails": m.consecutive_failures,
                    "total_checks":      m.total_checks,
                }
                for name, m in self._metrics.items()
            },
        }

    # ── Internal ──────────────────────────────────────────────────────────────

    async def _poll_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._interval_s)
            if self._running:
                await self.check_all()

    async def _update_metrics(self, name: str, result: HealthCheckResult) -> None:
        m = self._get_or_create_metrics(name)
        m.total_checks += 1
        m.latency_samples.append(result.latency_ms)
        if len(m.latency_samples) > 200:
            m.latency_samples = m.latency_samples[-200:]

        if result.healthy:
            m.successful_checks    += 1
            m.consecutive_failures  = 0
            m.consecutive_successes += 1
            m.last_success_at       = time.time()

            prev_circuit = m.circuit_state
            if m.circuit_state in (CircuitState.OPEN, CircuitState.HALF_OPEN):
                m.circuit_state      = CircuitState.CLOSED
                m.circuit_opened_at  = None
                logger.info(f"[health_monitor] '{name}' circuit → CLOSED (recovered)")
                await self._emit("ai.provider_recovered", provider=name)

        else:
            m.failed_checks        += 1
            m.consecutive_failures += 1
            m.consecutive_successes = 0
            m.last_failure_at       = time.time()

            if (m.circuit_state == CircuitState.CLOSED and
                    m.consecutive_failures >= self._open_threshold):
                m.circuit_state     = CircuitState.OPEN
                m.circuit_opened_at = time.monotonic()
                logger.warning(f"[health_monitor] '{name}' circuit → OPEN ({m.consecutive_failures} failures)")
                await self._emit("ai.provider_unhealthy", provider=name, failures=m.consecutive_failures)

            elif m.circuit_state == CircuitState.HALF_OPEN:
                m.circuit_state     = CircuitState.OPEN
                m.circuit_opened_at = time.monotonic()
                logger.warning(f"[health_monitor] '{name}' circuit → OPEN (half-open probe failed)")
                await self._emit("ai.provider_unhealthy", provider=name, failures=m.consecutive_failures)

            elif m.consecutive_failures == 1:
                await self._emit("ai.provider_degraded", provider=name, error=result.error)

    def _get_or_create_metrics(self, name: str) -> HealthMetrics:
        if name not in self._metrics:
            self._metrics[name] = HealthMetrics(provider_name=name)
        return self._metrics[name]

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[health_monitor] bus emit failed for '{event}': {exc}")
