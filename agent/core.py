"""
jarvis/agent/core.py
─────────────────────
AgentCore — the main JARVIS reasoning engine.

Responsibilities:
  • Receive transcribed text from VoicePipeline.handle()
  • Build and maintain a rolling conversation history.
  • Build the JARVIS system prompt with live context.
  • Run the agentic loop: LLM → tool calls → tool results → LLM → ... → final answer.
  • Return the final spoken text to VoicePipeline for TTS.
  • Emit agent events to the EventBus (tool calls, responses, errors).

Wiring into the server:
    from jarvis.agent.core import AgentCore
    from jarvis.core.agent_config import get_agent_config

    agent = AgentCore(get_agent_config(), bus)
    pipeline.set_response_handler(agent.handle)
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Any, Set

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager
    from jarvis.reasoning import ReasoningEngine
    from jarvis.agent.ai.provider import ProviderCapability

from jarvis.agent.dispatcher import ToolDispatcher
from jarvis.agent.llm import LLMResponse, build_llm
from jarvis.agent.prompt import build_system_prompt
from jarvis.agent.tools.registry import get_schemas
from jarvis.core.agent_config import AgentConfig

# Import all tool modules so their @tool decorators fire and populate the registry
import jarvis.agent.tools.system  # noqa: F401
import jarvis.agent.tools.files   # noqa: F401
import jarvis.agent.tools.web     # noqa: F401

logger = logging.getLogger(__name__)


class AgentCore:
    """
    JARVIS agent core — orchestrates LLM reasoning and tool execution.

    Usage (from server.py lifespan):
        agent = AgentCore(get_agent_config(), bus)
        pipeline.set_response_handler(agent.handle)
    """

    def __init__(
        self,
        cfg:       AgentConfig,
        bus,
        memory:    "Optional[MemoryManager]"   = None,
        reasoning: "Optional[ReasoningEngine]" = None,
        router:    Any = None,
    ) -> None:
        self._cfg        = cfg
        self._bus        = bus
        self._memory     = memory
        self._reasoning  = reasoning
        self._router     = router
        self._llm_status = "AVAILABLE"
        try:
            self._llm = build_llm(cfg, bus=bus)
            if router:
                self._llm_status = "ROUTER_MANAGED"
        except Exception as exc:
            self._llm = None
            self._llm_status = f"UNCONFIGURED: {exc}"
            if bus and hasattr(bus, "emit"):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(bus.emit("agent.llm_unavailable", reason=str(exc)))
                except RuntimeError:
                    pass
        self._dispatcher = ToolDispatcher(bus, confirm_timeout_s=cfg.confirm_timeout_s)
        self._turn_tools: List[str] = []

        # Confirmation waiters for ReasoningEngine-triggered confirmations.
        # Separate from ToolDispatcher's internal pending dict — additive,
        # does not bypass or alter ToolDispatcher's own confirmation flow.
        self._reasoning_confirmations:     Dict[str, asyncio.Event] = {}
        self._reasoning_confirm_results:   Dict[str, bool]          = {}

        # Configure security settings into tool modules
        from jarvis.agent.tools.files import configure_allowed_dirs
        from jarvis.agent.tools.web import configure_blocked_patterns
        from jarvis.agent.tools.memory import configure_memory_tools

        configure_allowed_dirs(cfg.allowed_dirs)
        configure_blocked_patterns(cfg.blocked_cmd_patterns)
        
        if self._memory:
            configure_memory_tools(self._memory)

        # Subscribe to confirmation-resolve events from the WS route
        @bus.on("agent.confirm_resolve")
        def _on_confirm_resolve(action_id: str = "", confirmed: bool = False, **_):
            self._dispatcher.resolve_confirmation(action_id, confirmed)
            event = self._reasoning_confirmations.get(action_id)
            if event:
                self._reasoning_confirm_results[action_id] = confirmed
                event.set()

        # Fallback conversation history used when no MemoryManager is injected
        self._history: List[Dict] = []

        # Phase 10.2.19 Streaming Voice-to-Reasoning Architecture
        from jarvis.agent.turn_state import ConversationTurnState
        from jarvis.reasoning.turn_classifier import TurnClassifier
        from jarvis.agent.acknowledgments import AcknowledgmentPolicy
        from jarvis.agent.ttfa_metrics import TTFATracker

        self._turn_state = ConversationTurnState()
        self._turn_classifier = TurnClassifier(follow_up_dwell_s=getattr(cfg, "follow_up_dwell_s", 8.0))
        self._ack_policy = AcknowledgmentPolicy()
        self._ttfa_tracker = TTFATracker(bus=bus)
        self._active_cognitive_stream = None

        logger.info(
            f"AgentCore ready | llm={type(self._llm).__name__} "
            f"tools={len(get_schemas())} max_tool_turns={cfg.max_tool_turns} "
            f"memory={'yes' if memory else 'no'} "
            f"reasoning={'yes' if reasoning else 'no'}"
        )

    # ── ReasoningEngine wiring ─────────────────────────────────────────────────

    def set_reasoning(self, reasoning: "ReasoningEngine") -> None:
        """
        Post-construction injection point.
        Used by the launcher when ReasoningEngine's own callables (tool_call,
        llm_call, confirm) must be wired to this AgentCore's dispatcher/LLM,
        which only exist once AgentCore.__init__ has already run.
        """
        self._reasoning = reasoning
        logger.info("ReasoningEngine attached to AgentCore.")

    @property
    def llm_status(self) -> str:
        """Return diagnostic status string of LLM engine."""
        return self._llm_status

    @property
    def is_llm_available(self) -> bool:
        """Return True if an LLM client or router is active."""
        return self._llm is not None or self._router is not None

    @property
    def memory(self) -> "Optional[MemoryManager]":
        """Return the attached MemoryManager, or None if unconfigured."""
        return self._memory

    @property
    def turn_state(self) -> "ConversationTurnState":
        """Return the ephemeral turn state for this AgentCore session."""
        return self._turn_state

    async def execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> "ToolResult":

        """
        Public passthrough to ToolDispatcher.execute — the exact signature
        ReasoningEngine's ToolCallable expects. ToolDispatcher itself is
        never bypassed; this is a one-line forwarding call.
        """
        return await self._dispatcher.execute(tool_name, arguments)

    async def llm_call(
        self,
        prompt: str,
        capabilities: Optional[Set["ProviderCapability"]] = None,
        images: Optional[List[Any]] = None,
    ) -> str:
        """
        Single-prompt LLM adapter matching ReasoningEngine's LLMCallable
        signature. Wraps the same LLM client AgentCore already uses for
        the legacy agentic loop — no second LLM client is created.
        Includes conversation history and system prompt so conversational steps
        possess full dynamic reasoning context.
        """
        from jarvis.agent.prompt import build_system_prompt

        if self._memory:
            try:
                ctx = await self._memory.get_context(prompt)
                memory_ctx_str = ctx.to_prompt_block() if not ctx.is_empty() else None
                user_msg = {"role": "user", "content": prompt}
                if images:
                    user_msg["images"] = images
                messages_tail = ctx.recent_turns + [user_msg]
            except Exception:
                memory_ctx_str = None
                user_msg = {"role": "user", "content": prompt}
                if images:
                    user_msg["images"] = images
                messages_tail = [user_msg]
        else:
            memory_ctx_str = None
            user_msg = {"role": "user", "content": prompt}
            if images:
                user_msg["images"] = images
            messages_tail = self._history + [user_msg]

        system_prompt = await build_system_prompt(
            user_name   = self._cfg.user_name,
            user_domain = self._cfg.user_domain,
            memory_ctx  = memory_ctx_str,
        )
        full_messages = [{"role": "system", "content": system_prompt}] + messages_tail

        if self._router:
            from jarvis.agent.ai.provider import AIRequest, AIMessage
            from jarvis.agent.ai.router import RoutingRequest, RoutingStrategy
            from jarvis.agent.ai.provider import ProviderCapability

            ai_messages = [
                AIMessage(role=m["role"], content=m.get("content", ""), images=m.get("images"))
                for m in full_messages
            ]

            req = AIRequest(
                messages=ai_messages,
                max_tokens=self._cfg.max_tokens,
                temperature=self._cfg.temperature,
            )
            
            # Determine capabilities and preferences from config or defaults
            caps = set(capabilities or set())
            if images:
                caps.add(ProviderCapability.VISION)

            routing_req = RoutingRequest(
                ai_request=req,
                strategy=RoutingStrategy.BEST_AVAILABLE,
                preferred_provider=getattr(self._cfg, "provider", None),
                required_capabilities=caps,
            )
            try:
                response = await self._router.generate(routing_req)
                if response and response.text:
                    return response.text
            except Exception as exc:
                logger.warning(f"Router generate failed ({exc}) — falling back to primary LLM client.")

        if not self._llm:
            logger.warning("AgentCore.llm_call invoked with no active LLM or router.")
            return "Sir, my language generation systems are currently offline."

        try:
            response = await self._llm.complete(
                messages    = full_messages,
                tools       = None,
                max_tokens  = self._cfg.max_tokens,
                temperature = self._cfg.temperature,
            )
            return response.text or ""
        except TimeoutError:
            logger.warning("AgentCore.llm_call timed out.")
            return "Sir, the language generation request timed out."
        except Exception as exc:
            logger.error(f"AgentCore.llm_call error: {exc}", exc_info=True)
            self._llm_status = f"ERROR: {exc}"
            return "Sir, an error occurred while generating a response from the language model."


    async def confirm(self, message: str, action_id: str) -> bool:
        """
        Confirmation adapter matching ReasoningEngine's ConfirmCallable
        signature. PlanExecutor already emits 'agent.confirm_required' on
        the bus before calling this — this method only waits for the
        matching 'agent.confirm_resolve' event.
        """
        event = asyncio.Event()
        self._reasoning_confirmations[action_id] = event
        try:
            await asyncio.wait_for(event.wait(), timeout=self._cfg.confirm_timeout_s)
            return self._reasoning_confirm_results.pop(action_id, False)
        except asyncio.TimeoutError:
            return False
        finally:
            self._reasoning_confirmations.pop(action_id, None)

    # ── Public: called by VoicePipeline ───────────────────────────────────────

    async def handle(
        self,
        text: Optional[str] = None,
        *,
        images: Optional[List[Any]] = None,
        turn: Optional[Any] = None,
    ) -> str:
        """
        Main entry point — receives transcribed user text or multimodal input, returns spoken response.

        Called by VoicePipeline after every successful STT transcription.
        The return value is passed directly to the TTS engine.
        Backward-compatible: handle("Hello") works identically.
        """
        if turn is not None:
            if hasattr(turn, "text") and turn.text:
                text = turn.text
            if hasattr(turn, "images") and turn.images:
                images = list(turn.images)

        user_text = text or ""
        t0 = time.monotonic()
        tp0 = time.perf_counter()
        img_info = f" with {len(images)} image(s)" if images else ""
        logger.info(f"Agent received: '{user_text}'{img_info}")

        # Reset transient state to avoid contaminating subsequent turns
        self._turn_state.reset_for_new_turn()
        self._turn_tools = []
        turn_completed_normally = False

        # Connection Point 1 — notify memory layer that a new turn is starting (text only)
        t_mem_start = 0.0
        if self._memory:
            try:
                _tm0 = time.perf_counter()
                await self._memory.on_turn_start(user_text)
                t_mem_start = (time.perf_counter() - _tm0) * 1000
            except Exception as exc:
                logger.warning(f"Memory on_turn_start error: {exc}")

        await self._bus.emit("agent.thinking", text=user_text, has_images=bool(images))

        response = "I encountered an error processing that request, sir. Please try again."
        try:
            # Fast path for trivial greetings/thanks (no images): skip planner/tool_chain
            _norm = user_text.lower().strip().rstrip("!?.,")
            _TRIVIAL_REPLIES = {
                "hey": "At your service, sir.",
                "hi": "Hello, sir. How can I assist you?",
                "hello": "Good to hear from you, sir. Ready when you are.",
                "hey jarvis": "Yes, sir?",
                "hi jarvis": "At your service, sir.",
                "hello jarvis": "Hello, sir. How may I help?",
                "thanks": "You're welcome, sir.",
                "thank you": "Anytime, sir.",
            }
            if not images and _norm in _TRIVIAL_REPLIES:
                response = _TRIVIAL_REPLIES[_norm]
            else:
                response = await self._run(user_text, images=images)
            turn_completed_normally = True
        except asyncio.CancelledError:
            response = "Request cancelled, sir."
            logger.info("AgentCore.handle cancelled — propagating cleanly.")
            raise
        except Exception as exc:
            logger.error(f"AgentCore.handle error: {exc}", exc_info=True)
            response = f"I encountered an error processing that request, sir: {exc}"
        finally:
            # Connection Point 3 — hand completed turn to memory layer (text only, raw images never stored)
            t_mem_end = 0.0
            if self._memory:
                try:
                    _tme0 = time.perf_counter()
                    await self._memory.on_turn_end(user_text, response, list(self._turn_tools))
                    t_mem_end = (time.perf_counter() - _tme0) * 1000
                except Exception as exc:
                    logger.warning(f"Memory on_turn_end error: {exc}")

            duration = time.monotonic() - t0
            total_ms = (time.perf_counter() - tp0) * 1000
            logger.info(
                f"[timing] mem_start={t_mem_start:.0f}ms | mem_end={t_mem_end:.0f}ms | agent_total={total_ms:.0f}ms"
            )
            logger.info(f"Agent responded in {duration:.2f}s: '{response[:100]}'")
            try:
                await self._bus.emit(
                    "agent.response",
                    text=response,
                    duration_s=duration,
                    success=turn_completed_normally,
                )
            except Exception:
                pass

            # Update ephemeral turn state and history
            self._turn_state.last_user_text = user_text
            self._turn_state.last_response = response
            self._turn_state.last_turn_ts = time.monotonic()
            self._turn_state.turn_count += 1

            if user_text:
                self._history.append({"role": "user", "content": user_text})
            if response:
                self._history.append({"role": "assistant", "content": response})
            self._trim_history()

            # Guaranteed terminal presence transition: never leave assistant stuck in THINKING
            try:
                from jarvis.ui.presence import presence_manager
                # Return presence safely to IDLE if no follow up is pending
                if not getattr(self, "_active_cognitive_stream", None):
                    await presence_manager.transition_to(
                        presence_manager.state.__class__.IDLE if hasattr(presence_manager, "state") else "IDLE",
                        trigger="turn_complete",
                    )
            except Exception:
                pass

        return response

    async def handle_stream(
        self,
        text: Optional[str] = None,
        *,
        images: Optional[List[Any]] = None,
        turn: Optional[Any] = None,
        transcript_ts: Optional[float] = None,
    ):
        """Streaming entry point yielding CognitiveStreamEvent objects.

        Preserves the canonical ReasoningEngine authority while progressively emitting
        deterministic acknowledgments, safe sentence-by-sentence responses, and verified milestones.
        """
        import uuid
        from jarvis.agent.cognitive_stream import CognitiveStreamSession
        from jarvis.reasoning.turn_classifier import TurnClassification

        if turn is not None:
            if hasattr(turn, "text") and turn.text:
                text = turn.text
            if hasattr(turn, "images") and turn.images:
                images = list(turn.images)

        user_text = text or ""
        t_final = transcript_ts or time.monotonic()
        turn_id = str(uuid.uuid4())

        # 1. Deterministic Turn Classification (Zero LLM)
        turn_res = self._turn_classifier.classify(user_text, self._turn_state)
        classification = turn_res.classification

        # 2. Start exact STT-finalization TTFA tracking
        ttfa_meas = self._ttfa_tracker.start_measurement(
            turn_id=turn_id,
            classification=classification,
            transcript_ts=t_final,
        )

        session = CognitiveStreamSession(
            turn_id=turn_id,
            bus=self._bus,
            ttfa_measurement=ttfa_meas,
            ttfa_tracker=self._ttfa_tracker,
        )
        self._active_cognitive_stream = session
        self._turn_state.active_stream_id = session.session_id
        self._turn_state.last_turn_id = turn_id

        # 3. Handle Interruption
        if classification == TurnClassification.INTERRUPTION:
            await self.cancel_active_stream(reason="user_interruption")
            await session.cancel("user_interruption")
            return session

        # 4. Handle Pending Confirmation Cancellation
        if classification == TurnClassification.CANCELLATION:
            if self._turn_state.pending_confirmation_id:
                self._dispatcher.resolve_confirmation(
                    self._turn_state.pending_confirmation_id, False
                )
                self._turn_state.clear_pending()
            if self._turn_state.active_plan_id and self._reasoning:
                try:
                    await self._reasoning.executor.cancel(self._turn_state.active_plan_id)
                except Exception:
                    pass
                self._turn_state.active_plan_id = None
            ack_cancel = self._ack_policy.get_acknowledgment(classification)
            if ack_cancel:
                self._ttfa_tracker.record_ack_emit(ttfa_meas)
                await session.emit_ack(ack_cancel)
            await session.complete(total_sentences=0)
            return session

        # 4b. Handle Modifier: cancel previous active plan if any
        if classification == TurnClassification.MODIFIER:
            if self._turn_state.active_plan_id and self._reasoning:
                try:
                    await self._reasoning.executor.cancel(self._turn_state.active_plan_id)
                except Exception:
                    pass
            self._turn_state.active_plan_id = None


        # 5. Deterministic Acknowledgment (Zero LLM)
        # Bypassed for conversational / direct Q&A queries to avoid artificial delay
        ack = self._ack_policy.get_acknowledgment(
            classification, intent_hint=self._turn_state.last_intent
        )
        if ack:
            self._ttfa_tracker.record_ack_emit(ttfa_meas)
            await session.emit_ack(ack)

        # 6. Subscribe to milestone events for safe progress voice narration
        @self._bus.on("reasoning.step_milestone")
        async def _on_step_milestone(plan_id: str = "", summary: str = "", **_):
            if session and not session.is_cancelled and summary:
                await session.emit_milestone(summary)

        # 7. Asynchronously process turn through canonical ReasoningEngine
        async def _run_cognitive_processing():
            t0 = time.monotonic()
            try:
                if self._memory:
                    await self._memory.on_turn_start(user_text)

                await self._bus.emit(
                    "agent.thinking",
                    text=user_text,
                    has_images=bool(images),
                    turn_id=turn_id,
                )

                # Route through canonical reasoning
                full_response = await self._run(user_text, images=images)

                self._turn_state.last_response = full_response
                self._turn_state.last_turn_ts = time.monotonic()
                self._turn_state.turn_count += 1

                # Segment and stream speakable sentences
                if not session.is_cancelled:
                    self._ttfa_tracker.record_response_emit(ttfa_meas)
                    await session.process_response_string(full_response)

                if self._memory:
                    await self._memory.on_turn_end(
                        user_text, full_response, list(self._turn_tools)
                    )

                duration = time.monotonic() - t0
                await self._bus.emit(
                    "agent.response",
                    text=full_response,
                    duration_s=duration,
                    turn_id=turn_id,
                )
                await self._ttfa_tracker.finalize(ttfa_meas)

            except asyncio.CancelledError:
                await session.cancel("task_cancelled")
            except Exception as exc:
                logger.error(f"Stream processing error: {exc}", exc_info=True)
                await session.fail(str(exc))
            finally:
                self._bus.off("reasoning.step_milestone", _on_step_milestone)
                if self._active_cognitive_stream is session:
                    self._active_cognitive_stream = None

        asyncio.create_task(_run_cognitive_processing(), name=f"CognitiveProcessing-{turn_id}")
        return session

    async def cancel_active_stream(self, reason: str = "barge_in") -> None:
        """Cancel active cognitive streaming and reasoning execution without orphan tasks."""
        if self._active_cognitive_stream:
            await self._active_cognitive_stream.cancel(reason=reason)
            self._active_cognitive_stream = None

        if self._turn_state.active_plan_id and self._reasoning:
            try:
                await self._reasoning.executor.cancel(self._turn_state.active_plan_id)
            except Exception as exc:
                logger.debug(f"Plan executor cancellation note: {exc}")
            self._turn_state.active_plan_id = None


    # ── Core reasoning loop ───────────────────────────────────────────────────

    async def _run(self, user_text: str, images: Optional[List[Any]] = None) -> str:
        """
        Build context and route turn through canonical ReasoningEngine.
        If ReasoningEngine is unavailable, uninitialized, or raises an error,
        fall back to safe degraded mode (informational only, zero tools permitted).
        """
        self._turn_tools = []

        if self._reasoning is not None:
            try:
                return await self._run_via_reasoning(user_text, images=images)
            except Exception as exc:
                logger.error(f"ReasoningEngine execution failed: {exc}", exc_info=True)
                return await self._run_degraded(user_text, images=images)

        return await self._run_degraded(user_text, images=images)

    async def _run_via_reasoning(self, user_text: str, images: Optional[List[Any]] = None) -> str:
        """
        Route the turn through ReasoningEngine. MemoryManager is consulted
        for context (never bypassed); ToolDispatcher is accessed only through
        PlanExecutor -> ToolDispatcher -> SecurityGate.
        """
        _tc0 = time.perf_counter()
        if self._memory:
            context = await self._memory.get_context(user_text)
        else:
            from jarvis.memory.types import MemoryContext
            context = MemoryContext()
        t_ctx_ms = (time.perf_counter() - _tc0) * 1000

        _tr0 = time.perf_counter()
        result = await self._reasoning.process(user_text, context, images=images)
        t_reason_ms = (time.perf_counter() - _tr0) * 1000
        logger.info(f"[timing] memory_retrieval={t_ctx_ms:.0f}ms | reasoning={t_reason_ms:.0f}ms")

        if result.execution and result.execution.tool_calls_made:
            self._turn_tools = list(result.execution.tool_calls_made)

        if result.requires_clarification:
            return result.clarification_prompt or result.response or (
                "Could you clarify that, sir?"
            )

        return result.response or "Understood, sir."

    async def _run_degraded(self, user_text: str, images: Optional[List[Any]] = None) -> str:
        """
        Safe Degraded Mode when ReasoningEngine is absent or faulted.
        Strictly zero tool calls permitted.
        Informational questions are answered purely via LLM.
        Any action or tool request is rejected fail-closed with the canonical response.
        """
        action_intent_categories = {
            "SYSTEM_CONTROL", "FILE_OPERATION", "AUTOMATION",
            "COMMUNICATION", "SCHEDULING", "CYBERSECURITY",
        }

        # Check intent to distinguish informational vs action request
        is_action_request = False
        action_keywords = (
            "open ", "launch ", "start ", "run ", "close ", "kill ",
            "delete ", "create ", "make ", "move ", "copy ", "rename ",
            "write ", "send ", "email ", "message ", "schedule ", "remind ",
            "automate ", "macro ", "scan ", "hack ", "reboot ", "shutdown "
        )
        lower_text = user_text.lower().strip()
        if any(lower_text.startswith(kw) or f" {kw}" in lower_text for kw in action_keywords):
            is_action_request = True
        else:
            try:
                from jarvis.reasoning.intent import IntentClassifier
                classifier = IntentClassifier()
                res = classifier._fast_path(user_text)
                if res and res.intent.value in action_intent_categories:
                    is_action_request = True
            except Exception:
                pass

        if is_action_request:
            return (
                "Sir, my advanced reasoning and execution subsystems are currently offline. "
                "I can still answer informational questions, but I cannot execute actions until they are restored."
            )

        # Purely informational response generation — strictly tools=None
        if self._memory:
            ctx = await self._memory.get_context(user_text)
            memory_ctx_str = ctx.to_prompt_block() if not ctx.is_empty() else None
            user_msg = {"role": "user", "content": user_text}
            if images:
                user_msg["images"] = images
            messages_tail = ctx.recent_turns + [user_msg]
        else:
            memory_ctx_str = None
            user_msg = {"role": "user", "content": user_text}
            if images:
                user_msg["images"] = images
            self._history.append(user_msg)
            self._trim_history()
            messages_tail = self._history

        system_prompt = await build_system_prompt(
            user_name   = self._cfg.user_name,
            user_domain = self._cfg.user_domain,
            memory_ctx  = memory_ctx_str,
        )

        messages = [{"role": "system", "content": system_prompt}] + messages_tail

        try:
            if self._router:
                from jarvis.agent.ai.provider import AIRequest, AIMessage
                from jarvis.agent.ai.router import RoutingRequest, RoutingStrategy
                ai_messages = [
                    AIMessage(role=m["role"], content=m.get("content", ""), images=m.get("images"))
                    for m in messages
                ]
                req = AIRequest(
                    messages=ai_messages,
                    tools=None,
                    max_tokens=self._cfg.max_tokens,
                    temperature=self._cfg.temperature,
                )
                routing_req = RoutingRequest(
                    ai_request=req,
                    strategy=RoutingStrategy.BEST_AVAILABLE,
                    preferred_provider=getattr(self._cfg, "provider", None),
                )
                response = await self._router.generate(routing_req)
                result = response.text or "Understood, sir."
            elif self._llm:
                response = await self._llm.complete(
                    messages=messages,
                    tools=None,
                    max_tokens=self._cfg.max_tokens,
                    temperature=self._cfg.temperature,
                )
                result = response.text or "Understood, sir."
            else:
                result = "Sir, my language generation systems are currently unavailable."
        except Exception as exc:
            logger.error(f"Degraded mode LLM generation failed: {exc}", exc_info=True)
            result = "I am unable to generate a response at this time, sir."

        if not self._memory and result:
            self._history.append({"role": "assistant", "content": result})

        return result


    # ── Message building helpers ──────────────────────────────────────────────

    @staticmethod
    def _build_tool_call_message(response: LLMResponse) -> Dict:
        """
        Build the assistant message dict containing tool_calls,
        compatible with both Groq and Mistral APIs.
        """
        return {
            "role":       "assistant",
            "content":    response.content,
            "tool_calls": [
                {
                    "id":   tc.id,
                    "type": "function",
                    "function": {
                        "name":      tc.name,
                        "arguments": json.dumps(tc.arguments),
                    },
                }
                for tc in response.tool_calls
            ],
        }

    # ── History management ────────────────────────────────────────────────────

    def _trim_history(self) -> None:
        """Keep only the last N conversation turns to avoid context overflow."""
        max_msgs = self._cfg.history_turns * 2  # user + assistant per turn
        if len(self._history) > max_msgs:
            self._history = self._history[-max_msgs:]

    def clear_history(self) -> None:
        """Reset conversation history — useful for starting a fresh session."""
        self._history.clear()
        logger.info("Conversation history cleared.")

    # ── Memory context (stub) ─────────────────────────────────────────────────

    async def _get_memory_context(self, query: str) -> Optional[str]:
        """
        Retrieve relevant memory snippets for the current query.
        This is a stub — the full memory system (module 4) will replace this.

        Returns None until the memory layer is wired in.
        """
        return None  # TODO: wire in MemoryLayer.retrieve(query)

    # ── Confirmation relay (called by WS route) ───────────────────────────────

    def resolve_confirmation(self, action_id: str, confirmed: bool) -> None:
        """
        Relay user confirmation from WebSocket to the dispatcher.
        Called by routes/voice.py when client sends {"type": "confirm", ...}.
        """
        self._dispatcher.resolve_confirmation(action_id, confirmed)

    # ── Introspection ─────────────────────────────────────────────────────────

    def status(self) -> Dict:
        llm_name = "AIRouter" if self._router else type(self._llm).__name__
        model_name = "managed" if self._router else getattr(self._llm, "_model", "unknown")
        return {
            "llm":           llm_name,
            "model":         model_name,
            "history_turns": len(self._history) // 2,
            "tools_count":   len(get_schemas()),
        }
