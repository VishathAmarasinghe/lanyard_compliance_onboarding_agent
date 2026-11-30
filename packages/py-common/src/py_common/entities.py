"""How a client becomes a named entity, shared by the ingestion worker and the resolver.

`entities__clients` (built by the ingestion worker) and the resolver's live client directory
(read from the `clients` table by the workflow worker) must give a client exactly the same names,
or a name that matches in one place would miss in the other. Both build them here.

    client_names("northbank", "Northbank Financial Ltd")
    # ["Northbank Financial Ltd", "Northbank Financial", "Northbank"]
"""

from __future__ import annotations

from collections.abc import Iterable

from lanyard_contracts.common import Country
from lanyard_contracts.knowledge import EntityKind, EntityPayload

COMPANY_WORDS = frozenset(
    {
        "telecom",
        "financial",
        "finance",
        "bank",
        "group",
        "ltd",
        "limited",
        "plc",
        "inc",
        "llc",
        "technologies",
        "technology",
        "holdings",
        "private",
        "pvt",
    }
)
"""Trailing words a company name is also known without ("Orbit Telecom" -> "Orbit")."""


def client_names(client_id: str, name: str) -> list[str]:
    """The client's name, the name without trailing company words, and the slug."""
    names = [name]
    words = name.split()
    while len(words) > 1 and words[-1].strip(".,()").lower() in COMPANY_WORDS:
        words = words[:-1]
        names.append(" ".join(words))
    names.append(client_id.replace("-", " ").replace("_", " ").title())
    return list(dict.fromkeys(n for n in names if n))


def client_entities(tenant_id: str, rows: Iterable[tuple[str, str, str]]) -> list[EntityPayload]:
    """(id, name, country) rows from `clients` as entity payloads."""
    entities = []
    for client_id, name, country in rows:
        names = client_names(client_id, name)
        entities.append(
            EntityPayload(
                tenant_id=tenant_id,
                kind=EntityKind.CLIENT,
                entity_id=client_id,
                canonical_name=name,
                names=names,
                country=Country(country),
                text="; ".join(names),
            )
        )
    return entities
