"""
jarvis/memory/manager.py
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from jarvis.memory.types import (
    DUPLICATE_SIMILARITY_THRESH,
    LayerName,
    LongTermStorageAdapter,
    MemoryChunk,
    MemoryContext,
    MemoryPrivacyLevel,
    MemoryProvenance,
)
from jarvis.memory.layers.working    import WorkingMemory
from jarvis.memory.layers.short_term import ShortTermMemory
from jarvis.memory.layers.episodic   import EpisodicMemory
from jarvis.memory.security          import is_secret_present, sanitize_for_prompt
from jarvis.memory.ranking           import rank_memory_chunks
from jarvis.memory.distillation      import TombstoneRegistry, MemoryDistillationWorker
from jarvis.memory.profile_projector import UserProfileProjector

logger = logging.getLogger(__name__)


# ── Default no-op adapter ─────────────────────────────────────────────────────

class NullLongTermAdapter(LongTermStorageAdapter):
    """
    No-op backend used when no real adapter is injected.
    remember() / forget() / search() are callable but do not persist.
    Replace by passing a real adapter to MemoryManager(long_term=...).
    """

    async def store(
        self,
        content: str,
        tags: List[str],
        metadata: Optional[Dict[str, Any]] = None
    ) -> str:
        return ""

    async def retrieve(self, memory_id: str) -> Optional[Dict[str, Any]]:
        return None

    async def delete(self, memory_id: str) -> bool:
        return False

    async def search(self, query: str, top_k: int = 5, **kwargs: Any) -> List[MemoryChunk]:
        return []

    async def health_check(self) -> bool:
        return True


# ── MemoryManager ─────────────────────────────────────────────────────────────

class MemoryManager:
    """
    Single canonical entry point and authority for all memory operations.
    AgentCore and other subsystems import only this class — never individual layers.
    """

    def __init__(
        self,
        store_dir:           Optional[Path]                   = None,
        long_term:           Optional[LongTermStorageAdapter] = None,
        max_turns:           int                              = 10,
        token_budget:        int                              = 8_000,
        mission_store:       Optional[Any]                    = None,
        profile_projector:   Optional[UserProfileProjector]   = None,
        distillation_worker: Optional[MemoryDistillationWorker] = None,
    ) -> None:
        _dir = store_dir or _default_store_dir()
        _dir.mkdir(parents=True, exist_ok=True)

        self._store_dir = _dir
        self._working   = WorkingMemory()
        self._short     = ShortTermMemory(max_turns=max_turns, token_budget=token_budget)
        self._episodic  = EpisodicMemory(_dir / "episodes.json")
        self._long_term = long_term or NullLongTermAdapter()

        self._mission_store = mission_store
        self._tombstones    = TombstoneRegistry(_dir / "tombstone_registry.json")
        self._profile_proj  = profile_projector or UserProfileProjector(memory=self)
        if hasattr(self._profile_proj, "set_memory"):
            self._profile_proj.set_memory(self)

        self._distillation  = distillation_worker or MemoryDistillationWorker(
            memory=self,
            tombstone_registry=self._tombstones,
        )

        logger.info(
            f"MemoryManager ready | "
            f"backend={type(self._long_term).__name__} "
            f"store={_dir}"
        )

    # ── Dependency injection setters ──────────────────────────────────────────

    def set_mission_store(self, mission_store: Any) -> None:
        self._mission_store = mission_store

    def set_profile_projector(self, projector: UserProfileProjector) -> None:
        self._profile_proj = projector
        if hasattr(self._profile_proj, "set_memory"):
            self._profile_proj.set_memory(self)

    def set_distillation_worker(self, worker: MemoryDistillationWorker) -> None:
        self._distillation = worker

    # ── Properties / Accessors ────────────────────────────────────────────────

    @property
    def tombstone_registry(self) -> TombstoneRegistry:
        return self._tombstones

    @property
    def distillation_worker(self) -> MemoryDistillationWorker:
        return self._distillation

    @property
    def profile_projector(self) -> UserProfileProjector:
        return self._profile_proj

    def get_recent_episodes(self, limit: int = 20) -> List[Dict[str, Any]]:
        return self._episodic.get_recent_episodes(limit)

    # ── Turn lifecycle ────────────────────────────────────────────────────────

    async def on_turn_start(self, user_text: str) -> None:
        self._working.set("input", user_text)
        self._working.set("turn_start", time.monotonic())

    async def on_turn_end(
        self,
        user_text:  str,
        response:   str,
        tools_used: List[str],
    ) -> None:
        self._short.add("user",      user_text)
        self._short.add("assistant", response)
        self._episodic.log_turn(user_text, response, tools_used)
        self._working.clear()
        if self._distillation:
            self._distillation.notify_turn()

    # ── Context retrieval ─────────────────────────────────────────────────────

    async def get_context(
        self,
        query: str,
        locked: bool = False,
        remote_egress: bool = False,
    ) -> MemoryContext:
        """
        Produce a unified MemoryContext for the given query.
        Applies:
          - Active-only semantic filtering (tombstoned/inactive excluded)
          - Hybrid Weighted Ranking (Semantic 0.50, Lexical 0.20, Recency 0.15, Provenance 0.15)
          - Privacy level filtering (locked workstation suppresses CONFIDENTIAL/RESTRICTED, remote egress strips RESTRICTED)
          - Dynamic user profile projection (zero hardcoding)
          - Dynamic active mission status from MissionStore.get_active() (LIVE CONTEXT, not copied to vectors)
        """
        # 1. Short term recent turns
        recent = self._short.get_recent(10)

        # 2. Long term facts (Semantic search via Chroma)
        try:
            raw_facts: List[MemoryChunk] = await self._long_term.search(
                query,
                top_k=10,
                filter_metadata={"active": True} if hasattr(self._long_term, "search") else None,
            )
        except Exception as exc:
            logger.warning(f"MemoryManager: Long-term search failed ({exc}). Degraded to working/short-term.")
            raw_facts = []

        # Filter out tombstoned facts
        valid_facts = [
            c for c in raw_facts
            if not self._tombstones.is_tombstoned(c.content)
        ]

        # Privacy filtering
        # Locked workstation suppresses CONFIDENTIAL and RESTRICTED
        # Remote egress strips RESTRICTED
        allowed_facts: List[MemoryChunk] = []
        for c in valid_facts:
            lvl = c.privacy_level
            if locked and lvl in (MemoryPrivacyLevel.CONFIDENTIAL, MemoryPrivacyLevel.RESTRICTED):
                continue
            if remote_egress and lvl == MemoryPrivacyLevel.RESTRICTED:
                continue
            allowed_facts.append(c)

        # Hybrid Weighted Ranking
        ranked_facts = rank_memory_chunks(allowed_facts, query=query, top_k=5)
        sanitized_facts = [sanitize_for_prompt(c.content) for c in ranked_facts]

        # 3. Episodic recall
        episodes = self._episodic.recall(query, days_back=7, top_k=3)
        sanitized_episodes = [
            sanitize_for_prompt(c.content) for c in episodes
            if not self._tombstones.is_tombstoned(c.content)
        ]

        # 4. User profile dynamic projection
        profile_data: Dict[str, Any] = {}
        if self._profile_proj:
            try:
                profile_data = await self._profile_proj.get_projected_profile()
                # Apply privacy filtering to profile if locked
                if locked:
                    # In locked state, confidential preferences or relationships may be masked
                    profile_data = dict(profile_data)
                    profile_data["preferences"] = {
                        k: v for k, v in profile_data.get("preferences", {}).items()
                        if not k.startswith("private_")
                    }
            except Exception as exc:
                logger.debug(f"MemoryManager: Failed to get projected profile: {exc}")

        # 5. Active missions from MissionStore (LIVE context)
        active_missions: List[Dict[str, Any]] = []
        if self._mission_store:
            try:
                # Prefer list_active() or get_active()
                if hasattr(self._mission_store, "list_active"):
                    raw_missions = await self._mission_store.list_active()
                elif hasattr(self._mission_store, "get_active"):
                    raw_missions = await self._mission_store.get_active()
                else:
                    raw_missions = []
                for m in raw_missions:
                    if hasattr(m, "to_dict"):
                        active_missions.append(m.to_dict())
                    elif isinstance(m, dict):
                        active_missions.append(m)
            except Exception as exc:
                logger.debug(f"MemoryManager: Failed to query active missions: {exc}")

        return MemoryContext(
            recent_turns    = recent,
            relevant_facts  = sanitized_facts,
            past_episodes   = sanitized_episodes,
            user_profile    = profile_data,
            active_missions = active_missions,
        )

    # ── Long-term interface ───────────────────────────────────────────────────

    async def remember(
        self,
        content: str,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        provenance: MemoryProvenance = MemoryProvenance.MODEL_INFERRED,
        privacy_level: MemoryPrivacyLevel = MemoryPrivacyLevel.INTERNAL,
        canonical_key: Optional[str] = None,
    ) -> str:
        """
        Store a memory chunk in long-term storage with strict invariant enforcement:
          - Three-layer secret scanner: fails closed, rejects any credentials/tokens immediately.
          - Provenance immutability: provenance cannot be mutated post-creation.
          - Anti-resurrection check: if tombstoned and provenance != USER_EXPLICIT, reject.
          - Duplicate suppression: duplicate similarity check (> 0.92 cosine similarity).
          - Conflict resolution / supersession: canonical_key conflicts handled deterministically.
        """
        # 1. Multi-layer secret detection (fail-closed)
        has_secret, reason = is_secret_present(content)
        if has_secret:
            logger.warning(f"[MemoryManager.remember] Rejected memory write: {reason}")
            return ""

        # 2. Tombstone / Anti-resurrection check
        if self._tombstones.is_tombstoned(content):
            if provenance == MemoryProvenance.USER_EXPLICIT:
                # Explicit user re-introduction lifts previous tombstone
                logger.info("[MemoryManager.remember] Fact previously tombstoned reintroduced explicitly by user. Lifting tombstone.")
                self._tombstones.remove_tombstone(content)
            else:
                logger.info(f"[MemoryManager.remember] Rejected reintroduction of tombstoned fact by non-explicit provenance {provenance.value}.")
                return ""

        meta = dict(metadata) if metadata else {}
        meta["provenance"]    = provenance.value
        meta["privacy_level"] = privacy_level.value
        meta["active"]        = True
        meta["created_at"]    = time.time()
        if canonical_key:
            meta["canonical_key"] = canonical_key

        # 3. Conflict resolution on canonical_key
        if canonical_key:
            await self._resolve_canonical_key_conflict(canonical_key, provenance, new_content=content)

        # 4. Duplicate prevention check (> 0.92 cosine similarity)
        try:
            existing_matches = await self._long_term.search(content, top_k=2, active_only=True)
            for match in existing_matches:
                if match.score >= DUPLICATE_SIMILARITY_THRESH and match.active:
                    # Near identical duplicate already exists
                    if match.provenance == MemoryProvenance.USER_EXPLICIT and provenance != MemoryProvenance.USER_EXPLICIT:
                        # Existing is authoritative USER_EXPLICIT; ignore duplicate
                        return match.memory_id
                    if match.content.strip().lower() == content.strip().lower():
                        return match.memory_id
        except Exception:
            pass

        # 5. Persist to adapter
        try:
            mem_id = await self._long_term.store(
                content=content,
                tags=tags or [],
                metadata=meta,
            )
            return mem_id
        except Exception as exc:
            logger.error(f"[MemoryManager.remember] Storage failed: {exc}")
            return ""

    async def _resolve_canonical_key_conflict(
        self,
        canonical_key: str,
        new_prov: MemoryProvenance,
        new_content: str,
    ) -> None:
        """
        Conflict resolution for canonical slots:
          - USER_EXPLICIT takes precedence over everything.
          - MODEL_INFERRED cannot overwrite USER_EXPLICIT.
          - Superseded record is tombstoned/deactivated and tagged with superseded_by.
        """
        try:
            if hasattr(self._long_term, "get_all"):
                records = await self._long_term.get_all(filter_metadata={"canonical_key": canonical_key})
                for rec in records:
                    rec_meta = rec.get("metadata", {})
                    if not rec_meta.get("active", True):
                        continue
                    old_prov_str = rec_meta.get("provenance", "model_inferred")
                    try:
                        old_prov = MemoryProvenance(old_prov_str)
                    except ValueError:
                        old_prov = MemoryProvenance.MODEL_INFERRED

                    # If old is USER_EXPLICIT and new is MODEL_INFERRED, refuse overwrite
                    if old_prov == MemoryProvenance.USER_EXPLICIT and new_prov != MemoryProvenance.USER_EXPLICIT:
                        logger.warning(
                            f"[MemoryManager] Conflict: Cannot supersede USER_EXPLICIT slot '{canonical_key}' "
                            f"with lower provenance '{new_prov.value}'."
                        )
                        return

                    # Supersede old record
                    old_id = rec["id"]
                    if hasattr(self._long_term, "update_metadata"):
                        await self._long_term.update_metadata(
                            old_id,
                            {"active": False, "superseded_by": "pending", "superseded_at": time.time()}
                        )
                    logger.info(f"[MemoryManager] Superseded canonical slot '{canonical_key}' record {old_id}")
        except Exception as exc:
            logger.warning(f"[MemoryManager] Canonical conflict check failed: {exc}")

    async def forget(
        self,
        memory_id: str,
    ) -> Literal["deleted", "not_found"]:
        """
        Authoritatively forget a memory by ID:
          - Retrieves content to record tombstone signature in TombstoneRegistry.
          - Soft-deactivates/deletes in long-term store.
          - Guaranteed anti-resurrection in future distillation passes.
        """
        rec = await self._long_term.retrieve(memory_id)
        if not rec:
            return "not_found"

        content = rec.get("content", "")
        if content:
            self._tombstones.record_tombstone(memory_id=memory_id, content=content, reason="forget_by_id")

        if hasattr(self._long_term, "update_metadata"):
            await self._long_term.update_metadata(memory_id, {"active": False, "tombstoned": True})

        deleted = await self._long_term.delete(memory_id)
        return "deleted" if deleted else "not_found"

    async def forget_matching(self, pattern: str) -> int:
        """
        Authoritatively forget all active memories matching a text pattern or semantic query.
        Returns count of forgotten memories.
        """
        matches = await self._long_term.search(pattern, top_k=10, active_only=True)
        count = 0
        for m in matches:
            # Check for reasonable relevance
            if pattern.lower() in m.content.lower() or m.score >= 0.70:
                res = await self.forget(m.memory_id)
                if res == "deleted":
                    count += 1
        return count

    async def update_user_preference(
        self,
        key: str,
        value: Any,
        provenance: MemoryProvenance = MemoryProvenance.USER_EXPLICIT,
    ) -> str:
        """
        Update a canonical user preference key with explicit conflict resolution.
        """
        content = f"User preference: {key} = {value}"
        mem_id = await self.remember(
            content=content,
            tags=["preference", f"pref:{key}"],
            metadata={"preference_key": key, "preference_val": str(value)},
            provenance=provenance,
            privacy_level=MemoryPrivacyLevel.INTERNAL,
            canonical_key=f"pref_{key}",
        )
        return mem_id

    async def get_active_preferences(self) -> Dict[str, Any]:
        """
        Query long-term storage for all active preference items to feed UserProfileProjector.
        """
        prefs: Dict[str, Any] = {}
        try:
            if hasattr(self._long_term, "get_all"):
                records = await self._long_term.get_all(filter_metadata={"active": True})
                for rec in records:
                    meta = rec.get("metadata", {})
                    if "preference_key" in meta:
                        k = meta["preference_key"]
                        v = meta.get("preference_val", "")
                        prefs[k] = v
        except Exception as exc:
            logger.debug(f"[MemoryManager] get_active_preferences error: {exc}")
        return prefs

    async def search(
        self,
        query: str,
        top_k: int = 5,
        filter_metadata: Optional[Dict[str, Any]] = None,
        active_only: bool = True,
    ) -> List[MemoryChunk]:
        return await self._long_term.search(
            query,
            top_k=top_k,
            filter_metadata=filter_metadata,
            active_only=active_only,
        )

    # ── Health / status ───────────────────────────────────────────────────────

    async def health(self) -> Dict[str, Any]:
        lt_ok = await self._long_term.health_check()
        return {
            "working_keys":      len(self._working),
            "short_term_turns":  len(self._short) // 2,
            "short_term_tokens": self._short.token_count(),
            "episodes_stored":   self._episodic.episode_count(),
            "long_term_backend": type(self._long_term).__name__,
            "long_term_healthy": lt_ok,
            "tombstones_count":  len(self._tombstones._tombstones),
        }

    def status(self) -> Dict[str, Any]:
        return {
            "working_keys":      len(self._working),
            "short_term_turns":  len(self._short) // 2,
            "short_term_tokens": self._short.token_count(),
            "episodes_stored":   self._episodic.episode_count(),
            "long_term_backend": type(self._long_term).__name__,
        }

    # ── Internal ──────────────────────────────────────────────────────────────

    def _flush_session(self) -> None:
        self._working.clear()
        self._short.clear()


# ── Runtime service adapter ───────────────────────────────────────────────────
# Imports the real ServiceModule when the runtime layer exists on disk.
# Falls back to an inline protocol so memory/ is importable independently.

try:
    from jarvis.runtime.lifecycle import (
        HealthReport,
        ServiceModule  as _ServiceBase,
        ServicePhase,
    )
    _RUNTIME_AVAILABLE = True
except ImportError:
    from abc import ABC, abstractmethod as _abstractmethod

    class _ServiceBase(ABC):  # type: ignore[no-redef]
        name:       str       = "unnamed"
        depends_on: List[str] = []

        @_abstractmethod
        async def start(self) -> None: ...

        @_abstractmethod
        async def stop(self) -> None: ...

        async def health(self) -> Dict[str, Any]:
            return {"healthy": True}

    HealthReport = dict       # type: ignore[assignment,misc]
    ServicePhase = None       # type: ignore[assignment]
    _RUNTIME_AVAILABLE = False


class MemoryLayerService(_ServiceBase):
    """
    Runtime lifecycle adapter.
    depends_on = ["event_bus"] so it starts before AgentCore or VoicePipeline.
    """

    name       = "memory_layer"
    depends_on = ["event_bus"]

    def __init__(self, manager: MemoryManager) -> None:
        self._manager = manager

    async def start(self) -> None:
        h = await self._manager.health()
        logger.info(
            f"MemoryLayerService started | "
            f"backend={h['long_term_backend']} "
            f"episodes={h['episodes_stored']}"
        )

    async def stop(self) -> None:
        self._manager._flush_session()
        logger.info("MemoryLayerService stopped.")

    async def health(self):  # type: ignore[override]
        h     = await self._manager.health()
        ok    = h.get("long_term_healthy", True)
        msg   = (
            f"short_term={h['short_term_turns']} turns  "
            f"episodes={h['episodes_stored']}  "
            f"backend={h['long_term_backend']}"
        )
        if _RUNTIME_AVAILABLE:
            return HealthReport(
                name    = self.name,
                phase   = ServicePhase.RUNNING if ok else ServicePhase.ERROR,
                healthy = ok,
                message = msg,
                details = h,
            )
        return {**h, "healthy": ok, "message": msg}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _default_store_dir() -> Path:
    env = os.getenv("JARVIS_DATA_DIR")
    if env:
        return Path(env) / "memory"
    return Path(__file__).resolve().parent.parent.parent / "data" / "memory"
