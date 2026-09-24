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

        return ToolResult(status=ToolStatus.SUCCESS, data="\n".join(lines)) if lines else ToolResult(status=ToolStatus.SUCCESS, data="No data available.")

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
        return ToolResult(status=ToolStatus.SUCCESS, data="\n".join(lines))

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


# ── Read-Only Perception & Window Topology Tools ──────────────────────────────

@tool(
    name        = "list_windows",
    description = (
        "Enumerate visible top-level desktop windows. "
        "Returns HWND, process name, window title, and screen bounding box. "
        "Purely observational (READ_ONLY)."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "filter_title": {
                "type": "string",
                "description": "Optional title substring to filter results.",
            },
            "filter_process": {
                "type": "string",
                "description": "Optional process name substring (e.g. 'chrome', 'code').",
            },
        },
        "required": [],
    },
    category    = "perception",
)
async def list_windows(filter_title: str = "", filter_process: str = "") -> ToolResult:
    from jarvis.runtime.window_manager import WindowManager
    wm = WindowManager()
    loop = asyncio.get_running_loop()

    def _collect():
        wins = wm.enumerate_windows(include_cloaked=False)
        if filter_title:
            wins = [w for w in wins if filter_title.lower() in w.title.lower()]
        if filter_process:
            wins = [w for w in wins if filter_process.lower() in w.process_name.lower()]

        lines = [f"Discovered {len(wins)} visible desktop window(s):"]
        for w in wins[:20]:
            lines.append(
                f"- [HWND {w.hwnd}] {w.process_name} (PID {w.pid}) | Title: \"{w.title}\" | "
                f"Bounds: {w.bounds.width}x{w.bounds.height} at ({w.bounds.left},{w.bounds.top})"
            )
        return "\n".join(lines), [w.to_dict() for w in wins]

    data, raw_wins = await loop.run_in_executor(None, _collect)
    return ToolResult(status=ToolStatus.SUCCESS, data=data, metadata={"windows": raw_wins, "count": len(raw_wins)})


@tool(
    name        = "get_focused_window",
    description = (
        "Get metadata about the window currently in the foreground. "
        "Returns HWND, owning process, title, dimensions, and responsive state. "
        "Purely observational (READ_ONLY)."
    ),
    parameters  = {"type": "object", "properties": {}, "required": []},
    category    = "perception",
)
async def get_focused_window() -> ToolResult:
    from jarvis.runtime.window_manager import WindowManager
    wm = WindowManager()
    hwnd = wm.get_foreground_hwnd()
    if not hwnd:
        return ToolResult(status=ToolStatus.SUCCESS, data="No window currently in foreground.")

    info = wm.get_window_info(hwnd)
    if not info:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Foreground window HWND {hwnd} could not be inspected.")

    data = (
        f"Foreground Window:\n"
        f"- Process: {info.process_name} (PID {info.pid})\n"
        f"- HWND: {info.hwnd}\n"
        f"- Title: \"{info.title}\"\n"
        f"- Class: {info.class_name}\n"
        f"- Geometry: {info.bounds.width}x{info.bounds.height} at ({info.bounds.left}, {info.bounds.top})\n"
        f"- Monitor: Display #{info.monitor_index}\n"
        f"- Responsive: {info.is_responsive}"
    )
    return ToolResult(status=ToolStatus.SUCCESS, data=data, metadata=info.to_dict())


@tool(
    name        = "get_monitor_info",
    description = (
        "Enumerate physical display monitors, virtual desktop bounds, DPI scaling, and work areas. "
        "Purely observational (READ_ONLY)."
    ),
    parameters  = {"type": "object", "properties": {}, "required": []},
    category    = "perception",
)
async def get_monitor_info() -> ToolResult:
    from jarvis.runtime.display_manager import DisplayManager
    dm = DisplayManager()
    monitors = dm.enumerate_monitors()
    v_bounds = dm.get_virtual_screen_bounds()

    lines = [f"Virtual Screen Geometry: {v_bounds.width}x{v_bounds.height} at ({v_bounds.left}, {v_bounds.top})\nMonitors:"]
    for m in monitors:
        lines.append(
            f"- Monitor #{m.index} [{m.device_name}] (Primary={m.is_primary})\n"
            f"  Resolution: {m.bounds.width}x{m.bounds.height} | Work Area: {m.work_area.width}x{m.work_area.height}\n"
            f"  DPI: {m.dpi_x}x{m.dpi_y} (Scale: {m.scale_factor * 100:.0f}%)"
        )
    return ToolResult(
        status=ToolStatus.SUCCESS,
        data="\n".join(lines),
        metadata={
            "virtual_screen": v_bounds.to_dict() if hasattr(v_bounds, "to_dict") else {"width": v_bounds.width, "height": v_bounds.height},
            "monitors": [m.to_dict() for m in monitors],
            "count": len(monitors),
        },
    )


@tool(
    name        = "inspect_window_controls",
    description = (
        "Extract semantic UI Automation controls (buttons, inputs, tabs, text) for a given window HWND. "
        "Bounded depth, timeout-safe, and purely observational (READ_ONLY)."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "hwnd": {
                "type": "integer",
                "description": "Native window handle (HWND) to inspect. If 0 or omitted, uses foreground window.",
            },
            "max_depth": {
                "type": "integer",
                "description": "Maximum tree depth to inspect (default 3, max 5).",
            },
        },
        "required": [],
    },
    category    = "perception",
)
async def inspect_window_controls(hwnd: int = 0, max_depth: int = 3) -> ToolResult:
    from jarvis.runtime.window_manager import WindowManager
    from jarvis.agent.perception.uia_inspector import UIAInspector

    wm = WindowManager()
    target_hwnd = hwnd if hwnd > 0 else wm.get_foreground_hwnd()
    if not target_hwnd:
        return ToolResult(status=ToolStatus.FAILURE, data="No target window specified and no foreground window found.")

    inspector = UIAInspector()
    loop = asyncio.get_running_loop()
    nodes = await loop.run_in_executor(None, inspector.inspect_hwnd_tree, target_hwnd, min(max_depth, 5))

    if not nodes:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"No UIA controls discovered under HWND {target_hwnd}.")

    lines = [f"Discovered {len(nodes)} control(s) under HWND {target_hwnd}:"]
    for n in nodes[:25]:
        name_str = f" \"{n.name}\"" if n.name else ""
        auto_str = f" (ID: {n.automation_id})" if n.automation_id else ""
        lines.append(f"- [{n.control_type}]{name_str}{auto_str} | Patterns: {', '.join(n.supported_patterns) or 'None'}")

    return ToolResult(status=ToolStatus.SUCCESS, data="\n".join(lines), metadata={"count": len(nodes)})


@tool(
    name        = "find_ui_target",
    description = (
        "Search for a specific semantic UI element (e.g. 'Save button', 'Search edit') across visible windows. "
        "Returns target identity, bounding coordinates, confidence score, and staleness status. "
        "Purely observational (READ_ONLY)."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "target_name": {
                "type": "string",
                "description": "Name, label, or automation ID of the element to find.",
            },
            "app_name_or_title": {
                "type": "string",
                "description": "Optional application or window title substring to restrict search.",
            },
            "control_type": {
                "type": "string",
                "description": "Optional control type (e.g. 'Button', 'Edit', 'MenuItem').",
            },
        },
        "required": ["target_name"],
    },
    category    = "perception",
)
async def find_ui_target(target_name: str, app_name_or_title: str = "", control_type: str = "") -> ToolResult:
    from jarvis.agent.perception.target_resolver import TargetResolver
    resolver = TargetResolver()
    loop = asyncio.get_running_loop()

    res = await loop.run_in_executor(
        None,
        resolver.resolve_target,
        target_name,
        app_name_or_title or None,
        control_type or None,
    )

    if res.is_ambiguous:
        lines = [f"Ambiguous target query: {res.ambiguity_reason}\nCandidates:"]
        for c in res.candidates:
            lines.append(f"- [{c.control_type}] \"{c.name}\" (Confidence: {c.confidence:.2f}) in {c.app_name}")
        return ToolResult(status=ToolStatus.SUCCESS, data="\n".join(lines))

    if not res.best_target:
        return ToolResult(status=ToolStatus.SUCCESS, data=res.ambiguity_reason or f"No target found matching '{target_name}'.")

    target = res.best_target
    staleness = resolver.validate_staleness(target)
    stale_text = "STALE" if staleness.is_stale else "FRESH"

    data = (
        f"Found Target [{target.control_type}] \"{target.name}\":\n"
        f"- Target ID: {target.target_id}\n"
        f"- Application: {target.app_name} (HWND {target.hwnd})\n"
        f"- AutomationId: {target.automation_id or 'N/A'}\n"
        f"- Bounding Box: {target.bounding_box[2]}x{target.bounding_box[3]} at ({target.bounding_box[0]}, {target.bounding_box[1]})\n"
        f"- Supported Patterns: {', '.join(target.supported_patterns) or 'None'}\n"
        f"- Confidence: {target.confidence:.2f}\n"
        f"- Status: {stale_text}"
    )
    return ToolResult(status=ToolStatus.SUCCESS, data=data, metadata=target.to_dict())


@tool(
    name        = "get_screen_context",
    description = (
        "Generate a structured screen context summary for 'What am I looking at?'. "
        "Includes active window, monitor dimensions, primary interactive controls, and total windows. "
        "Purely observational (READ_ONLY)."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "include_image": {
                "type": "boolean",
                "description": "If true, captures a visual snapshot cropped to the active window.",
            },
        },
        "required": [],
    },
    category    = "perception",
)
async def get_screen_context(include_image: bool = False) -> ToolResult:
    from jarvis.agent.perception.screen_context import ScreenContextSynthesizer
    synth = ScreenContextSynthesizer()
    loop = asyncio.get_running_loop()

    ctx, img = await loop.run_in_executor(None, synth.capture_context, include_image)
    images = [img] if img else None

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=ctx.summary_text,
        images=images,
        metadata=ctx.to_dict(),
    )


# ── Active Windows Interaction & Control Tools (Phase 10.2.8) ────────────────

@tool(
    name        = "click_ui_target",
    description = (
        "Click a semantic UI target or window control. "
        "Prefers UIA InvokePattern/TogglePattern. Falls back to physical SendInput if required. "
        "Strictly verifies target freshness and validates before/after evidence."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "target_query": {
                "type": "string",
                "description": "Semantic query describing the element (e.g. 'Save', 'OK', 'Bluetooth toggle').",
            },
            "app_name": {
                "type": "string",
                "description": "Optional application or window title containing the element.",
            },
            "button": {
                "type": "string",
                "description": "Mouse button: 'left', 'right', or 'double'. Default 'left'.",
            },
            "expected_window_appeared": {
                "type": "string",
                "description": "Optional window title expected to appear as evidence of click (e.g. 'Save As').",
            },
        },
        "required": ["target_query"],
    },
    category    = "action",
    requires_confirmation = False,
)
async def click_ui_target(
    target_query: str,
    app_name: Optional[str] = None,
    button: str = "left",
    expected_window_appeared: Optional[str] = None,
) -> ToolResult:
    from jarvis.agent.action.action_dispatcher import (
        ActionDispatcher,
        UIActionDescriptor,
        UIActionType,
    )
    from jarvis.agent.action.verification_engine import VerificationPredicate

    act_type = UIActionType.UIA_INVOKE
    if button.lower() == "double":
        act_type = UIActionType.DOUBLE_CLICK_TARGET
    elif button.lower() == "right":
        act_type = UIActionType.RIGHT_CLICK_TARGET

    pred = VerificationPredicate.TRANSITION_WINDOW_APPEARED if expected_window_appeared else None

    descriptor = UIActionDescriptor(
        action_type=act_type,
        target_query=target_query,
        app_name_or_title=app_name,
        verification_predicate=pred,
        expected_window_title=expected_window_appeared,
    )

    dispatcher = ActionDispatcher()
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, dispatcher.execute_action, descriptor)

    status = ToolStatus.SUCCESS if res.success else ToolStatus.FAILURE
    return ToolResult(
        status=status,
        data=f"Click target '{target_query}': {res.evidence if res.success else res.error}",
        error=res.error,
        metadata={"action_id": res.action_id, "is_no_op": res.is_no_op},
    )


@tool(
    name        = "set_ui_target_value",
    description = (
        "Sets text value of a UI input element using semantic UIA ValuePattern. "
        "Non-invasive and background-capable. Does not generate physical key events."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "target_query": {
                "type": "string",
                "description": "Semantic query describing the text box/input field.",
            },
            "text": {
                "type": "string",
                "description": "Text to set in the input control.",
            },
            "app_name": {
                "type": "string",
                "description": "Optional application or window title containing the element.",
            },
        },
        "required": ["target_query", "text"],
    },
    category    = "action",
    requires_confirmation = False,
)
async def set_ui_target_value(
    target_query: str,
    text: str,
    app_name: Optional[str] = None,
) -> ToolResult:
    from jarvis.agent.action.action_dispatcher import (
        ActionDispatcher,
        UIActionDescriptor,
        UIActionType,
    )
    from jarvis.agent.action.verification_engine import VerificationPredicate

    descriptor = UIActionDescriptor(
        action_type=UIActionType.UIA_SET_VALUE,
        target_query=target_query,
        app_name_or_title=app_name,
        parameters={"text": text},
        verification_predicate=VerificationPredicate.TRANSITION_VALUE_CHANGED,
        expected_value=text,
    )

    dispatcher = ActionDispatcher()
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, dispatcher.execute_action, descriptor)

    status = ToolStatus.SUCCESS if res.success else ToolStatus.FAILURE
    return ToolResult(
        status=status,
        data=f"Set value on '{target_query}': {res.evidence if res.success else res.error}",
        error=res.error,
        metadata={"action_id": res.action_id, "is_no_op": res.is_no_op},
    )


@tool(
    name        = "type_text",
    description = (
        "Types Unicode text into the active focused window using synthetic keystrokes (SendInput). "
        "Strictly verifies foreground focus before typing. Tracks input ownership."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Text to type sequentially into the focused window.",
            },
            "target_app": {
                "type": "string",
                "description": "Optional application title to verify foreground before typing.",
            },
        },
        "required": ["text"],
    },
    category    = "action",
    requires_confirmation = False,
)
async def type_text(
    text: str,
    target_app: Optional[str] = None,
) -> ToolResult:
    from jarvis.agent.action.action_dispatcher import (
        ActionDispatcher,
        UIActionDescriptor,
        UIActionType,
    )

    descriptor = UIActionDescriptor(
        action_type=UIActionType.TYPE_TEXT,
        app_name_or_title=target_app,
        parameters={"text": text},
    )

    dispatcher = ActionDispatcher()
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, dispatcher.execute_action, descriptor)

    status = ToolStatus.SUCCESS if res.success else ToolStatus.FAILURE
    return ToolResult(
        status=status,
        data=f"Type text ({len(text)} chars): {res.evidence if res.success else res.error}",
        error=res.error,
        metadata={"action_id": res.action_id},
    )


@tool(
    name        = "send_hotkey",
    description = (
        "Sends a keyboard shortcut (e.g. ['ctrl', 's'], ['alt', 'f4']). "
        "Strictly enforces symmetrical modifier down/up and input ledger tracking."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "keys": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of key names to press in sequence (e.g. ['ctrl', 'c']).",
            },
            "target_app": {
                "type": "string",
                "description": "Optional application title to verify foreground before dispatch.",
            },
        },
        "required": ["keys"],
    },
    category    = "action",
    requires_confirmation = False,
)
async def send_hotkey(
    keys: list[str],
    target_app: Optional[str] = None,
) -> ToolResult:
    from jarvis.agent.action.action_dispatcher import (
        ActionDispatcher,
        UIActionDescriptor,
        UIActionType,
    )

    descriptor = UIActionDescriptor(
        action_type=UIActionType.SEND_HOTKEY,
        app_name_or_title=target_app,
        parameters={"keys": keys},
    )

    dispatcher = ActionDispatcher()
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(None, dispatcher.execute_action, descriptor)

    status = ToolStatus.SUCCESS if res.success else ToolStatus.FAILURE
    return ToolResult(
        status=status,
        data=f"Send hotkey {'+'.join(keys)}: {res.evidence if res.success else res.error}",
        error=res.error,
        metadata={"action_id": res.action_id},
    )


@tool(
    name        = "mouse_move",
    description = (
        "Moves physical mouse cursor to screen coordinates (x, y). "
        "Coordinates are normalized over multi-monitor virtual desktop space."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "description": "X coordinate in physical pixels."},
            "y": {"type": "integer", "description": "Y coordinate in physical pixels."},
        },
        "required": ["x", "y"],
    },
    category    = "action",
    requires_confirmation = False,
)
async def mouse_move(x: int, y: int) -> ToolResult:
    from jarvis.agent.action.input_controller import WindowsInputController
    ctrl = WindowsInputController()
    loop = asyncio.get_running_loop()
    ok = await loop.run_in_executor(None, ctrl.move_mouse, x, y)

    status = ToolStatus.SUCCESS if ok else ToolStatus.FAILURE
    return ToolResult(
        status=status,
        data=f"Mouse move to ({x}, {y}): {'Success' if ok else 'Failed'}",
        error=None if ok else "SendInput move failed.",
    )


# ── Phase 10.2.9: Native Hardware & Peripheral Sensing Tools ─────────────────

@tool(
    name        = "get_connected_devices",
    description = (
        "Enumerate connected hardware devices (USB, HID, PCI, serial) using native Windows SetupAPI. "
        "Returns structured information on connected peripherals without raw shell execution."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "bus_type": {
                "type": "string",
                "description": "Bus type to filter by (e.g., 'USB', 'HID', 'PCI'). Pass null for all buses.",
                "default": "USB",
            },
            "class_filter": {
                "type": "string",
                "description": "Optional Windows device class to filter by (e.g. 'HIDClass', 'Ports', 'Camera').",
            },
        },
    },
    category    = "system",
    requires_confirmation = False,
)
async def get_connected_devices(
    bus_type: Optional[str] = "USB",
    class_filter: Optional[str] = None,
) -> ToolResult:
    from jarvis.runtime.device_manager import get_device_manager
    dm = get_device_manager()
    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, dm.get_connected_devices, bus_type, class_filter)

    error = data.get("error")
    status = ToolStatus.FAILURE if error else ToolStatus.SUCCESS
    return ToolResult(
        status=status,
        data=data,
        error=error,
    )


@tool(
    name        = "inspect_audio_endpoints",
    description = (
        "Enumerate audio endpoints (speakers, headphones, microphones) via native Windows SetupAPI. "
        "Returns structured audio endpoint device topology."
    ),
    parameters  = {
        "type": "object",
        "properties": {},
    },
    category    = "system",
    requires_confirmation = False,
)
async def inspect_audio_endpoints() -> ToolResult:
    from jarvis.runtime.device_manager import get_device_manager
    dm = get_device_manager()
    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, dm.inspect_audio_endpoints)

    error = data.get("error")
    status = ToolStatus.FAILURE if error else ToolStatus.SUCCESS
    return ToolResult(
        status=status,
        data=data,
        error=error,
    )


@tool(
    name        = "get_system_power_status",
    description = (
        "Read real-time battery charge, AC line status, and power saver state via native Windows kernel32 API. "
        "Returns structured power status without spawning shell processes."
    ),
    parameters  = {
        "type": "object",
        "properties": {},
    },
    category    = "system",
    requires_confirmation = False,
)
async def get_system_power_status() -> ToolResult:
    from jarvis.runtime.device_manager import get_device_manager
    dm = get_device_manager()
    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, dm.get_system_power_status)

    error = data.get("error")
    status = ToolStatus.FAILURE if error else ToolStatus.SUCCESS
    return ToolResult(
        status=status,
        data=data,
        error=error,
    )


# ── close_window ─────────────────────────────────────────────────────────────

@tool(
    name        = "close_window",
    description = (
        "Safely post a WM_CLOSE message to a targeted window handle (HWND). "
        "Verifies window existence and optional process name/PID ownership before closing. "
        "Never terminates processes or touches unverified pre-existing windows."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "hwnd": {
                "type": "integer",
                "description": "Handle to the window to close gracefully.",
            },
            "expected_process_name": {
                "type": "string",
                "description": "Optional process executable name (e.g. 'SystemSettings.exe') to verify ownership.",
            },
            "expected_pid": {
                "type": "integer",
                "description": "Optional PID to verify ownership.",
            },
        },
        "required": ["hwnd"],
    },
    category    = "system",
    requires_confirmation = False,
)
async def close_window(
    hwnd: int,
    expected_process_name: Optional[str] = None,
    expected_pid: Optional[int] = None,
) -> ToolResult:
    from jarvis.runtime.window_manager import get_window_manager
    wm = get_window_manager()
    loop = asyncio.get_running_loop()
    closed = await loop.run_in_executor(
        None,
        wm.safe_close_window,
        hwnd,
        expected_process_name,
        expected_pid,
    )
    if closed:
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Window {hwnd} closed gracefully.")
    else:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data=f"Failed to safely close window {hwnd} (verification failed, window hung, or not found).",
            error="Window close verification failed",
        )
