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
    Maintains two segregated collections:
      1. jarvis_long_term — durable facts, preferences, and project knowledge
      2. jarvis_episodic_vectors — episodic session summaries and past turn embeddings
    Gracefully degrades if Chroma is unavailable.
    """

    def __init__(self, store_dir: Path, embedding_provider: EmbeddingProvider):
        self._store_dir = store_dir
        self._embedding_provider = embedding_provider
        self._client = None
        self._collection = None
        self._episodic_collection = None
        
        self._store_dir.mkdir(parents=True, exist_ok=True)
        self._init_client()

    def _init_client(self):
        try:
            import chromadb
            self._client = chromadb.PersistentClient(path=str(self._store_dir))
            # Collection 1: Long-term semantic facts
            self._collection = self._client.get_or_create_collection(
                name="jarvis_long_term",
                metadata={"hnsw:space": "cosine"}
            )
            # Collection 2: Episodic interaction vectors
            self._episodic_collection = self._client.get_or_create_collection(
                name="jarvis_episodic_vectors",
                metadata={"hnsw:space": "cosine"}
            )
        except ImportError:
            logger.error("ChromaDB is not installed. Long-term memory is disabled.")
            self._client = None
            self._collection = None
            self._episodic_collection = None
        except Exception as e:
            logger.error(f"Failed to initialize ChromaDB: {e}")
            self._client = None
            self._collection = None
            self._episodic_collection = None

    def _get_target_collection(self, collection_name: Optional[str] = None):
        if collection_name == "jarvis_episodic_vectors":
            return self._episodic_collection
        return self._collection

    async def store(
        self,
        content: str,
        tags: List[str],
        metadata: Optional[Dict[str, Any]] = None,
        collection_name: Optional[str] = None,
    ) -> str:
        """
        Persist a memory. Returns the assigned string ID (UUID).
        Enforces clean metadata and supports target collection selection.
        """
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return ""
        
        try:
            mem_id = str(uuid.uuid4())
            embedding = await self._embedding_provider.embed_text(content)
            
            meta = metadata or {}
            meta.setdefault("created_at", time.time())
            meta.setdefault("updated_at", time.time())
            meta.setdefault("active", True)
            meta.setdefault("provenance", "model_inferred")
            meta.setdefault("privacy_level", "INTERNAL")
            meta["memory_id"] = mem_id
            
            if tags:
                meta["tags"] = ",".join(tags)
            
            # Ensure metadata values are strings, ints, floats, or bools (Chroma requirement)
            clean_meta = {}
            for k, v in meta.items():
                if isinstance(v, (str, int, float, bool)):
                    clean_meta[k] = v
                else:
                    clean_meta[k] = str(v)
            
            target_col.add(
                ids=[mem_id],
                embeddings=[embedding],
                documents=[content],
                metadatas=[clean_meta]
            )
            return mem_id
        except Exception as e:
            logger.error(f"ChromaDB store failed: {e}")
            return ""

    async def retrieve(self, memory_id: str, collection_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return one memory by ID, or None if not found."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return None
            
        try:
            result = target_col.get(ids=[memory_id])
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

    async def update_metadata(self, memory_id: str, metadata_updates: Dict[str, Any], collection_name: Optional[str] = None) -> bool:
        """Update metadata on an existing record (e.g. for soft-tombstoning)."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return False
        try:
            existing = await self.retrieve(memory_id, collection_name)
            if not existing:
                return False
            meta = existing.get("metadata", {})
            meta.update(metadata_updates)
            clean_meta = {}
            for k, v in meta.items():
                if isinstance(v, (str, int, float, bool)):
                    clean_meta[k] = v
                else:
                    clean_meta[k] = str(v)
            target_col.update(ids=[memory_id], metadatas=[clean_meta])
            return True
        except Exception as e:
            logger.error(f"ChromaDB update_metadata failed: {e}")
            return False

    async def delete(self, memory_id: str, collection_name: Optional[str] = None) -> bool:
        """Remove a memory by ID. Returns True on success."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return False
            
        try:
            target_col.delete(ids=[memory_id])
            return True
        except Exception as e:
            logger.error(f"ChromaDB delete failed: {e}")
            return False

    async def search(
        self,
        query: str,
        top_k: int = 5,
        filter_metadata: Optional[Dict[str, Any]] = None,
        collection_name: Optional[str] = None,
        active_only: bool = True,
    ) -> List[MemoryChunk]:
        """Return memories relevant to query, ranked by semantic similarity."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return []
            
        try:
            if hasattr(self._embedding_provider, "embed_query"):
                embedding = await self._embedding_provider.embed_query(query)
            else:
                embedding = await self._embedding_provider.embed_text(query)
            
            kwargs: Dict[str, Any] = {
                "query_embeddings": [embedding],
                "n_results": top_k,
            }
            
            where_clause = dict(filter_metadata) if filter_metadata else {}
            if active_only:
                where_clause["active"] = True
                
            if where_clause:
                kwargs["where"] = where_clause
                
            results = target_col.query(**kwargs)
            
            chunks = []
            if results and results["ids"] and len(results["ids"][0]) > 0:
                for idx in range(len(results["ids"][0])):
                    doc = results["documents"][0][idx]
                    meta = results["metadatas"][0][idx] or {}
                    dist = results["distances"][0][idx] if results["distances"] else 1.0
                    
                    # Convert cosine distance to similarity score
                    score = max(0.0, 1.0 - dist)
                    
                    created_at_ts = float(meta.get("created_at", time.time()))
                    created_at = datetime.fromtimestamp(created_at_ts)
                    
                    from jarvis.memory.types import MemoryProvenance, MemoryPrivacyLevel
                    prov_str = meta.get("provenance", "model_inferred")
                    try:
                        prov = MemoryProvenance(prov_str)
                    except ValueError:
                        prov = MemoryProvenance.MODEL_INFERRED
                        
                    priv_str = meta.get("privacy_level", "INTERNAL")
                    try:
                        priv = MemoryPrivacyLevel(priv_str)
                    except ValueError:
                        priv = MemoryPrivacyLevel.INTERNAL
                        
                    source = LayerName.EPISODIC if collection_name == "jarvis_episodic_vectors" else LayerName.LONG_TERM
                    
                    chunks.append(MemoryChunk(
                        content=doc,
                        source=source,
                        score=score,
                        created_at=created_at,
                        metadata=meta,
                        provenance=prov,
                        privacy_level=priv,
                        active=bool(meta.get("active", True)),
                        memory_id=str(results["ids"][0][idx]),
                        canonical_key=meta.get("canonical_key"),
                        superseded_by=meta.get("superseded_by"),
                    ))
                    
            return chunks
        except Exception as e:
            logger.error(f"ChromaDB search failed: {e}")
            return []

    async def get_all(self, collection_name: Optional[str] = None, filter_metadata: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Fetch all documents matching filter."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return []
        try:
            kwargs: Dict[str, Any] = {}
            if filter_metadata:
                kwargs["where"] = filter_metadata
            res = target_col.get(**kwargs)
            records = []
            if res and res["ids"]:
                for idx, mid in enumerate(res["ids"]):
                    records.append({
                        "id": mid,
                        "content": res["documents"][idx] if res["documents"] else "",
                        "metadata": res["metadatas"][idx] if res["metadatas"] else {},
                    })
            return records
        except Exception as e:
            logger.error(f"ChromaDB get_all failed: {e}")
            return []

    async def count(self, collection_name: Optional[str] = None) -> int:
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return 0
        try:
            return target_col.count()
        except Exception:
            return 0

    async def prune_older_than(self, days: float, collection_name: str = "jarvis_episodic_vectors") -> int:
        """Prune entries created older than `days` ago."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return 0
        cutoff_ts = time.time() - (days * 86_400.0)
        try:
            all_records = await self.get_all(collection_name=collection_name)
            to_delete = []
            for r in all_records:
                created_at = float(r.get("metadata", {}).get("created_at", time.time()))
                if created_at < cutoff_ts:
                    to_delete.append(r["id"])
            if to_delete:
                target_col.delete(ids=to_delete)
            return len(to_delete)
        except Exception as e:
            logger.error(f"ChromaDB prune_older_than failed: {e}")
            return 0

    async def prune_excess(self, max_chunks: int = 1_000, collection_name: str = "jarvis_episodic_vectors") -> int:
        """Prune oldest entries when total chunks exceed max_chunks."""
        target_col = self._get_target_collection(collection_name)
        if not target_col:
            return 0
        try:
            all_records = await self.get_all(collection_name=collection_name)
            if len(all_records) <= max_chunks:
                return 0
            # Sort by created_at ascending (oldest first)
            all_records.sort(key=lambda r: float(r.get("metadata", {}).get("created_at", time.time())))
            excess = len(all_records) - max_chunks
            to_delete = [r["id"] for r in all_records[:excess]]
            if to_delete:
                target_col.delete(ids=to_delete)
            return len(to_delete)
        except Exception as e:
            logger.error(f"ChromaDB prune_excess failed: {e}")
            return 0

    async def health_check(self) -> bool:
        """True if the backend is reachable."""
        if not self._client or not self._collection:
            return False
        try:
            self._client.heartbeat()
            return True
        except Exception:
            return False
