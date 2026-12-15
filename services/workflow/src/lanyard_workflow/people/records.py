"""The one way a candidate and a placement are written (SPEC-31 build 3; SPEC-19 R19-2).

Used by the roster importer for each roster row and by `rpc.people` for *Add person*, so a person
added by hand and a person from a roster produce the same rows:

- an identity number is stored encrypted (`IdentityCipher.encrypt`, AES-256-GCM) next to its
  keyed hash (`keyed_hash`, HMAC-SHA256), never in clear;
- a returning person is found by that hash (the unique index `uq_candidates_<kind>_hmac`), and
  their new placement links the last one (`previous_placement_id`);
- a placement's country is its client's.

Adding a placement never opens a case: the case starts when documents arrive (as today), or for a
roster row, from the importer.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from lanyard_contracts.documents import Pay
from lanyard_db.identity import IdentityCipher, IdentityKeyError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

NO_ROLE = "Not given"


class IdentityKeysMissing(RuntimeError):  # noqa: N818 - reads as a state
    """The identity keys are not configured; nothing can be written."""


def cipher() -> IdentityCipher:
    try:
        return IdentityCipher.from_env()
    except IdentityKeyError as error:
        raise IdentityKeysMissing(f"people need the identity keys: {error}") from None


@dataclass(frozen=True)
class PersonIn:
    """A person as given: by a roster row or the *Add person* form."""

    name: str
    email: str | None = None
    phone: str | None = None
    identity: str | None = None
    identity_kind: str | None = None
    """`nic` or `passport`; set whenever `identity` is."""


@dataclass(frozen=True)
class Candidate:
    candidate_id: uuid.UUID
    returning: bool


def identity_column(kind: str | None) -> str:
    return "passport_hmac" if kind == "passport" else "nic_hmac"


async def find_by_identity(
    conn: AsyncConnection, person: PersonIn, keys: IdentityCipher
) -> uuid.UUID | None:
    if not person.identity:
        return None
    column = identity_column(person.identity_kind)
    found = (
        await conn.execute(
            text(f"SELECT id FROM candidates WHERE {column} = :h ORDER BY created_at LIMIT 1"),  # noqa: S608 - column is one of two literals
            {"h": keys.keyed_hash(person.identity)},
        )
    ).scalar_one_or_none()
    return uuid.UUID(str(found)) if found is not None else None


async def find_or_create_candidate(
    conn: AsyncConnection, tenant: str, person: PersonIn, keys: IdentityCipher, *, ref: str
) -> Candidate:
    """The candidate with the same identity hash, or a new one under `ref`."""
    found = await find_by_identity(conn, person, keys)
    if found is not None:
        # A returning person keeps their record; contact details only fill gaps.
        await conn.execute(
            text(
                """
                UPDATE candidates
                   SET email = COALESCE(email, :email), phone = COALESCE(phone, :phone),
                       updated_at = now()
                 WHERE id = :id
                """
            ),
            {"id": found, "email": person.email or None, "phone": person.phone or None},
        )
        return Candidate(found, True)
    nic = person.identity if person.identity and person.identity_kind == "nic" else None
    passport = person.identity if person.identity and person.identity_kind == "passport" else None
    created = (
        await conn.execute(
            text(
                """
                INSERT INTO candidates (tenant_id, external_ref, full_name, email, phone,
                                        nic_ciphertext, nic_hmac, passport_ciphertext,
                                        passport_hmac)
                VALUES (:t, :ref, :name, :email, :phone, :nic, :nic_h, :pp, :pp_h)
                ON CONFLICT (tenant_id, external_ref) DO UPDATE SET updated_at = now()
                RETURNING id
                """
            ),
            {
                "t": tenant,
                "ref": ref,
                "name": person.name,
                "email": person.email or None,
                "phone": person.phone or None,
                "nic": keys.encrypt(nic) if nic else None,
                "nic_h": keys.keyed_hash(nic) if nic else None,
                "pp": keys.encrypt(passport) if passport else None,
                "pp_h": keys.keyed_hash(passport) if passport else None,
            },
        )
    ).scalar_one()
    return Candidate(uuid.UUID(str(created)), False)


async def previous_placement(conn: AsyncConnection, candidate_id: uuid.UUID) -> Any:
    """The person's latest placement at any client, or None."""
    return (
        await conn.execute(
            text(
                """
                SELECT p.id, p.client_id, cl.name AS client_name, p.role, p.start_date
                  FROM placements p LEFT JOIN clients cl ON cl.id = p.client_id
                 WHERE p.candidate_id = :c ORDER BY p.start_date DESC LIMIT 1
                """
            ),
            {"c": candidate_id},
        )
    ).first()


def pay_columns(pay: Pay | None) -> dict[str, str | None]:
    """A placement's pay as its three columns: all set, or all NULL (SPEC-38)."""
    if pay is None:
        return {"pay_amount": None, "pay_currency": None, "pay_period": None}
    return {
        "pay_amount": str(pay.amount),
        "pay_currency": str(pay.currency),
        "pay_period": pay.period.value,
    }


async def create_placement(
    conn: AsyncConnection,
    tenant: str,
    *,
    ref: str,
    candidate_id: uuid.UUID,
    client_id: str,
    country: str,
    role: str | None,
    contract_type: str,
    start: date,
    end: date | None = None,
    previous_id: uuid.UUID | None = None,
    location: str | None = None,
    pay: Pay | None = None,
) -> uuid.UUID:
    created = (
        await conn.execute(
            text(
                """
                INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, role,
                                        contract_type, country, start_date, end_date, status,
                                        previous_placement_id, location, pay_amount,
                                        pay_currency, pay_period)
                VALUES (:t, :ref, :cand, :client, :role, :contract, :country, :start, :end,
                        'active', :previous, :location, CAST(:pay_amount AS numeric),
                        :pay_currency, :pay_period)
                ON CONFLICT (tenant_id, external_ref) DO UPDATE SET updated_at = now()
                RETURNING id
                """
            ),
            {
                "t": tenant,
                "ref": ref,
                "cand": candidate_id,
                "client": client_id,
                "role": (role or NO_ROLE)[:200],
                "contract": contract_type,
                "country": country,
                "start": start,
                "end": end,
                "previous": previous_id,
                "location": location,
                **pay_columns(pay),
            },
        )
    ).scalar_one()
    return uuid.UUID(str(created))
