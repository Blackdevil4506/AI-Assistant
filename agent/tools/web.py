"""
jarvis/agent/tools/web.py
──────────────────────────
Web-access and shell tools for the JARVIS agent.

Tools registered here:
  web_search      — search the web via DuckDuckGo (no API key required)
  fetch_page      — fetch and summarise the text content of a URL
  run_command     — execute a shell command (security-gated, confirmation required)
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import TYPE_CHECKING

from jarvis.agent.tools.registry import tool, ToolResult, ToolStatus

if TYPE_CHECKING:
    pass


# ── web_search ────────────────────────────────────────────────────────────────

@tool(
    name        = "web_search",
    description = (
        "Search the web using DuckDuckGo and return a summary of the top results. "
        "Use when the user asks about current events, facts, documentation, or anything "
        "that requires up-to-date information beyond your training knowledge."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query — be specific for better results.",
            },
            "max_results": {
                "type": "integer",
                "description": "Number of results to return. Default 5.",
            },
        },
        "required": ["query"],
    },
    category = "web",
)
async def web_search(query: str, max_results: int = 5) -> ToolResult:
    try:
        from duckduckgo_search import DDGS  # type: ignore
    except ImportError:
        return (
            "duckduckgo_search is not installed. "
            "Run: pip install duckduckgo-search"
        )

    loop = asyncio.get_running_loop()

    def _search():
        try:
            with DDGS() as ddgs:
                results = list(ddgs.text(query, max_results=max_results))
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Search failed: {exc}")

        if not results:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"No results found for: {query}")

        lines = [f"Search results for: {query}\n"]
        for i, r in enumerate(results, 1):
            title = r.get("title", "No title")
            body  = r.get("body",  "")[:300]
            url   = r.get("href",  "")
            lines.append(f"{i}. {title}\n   {body}\n   {url}")

        return ToolResult(status=ToolStatus.SUCCESS, data="\n\n".join(lines))

    return await loop.run_in_executor(None, _search)


# ── fetch_page ────────────────────────────────────────────────────────────────

@tool(
    name        = "fetch_page",
    description = (
        "Fetch the text content of a web page and return a cleaned summary. "
        "Use when the user wants to read a specific article, documentation page, or URL."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "URL to fetch (must start with http:// or https://).",
            },
            "max_chars": {
                "type": "integer",
                "description": "Maximum characters to return. Default 3000.",
            },
        },
        "required": ["url"],
    },
    category = "web",
)
async def fetch_page(url: str, max_chars: int = 3_000) -> ToolResult:
    if not url.startswith(("http://", "https://")):
        return ToolResult(status=ToolStatus.FAILURE, data="Invalid URL — must start with http:// or https://")

    from urllib.parse import urlparse
    import socket
    import ipaddress
    
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return ToolResult(status=ToolStatus.FAILURE, data="Invalid URL — no hostname")
        
    if hostname.lower() in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return ToolResult(status=ToolStatus.FAILURE, data="Security Block: Cannot fetch local resources.")
        
    try:
        ip = socket.gethostbyname(hostname)
        if ipaddress.ip_address(ip).is_private or ipaddress.ip_address(ip).is_loopback:
            return ToolResult(status=ToolStatus.FAILURE, data="Security Block: Cannot fetch private IP addresses.")
    except Exception:
        pass

    try:
        import httpx  # type: ignore
    except ImportError:
        return ToolResult(status=ToolStatus.SUCCESS, data="httpx not installed. Run: pip install httpx")

    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "JARVIS/1.0"})
            resp.raise_for_status()
            html = resp.text
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Could not fetch {url}: {exc}")

    # Strip HTML tags (simple approach — no BS4 dependency for this tool)
    import re
    text = re.sub(r"<style[^>]*>.*?</style>", " ", html, flags=re.DOTALL)
    text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()

    if len(text) > max_chars:
        text = text[:max_chars] + f"\n\n[...truncated at {max_chars} chars]"

    return ToolResult(status=ToolStatus.SUCCESS, data=f"[{url}]\n\n{text}")


# ── run_command ───────────────────────────────────────────────────────────────

# Patterns that are always blocked regardless of user confirmation
_BLOCKED_PATTERNS: list[str] = []  # Populated from AgentConfig by AgentCore


def configure_blocked_patterns(patterns: list[str]) -> None:
    """Called by AgentCore to push config-level blocked patterns into this module."""
    global _BLOCKED_PATTERNS
    _BLOCKED_PATTERNS = [p.lower() for p in patterns]


@tool(
    name        = "run_command",
    description = (
        "Execute a shell command on the Windows workstation and return stdout/stderr. "
        "Use for running scripts, pip installs, git commands, directory navigation, etc. "
        "Always requires user confirmation before execution."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Shell command to execute.",
            },
            "working_dir": {
                "type": "string",
                "description": "Working directory for the command (~/... supported). Default: user home.",
            },
            "timeout_s": {
                "type": "integer",
                "description": "Timeout in seconds. Default 30.",
            },
        },
        "required": ["command"],
    },
    requires_confirmation = True,
    category = "system",
)
async def run_command(
    command:     str,
    working_dir: str | None = None,
    timeout_s:   int = 30,
) -> ToolResult:
    # Security: check against blocked patterns
    cmd_lower = command.lower()
    for pattern in _BLOCKED_PATTERNS:
        if pattern in cmd_lower:
            return (
                f"Command blocked — contains prohibited pattern '{pattern}'. "
                f"If you need this, run it manually in a terminal, sir."
            )

    from pathlib import Path
    cwd = Path(working_dir).expanduser() if working_dir else Path.home()

    loop = asyncio.get_running_loop()

    def _run():
        try:
            shell = sys.platform == "win32"
            result = subprocess.run(
                command,
                shell            = shell,
                capture_output   = True,
                text             = True,
                timeout          = timeout_s,
                cwd              = str(cwd),
                encoding         = "utf-8",
                errors           = "replace",
            )
            stdout = result.stdout.strip()
            stderr = result.stderr.strip()
            rc     = result.returncode

            output = ""
            if stdout:
                output += stdout
            if stderr:
                output += ("\n[stderr]\n" + stderr) if output else ("[stderr]\n" + stderr)

            # Cap output to avoid flooding the context window
            if len(output) > 4_000:
                output = output[:4_000] + "\n[...output truncated]"

            if not output:
                output = "(no output)"

            status = "✓" if rc == 0 else f"✗ exit code {rc}"
            return ToolResult(status=ToolStatus.SUCCESS, data=f"[{status}]  {command}\n{output}")

        except subprocess.TimeoutExpired:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Command timed out after {timeout_s}s: {command}")
        except FileNotFoundError:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Command not found: {command.split()[0]}")
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Command failed: {exc}")

    return await loop.run_in_executor(None, _run)
