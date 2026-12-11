"""
jarvis/agent/ai/providers/gemini.py

GeminiProvider — Google Gemini adapter for the JARVIS AI Provider Layer.

Supported models:
  gemini-3.5-flash-lite — fastest, lowest cost, 1 M token context, vision
  gemini-2.5-pro        — highest quality, 1 M token context, reasoning, vision

SDK:  google-genai  (pip install google-genai)
Key:  GEMINI_API_KEY  environment variable
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from jarvis.agent.ai.provider import (
    AIHealth,
    AIMessage,
    AIModelInfo,
    AIProvider,
    AIProviderError,
    AIRateLimitError,
    AIRequest,
    AIResponse,
    AIStreamChunk,
    AITimeoutError,
    AIToolCall,
    AIToolDefinition,
    AIUnavailableError,
    AICostEstimate,
    CapabilitySet,
    ProviderCapability,
)

logger = logging.getLogger(__name__)

# ── Model catalogue ────────────────────────────────────────────────────────────

_FULL_CAPS = CapabilitySet(
    supported={
        ProviderCapability.TOOL_CALLING,
        ProviderCapability.VISION,
        ProviderCapability.JSON_MODE,
        ProviderCapability.STREAMING,
        ProviderCapability.LONG_CONTEXT,
        ProviderCapability.EMBEDDINGS,
        ProviderCapability.REASONING,
        ProviderCapability.CODING,
    },
    context_window_tokens=1_000_000,
    max_output_tokens=65_536,
)

_FLASH_CAPS = CapabilitySet(
    supported={
        ProviderCapability.TOOL_CALLING,
        ProviderCapability.VISION,
        ProviderCapability.JSON_MODE,
        ProviderCapability.STREAMING,
        ProviderCapability.LONG_CONTEXT,
        ProviderCapability.CODING,
    },
    context_window_tokens=1_000_000,
    max_output_tokens=65_536,
)

_MODELS: List[AIModelInfo] = [
    AIModelInfo(
        name                = "gemini-3.5-flash-lite",
        provider_name       = "gemini",
        context_window      = 1_000_000,
        max_output_tokens   = 65_536,
        capabilities        = _FLASH_CAPS,
        cost_per_1k_input   = 0.000075,
        cost_per_1k_output  = 0.0003,
        currency            = "USD",
        is_default          = True,
    ),
    AIModelInfo(
        name                = "gemini-3.6-flash",
        provider_name       = "gemini",
        context_window      = 1_000_000,
        max_output_tokens   = 65_536,
        capabilities        = _FLASH_CAPS,
        cost_per_1k_input   = 0.000075,
        cost_per_1k_output  = 0.0003,
        currency            = "USD",
        is_default          = False,
    ),
    AIModelInfo(
        name                = "gemini-2.5-pro",
        provider_name       = "gemini",
        context_window      = 1_000_000,
        max_output_tokens   = 65_536,
        capabilities        = _FULL_CAPS,
        cost_per_1k_input   = 0.00125,   # $1.25 / 1M (≤200K window)
        cost_per_1k_output  = 0.010,     # $10  / 1M
        currency            = "USD",
        is_default          = False,
    ),
    AIModelInfo(
        name                = "gemini-2.5-flash",
        provider_name       = "gemini",
        context_window      = 1_000_000,
        max_output_tokens   = 65_536,
        capabilities        = _FLASH_CAPS,
        cost_per_1k_input   = 0.000075,  # $0.075 / 1M
        cost_per_1k_output  = 0.0003,    # $0.30  / 1M
        currency            = "USD",
        is_default          = False,
    ),
]

_MODEL_MAP: Dict[str, AIModelInfo] = {m.name: m for m in _MODELS}

# HTTP status codes / error strings that indicate a rate limit
_RATE_LIMIT_INDICATORS = ("429", "resource_exhausted", "quota", "rate limit")


# ── GeminiProvider ─────────────────────────────────────────────────────────────

class GeminiProvider(AIProvider):
    """
    Google Gemini adapter.

    Lazily imports `google.generativeai` so the rest of JARVIS can load
    even when the SDK is not installed — available() returns False and
    the router skips this provider transparently.

    Inject api_key explicitly for testing/multi-tenant use; otherwise the
    provider reads GEMINI_API_KEY from the environment at first call.
    """

    name = "gemini"

    def __init__(
        self,
        api_key:       Optional[str] = None,
        default_model: Optional[str] = None,
        timeout_s:     float         = 30.0,
    ) -> None:
        self._api_key = api_key
        if default_model is None:
            from jarvis.core.agent_config import get_agent_config
            default_model = get_agent_config().gemini_model
        self._default_model = default_model
        self._timeout_s    = timeout_s
        self._client: Any  = None   # lazy-init

    def _resolve_api_key(self) -> str:
        if self._api_key is not None:
            return self._api_key
        from jarvis.core.agent_config import get_agent_config
        return (get_agent_config().gemini_api_key or "").strip()

    # ── Lazy client ────────────────────────────────────────────────────────────

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            from google import genai  # type: ignore
        except ImportError as exc:
            raise AIUnavailableError(
                self.name,
                "google-genai not installed. Run: pip install google-genai",
            ) from exc
        key = self._resolve_api_key()
        if not key:
            raise AIUnavailableError(self.name, "GEMINI_API_KEY is not set.")
        self._client = genai.Client(api_key=key)
        return self._client

    # ── AIProvider interface ───────────────────────────────────────────────────

    async def available(self) -> bool:
        if not self._resolve_api_key():
            return False
        try:
            import google.genai  # type: ignore  # noqa: F401
            return True
        except ImportError:
            return False

    def capabilities(self) -> CapabilitySet:
        info = _MODEL_MAP.get(self._default_model)
        return info.capabilities if info else _FLASH_CAPS

    def models(self) -> List[AIModelInfo]:
        return list(_MODELS)

    def estimate_cost(self, request: AIRequest) -> AICostEstimate:
        model_name = request.model or self._default_model
        info       = _MODEL_MAP.get(model_name, _MODEL_MAP["gemini-3.5-flash-lite"])
        tokens_in  = request.estimated_input_tokens()
        tokens_out = request.max_tokens

        input_cost  = (tokens_in  / 1_000) * info.cost_per_1k_input
        output_cost = (tokens_out / 1_000) * info.cost_per_1k_output
        return AICostEstimate(
            input_cost  = round(input_cost,  6),
            output_cost = round(output_cost, 6),
            total_cost  = round(input_cost + output_cost, 6),
            currency    = "USD",
        )

    # ── Generate ───────────────────────────────────────────────────────────────

    async def generate(self, request: AIRequest) -> AIResponse:
        t0         = time.monotonic()
        model_name = self._select_model(request)
        contents, config = self._build_request(request, model_name)

        loop = asyncio.get_running_loop()
        try:
            raw = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: self._get_client().models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=config,
                    ),
                ),
                timeout=self._timeout_s,
            )
        except asyncio.TimeoutError as exc:
            raise AITimeoutError(self.name, f"generate() timed out after {self._timeout_s}s") from exc
        except Exception as exc:
            raise self._translate_error(exc) from exc

        return self._build_response(raw, model_name, time.monotonic() - t0, request)

    # ── Stream ────────────────────────────────────────────────────────────────

    async def stream(self, request: AIRequest) -> AsyncIterator[AIStreamChunk]:
        model_name = self._select_model(request)
        contents, config = self._build_request(request, model_name)

        loop  = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[AIStreamChunk]] = asyncio.Queue()

        def _run_sync_stream() -> None:
            try:
                for chunk in self._get_client().models.generate_content_stream(
                    model=model_name,
                    contents=contents,
                    config=config,
                ):
                    text = ""
                    try:
                        text = chunk.text or ""
                    except Exception:
                        pass
                    finish = None
                    try:
                        finish = chunk.candidates[0].finish_reason.name.lower() \
                                 if chunk.candidates else None
                    except Exception:
                        pass
                    sc = AIStreamChunk(
                        delta_text    = text,
                        finish_reason = finish,
                        is_final      = finish is not None and finish not in ("", "unspecified"),
                        provider_name = self.name,
                        model_used    = model_name,
                        raw           = chunk,
                    )
                    loop.call_soon_threadsafe(queue.put_nowait, sc)
                # Signal end
                final = AIStreamChunk(
                    delta_text="", is_final=True, finish_reason="stop",
                    provider_name=self.name, model_used=model_name,
                )
                loop.call_soon_threadsafe(queue.put_nowait, final)
            except Exception as exc:
                err = AIStreamChunk(
                    delta_text="", is_final=True, finish_reason="error",
                    provider_name=self.name, model_used=model_name,
                    raw=str(exc),
                )
                loop.call_soon_threadsafe(queue.put_nowait, err)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        loop.run_in_executor(None, _run_sync_stream)

        while True:
            chunk = await asyncio.wait_for(queue.get(), timeout=self._timeout_s)
            if chunk is None:
                break
            yield chunk
            if chunk.is_final:
                break

    # ── Health ─────────────────────────────────────────────────────────────────

    async def health(self) -> AIHealth:
        t0 = time.monotonic()
        if not await self.available():
            return AIHealth(
                provider_name = self.name,
                healthy       = False,
                message       = "SDK not installed or API key missing",
            )
        try:
            loop = asyncio.get_running_loop()
            await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: self._get_client().models.generate_content(
                        model=self._default_model,
                        contents="ping",
                        config={"max_output_tokens": 1},
                    ),
                ),
                timeout=5.0,
            )
            latency_ms = (time.monotonic() - t0) * 1000.0
            return AIHealth(
                provider_name = self.name,
                healthy       = True,
                latency_ms    = round(latency_ms, 1),
                message       = "OK",
            )
        except Exception as exc:
            return AIHealth(
                provider_name = self.name,
                healthy       = False,
                latency_ms    = (time.monotonic() - t0) * 1000.0,
                message       = str(exc)[:200],
            )

    # ── Request building ───────────────────────────────────────────────────────

    def _select_model(self, request: AIRequest) -> str:
        if request.model and request.model in _MODEL_MAP:
            return request.model

        # Auto-select: use Pro when reasoning capability is flagged in metadata
        if request.metadata.get("prefer_quality"):
            return "gemini-2.5-pro"

        # Use Pro for very long context (>100K tokens estimated)
        if request.estimated_input_tokens() > 100_000:
            return "gemini-2.5-pro"

        return self._default_model

    def _build_request(
        self,
        request:    AIRequest,
        model_name: str,
    ) -> tuple[list, dict]:
        """
        Convert an AIRequest into the arguments Gemini's generate_content() expects.
        Returns (contents, generation_config_kwargs).
        """
        system_parts = [m.content for m in request.messages if m.role == "system" and isinstance(m.content, str)]
        non_system = [m for m in request.messages if m.role != "system"]
        contents = self._messages_to_contents(non_system)

        cfg_kwargs: Dict[str, Any] = {}
        if system_parts:
            cfg_kwargs["system_instruction"] = "\n\n".join(system_parts)
        if request.max_tokens:
            cfg_kwargs["max_output_tokens"] = request.max_tokens
        if request.temperature is not None:
            cfg_kwargs["temperature"] = request.temperature
        if request.stop_sequences:
            cfg_kwargs["stop_sequences"] = request.stop_sequences
        if request.json_mode:
            cfg_kwargs["response_mime_type"] = "application/json"
        if request.tools:
            cfg_kwargs["tools"] = self._tools_to_gemini(request.tools)

        try:
            from google.genai import types as gtypes  # type: ignore
            gen_config: Any = gtypes.GenerateContentConfig(**cfg_kwargs)
        except ImportError:
            gen_config = cfg_kwargs

        return contents, gen_config

    def _messages_to_contents(self, messages: List[AIMessage]) -> list:
        """
        Map AIMessage list → Gemini content list.

        Gemini API:
          - Roles are "user" or "model" (not "assistant")
          - System prompt must be passed as system_instruction separately OR
            prepended as a user turn (we prepend for broad SDK compatibility)
          - Tool results use role "user" with a FunctionResponse part
        """
        contents = []
        for msg in messages:
            if msg.role == "system":
                # Prepend system content as a user message with a marker
                contents.append({
                    "role":  "user",
                    "parts": [{"text": f"[SYSTEM CONTEXT]\n{msg.content}"}],
                })
                contents.append({
                    "role":  "model",
                    "parts": [{"text": "Understood."}],
                })
                continue

            if msg.role == "tool":
                import json
                try:
                    result_data = json.loads(msg.content)
                except Exception:
                    result_data = {"result": msg.content}
                
                contents.append({
                    "role": "user",
                    "parts": [{
                        "function_response": {
                            "name": msg.name or msg.tool_call_id or "unknown",
                            "response": result_data,
                        }
                    }]
                })
                continue

            role  = "model" if msg.role == "assistant" else "user"
            parts: list = []

            if msg.content:
                parts.append({"text": msg.content})

            if msg.tool_calls:
                for tc in msg.tool_calls:
                    parts.append({
                        "function_call": {
                            "name": tc.name,
                            "args": tc.arguments,
                        }
                    })

            # Vision: inline image bytes as base64-encoded parts
            if msg.images:
                import base64
                for img in msg.images:
                    if hasattr(img, "data") and hasattr(img, "mime_type"):
                        mime = img.mime_type
                        b64_data = img.to_base64() if hasattr(img, "to_base64") else base64.b64encode(img.data).decode()
                    else:
                        mime = "image/jpeg"
                        b64_data = base64.b64encode(img).decode()

                    parts.append({
                        "inline_data": {
                            "mime_type": mime,
                            "data":      b64_data,
                        }
                    })

            if parts:
                contents.append({"role": role, "parts": parts})


        return contents

    @staticmethod
    def _tools_to_gemini(tools: List[AIToolDefinition]) -> list:
        """Convert AIToolDefinition list to Gemini function declaration format."""
        declarations = []
        for tool in tools:
            declarations.append({
                "name":        tool.name,
                "description": tool.description,
                "parameters":  tool.parameters,
            })
        return [{"function_declarations": declarations}]

    # ── Response building ──────────────────────────────────────────────────────

    def _build_response(
        self,
        raw:        Any,
        model_name: str,
        latency_s:  float,
        request:    AIRequest,
    ) -> AIResponse:
        text       = ""
        tool_calls: List[AIToolCall] = []

        try:
            if hasattr(raw, "text") and raw.text:
                text = raw.text
        except Exception:
            pass

        try:
            candidate = raw.candidates[0]
            for part in candidate.content.parts:
                if not text and hasattr(part, "text") and part.text:
                    text += part.text
                if hasattr(part, "function_call") and part.function_call:
                    fc = part.function_call
                    import json
                    args = dict(fc.args) if hasattr(fc, "args") else {}
                    tool_calls.append(AIToolCall(
                        id        = fc.name,
                        name      = fc.name,
                        arguments = args,
                    ))
        except (IndexError, AttributeError):
            pass

        finish_reason = "stop"
        try:
            finish_reason = raw.candidates[0].finish_reason.name.lower()
        except Exception:
            pass

        usage_meta  = getattr(raw, "usage_metadata", None)
        tokens_in   = getattr(usage_meta, "prompt_token_count", 0) or 0
        tokens_out  = getattr(usage_meta, "candidates_token_count", 0) or 0

        info        = _MODEL_MAP.get(model_name, _MODEL_MAP["gemini-3.5-flash-lite"])
        cost_in     = (tokens_in  / 1_000) * info.cost_per_1k_input
        cost_out    = (tokens_out / 1_000) * info.cost_per_1k_output

        return AIResponse(
            text              = text,
            provider_name     = self.name,
            model_used        = model_name,
            tool_calls        = tool_calls,
            prompt_tokens     = tokens_in,
            completion_tokens = tokens_out,
            latency_s         = round(latency_s, 3),
            cost_estimate     = AICostEstimate(
                input_cost  = round(cost_in,  6),
                output_cost = round(cost_out, 6),
                total_cost  = round(cost_in + cost_out, 6),
            ),
            finish_reason = finish_reason,
            raw           = raw,
        )

    # ── Error translation ──────────────────────────────────────────────────────

    def _translate_error(self, exc: Exception) -> AIProviderError:
        msg = str(exc).lower()
        if any(indicator in msg for indicator in _RATE_LIMIT_INDICATORS):
            retry_after: Optional[float] = None
            import re
            m = re.search(r"retry.*?(\d+)(?:\.\d+)?\s*s", msg)
            if m:
                try:
                    val = float(m.group(1))
                    retry_after = min(max(val, 1.0), 300.0)
                except Exception:
                    retry_after = 60.0
            return AIRateLimitError(self.name, str(exc), retry_after_s=retry_after)
        if "timeout" in msg:
            return AITimeoutError(self.name, str(exc))
        if any(k in msg for k in ("invalid api key", "api_key_invalid", "unauthenticated")):
            return AIUnavailableError(self.name, f"Invalid API key: {exc}")
        return AIProviderError(self.name, str(exc))
