"""Tests for InterruptiblePlayback _interrupt_flag clearing."""
import asyncio
from unittest.mock import patch

import numpy as np
import pytest

from voice.audio_playback import InterruptiblePlayback


class _FakeStream:
    writes = []

    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass

    def write(self, data):
        _FakeStream.writes.append(len(data))

    def stop(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


async def _chunks(delay: float = 0.0):
    t = np.linspace(0, 0.1, 2400, dtype=np.float32)
    sine = (0.1 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    for _ in range(2):
        if delay:
            await asyncio.sleep(delay)
        yield (sine, 24000)


@pytest.mark.asyncio
async def test_idle_interrupt_preempts_once_then_clears():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        pb = InterruptiblePlayback()
        pb.interrupt()
        assert pb._interrupt_flag.is_set()

        r1 = await pb.play_stream_chunks(_chunks())
        assert r1 is False
        assert len(_FakeStream.writes) == 0
        assert not pb._interrupt_flag.is_set()

        r2 = await pb.play_stream_chunks(_chunks())
        assert r2 is True
        assert len(_FakeStream.writes) > 0
        assert not pb._interrupt_flag.is_set()


@pytest.mark.asyncio
async def test_mid_playback_interrupt_clears_for_next_play():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        pb = InterruptiblePlayback()

        async def _interrupter():
            await asyncio.sleep(0.02)
            pb.interrupt()

        t = asyncio.create_task(_interrupter())
        r1 = await pb.play_stream_chunks(_chunks(delay=0.05))
        await t
        assert r1 is False
        assert not pb._interrupt_flag.is_set()

        _FakeStream.writes.clear()
        r2 = await pb.play_stream_chunks(_chunks())
        assert r2 is True
        assert len(_FakeStream.writes) > 0


@pytest.mark.asyncio
async def test_two_interrupts_preempt_once():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        pb = InterruptiblePlayback()
        pb.interrupt()
        pb.interrupt()
        assert await pb.play_stream_chunks(_chunks()) is False
        assert await pb.play_stream_chunks(_chunks()) is True
        assert len(_FakeStream.writes) > 0


@pytest.mark.asyncio
async def test_play_without_interrupt_unaffected():
    _FakeStream.writes.clear()
    with patch("sounddevice.OutputStream", _FakeStream):
        pb = InterruptiblePlayback()
        assert await pb.play_stream_chunks(_chunks()) is True
        assert len(_FakeStream.writes) > 0
