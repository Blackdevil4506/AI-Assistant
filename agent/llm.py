"""
jarvis/agent/llm.py
────────────────────
LLM client wrappers with a unified interface for the agent loop.

  GroqLLM     — Primary. llama-3.3-70b-versatile via Groq API.
                Supports parallel tool calls, 128k context.
                Free tier: 14,400 req/day, 500K tokens/day.

  MistralLLM  — Fallback. mistral-large-latest via Mistral API.
                Supports function calling, 128k context.
                Requires JARVIS_AGENT_MISTRAL_API_KEY.

  HybridLLM   — Tries Groq; on failure falls back to Mistral.

Both return a unified LLMResponse dataclass so the agent loop
doesn't need to know which backend answered.
"""
from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ── Response types ────────────────────────────────────────────────────────────

@dataclass
class ToolCall:
    id:        str
    name:      str
    arguments: Dict[str, Any]  # parsed JSON


@dataclass
class LLMResponse:
    content:    Optional[str]       # Text response (None if only tool calls)
    tool_calls: List[ToolCall]      # Tool calls requested by the model
    model:      str = ""
    latency_s:  float = 0.0
    prompt_tokens:     int = 0
    completion_tokens: int = 0

    @property
    def has_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0

    @property
    def text(self) -> str:
        return (self.content or "").strip()


# ── Abstract base ─────────────────────────────────────────────────────────────

class LLMClient(ABC):

    @abstractmethod
    async def complete(
        self,
        messages:    List[Dict],
        tools:       Optional[List[Dict]] = None,
        max_tokens:  int   = 512,
        temperature: float = 0.7,
    ) -> LLMResponse:
        """
        Call the LLM and return a unified LLMResponse.

        Args:
            messages:    Full conversation history including system prompt.
            tools:       Tool schemas in OpenAI function-calling format.
            max_tokens:  Token limit for the response.
            temperature: Sampling temperature.
        """
        ...


# ── Groq ──────────────────────────────────────────────────────────────────────

class GroqLLM(LLMClient):
    """
    Groq inference API — fastest available LLM backend (~200–500 ms).

    Models with tool-calling support:
        llama-3.3-70b-versatile          128k ctx, parallel tool calls ✓
        llama-3.1-70b-versatile          128k ctx ✓
        llama3-groq-70b-8192-tool-use    8k ctx, specialised for tools ✓
        mixtral-8x7b-32768               32k ctx ✓
    """

    def __init__(
        self,
        api_key: str,
        model: str = "llama-3.3-70b-versatile",
        bus: Any = None,
        timeout_s: float = 30.0,
    ) -> None:
        from groq import AsyncGroq  # type: ignore
        self._client = AsyncGroq(api_key=api_key)
        self._model  = model
        self._bus    = bus
        self._timeout_s = timeout_s
        logger.info(f"GroqLLM initialised | model={model}")

    async def complete(
        self,
        messages:    List[Dict],
        tools:       Optional[List[Dict]] = None,
        max_tokens:  int   = 512,
        temperature: float = 0.7,
        timeout_s:   Optional[float] = None,
    ) -> LLMResponse:
        t0 = time.monotonic()
        req_timeout = timeout_s or self._timeout_s

        if self._bus and hasattr(self._bus, "emit"):
            try:
                await self._bus.emit(
                    "llm.request_started",
                    provider="groq",
                    model=self._model,
                    tool_count=len(tools) if tools else 0,
                )
            except Exception:
                pass

        kwargs: Dict[str, Any] = {
            "model":       self._model,
            "messages":    messages,
            "max_tokens":  max_tokens,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"]       = tools
            kwargs["tool_choice"] = "auto"

        try:
            resp = await asyncio.wait_for(
                self._client.chat.completions.create(**kwargs),
                timeout=req_timeout,
            )
        except asyncio.CancelledError:
            duration_ms = (time.monotonic() - t0) * 1000
            if self._bus and hasattr(self._bus, "emit"):
                try:
                    await self._bus.emit(
                        "llm.request_cancelled",
                        provider="groq",
                        model=self._model,
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            logger.info("GroqLLM request cancelled — unwinding task cleanly.")
            raise
        except asyncio.TimeoutError as exc:
            duration_ms = (time.monotonic() - t0) * 1000
            if self._bus and hasattr(self._bus, "emit"):
                try:
                    await self._bus.emit(
                        "llm.request_failed",
                        provider="groq",
                        model=self._model,
                        error_category="timeout",
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            raise TimeoutError(f"Groq request timed out after {req_timeout}s") from exc
        except Exception as exc:
            duration_ms = (time.monotonic() - t0) * 1000
            err_str = str(exc)
            err_cat = "network_error"
            if "auth" in err_str.lower() or "api_key" in err_str.lower() or "401" in err_str or "unauthorized" in err_str.lower():
                err_cat = "authentication_error"
            elif "rate" in err_str.lower() or "429" in err_str:
                err_cat = "rate_limit_error"

            if self._bus and hasattr(self._bus, "emit"):
                try:
                    await self._bus.emit(
                        "llm.request_failed",
                        provider="groq",
                        model=self._model,
                        error_category=err_cat,
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            raise RuntimeError(f"Groq API error ({err_cat}): {exc}") from exc

        duration_ms = (time.monotonic() - t0) * 1000
        msg    = resp.choices[0].message
        usage  = resp.usage or type("U", (), {"prompt_tokens": 0, "completion_tokens": 0})()

        tool_calls = []
        if msg.tool_calls:
            import json as _json
            for tc in msg.tool_calls:
                try:
                    args = _json.loads(tc.function.arguments)
                except Exception:
                    args = {}
                tool_calls.append(ToolCall(
                    id        = tc.id,
                    name      = tc.function.name,
                    arguments = args,
                ))

        if self._bus and hasattr(self._bus, "emit"):
            try:
                await self._bus.emit(
                    "llm.request_completed",
                    provider="groq",
                    model=self._model,
                    duration_ms=duration_ms,
                    has_tool_calls=len(tool_calls) > 0,
                    success=True,
                )
            except Exception:
                pass

        return LLMResponse(
            content           = msg.content,
            tool_calls        = tool_calls,
            model             = self._model,
            latency_s         = time.monotonic() - t0,
            prompt_tokens     = getattr(usage, "prompt_tokens", 0),
            completion_tokens = getattr(usage, "completion_tokens", 0),
        )


# ── Mistral ───────────────────────────────────────────────────────────────────

class MistralLLM(LLMClient):
    """
    Mistral AI fallback — activated when Groq is unavailable.

    Models with tool-calling support:
        mistral-large-latest    32k ctx, best quality ✓
        mistral-medium-latest   32k ctx, faster ✓
        open-mixtral-8x22b      64k ctx ✓
    """

    def __init__(
        self,
        api_key: str,
        model: str = "mistral-large-latest",
        bus: Any = None,
        timeout_s: float = 30.0,
    ) -> None:
        try:
            from mistralai import Mistral  # type: ignore
        except (ImportError, AttributeError):
            from mistralai.client.sdk import Mistral  # type: ignore
        self._client = Mistral(api_key=api_key)
        self._model  = model
        self._bus    = bus
        self._timeout_s = timeout_s
        logger.info(f"MistralLLM initialised | model={model}")

    async def complete(
        self,
        messages:    List[Dict],
        tools:       Optional[List[Dict]] = None,
        max_tokens:  int   = 512,
        temperature: float = 0.7,
        timeout_s:   Optional[float] = None,
    ) -> LLMResponse:
        import json as _json
        t0 = time.monotonic()
        req_timeout = timeout_s or self._timeout_s

        if self._bus and hasattr(self._bus, "emit"):
            try:
                await self._bus.emit(
                    "llm.request_started",
                    provider="mistral",
                    model=self._model,
                    tool_count=len(tools) if tools else 0,
                )
            except Exception:
                pass

        kwargs: Dict[str, Any] = {
            "model":       self._model,
            "messages":    messages,
            "max_tokens":  max_tokens,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"]       = tools
            kwargs["tool_choice"] = "auto"

        try:
            resp = await asyncio.wait_for(
                self._client.chat.complete_async(**kwargs),
                timeout=req_timeout,
            )
        except asyncio.CancelledError:
            duration_ms = (time.monotonic() - t0) * 1000
            if self._bus and hasattr(self._bus, "emit"):
                try:
                    await self._bus.emit(
                        "llm.request_cancelled",
                        provider="mistral",
                        model=self._model,
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            logger.info("MistralLLM request cancelled — unwinding task cleanly.")
            raise
        except asyncio.TimeoutError as exc:
            duration_ms = (time.monotonic() - t0) * 1000
            if self._bus and hasattr(self._bus, "emit"):
                try:
                    await self._bus.emit(
                        "llm.request_failed",
                        provider="mistral",
                        model=self._model,
                        error_category="timeout",
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            raise TimeoutError(f"Mistral request timed out after {req_timeout}s") from exc
        except Exception as exc:
            duration_ms = (time.monotonic() - t0) * 1000
            err_str = str(exc)
            err_cat = "network_error"
            if "auth" in err_str.lower() or "api_key" in err_str.lower() or "401" in err_str or "unauthorized" in err_str.lower():
                err_cat = "authentication_error"
            elif "rate" in err_str.lower() or "429" in err_str:
                err_cat = "rate_limit_error"

            if self._bus and hasattr(self._bus, "emit"):
                try:
                    await self._bus.emit(
                        "llm.request_failed",
                        provider="mistral",
                        model=self._model,
                        error_category=err_cat,
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            raise RuntimeError(f"Mistral API error ({err_cat}): {exc}") from exc

        duration_ms = (time.monotonic() - t0) * 1000
        msg        = resp.choices[0].message
        tool_calls = []

        if hasattr(msg, "tool_calls") and msg.tool_calls:
            for tc in msg.tool_calls:
                try:
                    args = _json.loads(tc.function.arguments)
                except Exception:
                    args = {}
                tool_calls.append(ToolCall(
                    id        = tc.id,
                    name      = tc.function.name,
                    arguments = args,
                ))

        content = getattr(msg, "content", None)
        if isinstance(content, list):
            # Mistral sometimes returns content as a list of blocks
            content = " ".join(
                b.get("text", "") if isinstance(b, dict) else str(b)
                for b in content
            )

        if self._bus and hasattr(self._bus, "emit"):
            try:
                await self._bus.emit(
                    "llm.request_completed",
                    provider="mistral",
                    model=self._model,
                    duration_ms=duration_ms,
                    has_tool_calls=len(tool_calls) > 0,
                    success=True,
                )
            except Exception:
                pass

        return LLMResponse(
            content    = content,
            tool_calls = tool_calls,
            model      = self._model,
            latency_s  = time.monotonic() - t0,
        )


# ── Hybrid ────────────────────────────────────────────────────────────────────

class HybridLLM(LLMClient):
    """Tries Groq; automatically falls back to Mistral on error."""

    def __init__(self, primary: GroqLLM, fallback: MistralLLM, bus: Any = None) -> None:
        self._primary  = primary
        self._fallback = fallback
        self._bus      = bus
        self._fail_streak = 0
        self._FAILOVER_THRESHOLD = 3

    async def complete(self, messages, tools=None, **kwargs) -> LLMResponse:
        if self._fail_streak >= self._FAILOVER_THRESHOLD:
            logger.info("Groq suspended after 3 failures — using Mistral")
            return await self._fallback.complete(messages, tools, **kwargs)
        try:
            result = await self._primary.complete(messages, tools, **kwargs)
            self._fail_streak = 0
            return result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_streak += 1
            logger.warning(f"Groq failed (streak={self._fail_streak}): {exc} — trying Mistral")
            return await self._fallback.complete(messages, tools, **kwargs)


# ── Factory ───────────────────────────────────────────────────────────────────

def build_llm(cfg, bus: Any = None) -> LLMClient:
    """Build the LLM client from AgentConfig, optionally wiring EventBus telemetry."""

    def _groq():
        key = getattr(cfg, "effective_groq_api_key", getattr(cfg, "groq_api_key", ""))
        if not key:
            # Try falling back to the voice groq key
            from jarvis.core.config import get_config
            key = get_config().groq_api_key
        if not key:
            raise ValueError("No Groq API key found. Set JARVIS_AGENT_GROQ_API_KEY or JARVIS_GROQ_API_KEY in .env")
        return GroqLLM(api_key=key, model=cfg.groq_model, bus=bus)

    def _mistral():
        key = getattr(cfg, "effective_mistral_api_key", getattr(cfg, "mistral_api_key", ""))
        if not key:
            raise ValueError("No Mistral API key. Set JARVIS_AGENT_MISTRAL_API_KEY in .env")
        return MistralLLM(api_key=key, model=cfg.mistral_model, bus=bus)

    if cfg.llm_engine == "groq":
        return _groq()
    if cfg.llm_engine == "mistral":
        return _mistral()
    if cfg.llm_engine == "hybrid":
        return HybridLLM(primary=_groq(), fallback=_mistral(), bus=bus)

    logger.warning(f"Unknown llm_engine='{cfg.llm_engine}' — defaulting to Groq")
    return _groq()

