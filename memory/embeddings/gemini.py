"""
jarvis/memory/embeddings/gemini.py
"""
import os
import asyncio
from typing import List, Optional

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
        self._api_key = api_key or os.getenv("GEMINI_API_KEY", "")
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
        import google.generativeai as genai
        if not self._api_key:
            raise ValueError("GEMINI_API_KEY is not set for embeddings.")
        genai.configure(api_key=self._api_key)
        self._client = genai
        return self._client

    async def embed_text(self, text: str) -> List[float]:
        genai = self._get_client()
        loop = asyncio.get_running_loop()
        
        def _call_embed():
            result = genai.embed_content(
                model=self._model_name,
                content=text,
                task_type="retrieval_document"
            )
            return result['embedding']
            
        return await loop.run_in_executor(None, _call_embed)

    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
        genai = self._get_client()
        loop = asyncio.get_running_loop()
        
        def _call_embed():
            result = genai.embed_content(
                model=self._model_name,
                content=texts,
                task_type="retrieval_document"
            )
            return result['embedding']
            
        return await loop.run_in_executor(None, _call_embed)
