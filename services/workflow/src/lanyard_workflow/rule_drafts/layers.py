"""The rule layers in force for a client: its country's, the agency's and its own.

The case agent's `load_requirements` merges the layers for one contract type, so a requirement
for contractors only disappears from a permanent placement's list. A draft needs every layer
whole and apart: the inherited items to tighten or repeat (whatever their contract types), and
the client's own version to diff against. Each layer is its newest version effective on the
day, as `load_requirements` chooses them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from lanyard_contracts.common import DocumentType
from lanyard_contracts.settings import Requirement, RequirementConditions, RuleLayer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class LayersError(RuntimeError):
    """A stored requirement no longer validates as the contract (a data problem)."""


@dataclass(frozen=True)
class Layer:
    layer: RuleLayer
    version: int
    effective_date: date
    requirements: tuple[Requirement, ...]

    def get(self, requirement_id: str) -> Requirement | None:
        return next((r for r in self.requirements if r.requirement_id == requirement_id), None)


@dataclass(frozen=True)
class RulesInForce:
    client_id: str
    country: str | None
    as_of: date
    country_layer: Layer | None = None
    agency: Layer | None = None
    client: Layer | None = None
    labels: dict[str, str] = field(default_factory=dict)

    @property
    def shared(self) -> tuple[Layer, ...]:
        return tuple(layer for layer in (self.country_layer, self.agency) if layer is not None)

    def inherited(self, requirement_id: str) -> list[tuple[Layer, Requirement]]:
        """Every shared layer's item with this ID, country first."""
        out = []
        for layer in self.shared:
            found = layer.get(requirement_id)
            if found is not None:
                out.append((layer, found))
        return out

    def inherited_items(self) -> list[tuple[Layer, Requirement]]:
        return [(layer, req) for layer in self.shared for req in layer.requirements]

    def versions(self) -> str:
        parts = []
        if self.country_layer is not None:
            parts.append(f"country:{self.country} v{self.country_layer.version}")
        if self.agency is not None:
            parts.append(f"agency v{self.agency.version}")
        if self.client is not None:
            parts.append(f"{self.client_id} v{self.client.version}")
        return ", ".join(parts)


def accepted(requirement: Requirement) -> frozenset[DocumentType]:
    return frozenset({requirement.document_type, *requirement.conditions.accepted_types})


def contracts_overlap(a: Requirement, b: Requirement) -> bool:
    """Whether two requirements can apply to the same placement (empty means every contract)."""
    if not a.contract_types or not b.contract_types:
        return True
    return bool(set(a.contract_types) & set(b.contract_types))


def requirement_of(row: Any) -> Requirement:
    try:
        return Requirement(
            requirement_id=row.requirement_id,
            title=row.title,
            document_type=DocumentType(row.document_type),
            contract_types=list(row.contract_types or []),
            conditions=RequirementConditions.model_validate(
                {k: v for k, v in dict(row.conditions or {}).items() if v is not None}
            ),
            required_checks=list(row.required_checks or []),
            coordinator_verification=bool(row.coordinator_verification),
        )
    except ValueError as error:
        raise LayersError(f"invalid requirement {row.requirement_id}: {error}") from None


async def _layer(
    conn: AsyncConnection, *, layer: RuleLayer, scope: str, country: str | None, as_of: date
) -> Layer | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT id, version, effective_date FROM rule_sets
                 WHERE layer = :layer AND scope = :scope
                   AND (CAST(:country AS text) IS NULL OR country = :country)
                   AND effective_date <= :as_of
                 ORDER BY version DESC LIMIT 1
                """
            ),
            {"layer": layer.value, "scope": scope, "country": country, "as_of": as_of},
        )
    ).first()
    if row is None:
        return None
    rows = (
        await conn.execute(
            text(
                """
                SELECT requirement_id, title, document_type, contract_types, conditions,
                       required_checks, coordinator_verification
                  FROM requirements WHERE rule_set_id = :id ORDER BY requirement_id
                """
            ),
            {"id": row.id},
        )
    ).all()
    return Layer(
        layer=layer,
        version=int(row.version),
        effective_date=row.effective_date,
        requirements=tuple(requirement_of(r) for r in rows),
    )


async def load_rules_in_force(
    conn: AsyncConnection, client_id: str, country: str | None, as_of: date
) -> RulesInForce:
    """The three layers in force on `as_of` (the country layer only when the client has one)."""
    country_layer = (
        await _layer(conn, layer=RuleLayer.COUNTRY, scope="shared", country=country, as_of=as_of)
        if country
        else None
    )
    agency = await _layer(conn, layer=RuleLayer.AGENCY, scope="shared", country=None, as_of=as_of)
    client = await _layer(conn, layer=RuleLayer.CLIENT, scope=client_id, country=None, as_of=as_of)
    return RulesInForce(
        client_id=client_id,
        country=country,
        as_of=as_of,
        country_layer=country_layer,
        agency=agency,
        client=client,
    )
