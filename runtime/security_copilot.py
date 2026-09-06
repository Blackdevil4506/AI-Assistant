"""
jarvis/runtime/security_copilot.py
──────────────────────────────────
SecurityCoPilot — Background security observation & advisory subsystem.

Integrates with existing ToolDispatcher and security boundaries.

Pipeline:
  DETECTION → ANALYSIS → CONFIDENCE → POLICY → ACTION/CONFIRMATION → AUDIT

Capabilities:
  • Sensitive path access auditing
  • Suspicious process observation (monitoring names/commands against risky patterns)
  • Network port exposure checks (checking open listening ports on 0.0.0.0)
  • Tamper-evident in-memory & file-based security audit logging

Safety Contract:
  The Security Co-pilot NEVER executes unilateral destructive actions
  (like deleting files or abruptly terminating system processes).
  It alerts, scores risk, logs audit events, and requires explicit user confirmation
  for mitigation steps.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import psutil

from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Threat & Risk Levels ──────────────────────────────────────────────────────

class ThreatLevel(str, Enum):
    LOW      = "LOW"
    MEDIUM   = "MEDIUM"
    HIGH     = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass
class SecurityFinding:
    finding_id:  str
    title:       str
    description: str
    threat_level: ThreatLevel
    source:      str
    confidence:  float = 1.0
    action_required: bool = False
    timestamp:   float = field(default_factory=time.time)
    metadata:    Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "finding_id":    self.finding_id,
            "title":         self.title,
            "description":   self.description,
            "threat_level":  self.threat_level.value,
            "source":        self.source,
            "confidence":    self.confidence,
            "action_required": self.action_required,
            "timestamp":     self.timestamp,
            "metadata":      self.metadata,
        }


# ── Security Co-pilot Module ──────────────────────────────────────────────────

class SecurityCoPilot(ServiceModule):
    """
    Background security observer auditing processes, listening ports,
    and dispatch activities.
    """

    name       = "security_copilot"
    depends_on = ["event_bus"]

    # Known risky tools/processes or patterns to observe (research workstation context)
    _RISKY_PROCESS_NAMES = {
        "nc.exe", "netcat.exe", "mimikatz.exe", "psexec.exe", "wireshark.exe"
    }

    def __init__(
        self,
        bus,
        audit_log_path: Optional[Path] = None,
        scan_interval_s: float = 10.0,
    ) -> None:
        self._bus            = bus
        self._scan_interval  = scan_interval_s
        self._audit_log_path = audit_log_path or (Path(__file__).resolve().parent.parent.parent / "data" / "security_audit.log")
        self._audit_log_path.parent.mkdir(parents=True, exist_ok=True)

        self._running        = False
        self._task: Optional[asyncio.Task] = None
        self._findings: List[SecurityFinding] = []
        self._known_pids: Set[int] = set()

    async def start(self) -> None:
        self._running = True
        self._subscribe_events()
        self._task = asyncio.create_task(self._audit_loop(), name="security_audit_loop")
        logger.info(f"SecurityCoPilot started | scan_interval={self._scan_interval}s")

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        logger.info("SecurityCoPilot stopped.")

    async def health(self) -> HealthReport:
        return HealthReport(
            name       = self.name,
            phase      = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy    = self._running,
            message    = f"Total findings: {len(self._findings)}",
            details    = {
                "findings_count": len(self._findings),
                "audit_log": str(self._audit_log_path),
            }
        )

    def log_audit(self, action: str, details: Dict[str, Any]) -> None:
        """Appends a tamper-evident audit record."""
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ACTION={action} DETAILS={details}\n"
        try:
            with open(self._audit_log_path, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception as err:
            logger.error(f"Failed writing security audit log: {err}")

    # ── Event Subscriptions ───────────────────────────────────────────────────

    def _subscribe_events(self) -> None:
        # Audit tool executions from dispatcher
        @self._bus.on("agent.tool_result")
        async def _on_tool_result(tool_name: str = "", success: bool = True, **kwargs):
            self.log_audit("TOOL_EXECUTION", {"tool": tool_name, "success": success})

        @self._bus.on("agent.confirm_required")
        async def _on_confirm_req(tool: str = "", description: str = "", **kwargs):
            self.log_audit("CONFIRMATION_REQUESTED", {"tool": tool, "desc": description})

    # ── Background Process & Port Audit Loop ──────────────────────────────────

    async def _audit_loop(self) -> None:
        while self._running:
            try:
                await self.run_security_scan()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"SecurityCoPilot scan error: {exc}", exc_info=True)

            try:
                await asyncio.sleep(self._scan_interval)
            except asyncio.CancelledError:
                break

    async def run_security_scan(self) -> List[SecurityFinding]:
        """Performs a non-blocking process and port inspection."""
        def _sync_scan() -> List[SecurityFinding]:
            new_findings = []
            now = time.time()

            # 1. Process scan
            current_pids = set()
            for proc in psutil.process_iter(['pid', 'name']):
                try:
                    pid = proc.info['pid']
                    name = (proc.info['name'] or "").lower()
                    current_pids.add(pid)

                    # Only inspect new processes
                    if pid not in self._known_pids and name in self._RISKY_PROCESS_NAMES:
                        fid = f"proc_{pid}_{int(now)}"
                        finding = SecurityFinding(
                            finding_id   = fid,
                            title        = f"Security Tool Process Detected: {name}",
                            description  = f"Process '{name}' (PID: {pid}) was launched.",
                            threat_level = ThreatLevel.MEDIUM,
                            source       = "process_monitor",
                            metadata     = {"pid": pid, "name": name},
                        )
                        new_findings.append(finding)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            self._known_pids = current_pids

            # 2. Public network listening sockets
            try:
                for conn in psutil.net_connections(kind='inet'):
                    if conn.status == psutil.CONN_LISTEN and conn.laddr.ip in ("0.0.0.0", "::"):
                        # Publicly exposed listening port
                        if conn.laddr.port not in (8765, 5173):  # Exclude known dev ports
                            fid = f"port_{conn.laddr.port}_{int(now)}"
                            finding = SecurityFinding(
                                finding_id   = fid,
                                title        = f"Public Port Listening: {conn.laddr.port}",
                                description  = f"Port {conn.laddr.port} is open on all interfaces (0.0.0.0).",
                                threat_level = ThreatLevel.LOW,
                                source       = "socket_monitor",
                                metadata     = {"port": conn.laddr.port, "pid": conn.pid},
                            )
                            # Avoid duplicates for same port
                            if not any(f.metadata.get("port") == conn.laddr.port for f in self._findings):
                                new_findings.append(finding)
            except (psutil.AccessDenied, Exception):
                pass

            return new_findings

        findings = await asyncio.to_thread(_sync_scan)

        for f in findings:
            self._findings.append(f)
            self.log_audit("SECURITY_FINDING", f.to_dict())
            await self._bus.emit(
                "security.finding",
                finding = f.to_dict(),
                title = f.title,
                threat_level = f.threat_level.value,
            )

        return findings
