"""
jarvis/runtime/system_health.py
───────────────────────────────
SystemHealthSupervisor — Real-time background workstation monitoring subsystem.

Architecture:
  OBSERVE (Telemetry) → NORMALIZE → CLASSIFY → EVENT (EventBus) → PROACTIVITY

Monitors (where technically available via psutil & Windows APIs):
  • Battery status (level, charging, low battery alerts)
  • RAM usage (total, used, percentage, high memory alerts)
  • CPU utilization & process churn
  • Disk space usage (threshold alerts)
  • Network connectivity & interface status
  • USB drive insertions / removals (drive letter discovery)

Emits standard EventBus events:
  • system.health.status       (periodic telemetry summary)
  • system.battery.low         (battery drops below threshold)
  • system.battery.charging    (AC power connected/disconnected)
  • system.ram.high            (RAM usage exceeds threshold)
  • system.disk.low            (disk free space critically low)
  • system.usb.connected       (new volume/drive detected)
  • system.usb.disconnected    (volume/drive removed)
  • system.network.changed     (network connectivity transition)
  • system.health.alert        (generic health notification)

Safety Rule:
  Monitoring code strictly OBSERVES and EMITS events; it NEVER directly
  executes dangerous system actions or kills processes autonomously.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set

import psutil

from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Health Alert Levels ───────────────────────────────────────────────────────

class HealthAlertLevel(str, Enum):
    INFO     = "info"
    WARNING  = "warning"
    CRITICAL = "critical"


# ── Normalized Snapshot Dataclasses ───────────────────────────────────────────

@dataclass
class BatterySnapshot:
    percent:       Optional[float] = None
    power_plugged: Optional[bool]  = None
    has_battery:   bool            = False
    secs_left:     Optional[int]   = None


@dataclass
class RAMSnapshot:
    total_gb: float = 0.0
    used_gb:  float = 0.0
    percent:  float = 0.0


@dataclass
class DiskSnapshot:
    mount:    str   = "C:\\"
    total_gb: float = 0.0
    free_gb:  float = 0.0
    percent:  float = 0.0


@dataclass
class NetworkSnapshot:
    is_connected: bool = True
    interfaces:   Dict[str, bool] = field(default_factory=dict)


@dataclass
class SystemHealthState:
    battery: BatterySnapshot
    ram:     RAMSnapshot
    disk:    DiskSnapshot
    cpu:     float
    network: NetworkSnapshot
    drives:  List[str]
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "battery": {
                "percent":       self.battery.percent,
                "power_plugged": self.battery.power_plugged,
                "has_battery":   self.battery.has_battery,
            },
            "ram": {
                "total_gb": self.ram.total_gb,
                "used_gb":  self.ram.used_gb,
                "percent":  self.ram.percent,
            },
            "disk": {
                "mount":    self.disk.mount,
                "total_gb": self.disk.total_gb,
                "free_gb":  self.disk.free_gb,
                "percent":  self.disk.percent,
            },
            "cpu_percent": self.cpu,
            "network": {
                "is_connected": self.network.is_connected,
            },
            "drives": self.drives,
            "timestamp": self.timestamp,
        }


# ── System Health Supervisor Module ───────────────────────────────────────────

class SystemHealthSupervisor(ServiceModule):
    """
    Continuous background health supervisor module.
    Inherits ServiceModule for integration into ServiceManager and Launcher.
    """

    name       = "system_health_supervisor"
    depends_on = ["event_bus"]

    def __init__(
        self,
        bus,
        poll_interval_s: float = 3.0,
        ram_alert_threshold: float = 85.0,
        battery_low_threshold: float = 20.0,
        disk_low_gb_threshold: float = 5.0,
    ) -> None:
        self._bus                  = bus
        self._poll_interval        = poll_interval_s
        self._ram_threshold        = ram_alert_threshold
        self._battery_threshold    = battery_low_threshold
        self._disk_threshold_gb    = disk_low_gb_threshold

        self._task: Optional[asyncio.Task] = None
        self._running              = False

        # State tracking for delta detection
        self._last_battery: Optional[BatterySnapshot] = None
        self._last_ram: Optional[RAMSnapshot] = None
        self._last_drives: Set[str] = set()
        self._last_network_online: Optional[bool] = None
        self._battery_alert_fired  = False
        self._ram_alert_fired      = False

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._monitor_loop(), name="system_health_loop")
        logger.info(
            f"SystemHealthSupervisor STARTED | poll={self._poll_interval}s, "
            f"ram_thresh={self._ram_threshold}%, batt_thresh={self._battery_threshold}%"
        )

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        logger.info("SystemHealthSupervisor STOPPED.")

    async def health(self) -> HealthReport:
        try:
            snapshot = await self.capture_snapshot()
            healthy = snapshot.ram.percent < 98.0
            return HealthReport(
                name       = self.name,
                phase      = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
                healthy    = healthy,
                message    = f"RAM: {snapshot.ram.percent}% | CPU: {snapshot.cpu}% | Drives: {len(snapshot.drives)}",
                details    = snapshot.to_dict(),
            )
        except Exception as exc:
            return HealthReport(
                name       = self.name,
                phase      = ServicePhase.ERROR,
                healthy    = False,
                message    = str(exc),
            )

    # ── Observation & Normalization ───────────────────────────────────────────

    async def capture_snapshot(self) -> SystemHealthState:
        """Collects current hardware metrics in a non-blocking thread."""
        def _sync_collect() -> SystemHealthState:
            # 1. RAM
            mem = psutil.virtual_memory()
            ram = RAMSnapshot(
                total_gb = round(mem.total / (1024 ** 3), 2),
                used_gb  = round(mem.used / (1024 ** 3), 2),
                percent  = float(mem.percent),
            )

            # 2. Battery
            batt_raw = psutil.sensors_battery()
            if batt_raw:
                batt = BatterySnapshot(
                    percent       = float(batt_raw.percent),
                    power_plugged = bool(batt_raw.power_plugged),
                    has_battery   = True,
                    secs_left     = batt_raw.secsleft if batt_raw.secsleft > 0 else None,
                )
            else:
                batt = BatterySnapshot(
                    percent       = None,
                    power_plugged = True,
                    has_battery   = False,
                    secs_left     = None,
                )

            # 3. CPU
            cpu = float(psutil.cpu_percent(interval=None))

            # 4. Primary Disk (C:)
            try:
                disk_raw = psutil.disk_usage("C:\\")
                disk = DiskSnapshot(
                    mount    = "C:\\",
                    total_gb = round(disk_raw.total / (1024 ** 3), 2),
                    free_gb  = round(disk_raw.free / (1024 ** 3), 2),
                    percent  = float(disk_raw.percent),
                )
            except Exception:
                disk = DiskSnapshot()

            # 5. Mounted Drives
            drives = []
            try:
                parts = psutil.disk_partitions(all=False)
                drives = [p.device.rstrip("\\") for p in parts if p.device]
            except Exception:
                pass

            # 6. Network
            net_up = False
            interfaces = {}
            try:
                stats = psutil.net_if_stats()
                for iface, s in stats.items():
                    interfaces[iface] = s.isup
                    if s.isup:
                        net_up = True
            except Exception:
                net_up = True
            net = NetworkSnapshot(is_connected=net_up, interfaces=interfaces)

            return SystemHealthState(
                battery   = batt,
                ram       = ram,
                disk      = disk,
                cpu       = cpu,
                network   = net,
                drives    = drives,
                timestamp = time.time(),
            )

        return await asyncio.to_thread(_sync_collect)

    # ── Background Loop & Classification ──────────────────────────────────────

    async def _monitor_loop(self) -> None:
        while self._running:
            try:
                snapshot = await self.capture_snapshot()
                await self._classify_and_emit(snapshot)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Error in system health monitor loop: {exc}", exc_info=True)

            try:
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break

    async def _classify_and_emit(self, snap: SystemHealthState) -> None:
        # Periodic status heartbeat
        await self._bus.emit(
            "system.health.status",
            snapshot = snap.to_dict(),
        )

        # 1. RAM alerts
        if snap.ram.percent >= self._ram_threshold:
            if not self._ram_alert_fired:
                self._ram_alert_fired = True
                await self._bus.emit(
                    "system.ram.high",
                    percent  = snap.ram.percent,
                    used_gb  = snap.ram.used_gb,
                    total_gb = snap.ram.total_gb,
                    message  = f"Workstation memory is elevated at {snap.ram.percent}% utilization, sir.",
                )
        else:
            if self._ram_alert_fired and snap.ram.percent < (self._ram_threshold - 5.0):
                self._ram_alert_fired = False  # Reset with hysteresis

        # 2. Battery alerts
        if snap.battery.has_battery and snap.battery.percent is not None:
            if not snap.battery.power_plugged and snap.battery.percent <= self._battery_threshold:
                if not self._battery_alert_fired:
                    self._battery_alert_fired = True
                    await self._bus.emit(
                        "system.battery.low",
                        percent = snap.battery.percent,
                        message = f"Battery level is critical at {int(snap.battery.percent)}%, sir. Please connect to A/C power.",
                    )
            elif snap.battery.power_plugged:
                self._battery_alert_fired = False

            # Power plug transition
            if self._last_battery and self._last_battery.has_battery:
                if snap.battery.power_plugged != self._last_battery.power_plugged:
                    await self._bus.emit(
                        "system.battery.charging",
                        power_plugged = snap.battery.power_plugged,
                        percent       = snap.battery.percent,
                        message       = "A/C power connected, sir." if snap.battery.power_plugged else "Operating on battery reserve, sir.",
                    )
        self._last_battery = snap.battery

        # 3. Disk space alerts
        if snap.disk.free_gb < self._disk_threshold_gb:
            await self._bus.emit(
                "system.disk.low",
                mount   = snap.disk.mount,
                free_gb = snap.disk.free_gb,
                message = f"Disk {snap.disk.mount} is running low on space: {snap.disk.free_gb} GB remaining.",
            )

        # 4. Drive / USB detection
        current_drives = set(snap.drives)
        if self._last_drives:
            new_drives = current_drives - self._last_drives
            removed_drives = self._last_drives - current_drives

            for d in new_drives:
                await self._bus.emit(
                    "system.usb.connected",
                    drive   = d,
                    message = f"Drive {d} has been connected to the workstation, sir.",
                )
            for d in removed_drives:
                await self._bus.emit(
                    "system.usb.disconnected",
                    drive   = d,
                    message = f"Drive {d} has been detached, sir.",
                )
        self._last_drives = current_drives

        # 5. Network transition
        if self._last_network_online is not None:
            if snap.network.is_connected != self._last_network_online:
                await self._bus.emit(
                    "system.network.changed",
                    is_connected = snap.network.is_connected,
                    message      = "Network uplink restored, sir." if snap.network.is_connected else "Workstation network connectivity lost, sir.",
                )
        self._last_network_online = snap.network.is_connected
