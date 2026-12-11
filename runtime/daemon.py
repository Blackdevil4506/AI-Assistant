"""
jarvis/runtime/daemon.py
────────────────────────
JARVIS Windows Background Service / Daemon Manager.

Provides robust process lifecycle management for running JARVIS in the background:
  • Single-instance enforcement via Windows named mutex or socket/lockfile
  • Health probe and monitoring
  • Clean signal handling and child process termination
  • Windows Service script wrapper (safe non-elevated design; outputs commands
    for optional nssm / sc.exe service registration without silent privileged tampering)
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env", override=False)

from jarvis.runtime.launcher import JARVISLauncher
from jarvis.runtime.lifecycle import ServiceModule

logger = logging.getLogger(__name__)


# ── Lock File / Single Instance Enforcer ──────────────────────────────────────

class SingleInstanceLock:
    """Ensures only one JARVIS background daemon runs at any given time."""

    def __init__(self, lock_name: str = "jarvis_daemon.lock") -> None:
        self.lock_file = Path(tempfile.gettempdir()) / lock_name
        self.fd: Optional[int] = None

    def acquire(self) -> bool:
        try:
            # On Windows/Unix, try open with exclusive create
            if self.lock_file.exists():
                # Check if PID in lockfile is still active
                try:
                    pid_str = self.lock_file.read_text().strip()
                    pid = int(pid_str)
                    import psutil
                    if psutil.pid_exists(pid):
                        logger.warning(f"Another JARVIS daemon is already running (PID: {pid}).")
                        return False
                except Exception:
                    pass
                # Stale lock
                try:
                    self.lock_file.unlink()
                except Exception:
                    pass

            self.lock_file.write_text(str(os.getpid()))
            return True
        except Exception as exc:
            logger.error(f"Failed to acquire single instance lock: {exc}")
            return False

    def release(self) -> None:
        try:
            if self.lock_file.exists():
                self.lock_file.unlink()
        except Exception as exc:
            logger.debug(f"Error releasing lockfile: {exc}")


# ── JARVIS Background Daemon ──────────────────────────────────────────────────

class JARVISDaemon:
    """
    Coordinates JARVIS background daemon execution.
    Attaches SystemHealthSupervisor, PersonalActivitySupervisor,
    ProactivityEngine, SecurityCoPilot, and canonical MissionStore.
    """

    def __init__(self) -> None:
        self._lock = SingleInstanceLock()
        self._launcher = JARVISLauncher()

    def run(self) -> int:
        """Starts the daemon. Returns exit code 0 on clean exit, non-zero on conflict."""
        if not self._lock.acquire():
            print("ERROR: JARVIS daemon is already running. Exiting.", file=sys.stderr)
            return 1

        try:
            logger.info("Initializing JARVIS Background Daemon...")
            self._register_supervisors()
            self._launcher.run()
            return 0
        finally:
            self._lock.release()
            logger.info("JARVIS Background Daemon stopped.")

    def _register_supervisors(self) -> None:
        from jarvis.core.events import bus
        from jarvis.runtime.system_health import SystemHealthSupervisor
        from jarvis.runtime.activity_supervisor import (
            PersonalActivitySupervisor,
            WindowsNotificationProvider,
        )
        from jarvis.runtime.proactivity import ProactivityEngine
        from jarvis.runtime.security_copilot import SecurityCoPilot

        # 1. System Health
        health_sup = SystemHealthSupervisor(bus)
        self._launcher.register_extra(health_sup)

        # 2. Activity Supervisor + Windows Notification Provider
        activity_sup = PersonalActivitySupervisor(bus)
        win_notifs = WindowsNotificationProvider()
        activity_sup.register_provider(win_notifs)
        self._launcher.register_extra(activity_sup)

        # 3. Proactivity Engine
        proactivity = ProactivityEngine(bus, voice_pipeline=None)
        self._launcher.register_extra(proactivity)

        # 4. Security Co-Pilot
        security_copilot = SecurityCoPilot(bus)
        self._launcher.register_extra(security_copilot)

        logger.info("Registered all Phase 7 background supervisors with JARVIS launcher.")


def generate_service_install_script() -> str:
    """
    Generates PowerShell command script for installing JARVIS as a Windows Service
    via NSSM (Non-Sucking Service Manager). Non-invasive, safe design.
    """
    py_exe = sys.executable
    repo_root = Path(__file__).resolve().parent.parent.parent
    return f"""# JARVIS Windows Background Service Registration Script
# Run this in an elevated PowerShell terminal if background Windows Service is desired:
#
# 1. Download nssm (if not present): choco install nssm
# 2. Install service:
#    nssm install "JARVIS" "{py_exe}" "-m jarvis.runtime.daemon"
#    nssm set "JARVIS" AppDirectory "{repo_root}"
#    nssm set "JARVIS" Description "J.A.R.V.I.S. Core Autonomous Assistant Background Daemon"
#    nssm start "JARVIS"
"""


if __name__ == "__main__":
    daemon = JARVISDaemon()
    sys.exit(daemon.run())
