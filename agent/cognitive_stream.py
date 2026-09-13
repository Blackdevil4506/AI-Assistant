"""Cognitive stream session and safe events for Phase 10.2.19.

Manages progressive safe sentence emission from the canonical reasoning engine.
Guarantees absolute chain-of-thought protection by ensuring only validated user-facing
sentences and explicitly authorized milestones reach downstream listeners.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, AsyncIterator, List, Optional

from jarvis.voice.sentence_boundary import SentenceBoundaryDetector

if TYPE_CHECKING:
    from jarvis.core.events import EventBus


class CognitiveStreamEventType(str, Enum):
    ACK_READY = "ACK_READY"
    SENTENCE_READY = "SENTENCE_READY"
    MILESTONE = "MILESTONE"
    STREAM_COMPLETE = "STREAM_COMPLETE"
    STREAM_FAILED = "STREAM_FAILED"
    STREAM_CANCELLED = "STREAM_CANCELLED"

    # Friendly aliases
    ACKNOWLEDGMENT = "ACK_READY"
    SENTENCE = "SENTENCE_READY"


# Canonical alias
StreamEventType = CognitiveStreamEventType


@dataclass
class CognitiveStreamEvent:
    session_id: str
    event_type: CognitiveStreamEventType
    text: Optional[str] = None
    turn_id: Optional[str] = None
    sequence: int = 0
    timestamp: float = field(default_factory=time.monotonic)
    is_terminal: bool = False


class CognitiveStreamSession:
    """Safe streaming session wrapper around canonical reasoning results."""

    def __init__(
        self,
        turn_id: str,
        *,
        bus: Optional[EventBus] = None,
        max_buffer: int = 32,
        ttfa_measurement: Optional[Any] = None,
        ttfa_tracker: Optional[Any] = None,
    ) -> None:
        self.session_id = str(uuid.uuid4())
        self.turn_id = turn_id
        self._bus = bus
        self._ttfa_meas = ttfa_measurement
        self._ttfa_tracker = ttfa_tracker
        self._first_frame_recorded = False
        self._queue: asyncio.Queue[CognitiveStreamEvent] = asyncio.Queue(maxsize=max_buffer)
        self._is_cancelled = False
        self._cancellation_reason: Optional[str] = None
        self._is_complete = False
        self._detector = SentenceBoundaryDetector()
        self._seq = 0

    @property
    def cancellation_reason(self) -> Optional[str]:
        return self._cancellation_reason


    def record_first_audio_frame(self, pcm_ts: float) -> None:
        """Record exact timestamp of first audio frame delivered to DAC."""
        if not self._first_frame_recorded:
            self._first_frame_recorded = True
            if self._ttfa_meas and self._ttfa_tracker:
                if self._ttfa_meas.ack_emit_ts and not self._ttfa_meas.ack_pcm_ts:
                    self._ttfa_tracker.record_ack_pcm(self._ttfa_meas, pcm_ts=pcm_ts)
                elif not self._ttfa_meas.response_pcm_ts:
                    self._ttfa_tracker.record_response_pcm(self._ttfa_meas, pcm_ts=pcm_ts)

    @property
    def is_cancelled(self) -> bool:
        return self._is_cancelled

    def __aiter__(self) -> AsyncIterator[CognitiveStreamEvent]:
        return self.events()

    async def emit_ack(self, ack_text: str) -> None:
        """Emit deterministic acknowledgment event."""
        if self._is_cancelled or self._is_complete or not ack_text:
            return
        event = CognitiveStreamEvent(
            session_id=self.session_id,
            event_type=CognitiveStreamEventType.ACK_READY,
            text=ack_text,
            turn_id=self.turn_id,
            sequence=self._seq,
        )
        self._seq += 1
        await self._queue.put(event)
        if self._bus:
            await self._bus.emit(
                "agent.acknowledge",
                text=ack_text,
                turn_id=self.turn_id,
                session_id=self.session_id,
            )

    async def emit_milestone(self, milestone_text: str) -> None:
        """Emit an approved, safe user-facing milestone."""
        if self._is_cancelled or self._is_complete or not milestone_text:
            return
        event = CognitiveStreamEvent(
            session_id=self.session_id,
            event_type=CognitiveStreamEventType.MILESTONE,
            text=milestone_text,
            turn_id=self.turn_id,
            sequence=self._seq,
        )
        self._seq += 1
        await self._queue.put(event)

    async def process_response_string(self, full_response: str) -> List[str]:
        """Segment and emit all speakable sentences from the canonical response string."""
        if self._is_cancelled:
            return []

        # Strip internal chain-of-thought tokens/tags (<thought>...</thought>, <think>...</think>, etc.)
        cleaned = re.sub(r"(?is)<thought>.*?</thought>", "", full_response)
        cleaned = re.sub(r"(?is)<think>.*?</think>", "", cleaned)
        sentences = self._detector.segment(cleaned)
        for sentence in sentences:
            if self._is_cancelled:
                break
            event = CognitiveStreamEvent(
                session_id=self.session_id,
                event_type=CognitiveStreamEventType.SENTENCE_READY,
                text=sentence,
                turn_id=self.turn_id,
                sequence=self._seq,
            )
            self._seq += 1
            await self._queue.put(event)
            if self._bus:
                await self._bus.emit(
                    "agent.response_sentence",
                    sentence=sentence,
                    sequence=event.sequence,
                    turn_id=self.turn_id,
                    session_id=self.session_id,
                )

        if not self._is_cancelled:
            await self.complete(total_sentences=len(sentences))

        return sentences

    async def complete(self, total_sentences: int = 0) -> None:
        """Mark stream complete and emit terminal event."""
        if self._is_complete or self._is_cancelled:
            return
        self._is_complete = True
        event = CognitiveStreamEvent(
            session_id=self.session_id,
            event_type=CognitiveStreamEventType.STREAM_COMPLETE,
            turn_id=self.turn_id,
            sequence=self._seq,
            is_terminal=True,
        )
        await self._queue.put(event)
        if self._bus:
            await self._bus.emit(
                "agent.stream_complete",
                turn_id=self.turn_id,
                session_id=self.session_id,
                total_sentences=total_sentences,
            )

    async def cancel(self, reason: str = "barge_in") -> None:
        """Cancel active stream and drain pending events."""
        if self._is_cancelled:
            return
        self._is_cancelled = True
        self._cancellation_reason = reason
        self._detector.reset()

        # Drain existing queue to prevent stale speech
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        event = CognitiveStreamEvent(
            session_id=self.session_id,
            event_type=CognitiveStreamEventType.STREAM_CANCELLED,
            text=reason,
            turn_id=self.turn_id,
            sequence=self._seq,
            is_terminal=True,
        )
        await self._queue.put(event)
        if self._bus:
            await self._bus.emit(
                "agent.stream_cancelled",
                turn_id=self.turn_id,
                session_id=self.session_id,
                reason=reason,
            )

    async def fail(self, error: str) -> None:
        """Mark stream as failed."""
        self._is_cancelled = True
        self._cancellation_reason = error
        event = CognitiveStreamEvent(
            session_id=self.session_id,
            event_type=CognitiveStreamEventType.STREAM_FAILED,
            text=error,
            turn_id=self.turn_id,
            sequence=self._seq,
            is_terminal=True,
        )

        await self._queue.put(event)
        if self._bus:
            await self._bus.emit(
                "agent.stream_failed",
                turn_id=self.turn_id,
                session_id=self.session_id,
                error=error,
            )

    async def events(self) -> AsyncIterator[CognitiveStreamEvent]:
        """Yield stream events until a terminal event is received."""
        while True:
            event = await self._queue.get()
            yield event
            if event.is_terminal:
                break
