import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root.parent))

from dotenv import load_dotenv
load_dotenv(repo_root / ".env", override=False)

from jarvis.core.events import EventBus
from jarvis.core.config import get_config
from jarvis.core.agent_config import get_agent_config
from jarvis.agent.core import AgentCore
from jarvis.agent.ai.router import AIRouter
from jarvis.agent.llm import GroqLLM
from jarvis.runtime.proactivity import ProactivityEngine
from jarvis.voice.pipeline import VoicePipeline, PipelineState


def ts():
    return f"{time.monotonic():.3f}"


async def main():
    bus = EventBus()
    cfg = get_config()
    agent_cfg = get_agent_config()

    events_log = []

    def log(msg):
        line = f"[{ts()}] {msg}"
        events_log.append(line)
        print(line)

    # Log mission.completed
    @bus.on("mission.completed")
    async def _on_mc(mission_id="", objective="", **_):
        log(f"EVENT mission.completed | objective={objective!r}")

    # Log pipeline.state
    @bus.on("pipeline.state")
    async def _on_ps(state="", **_):
        log(f"PIPELINE_STATE -> {state}")

    # Build real AgentCore
    agent = AgentCore(cfg=agent_cfg, bus=bus)

    # Wrap AIRouter.generate
    if agent._router is not None:
        orig_router_gen = agent._router.generate
        async def _wrapped_router_gen(req, *args, **kwargs):
            tools = getattr(req.ai_request, "tools", None)
            log(f"AIRouter.generate | tools_attached={bool(tools)} count={len(tools) if tools else 0}")
            resp = await orig_router_gen(req, *args, **kwargs)
            log(f"AIRouter.generate DONE | provider={getattr(resp, 'provider', 'unknown')}")
            return resp
        agent._router.generate = _wrapped_router_gen

    # Wrap GroqLLM.complete if present
    if hasattr(agent, "_llm") and hasattr(agent._llm, "complete"):
        orig_groq_complete = agent._llm.complete
        async def _wrapped_groq_complete(*args, **kwargs):
            tools = kwargs.get("tools")
            log(f"GroqLLM.complete | tools_attached={bool(tools)}")
            return await orig_groq_complete(*args, **kwargs)
        agent._llm.complete = _wrapped_groq_complete

    # Build VoicePipeline with stubbed audio/wake/stt/tts
    stub_stt = SimpleNamespace(transcribe=lambda *a, **kw: None)
    stub_tts = SimpleNamespace(synthesize=lambda *a, **kw: b"")
    stub_wake = SimpleNamespace(start=lambda *a, **kw: None, stop=lambda: None)

    vp = VoicePipeline(
        cfg=cfg,
        bus=bus,
    )
    vp._response_handler = agent.handle
    vp._playback = SimpleNamespace(is_playing=False, stop=lambda: None, play_stream=lambda *a, **kw: None)

    async def _stub_do_speak(text: str):
        log(f"TTS_SPEAK (state={vp._ctx.state.value}) | text={text!r}")
        vp._enter_follow_up_or_idle()

    vp._do_speak = _stub_do_speak

    # Wire ProactivityEngine
    pro = ProactivityEngine(bus=bus, voice_pipeline=vp)
    await pro.start()

    transcripts = [
        "I'm happy.",
        "Tell me a fun fact about Chennai.",
        "What time is it?",
    ]

    for t in transcripts:
        log(f"=== INJECT TRANSCRIPT: {t!r} ===")
        await vp._do_thinking(t)
        await asyncio.sleep(0.2)

    await pro.stop()


if __name__ == "__main__":
    asyncio.run(main())
