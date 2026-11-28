"""Reciprocal rank fusion over several ranked lists (architecture section 12, step 3).

A point's fused score is the sum, over every list it appears in, of 1 / (k + rank), with ranks
counted from 1. Scores from different searches (cosine and BM25) cannot be compared directly;
ranks can, which is why RRF needs no tuning beyond `k`. Fusion runs here, not in Qdrant,
because a search reads two collections (the client's and the shared rules) and Qdrant fuses
within one collection only.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass
class Fused[K: Hashable]:
    key: K
    score: float = 0.0
    best_rank: int = 1_000_000
    ranks: dict[str, int] = field(default_factory=dict)


def rrf[K: Hashable](
    lists: Mapping[str, Sequence[K]], *, k: int = 60, limit: int | None = None
) -> list[Fused[K]]:
    """Fuse named ranked lists; ties go to the better single rank, then the list order."""
    if k < 1:
        raise ValueError("the RRF constant must be at least 1")
    fused: dict[K, Fused[K]] = {}
    first_seen: dict[K, int] = {}
    order = 0
    for name, ranked in lists.items():
        seen: set[K] = set()
        for rank, key in enumerate(ranked, start=1):
            if key in seen:  # a list that repeats a key counts it once, at its best rank
                continue
            seen.add(key)
            entry = fused.get(key)
            if entry is None:
                entry = fused[key] = Fused(key)
                first_seen[key] = order
                order += 1
            entry.score += 1.0 / (k + rank)
            entry.best_rank = min(entry.best_rank, rank)
            entry.ranks[name] = rank
    ranked_all = sorted(fused.values(), key=lambda f: (-f.score, f.best_rank, first_seen[f.key]))
    return ranked_all if limit is None else ranked_all[:limit]
