"""
jarvis/agent/ai/registry.py
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from jarvis.agent.ai.provider import AIProvider, ProviderCapability

logger = logging.getLogger(__name__)


@dataclass
class _RegistryEntry:
    provider:     AIProvider
    enabled:      bool      = True
    registered_at: datetime = field(default_factory=datetime.utcnow)
    disabled_reason: Optional[str] = None


class ProviderRegistry:
    """
    Maintains the set of instantiated AIProvider adapters for the process
    lifetime. Pure bookkeeping — no scoring, quota, or health logic lives
    here; ProviderRouter, ProviderScorer, QuotaManager, and
    ProviderHealthMonitor each query this registry but own their own state.

    Usage:
        registry = ProviderRegistry()
        registry.register(GroqProvider(api_key=...))
        registry.register(ClaudeProvider(api_key=...))

        provider = registry.get("groq")
        active   = registry.list_enabled()
    """

    def __init__(self) -> None:
        self._entries: Dict[str, _RegistryEntry] = {}

    # ── Registration ──────────────────────────────────────────────────────────

    def register(self, provider: AIProvider, enabled: bool = True) -> None:
        """
        Register a provider instance under its declared `.name`.
        Raises ValueError if a provider with the same name is already
        registered — re-registration must go through unregister() first.
        """
        if provider.name in self._entries:
            raise ValueError(
                f"Provider '{provider.name}' is already registered. "
                f"Call unregister('{provider.name}') first to replace it."
            )
        self._entries[provider.name] = _RegistryEntry(provider=provider, enabled=enabled)
        logger.info(f"[registry] registered provider '{provider.name}' (enabled={enabled})")

    def unregister(self, name: str) -> bool:
        """Remove a provider entirely. Returns True if it existed."""
        existed = self._entries.pop(name, None) is not None
        if existed:
            logger.info(f"[registry] unregistered provider '{name}'")
        return existed

    def reload(self, name: str, provider: AIProvider) -> None:
        """
        Replace an already-registered provider instance with a new one
        (e.g. after a credential rotation or config change), preserving
        its current enabled/disabled state.
        """
        previous = self._entries.get(name)
        enabled  = previous.enabled if previous else True
        self._entries[name] = _RegistryEntry(provider=provider, enabled=enabled)
        logger.info(f"[registry] reloaded provider '{name}' (enabled={enabled})")

    # ── Lookup ────────────────────────────────────────────────────────────────

    def get(self, name: str) -> Optional[AIProvider]:
        entry = self._entries.get(name)
        return entry.provider if entry else None

    def has(self, name: str) -> bool:
        return name in self._entries

    def list(self) -> List[AIProvider]:
        """All registered providers, regardless of enabled state."""
        return [e.provider for e in self._entries.values()]

    def list_enabled(self) -> List[AIProvider]:
        """Providers currently enabled (not necessarily verified healthy)."""
        return [e.provider for e in self._entries.values() if e.enabled]

    async def list_available(self) -> List[AIProvider]:
        """
        Providers that are enabled AND report available() == True
        (credentials present, not in a hard-disabled state). Does not
        perform a network health check — that is health_monitor's job.
        """
        result: List[AIProvider] = []
        for entry in self._entries.values():
            if not entry.enabled:
                continue
            try:
                if await entry.provider.available():
                    result.append(entry.provider)
            except Exception as exc:
                logger.warning(
                    f"[registry] available() raised for '{entry.provider.name}': {exc}"
                )
        return result

    def by_capability(self, capability: ProviderCapability) -> List[AIProvider]:
        """Enabled providers whose default capability set includes `capability`."""
        return [
            e.provider for e in self._entries.values()
            if e.enabled and e.provider.supports(capability)
        ]

    # ── Enable / disable ──────────────────────────────────────────────────────

    def enable(self, name: str) -> bool:
        entry = self._entries.get(name)
        if entry is None:
            return False
        entry.enabled         = True
        entry.disabled_reason = None
        logger.info(f"[registry] enabled provider '{name}'")
        return True

    def disable(self, name: str, reason: str = "") -> bool:
        entry = self._entries.get(name)
        if entry is None:
            return False
        entry.enabled         = False
        entry.disabled_reason = reason or None
        logger.warning(f"[registry] disabled provider '{name}'" + (f" — {reason}" if reason else ""))
        return True

    def is_enabled(self, name: str) -> bool:
        entry = self._entries.get(name)
        return entry.enabled if entry else False

    # ── Metadata ──────────────────────────────────────────────────────────────

    def metadata(self, name: str) -> Optional[Dict]:
        entry = self._entries.get(name)
        if entry is None:
            return None
        return {
            "name":            entry.provider.name,
            "enabled":         entry.enabled,
            "registered_at":   entry.registered_at.isoformat(),
            "disabled_reason": entry.disabled_reason,
            "capabilities":    sorted(c.value for c in entry.provider.capabilities().supported),
            "models":          [m.name for m in entry.provider.models()],
        }

    def all_metadata(self) -> List[Dict]:
        return [self.metadata(name) for name in self._entries.keys()]

    # ── Introspection ─────────────────────────────────────────────────────────

    def count(self) -> int:
        return len(self._entries)

    def count_enabled(self) -> int:
        return sum(1 for e in self._entries.values() if e.enabled)

    def names(self) -> List[str]:
        return list(self._entries.keys())

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, name: str) -> bool:
        return name in self._entries

    def __repr__(self) -> str:
        return (
            f"<ProviderRegistry providers={self.count()} "
            f"enabled={self.count_enabled()}>"
        )
