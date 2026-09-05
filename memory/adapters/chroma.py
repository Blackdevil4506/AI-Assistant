"""
jarvis/memory/adapters/chroma.py
"""
import uuid
import time
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from jarvis.memory.types import LongTermStorageAdapter, MemoryChunk, LayerName
from jarvis.memory.embeddings.provider import EmbeddingProvider

logger = logging.getLogger(__name__)

class ChromaLongTermAdapter(LongTermStorageAdapter):
    """
    LongTermStorageAdapter using ChromaDB for persistent, local semantic memory.
    Gracefully degrades if Chroma is unavailable.
    """

    def __init__(self, store_dir: Path, embedding_provider: EmbeddingProvider):
        self._store_dir = store_dir
        self._embedding_provider = embedding_provider
        self._client = None
        self._collection = None
        
        self._store_dir.mkdir(parents=True, exist_ok=True)
        self._init_client()

    def _init_client(self):
        try:
            import chromadb
            self._client = chromadb.PersistentClient(path=str(self._store_dir))
            # Use cosine distance for similarity by default
            self._collection = self._client.get_or_create_collection(
                name="jarvis_long_term",
                metadata={"hnsw:space": "cosine"}
            )
        except ImportError:
            logger.error("ChromaDB is not installed. Long-term memory is disabled.")
            self._client = None
            self._collection = None
        except Exception as e:
            logger.error(f"Failed to initialize ChromaDB: {e}")
            self._client = None
            self._collection = None

    async def store(self, content: str, tags: List[str], metadata: Optional[Dict[str, Any]] = None) -> str:
        """
        Persist a memory. Returns the assigned string ID (UUID).
        (Note: Updated contract to return string to support UUIDs natively).
        """
        if not self._collection:
            return ""
        
        try:
            mem_id = str(uuid.uuid4())
            embedding = await self._embedding_provider.embed_text(content)
            
            meta = metadata or {}
            meta["created_at"] = time.time()
            if tags:
                meta["tags"] = ",".join(tags)
            
            # Ensure metadata values are strings, ints, or floats (Chroma requirement)
            clean_meta = {}
            for k, v in meta.items():
                if isinstance(v, (str, int, float, bool)):
                    clean_meta[k] = v
                else:
                    clean_meta[k] = str(v)
            
            # Using run_in_executor if chromadb blocks, but chromadb local calls are fast enough
            # usually for small inserts. For safety we can just call it directly.
            self._collection.add(
                ids=[mem_id],
                embeddings=[embedding],
                documents=[content],
                metadatas=[clean_meta]
            )
            return mem_id
        except Exception as e:
            logger.error(f"ChromaDB store failed: {e}")
            return ""

    async def retrieve(self, memory_id: str) -> Optional[Dict[str, Any]]:
        """Return one memory by ID, or None if not found."""
        if not self._collection:
            return None
            
        try:
            result = self._collection.get(ids=[memory_id])
            if result and result["ids"]:
                return {
                    "id": result["ids"][0],
                    "content": result["documents"][0] if result["documents"] else "",
                    "metadata": result["metadatas"][0] if result["metadatas"] else {}
                }
            return None
        except Exception as e:
            logger.error(f"ChromaDB retrieve failed: {e}")
            return None

    async def delete(self, memory_id: str) -> bool:
        """Remove a memory by ID. Returns True on success."""
        if not self._collection:
            return False
            
        try:
            self._collection.delete(ids=[memory_id])
            return True
        except Exception as e:
            logger.error(f"ChromaDB delete failed: {e}")
            return False

    async def search(self, query: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None) -> List[MemoryChunk]:
        """Return memories relevant to query, ranked by semantic similarity."""
        if not self._collection:
            return []
            
        try:
            embedding = await self._embedding_provider.embed_text(query)
            
            kwargs = {
                "query_embeddings": [embedding],
                "n_results": top_k,
            }
            if filter_metadata:
                kwargs["where"] = filter_metadata
                
            results = self._collection.query(**kwargs)
            
            chunks = []
            if results and results["ids"] and len(results["ids"][0]) > 0:
                for idx in range(len(results["ids"][0])):
                    doc = results["documents"][0][idx]
                    meta = results["metadatas"][0][idx] or {}
                    dist = results["distances"][0][idx] if results["distances"] else 1.0
                    
                    # Convert distance to similarity score (cosine distance is 1 - cosine similarity)
                    # For cosine distance, smaller is more similar. We invert it for the score.
                    score = max(0.0, 1.0 - dist)
                    
                    # Multiply by importance if it exists
                    importance = float(meta.get("importance", 1.0))
                    final_score = score * (1.0 + (importance - 1.0) * 0.1)  # slightly weight by importance
                    
                    created_at_ts = float(meta.get("created_at", time.time()))
                    created_at = datetime.fromtimestamp(created_at_ts)
                    
                    chunks.append(MemoryChunk(
                        content=doc,
                        source=LayerName.LONG_TERM,
                        score=final_score,
                        created_at=created_at,
                        metadata=meta
                    ))
                    
            chunks.sort(key=lambda x: x.score, reverse=True)
            return chunks
        except Exception as e:
            logger.error(f"ChromaDB search failed: {e}")
            return []

    async def health_check(self) -> bool:
        """True if the backend is reachable."""
        if not self._client or not self._collection:
            return False
        try:
            self._client.heartbeat()
            return True
        except Exception:
            return False
