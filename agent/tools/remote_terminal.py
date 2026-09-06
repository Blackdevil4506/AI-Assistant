"""
Supervised Remote Terminal Subsystem for J.A.R.V.I.S.
Provides:
- PowerShell AST & Intent Analysis (encoded commands, invocation, downloads, reflection)
- Layered SecurityGate Policy Enforcement (ALLOW, CONFIRM_REQUIRED, DENY)
- Windows Job Object Process Sandboxing (Memory limit, CPU limit, tree kill)
- Execution Timeout & Cancellation
- Real-time Output Redaction (scrubbing secrets and tokens)
- Cryptographic Audit Receipts
"""

from __future__ import annotations
import asyncio
import dataclasses
import datetime
import enum
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("agent.tools.remote_terminal")

# Windows Job Object API (conditional for Windows hosts)
IS_WINDOWS = sys.platform == "win32"
if IS_WINDOWS:
    try:
        import win32job
        import win32process
        import win32api
        import win32con
    except ImportError:
        win32job = None
        win32process = None
        win32api = None
        win32con = None
else:
    win32job = None
    win32process = None
    win32api = None
    win32con = None


class CommandIntent(enum.Enum):
    OBSERVE = "OBSERVE"                  # dir, cat, git status, hostname
    MUTATE_SAFE = "MUTATE_SAFE"          # git pull, npm test, python script.py
    MUTATE_DANGEROUS = "MUTATE_DANGEROUS"# net user, reg add, Stop-Computer, Format-Volume
    MALICIOUS_OBFUSCATED = "MALICIOUS"   # encoded commands, download cradles, memory reflection


@dataclasses.dataclass
class TerminalClassification:
    intent: CommandIntent
    requires_confirmation: bool
    is_blocked: bool
    risk_score: int                       # 0 (safe) to 100 (critical threat)
    matched_reasons: List[str]
    clean_command: str


@dataclasses.dataclass
class TerminalReceipt:
    receipt_id: str
    client_command_id: str
    device_id: str
    raw_command: str
    classification: str
    exit_code: int
    duration_ms: int
    stdout_hash: str
    output_truncated: bool
    executed_at: str
    redacted_output: str


class PowerShellASTAnalyzer:
    """
    Analyzes commands to classify intent and detect evasion techniques:
    - Encoded commands (-enc, -encodedcommand)
    - Download strings (Invoke-WebRequest, DownloadString, irm, iwr, curl)
    - Reflection & dynamic invocation (&, iex, Invoke-Expression)
    - Sensitive host mutation (Stop-Computer, Restart-Computer, reg.exe, net.exe)
    """

    DANGEROUS_PATTERNS = [
        (re.compile(r"-(?:e|enc|encodedcommand)\s+[a-zA-Z0-9+/=]+", re.IGNORECASE), "Base64 encoded command detected", 90),
        (re.compile(r"(?:downloadstring|downloaddata|downloadfile)", re.IGNORECASE), "Web download cradle detected", 95),
        (re.compile(r"(?:iex|invoke-expression)\s+", re.IGNORECASE), "Dynamic expression invocation (IEX) detected", 85),
        (re.compile(r"\[(?:system\.)?reflection\.assembly\]", re.IGNORECASE), "Direct assembly reflection detected", 95),
        (re.compile(r"(?:format-volume|clear-disk|initialize-disk)", re.IGNORECASE), "Disk destruction command detected", 100),
        (re.compile(r"(?:stop-computer|restart-computer)", re.IGNORECASE), "Host power state mutation detected", 75),
        (re.compile(r"(?:shutdown|reboot)\s+", re.IGNORECASE), "Host shutdown/reboot command detected", 75),
        (re.compile(r"(?:net\s+user|net\s+localgroup)", re.IGNORECASE), "Local user account manipulation detected", 90),
        (re.compile(r"(?:reg\s+add|reg\s+delete)", re.IGNORECASE), "Registry direct mutation detected", 85),
        (re.compile(r"(?:remove-item|rmdir|del)\s+.*-recurse", re.IGNORECASE), "Recursive file deletion detected", 80),
    ]

    SAFE_OBSERVE_PREFIXES = {
        "dir", "ls", "get-childitem", "cat", "type", "get-content",
        "git status", "git log", "git diff", "git branch",
        "docker ps", "docker images", "hostname", "whoami", "ipconfig",
        "systeminfo", "echo", "pwd", "get-location", "get-process"
    }

    AST_HELPER_PATH = Path(__file__).parent / "ast_helper.ps1"

    @classmethod
    def _parse_via_powershell_ast(cls, command_str: str) -> Optional[Dict[str, Any]]:
        """Invokes PowerShell parser to retrieve structured AST tokens and commands."""
        if not IS_WINDOWS or not cls.AST_HELPER_PATH.exists():
            return None
        try:
            import base64
            b64_cmd = base64.b64encode(command_str.encode("utf-8")).decode("ascii")
            res = subprocess.run(
                [
                    "powershell", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass",
                    "-File", str(cls.AST_HELPER_PATH),
                    "-CmdBase64", b64_cmd
                ],
                capture_output=True,
                text=True,
                timeout=5
            )
            if res.returncode == 0 and res.stdout.strip():
                return json.loads(res.stdout.strip())
        except Exception as e:
            logger.debug(f"PowerShell AST helper invocation failed: {e}")
        return None

    @classmethod
    def classify(cls, command_str: str) -> TerminalClassification:
        cmd_stripped = command_str.strip()
        matched_reasons: List[str] = []
        max_risk = 0

        # 1. Genuine PowerShell AST Parsing
        ast_data = cls._parse_via_powershell_ast(cmd_stripped)
        if ast_data:
            commands = [c.lower() for c in ast_data.get("commands", [])]
            invokes = [i.lower() for i in ast_data.get("invokes", [])]
            types = [t.lower() for t in ast_data.get("types", [])]
            elements = [e.lower() for e in ast_data.get("elements", [])]

            # Dangerous cmdlets & aliases (PowerShell execution, download cradles, dynamic invocation)
            dangerous_cmds = {
                "format-volume": ("Disk destruction command in AST", 100),
                "clear-disk": ("Disk destruction command in AST", 100),
                "initialize-disk": ("Disk destruction command in AST", 100),
                "stop-computer": ("Host power state mutation in AST", 75),
                "restart-computer": ("Host power state mutation in AST", 75),
                "invoke-expression": ("Dynamic invocation (Invoke-Expression) in AST", 95),
                "iex": ("Dynamic invocation alias (IEX) in AST", 95),
                "invoke-webrequest": ("Web download cmdlet (Invoke-WebRequest) in AST", 90),
                "iwr": ("Web download cmdlet alias (iwr) in AST", 90),
                "invoke-restmethod": ("Web download cmdlet (Invoke-RestMethod) in AST", 90),
                "irm": ("Web download cmdlet alias (irm) in AST", 90),
                "start-process": ("Process spawn (Start-Process) in AST", 70),
                "net": ("Direct net.exe execution in AST", 90),
                "reg": ("Direct reg.exe execution in AST", 85),
            }
            for cmd, (reason, risk) in dangerous_cmds.items():
                if cmd in commands or any(e == cmd for e in elements):
                    matched_reasons.append(reason)
                    max_risk = max(max_risk, risk)

            # Dangerous methods on .NET objects
            dangerous_invokes = {
                "downloadstring": ("Web download cradle (DownloadString) in AST", 95),
                "downloaddata": ("Web download cradle (DownloadData) in AST", 95),
                "downloadfile": ("Web download cradle (DownloadFile) in AST", 95),
                "load": ("Dynamic assembly load in AST", 95),
                "invokemember": ("Dynamic reflection invoke in AST", 95),
                "getmethod": ("Reflection method lookup in AST", 90),
            }
            for inv, (reason, risk) in dangerous_invokes.items():
                if inv in invokes or any(inv in e for e in elements):
                    matched_reasons.append(reason)
                    max_risk = max(max_risk, risk)

            # Dangerous .NET Types
            if any("system.reflection" in t for t in types) or any("system.reflection" in e for e in elements):
                matched_reasons.append("Direct reflection assembly access in AST")
                max_risk = max(max_risk, 95)

            # Encoded / obfuscated scriptblocks or calls
            scriptblocks = ast_data.get("scriptblocks", [])
            for sb in scriptblocks:
                if any(k in sb.lower() for k in ["downloadstring", "iex", "invoke-expression", "system.reflection"]):
                    matched_reasons.append("Obfuscated/Dynamic ScriptBlock detected in AST")
                    max_risk = max(max_risk, 95)

        # 2. Heuristic Regex Patterns (Defense-in-Depth layer)
        for pattern, reason, risk in cls.DANGEROUS_PATTERNS:
            if pattern.search(cmd_stripped):
                matched_reasons.append(reason)
                max_risk = max(max_risk, risk)

        if max_risk >= 90:
            return TerminalClassification(
                intent=CommandIntent.MALICIOUS_OBFUSCATED,
                requires_confirmation=True,
                is_blocked=True,
                risk_score=max_risk,
                matched_reasons=matched_reasons,
                clean_command=cmd_stripped
            )

        if max_risk >= 70:
            return TerminalClassification(
                intent=CommandIntent.MUTATE_DANGEROUS,
                requires_confirmation=True,
                is_blocked=False,
                risk_score=max_risk,
                matched_reasons=matched_reasons,
                clean_command=cmd_stripped
            )

        # Check observe prefixes
        cmd_lower = cmd_stripped.lower()
        is_observe = any(cmd_lower.startswith(prefix) for prefix in cls.SAFE_OBSERVE_PREFIXES)
        if is_observe and not matched_reasons:
            return TerminalClassification(
                intent=CommandIntent.OBSERVE,
                requires_confirmation=False,
                is_blocked=False,
                risk_score=10,
                matched_reasons=[],
                clean_command=cmd_stripped
            )

        # Default standard mutation
        return TerminalClassification(
            intent=CommandIntent.MUTATE_SAFE,
            requires_confirmation=True,
            is_blocked=False,
            risk_score=40,
            matched_reasons=["General shell execution requires confirmation"],
            clean_command=cmd_stripped
        )


class WindowsJobSandbox:
    """
    Manages Windows Job Objects to constrain execution memory and enforce
    kill-on-close process tree termination.
    """

    def __init__(self, memory_limit_mb: int = 1024, cpu_time_limit_seconds: Optional[int] = None) -> None:
        self.memory_limit_mb = memory_limit_mb
        self.cpu_time_limit_seconds = cpu_time_limit_seconds
        self.job_handle = None
        if IS_WINDOWS and win32job:
            try:
                self.job_handle = win32job.CreateJobObject(None, "")
                info = win32job.QueryInformationJobObject(self.job_handle, win32job.JobObjectExtendedLimitInformation)
                # Enforce KILL_ON_JOB_CLOSE so child processes cannot orphan
                info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if self.memory_limit_mb and self.memory_limit_mb > 0:
                    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
                    info["ProcessMemoryLimit"] = self.memory_limit_mb * 1024 * 1024
                if self.cpu_time_limit_seconds and self.cpu_time_limit_seconds > 0:
                    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_JOB_TIME
                    # 1 second = 10,000,000 100-nanosecond ticks
                    info["BasicLimitInformation"]["PerJobUserTimeLimit"] = int(self.cpu_time_limit_seconds * 10_000_000)
                win32job.SetInformationJobObject(self.job_handle, win32job.JobObjectExtendedLimitInformation, info)
                logger.debug(f"Initialized Windows Job Object with {memory_limit_mb}MB limit, {cpu_time_limit_seconds}s CPU limit, KILL_ON_CLOSE")
            except Exception as e:
                logger.warning(f"Could not configure Windows Job Object: {e}")

    def assign_process(self, process_handle: int) -> bool:
        if self.job_handle and win32job:
            try:
                win32job.AssignProcessToJobObject(self.job_handle, process_handle)
                return True
            except Exception as e:
                logger.warning(f"AssignProcessToJobObject failed: {e}")
                return False
        return False

    def terminate(self, exit_code: int = 999) -> bool:
        """Terminates all processes assigned to the Job Object (entire child process tree)."""
        if self.job_handle and win32job:
            try:
                win32job.TerminateJobObject(self.job_handle, exit_code)
                return True
            except Exception as e:
                logger.warning(f"TerminateJobObject failed: {e}")
                return False
        return False

    def close(self) -> None:
        if self.job_handle and win32api:
            try:
                win32api.CloseHandle(self.job_handle)
            except Exception:
                pass
            self.job_handle = None


class SupervisedRemoteTerminal:
    """
    Supervises remote command execution:
    - Pre-flight AST intent classification
    - Windows Job Object sandbox
    - Timeout enforcement (default 30 seconds)
    - Output redaction & size truncation
    - Cryptographic receipt generation
    """

    def __init__(
        self,
        default_timeout_seconds: int = 30,
        max_output_bytes: int = 65536,
        memory_limit_mb: int = 1024
    ) -> None:
        self.default_timeout = default_timeout_seconds
        self.max_output_bytes = max_output_bytes
        self.memory_limit_mb = memory_limit_mb

    @staticmethod
    def redact_secrets(text: str) -> str:
        """Masks API keys, bearer tokens, and credentials in terminal output."""
        patterns = [
            (r"(AIza[0-9A-Za-z-_]{30,})", r"[REDACTED_GEMINI_KEY]"),
            (r"(gsk_[a-zA-Z0-9]{48,})", r"[REDACTED_GROQ_KEY]"),
            (r"(sk-[a-zA-Z0-9]{32,})", r"[REDACTED_OPENAI_KEY]"),
            (r"(Bearer\s+[A-Za-z0-9\-._~+/]+=*)", r"Bearer [REDACTED_TOKEN]"),
            (r"(password|secret|token)\s*=\s*['\"][^'\"]+['\"]", r"\1='[REDACTED]'"),
        ]
        redacted = text
        for pat, repl in patterns:
            redacted = re.sub(pat, repl, redacted, flags=re.IGNORECASE)
        return redacted

    async def execute_command(
        self,
        client_command_id: str,
        device_id: str,
        command_str: str,
        working_dir: Optional[str] = None,
        timeout_seconds: Optional[int] = None
    ) -> Tuple[bool, TerminalReceipt]:
        """
        Executes a command through the supervised pipeline.
        Returns: (success: bool, receipt: TerminalReceipt)
        """
        timeout = timeout_seconds or self.default_timeout
        classification = PowerShellASTAnalyzer.classify(command_str)

        # Block malicious commands outright
        if classification.is_blocked:
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            receipt = TerminalReceipt(
                receipt_id=f"rcpt_{hashlib.sha256(client_command_id.encode()).hexdigest()[:16]}",
                client_command_id=client_command_id,
                device_id=device_id,
                raw_command=command_str,
                classification=classification.intent.value,
                exit_code=-1,
                duration_ms=0,
                stdout_hash=hashlib.sha256(b"BLOCKED").hexdigest(),
                output_truncated=False,
                executed_at=now_iso,
                redacted_output=f"SECURITY_DENY: Command blocked by policy. Matched: {', '.join(classification.matched_reasons)}"
            )
            return False, receipt

        start_time = time.time()
        sandbox = WindowsJobSandbox(memory_limit_mb=self.memory_limit_mb)
        cwd = working_dir or str(Path.home())

        # Determine shell based on platform
        shell_cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", command_str] if IS_WINDOWS else ["/bin/bash", "-c", command_str]

        proc = None
        stdout_data = b""
        stderr_data = b""
        exit_code = 0
        timed_out = False

        try:
            proc = await asyncio.create_subprocess_exec(
                *shell_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd
            )

            # Assign to Windows Job Object
            if IS_WINDOWS and sandbox.job_handle and proc.pid:
                try:
                    if win32api and win32con:
                        h_proc = win32api.OpenProcess(win32con.PROCESS_ALL_ACCESS, False, proc.pid)
                        sandbox.assign_process(int(h_proc))
                except Exception as e:
                    logger.debug(f"Could not assign pid {proc.pid} to Job Object: {e}")

            try:
                stdout_data, stderr_data = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=timeout
                )
                exit_code = proc.returncode or 0
            except asyncio.TimeoutError:
                timed_out = True
                exit_code = -2
                logger.warning(f"Command timed out after {timeout}s: {command_str}")
                sandbox.terminate(exit_code=-2)
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass

        except Exception as e:
            exit_code = -3
            stderr_data = str(e).encode("utf-8")
        finally:
            sandbox.close()

        duration_ms = int((time.time() - start_time) * 1000)
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # Combine output
        combined = stdout_data.decode("utf-8", errors="replace")
        if stderr_data:
            err_text = stderr_data.decode("utf-8", errors="replace")
            combined += f"\n[STDERR]\n{err_text}"
        if timed_out:
            combined += f"\n[TIMEOUT] Execution exceeded {timeout} seconds limit."

        # Redact secrets
        redacted = self.redact_secrets(combined)
        truncated = False
        if len(redacted.encode("utf-8")) > self.max_output_bytes:
            redacted = redacted[:self.max_output_bytes] + "\n...[OUTPUT TRUNCATED BY SUPERVISOR]"
            truncated = True

        out_hash = hashlib.sha256(redacted.encode("utf-8")).hexdigest()
        receipt_id = f"rcpt_{hashlib.sha256((client_command_id + str(duration_ms)).encode()).hexdigest()[:16]}"

        receipt = TerminalReceipt(
            receipt_id=receipt_id,
            client_command_id=client_command_id,
            device_id=device_id,
            raw_command=command_str,
            classification=classification.intent.value,
            exit_code=exit_code,
            duration_ms=duration_ms,
            stdout_hash=out_hash,
            output_truncated=truncated,
            executed_at=now_iso,
            redacted_output=redacted
        )

        return (exit_code == 0), receipt
