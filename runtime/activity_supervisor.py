"""
jarvis/runtime/activity_supervisor.py
─────────────────────────────────────
PersonalActivitySupervisor — Dynamic Provider & Capability Architecture.

As defined in the JARVIS Master Specification (Section 6.5):
PersonalActivitySupervisor is an extensible framework where providers dynamically
register and declare only the specific operational capabilities they legitimately support:
  • OBSERVE   - Passive stream/listener monitoring (e.g. Windows toasts, status updates)
  • READ      - Fetching unread or historical message/feed items
  • SEARCH    - Searching remote message or content archives
  • SUMMARIZE - Generating condensed digests of pending items
  • DRAFT     - Preparing outbound messages or replies without transmission
  • ACT       - Mutating remote state (sending emails, modifying playlists, liking)
  • NOTIFY    - Outbound alerting to HUD or TTS

Authorization Policies:
  ALLOW            - Permitted autonomously
  CONFIRM_REQUIRED - Gated behind user confirmation
  DENY             - Strictly prohibited
"""
from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Activity Capabilities ─────────────────────────────────────────────────────

class ActivityCapability(str, Enum):
    OBSERVE   = "OBSERVE"
    READ      = "READ"
    SEARCH    = "SEARCH"
    SUMMARIZE = "SUMMARIZE"
    DRAFT     = "DRAFT"
    ACT       = "ACT"
    NOTIFY    = "NOTIFY"


# ── Policy & Authorization ────────────────────────────────────────────────────

class ActivityPolicy(str, Enum):
    ALLOW            = "ALLOW"
    CONFIRM_REQUIRED = "CONFIRM_REQUIRED"
    DENY             = "DENY"


# ── Event & Result Dataclasses ────────────────────────────────────────────────

@dataclass
class ActivityEvent:
    provider:    str
    event_type:  str
    title:       str
    content:     str
    source_id:   Optional[str]  = None
    sender:      Optional[str]  = None
    timestamp:   float          = field(default_factory=time.time)
    metadata:    Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider":   self.provider,
            "event_type": self.event_type,
            "title":      self.title,
            "content":    self.content,
            "source_id":  self.source_id,
            "sender":     self.sender,
            "timestamp":  self.timestamp,
            "metadata":   self.metadata,
        }


@dataclass
class ProviderResult:
    success:  bool
    data:     Any            = None
    error:    Optional[str]  = None
    metadata: Dict[str, Any] = field(default_factory=dict)


# ── Abstract Activity Provider ────────────────────────────────────────────────

class ActivityProvider(ABC):
    """
    Contract for any service or communication provider.
    Must declare supported capabilities explicitly. Never fabricate capabilities.
    """

    name: str = "base_provider"
    supported_capabilities: Set[ActivityCapability] = set()

    @abstractmethod
    async def initialize(self) -> bool:
        """Initialize connections or local API clients."""
        ...

    @abstractmethod
    async def shutdown(self) -> None:
        """Clean up resources."""
        ...

    async def observe(self, callback: Callable[[ActivityEvent], Awaitable[None]]) -> None:
        """
        Start passive observation if OBSERVE capability is supported.
        Subclasses should call callback(event) whenever an external event is detected.
        """
        pass

    async def execute_capability(
        self,
        capability: ActivityCapability,
        payload: Dict[str, Any]
    ) -> ProviderResult:
        """Execute a supported active capability."""
        if capability not in self.supported_capabilities:
            return ProviderResult(
                success=False,
                error=f"Capability '{capability.value}' is not supported by provider '{self.name}'."
            )
        return await self._handle_capability(capability, payload)

    async def _handle_capability(
        self,
        capability: ActivityCapability,
        payload: Dict[str, Any]
    ) -> ProviderResult:
        raise NotImplementedError


# ── Concrete Provider: Windows Notifications ──────────────────────────────────

class WindowsNotificationProvider(ActivityProvider):
    """
    Concrete provider capturing Windows OS notifications and toasts.
    Supported capabilities: OBSERVE, READ.
    """

    name = "windows_notifications"
    supported_capabilities = {ActivityCapability.OBSERVE, ActivityCapability.READ}

    def __init__(self) -> None:
        self._running = False
        self._history: List[ActivityEvent] = []

    async def initialize(self) -> bool:
        self._running = True
        logger.info("WindowsNotificationProvider initialized.")
        return True

    async def shutdown(self) -> None:
        self._running = False
        logger.info("WindowsNotificationProvider stopped.")

    async def observe(self, callback: Callable[[ActivityEvent], Awaitable[None]]) -> None:
        # Registers callback for when notifications arrive
        self._callback = callback

    def push_simulated_toast(self, app_name: str, title: str, text: str) -> Optional[ActivityEvent]:
        """Hook for test suites or winrt notification callbacks to deliver toasts."""
        event = ActivityEvent(
            provider   = self.name,
            event_type = "notification.toast",
            title      = f"[{app_name}] {title}",
            content    = text,
            sender     = app_name,
            metadata   = {"app": app_name},
        )
        self._history.append(event)
        return event

    async def _handle_capability(
        self,
        capability: ActivityCapability,
        payload: Dict[str, Any]
    ) -> ProviderResult:
        if capability == ActivityCapability.READ:
            limit = payload.get("limit", 10)
            items = [e.to_dict() for e in self._history[-limit:]]
            return ProviderResult(success=True, data=items)
        return ProviderResult(success=False, error=f"Unsupported: {capability}")


# ── Supervisor Module ─────────────────────────────────────────────────────────

class PersonalActivitySupervisor(ServiceModule):
    """
    Supervisor coordinating all dynamic activity providers, permissions,
    and event routing to the EventBus.
    """

    name       = "personal_activity_supervisor"
    depends_on = ["event_bus"]

    def __init__(self, bus) -> None:
        self._bus       = bus
        self._providers: Dict[str, ActivityProvider] = {}
        # Policies: provider_name -> capability -> ActivityPolicy
        self._policies:  Dict[str, Dict[ActivityCapability, ActivityPolicy]] = {}
        self._running   = False

    def register_provider(
        self,
        provider: ActivityProvider,
        default_policy: ActivityPolicy = ActivityPolicy.ALLOW
    ) -> None:
        """Registers an activity provider and assigns capability policies."""
        self._providers[provider.name] = provider
        if provider.name not in self._policies:
            self._policies[provider.name] = {}

        for cap in provider.supported_capabilities:
            # Default ACT to CONFIRM_REQUIRED for safety
            if cap == ActivityCapability.ACT:
                self._policies[provider.name][cap] = ActivityPolicy.CONFIRM_REQUIRED
            else:
                self._policies[provider.name][cap] = default_policy

        logger.info(
            f"Registered ActivityProvider '{provider.name}' with "
            f"{[c.value for c in provider.supported_capabilities]}"
        )

    def set_policy(
        self,
        provider_name: str,
        capability: ActivityCapability,
        policy: ActivityPolicy
    ) -> None:
        """Updates granular permission policy for a provider capability."""
        if provider_name not in self._policies:
            self._policies[provider_name] = {}
        self._policies[provider_name][capability] = policy
        logger.info(f"Policy updated: {provider_name}.{capability.value} -> {policy.value}")

    def get_policy(
        self,
        provider_name: str,
        capability: ActivityCapability
    ) -> ActivityPolicy:
        """Retrieves policy for a provider capability. Defaults to DENY if undefined."""
        return self._policies.get(provider_name, {}).get(capability, ActivityPolicy.DENY)

    async def execute(
        self,
        provider_name: str,
        capability: ActivityCapability,
        payload: Dict[str, Any],
        confirm_fn: Optional[Callable[[str], Awaitable[bool]]] = None
    ) -> ProviderResult:
        """
        Executes a provider capability governed by the granular policy matrix.
        Enforces CONFIRM_REQUIRED gating via confirm_fn.
        """
        provider = self._providers.get(provider_name)
        if not provider:
            return ProviderResult(success=False, error=f"Unknown provider '{provider_name}'")

        if capability not in provider.supported_capabilities:
            return ProviderResult(
                success=False,
                error=f"Provider '{provider_name}' does not support '{capability.value}'"
            )

        policy = self.get_policy(provider_name, capability)

        if policy == ActivityPolicy.DENY:
            return ProviderResult(
                success=False,
                error=f"Action '{capability.value}' is DENIED for provider '{provider_name}' by user policy."
            )

        if policy == ActivityPolicy.CONFIRM_REQUIRED:
            if confirm_fn is None:
                return ProviderResult(
                    success=False,
                    error=f"Confirmation required for '{provider_name}.{capability.value}', but no confirmation callback was provided."
                )
            desc = payload.get("description", f"Execute {capability.value} on {provider_name}")
            approved = await confirm_fn(desc)
            if not approved:
                return ProviderResult(
                    success=False,
                    error=f"Action '{capability.value}' on '{provider_name}' was denied by user."
                )

        # Execute
        result = await provider.execute_capability(capability, payload)
        return result

    # ── ServiceModule Lifecycle ───────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        for name, p in self._providers.items():
            try:
                ok = await p.initialize()
                if ok and ActivityCapability.OBSERVE in p.supported_capabilities:
                    await p.observe(self._on_provider_event)
            except Exception as exc:
                logger.error(f"Failed initializing provider {name}: {exc}")
        logger.info(f"PersonalActivitySupervisor started ({len(self._providers)} providers).")

    async def stop(self) -> None:
        self._running = False
        for name, p in self._providers.items():
            try:
                await p.shutdown()
            except Exception as exc:
                logger.warning(f"Error stopping provider {name}: {exc}")
        logger.info("PersonalActivitySupervisor stopped.")

    async def health(self) -> HealthReport:
        active_cnt = len(self._providers)
        return HealthReport(
            name       = self.name,
            phase      = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy    = self._running,
            message    = f"Active providers: {active_cnt}",
            details    = {
                "providers": list(self._providers.keys()),
                "policies": {
                    p: {c.value: pol.value for c, pol in caps.items()}
                    for p, caps in self._policies.items()
                }
            }
        )

    # ── Internal Event Relay ──────────────────────────────────────────────────

    async def _on_provider_event(self, event: ActivityEvent) -> None:
        """Relays incoming provider event to the EventBus."""
        policy = self.get_policy(event.provider, ActivityCapability.OBSERVE)
        if policy == ActivityPolicy.DENY:
            return

        logger.debug(f"Activity event from {event.provider}: {event.title}")
        await self._bus.emit(
            "activity.event",
            data = event.to_dict(),
            provider = event.provider,
            title = event.title,
            content = event.content,
        )
