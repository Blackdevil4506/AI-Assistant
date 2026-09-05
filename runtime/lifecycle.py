"""
jarvis/runtime/lifecycle.py
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List


class ServicePhase(str, Enum):
    REGISTERED = "registered"
    STARTING   = "starting"
    RUNNING    = "running"
    STOPPING   = "stopping"
    STOPPED    = "stopped"
    ERROR      = "error"


@dataclass
class HealthReport:
    name:       str
    phase:      ServicePhase
    healthy:    bool
    message:    str            = ""
    latency_ms: float          = 0.0
    details:    Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name":       self.name,
            "phase":      self.phase.value,
            "healthy":    self.healthy,
            "message":    self.message,
            "latency_ms": self.latency_ms,
            "details":    self.details,
        }


class ServiceModule(ABC):
    """
    Abstract contract for every JARVIS runtime service.

    Subclass, set name and depends_on, implement start() and stop().
    Override health() for meaningful liveness checks.

    Example:
        class MemoryLayerService(ServiceModule):
            name       = "memory_layer"
            depends_on = ["event_bus"]

            async def start(self) -> None: ...
            async def stop(self)  -> None: ...
    """

    name:       str       = "unnamed"
    depends_on: List[str] = []

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    async def health(self) -> HealthReport:
        return HealthReport(
            name    = self.name,
            phase   = ServicePhase.RUNNING,
            healthy = True,
            message = "no health check implemented",
        )

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name!r}>"
