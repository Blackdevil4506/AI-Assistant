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
        self._llm        = build_llm(cfg) if not router else None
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
    def memory(self) -> "Optional[MemoryManager]":
        """Return the attached MemoryManager, or None if unconfigured."""
        return self._memory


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
        """
        if self._router:
            from jarvis.agent.ai.provider import AIRequest, AIMessage
            from jarvis.agent.ai.router import RoutingRequest, RoutingStrategy
            from jarvis.agent.ai.provider import ProviderCapability

            req = AIRequest(
                messages=[AIMessage(role="user", content=prompt, images=images)],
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
            response = await self._router.generate(routing_req)
            return response.text or ""

        response = await self._llm.complete(
            messages    = [{"role": "user", "content": prompt}],
            tools       = None,
            max_tokens  = self._cfg.max_tokens,
            temperature = self._cfg.temperature,
        )
        return response.text or ""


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
        img_info = f" with {len(images)} image(s)" if images else ""
        logger.info(f"Agent received: '{user_text}'{img_info}")

        # Connection Point 1 — notify memory layer that a new turn is starting (text only)
        if self._memory:
            await self._memory.on_turn_start(user_text)

        await self._bus.emit("agent.thinking", text=user_text, has_images=bool(images))

        response = "I encountered an error processing that request, sir. Please try again."
        try:
            response = await self._run(user_text, images=images)
        except Exception as exc:
            logger.error(f"AgentCore.handle error: {exc}", exc_info=True)
        finally:
            # Connection Point 3 — hand completed turn to memory layer (text only, raw images never stored)
            if self._memory:
                await self._memory.on_turn_end(user_text, response, list(self._turn_tools))

        duration = time.monotonic() - t0
        logger.info(f"Agent responded in {duration:.2f}s: '{response[:100]}'")
        await self._bus.emit("agent.response", text=response, duration_s=duration)

        return response

    # ── Core reasoning loop ───────────────────────────────────────────────────

    async def _run(self, user_text: str, images: Optional[List[Any]] = None) -> str:
        """Build context, run the agentic loop, return final text response."""
        self._turn_tools = []

        # New path — ReasoningEngine present
        if self._reasoning is not None:
            return await self._run_via_reasoning(user_text, images=images)

        # Connection Points 2 and 4 — memory context + history delegation
        if self._memory:
            # Connection Point 2: retrieve context from MemoryManager
            ctx            = await self._memory.get_context(user_text)
            memory_ctx_str = ctx.to_prompt_block() if not ctx.is_empty() else None
            # Connection Point 4: history comes from ShortTermMemory via context;
            # current user turn is not yet in ShortTerm (added in on_turn_end)
            user_msg = {"role": "user", "content": user_text}
            if images:
                user_msg["images"] = images
            messages_tail  = ctx.recent_turns + [user_msg]
        else:
            memory_ctx_str = None
            user_msg = {"role": "user", "content": user_text}
            if images:
                user_msg["images"] = images
            self._history.append(user_msg)
            self._trim_history()
            messages_tail  = self._history

        system_prompt = await build_system_prompt(
            user_name   = self._cfg.user_name,
            user_domain = self._cfg.user_domain,
            memory_ctx  = memory_ctx_str,
        )

        messages = [{"role": "system", "content": system_prompt}] + messages_tail
        result   = await self._agentic_loop(messages)

        # Fallback history append when no memory layer is present
        if not self._memory and result:
            self._history.append({"role": "assistant", "content": result})

        return result

    async def _run_via_reasoning(self, user_text: str, images: Optional[List[Any]] = None) -> str:
        """
        Route the turn through ReasoningEngine instead of the legacy
        agentic loop. MemoryManager is still consulted for context
        (never bypassed); ToolDispatcher is still the only path tool
        calls take (via execute_tool, wired in by the launcher).
        """
        if self._memory:
            context = await self._memory.get_context(user_text)
        else:
            from jarvis.memory.types import MemoryContext
            context = MemoryContext()

        result = await self._reasoning.process(user_text, context, images=images)

        if result.execution and result.execution.tool_calls_made:
            self._turn_tools = list(result.execution.tool_calls_made)

        if result.requires_clarification:
            return result.clarification_prompt or result.response or (
                "Could you clarify that, sir?"
            )

        return result.response or "Understood, sir."


    async def _agentic_loop(self, messages: List[Dict]) -> str:
        """
        LLM → tool calls → results → LLM → ... until a final text response.

        The working copy of messages grows as tool calls are appended.
        We never mutate self._history during the loop — only at the end.
        """
        if self._router:
            return await self._agentic_loop_ai(messages)

        tools        = get_schemas()
        working_msgs = list(messages)  # local mutable copy

        for turn in range(self._cfg.max_tool_turns):
            response: LLMResponse = await self._llm.complete(
                messages    = working_msgs,
                tools       = tools,
                max_tokens  = self._cfg.max_tokens,
                temperature = self._cfg.temperature,
            )

            logger.debug(
                f"LLM turn {turn+1} | "
                f"tool_calls={len(response.tool_calls)} | "
                f"tokens={response.prompt_tokens}+{response.completion_tokens} | "
                f"latency={response.latency_s:.2f}s"
            )

            # ── No tool calls → final text answer ────────────────────────────
            if not response.has_tool_calls:
                return response.text or "Understood, sir."

            # ── Tool calls → execute and loop back ────────────────────────────
            # Append the assistant's tool-call message
            tool_call_message = self._build_tool_call_message(response)
            working_msgs.append(tool_call_message)

            await self._bus.emit(
                "agent.tool_calls",
                tools=[tc.name for tc in response.tool_calls],
            )

            # Execute all tool calls (parallel for safe, sequential for confirmed)
            calls = [(tc.name, tc.arguments) for tc in response.tool_calls]
            if len(calls) == 1:
                results = [await self._dispatcher.execute(calls[0][0], calls[0][1])]
            else:
                results = await self._dispatcher.execute_many(calls)

            # Append tool results to working messages
            for tc, result in zip(response.tool_calls, results):
                working_msgs.append({
                    "role":         "tool",
                    "tool_call_id": tc.id,
                    "content":      result,
                })

        # Max turns hit — ask LLM to wrap up with what it has
        logger.warning(f"Max tool turns ({self._cfg.max_tool_turns}) reached — forcing summary")
        working_msgs.append({
            "role":    "user",
            "content": (
                "Please provide a brief spoken summary of what you have done "
                "and any results, without using any tools."
            ),
        })
        final = await self._llm.complete(
            messages    = working_msgs,
            tools       = None,  # Disable tools for final summary
            max_tokens  = 256,
            temperature = self._cfg.temperature,
        )
        return final.text or "I have completed the requested actions, sir."

    async def _agentic_loop_ai(self, messages: List[Dict]) -> str:
        from jarvis.agent.ai.provider import AIRequest, AIMessage, AIToolDefinition, AIToolCall
        from jarvis.agent.tools.registry import get_schemas
        
        tools = get_schemas()
        ai_tools = [
            AIToolDefinition(
                name=t["function"]["name"], 
                description=t["function"]["description"], 
                parameters=t["function"]["parameters"]
            ) for t in tools
        ]
        
        working_msgs = list(messages)
        
        def _to_ai_messages(msgs: List[Dict]) -> List[AIMessage]:
            res = []
            for m in msgs:
                role = m["role"]
                if role == "assistant" and "tool_calls" in m:
                    import json
                    tcs = []
                    for tc in m["tool_calls"]:
                        args = tc["function"]["arguments"]
                        if isinstance(args, str):
                            args = json.loads(args)
                        tcs.append(AIToolCall(id=tc["id"], name=tc["function"]["name"], arguments=args))
                    res.append(AIMessage(role="assistant", content=m.get("content") or "", tool_calls=tcs))
                elif role == "tool":
                    res.append(AIMessage(role="tool", content=m["content"], tool_call_id=m.get("tool_call_id")))
                else:
                    res.append(AIMessage(role=role, content=m.get("content") or "", images=m.get("images")))
            return res

        for turn in range(self._cfg.max_tool_turns):
            req = AIRequest(
                messages=_to_ai_messages(working_msgs),
                tools=ai_tools,
                max_tokens=self._cfg.max_tokens,
                temperature=self._cfg.temperature,
            )
            response = await self._router.generate(req)
            
            logger.debug(
                f"AI Router turn {turn+1} | "
                f"tool_calls={len(response.tool_calls)} | "
                f"tokens={response.prompt_tokens}+{response.completion_tokens} | "
                f"latency={response.latency_s:.2f}s"
            )

            if not response.tool_calls:
                return response.text or "Understood, sir."

            import json
            tool_call_message = {
                "role": "assistant",
                "content": response.text or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments) if isinstance(tc.arguments, dict) else tc.arguments
                        }
                    } for tc in response.tool_calls
                ]
            }
            working_msgs.append(tool_call_message)
            await self._bus.emit("agent.tool_calls", tools=[tc.name for tc in response.tool_calls])
            
            calls = [(tc.name, tc.arguments) for tc in response.tool_calls]
            if len(calls) == 1:
                results = [await self._dispatcher.execute(calls[0][0], calls[0][1])]
            else:
                results = await self._dispatcher.execute_many(calls)
                
            for tc, result in zip(response.tool_calls, results):
                working_msgs.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result
                })
                
        logger.warning(f"Max tool turns ({self._cfg.max_tool_turns}) reached — forcing summary")
        working_msgs.append({
            "role": "user",
            "content": "Please provide a brief spoken summary of what you have done and any results, without using any tools."
        })
        req_final = AIRequest(
            messages=_to_ai_messages(working_msgs),
            tools=None,
            max_tokens=256,
            temperature=self._cfg.temperature,
        )
        final = await self._router.generate(req_final)
        return final.text or "I have completed the requested actions, sir."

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
