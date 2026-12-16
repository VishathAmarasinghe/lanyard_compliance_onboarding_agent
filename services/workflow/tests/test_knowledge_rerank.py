"""The Test knowledge drawer skips the reranker; the case chat keeps it (SPEC-31 decisions log).

The cross-encoder takes over 20 seconds a search on the production CPU, so a drawer question
that needs two or three searches ran past its time limit. The drawer now keeps the fused order.
"""

from __future__ import annotations

from datetime import date
from typing import Any, cast

from lanyard_search_policy import SearchScope, SearchUnavailable
from lanyard_workflow.chat.policy import PolicyScope, PolicyState, PolicyToolkit
from lanyard_workflow.knowledge_chat.agent import KnowledgeAgent, KnowledgeChatSettings

SCOPE = PolicyScope(
    tenant_id="talentbridge",
    client_id=None,
    client_name=None,
    country=None,
    contract_type=None,
    as_of=date(2026, 12, 13),
)


class RecordingSearch:
    """Stands in for `PolicySearch`: records how it was called, then reports the store down."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def search(self, scope: SearchScope, query: str, **options: Any) -> Any:
        self.calls.append({"scope": scope, "query": query, **options})
        raise SearchUnavailable("not needed for this test")


async def _no_step(kind: str, label: str, detail: str | None) -> None:
    return None


def _toolkit(search: RecordingSearch, **options: Any) -> PolicyToolkit:
    return PolicyToolkit(
        search=cast(Any, search), qdrant=cast(Any, None), db=cast(Any, None), **options
    )


async def test_the_policy_tools_rerank_unless_told_not_to() -> None:
    search = RecordingSearch()
    await _toolkit(search).search(SCOPE, PolicyState(), _no_step, "annual holidays")
    assert search.calls[-1]["rerank"] is True

    await _toolkit(search, rerank=False).search(SCOPE, PolicyState(), _no_step, "annual holidays")
    assert search.calls[-1]["rerank"] is False


async def test_the_knowledge_drawer_searches_without_the_reranker_by_default() -> None:
    assert KnowledgeChatSettings().rerank is False

    search = RecordingSearch()
    agent = KnowledgeAgent(
        layer=cast(Any, None),
        search=cast(Any, search),
        qdrant=cast(Any, None),
        db=cast(Any, None),
        prompt=cast(Any, None),
    )
    await agent.policy.search(SCOPE, PolicyState(), _no_step, "annual holidays")
    assert search.calls[-1]["rerank"] is False


async def test_the_reranker_can_be_switched_back_on_for_the_drawer() -> None:
    search = RecordingSearch()
    agent = KnowledgeAgent(
        layer=cast(Any, None),
        search=cast(Any, search),
        qdrant=cast(Any, None),
        db=cast(Any, None),
        prompt=cast(Any, None),
        settings=KnowledgeChatSettings(rerank=True),
    )
    await agent.policy.search(SCOPE, PolicyState(), _no_step, "annual holidays")
    assert search.calls[-1]["rerank"] is True
