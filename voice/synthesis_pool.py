"""Pipelined concurrent speech synthesis worker pool for Phase 10.2.19.

Coordinates concurrent multi-worker sentence synthesis with bounded queues,
strictly ordered results generation, streaming provider integration, and
clean non-streaming fallback without orphan tasks.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, AsyncIterator, Dict, List, Optional, Tuple

import numpy as np

from jarvis.voice.audio_utils import decode_audio

if TYPE_CHECKING:
    from jarvis.voice.tts import TTSEngine

logger = logging.getLogger(__name__)


@dataclass
class _SynthJob:
    sequence: int
    text: str


@dataclass
class _SynthResult:
    sequence: int
    pcm_bytes: bytes
    sample_rate: int
    text: str
    error: Optional[str] = None


class SpeechSynthesisWorkerPool:
    """Pipelined speech synthesis worker pool with strictly ordered output."""

    def __init__(
        self,
        tts_engine: TTSEngine,
        *,
        max_workers: int = 2,
        max_pending: int = 8,
        max_queue_size: Optional[int] = None,
        cancel_event: Optional[asyncio.Event] = None,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        volume: Optional[str] = None,
    ) -> None:
        self._tts = tts_engine
        self._max_workers = max_workers
        capacity = max_queue_size if max_queue_size is not None else max_pending
        self._input_q: asyncio.Queue[Optional[_SynthJob]] = asyncio.Queue(maxsize=capacity)
        self._output_q: asyncio.Queue[Optional[_SynthResult]] = asyncio.Queue(maxsize=capacity)
        self._cancel = cancel_event or asyncio.Event()
        self._rate = rate
        self._pitch = pitch
        self._volume = volume
        self._workers: List[asyncio.Task] = []
        self._sequence_counter = 0
        self._is_started = False
        self._expected_yield_seq = 0
        self._reorder_buffer: Dict[int, _SynthResult] = {}

    async def start(self) -> None:
        """Start synthesis worker tasks."""
        if self._is_started:
            return
        self._is_started = True
        for i in range(self._max_workers):
            task = asyncio.create_task(
                self._worker_loop(worker_id=i),
                name=f"SynthWorker-{i}",
            )
            self._workers.append(task)

    async def submit(self, text: str) -> int:
        """Submit a sentence for synthesis. Returns sequence number."""
        await self.start()
        if self._cancel.is_set():
            return -1
        seq = self._sequence_counter
        self._sequence_counter += 1
        job = _SynthJob(sequence=seq, text=text)
        await self._input_q.put(job)
        return seq

    async def finish(self) -> None:
        """Signal that all sentences have been submitted."""
        for _ in range(len(self._workers)):
            await self._input_q.put(None)

    def cancel(self) -> None:
        """Immediately cancel all in-flight synthesis and drain queues."""
        self._cancel.set()
        # Drain input queue
        while not self._input_q.empty():
            try:
                self._input_q.get_nowait()
            except asyncio.QueueEmpty:
                break
        # Drain output queue
        while not self._output_q.empty():
            try:
                self._output_q.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._reorder_buffer.clear()

    async def stop(self) -> None:
        """Cancel and await termination of all worker tasks."""
        self.cancel()
        for task in self._workers:
            if not task.done():
                task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        self._is_started = False

    async def stream_audio_chunks(self) -> AsyncIterator[Tuple[np.ndarray, int]]:
        """Yield (numpy_audio_chunk, sample_rate) sequentially for streaming playback."""
        await self.start()
        async for res in self.results():
            if self._cancel.is_set():
                break
            if res.pcm_bytes:
                samples = np.frombuffer(res.pcm_bytes, dtype=np.float32)
                yield (samples, res.sample_rate)

    async def submit_sentence(self, text: str) -> int:
        """Alias for submit."""
        await self.start()
        return await self.submit(text)

    async def finish_input(self) -> None:
        """Alias for finish."""
        await self.finish()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def _input_queue(self):
        return self._input_q

    @property
    def _output_queue(self):
        return self._output_q

    async def results(self) -> AsyncIterator[_SynthResult]:
        """Yield synthesis results in strictly sequential order."""
        terminal_signals = 0
        while not self._cancel.is_set():
            # Check if expected sequence is already buffered
            if self._expected_yield_seq in self._reorder_buffer:
                result = self._reorder_buffer.pop(self._expected_yield_seq)
                self._expected_yield_seq += 1
                yield result
                continue

            try:
                item = await asyncio.wait_for(self._output_q.get(), timeout=0.1)
            except asyncio.TimeoutError:
                if self._cancel.is_set():
                    break
                continue

            if item is None:
                terminal_signals += 1
                if terminal_signals >= len(self._workers):
                    # Drain any remaining buffered items in sequence order
                    while self._expected_yield_seq in self._reorder_buffer:
                        result = self._reorder_buffer.pop(self._expected_yield_seq)
                        self._expected_yield_seq += 1
                        yield result
                    break
                continue

            if item.sequence == self._expected_yield_seq:
                self._expected_yield_seq += 1
                yield item
            else:
                self._reorder_buffer[item.sequence] = item

    async def _worker_loop(self, worker_id: int) -> None:
        """Worker loop consuming sentences and synthesizing audio."""
        while not self._cancel.is_set():
            try:
                job = await self._input_q.get()
            except asyncio.CancelledError:
                break

            if job is None:
                # Sentinel to signal worker shutdown
                await self._output_q.put(None)
                break

            if self._cancel.is_set():
                break

            result = await self._synthesize_job(job)
            if not self._cancel.is_set():
                await self._output_q.put(result)

    async def _synthesize_job(self, job: _SynthJob) -> _SynthResult:
        """Synthesize a single job, checking streaming support first with batch fallback."""
        try:
            pcm_chunks: List[bytes] = []
            has_stream_method = hasattr(self._tts, "synthesize_stream")

            if has_stream_method:
                try:
                    async for chunk in self._tts.synthesize_stream(job.text):
                        if self._cancel.is_set():
                            return _SynthResult(
                                sequence=job.sequence,
                                pcm_bytes=b"",
                                sample_rate=16000,
                                text=job.text,
                                error="cancelled",
                            )
                        if chunk:
                            pcm_chunks.append(chunk)
                except (NotImplementedError, AttributeError):
                    # Fallback to non-streaming batch synthesis
                    audio = await self._tts.synthesize(job.text)
                    if audio:
                        pcm_chunks = [audio]
            else:
                audio = await self._tts.synthesize(job.text)
                if audio:
                    pcm_chunks = [audio]

            if not pcm_chunks:
                return _SynthResult(
                    sequence=job.sequence,
                    pcm_bytes=b"",
                    sample_rate=16000,
                    text=job.text,
                    error="empty_audio",
                )

            raw_audio = b"".join(pcm_chunks)
            try:
                samples, sr = decode_audio(raw_audio)
            except Exception:
                # Raw 16-bit PCM fallback
                raw_int16 = np.frombuffer(raw_audio, dtype=np.int16)
                if len(raw_int16) > 0:
                    samples = raw_int16.astype(np.float32) / 32768.0
                    sr = 16000
                else:
                    raise

            samples = samples.astype(np.float32)
            return _SynthResult(
                sequence=job.sequence,
                pcm_bytes=samples.tobytes(),
                sample_rate=sr,
                text=job.text,
            )

        except Exception as exc:
            logger.warning(f"Synthesis error for '{job.text[:30]}': {exc}")
            return _SynthResult(
                sequence=job.sequence,
                pcm_bytes=b"",
                sample_rate=16000,
                text=job.text,
                error=str(exc),
            )


# Canonical alias
SynthesisWorkerPool = SpeechSynthesisWorkerPool
