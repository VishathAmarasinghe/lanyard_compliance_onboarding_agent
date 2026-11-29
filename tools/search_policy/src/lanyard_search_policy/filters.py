"""The Qdrant filter every policy search runs with (architecture section 12, retrieval step 2).

Only text that applies to this case is a candidate:

- the case's tenant, and the collection's own scope (the client, or `shared`): isolation
  layer 2, a second check behind the collection chosen from the server-side context;
- active versions only;
- in effect on the case's date: `effective_date` on or before it, and `valid_until` (the next
  version's effective date) after it or unset;
- the case's country and contract type, or text marked `any`;
- for the knowledge test agent only (SPEC-31): the document versions the person selected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from lanyard_contracts.knowledge import ANY
from qdrant_client import models

_SLUG = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")


class ScopeError(PermissionError):
    """A scope that could name a collection other than its own client's."""


@dataclass(frozen=True)
class SearchScope:
    """Who is searching, taken from the server-side tool context, never from the model.

    `client_id` picks the collection (`policies__<client>`); the shared rules are always added.
    `country` and `contract_type` come from the placement, `as_of` from its start date.
    """

    tenant_id: str
    client_id: str
    as_of: date
    country: str | None = None
    contract_type: str | None = None
    document_ids: tuple[str, ...] | None = None
    """Only these policy versions (`knowledge_documents` IDs); None searches every active one.
    The knowledge test agent's source rail (SPEC-31); the case agent never sets it."""

    def __post_init__(self) -> None:
        # `__` separates an alias from its version (`policies__lumio__v2`): a client ID that
        # contains it could name another alias's physical collection (SPEC-12 decisions log).
        for label, value in (("tenant", self.tenant_id), ("client", self.client_id)):
            if not isinstance(value, str) or not _SLUG.match(value) or "__" in value:
                raise ScopeError(f"invalid {label} in search scope: {value!r}")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def policy_filter(scope: SearchScope, *, collection_scope: str) -> models.Filter:
    """The filter for one collection; `collection_scope` is the client or `shared`."""
    day = _midnight(scope.as_of)
    must: list[models.Condition] = [
        models.FieldCondition(key="tenant_id", match=models.MatchValue(value=scope.tenant_id)),
        models.FieldCondition(key="client", match=models.MatchValue(value=collection_scope)),
        models.FieldCondition(key="active", match=models.MatchValue(value=True)),
        models.FieldCondition(key="effective_date", range=models.DatetimeRange(lte=day)),
        models.Filter(
            should=[
                models.IsNullCondition(is_null=models.PayloadField(key="valid_until")),
                models.FieldCondition(key="valid_until", range=models.DatetimeRange(gt=day)),
            ]
        ),
    ]
    if scope.country:
        must.append(
            models.FieldCondition(key="country", match=models.MatchAny(any=[scope.country, ANY]))
        )
    if scope.contract_type:
        must.append(
            models.FieldCondition(
                key="contract_type", match=models.MatchAny(any=[scope.contract_type, ANY])
            )
        )
    if scope.document_ids is not None:
        must.append(
            models.FieldCondition(
                key="document_id", match=models.MatchAny(any=list(scope.document_ids) or [""])
            )
        )
    return models.Filter(must=must)
