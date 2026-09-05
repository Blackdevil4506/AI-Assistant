"""
jarvis/agent/tools/system.py
─────────────────────────────
Windows system-control tools for the JARVIS agent.

Tools registered here:
  get_system_info   — CPU / RAM / disk / battery snapshot
  get_datetime      — current date, time, timezone
  launch_app        — open any application by name or path
  open_url          — open a URL in the default browser
  list_processes    — running processes filtered by name
  kill_process      — terminate a process by name or PID
  set_volume        — set system master volume (0–100)
  take_screenshot   — capture the screen (privacy-gated)
"""
from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

from jarvis.agent.tools.registry import tool, ToolResult, ToolStatus


# ── App name aliases (common voice phrasings → Windows executables) ────────────

_APP_ALIASES: dict[str, str] = {
    # Browsers
    "chrome":               "chrome",
    "google chrome":        "chrome",
    "browser":              "chrome",
    "firefox":              "firefox",
    "edge":                 "msedge",
    "microsoft edge":       "msedge",
    # Editors / IDEs
    "vscode":               "code",
    "vs code":              "code",
    "visual studio code":   "code",
    "notepad":              "notepad",
    "notepad plus":         "notepad++",
    # Terminals
    "terminal":             "wt",
    "windows terminal":     "wt",
    "cmd":                  "cmd",
    "command prompt":       "cmd",
    "powershell":           "powershell",
    "pwsh":                 "pwsh",
    # Utilities
    "explorer":             "explorer",
    "file explorer":        "explorer",
    "files":                "explorer",
    "calculator":           "calc",
    "task manager":         "taskmgr",
    "control panel":        "control",
    "settings":             "ms-settings:",
    "paint":                "mspaint",
    "wordpad":              "wordpad",
    # Apps
    "spotify":              "spotify",
    "discord":              "discord",
    "slack":                "slack",
    "teams":                "teams",
    "zoom":                 "zoom",
    "obs":                  "obs64",
    # Office
    "word":                 "winword",
    "excel":                "excel",
    "powerpoint":           "powerpnt",
    "outlook":              "outlook",
}


# ── get_system_info ────────────────────────────────────────────────────────────

@tool(
    name        = "get_system_info",
    description = (
        "Return a snapshot of current system resource usage: CPU percentage, "
        "RAM used/total, disk usage on C:, and battery level if applicable. "
        "Use when the user asks about system performance or resource usage."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "detail": {
                "type": "string",
                "enum": ["overview", "cpu", "ram", "disk", "battery", "all"],
                "description": "Level of detail. Defaults to 'overview'.",
            }
        },
        "required": [],
    },
    category = "system",
)
async def get_system_info(detail: str = "overview") -> ToolResult:
    try:
        import psutil  # type: ignore
    except ImportError:
        return ToolResult(status=ToolStatus.SUCCESS, data="psutil is not installed. Run: pip install psutil")

    loop = asyncio.get_running_loop()

    def _collect():
        cpu   = psutil.cpu_percent(interval=0.5)
        ram   = psutil.virtual_memory()
        lines = []

        if detail in ("overview", "cpu", "all"):
            lines.append(
                f"CPU: {cpu:.1f}%  ({psutil.cpu_count(logical=False)} physical "
                f"/ {psutil.cpu_count()} logical cores)"
            )
        if detail in ("overview", "ram", "all"):
            used = ram.used  // 1024**3
            total = ram.total // 1024**3
            lines.append(f"RAM: {used} GB used of {total} GB ({ram.percent:.1f}%)")

        if detail in ("overview", "disk", "all"):
            try:
                disk = psutil.disk_usage("C:/")
                used_gb  = disk.used  // 1024**3
                total_gb = disk.total // 1024**3
                lines.append(f"Disk C: {used_gb} GB used of {total_gb} GB ({disk.percent:.1f}%)")
            except Exception:
                pass

        if detail in ("battery", "all", "overview"):
            bat = psutil.sensors_battery()
            if bat:
                status = "charging" if bat.power_plugged else "on battery"
                lines.append(f"Battery: {bat.percent:.0f}% ({status})")

        return ToolResult(status=ToolStatus.SUCCESS, data="\n").join(lines) if lines else "No data available."

    return await loop.run_in_executor(None, _collect)


# ── get_datetime ───────────────────────────────────────────────────────────────

@tool(
    name        = "get_datetime",
    description = (
        "Return the current local date, time, day of week, and timezone. "
        "Use when the user asks what time or date it is."
    ),
    parameters  = {"type": "object", "properties": {}, "required": []},
    category    = "system",
)
async def get_datetime() -> ToolResult:
    now = datetime.now().astimezone()
    return (
        f"{now.strftime('%A, %B %d %Y')}  —  "
        f"{now.strftime('%H:%M:%S')}  "
        f"({now.tzname()})"
    )


# ── launch_app ─────────────────────────────────────────────────────────────────

@tool(
    name        = "launch_app",
    description = (
        "Launch an application on the Windows workstation. "
        "Accepts common spoken names ('chrome', 'vs code', 'spotify') or "
        "an explicit executable name / full path."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "app_name": {
                "type": "string",
                "description": (
                    "Application name (e.g. 'chrome', 'vs code', 'spotify') "
                    "or executable path."
                ),
            }
        },
        "required": ["app_name"],
    },
    requires_confirmation = True,
    category = "system",
)
async def launch_app(app_name: str) -> ToolResult:
    exe = _APP_ALIASES.get(app_name.lower().strip(), app_name)
    try:
        if sys.platform == "win32":
            subprocess.Popen(exe, shell=True)
        else:
            # Fallback for non-Windows dev/testing
            subprocess.Popen(["xdg-open", exe])
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Launched {app_name}.")
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Could not launch '{app_name}': {exc}")


# ── open_url ───────────────────────────────────────────────────────────────────

@tool(
    name        = "open_url",
    description = (
        "Open a URL in the default web browser. "
        "Use when the user asks to open a website or a specific URL."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "Full URL including scheme, e.g. https://example.com",
            }
        },
        "required": ["url"],
    },
    category = "system",
)
async def open_url(url: str) -> ToolResult:
    import webbrowser
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return ToolResult(status=ToolStatus.SUCCESS, data=f"Opened {url} in the browser.")


# ── list_processes ─────────────────────────────────────────────────────────────

@tool(
    name        = "list_processes",
    description = (
        "List running processes, optionally filtered by name. "
        "Returns PID, name, CPU %, and memory usage."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "filter_name": {
                "type": "string",
                "description": "Optional substring to filter process names (case-insensitive).",
            },
            "top_n": {
                "type": "integer",
                "description": "Limit results to top N processes by CPU usage. Default 10.",
            },
        },
        "required": [],
    },
    category = "system",
)
async def list_processes(filter_name: str = "", top_n: int = 10) -> ToolResult:
    try:
        import psutil  # type: ignore
    except ImportError:
        return ToolResult(status=ToolStatus.SUCCESS, data="psutil not installed.")

    loop = asyncio.get_running_loop()

    def _list():
        procs = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
            try:
                info = p.info
                if filter_name and filter_name.lower() not in info["name"].lower():
                    continue
                procs.append(info)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        procs.sort(key=lambda x: x.get("cpu_percent") or 0, reverse=True)
        procs = procs[:top_n]

        if not procs:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"No processes matching '{filter_name}'.") if filter_name else "No processes found."

        lines = [f"{'PID':>6}  {'Name':<30}  {'CPU%':>5}  {'RAM MB':>7}"]
        lines.append("─" * 56)
        for p in procs:
            ram_mb = (p.get("memory_info").rss // 1024**2) if p.get("memory_info") else 0
            lines.append(
                f"{p['pid']:>6}  {p['name']:<30}  "
                f"{p.get('cpu_percent', 0):>5.1f}  {ram_mb:>7}"
            )
        return ToolResult(status=ToolStatus.SUCCESS, data="\n").join(lines)

    return await loop.run_in_executor(None, _list)


# ── kill_process ───────────────────────────────────────────────────────────────

@tool(
    name        = "kill_process",
    description = "Terminate a process by its name or PID. Requires user confirmation.",
    parameters  = {
        "type": "object",
        "properties": {
            "identifier": {
                "type": "string",
                "description": "Process name (e.g. 'notepad.exe') or numeric PID.",
            }
        },
        "required": ["identifier"],
    },
    requires_confirmation = True,
    category = "system",
)
async def kill_process(identifier: str) -> ToolResult:
    try:
        import psutil  # type: ignore
    except ImportError:
        return ToolResult(status=ToolStatus.SUCCESS, data="psutil not installed.")

    killed = []
    errors = []

    # Numeric PID
    if identifier.isdigit():
        try:
            p = psutil.Process(int(identifier))
            name = p.name()
            p.terminate()
            killed.append(f"{name} (PID {identifier})")
        except Exception as exc:
            errors.append(str(exc))
    else:
        # Name match
        for p in psutil.process_iter(["pid", "name"]):
            try:
                if identifier.lower() in p.info["name"].lower():
                    p.terminate()
                    killed.append(f"{p.info['name']} (PID {p.pid})")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    if killed:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Terminated: {', '.join(killed)}.")
    if errors:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Failed to terminate '{identifier}': {'; '.join(errors)}")
    return ToolResult(status=ToolStatus.SUCCESS, data=f"No process matching '{identifier}' found.")


# ── set_volume ─────────────────────────────────────────────────────────────────

@tool(
    name        = "set_volume",
    description = "Set the Windows master output volume to a percentage (0–100).",
    parameters  = {
        "type": "object",
        "properties": {
            "level": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Volume level as a percentage.",
            }
        },
        "required": ["level"],
    },
    category = "system",
)
async def set_volume(level: int) -> ToolResult:
    level = max(0, min(100, int(level)))
    try:
        # pycaw — Windows Core Audio API wrapper
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL  # type: ignore

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = cast(interface, POINTER(IAudioEndpointVolume))
        volume.SetMasterVolumeLevelScalar(level / 100.0, None)
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Volume set to {level}%.")
    except ImportError:
        pass

    # Fallback: nircmd (if installed)
    try:
        nircmd_level = int(level / 100 * 65535)
        subprocess.run(["nircmd", "setsysvolume", str(nircmd_level)], check=True)
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Volume set to {level}% via nircmd.")
    except Exception:
        pass

    # Last resort: PowerShell
    try:
        ps = (
            f"$obj = New-Object -ComObject WScript.Shell; "
            f"$vol = [math]::Round({level} / 100 * 65535); "
            f"(New-Object -ComObject WScript.Shell).SendKeys([char]174)"  # mute toggle hack
        )
        # Use the proper approach
        ps2 = (
            f"Add-Type -TypeDefinition 'using System.Runtime.InteropServices; "
            f"public class Vol {{[DllImport(\"winmm.dll\")] public static extern int waveOutSetVolume(IntPtr h, uint v);}}';"
            f"$v = [uint32](({level}/100)*0xFFFF); "
            f"[Vol]::waveOutSetVolume([IntPtr]::Zero, ($v | ($v -shl 16)))"
        )
        subprocess.run(["powershell", "-Command", ps2], capture_output=True)
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Volume set to approximately {level}%.")
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Could not set volume: {exc}. Install pycaw: pip install pycaw")


# ── take_screenshot ────────────────────────────────────────────────────────────

@tool(
    name        = "take_screenshot",
    description = (
        "Capture the current screen and save it to a file. "
        "Only call this when the user explicitly requests a screenshot."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "filename": {
                "type": "string",
                "description": "Output filename without extension. Saved to ~/Desktop/. Default: 'screenshot'.",
            }
        },
        "required": [],
    },
    requires_confirmation = True,
    category = "system",
)
async def take_screenshot(filename: str = "screenshot") -> ToolResult:
    try:
        import PIL.ImageGrab as ImageGrab  # type: ignore
    except ImportError:
        return ToolResult(status=ToolStatus.SUCCESS, data="Pillow not installed. Run: pip install Pillow")

    from datetime import datetime as dt
    timestamp = dt.now().strftime("%Y%m%d_%H%M%S")
    safe_name = "".join(c for c in filename if c.isalnum() or c in "._- ")
    path = Path.home() / "Desktop" / f"{safe_name}_{timestamp}.png"

    def _capture_and_save():
        img = ImageGrab.grab()
        img.save(str(path))
        return img

    loop = asyncio.get_running_loop()
    pil_img = await loop.run_in_executor(None, _capture_and_save)

    images = None
    try:
        from jarvis.agent.ai.vision import VisionPreprocessor
        ai_image = VisionPreprocessor.preprocess(pil_img, mime_type="image/png")
        images = [ai_image]
    except Exception as exc:
        logger.warning(f"Could not convert screenshot to AIImage: {exc}")

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=f"Screenshot saved to {path}.",
        images=images,
    )
