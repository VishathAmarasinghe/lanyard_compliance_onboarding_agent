"""The evaluation's own people and placements, one set per case run.

Every run of every case gets a fresh candidate record and placement, so runs never meet each
other: the sender address is unique (`eval+<case>-<run>-<n>@<domain>`), so matching finds
exactly one active placement; the candidate has no earlier placements, so the agent's
past-placement lookup stays empty; and the per-sender intake limit never trips across runs.

Candidate records carry no identity numbers. The workflow never compares document numbers with
the record (it matches people by sender and keyed hash), and leaving them out keeps the keyed-hash
uniqueness constraint from tying one person's runs together. External references start with
`EVAL-`, so evaluation rows are easy to find and withdraw (`python -m lanyard_eval clean`).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import text

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.stack import Stack

PREFIX = "EVAL-"


@dataclass(frozen=True)
class Fixture:
    sender: str
    candidate_id: uuid.UUID | None
    placement_id: uuid.UUID | None
    external_ref: str


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40]


def sender_address(case: CaseSpec, run_tag: str, iteration: int, variant: str, domain: str) -> str:
    return f"eval+{_slug(case.id)}-{run_tag}-{variant}-{iteration}@{domain}"


def person_name(case: CaseSpec) -> str:
    from data.samples.generator.eval_people import EVAL_PEOPLE
    from data.samples.generator.people import KASUN, NIMAL, PRIYA

    people = {**EVAL_PEOPLE, "kasun": KASUN, "priya": PRIYA, "nimal": NIMAL}
    key = case.candidate or ""
    if key not in people:
        raise KeyError(f"{case.id}: unknown candidate {key!r}")
    return people[key].full_name.title()


async def create_fixture(
    stack: Stack, case: CaseSpec, *, run_tag: str, iteration: int, variant: str
) -> Fixture:
    """The candidate and placement this case run's email will match (none for an unknown
    sender or a client contact's roster)."""
    settings = stack.settings
    ref = f"{PREFIX}{run_tag}-{_slug(case.id)}-{variant}-{iteration}".upper()[:120]
    if case.sender == "orbit_contact":
        return Fixture(settings.orbit_contact, None, None, ref)
    sender = sender_address(case, run_tag, iteration, variant, settings.sender_domain)
    if case.sender == "unknown":
        return Fixture(sender, None, None, ref)
    placement = case.placement
    if placement is None:
        raise ValueError(f"{case.id}: a candidate's email needs a placement")
    async with stack.db() as conn:
        candidate_id = (
            await conn.execute(
                text(
                    """
                    INSERT INTO candidates (tenant_id, external_ref, full_name, email, phone)
                    VALUES (:t, :ref, :name, :email, NULL)
                    RETURNING id
                    """
                ),
                {"t": settings.tenant_id, "ref": ref, "name": person_name(case), "email": sender},
            )
        ).scalar_one()
        placement_id = (
            await conn.execute(
                text(
                    """
                    INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, role,
                                            contract_type, country, location, start_date,
                                            end_date, status)
                    VALUES (:t, :ref, :cand, :client, :role, :contract, :country, :location,
                            :start, :end, 'active')
                    RETURNING id
                    """
                ),
                {
                    "t": settings.tenant_id,
                    "ref": ref,
                    "cand": candidate_id,
                    "client": placement.client,
                    "role": placement.role,
                    "contract": placement.contract_type.value,
                    "country": placement.country.value,
                    "location": placement.location,
                    "start": placement.start_date,
                    "end": placement.end_date,
                },
            )
        ).scalar_one()
    return Fixture(sender, candidate_id, placement_id, ref)


async def withdraw(stack: Stack, *, run_tag: str | None = None) -> int:
    """Mark evaluation placements withdrawn (all of them, or one run's), so they leave the
    coordinators' working set. Cases are left as they are, with their history."""
    pattern = f"{PREFIX}{run_tag.upper()}-%" if run_tag else f"{PREFIX}%"
    async with stack.db() as conn:
        result = await conn.execute(
            text(
                "UPDATE placements SET status = 'withdrawn', updated_at = now() "
                "WHERE external_ref LIKE :p AND status = 'active'"
            ),
            {"p": pattern},
        )
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["PREFIX", "Fixture", "create_fixture", "person_name", "sender_address", "withdraw"]
