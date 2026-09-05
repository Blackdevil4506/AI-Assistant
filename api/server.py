"""
jarvis/api/server.py
────────────────────
FastAPI application factory.

Creates the app, wires up all middleware, routes, and the voice pipeline,
and exposes a run() entrypoint for uvicorn.

Usage:
    # From project root:
    python -m jarvis.api.server

    # Or via uvicorn directly:
    uvicorn jarvis.api.server:app --host 0.0.0.0 --port 8765 --reload

Architecture notes:
  • VoicePipeline starts in a background asyncio task during lifespan startup.
  • WSHub attaches to the global EventBus — every bus event is broadcast to
    all connected WS clients automatically.
  • app.state holds shared mutable objects (pipeline, hub, cfg) so routes
    can reach them via request.app.state without global imports.
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Callable

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from jarvis.api.routes.system import router as system_router
from jarvis.api.routes.voice import router as voice_router
from jarvis.api.ws_hub import hub
from jarvis.core.api_config import get_api_config
from jarvis.core.config import get_config
from jarvis.core.events import bus

logger = logging.getLogger(__name__)


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan manager — startup and shutdown logic.

    Startup:
      1. Load voice + API config.
      2. Attach WSHub to EventBus (all events → all WS clients).
      3. Construct VoicePipeline with a stub agent (replace with real one).
      4. Start pipeline as a background task.

    Shutdown:
      1. Cancel the pipeline task.
      2. Stop the microphone stream and release models.
    """
    from jarvis.voice.pipeline import VoicePipeline

    voice_cfg = get_config()
    api_cfg   = get_api_config()

    # Attach hub to bus before pipeline starts so no events are missed
    hub._heartbeat_s = api_cfg.ws_heartbeat_s
    hub._max         = api_cfg.ws_max_clients
    hub.attach_to_bus(bus)

    # Build agent core (real LLM + tools — replaces the stub)
    from jarvis.agent.core import AgentCore
    from jarvis.core.agent_config import get_agent_config

    agent_cfg = get_agent_config()

    # Try initializing memory if not already provided
    memory = None
    try:
        from jarvis.memory.manager import MemoryManager, _default_store_dir
        from jarvis.memory.embeddings.gemini import GeminiEmbeddingProvider
        from jarvis.memory.adapters.chroma import ChromaLongTermAdapter
        embed_provider = GeminiEmbeddingProvider()
        store_dir = _default_store_dir() / "chroma"
        long_term = ChromaLongTermAdapter(store_dir=store_dir, embedding_provider=embed_provider)
        memory = MemoryManager(long_term=long_term)
    except Exception as exc:
        logger.debug(f"MemoryManager optional init in server lifespan: {exc}")

    agent = AgentCore(agent_cfg, bus, memory=memory)

    # Store agent on app.state so routes can reach memory and relay confirmations
    app.state.agent = agent

    # Build pipeline and wire in agent
    pipeline = VoicePipeline(voice_cfg, bus)
    pipeline.set_response_handler(agent.handle)

    # Store shared state
    app.state.pipeline      = pipeline
    app.state.pipeline_task = None
    app.state.hub           = hub
    app.state.voice_cfg     = voice_cfg
    app.state.api_cfg       = api_cfg
    app.state.start_time    = time.time()

    # Start pipeline in background
    app.state.pipeline_task = asyncio.create_task(
        pipeline.start(),
        name="voice_pipeline",
    )

    # Background periodic system hardware stats broadcaster for Desktop HUD
    async def _metrics_broadcaster():
        import psutil
        while True:
            await asyncio.sleep(4.0)
            if hub.client_count > 0:
                try:
                    mem = psutil.virtual_memory()
                    batt = psutil.sensors_battery()
                    stats = {
                        "ram": {
                            "total_gb": round(mem.total / (1024 ** 3), 2),
                            "used_gb":  round(mem.used / (1024 ** 3), 2),
                            "percent":  float(mem.percent),
                        },
                        "battery": {
                            "percent":       float(batt.percent) if batt else None,
                            "power_plugged": bool(batt.power_plugged) if batt else True,
                            "has_battery":   batt is not None,
                        },
                        "cpu_percent": float(psutil.cpu_percent(interval=None)),
                        "mode": pipeline.state.value if hasattr(pipeline, "state") else "idle",
                        "timestamp": time.time(),
                    }
                    await bus.emit("system.stats", **stats)
                except Exception as exc:
                    logger.debug(f"Metrics broadcast error: {exc}")

    metrics_task = asyncio.create_task(_metrics_broadcaster(), name="metrics_broadcaster")

    logger.info(
        f"JARVIS server started  |  "
        f"http://{api_cfg.host}:{api_cfg.port}  |  "
        f"ws://{api_cfg.host}:{api_cfg.port}/ws"
    )

    yield  # ─── server is live ───

    logger.info("JARVIS server shutting down…")
    metrics_task.cancel()
    try:
        await metrics_task
    except asyncio.CancelledError:
        pass

    if app.state.pipeline_task and not app.state.pipeline_task.done():
        app.state.pipeline_task.cancel()
        try:
            await app.state.pipeline_task
        except asyncio.CancelledError:
            pass
    await pipeline.stop()
    logger.info("JARVIS server stopped cleanly")



# ── Stub agent (replaced by real agent in production) ─────────────────────────

async def _stub_agent(text: str) -> str:
    """
    Placeholder agent — echoes the command.
    Replace this by wiring up the real Agent Core:

        from jarvis.agent.core import AgentCore
        agent = AgentCore(cfg, bus, memory)
        pipeline.set_response_handler(agent.handle)
    """
    return f"Understood. You said: {text}. The agent core is not yet connected, sir."


# ── App factory ───────────────────────────────────────────────────────────────

def create_app() -> FastAPI:
    api_cfg = get_api_config()

    app = FastAPI(
        title       = "JARVIS",
        description = "Just A Rather Very Intelligent System — voice assistant API",
        version     = "0.1.0",
        docs_url    = "/docs",
        redoc_url   = "/redoc",
        lifespan    = lifespan,
    )

    # ── CORS ──────────────────────────────────────────────────────────────────
    app.add_middleware(
        CORSMiddleware,
        allow_origins     = api_cfg.cors_origins,
        allow_credentials = True,
        allow_methods     = ["*"],
        allow_headers     = ["*"],
    )

    # ── Request timing + logging ──────────────────────────────────────────────
    @app.middleware("http")
    async def _log_requests(request: Request, call_next: Callable) -> Response:
        t0       = time.monotonic()
        response = await call_next(request)
        ms       = round((time.monotonic() - t0) * 1000, 1)
        logger.debug(
            f"{request.method} {request.url.path}  "
            f"→ {response.status_code}  [{ms}ms]"
        )
        return response

    # ── Global exception handler ──────────────────────────────────────────────
    @app.exception_handler(Exception)
    async def _global_exc(request: Request, exc: Exception):
        logger.error(f"Unhandled exception on {request.url.path}: {exc}", exc_info=True)
        return JSONResponse(
            status_code = 500,
            content     = {"ok": False, "message": str(exc), "code": "internal_error"},
        )

    # ── Routes ────────────────────────────────────────────────────────────────
    app.include_router(system_router)
    app.include_router(voice_router)

    # Root redirect to docs
    @app.get("/", include_in_schema=False)
    async def root():
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/docs")

    return app


# ── Singleton app instance ────────────────────────────────────────────────────
app = create_app()


# ── Entrypoint ────────────────────────────────────────────────────────────────

def run():
    """Run the JARVIS API server with uvicorn."""
    import logging as _logging
    api_cfg = get_api_config()

    _logging.basicConfig(
        level  = api_cfg.log_level.upper(),
        format = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt = "%H:%M:%S",
    )

    uvicorn.run(
        "jarvis.api.server:app",
        host      = api_cfg.host,
        port      = api_cfg.port,
        log_level = api_cfg.log_level.lower(),
        reload    = api_cfg.reload,
        ws_ping_interval  = api_cfg.ws_heartbeat_s,
        ws_ping_timeout   = api_cfg.ws_heartbeat_s * 2,
    )


if __name__ == "__main__":
    run()
