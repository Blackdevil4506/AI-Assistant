"""
jarvis/agent/ai/providers/nvidia.py
NVIDIA NIM / Nemotron AIProvider implementation (OpenAI-compatible REST API).
"""
from __future__ import annotations

import logging
import time
from typing import AsyncIterator, List, Optional

import httpx

from jarvis.agent.ai.provider import AIProvider, AIRequest, AIResponse, AIToolCall
from jarvis.core.agent_config import get_agent_config

logger = logging.getLogger(__name__)

_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"


class NvidiaProvider(AIProvider):
    """AIProvider backed by NVIDIA NIM (Nemotron models)."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
    ) -> None:
        cfg = get_agent_config()
        self._api_key = api_key if api_key is not None else (getattr(cfg, "nvidia_api_key", None) or "")
        self._default_model = default_model or getattr(cfg, "nvidia_model", "nvidia/llama-3.1-nemotron-70b-instruct")

    @property
    def name(self) -> str:
        return "nvidia"

    @property
    def default_model(self) -> str:
        return self._default_model

    @property
    def models(self) -> List[str]:
        return [self._default_model]

    @property
    def capabilities(self):
        return []

    def available(self) -> bool:
        return bool(self._api_key)

    async def generate(self, request: AIRequest) -> AIResponse:
        if not self._api_key:
            raise RuntimeError("NVIDIA_API_KEY is not configured")

        t0 = time.monotonic()
        model = request.model or self._default_model
        messages = [{"role": m.role, "content": m.content or ""} for m in request.messages]
        payload = {
            "model": model,
            "messages": messages,
            "temperature": getattr(request, "temperature", 0.7),
            "max_tokens": getattr(request, "max_tokens", 1024),
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{_NVIDIA_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

        choice = data["choices"][0]["message"]
        usage = data.get("usage", {})
        return AIResponse(
            text=choice.get("content") or "",
            provider_name=self.name,
            model_used=model,
            latency_s=time.monotonic() - t0,
            tool_calls=[],
        )

    async def stream(self, request: AIRequest) -> AsyncIterator[str]:
        resp = await self.generate(request)
        if resp.text:
            yield resp.text

    def estimate_cost(self, tokens_in: int, tokens_out: int, model: Optional[str] = None) -> float:
        return 0.0

    async def health(self) -> bool:
        return self.available()
