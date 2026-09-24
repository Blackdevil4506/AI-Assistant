"""
jarvis/runtime/service_manager.py
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Dict, List

from jarvis.runtime.lifecycle import ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


class ServiceManager:
    def __init__(self, bus) -> None:
        self._services:    Dict[str, ServiceModule] = {}
        self._phases:      Dict[str, ServicePhase]  = {}
        self._start_order: List[str]                = []
        self._bus = bus

    def register(self, module: ServiceModule) -> None:
        if module.name in self._services:
            raise ValueError(f"Service '{module.name}' already registered.")
        self._services[module.name] = module
        self._phases[module.name]   = ServicePhase.REGISTERED
        logger.debug(f"Service registered: {module.name}  depends_on={module.depends_on}")

    async def start_all(self) -> None:
        self._start_order = self._resolve_order()
        logger.info(f"Starting: {' -> '.join(self._start_order)}")
        for name in self._start_order:
            await self._start_one(name)

    async def stop_all(self) -> None:
        order = list(reversed(self._start_order)) if self._start_order \
                else list(reversed(list(self._services)))
        logger.info(f"Stopping: {' -> '.join(order)}")
        for name in order:
            await self._stop_one(name)

    async def _start_one(self, name: str) -> None:
        svc = self._services[name]
        self._set_phase(name, ServicePhase.STARTING)
        logger.info(f"  ^ {name}")
        try:
            await svc.start()
            self._set_phase(name, ServicePhase.RUNNING)
            logger.info(f"  + {name}")
        except Exception as exc:
            self._set_phase(name, ServicePhase.ERROR)
            logger.error(f"  x {name}: {exc}", exc_info=True)

    async def _stop_one(self, name: str) -> None:
        if self._phases.get(name) in (ServicePhase.STOPPED, ServicePhase.REGISTERED):
            return
        svc = self._services.get(name)
        if svc is None:
            return
        self._set_phase(name, ServicePhase.STOPPING)
        logger.info(f"  v {name}")
        try:
            await asyncio.wait_for(svc.stop(), timeout=10.0)
            self._set_phase(name, ServicePhase.STOPPED)
            logger.info(f"  + {name} stopped")
        except asyncio.TimeoutError:
            self._set_phase(name, ServicePhase.STOPPED)
            logger.warning(f"  ! {name} stop timed out - forced")
        except Exception as exc:
            self._set_phase(name, ServicePhase.STOPPED)
            logger.error(f"  x {name} stop error: {exc}")

    def _resolve_order(self) -> List[str]:
        in_degree:  Dict[str, int]        = {n: 0 for n in self._services}
        dependents: Dict[str, List[str]]  = {n: [] for n in self._services}
        for name, svc in self._services.items():
            for dep in svc.depends_on:
                if dep not in self._services:
                    raise RuntimeError(
                        f"Service '{name}' depends on '{dep}' which is not registered."
                    )
                in_degree[name] += 1
                dependents[dep].append(name)
        queue: deque[str] = deque(n for n, d in in_degree.items() if d == 0)
        order: List[str]  = []
        while queue:
            name = queue.popleft()
            order.append(name)
            for dep in dependents[name]:
                in_degree[dep] -= 1
                if in_degree[dep] == 0:
                    queue.append(dep)
        if len(order) != len(self._services):
            remaining = [n for n in self._services if n not in order]
            raise RuntimeError(f"Circular dependency detected: {remaining}")
        return order

    def _set_phase(self, name: str, phase: ServicePhase) -> None:
        self._phases[name] = phase
        self._bus.emit_sync("service.phase_changed", service=name, phase=phase.value)

    @property
    def services(self) -> Dict[str, ServiceModule]:
        return dict(self._services)

    def status(self) -> Dict[str, str]:
        return {n: p.value for n, p in self._phases.items()}

    def is_all_running(self) -> bool:
        return all(p == ServicePhase.RUNNING for p in self._phases.values())

    def services_in_error(self) -> List[str]:
        return [n for n, p in self._phases.items() if p == ServicePhase.ERROR]
