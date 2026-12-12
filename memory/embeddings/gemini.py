"""
jarvis/memory/embeddings/gemini.py
"""
import asyncio
from typing import List, Optional

from jarvis.core.agent_config import get_agent_config
from jarvis.memory.embeddings.provider import EmbeddingProvider

class GeminiEmbeddingProvider(EmbeddingProvider):
    """
    EmbeddingProvider implementation using Google's Gemini text-embedding models.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = "models/gemini-embedding-001",
        dimension: int = 3072,
    ) -> None:
        self._api_key = api_key or get_agent_config().gemini_api_key or ""
        self._model_name = model_name
        self._dimension = dimension
        self._client = None

    @property
    def name(self) -> str:
        return "gemini_embeddings"

    @property
    def dimension(self) -> int:
        return self._dimension

    def _get_client(self):
        if self._client is not None:
            return self._client
        from google import genai
        if not self._api_key:
            raise ValueError("GEMINI_API_KEY is not set for embeddings.")
        self._client = genai.Client(api_key=self._api_key)
        return self._client

    async def embed_text(self, text: str) -> List[float]:
        client = self._get_client()
        loop = asyncio.get_running_loop()

        def _call_embed():
            from google.genai import types
            result = client.models.embed_content(
                model=self._model_name,
                contents=text,
                config=types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT"),
            )
            return list(result.embeddings[0].values)

        return await loop.run_in_executor(None, _call_embed)

    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
        client = self._get_client()
        loop = asyncio.get_running_loop()

        def _call_embed():
            from google.genai import types
            result = client.models.embed_content(
                model=self._model_name,
                contents=texts,
                config=types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT"),
            )
            return [list(e.values) for e in result.embeddings]

        return await loop.run_in_executor(None, _call_embed)

    async def embed_query(self, text: str) -> List[float]:
        client = self._get_client()
        loop = asyncio.get_running_loop()

        def _call_embed():
            from google.genai import types
            result = client.models.embed_content(
                model=self._model_name,
                contents=text,
                config=types.EmbedContentConfig(task_type="RETRIEVAL_QUERY"),
            )
            return list(result.embeddings[0].values)

        return await loop.run_in_executor(None, _call_embed)
