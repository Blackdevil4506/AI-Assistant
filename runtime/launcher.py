"""
jarvis/runtime/launcher.py
"""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from typing import Any, List, Optional

from jarvis.runtime.lifecycle     import HealthReport, ServiceModule, ServicePhase
from jarvis.runtime.service_manager import ServiceManager
from jarvis.runtime.health        import HealthMonitor
from jarvis.runtime.logger        import setup_logging
from jarvis.core.events           import bus

logger = logging.getLogger(__name__)


# ── Service adapters ──────────────────────────────────────────────────────────

class EventBusService(ServiceModule):
    name       = "event_bus"
    depends_on: List[str] = []

    def __init__(self, event_bus) -> None:
        self._bus = event_bus

    async def start(self) -> None:
        logger.debug("EventBus ready.")

    async def stop(self) -> None:
        pass

    async def health(self) -> HealthReport:
        return HealthReport(name=self.name, phase=ServicePhase.RUNNING, healthy=True,
                            message=f"handlers={len(self._bus.all_events())}")


class AgentCoreService(ServiceModule):
    name       = "agent_core"
    depends_on = ["event_bus", "memory_layer", "ai_provider", "reasoning_engine"]

    def __init__(self, agent) -> None:
        self._agent = agent

    async def start(self) -> None:
        logger.debug("AgentCore ready.")

    async def stop(self) -> None:
        try:
            self._agent.clear_history()
        except Exception as exc:
            logger.warning(f"AgentCore stop: {exc}")

    async def health(self) -> HealthReport:
        try:
            s = self._agent.status()
            return HealthReport(name=self.name, phase=ServicePhase.RUNNING, healthy=True,
                                message=f"llm={s.get('llm','?')} tools={s.get('tools_count','?')}",
                                details=s)
        except Exception as exc:
            return HealthReport(name=self.name, phase=ServicePhase.ERROR,
                                healthy=False, message=str(exc))


class AIProviderService(ServiceModule):
    name       = "ai_provider"
    depends_on = ["event_bus"]

    def __init__(self, registry, health, quota, metrics, router) -> None:
        self._registry = registry
        self._health = health
        self._quota = quota
        self._metrics = metrics
        self._router = router

    async def start(self) -> None:
        await self._health.start()

    async def stop(self) -> None:
        await self._health.stop()

    async def health(self) -> HealthReport:
        try:
            h = self._health.summary()
            return HealthReport(name=self.name, phase=ServicePhase.RUNNING, healthy=True, details=h)
        except Exception as exc:
            return HealthReport(name=self.name, phase=ServicePhase.ERROR,
                                healthy=False, message=str(exc))


class VoicePipelineService(ServiceModule):
    name       = "voice_pipeline"
    depends_on = ["event_bus", "agent_core"]

    def __init__(self, pipeline) -> None:
        self._pipeline = pipeline
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._pipeline.start(), name="voice_pipeline")
        await asyncio.sleep(0.3)

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await asyncio.wait_for(self._task, timeout=3.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        try:
            await self._pipeline.stop()
        except Exception as exc:
            logger.warning(f"VoicePipeline stop: {exc}")

    async def health(self) -> HealthReport:
        try:
            state   = self._pipeline.state.value
            healthy = state != "error"
            return HealthReport(name=self.name,
                                phase=ServicePhase.RUNNING if healthy else ServicePhase.ERROR,
                                healthy=healthy,
                                message=f"state={state}",
                                details=self._pipeline.status_dict())
        except Exception as exc:
            return HealthReport(name=self.name, phase=ServicePhase.ERROR,
                                healthy=False, message=str(exc))


class APIServerService(ServiceModule):
    name       = "api_server"
    depends_on = ["event_bus", "agent_core", "voice_pipeline"]

    def __init__(self, app, host: str, port: int) -> None:
        self._app    = app
        self._host   = host
        self._port   = port
        self._server = None
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        import uvicorn
        cfg = uvicorn.Config(app=self._app, host=self._host, port=self._port,
                             log_level="warning", access_log=False)
        self._server = uvicorn.Server(cfg)
        self._task   = asyncio.create_task(self._server.serve(), name="api_server")
        deadline = asyncio.get_event_loop().time() + 8.0
        while not self._server.started:
            if asyncio.get_event_loop().time() > deadline:
                raise RuntimeError("uvicorn did not start within 8 s")
            await asyncio.sleep(0.1)
        logger.info(f"API server online — http://{self._host}:{self._port}")

    async def stop(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._task and not self._task.done():
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass

    async def health(self) -> HealthReport:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=2.0) as c:
                r = await c.get(f"http://127.0.0.1:{self._port}/api/health")
            ok = r.status_code == 200
        except Exception:
            ok = False
        return HealthReport(name=self.name,
                            phase=ServicePhase.RUNNING if ok else ServicePhase.ERROR,
                            healthy=ok)


# ── Launcher ──────────────────────────────────────────────────────────────────

class JARVISLauncher:
    """
    Central runtime coordinator.

    Extends with future modules:
        launcher = JARVISLauncher()
        launcher.register_extra(VisionAgentService(vision))
        launcher.run()
    """

    def __init__(self) -> None:
        self._sm:       ServiceManager  = ServiceManager(bus)
        self._health:   HealthMonitor   = HealthMonitor(self._sm, bus)
        self._extras:   List[ServiceModule] = []
        self._shutdown: asyncio.Event   = asyncio.Event()
        self._pipeline  = None
        self._agent     = None
        self._app       = None

    def register_extra(self, module: ServiceModule) -> None:
        self._extras.append(module)

    def run(self) -> None:
        self._configure_logging()
        logger.info("=" * 60)
        logger.info("  J.A.R.V.I.S  —  Starting up")
        logger.info("=" * 60)
        try:
            asyncio.run(self._run_async())
        except KeyboardInterrupt:
            pass
        logger.info("JARVIS shut down cleanly.")

    @staticmethod
    def _configure_logging() -> None:
        try:
            from jarvis.core.api_config import get_api_config
            level = get_api_config().log_level.upper()
        except Exception:
            level = "INFO"
        setup_logging(log_level=level, log_to_file=True)

    async def _run_async(self) -> None:
        await self._build()
        await self._sm.start_all()
        await self._health.start()
        self._install_signal_handlers()
        logger.info("JARVIS fully online.")
        await self._shutdown.wait()
        logger.info("Shutdown signal received.")
        await self._health.stop()
        await self._sm.stop_all()

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self._shutdown.set)
            except (NotImplementedError, OSError):
                pass

    async def _build(self) -> None:
        logger.info("Building JARVIS modules…")

        from jarvis.core.config       import get_config
        from jarvis.core.agent_config import get_agent_config
        from jarvis.core.api_config   import get_api_config

        voice_cfg = get_config()
        agent_cfg = get_agent_config()
        api_cfg   = get_api_config()

        # ── Memory layer ──────────────────────────────────────────────────────
        from jarvis.memory.manager import MemoryManager, MemoryLayerService, _default_store_dir
        from jarvis.memory.embeddings.gemini import GeminiEmbeddingProvider
        from jarvis.memory.adapters.chroma import ChromaLongTermAdapter
        
        embed_provider = GeminiEmbeddingProvider()
        store_dir = _default_store_dir() / "chroma"
        long_term = ChromaLongTermAdapter(store_dir=store_dir, embedding_provider=embed_provider)
        
        memory = MemoryManager(long_term=long_term)

        # ── AI Provider Layer ─────────────────────────────────────────────────
        from jarvis.agent.ai.registry import ProviderRegistry
        from jarvis.agent.ai.metrics import MetricsCollector
        from jarvis.agent.ai.quota_manager import QuotaManager
        from jarvis.agent.ai.health_monitor import HealthMonitor as AIHealthMonitor
        from jarvis.agent.ai.router import AIRouter
        from jarvis.agent.ai.providers.gemini import GeminiProvider

        registry = ProviderRegistry()
        registry.register(GeminiProvider(default_model=agent_cfg.gemini_model))
        
        ai_metrics = MetricsCollector()
        ai_quota = QuotaManager()
        ai_health = AIHealthMonitor(bus=bus)
        
        for p in registry.list():
            ai_health.register_provider(p)
            
        ai_router = AIRouter(
            registry=registry,
            quota_manager=ai_quota,
            health_monitor=ai_health,
            metrics=ai_metrics,
            bus=bus
        )
        ai_service = AIProviderService(registry, ai_health, ai_quota, ai_metrics, ai_router)

        # ── Agent (constructed first so its dispatcher/LLM exist for
        #    ReasoningEngine's tool_call/llm_call/confirm adapters) ────────────
        from jarvis.agent.core import AgentCore
        self._agent = AgentCore(agent_cfg, bus, memory=memory, router=ai_router)

        # ── Perception Layer (Situational Awareness Coordinator) ─────────────
        from jarvis.agent.perception import SituationalAwarenessCoordinator
        situational_coord = SituationalAwarenessCoordinator(bus=bus)

        # ── Adaptive Context Synthesizer (Phase 10.2.17) ──────────────────────
        from jarvis.reasoning import AdaptiveContextSynthesizer
        from jarvis.core.missions import mission_store
        context_synth = AdaptiveContextSynthesizer(
            situational_coordinator = situational_coord,
            mission_store           = mission_store,
        )

        # ── Reasoning engine (wired to the agent's own dispatcher and LLM —
        #    ToolDispatcher is never bypassed; no second LLM client is made) ───
        from jarvis.reasoning import ReasoningEngine, ReasoningEngineService
        reasoning = ReasoningEngine(
            memory                  = memory,
            bus                     = bus,
            llm_call                = self._agent.llm_call,
            tool_call               = self._agent.execute_tool,
            confirm                 = self._agent.confirm,
            situational_coordinator = situational_coord,
            context_synthesizer     = context_synth,
        )
        self._agent.set_reasoning(reasoning)

        # ── Voice pipeline ────────────────────────────────────────────────────
        from jarvis.voice.pipeline import VoicePipeline
        self._pipeline = VoicePipeline(voice_cfg, bus)
        self._pipeline.set_response_handler(self._agent.handle)

        # ── FastAPI app ───────────────────────────────────────────────────────
        from jarvis.api.server  import create_app
        from jarvis.api.ws_hub  import hub as ws_hub
        self._app = create_app(pipeline=self._pipeline, agent=self._agent)
        self._app.state.pipeline  = self._pipeline
        self._app.state.agent     = self._agent
        self._app.state.hub       = ws_hub
        self._app.state.voice_cfg = voice_cfg
        self._app.state.api_cfg   = api_cfg
        ws_hub.attach_to_bus(bus)

        # ── Register services in dependency order ─────────────────────────────
        self._sm.register(EventBusService(bus))
        self._sm.register(MemoryLayerService(memory))            # depends_on: event_bus
        self._sm.register(situational_coord)                     # depends_on: event_bus
        self._sm.register(ai_service)                            # depends_on: event_bus
        self._sm.register(ReasoningEngineService(reasoning))     # depends_on: event_bus, memory_layer
        self._sm.register(AgentCoreService(self._agent))         # depends_on: event_bus, memory_layer, ai_provider,
        self._sm.register(VoicePipelineService(self._pipeline))  #             reasoning_engine
        self._sm.register(APIServerService(                      # depends_on: event_bus, agent_core,
            app=self._app, host=api_cfg.host, port=api_cfg.port  #             voice_pipeline
        ))

        # ── Phase 7 & 8 Supervisors & Providers ───────────────────────────────
        from jarvis.runtime.system_health import SystemHealthSupervisor
        from jarvis.runtime.activity_supervisor import PersonalActivitySupervisor, WindowsNotificationProvider
        from jarvis.runtime.proactivity import ProactivityEngine
        from jarvis.runtime.security_copilot import SecurityCoPilot
        from jarvis.runtime.communications import GmailProvider, OutlookProvider, WhatsAppProvider, TelegramProvider, DiscordProvider
        from jarvis.runtime.media import SpotifyProvider, YouTubeProvider
        from jarvis.runtime.scheduler import PersistentScheduler

        health_sup = SystemHealthSupervisor(bus)
        self._sm.register(health_sup)

        activity_sup = PersonalActivitySupervisor(bus)
        activity_sup.register_provider(WindowsNotificationProvider())
        activity_sup.register_provider(GmailProvider())
        activity_sup.register_provider(OutlookProvider())
        activity_sup.register_provider(WhatsAppProvider())
        activity_sup.register_provider(TelegramProvider())
        activity_sup.register_provider(DiscordProvider())
        activity_sup.register_provider(SpotifyProvider())
        activity_sup.register_provider(YouTubeProvider())
        self._sm.register(activity_sup)

        proactivity = ProactivityEngine(bus, voice_pipeline=self._pipeline)
        self._sm.register(proactivity)

        scheduler = PersistentScheduler(bus)
        self._sm.register(scheduler)

        from jarvis.runtime.daily_rhythm import DailyRhythmManager
        daily_rhythm = DailyRhythmManager(bus, proactivity_engine=proactivity)
        proactivity.attach_daily_rhythm(daily_rhythm)
        self._sm.register(daily_rhythm)

        # ── Phase 10.2.13 Level-4 Mission Recovery Manager ────────────────────
        from jarvis.runtime.mission_recovery import MissionRecoveryManager
        from jarvis.core.missions import mission_store
        recovery_manager = MissionRecoveryManager(
            bus                 = bus,
            mission_store       = mission_store,
            planner             = reasoning.planner if hasattr(reasoning, "planner") else None,
            executor            = reasoning.executor if hasattr(reasoning, "executor") else None,
            proactivity         = proactivity,
            activity_supervisor = activity_sup,
        )
        self._sm.register(recovery_manager)

        # ── Phase 10.2.20 Desktop HUD Service & Dual-Mode Presence ────────────
        from jarvis.ui.hud_service import DesktopHUDService
        from jarvis.ui.presence import presence_manager
        # Attach bus to singleton presence_manager
        presence_manager._bus = bus

        # Determine headless mode from config or CLI args
        hud_headless = getattr(voice_cfg, "hud_headless", False) or "--headless" in sys.argv
        hud_enabled = getattr(voice_cfg, "hud_enabled", True) and not hud_headless
        hud_service = DesktopHUDService(
            bus=bus,
            enabled=hud_enabled,
            headless=hud_headless,
        )
        self._sm.register(hud_service)

        for extra in self._extras:
            self._sm.register(extra)
            logger.info(f"Extra service registered: {extra.name}")

        # Update global service registry
        for s_name, s_mod in self._sm.services.items():
            register_service(s_name, s_mod)

        logger.info(f"Build complete — {len(self._sm.services)} services registered.")


# ── Global Service Accessor ───────────────────────────────────────────────────

_GLOBAL_SERVICES: dict[str, Any] = {}

def register_service(name: str, instance: Any) -> None:
    _GLOBAL_SERVICES[name] = instance

def get_service(name: str) -> Optional[Any]:
    return _GLOBAL_SERVICES.get(name)
