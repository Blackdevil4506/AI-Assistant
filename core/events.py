"""
jarvis/core/events.py
─────────────────────
Lightweight async pub/sub event bus.

All pipeline components (voice, memory, agent, UI) communicate through this bus
rather than importing each other directly. This keeps the architecture decoupled
and makes it trivial to add new subscribers (e.g. logging, WebSocket broadcast).

Usage:
    from jarvis.core.events import bus

    # Subscribe
    @bus.on("pipeline.transcript")
    async def handle_transcript(text: str, engine: str, **_):
        print(f"Heard: {text}  [{engine}]")

    # Emit
    await bus.emit("pipeline.transcript", text="open chrome", engine="groq/whisper-large-v3")

Standard JARVIS events
──────────────────────
pipeline.state          state: str          (idle|listening|transcribing|thinking|speaking|error)
pipeline.transcript     text: str, engine: str
pipeline.wake           keyword: str, score: float
pipeline.tts_start      text: str
pipeline.tts_end        duration_s: float
agent.response          text: str, tool_calls: list
system.alert            level: str, message: str
camera.access           granted: bool, requester: str   (privacy gate events)
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections import defaultdict
from functools import wraps
from typing import Any, Callable, Coroutine, Dict, List, Optional

logger = logging.getLogger(__name__)


class EventBus:
    """
    Async pub/sub event bus.

    • Handlers can be async or sync — both are supported.
    • Exceptions in handlers are logged but never propagate to the emitter.
    • Handlers are called in registration order.
    • Handler removal is O(n) — keep handler counts per event small (<20).
    """

    def __init__(self) -> None:
        self._handlers: Dict[str, List[Callable]] = defaultdict(list)
        self._wildcard: List[Callable] = []  # handlers subscribed to "*"

    # ── Registration ──────────────────────────────────────────────────────────

    def on(self, event: str, handler: Optional[Callable] = None) -> Callable:
        """
        Register a handler for an event.
        Can be used as a decorator or called directly.

            bus.on("pipeline.state", my_handler)

            @bus.on("pipeline.state")
            async def my_handler(state: str, **_): ...
        """
        if handler is None:
            def decorator(fn: Callable) -> Callable:
                self.on(event, fn)
                return fn
            return decorator

        if event == "*":
            self._wildcard.append(handler)
        else:
            self._handlers[event].append(handler)
        return handler

    def subscribe(self, event: str, handler: Callable) -> Callable:
        """Alias for on()."""
        return self.on(event, handler)

    def publish_sync(self, event: str, payload: Optional[Dict[str, Any]] = None, **kwargs: Any) -> None:
        """Synchronously emit event by calling handlers directly or scheduling coroutines."""
        merged = dict(payload or {})
        merged.update(kwargs)
        self.emit_sync(event, **merged)

    def __call__(self, event: str) -> Callable:
        """Decorator sugar: @bus('pipeline.state')"""
        def decorator(fn: Callable) -> Callable:
            self.on(event, fn)
            return fn
        return decorator

    def off(self, event: str, handler: Callable) -> None:
        """Unregister a handler."""
        if event == "*":
            self._wildcard = [h for h in self._wildcard if h is not handler]
        else:
            self._handlers[event] = [
                h for h in self._handlers[event] if h is not handler
            ]

    def once(self, event: str, handler: Callable) -> None:
        """Register a handler that fires exactly once then removes itself."""
        @wraps(handler)
        async def _once_wrapper(**kwargs: Any) -> None:
            self.off(event, _once_wrapper)
            if inspect.iscoroutinefunction(handler):
                await handler(**kwargs)
            else:
                handler(**kwargs)
        self.on(event, _once_wrapper)

    # ── Emission ──────────────────────────────────────────────────────────────

    async def emit(self, event: str, **payload: Any) -> None:
        """
        Fire an event and await all async handlers.
        Sync handlers are called inline; exceptions are swallowed.
        """
        if not self._handlers.get(event) and not self._wildcard:
            return

        logger.debug(f"EVENT  {event}  payload={list(payload.keys())}")

        specific  = list(self._handlers.get(event, []))
        wildcards = list(self._wildcard)

        for handler in specific:
            try:
                if inspect.iscoroutinefunction(handler):
                    await handler(**payload)
                else:
                    handler(**payload)
            except Exception as exc:
                logger.error(
                    f"Handler error [{event}] in {handler.__name__}: {exc}",
                    exc_info=True,
                )

        # Wildcard handlers receive _event so they know which event fired.
        # The underscore prefix avoids collisions with any payload key named "event".
        for handler in wildcards:
            try:
                if inspect.iscoroutinefunction(handler):
                    await handler(_event=event, **payload)
                else:
                    handler(_event=event, **payload)
            except Exception as exc:
                logger.error(
                    f"Wildcard handler error [{event}] in {handler.__name__}: {exc}",
                    exc_info=True,
                )

    def emit_sync(self, event: str, **payload: Any) -> None:
        """
        Fire-and-forget from any context — sync threads OR asyncio tasks.

        • From an asyncio task  → creates a task on the running loop directly.
        • From a background thread (e.g. sounddevice audio callback) →
          uses call_soon_threadsafe to schedule on the main event loop.
        """
        try:
            loop = asyncio.get_running_loop()
            # We ARE inside an asyncio coroutine/task — schedule directly.
            loop.create_task(self.emit(event, **payload))
            # Cache the loop for later thread-safe calls.
            self._main_loop = loop
        except RuntimeError:
            # Called from a non-async thread; try the cached main loop.
            loop = getattr(self, "_main_loop", None)
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(
                    loop.create_task, self.emit(event, **payload)
                )
            # else: no loop available yet — silently drop (startup race).

    # ── Introspection ─────────────────────────────────────────────────────────

    def listeners(self, event: str) -> List[str]:
        """Return handler names for an event (useful for debugging)."""
        return [h.__name__ for h in self._handlers.get(event, [])]

    def all_events(self) -> List[str]:
        return list(self._handlers.keys())


# ── Global singleton ──────────────────────────────────────────────────────────

bus = EventBus()
