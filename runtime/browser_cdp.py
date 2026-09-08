"""
jarvis/runtime/browser_cdp.py
─────────────────────────────
Lightweight, asynchronous Chrome DevTools Protocol (CDP) transport.

Provides:
- Ephemeral localhost WebSocket connection strictly bound to 127.0.0.1
- Target, Page, Runtime, DOM, and Input domain interactions
- Tab creation, attachment, navigation, inspection, and input simulation
- Lifecycle event waiting (loadEventFired, domContentEventFired)
- Zero external dependencies beyond standard library and 'websockets'
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass
class CDPResponse:
    id: int
    result: Dict[str, Any] = field(default_factory=dict)
    error: Optional[Dict[str, Any]] = None

    @property
    def is_success(self) -> bool:
        return self.error is None


class CDPClient:
    """
    Asynchronous client for interacting with a Chromium browser instance via CDP.
    Strictly restricted to 127.0.0.1 / localhost endpoints.
    """

    def __init__(self, ws_url: str, timeout_s: float = 15.0) -> None:
        self.ws_url = ws_url
        self.timeout_s = timeout_s
        self._ws: Any = None
        self._msg_id: int = 0
        self._pending: Dict[int, asyncio.Future[CDPResponse]] = {}
        self._event_listeners: Dict[str, List[Callable[[Dict[str, Any]], None]]] = {}
        self._listen_task: Optional[asyncio.Task] = None
        self._is_closed: bool = False

        # Validate endpoint binding
        if not (self.ws_url.startswith("ws://127.0.0.1:") or self.ws_url.startswith("ws://localhost:")):
            raise ValueError(
                f"Security Violation: CDP client cannot bind to non-localhost endpoint '{self.ws_url}'."
            )

    async def connect(self) -> None:
        """Establishes WebSocket connection and starts background listener."""
        import websockets

        try:
            self._ws = await websockets.connect(
                self.ws_url,
                open_timeout=self.timeout_s,
                close_timeout=5.0,
                max_size=20 * 1024 * 1024,  # 20MB max payload
            )
            self._is_closed = False
            self._listen_task = asyncio.create_task(self._listen_loop())
            logger.info(f"[CDPClient] Connected to {self.ws_url}")
        except Exception as exc:
            logger.error(f"[CDPClient] Failed to connect to {self.ws_url}: {exc}")
            raise

    async def close(self) -> None:
        """Closes connection and cleans up pending futures."""
        self._is_closed = True
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass

        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

        # Fail any awaiting futures
        for mid, fut in list(self._pending.items()):
            if not fut.done():
                fut.set_exception(ConnectionResetError("CDP connection closed"))
        self._pending.clear()

    async def send_command(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Sends a CDP command and awaits its structured response.
        """
        if self._is_closed or not self._ws:
            raise ConnectionError("CDPClient is not connected.")

        self._msg_id += 1
        msg_id = self._msg_id
        payload = {
            "id": msg_id,
            "method": method,
            "params": params or {},
        }

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[CDPResponse] = loop.create_future()
        self._pending[msg_id] = fut

        t_out = timeout_s or self.timeout_s
        try:
            await self._ws.send(json.dumps(payload))
            resp = await asyncio.wait_for(fut, timeout=t_out)
            if not resp.is_success:
                err_msg = resp.error.get("message", "Unknown CDP error") if resp.error else "Unknown error"
                raise RuntimeError(f"CDP command '{method}' failed: {err_msg}")
            return resp.result
        except asyncio.TimeoutError:
            self._pending.pop(msg_id, None)
            raise TimeoutError(f"CDP command '{method}' timed out after {t_out}s.")
        except Exception:
            self._pending.pop(msg_id, None)
            raise

    def add_event_listener(self, event_name: str, callback: Callable[[Dict[str, Any]], None]) -> None:
        """Registers a callback for CDP events (e.g. Page.loadEventFired)."""
        if event_name not in self._event_listeners:
            self._event_listeners[event_name] = []
        self._event_listeners[event_name].append(callback)

    def remove_event_listener(self, event_name: str, callback: Callable[[Dict[str, Any]], None]) -> None:
        if event_name in self._event_listeners and callback in self._event_listeners[event_name]:
            self._event_listeners[event_name].remove(callback)

    async def _listen_loop(self) -> None:
        """Background reader for incoming WebSocket messages."""
        try:
            while not self._is_closed and self._ws:
                msg = await self._ws.recv()
                data = json.loads(msg)

                # Response to a command
                if "id" in data:
                    mid = data["id"]
                    fut = self._pending.pop(mid, None)
                    if fut and not fut.done():
                        fut.set_result(
                            CDPResponse(
                                id=mid,
                                result=data.get("result", {}),
                                error=data.get("error"),
                            )
                        )

                # Event message
                elif "method" in data:
                    event_name = data["method"]
                    params = data.get("params", {})
                    listeners = list(self._event_listeners.get(event_name, []))
                    for cb in listeners:
                        try:
                            cb(params)
                        except Exception as exc:
                            logger.error(f"[CDPClient] Event listener error for '{event_name}': {exc}")

        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._is_closed:
                logger.warning(f"[CDPClient] Listener loop terminated: {exc}")
                await self.close()

    # ── High-Level Domain Convenience Methods ─────────────────────────────────

    async def enable_domains(self) -> None:
        """Enables essential Page, DOM, and Runtime domains."""
        await self.send_command("Page.enable")
        await self.send_command("DOM.enable")
        await self.send_command("Runtime.enable")

    async def navigate(self, url: str, wait_load: bool = True, timeout_s: float = 20.0) -> Dict[str, Any]:
        """Navigates to URL and optionally waits for Page.loadEventFired."""
        await self.send_command("Page.enable")

        load_event = asyncio.Event()

        def _on_load(params: Dict[str, Any]) -> None:
            load_event.set()

        self.add_event_listener("Page.loadEventFired", _on_load)
        try:
            res = await self.send_command("Page.navigate", {"url": url}, timeout_s=timeout_s)
            if wait_load:
                try:
                    await asyncio.wait_for(load_event.wait(), timeout=timeout_s)
                except asyncio.TimeoutError:
                    logger.warning(f"[CDPClient] Navigation loadEventFired timed out after {timeout_s}s for {url}")
            return res
        finally:
            self.remove_event_listener("Page.loadEventFired", _on_load)

    async def evaluate(self, expression: str, return_by_value: bool = True) -> Any:
        """Evaluates a JavaScript expression in the main frame."""
        res = await self.send_command(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": return_by_value,
                "awaitPromise": True,
            },
        )
        val_result = res.get("result", {})
        if "value" in val_result:
            return val_result["value"]
        return val_result

    async def get_page_info(self) -> Dict[str, Any]:
        """Returns current URL, title, and readyState."""
        expr = """
        ({
            url: window.location.href,
            title: document.title,
            readyState: document.readyState
        })
        """
        try:
            return await self.evaluate(expr) or {}
        except Exception:
            return {"url": "", "title": "", "readyState": "unknown"}

    async def capture_screenshot(self) -> bytes:
        """Captures page screenshot as PNG bytes."""
        import base64
        res = await self.send_command("Page.captureScreenshot", {"format": "png"})
        b64 = res.get("data", "")
        return base64.b64decode(b64)
