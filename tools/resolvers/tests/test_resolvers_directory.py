"""The resolver's live client directory: a client added in admin resolves by name at once.

Production showed a new client ("Harbour Health") that `resolve_client` could not match, because
`entities__clients` was only rebuilt by hand. With a `ClientDirectory`, the exact and fuzzy steps
read the `clients` table; no Qdrant is needed for them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lanyard_contracts.knowledge import EntityKind
from lanyard_resolvers import EntityResolver, MatchMethod, ResolutionStatus
from py_common.entities import client_names
from search_testkit import TENANT, HashSparse

CLIENTS = [
    ("harbour-health", "Harbour Health", "LK"),
    ("kestrel-pay", "Kestrel Pay Ltd", "GB"),
]


@dataclass
class Directory:
    rows: list[tuple[str, str, str]]
    calls: int = 0

    async def clients(self, tenant_id: str) -> list[tuple[str, str, str]]:
        assert tenant_id == TENANT
        self.calls += 1
        return list(self.rows)


@dataclass
class _Response:
    points: list[Any] = field(default_factory=list)


class EmptyQdrant:
    """Answers the search step with nothing, and refuses to be scrolled: with a directory, the
    client list must never come from the collection."""

    async def query_batch_points(self, collection_name: str, requests: list[Any]) -> list[Any]:
        return [_Response() for _ in requests]

    async def scroll(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the client list must come from the directory, not Qdrant")


def _resolver(directory: Directory) -> EntityResolver:
    return EntityResolver(
        EmptyQdrant(),  # type: ignore[arg-type]
        dense=None,
        sparse=HashSparse(),
        clients=directory,
    )


async def test_a_new_client_resolves_from_the_directory_by_its_legal_name() -> None:
    directory = Directory(CLIENTS)
    found = await _resolver(directory).resolve_client(TENANT, "Harbour Health (Private) Limited")
    assert found.status is ResolutionStatus.MATCHED
    assert found.entity_id == "harbour-health"
    assert found.method in {MatchMethod.EXACT, MatchMethod.FUZZY}
    assert directory.calls == 1


async def test_the_directory_is_read_each_time_so_a_client_added_later_is_found() -> None:
    directory = Directory(CLIENTS[:1])
    resolver = _resolver(directory)
    missing = await resolver.resolve_client(TENANT, "Kestrel Pay")
    assert missing.status is ResolutionStatus.NOT_FOUND
    directory.rows = list(CLIENTS)
    found = await resolver.resolve_client(TENANT, "Kestrel Pay")
    assert found.status is ResolutionStatus.MATCHED and found.entity_id == "kestrel-pay"


async def test_a_deleted_client_is_never_matched() -> None:
    found = await _resolver(Directory(CLIENTS)).resolve(TENANT, EntityKind.CLIENT, "Lumio")
    assert found.status is ResolutionStatus.NOT_FOUND


def test_company_words_in_brackets_are_dropped_for_the_short_name() -> None:
    assert client_names("acme", "Acme (Pvt) Ltd") == ["Acme (Pvt) Ltd", "Acme (Pvt)", "Acme"]
    assert client_names("harbour-health", "Harbour Health") == ["Harbour Health"]
