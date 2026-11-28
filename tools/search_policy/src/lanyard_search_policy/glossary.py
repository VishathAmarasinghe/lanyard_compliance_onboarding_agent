"""Abbreviations written out before a policy search (SPEC-13 decisions log, 2026-11-28).

The cross-encoder does not know that "NIC" is a national identity card. The agent's question
"Can the NIC satisfy the photo ID requirement?" scored 0.015 against the clause that answers it
("a passport, or a national identity card"), under the 0.25 threshold, while the clause was in
the hybrid top 5 (SPEC-23-root-causes.md RC1). Measured: with the full term in brackets after
"NIC" it scored 0.258; with "NIC" replaced by the full term, 0.808. So:

- `spelled_out` replaces each abbreviation: the text for the dense embedding and the reranker;
- `with_full_terms` keeps it and adds the full term: the text for BM25, which still has to match
  clauses that use the short form ("NIC formats").

Only terms the policies themselves use or define (data/policies). A fixed list, applied the
same way every time: not a second search, and the threshold is unchanged.
"""

from __future__ import annotations

import re

GLOSSARY: dict[str, str] = {
    "NIC": "national identity card",
    "BRP": "biometric residence permit",
    "NDA": "non-disclosure agreement",
    "RTW": "right to work",
}

_PATTERN = re.compile(r"\b(" + "|".join(GLOSSARY) + r")(s?)\b")
_BRACKETED = re.compile(
    "("
    + "|".join(re.escape(f) for f in GLOSSARY.values())
    + r")\s*\((?:"
    + "|".join(GLOSSARY)
    + r")s?\)",
    re.IGNORECASE,
)


def with_full_terms(query: str) -> str:
    """Each known abbreviation followed by its full term, once per term, unless the full term
    is already in the query (for BM25)."""
    lowered = query.lower()
    done: set[str] = set()

    def add(match: re.Match[str]) -> str:
        short = match.group(1)
        full = GLOSSARY[short]
        if short in done or full in lowered:
            return match.group(0)
        done.add(short)
        return f"{match.group(0)} ({full})"

    return _PATTERN.sub(add, query)


def spelled_out(query: str) -> str:
    """Each known abbreviation replaced by its full term (for the embedding and the reranker);
    a bracketed short form after the full term is dropped."""
    cleaned = _BRACKETED.sub(lambda m: m.group(1), query)
    return _PATTERN.sub(lambda m: GLOSSARY[m.group(1)] + m.group(2), cleaned)


__all__ = ["GLOSSARY", "spelled_out", "with_full_terms"]
