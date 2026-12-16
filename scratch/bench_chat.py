import asyncio
import logging
import sys
import time
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))
import JARVIS  # noqa: F401

from dotenv import load_dotenv
load_dotenv(".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

from jarvis.agent.core import AgentCore
from jarvis.core.agent_config import get_agent_config
from jarvis.core.events import bus
from jarvis.reasoning import ReasoningEngine
from jarvis.memory.manager import MemoryManager


async def main():
    mem = MemoryManager()
    reasoning = ReasoningEngine(memory=mem)
    agent = AgentCore(cfg=get_agent_config(), bus=bus, memory=mem, reasoning=reasoning)

    for i in range(1, 4):
        t0 = time.perf_counter()
        resp = await agent.handle("hey")
        dt = (time.perf_counter() - t0) * 1000
        print(f"RUN {i}: {dt:.0f}ms -> {resp!r}")


if __name__ == "__main__":
    asyncio.run(main())
