"""Exact STT-origin TTFA measurement tracker for Phase 10.2.19.

Tracks Time-To-First-Audio precisely from the moment STT finalized the transcript
to the instant the first PCM frame is written to the PortAudio output buffer.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, List, Optional

from jarvis.reasoning.turn_classifier import TurnClassification

if TYPE_CHECKING:
    from jarvis.core.events import EventBus

logger = logging.getLogger(__name__)


@dataclass
class TTFAMeasurement:
    """TTFA measurement lifecycle for a single conversation turn."""

    turn_id: str
    classification: TurnClassification
    transcript_ts: float  # Exact monotonic timestamp when STT returned transcript

    ack_emit_ts: Optional[float] = None
    ack_pcm_ts: Optional[float] = None
    response_emit_ts: Optional[float] = None
    response_pcm_ts: Optional[float] = None

    @property
    def ack_ttfa_ms(self) -> Optional[float]:
        """Acknowledgment TTFA in milliseconds."""
        if self.ack_pcm_ts and self.transcript_ts:
            return (self.ack_pcm_ts - self.transcript_ts) * 1000.0
        return None

    @property
    def response_ttfa_ms(self) -> Optional[float]:
        """Response TTFA in milliseconds."""
        if self.response_pcm_ts and self.transcript_ts:
            return (self.response_pcm_ts - self.transcript_ts) * 1000.0
        return None


class TTFATracker:
    """Manages rolling measurements and emits TTFA telemetry."""

    def __init__(self, bus: Optional[EventBus] = None, max_history: int = 100) -> None:
        self._bus = bus
        self._max_history = max_history
        self._history: List[TTFAMeasurement] = []

    def start_measurement(
        self,
        turn_id: str,
        classification: TurnClassification,
        transcript_ts: float,
    ) -> TTFAMeasurement:
        m = TTFAMeasurement(
            turn_id=turn_id,
            classification=classification,
            transcript_ts=transcript_ts,
        )
        self._history.append(m)
        if len(self._history) > self._max_history:
            self._history.pop(0)
        return m

    def record_ack_emit(self, m: TTFAMeasurement) -> None:
        m.ack_emit_ts = time.monotonic()

    def record_ack_pcm(self, m: TTFAMeasurement, pcm_ts: Optional[float] = None) -> None:
        m.ack_pcm_ts = pcm_ts or time.monotonic()
        if m.ack_ttfa_ms is not None:
            logger.info(f"[TTFA] ACK TTFA: {m.ack_ttfa_ms:.1f}ms for turn {m.turn_id}")

    def record_response_emit(self, m: TTFAMeasurement) -> None:
        m.response_emit_ts = time.monotonic()

    def record_response_pcm(self, m: TTFAMeasurement, pcm_ts: Optional[float] = None) -> None:
        m.response_pcm_ts = pcm_ts or time.monotonic()
        if m.response_ttfa_ms is not None:
            logger.info(f"[TTFA] Response TTFA: {m.response_ttfa_ms:.1f}ms for turn {m.turn_id}")

    async def finalize(self, m: TTFAMeasurement) -> None:
        """Publish agent.ttfa telemetry event."""
        if self._bus:
            await self._bus.emit(
                "agent.ttfa",
                turn_id=m.turn_id,
                classification=m.classification.value,
                transcript_ts=m.transcript_ts,
                ack_ttfa_ms=m.ack_ttfa_ms,
                response_ttfa_ms=m.response_ttfa_ms,
            )
