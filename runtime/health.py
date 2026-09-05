"""
jarvis/runtime/health.py
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, Optional

from jarvis.runtime.lifecycle import HealthReport, ServicePhase
from jarvis.runtime.service_manager import ServiceManager

logger = logging.getLogger(__name__)

_ALERT_THRESHOLD = 3


class HealthMonitor:
    def __init__(
        self,
        service_manager: ServiceManager,
        bus,
        interval_s: float = 30.0,
    ) -> None:
        self._sm         = service_manager
        self._bus        = bus
        self._interval_s = interval_s
        self._latest:     Dict[str, HealthReport] = {}
        self._fail_count: Dict[str, int]          = {}
        self._degraded:   Dict[str, bool]         = {}
        self._running    = False
        self._task: Optional[asyncio.Task]        = None

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._check_all()
        self._task = asyncio.create_task(self._poll_loop(), name="health_monitor")
        logger.info(f"HealthMonitor started | interval={self._interval_s}s")

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._interval_s)
            if self._running:
                await self._check_all()

    async def _check_all(self) -> None:
        for name, svc in self._sm.services.items():
            t0 = time.monotonic()
            try:
                report = await asyncio.wait_for(svc.health(), timeout=5.0)
            except asyncio.TimeoutError:
                report = HealthReport(name=name, phase=ServicePhase.ERROR,
                                      healthy=False, message="health() timed out")
            except Exception as exc:
                report = HealthReport(name=name, phase=ServicePhase.ERROR,
                                      healthy=False, message=str(exc))
            report.latency_ms = round((time.monotonic() - t0) * 1000, 1)
            self._latest[name] = report
            await self._process(name, report)

    async def _process(self, name: str, report: HealthReport) -> None:
        was_degraded = self._degraded.get(name, False)
        streak       = self._fail_count.get(name, 0)
        if report.healthy:
            if was_degraded:
                self._fail_count[name]  = 0
                self._degraded[name]    = False
                logger.info(f"[health] RECOVERED: {name}")
                await self._bus.emit("health.recovered", service=name)
            else:
                self._fail_count[name] = 0
        else:
            self._fail_count[name] = streak + 1
            self._degraded[name]   = True
            logger.warning(f"[health] DEGRADED: {name} (streak={streak+1}) {report.message}")
            await self._bus.emit("health.degraded", service=name,
                                 message=report.message, fail_streak=streak + 1)
            if self._fail_count[name] == _ALERT_THRESHOLD:
                logger.error(f"[health] CRITICAL: {name}")
                await self._bus.emit("health.critical", service=name, message=report.message)

    def is_healthy(self) -> bool:
        return all(r.healthy for r in self._latest.values()) if self._latest else True

    def summary(self) -> dict:
        return {
            "healthy":  self.is_healthy(),
            "services": {n: r.to_dict() for n, r in self._latest.items()},
            "degraded": [n for n, r in self._latest.items() if not r.healthy],
        }

    def report_for(self, name: str) -> Optional[HealthReport]:
        return self._latest.get(name)
