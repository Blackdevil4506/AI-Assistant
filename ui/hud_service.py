"""
jarvis/ui/hud_service.py
────────────────────────
Desktop HUD Lifecycle Supervisor for J.A.R.V.I.S. (Phase 10.2.20).

Provides supervised lifecycle management for the persistent Tauri Desktop HUD:
  • Supervised background process launch via ServiceManager.
  • Headless mode detection (--headless / cfg.hud_headless): skips graphical process.
  • Health monitoring and non-fatal crash isolation: HUD failure never crashes JARVIS Core.
  • Clean teardown on JARVIS shutdown.
  • WebSocket connectivity status tracking.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase
from jarvis.ui.presence import presence_manager, PresenceMode

logger = logging.getLogger(__name__)


class DesktopHUDService(ServiceModule):
    """
    Subordinate supervisor for the Tauri Desktop HUD.
    Manages process startup, graceful termination, and headless isolation.
    """
    name = "desktop_hud"
    depends_on = ["event_bus", "api_server"]

    def __init__(
        self,
        bus: Optional[Any] = None,
        enabled: bool = True,
        headless: bool = False,
        ui_dir: Optional[Path] = None,
        config: Optional[Any] = None,
    ) -> None:
        super().__init__()
        self._bus = bus
        if config is not None:
            self._enabled = getattr(config, "hud_enabled", enabled)
            self._headless = getattr(config, "hud_headless", headless)
        else:
            self._enabled = enabled
            self._headless = headless
        
        # Locate UI root directory
        if ui_dir is None:
            self._ui_dir = Path(__file__).resolve().parent
        else:
            self._ui_dir = Path(ui_dir)

        self._process: Optional[subprocess.Popen] = None
        self._is_running: bool = False
        self._start_time: float = 0.0
        self._crash_count: int = 0
        self._last_crash_time: float = 0.0
        self._connected_clients_count: int = 0

    @property
    def is_headless(self) -> bool:
        return self._headless or not self._enabled

    @property
    def process_alive(self) -> bool:
        if self._process is None:
            return False
        return self._process.poll() is None

    async def start(self) -> None:
        """Starts the HUD supervisor."""
        if self._is_running:
            return
        self._is_running = True
        self._start_time = time.monotonic()

        if self.is_headless:
            logger.info("[DesktopHUDService] Running in HEADLESS mode (graphical HUD launch suppressed).")
            if self._bus:
                await self._bus.emit("hud.status", mode="headless", running=True)
            return

        # Check if Tauri executable or dev environment exists
        await self._launch_hud_process()

    async def _launch_hud_process(self) -> None:
        """Launches the Tauri desktop HUD application non-blockingly."""
        # Check target debug executable first (fastest, no npm compile)
        exe_path = self._ui_dir / "src-tauri" / "target" / "debug" / "jarvis-desktop.exe"
        cmd: List[str] = []
        cwd = self._ui_dir

        if exe_path.exists():
            cmd = [str(exe_path)]
            logger.info(f"[DesktopHUDService] Launching compiled HUD binary: {exe_path.name}")
        else:
            # Fallback to npx tauri dev if node/npm installed
            npm_path = shutil.which("npm.cmd") or shutil.which("npm")
            if npm_path:
                cmd = [npm_path, "run", "tauri", "dev"]
                logger.info("[DesktopHUDService] Launching HUD via npm run tauri dev")
            else:
                logger.warning(
                    "[DesktopHUDService] Neither compiled jarvis-desktop.exe nor npm found. "
                    "Operating HUD service in server-only headless mode."
                )
                return

        try:
            # Launch detached process so it does not block Python event loop
            # CREATE_NO_WINDOW or default window for GUI
            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NEW_PROCESS_GROUP

            self._process = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            logger.info(f"[DesktopHUDService] HUD process spawned with PID {self._process.pid}")
            if self._bus:
                await self._bus.emit("hud.status", mode="desktop", pid=self._process.pid, running=True)
        except Exception as exc:
            logger.error(f"[DesktopHUDService] Failed to launch HUD process: {exc}")
            self._crash_count += 1
            self._last_crash_time = time.monotonic()

    async def stop(self) -> None:
        """Cleanly stops the HUD supervisor and terminates UI process."""
        self._is_running = False
        logger.info("[DesktopHUDService] Stopping HUD service...")

        if self._process is not None:
            try:
                if self._process.poll() is None:
                    self._process.terminate()
                    try:
                        self._process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        self._process.kill()
                logger.info("[DesktopHUDService] HUD process terminated.")
            except Exception as exc:
                logger.debug(f"[DesktopHUDService] Process termination notice: {exc}")
            finally:
                self._process = None

        if self._bus:
            try:
                await self._bus.emit("hud.status", mode="stopped", running=False)
            except Exception:
                pass

    async def health(self) -> HealthReport:
        """Returns the health status of Desktop HUD service."""
        if not self._is_running:
            return HealthReport(
                name=self.name,
                phase=ServicePhase.STOPPED,
                healthy=True,
                message="HUD service stopped",
            )

        if self.is_headless:
            return HealthReport(
                name=self.name,
                phase=ServicePhase.RUNNING,
                healthy=True,
                message="HUD running in headless mode",
                details={"headless": True},
            )

        alive = self.process_alive
        # If process crashed after having run, record degradation without crashing core
        if not alive and self._process is not None:
            return HealthReport(
                name=self.name,
                phase=ServicePhase.DEGRADED,
                healthy=False,
                message=f"HUD process terminated unexpectedly (crashes={self._crash_count})",
                details={"pid": getattr(self._process, "pid", None), "alive": False},
            )

        return HealthReport(
            name=self.name,
            phase=ServicePhase.RUNNING,
            healthy=True,
            message=f"HUD active (PID: {getattr(self._process, 'pid', 'N/A')})",
            details={
                "pid": getattr(self._process, "pid", None),
                "alive": alive,
                "uptime_s": time.monotonic() - self._start_time,
                "presence_mode": presence_manager.mode.value,
            },
        )

    def health_check(self) -> Dict[str, Any]:
        """Synchronous health summary."""
        alive = self.process_alive
        if not alive and self._process is not None:
            return {"status": "degraded", "details": {"enabled": self._enabled, "running": False, "crashes": self._crash_count}}
        if not self._is_running:
            return {"status": "stopped", "details": {"enabled": self._enabled, "running": False}}
        if self.is_headless:
            return {"status": "healthy", "details": {"enabled": self._enabled, "headless": True, "running": True}}
        return {"status": "healthy", "details": {"enabled": self._enabled, "running": alive, "pid": getattr(self._process, "pid", None)}}
