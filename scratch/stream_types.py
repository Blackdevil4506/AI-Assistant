import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS

import asyncio
from unittest.mock import AsyncMock, MagicMock

from jarvis.agent.cognitive_stream import CognitiveStreamSession
from jarvis.agent.cognitive_stream import StreamEventType


async def main():
    bus = MagicMock()
    bus.emit = AsyncMock()
    session = CognitiveStreamSession(turn_id="t1", bus=bus)
    await session.emit_ack("Right away, sir.")
    await session.process_response_string("Hello there. This is a test.")

    accepted = 0
    async for ev in session:
        ok = ev.event_type in (
            StreamEventType.ACKNOWLEDGMENT,
            StreamEventType.SENTENCE,
            StreamEventType.MILESTONE,
        )
        if ok:
            accepted += 1
        print(f"event_type={ev.event_type!r} cls={type(ev.event_type).__name__} accepted={ok} text={ev.text!r}")
    print(f"TOTAL_ACCEPTED={accepted}")


if __name__ == "__main__":
    asyncio.run(main())
