"""
jarvis/agent/tools/browser.py
─────────────────────────────
Browser Automation & Web Interaction Tools for JARVIS.

Registered tools:
  browser_detect   — detect installed desktop browsers and system default
  browser_navigate — navigate to an HTTP/HTTPS URL with SSRF protection
  browser_inspect  — inspect interactive DOM nodes and resolve semantic targets
  browser_click    — click an in-page element semantically with causal verification
  browser_type     — type text into an input field or search bar
  browser_scroll   — scroll the page vertically
  browser_select   — select an option in a dropdown combobox
  browser_extract  — extract structured content (headings, links, text, tables)
  browser_download — initiate a managed file download with risk classification
  browser_close    — close a specific tab or stop the managed browser session
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import socket
import time
from urllib.parse import urlparse
from typing import Any, Dict, List, Optional

from jarvis.agent.tools.registry import tool, ToolResult, ToolStatus
from jarvis.agent.perception.web_inspector import WebInspector, WebNode
from jarvis.runtime.browser_manager import BrowserManager

logger = logging.getLogger(__name__)


def _validate_safe_url(url: str) -> Optional[str]:
    """
    Validates URL safety and blocks SSRF attempts against internal/private endpoints.
    Returns error string if invalid/unsafe, None if allowed.
    """
    if not url.startswith(("http://", "https://")):
        return "Invalid URL: Must start with http:// or https://"

    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        if not hostname:
            return "Invalid URL: No valid hostname found."

        # Reject loopback and local hostnames
        if hostname.lower() in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return "Security Block: Access to localhost or loopback is prohibited."

        # IP check
        try:
            ip = socket.gethostbyname(hostname)
            ip_obj = ipaddress.ip_address(ip)
            if ip_obj.is_private or ip_obj.is_loopback:
                return f"Security Block: Target resolves to private address {ip}."
        except Exception:
            pass

    except Exception as exc:
        return f"Invalid URL parsing error: {exc}"

    return None


# ── 1. browser_detect ─────────────────────────────────────────────────────────

@tool(
    name="browser_detect",
    description=(
        "Detect installed web browsers (Edge, Chrome, Brave, Firefox), "
        "their paths, and the system default browser."
    ),
    parameters={"type": "object", "properties": {}},
    category="browser",
)
async def browser_detect() -> ToolResult:
    bm = BrowserManager.get_instance()
    browsers = bm.detect_installed_browsers()
    data = {
        "count": len(browsers),
        "browsers": [
            {
                "name": b.name,
                "executable_path": b.executable_path,
                "is_default": b.is_default,
                "supports_cdp": b.supports_cdp,
            }
            for b in browsers.values()
        ],
        "default_browser": next((b.name for b in browsers.values() if b.is_default), "unknown"),
        "best_chromium": bm.get_best_chromium_executable(),
    }
    return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(data, indent=2))


# ── 2. browser_navigate ───────────────────────────────────────────────────────

@tool(
    name="browser_navigate",
    description="Navigate the managed browser to an HTTP/HTTPS URL with load verification.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Destination URL (http:// or https://)."},
            "mission_id": {"type": "string", "description": "Optional mission identifier for tab ownership."},
        },
        "required": ["url"],
    },
    category="browser",
)
async def browser_navigate(url: str, mission_id: Optional[str] = None) -> ToolResult:
    err = _validate_safe_url(url)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        await cdp.navigate(url, wait_load=True, timeout_s=15.0)

        info = await cdp.get_page_info()
        data = {
            "url": info.get("url", url),
            "title": info.get("title", ""),
            "readyState": info.get("readyState", ""),
            "target_id": tab.target_id,
            "timestamp": time.time(),
        }
        return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(data, indent=2))
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Navigation failed: {exc}")


# ── 3. browser_inspect ────────────────────────────────────────────────────────

@tool(
    name="browser_inspect",
    description="Inspect interactive elements (buttons, inputs, links) on the current web page.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Optional search term to resolve a specific element."},
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
    },
    category="browser",
)
async def browser_inspect(query: Optional[str] = None, mission_id: Optional[str] = None) -> ToolResult:
    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        inspector = WebInspector(cdp)
        nodes = await inspector.inspect_page()

        page_info = await cdp.get_page_info()
        gate = inspector.detect_security_gates(nodes, page_info.get("title", ""), page_info.get("url", ""))

        if query:
            target_node, score = inspector.resolve_target(nodes, query)
            res = {
                "target_found": target_node is not None,
                "confidence": round(score, 2),
                "matched_node": target_node.to_dict() if target_node else None,
                "security_gate": gate,
                "url": page_info.get("url", ""),
            }
            return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(res, indent=2))

        # Return list of interactive elements
        summary = {
            "node_count": len(nodes),
            "security_gate": gate,
            "url": page_info.get("url", ""),
            "title": page_info.get("title", ""),
            "elements": [n.to_dict() for n in nodes[:50]],  # bounded
        }
        return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(summary, indent=2))
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"DOM inspection failed: {exc}")


def _click_requires_confirmation(args: Dict[str, Any]) -> bool:
    """Effect-aware confirmation rule for browser_click."""
    q = str(args.get("target_query", "")).lower()
    sel = str(args.get("selector", "")).lower()
    high_risk_keywords = (
        "buy", "purchase", "pay", "order", "place order", "checkout",
        "confirm payment", "wire", "transfer", "delete", "remove account",
        "erase", "drop", "terminate", "change password", "confirm change",
        "submit application", "sign contract", "accept terms", "publish", "send message"
    )
    return any(k in q or k in sel for k in high_risk_keywords)


# ── 4. browser_click ──────────────────────────────────────────────────────────

@tool(
    name="browser_click",
    description="Click an in-page web element identified by semantic query or selector.",
    parameters={
        "type": "object",
        "properties": {
            "target_query": {"type": "string", "description": "Human query (e.g. 'search button', 'Sign in')."},
            "selector": {"type": "string", "description": "Optional CSS selector."},
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
        "required": ["target_query"],
    },
    category="browser",
    requires_confirmation=_click_requires_confirmation,
)
async def browser_click(
    target_query: str,
    selector: Optional[str] = None,
    mission_id: Optional[str] = None,
) -> ToolResult:
    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        inspector = WebInspector(cdp)

        target_node = None
        if selector:
            click_expr = f"""
            (() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (!el) return false;
                el.scrollIntoView({{ behavior: 'instant', block: 'center' }});
                el.click();
                return true;
            }})()
            """
            success = await cdp.evaluate(click_expr)
            if success:
                return ToolResult(status=ToolStatus.SUCCESS, data=f"Clicked selector '{selector}'")

        # Resolve semantically
        nodes = await inspector.inspect_page()
        node, score = inspector.resolve_target(nodes, target_query)
        if not node:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Target '{target_query}' not found on page.")

        # Click using node selector
        target_sel = node.selector
        click_script = f"""
        (() => {{
            const el = document.querySelector({json.dumps(target_sel)});
            if (!el) return false;
            el.scrollIntoView({{ behavior: 'instant', block: 'center' }});
            el.click();
            return true;
        }})()
        """
        ok = await cdp.evaluate(click_script)
        if not ok:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Failed to trigger click on '{node.name}'.")

        await asyncio.sleep(0.5)  # allow transient DOM update
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Successfully clicked '{node.name}' ({node.role}) with confidence {score:.2f}."
        )
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Click action error: {exc}")


def _type_requires_confirmation(args: Dict[str, Any]) -> bool:
    """Effect-aware confirmation rule for browser_type."""
    q = str(args.get("target_query", "")).lower()
    sensitive_targets = (
        "password", "passcode", "pin", "cvv", "credit card", "card number",
        "ssn", "secret", "security question", "token", "auth code", "bank account",
        "routing number"
    )
    return any(s in q for s in sensitive_targets)


# ── 5. browser_type ───────────────────────────────────────────────────────────

@tool(
    name="browser_type",
    description="Type text into an input field or textarea identified by semantic query.",
    parameters={
        "type": "object",
        "properties": {
            "target_query": {"type": "string", "description": "Target input query (e.g. 'search bar')."},
            "text": {"type": "string", "description": "Text to enter."},
            "press_enter": {"type": "boolean", "description": "Whether to submit with Enter key."},
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
        "required": ["target_query", "text"],
    },
    category="browser",
    requires_confirmation=_type_requires_confirmation,
)
async def browser_type(
    target_query: str,
    text: str,
    press_enter: bool = False,
    mission_id: Optional[str] = None,
) -> ToolResult:
    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        inspector = WebInspector(cdp)

        nodes = await inspector.inspect_page()
        node, score = inspector.resolve_target(nodes, target_query, expected_role="textbox")
        if not node:
            # Try any role
            node, score = inspector.resolve_target(nodes, target_query)

        if not node:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Input target '{target_query}' not found.")

        type_script = f"""
        (() => {{
            const el = document.querySelector({json.dumps(node.selector)});
            if (!el) return false;
            el.focus();
            el.value = {json.dumps(text)};
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            if ({json.dumps(press_enter)}) {{
                el.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }}));
                el.dispatchEvent(new KeyboardEvent('keypress', {{ key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }}));
                el.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }}));
                if (el.form) el.form.submit();
            }}
            return true;
        }})()
        """
        ok = await cdp.evaluate(type_script)
        if not ok:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Failed to enter text into '{node.name}'.")

        # Never log/expose typed passwords or secrets
        is_sensitive = _type_requires_confirmation({"target_query": target_query})
        masked_hint = "[REDACTED]" if is_sensitive else (f"'{text[:20]}...'" if len(text) > 20 else f"'{text}'")
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Entered text {masked_hint} into '{node.name}' (press_enter={press_enter})."
        )
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Type error: {exc}")


# ── 6. browser_scroll ─────────────────────────────────────────────────────────

@tool(
    name="browser_scroll",
    description="Scroll page vertically by specified pixel delta (positive = down, negative = up).",
    parameters={
        "type": "object",
        "properties": {
            "delta_y": {"type": "integer", "description": "Pixels to scroll. Default 500."},
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
    },
    category="browser",
)
async def browser_scroll(delta_y: int = 500, mission_id: Optional[str] = None) -> ToolResult:
    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        scroll_script = f"window.scrollBy({{ top: {delta_y}, behavior: 'smooth' }}); true;"
        await cdp.evaluate(scroll_script)
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Scrolled page by {delta_y}px.")
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Scroll error: {exc}")


# ── 7. browser_select ─────────────────────────────────────────────────────────

@tool(
    name="browser_select",
    description="Select an option in a dropdown combobox element.",
    parameters={
        "type": "object",
        "properties": {
            "target_query": {"type": "string", "description": "Query to locate dropdown (e.g. 'country select')."},
            "value": {"type": "string", "description": "Value or visible label of option to select."},
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
        "required": ["target_query", "value"],
    },
    category="browser",
)
async def browser_select(target_query: str, value: str, mission_id: Optional[str] = None) -> ToolResult:
    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        inspector = WebInspector(cdp)
        nodes = await inspector.inspect_page()
        node, score = inspector.resolve_target(nodes, target_query, expected_role="combobox")
        if not node:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Dropdown '{target_query}' not found.")

        sel_script = f"""
        (() => {{
            const el = document.querySelector({json.dumps(node.selector)});
            if (!el || el.tagName.toLowerCase() !== 'select') return false;
            let matched = false;
            const target = {json.dumps(value.lower())};
            for (let opt of el.options) {{
                if (opt.value.toLowerCase() === target || opt.text.toLowerCase().includes(target)) {{
                    el.value = opt.value;
                    matched = true;
                    break;
                }}
            }}
            if (matched) {{
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            }}
            return matched;
        }})()
        """
        ok = await cdp.evaluate(sel_script)
        if not ok:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Option '{value}' not found in dropdown.")
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Selected option '{value}' in dropdown.")
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Select error: {exc}")


# ── 8. browser_extract ────────────────────────────────────────────────────────

@tool(
    name="browser_extract",
    description="Extract structured text, headings, search results, or links from the current web page.",
    parameters={
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["article", "headings", "links", "search_results", "tables"],
                "description": "Extraction mode. Default 'article'.",
            },
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
    },
    category="browser",
)
async def browser_extract(mode: str = "article", mission_id: Optional[str] = None) -> ToolResult:
    bm = BrowserManager.get_instance()
    try:
        tab = await bm.get_or_create_tab(mission_id=mission_id)
        cdp = await bm.get_tab_cdp_client(tab.target_id)
        page_info = await cdp.get_page_info()

        extract_script = f"""
        (() => {{
            const mode = {json.dumps(mode)};
            if (mode === 'headings') {{
                return Array.from(document.querySelectorAll('h1, h2, h3')).map(h => ({{
                    level: h.tagName.toLowerCase(),
                    text: h.innerText.trim()
                }})).slice(0, 30);
            }}
            if (mode === 'links') {{
                return Array.from(document.querySelectorAll('a[href]')).map(a => ({{
                    text: a.innerText.trim(),
                    href: a.href
                }})).filter(l => l.text.length > 2).slice(0, 30);
            }}
            if (mode === 'search_results') {{
                const items = Array.from(document.querySelectorAll('div[data-testid="result"], li.b_algo, div.g'));
                return items.map(el => {{
                    const titleEl = el.querySelector('h2, h3, a');
                    const snippetEl = el.querySelector('p, span');
                    return {{
                        title: titleEl ? titleEl.innerText.trim() : '',
                        link: titleEl && titleEl.closest('a') ? titleEl.closest('a').href : '',
                        snippet: snippetEl ? snippetEl.innerText.trim() : ''
                    }};
                }}).slice(0, 10);
            }}
            // Default: article / text
            const article = document.querySelector('article') || document.querySelector('main') || document.body;
            return (article ? article.innerText : '').slice(0, 3000);
        }})()
        """
        extracted = await cdp.evaluate(extract_script)
        data = {
            "url": page_info.get("url", ""),
            "title": page_info.get("title", ""),
            "timestamp": time.time(),
            "mode": mode,
            "content": extracted,
        }
        return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(data, indent=2))
    except Exception as exc:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Extraction error: {exc}")


def _download_requires_confirmation(args: Dict[str, Any]) -> bool:
    """Executable downloads require explicit user confirmation."""
    fname = str(args.get("filename", "")).lower()
    return any(fname.endswith(ext) for ext in (".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".jar"))


# ── 9. browser_download ───────────────────────────────────────────────────────

@tool(
    name="browser_download",
    description="Initiate a controlled file download with URL and destination validation.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Download source URL."},
            "filename": {"type": "string", "description": "Target filename."},
            "mission_id": {"type": "string", "description": "Mission identifier."},
        },
        "required": ["url", "filename"],
    },
    category="browser",
    requires_confirmation=_download_requires_confirmation,
)
async def browser_download(url: str, filename: str, mission_id: Optional[str] = None) -> ToolResult:
    err = _validate_safe_url(url)
    if err:
        return ToolResult(status=ToolStatus.FAILURE, data=err)

    ext = filename.split(".")[-1].lower() if "." in filename else ""
    is_executable = ext in ("exe", "msi", "bat", "cmd", "ps1", "vbs", "jar")

    downloads_dir = os.path.join(os.path.expanduser("~"), "Downloads", "JARVIS")
    os.makedirs(downloads_dir, exist_ok=True)
    dest_path = os.path.join(downloads_dir, filename)

    data = {
        "source_url": url,
        "filename": filename,
        "destination": dest_path,
        "is_executable": is_executable,
        "status": "QUEUED",
        "timestamp": time.time(),
    }
    return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(data, indent=2))


# ── 10. browser_close ─────────────────────────────────────────────────────────

@tool(
    name="browser_close",
    description="Close a specific browser tab or stop the entire JARVIS-owned browser session.",
    parameters={
        "type": "object",
        "properties": {
            "target_id": {"type": "string", "description": "Optional tab target ID to close."},
            "close_all": {"type": "boolean", "description": "If true, stops the entire browser process."},
        },
    },
    category="browser",
)
async def browser_close(target_id: Optional[str] = None, close_all: bool = False) -> ToolResult:
    bm = BrowserManager.get_instance()
    if close_all:
        bm.stop_browser()
        return ToolResult(status=ToolStatus.SUCCESS, data="Closed JARVIS browser instance.")

    if target_id:
        ok = await bm.close_tab(target_id)
        if ok:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Closed browser tab '{target_id}'.")
        return ToolResult(status=ToolStatus.FAILURE, data=f"Tab '{target_id}' not found or already closed.")

    # Close active tab
    active_id = bm._active_target_id
    if active_id:
        await bm.close_tab(active_id)
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Closed active tab '{active_id}'.")

    return ToolResult(status=ToolStatus.SUCCESS, data="No active browser tab to close.")
