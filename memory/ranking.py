"""
jarvis/memory/ranking.py
────────────────────────
Hybrid Weighted Ranking engine for memory retrieval:
  • Semantic Vector:       0.50
  • Lexical Matching:      0.20
  • Temporal Recency:      0.15 (exponential decay, 30-day half-life)
  • Provenance/Importance: 0.15
"""
from __future__ import annotations

import math
import re
import time
from typing import Dict, List, Optional, Set

from jarvis.memory.types import MemoryChunk, MemoryProvenance

# ── Canonical Ranking Weights ──────────────────────────────────────────────────
WEIGHT_SEMANTIC   = 0.50
WEIGHT_LEXICAL    = 0.20
WEIGHT_RECENCY    = 0.15
WEIGHT_PROVENANCE = 0.15

HALF_LIFE_DAYS    = 30.0
HALF_LIFE_SECONDS = HALF_LIFE_DAYS * 86_400.0
DECAY_LAMBDA      = math.log(2) / HALF_LIFE_SECONDS  # ln(2) / t_half

# Baseline weight by provenance class
PROVENANCE_BASE_SCORES: Dict[MemoryProvenance, float] = {
    MemoryProvenance.USER_EXPLICIT:   1.00,
    MemoryProvenance.SYSTEM_DERIVED:  0.85,
    MemoryProvenance.MODEL_INFERRED:  0.70,
    MemoryProvenance.EXTERNAL_SOURCE: 0.50,
}


def _tokenize(text: str) -> Set[str]:
    """Tokenize lowercased text into alphanumeric words."""
    clean = re.sub(r"[^\w\s]", " ", text.lower())
    return {w for w in clean.split() if len(w) > 1}


def calculate_lexical_score(query_tokens: Set[str], doc_tokens: Set[str]) -> float:
    """
    Bounded lexical overlap score.
    Returns 1.0 for complete query containment, with exact match boost.
    """
    if not query_tokens or not doc_tokens:
        return 0.0
    overlap = len(query_tokens & doc_tokens)
    if not overlap:
        return 0.0
    # Jaccard + Query coverage hybrid
    query_cov = overlap / len(query_tokens)
    jaccard = overlap / len(query_tokens | doc_tokens)
    return min(1.0, 0.7 * query_cov + 0.3 * jaccard)


def calculate_recency_score(created_at_ts: float, now_ts: float) -> float:
    """
    Exponential temporal decay score with a canonical 30-day half-life.
    S_recency = exp(-lambda * delta_t). Always returns in [0.0, 1.0].
    """
    delta_t = max(0.0, now_ts - created_at_ts)
    return math.exp(-DECAY_LAMBDA * delta_t)


def calculate_provenance_score(provenance: MemoryProvenance, importance: float) -> float:
    """
    Combines immutable provenance hierarchy with user/system assigned importance (1-10).
    Normalized to [0.0, 1.0].
    """
    base = PROVENANCE_BASE_SCORES.get(provenance, 0.70)
    # importance is 1 to 10; default 5. Maps [1..10] -> [0.8..1.2]
    norm_imp = max(1.0, min(10.0, float(importance)))
    multiplier = 0.8 + (norm_imp - 1.0) * (0.4 / 9.0)
    return min(1.0, base * multiplier)


def rank_memory_chunks(
    chunks: List[MemoryChunk],
    query: str,
    top_k: Optional[int] = None,
    now_ts: float = 0.0,
) -> List[MemoryChunk]:
    """
    Apply Hybrid Weighted Ranking across all candidate chunks.
    Mutates each chunk's `score` with the combined composite score and returns sorted descending.
    If top_k is specified, returns at most top_k chunks.
    """
    if not chunks:
        return []

    now = now_ts or time.time()
    query_tokens = _tokenize(query)

    for chunk in chunks:
        # 1. Semantic vector similarity (normalized [0, 1])
        s_vector = max(0.0, min(1.0, float(chunk.score)))

        # 2. Lexical score
        doc_tokens = _tokenize(chunk.content)
        s_lexical = calculate_lexical_score(query_tokens, doc_tokens)

        # 3. Recency score
        ts = chunk.created_at.timestamp() if hasattr(chunk.created_at, "timestamp") else now
        s_recency = calculate_recency_score(ts, now)

        # 4. Provenance & importance score
        imp = float(chunk.metadata.get("importance", 5.0))
        s_prov = calculate_provenance_score(chunk.provenance, imp)

        composite = (
            WEIGHT_SEMANTIC   * s_vector +
            WEIGHT_LEXICAL    * s_lexical +
            WEIGHT_RECENCY    * s_recency +
            WEIGHT_PROVENANCE * s_prov
        )

        chunk.score = round(composite, 4)
        chunk.metadata["score_breakdown"] = {
            "vector": round(s_vector, 4),
            "lexical": round(s_lexical, 4),
            "recency": round(s_recency, 4),
            "provenance": round(s_prov, 4),
            "composite": chunk.score,
        }

    chunks.sort(key=lambda c: c.score, reverse=True)
    if top_k is not None:
        return chunks[:top_k]
    return chunks
