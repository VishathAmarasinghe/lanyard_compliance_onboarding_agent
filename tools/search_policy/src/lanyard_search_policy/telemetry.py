"""The `retrieval` span of one policy search (architecture section 23, SPEC-21 R21-1).

    with retrieval(scope) as span:
        result = await search.search(scope, query)
        record_result(span, result)

The agent's `search_policy` tool wraps every search in it, so the span shows in the case's
trace with the collections searched, the filters, top-k, the rerank scores and "no rule found".
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry.trace import Span
from py_common.telemetry import metrics as m
from py_common.telemetry import retrieval_span, set_attributes

from lanyard_search_policy.filters import SearchScope
from lanyard_search_policy.results import SearchResult


@contextmanager
def retrieval(scope: SearchScope, *, top_k: int | None = None) -> Iterator[Span]:
    with retrieval_span(
        client_id=scope.client_id,
        filters={
            "as_of": scope.as_of.isoformat(),
            "country": scope.country,
            "contract_type": scope.contract_type,
        },
        top_k=top_k,
    ) as span:
        yield span


def record_result(span: Any, result: SearchResult, *, client_id: str) -> None:
    collections = sorted(result.collections.values())
    set_attributes(
        span,
        {
            "gen_ai.data_source.id": collections,
            "lanyard.retrieval.collections": collections,
            "lanyard.retrieval.hits": len(result.hits),
            "lanyard.retrieval.rerank_scores": [
                round(h.rerank_score, 4) for h in result.hits if h.rerank_score is not None
            ],
            "lanyard.retrieval.fused_scores": [round(h.fused_score, 5) for h in result.hits],
            "lanyard.retrieval.no_rule_found": result.no_rule_found,
            "lanyard.retrieval.dropped_for_isolation": result.dropped_for_isolation,
            "lanyard.retrieval.degraded": result.degraded,
        },
    )
    m.retrievals.add(
        1,
        {
            "client_id": client_id,
            "no_rule_found": str(result.no_rule_found).lower(),
            "degraded": str(result.degraded).lower(),
        },
    )
