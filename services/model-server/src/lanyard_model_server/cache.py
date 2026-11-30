"""A bounded cache of pair scores: the same (query, document) pair always scores the same.

A cross-encoder on CPU costs seconds per pair, and the agent asks the same questions about the
same policy chunks on every run of a case (and across cases of one client). Keys are SHA-256
digests of the pair, so the cache holds no policy text or query in memory beyond the digest.

    cache = ScoreCache(max_entries=20_000)
    hits = cache.get_many(pairs)          # [score or None, ...]
    cache.put_many(missed_pairs, scores)
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from collections.abc import Sequence


def pair_key(query: str, document: str) -> bytes:
    digest = hashlib.sha256()
    digest.update(query.encode())
    digest.update(b"\x00")
    digest.update(document.encode())
    return digest.digest()


class ScoreCache:
    """Least-recently-used, in-process; `max_entries=0` turns it off."""

    def __init__(self, max_entries: int) -> None:
        self._max = max_entries
        self._scores: OrderedDict[bytes, float] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def __len__(self) -> int:
        return len(self._scores)

    def get_many(self, pairs: Sequence[tuple[str, str]]) -> list[float | None]:
        found: list[float | None] = []
        for query, document in pairs:
            key = pair_key(query, document)
            score = self._scores.get(key)
            if score is None:
                self.misses += 1
            else:
                self.hits += 1
                self._scores.move_to_end(key)
            found.append(score)
        return found

    def put_many(self, pairs: Sequence[tuple[str, str]], scores: Sequence[float]) -> None:
        if self._max <= 0:
            return
        for (query, document), score in zip(pairs, scores, strict=True):
            key = pair_key(query, document)
            self._scores[key] = score
            self._scores.move_to_end(key)
        while len(self._scores) > self._max:
            self._scores.popitem(last=False)
