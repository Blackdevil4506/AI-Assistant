"""
jarvis/memory/embeddings/provider.py
"""
from abc import ABC, abstractmethod
from typing import List

class EmbeddingProvider(ABC):
    """
    Abstract base class for semantic text embeddings.
    Allows long-term memory to swap between Gemini, OpenAI, local models, etc.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Name of the embedding provider."""
        ...

    @property
    @abstractmethod
    def dimension(self) -> int:
        """The dimensionality of the produced embeddings."""
        ...

    @abstractmethod
    async def embed_text(self, text: str) -> List[float]:
        """Convert a single text string into a vector embedding."""
        ...

    @abstractmethod
    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """Convert a batch of text strings into vector embeddings."""
        ...

    async def embed_query(self, text: str) -> List[float]:
        """Convert a search query string into a vector embedding."""
        return await self.embed_text(text)
