"""
jarvis/agent/ai/quota_manager.py
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Enums ─────────────────────────────────────────────────────────────────────

class QuotaResetPolicy(str, Enum):
    DAILY    = "DAILY"     # resets at midnight UTC
    HOURLY   = "HOURLY"    # resets at the top of each hour
    MANUAL   = "MANUAL"    # never auto-resets; caller drives reset()
    NONE     = "NONE"      # no ceiling — unlimited / paid tier


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass
class QuotaUsage:
    """Rolling usage counters for a single provider."""
    provider_name:      str
    requests_today:     int     = 0
    requests_this_hour: int     = 0
    tokens_today:       int     = 0
    tokens_this_hour:   int     = 0
    failures_today:     int     = 0
    last_request_at:    Optional[float] = None
    last_failure_at:    Optional[float] = None
    last_reset_at:      float   = field(default_factory=time.time)


@dataclass
class QuotaState:
    """Configuration + runtime state for a single provider's quota policy."""
    provider_name:          str
    reset_policy:           QuotaResetPolicy = QuotaResetPolicy.DAILY
    daily_request_limit:    Optional[int]    = None
    hourly_request_limit:   Optional[int]    = None
    daily_token_limit:      Optional[int]    = None
    hourly_token_limit:     Optional[int]    = None
    enabled:                bool             = True
    cooldown_until:         Optional[float]  = None   # monotonic timestamp
    disabled_reason:        Optional[str]    = None
    priority:               int              = 5       # 1 = highest


@dataclass
class UsageRecord:
    """Single historical usage entry for audit / statistics."""
    provider_name:  str
    timestamp:      float
    tokens_used:    int
    success:        bool
    error_type:     Optional[str] = None


# ── QuotaManager ──────────────────────────────────────────────────────────────

class QuotaManager:
    """
    Tracks per-provider quota consumption and cooldown state.
    Pure in-memory. Persistence hooks are exposed via export_state()
    and import_state() for callers that want to persist across restarts.

    QuotaManager has no knowledge of provider SDKs or network calls.
    It records what the router/executor reports and answers availability
    queries — decision authority lives here, execution authority lives
    in the router.

    Usage:
        qm = QuotaManager()
        qm.configure("groq", QuotaState(
            provider_name="groq",
            reset_policy=QuotaResetPolicy.DAILY,
            daily_request_limit=14_400,
            daily_token_limit=500_000,
        ))
        if qm.is_available("groq"):
            ...
        qm.record_request("groq", tokens_estimated=120)
        qm.record_success("groq", tokens_actual=118)
    """

    def __init__(self) -> None:
        self._states:   Dict[str, QuotaState]  = {}
        self._usage:    Dict[str, QuotaUsage]  = {}
        self._history:  List[UsageRecord]       = []
        self._max_history: int                  = 1_000
        self._lock: asyncio.Lock                = asyncio.Lock()
        self._rpm_timestamps: Dict[str, List[float]] = {}
        self._rpm_limits: Dict[str, int]        = {"gemini": 12}

    # ── Configuration ──────────────────────────────────────────────────────────

    def configure(
        self,
        provider_name: str,
        state:         Optional[QuotaState] = None,
        *,
        reset_policy:         QuotaResetPolicy = QuotaResetPolicy.DAILY,
        daily_request_limit:  Optional[int]    = None,
        hourly_request_limit: Optional[int]    = None,
        daily_token_limit:    Optional[int]    = None,
        hourly_token_limit:   Optional[int]    = None,
        priority:             int              = 5,
    ) -> None:
        """Register or update quota configuration for a provider."""
        if state is not None:
            self._states[provider_name] = state
        else:
            self._states[provider_name] = QuotaState(
                provider_name        = provider_name,
                reset_policy         = reset_policy,
                daily_request_limit  = daily_request_limit,
                hourly_request_limit = hourly_request_limit,
                daily_token_limit    = daily_token_limit,
                hourly_token_limit   = hourly_token_limit,
                priority             = priority,
            )
        if provider_name not in self._usage:
            self._usage[provider_name] = QuotaUsage(provider_name=provider_name)

    # ── Recording ──────────────────────────────────────────────────────────────

    def record_request(
        self,
        provider_name:    str,
        tokens_estimated: int = 0,
    ) -> None:
        """Call before a request is dispatched — records the attempt."""
        self._ensure(provider_name)
        now = time.monotonic()
        ts_list = self._rpm_timestamps.setdefault(provider_name, [])
        ts_list[:] = [t for t in ts_list if (now - t) < 60.0]
        ts_list.append(now)
        u = self._usage[provider_name]
        self._auto_reset(provider_name)
        u.requests_today     += 1
        u.requests_this_hour += 1
        u.tokens_today       += tokens_estimated
        u.tokens_this_hour   += tokens_estimated
        u.last_request_at     = time.time()

    def record_success(
        self,
        provider_name: str,
        tokens_actual: int = 0,
    ) -> None:
        """Call after a successful response — adjusts token counter to actuals."""
        self._ensure(provider_name)
        u = self._usage[provider_name]
        if tokens_actual:
            u.tokens_today       = max(0, u.tokens_today       + tokens_actual)
            u.tokens_this_hour   = max(0, u.tokens_this_hour   + tokens_actual)
        self._append_history(provider_name, tokens_actual, success=True)

    def record_failure(
        self,
        provider_name: str,
        error_type:    Optional[str] = None,
    ) -> None:
        """Call when a request fails or is rejected by the provider."""
        self._ensure(provider_name)
        u = self._usage[provider_name]
        u.failures_today  += 1
        u.last_failure_at  = time.time()
        self._append_history(provider_name, 0, success=False, error_type=error_type)

    # ── Cooldown ───────────────────────────────────────────────────────────────

    def cooldown(
        self,
        provider_name: str,
        duration_s:    float,
        reason:        str = "",
    ) -> None:
        """
        Place a provider in cooldown for `duration_s` seconds.
        Typically called by the router after receiving a 429 / rate-limit
        response. is_available() returns False until the cooldown expires.
        """
        self._ensure(provider_name)
        state = self._states[provider_name]
        state.cooldown_until   = time.monotonic() + duration_s
        state.disabled_reason  = reason or f"cooldown for {duration_s:.0f}s"
        logger.warning(
            f"[quota] '{provider_name}' in cooldown for {duration_s:.0f}s"
            + (f" — {reason}" if reason else "")
        )

    # ── Enable / disable ───────────────────────────────────────────────────────

    def enable(self, provider_name: str) -> None:
        self._ensure(provider_name)
        state = self._states[provider_name]
        state.enabled         = True
        state.cooldown_until  = None
        state.disabled_reason = None
        logger.info(f"[quota] '{provider_name}' enabled")

    def disable(self, provider_name: str, reason: str = "") -> None:
        self._ensure(provider_name)
        state = self._states[provider_name]
        state.enabled         = False
        state.disabled_reason = reason or "manually disabled"
        logger.warning(f"[quota] '{provider_name}' disabled — {state.disabled_reason}")

    def set_priority(self, provider_name: str, priority: int) -> None:
        self._ensure(provider_name)
        self._states[provider_name].priority = priority

    # ── Availability ───────────────────────────────────────────────────────────

    def is_available(self, provider_name: str) -> bool:
        """
        Returns True only if:
          - The provider is enabled.
          - Any active cooldown has expired.
          - No hard quota ceiling has been hit (requests, tokens, hourly/daily).
        """
        self._ensure(provider_name)
        state = self._states[provider_name]

        if not state.enabled:
            return False

        if state.cooldown_until is not None:
            if time.monotonic() < state.cooldown_until:
                return False
            # Cooldown expired — clear it
            state.cooldown_until  = None
            state.disabled_reason = None

        self._auto_reset(provider_name)
        u = self._usage[provider_name]

        if (state.daily_request_limit is not None and
                u.requests_today >= state.daily_request_limit):
            return False
        if (state.hourly_request_limit is not None and
                u.requests_this_hour >= state.hourly_request_limit):
            return False
        if (state.daily_token_limit is not None and
                u.tokens_today >= state.daily_token_limit):
            return False
        if (state.hourly_token_limit is not None and
                u.tokens_this_hour >= state.hourly_token_limit):
            return False

        if provider_name in self._rpm_limits:
            now = time.monotonic()
            ts_list = self._rpm_timestamps.setdefault(provider_name, [])
            ts_list[:] = [t for t in ts_list if (now - t) < 60.0]
            if len(ts_list) >= self._rpm_limits[provider_name]:
                logger.info(f"[quota] {provider_name} at cap ({self._rpm_limits[provider_name]}/min), using fallback")
                return False

        return True

    # ── Estimates ──────────────────────────────────────────────────────────────

    def estimate_remaining(self, provider_name: str) -> Dict[str, Optional[int]]:
        """
        Return {requests_today, requests_this_hour, tokens_today,
                tokens_this_hour} remaining before hitting a limit.
        None means no ceiling configured (unlimited).
        """
        self._ensure(provider_name)
        self._auto_reset(provider_name)
        s = self._states[provider_name]
        u = self._usage[provider_name]

        def _rem(limit: Optional[int], used: int) -> Optional[int]:
            return max(0, limit - used) if limit is not None else None

        return {
            "requests_today":     _rem(s.daily_request_limit,  u.requests_today),
            "requests_this_hour": _rem(s.hourly_request_limit, u.requests_this_hour),
            "tokens_today":       _rem(s.daily_token_limit,    u.tokens_today),
            "tokens_this_hour":   _rem(s.hourly_token_limit,   u.tokens_this_hour),
        }

    # ── Reset ──────────────────────────────────────────────────────────────────

    def reset(self, provider_name: str) -> None:
        """Manually clear all counters and any active cooldown for a provider."""
        self._ensure(provider_name)
        self._usage[provider_name] = QuotaUsage(
            provider_name = provider_name,
            last_reset_at = time.time(),
        )
        state = self._states[provider_name]
        state.cooldown_until  = None
        state.disabled_reason = None
        logger.info(f"[quota] '{provider_name}' counters reset")

    def reset_all_daily(self) -> None:
        """Reset daily counters for every provider (called at midnight by scheduler)."""
        for name in self._usage:
            u = self._usage[name]
            u.requests_today  = 0
            u.tokens_today    = 0
            u.failures_today  = 0
            u.last_reset_at   = time.time()
        logger.info("[quota] daily counters reset for all providers")

    # ── Status / statistics ────────────────────────────────────────────────────

    def provider_status(self, provider_name: str) -> Dict:
        self._ensure(provider_name)
        self._auto_reset(provider_name)
        s = self._states[provider_name]
        u = self._usage[provider_name]

        cooldown_remaining: Optional[float] = None
        if s.cooldown_until is not None:
            remaining = s.cooldown_until - time.monotonic()
            cooldown_remaining = max(0.0, remaining)

        return {
            "provider":            provider_name,
            "enabled":             s.enabled,
            "available":           self.is_available(provider_name),
            "priority":            s.priority,
            "reset_policy":        s.reset_policy.value,
            "cooldown_remaining_s": cooldown_remaining,
            "disabled_reason":     s.disabled_reason,
            "requests_today":      u.requests_today,
            "requests_this_hour":  u.requests_this_hour,
            "tokens_today":        u.tokens_today,
            "tokens_this_hour":    u.tokens_this_hour,
            "failures_today":      u.failures_today,
            "remaining":           self.estimate_remaining(provider_name),
        }

    def usage_statistics(
        self,
        provider_name: Optional[str] = None,
        since_ts:      Optional[float] = None,
    ) -> Dict:
        """
        Return aggregated usage statistics.
        If provider_name is None, aggregate across all providers.
        If since_ts is set, filter history to records after that timestamp.
        """
        records = [
            r for r in self._history
            if (provider_name is None or r.provider_name == provider_name)
            and (since_ts is None or r.timestamp >= since_ts)
        ]

        total      = len(records)
        successes  = sum(1 for r in records if r.success)
        failures   = total - successes
        total_tokens = sum(r.tokens_used for r in records)
        error_types: Dict[str, int] = {}
        for r in records:
            if not r.success and r.error_type:
                error_types[r.error_type] = error_types.get(r.error_type, 0) + 1

        return {
            "provider":      provider_name or "all",
            "total_requests": total,
            "successes":      successes,
            "failures":       failures,
            "success_rate":   round(successes / total, 4) if total else 0.0,
            "total_tokens":   total_tokens,
            "error_breakdown": error_types,
        }

    def all_provider_statuses(self) -> List[Dict]:
        return [self.provider_status(name) for name in self._states]

    # ── Persistence hooks ──────────────────────────────────────────────────────

    def export_state(self) -> Dict:
        """
        Serialize current usage counters for persistence.
        Call this on shutdown and restore via import_state() on startup
        to survive process restarts without losing quota counts.
        """
        return {
            name: {
                "requests_today":     u.requests_today,
                "requests_this_hour": u.requests_this_hour,
                "tokens_today":       u.tokens_today,
                "tokens_this_hour":   u.tokens_this_hour,
                "failures_today":     u.failures_today,
                "last_reset_at":      u.last_reset_at,
            }
            for name, u in self._usage.items()
        }

    def import_state(self, data: Dict) -> None:
        """Restore previously exported usage counters."""
        for name, counters in data.items():
            self._ensure(name)
            u = self._usage[name]
            u.requests_today     = counters.get("requests_today", 0)
            u.requests_this_hour = counters.get("requests_this_hour", 0)
            u.tokens_today       = counters.get("tokens_today", 0)
            u.tokens_this_hour   = counters.get("tokens_this_hour", 0)
            u.failures_today     = counters.get("failures_today", 0)
            u.last_reset_at      = counters.get("last_reset_at", time.time())
        logger.info(f"[quota] restored state for {len(data)} providers")

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _ensure(self, provider_name: str) -> None:
        if provider_name not in self._states:
            self._states[provider_name] = QuotaState(provider_name=provider_name)
        if provider_name not in self._usage:
            self._usage[provider_name]  = QuotaUsage(provider_name=provider_name)

    def _auto_reset(self, provider_name: str) -> None:
        """
        Clear hourly/daily counters when the reset window has rolled over,
        based on the provider's configured QuotaResetPolicy.
        """
        state = self._states.get(provider_name)
        usage = self._usage.get(provider_name)
        if state is None or usage is None:
            return
        if state.reset_policy == QuotaResetPolicy.NONE:
            return

        now    = datetime.now(tz=timezone.utc)
        now_ts = time.time()

        if state.reset_policy == QuotaResetPolicy.DAILY:
            last_reset_dt = datetime.fromtimestamp(usage.last_reset_at, tz=timezone.utc)
            if last_reset_dt.date() < now.date():
                usage.requests_today  = 0
                usage.tokens_today    = 0
                usage.failures_today  = 0
                usage.requests_this_hour = 0
                usage.tokens_this_hour   = 0
                usage.last_reset_at   = now_ts

        elif state.reset_policy == QuotaResetPolicy.HOURLY:
            last_reset_dt = datetime.fromtimestamp(usage.last_reset_at, tz=timezone.utc)
            if (last_reset_dt.date() != now.date() or last_reset_dt.hour != now.hour):
                usage.requests_this_hour = 0
                usage.tokens_this_hour   = 0
                usage.last_reset_at      = now_ts

    def _append_history(
        self,
        provider_name: str,
        tokens:        int,
        success:       bool,
        error_type:    Optional[str] = None,
    ) -> None:
        self._history.append(UsageRecord(
            provider_name = provider_name,
            timestamp     = time.time(),
            tokens_used   = tokens,
            success       = success,
            error_type    = error_type,
        ))
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history:]
