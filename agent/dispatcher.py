"""
jarvis/agent/dispatcher.py
───────────────────────────
ToolDispatcher — receives tool-call requests from the LLM response, enforces
the security confirmation gate, executes the registered tool function,
and returns the result string.

Confirmation flow
─────────────────
When a tool has requires_confirmation=True:
  1. Dispatcher emits "agent.confirm_required" on the EventBus.
  2. The WebSocket Hub broadcasts the event to all clients (Tauri shows a dialog).
  3. Dispatcher waits up to confirm_timeout_s for a "agent.confirm_resolve" event.
  4. If the user approves → tool executes.
  5. If the user denies or times out → tool is skipped, refusal returned.

The UI sends back via WebSocket:
    {"type": "confirm", "data": {"action_id": "...", "confirmed": true}}
Which hits voice.py's command handler → calls dispatcher.resolve_confirmation().
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import uuid
from typing import Any, Dict, Optional, Tuple


from jarvis.agent.tools.registry import get, get_schemas, ToolResult, ToolStatus
from jarvis.agent.ai.metrics import MetricsCollector

logger = logging.getLogger(__name__)


class ToolDispatcher:
    """
    Executes tool calls from LLM responses.

    Usage:
        dispatcher = ToolDispatcher(bus, confirm_timeout_s=30, metrics=metrics)
        result = await dispatcher.execute("launch_app", {"app_name": "chrome"})
    """

    def __init__(
        self,
        bus,
        confirm_timeout_s: float = 30.0,
        default_timeout_s: float = 30.0,
        metrics: Optional[MetricsCollector] = None,
    ) -> None:
        self._bus              = bus
        self._confirm_timeout  = confirm_timeout_s
        self._default_timeout  = default_timeout_s
        self._metrics          = metrics
        # Pending confirmation gates: action_id → asyncio.Event
        self._pending:  Dict[str, asyncio.Event] = {}
        # Results: action_id → bool (True = approved)
        self._results:  Dict[str, bool]          = {}

    # ── Main execute method ───────────────────────────────────────────────────

    async def execute(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout_s: Optional[float] = None,
    ) -> ToolResult:
        """
        Look up the tool, run its security gate if needed, then call the function.

        Arguments passed to the underlying tool are preserved completely intact.
        Telemetry emitted to the EventBus/HUD is recursively sanitized.

        Returns:
            A ToolResult containing success boolean, status, and data string.
        """
        import time
        start_t = time.monotonic()
        
        td = get(tool_name)
        if td is None:
            logger.warning(f"Unknown tool called: '{tool_name}'")
            if self._metrics:
                self._metrics.record_tool_call(tool_name, success=False, duration_s=time.monotonic() - start_t)
            return ToolResult(status=ToolStatus.FAILURE, data=f"Unknown tool: '{tool_name}'. This tool is not registered.", error=f"Unknown tool: '{tool_name}'")

        sanitized_args = sanitize_telemetry(arguments)
        logger.info(f"Tool call: {tool_name}({_fmt_args(sanitized_args)})")
        await self._bus.emit(
            "agent.tool_calls",
            tools=[tool_name],
            arguments=sanitized_args,
        )

        # Confirmation gate
        if _needs_confirm(tool_name, arguments):
            approved = await self._request_confirmation(
                action_id   = str(uuid.uuid4())[:8],
                tool_name   = tool_name,
                arguments   = sanitized_args,
                description = td.description,
            )
            if not approved:
                if self._metrics:
                    self._metrics.record_tool_call(tool_name, success=False, duration_s=time.monotonic() - start_t)
                return ToolResult(status=ToolStatus.DENIED, data=f"Action '{tool_name}' was denied or timed out, sir.", error="Confirmation denied or timed out")

        # Determine effective timeout: explicit override > tool definition > dispatcher default
        effective_timeout = timeout_s if timeout_s is not None else (td.timeout_s if td.timeout_s is not None else self._default_timeout)

        # Execute tool
        try:
            async def _run_tool():
                if inspect.iscoroutinefunction(td.func):
                    return await td.func(**arguments)
                res = td.func(**arguments)
                if asyncio.iscoroutine(res):
                    return await res
                return res


            if effective_timeout is not None and effective_timeout > 0:
                result = await asyncio.wait_for(_run_tool(), timeout=effective_timeout)
            else:
                result = await _run_tool()

            # Normalize to ToolResult if not already
            if not isinstance(result, ToolResult):
                result = ToolResult(status=ToolStatus.SUCCESS, data=str(result))
                
            preview = bound_preview(result.data, max_len=200)
            logger.info(f"Tool result [{tool_name}]: {preview[:120]}")
            from jarvis.core.redaction import redact_secrets
            if isinstance(result.data, str):
                result.data = redact_secrets(result.data)
            if isinstance(result.error, str):
                result.error = redact_secrets(result.error)
            await self._bus.emit(
                "agent.tool_result",
                tool    = tool_name,
                status  = result.status.value,
                preview = preview,
                duration_ms = int((time.monotonic() - start_t) * 1000),
            )
            if self._metrics:
                self._metrics.record_tool_call(tool_name, success=result.success, duration_s=time.monotonic() - start_t)
            return result
        except asyncio.TimeoutError:
            msg = f"Tool '{tool_name}' timed out after {effective_timeout}s"
            logger.warning(msg)
            preview = bound_preview(msg, max_len=200)
            await self._bus.emit(
                "agent.tool_result",
                tool    = tool_name,
                status  = ToolStatus.TIMEOUT.value,
                preview = preview,
                duration_ms = int((time.monotonic() - start_t) * 1000),
            )
            if self._metrics:
                self._metrics.record_tool_call(tool_name, success=False, duration_s=time.monotonic() - start_t)
            return ToolResult(status=ToolStatus.TIMEOUT, data=msg, error=msg)
        except asyncio.CancelledError:
            msg = f"Tool '{tool_name}' execution was cancelled."
            logger.info(msg)
            preview = bound_preview(msg, max_len=200)
            await self._bus.emit(
                "agent.tool_result",
                tool    = tool_name,
                status  = ToolStatus.CANCELLED.value,
                preview = preview,
                duration_ms = int((time.monotonic() - start_t) * 1000),
            )
            if self._metrics:
                self._metrics.record_tool_call(tool_name, success=False, duration_s=time.monotonic() - start_t)
            # Re-raise CancelledError to allow proper task cancellation unwinding without deadlocks
            raise
        except TypeError as exc:
            msg = f"Tool '{tool_name}' called with wrong arguments: {exc}"
            logger.error(msg)
            preview = bound_preview(msg, max_len=200)
            await self._bus.emit(
                "agent.tool_result",
                tool    = tool_name,
                status  = ToolStatus.INVALID_ARGUMENTS.value,
                preview = preview,
                duration_ms = int((time.monotonic() - start_t) * 1000),
            )
            if self._metrics:
                self._metrics.record_tool_call(tool_name, success=False, duration_s=time.monotonic() - start_t)
            return ToolResult(status=ToolStatus.INVALID_ARGUMENTS, data=msg, error=str(exc))
        except Exception as exc:
            msg = f"Tool '{tool_name}' raised an error: {exc}"
            logger.error(msg, exc_info=True)
            preview = bound_preview(msg, max_len=200)
            await self._bus.emit(
                "agent.tool_result",
                tool    = tool_name,
                status  = ToolStatus.FAILURE.value,
                preview = preview,
                duration_ms = int((time.monotonic() - start_t) * 1000),
            )
            if self._metrics:
                self._metrics.record_tool_call(tool_name, success=False, duration_s=time.monotonic() - start_t)
            return ToolResult(status=ToolStatus.FAILURE, data=msg, error=str(exc))

    # ── Confirmation gate ─────────────────────────────────────────────────────

    async def _request_confirmation(
        self,
        action_id:   str,
        tool_name:   str,
        arguments:   Dict[str, Any],
        description: str,
    ) -> bool:
        """
        Emit a confirmation request event and wait for user approval.
        Returns True if approved, False if denied or timed out.
        """
        event = asyncio.Event()
        self._pending[action_id] = event
        self._results.pop(action_id, None)

        # Broadcast to Tauri/Android via WebSocket Hub
        await self._bus.emit(
            "agent.confirm_required",
            action_id   = action_id,
            tool        = tool_name,
            arguments   = arguments,
            description = description,
            timeout_s   = self._confirm_timeout,
        )
        logger.info(
            f"Awaiting confirmation for '{tool_name}' "
            f"[action_id={action_id}, timeout={self._confirm_timeout}s]"
        )

        try:
            await asyncio.wait_for(event.wait(), timeout=self._confirm_timeout)
            approved = self._results.pop(action_id, False)
            logger.info(f"Confirmation for '{tool_name}': {'APPROVED' if approved else 'DENIED'}")
            return approved
        except asyncio.TimeoutError:
            logger.warning(f"Confirmation timed out for '{tool_name}' [action_id={action_id}]")
            return False
        finally:
            self._pending.pop(action_id, None)
            self._results.pop(action_id, None)

    def resolve_confirmation(self, action_id: str, confirmed: bool) -> bool:
        """
        Called by the WebSocket command handler when the user approves/denies.
        This unblocks _request_confirmation().
        Returns True if the confirmation was pending and successfully resolved, False otherwise.
        """
        if not action_id:
            logger.warning("resolve_confirmation called with empty action_id")
            return False

        if action_id in self._pending:
            event = self._pending[action_id]
            if event.is_set():
                logger.warning(f"resolve_confirmation: action_id '{action_id}' already resolved — ignoring duplicate")
                return False
            self._results[action_id] = confirmed
            event.set()
            logger.debug(f"Confirmation resolved: {action_id} = {confirmed}")
            return True
        else:
            logger.warning(f"resolve_confirmation: unknown or expired action_id '{action_id}'")
            return False

    # ── Batch execute (multiple tool calls in parallel) ───────────────────────

    async def execute_many(
        self,
        calls: list[Tuple[str, Dict[str, Any]]],
    ) -> list[ToolResult]:
        """
        Execute multiple tool calls.
        Tools with requires_confirmation are handled sequentially.
        Safe tools run concurrently for speed.
        """
        safe_calls    = [(n, a) for n, a in calls if not _needs_confirm(n, a)]
        confirm_calls = [(n, a) for n, a in calls if _needs_confirm(n, a)]

        results: list[ToolResult] = []

        # Run safe tools concurrently
        if safe_calls:
            tasks = [self.execute(n, a) for n, a in safe_calls]
            safe_results = await asyncio.gather(*tasks, return_exceptions=True)
            for r in safe_results:
                if isinstance(r, Exception):
                    results.append(ToolResult(status=ToolStatus.FAILURE, data=f"Error: {r}", error=str(r)))
                else:
                    results.append(r)

        # Run confirmation-required tools sequentially
        for name, args in confirm_calls:
            results.append(await self.execute(name, args))

        return results


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fmt_args(args: Dict[str, Any]) -> str:
    """Compact, readable representation of tool arguments for logging."""
    parts = []
    for k, v in args.items():
        sv = str(v)
        if len(sv) > 60:
            sv = sv[:60] + "..."
        parts.append(f"{k}={sv!r}")
    return ", ".join(parts)


def _needs_confirm(tool_name: str, args: Dict[str, Any]) -> bool:
    td = get(tool_name)
    if not td: return False
    if callable(td.requires_confirmation):
        try:
            return td.requires_confirmation(args)
        except Exception:
            return True # fail safe
    return bool(td.requires_confirmation)


# ── Telemetry Sanitization & Bounds ──────────────────────────────────────────

_SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_token",
    "auth",
    "credential",
    "private_key",
    "privkey",
)

def _is_sensitive_key(key: str) -> bool:
    """Check whether a key name indicates sensitive credential data."""
    k_lower = key.lower()
    return any(sub in k_lower for sub in _SENSITIVE_KEY_SUBSTRINGS)


def sanitize_telemetry(data: Any) -> Any:
    """
    Recursively sanitize dictionaries and lists for safe emission to EventBus/HUD.
    Replaces sensitive credential fields with '[REDACTED]' while preserving
    safe parameters and non-sensitive structures. Does not modify original dicts.
    """
    if isinstance(data, dict):
        sanitized = {}
        for k, v in data.items():
            if _is_sensitive_key(str(k)):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_telemetry(v)
        return sanitized
    elif isinstance(data, list):
        return [sanitize_telemetry(item) for item in data]
    elif isinstance(data, tuple):
        return tuple(sanitize_telemetry(item) for item in data)
    return data


def bound_preview(text: Any, max_len: int = 200) -> str:
    """
    Clamp and sanitize a text string for preview telemetry in HUD/EventBus.
    Avoids leaking oversized payloads or unformatted objects.
    """
    if text is None:
        return ""
    stext = str(text)
    if len(stext) <= max_len:
        return stext
    return stext[:max_len] + "..."

