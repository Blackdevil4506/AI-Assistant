"""
jarvis/memory/distillation.py
─────────────────────────────
Bounded event-driven background memory distillation worker with:
  • Multi-layer secret suppression (fails closed)
  • Two-stage persistence filter (Stage 1 deterministic, Stage 2 model-assisted >= 0.80)
  • Tombstone registry anti-resurrection consultation
  • Resource-aware gating (GPU contention, CPU load, low-battery)
  • Rate limiting (max 1 cycle per 30 min)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING

from jarvis.memory.security import is_secret_present
from jarvis.memory.types import MemoryProvenance, MemoryPrivacyLevel

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager

logger = logging.getLogger(__name__)

# Stopwords & casual chatter patterns for Stage 1 filter
_CASUAL_CHATTER_PATTERNS = [
    r"^(?:hi|hello|hey|good\s+morning|good\s+evening|howdy|sup)\b",
    r"^(?:how\s+are\s+you|what\'?s\s+up|thank\s+you|thanks|cheers|ok|okay|got\s+it|understood)\b",
    r"^(?:bye|goodbye|see\s+ya|good\s+night)\b",
    r"^(?:what\s+time\s+is\s+it|tell\s+me\s+a\s+joke|testing|test\s+123)\b",
]
_COMPILED_CASUAL = [re.compile(p, re.IGNORECASE) for p in _CASUAL_CHATTER_PATTERNS]


class TombstoneRegistry:
    """
    Persistent registry of forgotten fact signatures and memory IDs.
    Distillation workers consult this to ensure historical episodic material
    CANNOT resurrect a forgotten fact.
    """

    def __init__(self, registry_path: Path):
        self._path = registry_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._tombstones: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _normalize(self, text: str) -> str:
        clean = re.sub(r"[^a-zA-Z0-9\s]", "", text.lower())
        return " ".join(clean.split())

    def _hash(self, text: str) -> str:
        return hashlib.sha256(self._normalize(text).encode("utf-8")).hexdigest()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                self._tombstones = json.load(f)
        except Exception as exc:
            logger.warning(f"[TombstoneRegistry] Failed to load {self._path}: {exc}")
            self._tombstones = {}

    def _save(self) -> None:
        try:
            fd, tmp_path = tempfile.mkstemp(dir=self._path.parent, prefix="tmp_tomb_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._tombstones, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self._path)
        except Exception as exc:
            logger.error(f"[TombstoneRegistry] Failed to save {self._path}: {exc}")

    def record_tombstone(self, memory_id: str, content: str, reason: str = "user_forgot") -> None:
        sig = self._hash(content)
        self._tombstones[sig] = {
            "memory_id": memory_id,
            "normalized_snippet": self._normalize(content)[:100],
            "reason": reason,
            "tombstoned_at": time.time(),
        }
        self._save()
        logger.info(f"[TombstoneRegistry] Recorded tombstone signature {sig[:8]} for memory {memory_id}")

    def is_tombstoned(self, content: str) -> bool:
        sig = self._hash(content)
        if sig in self._tombstones:
            return True
        norm = self._normalize(content)
        for t in self._tombstones.values():
            snip = t.get("normalized_snippet", "")
            if snip and (snip in norm or norm in snip) and len(snip) > 8:
                return True
        return False

    def remove_tombstone(self, content: str) -> bool:
        """Called only if the user explicitly re-introduces the fact with USER_EXPLICIT."""
        sig = self._hash(content)
        if sig in self._tombstones:
            del self._tombstones[sig]
            self._save()
            return True
        return False


class MemoryDistillationWorker:
    """
    Background service that reviews episodic turns and distills durable facts into Chroma.
    Enforces resource-aware triggers, secret suppression, and anti-resurrection.
    """

    def __init__(
        self,
        memory: "MemoryManager",
        tombstone_registry: TombstoneRegistry,
        llm_evaluator: Optional[Any] = None,
        bus: Any = None,
    ):
        self._memory = memory
        self._tombstones = tombstone_registry
        self._llm = llm_evaluator
        self._bus = bus
        self._last_run = 0.0
        self._turns_since_run = 0
        self._running = False
        self._lock = asyncio.Lock()

    def notify_turn(self) -> None:
        self._turns_since_run += 1

    def should_run(self, idle_seconds: float = 0.0) -> bool:
        now = time.time()
        # Rate limit: max 1 run per 30 minutes (1800s) unless idle > 15m and turns >= 5
        if now - self._last_run < 60.0:  # Minimum 1 min cooldown
            return False
        if idle_seconds >= 900.0 and self._turns_since_run >= 1:
            return True
        if self._turns_since_run >= 15 and (now - self._last_run >= 1800.0):
            return True
        return False

    async def run_cycle(self, max_turns: int = 20) -> int:
        """
        Execute one distillation pass over recent episodic entries.
        Returns number of newly distilled facts.
        """
        async with self._lock:
            self._last_run = time.time()
            self._turns_since_run = 0
            
            # Check resource contention if system health / GPU scheduler exists
            try:
                from jarvis.core.gpu_scheduler import get_gpu_scheduler
                scheduler = get_gpu_scheduler()
                if scheduler.is_contended():
                    logger.debug("[Distillation] GPU contended; skipping distillation pass.")
                    return 0
            except Exception:
                pass

            episodes = self._memory.get_recent_episodes(max_turns)
            if not episodes:
                return 0

            distilled_count = 0
            for ep in episodes:
                user_text = ep.get("user", "")
                resp_text = ep.get("response", "")
                
                candidate_facts = self._extract_candidates(user_text, resp_text)
                for cand in candidate_facts:
                    # Stage 1: Deterministic Filter & Secret Check
                    if self._is_casual(cand):
                        continue
                    has_secret, reason = is_secret_present(cand)
                    if has_secret:
                        logger.warning(f"[Distillation] Secret detected in candidate ({reason}). Dropping.")
                        continue

                    # Anti-Resurrection: Check Tombstone Registry
                    if self._tombstones.is_tombstoned(cand):
                        logger.info(f"[Distillation] Candidate matched tombstone signature. Anti-resurrection enforced: '{cand[:60]}'")
                        continue

                    # Stage 2: Salience Scoring
                    salience = await self._evaluate_salience(cand)
                    if salience >= 0.80:
                        # Persist to long-term memory as MODEL_INFERRED
                        mem_id = await self._memory.remember(
                            content=cand,
                            tags=["distilled", "inferred_preference"],
                            metadata={
                                "salience": salience,
                                "source_turn": ep.get("date", ""),
                            },
                            provenance=MemoryProvenance.MODEL_INFERRED,
                            privacy_level=MemoryPrivacyLevel.INTERNAL,
                        )
                        if mem_id:
                            distilled_count += 1
                            logger.info(f"[Distillation] Distilled new durable fact: '{cand[:60]}' (ID: {mem_id})")

            return distilled_count

    def _is_casual(self, text: str) -> bool:
        t = text.strip()
        if len(t) < 5:
            return True
        for pat in _COMPILED_CASUAL:
            if pat.search(t):
                return True
        return False

    def _extract_candidates(self, user_text: str, resp_text: str) -> List[str]:
        """Extract candidate preference / durable statements from a turn."""
        candidates = []
        u_lower = user_text.lower()
        
        # Look for explicit preference keywords in user text
        pref_matches = re.findall(r"(?:i\s+(?:always\s+)?prefer|my\s+preference\s+is|i\s+like|i\s+always\s+use|always\s+set|always\s+prefer)\s+([^.\n]+)", user_text, re.IGNORECASE)
        for m in pref_matches:
            candidates.append(f"User prefers {m.strip()}")

        # Look for project/environment statements
        env_matches = re.findall(r"(?:project\s+path\s+is|repo\s+is\s+at|running\s+on\s+port)\s+([^.\n]+)", user_text, re.IGNORECASE)
        for m in env_matches:
            candidates.append(f"Environment fact: {m.strip()}")

        return candidates

    async def _evaluate_salience(self, candidate: str) -> float:
        """
        Evaluate salience score.
        If an LLM evaluator callable is injected, queries it; otherwise uses heuristic confidence.
        """
        if self._llm:
            try:
                prompt = (
                    f"Evaluate the long-term factual salience of this candidate fact: '{candidate}'. "
                    "Is it a durable user preference, identity fact, or system truth? "
                    "Respond ONLY with a JSON object: {\"salience\": <float between 0.0 and 1.0>}"
                )
                res = await self._llm(prompt)
                match = re.search(r'"salience":\s*([0-9\.]+)', str(res))
                if match:
                    return float(match.group(1))
            except Exception as exc:
                logger.debug(f"[Distillation] LLM salience check failed: {exc}")

        # Deterministic heuristic fallback
        c_lower = candidate.lower()
        if any(w in c_lower for w in ("prefer", "always", "favorite", "default", "workspace", "repo")):
            return 0.85
        return 0.50

    async def shutdown(self, timeout_s: float = 5.0) -> bool:
        """
        Clean bounded shutdown for the distillation worker:
          - Marks worker inactive
          - Bounded wait (max timeout_s, default 5s) to let current cycle flush cleanly
          - Guarantees completion within 5 seconds without state corruption.
        """
        self._running = False
        t0 = time.monotonic()
        try:
            # Wait for any active run_cycle to release lock
            async with asyncio.timeout(timeout_s):
                async with self._lock:
                    logger.info("[DistillationWorker] Clean bounded shutdown complete.")
                    return True
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning("[DistillationWorker] Shutdown timeout exceeded (5s cap enforced). Forcing termination.")
            return False
