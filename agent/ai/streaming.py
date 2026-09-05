"""
jarvis/agent/ai/streaming.py
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Dict, List, Optional

from jarvis.agent.ai.provider import AIStreamChunk

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_S       = 60.0
_DEFAULT_IDLE_TIMEOUT_S  = 15.0   # max gap between chunks before a stream is considered stalled
_BACKPRESSURE_MAXSIZE    = 64     # bounded queue size — producer blocks past this


# ── Enums ─────────────────────────────────────────────────────────────────────

class StreamState(str, Enum):
    PENDING     = "PENDING"      # session created, not yet started
    ACTIVE      = "ACTIVE"       # actively receiving chunks
    PAUSED      = "PAUSED"       # consumer paused — producer buffers via backpressure
    COMPLETED   = "COMPLETED"    # finished normally
    CANCELLED   = "CANCELLED"    # cancelled by caller
    FAILED      = "FAILED"       # errored
    TIMED_OUT   = "TIMED_OUT"    # idle or total timeout exceeded


class StreamEventType(str, Enum):
    STARTED     = "STARTED"
    TOKEN       = "TOKEN"          # text delta
    TOOL_DELTA  = "TOOL_DELTA"     # partial tool call
    IMAGE_DELTA = "IMAGE_DELTA"    # reserved — future multimodal streaming
    AUDIO_DELTA = "AUDIO_DELTA"    # reserved — future speech streaming
    COMPLETED   = "COMPLETED"
    ERROR       = "ERROR"
    CANCELLED   = "CANCELLED"
    TIMEOUT     = "TIMEOUT"


# ── Data types ────────────────────────────────────────────────────────────────

@dataclass
class StreamEvent:
    """
    Unified streaming event surfaced to callers, independent of which
    provider produced it. Wraps a normalized AIStreamChunk (already
    provider-agnostic per provider.py) plus session-level metadata.
    """
    session_id:  str
    event_type:  StreamEventType
    chunk:       Optional[AIStreamChunk] = None
    error:       Optional[str]           = None
    timestamp:   float                    = field(default_factory=time.time)

    @property
    def text(self) -> str:
        return self.chunk.delta_text if self.chunk else ""

    @property
    def is_terminal(self) -> bool:
        return self.event_type in (
            StreamEventType.COMPLETED,
            StreamEventType.ERROR,
            StreamEventType.CANCELLED,
            StreamEventType.TIMEOUT,
        )


@dataclass
class _SessionStats:
    chunks_received:   int   = 0
    tokens_received:    int   = 0
    started_at:         Optional[float] = None
    completed_at:       Optional[float] = None
    last_chunk_at:      Optional[float] = None
    accumulated_text:   str   = ""


class StreamSession:
    """
    A single active/completed stream. Owns the backpressure queue that
    bridges the provider-side producer coroutine to consumer iteration.

    Consumers iterate via `async for event in session:` — this drains
    the internal queue and updates state/stats as events arrive.
    """

    def __init__(
        self,
        session_id:        str,
        provider_name:      str = "",
        timeout_s:          float = _DEFAULT_TIMEOUT_S,
        idle_timeout_s:     float = _DEFAULT_IDLE_TIMEOUT_S,
        maxsize:            int   = _BACKPRESSURE_MAXSIZE,
    ) -> None:
        self.session_id      = session_id
        self.provider_name    = provider_name
        self.timeout_s        = timeout_s
        self.idle_timeout_s   = idle_timeout_s

        self.state            = StreamState.PENDING
        self.stats             = _SessionStats()

        self._queue:  asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._pause_event = asyncio.Event()
        self._pause_event.set()   # not paused initially
        self._cancel_event = asyncio.Event()
        self._closed        = False
        self._error: Optional[str] = None

    # ── Producer-side API (called by StreamManager._pump) ─────────────────────

    async def _push(self, event: StreamEvent) -> None:
        """
        Enqueue an event for the consumer. Blocks (backpressure) when the
        queue is full — the producer naturally slows to match consumption.
        """
        if self._cancel_event.is_set():
            return
        await self._pause_event.wait()   # blocks while paused
        await self._queue.put(event)

        if event.event_type == StreamEventType.TOKEN and event.chunk:
            self.stats.chunks_received += 1
            self.stats.tokens_received += len(event.chunk.delta_text.split())
            self.stats.accumulated_text += event.chunk.delta_text
            self.stats.last_chunk_at = time.time()

        if event.event_type == StreamEventType.STARTED:
            self.state             = StreamState.ACTIVE
            self.stats.started_at  = time.time()

        elif event.event_type == StreamEventType.COMPLETED:
            self.state              = StreamState.COMPLETED
            self.stats.completed_at = time.time()

        elif event.event_type == StreamEventType.ERROR:
            self.state  = StreamState.FAILED
            self._error = event.error

        elif event.event_type == StreamEventType.CANCELLED:
            self.state = StreamState.CANCELLED

        elif event.event_type == StreamEventType.TIMEOUT:
            self.state = StreamState.TIMED_OUT

    # ── Consumer-side API ──────────────────────────────────────────────────────

    async def __aiter__(self) -> AsyncIterator[StreamEvent]:
        while True:
            try:
                event = await asyncio.wait_for(
                    self._queue.get(), timeout=self.idle_timeout_s
                )
            except asyncio.TimeoutError:
                self.state = StreamState.TIMED_OUT
                yield StreamEvent(
                    session_id=self.session_id,
                    event_type=StreamEventType.TIMEOUT,
                    error=f"no chunk received within {self.idle_timeout_s}s",
                )
                return

            yield event
            if event.is_terminal:
                return

    def pause(self) -> None:
        self._pause_event.clear()
        if self.state == StreamState.ACTIVE:
            self.state = StreamState.PAUSED

    def resume(self) -> None:
        self._pause_event.set()
        if self.state == StreamState.PAUSED:
            self.state = StreamState.ACTIVE

    def cancel(self) -> None:
        self._cancel_event.set()
        self._pause_event.set()   # release any paused producer so it can exit
        self.state = StreamState.CANCELLED

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    @property
    def is_terminal(self) -> bool:
        return self.state in (
            StreamState.COMPLETED, StreamState.CANCELLED,
            StreamState.FAILED, StreamState.TIMED_OUT,
        )

    def full_text(self) -> str:
        return self.stats.accumulated_text

    def duration_s(self) -> float:
        if self.stats.started_at is None:
            return 0.0
        end = self.stats.completed_at or time.time()
        return round(end - self.stats.started_at, 3)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id":       self.session_id,
            "provider_name":     self.provider_name,
            "state":             self.state.value,
            "chunks_received":   self.stats.chunks_received,
            "tokens_received":   self.stats.tokens_received,
            "duration_s":        self.duration_s(),
            "error":             self._error,
        }


# ── StreamManager ──────────────────────────────────────────────────────────────

# Provider-agnostic source: any async iterator of AIStreamChunk (i.e. exactly
# what AIProvider.stream() yields, per provider.py — no provider-specific
# logic lives here, this module only consumes the already-normalized shape).
StreamSource = AsyncIterator[AIStreamChunk]


class StreamManager:
    """
    Owns the lifecycle of every StreamSession. Bridges a provider-agnostic
    AIStreamChunk source (produced by whichever AIProvider.stream() the
    router selected) into the unified StreamEvent interface, with
    backpressure, pause/resume, cancellation, and timeout handling.

    Usage:
        sm = StreamManager(bus=bus)
        session = await sm.create_session(provider_name="groq")
        async for event in sm.stream(session.session_id, provider_stream):
            if event.event_type == StreamEventType.TOKEN:
                print(event.text, end="")
    """

    def __init__(
        self,
        bus:             Any   = None,
        default_timeout_s: float = _DEFAULT_TIMEOUT_S,
        default_idle_timeout_s: float = _DEFAULT_IDLE_TIMEOUT_S,
    ) -> None:
        self._bus               = bus
        self._default_timeout   = default_timeout_s
        self._default_idle      = default_idle_timeout_s
        self._sessions: Dict[str, StreamSession] = {}
        self._pump_tasks: Dict[str, asyncio.Task] = {}
        self._closed = False

    # ── Session management ──────────────────────────────────────────────────

    async def create_session(
        self,
        provider_name:   str    = "",
        timeout_s:       Optional[float] = None,
        idle_timeout_s:  Optional[float] = None,
    ) -> StreamSession:
        session_id = str(uuid.uuid4())
        session = StreamSession(
            session_id     = session_id,
            provider_name  = provider_name,
            timeout_s      = timeout_s or self._default_timeout,
            idle_timeout_s = idle_timeout_s or self._default_idle,
        )
        self._sessions[session_id] = session
        await self._emit("ai.stream_session_created", session_id=session_id, provider=provider_name)
        return session

    async def stream(
        self,
        session_id: str,
        source:     StreamSource,
    ) -> AsyncIterator[StreamEvent]:
        """
        Attach a provider-agnostic AIStreamChunk source to a session and
        yield unified StreamEvents as they arrive. Pumps the source in a
        background task so backpressure/pause/cancel work correctly even
        if the consumer is slower than the producer.
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(f"No stream session with id '{session_id}'")

        pump_task = asyncio.create_task(
            self._pump(session, source), name=f"stream_pump_{session_id}"
        )
        self._pump_tasks[session_id] = pump_task

        try:
            async for event in session:
                yield event
        finally:
            if not pump_task.done():
                pump_task.cancel()
                try:
                    await pump_task
                except asyncio.CancelledError:
                    pass
            self._pump_tasks.pop(session_id, None)

    async def _pump(self, session: StreamSession, source: StreamSource) -> None:
        """Background producer: drains `source`, normalizes into StreamEvents."""
        await session._push(StreamEvent(
            session_id=session.session_id, event_type=StreamEventType.STARTED,
        ))
        await self._emit("ai.stream_started", session_id=session.session_id)

        try:
            async with asyncio.timeout(session.timeout_s):
                async for raw_chunk in source:
                    if session.is_cancelled:
                        break

                    event_type = (
                        StreamEventType.TOOL_DELTA
                        if raw_chunk.tool_call_delta is not None
                        else StreamEventType.TOKEN
                    )
                    await session._push(StreamEvent(
                        session_id = session.session_id,
                        event_type = event_type,
                        chunk      = raw_chunk,
                    ))

                    if raw_chunk.is_final:
                        break

            if session.is_cancelled:
                await session._push(StreamEvent(
                    session_id=session.session_id, event_type=StreamEventType.CANCELLED,
                ))
                await self._emit("ai.stream_cancelled", session_id=session.session_id)
            else:
                await session._push(StreamEvent(
                    session_id=session.session_id, event_type=StreamEventType.COMPLETED,
                ))
                await self._emit(
                    "ai.stream_completed",
                    session_id=session.session_id,
                    duration_s=session.duration_s(),
                    tokens=session.stats.tokens_received,
                )

        except asyncio.TimeoutError:
            await session._push(StreamEvent(
                session_id=session.session_id,
                event_type=StreamEventType.TIMEOUT,
                error=f"stream exceeded total timeout of {session.timeout_s}s",
            ))
            await self._emit("ai.stream_timeout", session_id=session.session_id)

        except asyncio.CancelledError:
            raise

        except Exception as exc:
            logger.error(f"[stream_manager] pump error for session {session.session_id}: {exc}", exc_info=True)
            await session._push(StreamEvent(
                session_id=session.session_id,
                event_type=StreamEventType.ERROR,
                error=str(exc),
            ))
            await self._emit("ai.stream_error", session_id=session.session_id, error=str(exc))

    # ── Control ────────────────────────────────────────────────────────────────

    async def cancel(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.cancel()
        task = self._pump_tasks.get(session_id)
        if task and not task.done():
            task.cancel()
        return True

    async def pause(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.pause()
        await self._emit("ai.stream_paused", session_id=session_id)
        return True

    async def resume(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.resume()
        await self._emit("ai.stream_resumed", session_id=session_id)
        return True

    # ── Queries ────────────────────────────────────────────────────────────────

    def session(self, session_id: str) -> Optional[StreamSession]:
        return self._sessions.get(session_id)

    def active_sessions(self) -> List[StreamSession]:
        return [s for s in self._sessions.values() if not s.is_terminal]

    def all_sessions(self) -> List[StreamSession]:
        return list(self._sessions.values())

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def close(self) -> None:
        """Cancel every active session and clear internal state."""
        self._closed = True
        for session_id in list(self._sessions.keys()):
            await self.cancel(session_id)
        for task in list(self._pump_tasks.values()):
            if not task.done():
                task.cancel()
        for task in list(self._pump_tasks.values()):
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._pump_tasks.clear()
        logger.info(f"[stream_manager] closed — {len(self._sessions)} session(s) cleared")

    def cleanup_terminal(self, max_age_s: float = 300.0) -> int:
        """Evict terminal sessions older than max_age_s to bound memory growth."""
        now = time.time()
        to_remove = [
            sid for sid, s in self._sessions.items()
            if s.is_terminal and s.stats.completed_at
            and (now - s.stats.completed_at) > max_age_s
        ]
        for sid in to_remove:
            self._sessions.pop(sid, None)
        return len(to_remove)

    # ── EventBus helper ───────────────────────────────────────────────────────

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[stream_manager] bus emit failed for '{event}': {exc}")
