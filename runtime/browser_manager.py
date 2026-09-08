"""
jarvis/runtime/browser_manager.py
──────────────────────────────────
Managed Browser Discovery, Lifecycle & Session Ownership Subsystem.

Responsibilities:
- Detect installed desktop browsers from Windows Registry (Edge, Chrome, Brave, Firefox)
- Identify system default browser
- Launch and own dedicated Chromium instances with dedicated JARVIS user-data profile
- Ephemeral localhost CDP port allocation strictly bound to 127.0.0.1
- Process and HWND ownership tracking (prevents terminating user-owned applications)
- Tab ownership and multi-mission isolation
- Safe, non-destructive shutdown
"""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

from jarvis.runtime.browser_cdp import CDPClient

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"


@dataclass
class BrowserMetadata:
    """Installed browser information discovered from system."""
    name: str
    prog_id: str
    executable_path: str
    version: str = "unknown"
    is_default: bool = False
    supports_cdp: bool = True


@dataclass
class BrowserTab:
    """Descriptor of a controlled browser tab."""
    target_id: str
    title: str
    url: str
    ws_url: str
    mission_id: Optional[str] = None
    created_at: float = field(default_factory=time.time)


class BrowserManager:
    """
    Subsystem responsible for discovering browsers, managing the dedicated
    JARVIS Chromium instance, maintaining strict process/profile ownership,
    and routing CDP commands to isolated tabs.
    """

    _instance: Optional["BrowserManager"] = None

    def __init__(self, profile_dir: Optional[str] = None) -> None:
        local_app_data = os.getenv("LOCALAPPDATA", os.path.expanduser("~"))
        self.profile_dir = profile_dir or os.path.join(local_app_data, "JARVIS", "browser_profile")
        os.makedirs(self.profile_dir, exist_ok=True)

        self._installed_browsers: Dict[str, BrowserMetadata] = {}
        self._cdp_port: Optional[int] = None
        self._process: Optional[subprocess.Popen] = None
        self._browser_cdp: Optional[CDPClient] = None
        self._tabs: Dict[str, BrowserTab] = {}
        self._tab_clients: Dict[str, CDPClient] = {}
        self._active_target_id: Optional[str] = None
        self._lock = asyncio.Lock()

    @classmethod
    def get_instance(cls) -> "BrowserManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ── 1. Browser Discovery ──────────────────────────────────────────────────

    def detect_installed_browsers(self) -> Dict[str, BrowserMetadata]:
        r"""
        Discovers installed web browsers on Windows from Registry:
        - HKLM\Software\Clients\StartMenuInternet
        - HKCU\Software\Clients\StartMenuInternet
        Also resolves the system default browser from UserChoice.
        """
        browsers: Dict[str, BrowserMetadata] = {}
        if not IS_WINDOWS:
            # Unix / Mock fallback
            for name, path in [("Chrome", "/usr/bin/google-chrome"), ("Edge", "/usr/bin/microsoft-edge")]:
                if os.path.exists(path):
                    browsers[name] = BrowserMetadata(name=name, prog_id=name, executable_path=path)
            self._installed_browsers = browsers
            return browsers

        import winreg

        default_prog_id = self._get_default_browser_prog_id()

        # Helper to scan a registry hive
        def _scan_hive(hive, hive_name: str):
            key_path = r"Software\Clients\StartMenuInternet"
            try:
                with winreg.OpenKey(hive, key_path) as root_key:
                    num_subkeys, _, _ = winreg.QueryInfoKey(root_key)
                    for i in range(num_subkeys):
                        try:
                            subkey_name = winreg.EnumKey(root_key, i)
                            with winreg.OpenKey(root_key, subkey_name) as b_key:
                                display_name, _ = winreg.QueryValue(b_key, None)
                                # Get open command
                                cmd_path = rf"Software\Clients\StartMenuInternet\{subkey_name}\shell\open\command"
                                try:
                                    with winreg.OpenKey(hive, cmd_path) as c_key:
                                        cmd, _ = winreg.QueryValue(c_key, None)
                                        # Parse executable path from command string
                                        clean_exe = cmd.strip(' "')
                                        if clean_exe.endswith('.exe"'):
                                            clean_exe = clean_exe.split('.exe"')[0] + '.exe'
                                        elif '.exe ' in clean_exe:
                                            clean_exe = clean_exe.split('.exe ')[0] + '.exe'
                                        clean_exe = clean_exe.strip('"')

                                        if os.path.exists(clean_exe):
                                            b_name = display_name or subkey_name
                                            supports_cdp = any(
                                                x in clean_exe.lower() for x in ("chrome", "msedge", "edge", "brave")
                                            )
                                            is_def = (default_prog_id and default_prog_id.lower() in subkey_name.lower()) or (
                                                default_prog_id and default_prog_id.lower() in b_name.lower()
                                            )
                                            browsers[b_name] = BrowserMetadata(
                                                name=b_name,
                                                prog_id=subkey_name,
                                                executable_path=clean_exe,
                                                is_default=is_def,
                                                supports_cdp=supports_cdp,
                                            )
                                except Exception:
                                    pass
                        except Exception:
                            pass
            except Exception:
                pass

        _scan_hive(winreg.HKEY_CURRENT_USER, "HKCU")
        _scan_hive(winreg.HKEY_LOCAL_MACHINE, "HKLM")

        # Ensure Edge fallback if present in Program Files
        if not any("edge" in b.lower() for b in browsers):
            edge_candidates = [
                os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
                os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
            ]
            for ec in edge_candidates:
                if os.path.exists(ec):
                    browsers["Microsoft Edge"] = BrowserMetadata(
                        name="Microsoft Edge",
                        prog_id="MSEdgeHTM",
                        executable_path=ec,
                        is_default=(default_prog_id == "MSEdgeHTM"),
                        supports_cdp=True,
                    )
                    break

        self._installed_browsers = browsers
        return browsers

    def _get_default_browser_prog_id(self) -> str:
        """Reads user choice ProgId from registry."""
        if not IS_WINDOWS:
            return ""
        import winreg
        try:
            path = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                prog_id, _ = winreg.QueryValueEx(key, "ProgId")
                return str(prog_id)
        except Exception:
            return ""

    def get_best_chromium_executable(self) -> Optional[str]:
        """Returns path of the most suitable installed Chromium browser (Edge, Chrome, or Brave)."""
        browsers = self.detect_installed_browsers()
        # Prefer default if it supports CDP
        for b in browsers.values():
            if b.is_default and b.supports_cdp and os.path.exists(b.executable_path):
                return b.executable_path

        # Otherwise Edge > Chrome > Brave
        priority = ["edge", "chrome", "brave"]
        for p in priority:
            for b in browsers.values():
                if p in b.name.lower() and b.supports_cdp and os.path.exists(b.executable_path):
                    return b.executable_path

        return None

    # ── 2. Process & Profile Lifecycle ────────────────────────────────────────

    def _find_free_localhost_port(self) -> int:
        """Finds an unused ephemeral TCP port strictly on 127.0.0.1."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    async def ensure_browser_running(self, headless: bool = False) -> int:
        """
        Launches the dedicated JARVIS-owned Chromium instance with ephemeral CDP port.
        Returns the active CDP port.
        """
        async with self._lock:
            if self._process and self._process.poll() is None and self._cdp_port:
                # Process alive, verify CDP port responsiveness
                if await self._is_cdp_responsive(self._cdp_port):
                    return self._cdp_port

            # Need to launch
            exe_path = self.get_best_chromium_executable()
            if not exe_path:
                raise RuntimeError("No supported Chromium browser (Edge, Chrome, Brave) found on system.")

            port = self._find_free_localhost_port()

            cmd = [
                exe_path,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={self.profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-features=Translate,OptimizationHints",
                "about:blank",
            ]
            if headless:
                cmd.append("--headless=new")

            logger.info(f"[BrowserManager] Launching owned browser on port {port} with profile {self.profile_dir}")
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._cdp_port = port

            # Wait for CDP endpoint to respond
            for attempt in range(25):
                await asyncio.sleep(0.3)
                if await self._is_cdp_responsive(port):
                    logger.info(f"[BrowserManager] Browser successfully online on 127.0.0.1:{port}")
                    await self._refresh_tabs()
                    return port

            # Timed out
            self.stop_browser()
            raise TimeoutError("Failed to connect to browser CDP endpoint within 7.5s.")

    async def _is_cdp_responsive(self, port: int) -> bool:
        """Checks if http://127.0.0.1:<port>/json/version responds."""
        try:
            async with httpx.AsyncClient(timeout=1.0) as client:
                resp = await client.get(f"http://127.0.0.1:{port}/json/version")
                return resp.status_code == 200
        except Exception:
            return False

    def is_owned_process(self, pid: int) -> bool:
        """Verifies if the given PID belongs to the JARVIS-managed browser."""
        return self._process is not None and self._process.pid == pid

    def stop_browser(self) -> None:
        """Terminates ONLY the JARVIS-owned browser process."""
        if self._process:
            logger.info(f"[BrowserManager] Stopping owned browser process PID {self._process.pid}")
            try:
                self._process.terminate()
                self._process.wait(timeout=3.0)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass
            self._process = None

        self._cdp_port = None
        self._tabs.clear()
        self._tab_clients.clear()
        self._active_target_id = None

    def terminate_external_process_attempt(self, external_pid: int) -> bool:
        """
        Explicitly rejects terminating any process that is NOT owned by JARVIS.
        Returns False (refusal to terminate).
        """
        if not self.is_owned_process(external_pid):
            logger.warning(
                f"[BrowserManager] Refusing to terminate unowned/external process PID {external_pid}."
            )
            return False
        return True

    # ── 3. Tab Management & Mission Ownership ─────────────────────────────────

    async def _refresh_tabs(self) -> List[BrowserTab]:
        """Fetches active targets from http://127.0.0.1:<port>/json/list."""
        if not self._cdp_port:
            return []

        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"http://127.0.0.1:{self._cdp_port}/json/list")
                if resp.status_code != 200:
                    return []
                targets = resp.json()

            current_tabs: Dict[str, BrowserTab] = {}
            for t in targets:
                if t.get("type") == "page":
                    tid = t.get("id", "")
                    # Keep existing mission assignment if known
                    existing_m = self._tabs[tid].mission_id if tid in self._tabs else None
                    ws_url = t.get("webSocketDebuggerUrl", "")
                    tab = BrowserTab(
                        target_id=tid,
                        title=t.get("title", ""),
                        url=t.get("url", ""),
                        ws_url=ws_url,
                        mission_id=existing_m,
                    )
                    current_tabs[tid] = tab

            self._tabs = current_tabs
            if self._tabs and (self._active_target_id not in self._tabs):
                self._active_target_id = next(iter(self._tabs.keys()))

            return list(self._tabs.values())
        except Exception as exc:
            logger.warning(f"[BrowserManager] Failed to query /json/list: {exc}")
            return []

    async def get_or_create_tab(self, mission_id: Optional[str] = None) -> BrowserTab:
        """
        Returns an owned tab for the mission, or opens a new tab.
        Ensures strict mission tab isolation.
        """
        await self.ensure_browser_running()
        await self._refresh_tabs()

        # If mission specified, find tab assigned to it
        if mission_id:
            for tab in self._tabs.values():
                if tab.mission_id == mission_id:
                    self._active_target_id = tab.target_id
                    return tab

        # Find any unassigned page tab
        for tab in self._tabs.values():
            if tab.mission_id is None:
                tab.mission_id = mission_id
                self._active_target_id = tab.target_id
                return tab

        # Otherwise create a new tab via /json/new
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.put(f"http://127.0.0.1:{self._cdp_port}/json/new?about:blank")
            data = resp.json()
            tid = data.get("id", "")
            tab = BrowserTab(
                target_id=tid,
                title=data.get("title", ""),
                url=data.get("url", ""),
                ws_url=data.get("webSocketDebuggerUrl", ""),
                mission_id=mission_id,
            )
            self._tabs[tid] = tab
            self._active_target_id = tid
            return tab

    async def get_tab_cdp_client(self, target_id: Optional[str] = None) -> CDPClient:
        """Gets or establishes a CDPClient connection to the specified tab."""
        tid = target_id or self._active_target_id
        if not tid or tid not in self._tabs:
            tab = await self.get_or_create_tab()
            tid = tab.target_id

        tab = self._tabs[tid]
        if tid in self._tab_clients:
            client = self._tab_clients[tid]
            if not client._is_closed:
                return client

        if not tab.ws_url:
            await self._refresh_tabs()
            tab = self._tabs[tid]

        client = CDPClient(tab.ws_url)
        await client.connect()
        await client.enable_domains()
        self._tab_clients[tid] = client
        return client

    async def close_tab(self, target_id: str) -> bool:
        """Closes a specific tab via /json/close/<id>."""
        if not self._cdp_port or target_id not in self._tabs:
            return False

        # Close client first
        if target_id in self._tab_clients:
            await self._tab_clients[target_id].close()
            self._tab_clients.pop(target_id, None)

        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"http://127.0.0.1:{self._cdp_port}/json/close/{target_id}")
            self._tabs.pop(target_id, None)
            if self._active_target_id == target_id:
                self._active_target_id = next(iter(self._tabs.keys())) if self._tabs else None
            return resp.status_code == 200

    def get_status(self) -> Dict[str, Any]:
        """Returns structured health and status dictionary."""
        is_running = bool(self._process and self._process.poll() is None)
        return {
            "browser_running": is_running,
            "cdp_port": self._cdp_port,
            "pid": self._process.pid if is_running else None,
            "profile_dir": self.profile_dir,
            "tab_count": len(self._tabs),
            "tabs": [
                {
                    "target_id": t.target_id,
                    "title": t.title,
                    "url": t.url,
                    "mission_id": t.mission_id,
                }
                for t in self._tabs.values()
            ],
            "active_target_id": self._active_target_id,
        }
