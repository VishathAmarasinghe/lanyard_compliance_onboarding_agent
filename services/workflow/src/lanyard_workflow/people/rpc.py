"""`rpc.people`: the API's People writes (SPEC-31 build 3, ADR-0040, ADR-0048).

The API checks that the user may see the client, then asks here, because only the workflow holds
the identity keys: an identity number is encrypted and keyed-hashed exactly as a roster row is
(`people.records`), and a returning person is linked to their last placement. Writes are
idempotent where they can be (the same person and start at the same client is refused as a
duplicate), and every answer carries IDs only, never an identity value; `masked` returns the last
three characters of each number on file.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from lanyard_contracts.api import (
    PeopleRpcOp,
    PeopleRpcRequest,
    PeopleRpcResult,
    PersonCreate,
    PlacementCreate,
)
from py_common.db import Database
from py_common.messaging.rpc import RpcRequestError
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.people import records
from lanyard_workflow.roster.rows import check_identity

log = logging.getLogger(__name__)

QUEUE = "rpc.people"
EDITABLE_STATUSES = {"active", "withdrawn", "completed"}


def _ref(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


def mask(number: str) -> str:
    """`•••••••678`: the last three characters, the rest hidden."""
    return "•" * max(len(number) - 3, 3) + number[-3:]


def _identity(person: PersonCreate) -> tuple[str | None, str | None]:
    if not person.identity_number:
        return None, None
    number, kind, valid = check_identity(person.identity_number)
    wanted = person.identity_kind.value if person.identity_kind else kind
    if wanted == "nic" and (kind != "nic" or not valid):
        raise RpcRequestError("the NIC number is not valid")
    if wanted == "passport" and not number.isalnum():
        raise RpcRequestError("the passport number is not valid")
    if wanted is None:
        raise RpcRequestError("say whether the identity number is a NIC or a passport")
    return number, wanted


async def _client(conn: AsyncConnection, client_id: str) -> Any:
    row = (
        await conn.execute(
            text("SELECT id, country FROM clients WHERE id = :id"), {"id": client_id}
        )
    ).first()
    if row is None:
        raise RpcRequestError("no such client")
    return row


async def _add_placement(
    conn: AsyncConnection,
    tenant: str,
    candidate_id: uuid.UUID,
    placement: PlacementCreate,
) -> uuid.UUID:
    client = await _client(conn, placement.client_id)
    if placement.end_date is not None and placement.end_date < placement.start_date:
        raise RpcRequestError("the end date is before the start date")
    duplicate = (
        await conn.execute(
            text(
                """
                SELECT 1 FROM placements
                 WHERE candidate_id = :c AND client_id = :client AND start_date = :start
                   AND status NOT IN ('withdrawn', 'completed')
                """
            ),
            {"c": candidate_id, "client": client.id, "start": placement.start_date},
        )
    ).first()
    if duplicate is not None:
        raise RpcRequestError("this person already has a placement at this client on that date")
    previous = await records.previous_placement(conn, candidate_id)
    return await records.create_placement(
        conn,
        tenant,
        ref=_ref("PLC"),
        candidate_id=candidate_id,
        client_id=str(client.id),
        country=str(client.country),
        role=placement.role,
        contract_type=placement.contract_type.value,
        start=placement.start_date,
        end=placement.end_date,
        previous_id=previous.id if previous is not None else None,
        location=placement.location,
        pay=placement.pay,
    )


async def _person_exists(conn: AsyncConnection, person_id: uuid.UUID) -> None:
    found = (
        await conn.execute(text("SELECT 1 FROM candidates WHERE id = :id"), {"id": person_id})
    ).first()
    if found is None:
        raise RpcRequestError("no such person")


class PeopleRpc:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def __call__(self, tenant: str, body: bytes) -> bytes:
        try:
            request = PeopleRpcRequest.model_validate_json(body)
        except ValidationError as error:
            raise RpcRequestError(f"not a people request: {error.error_count()} problems") from None
        try:
            keys = records.cipher()
        except records.IdentityKeysMissing:
            log.error("rpc.people refused: identity keys missing")
            raise
        async with self._db.transaction(tenant) as conn:
            result = await self._answer(conn, tenant, request, keys)
        return result.model_dump_json().encode()

    async def _answer(
        self, conn: AsyncConnection, tenant: str, request: PeopleRpcRequest, keys: Any
    ) -> PeopleRpcResult:
        op = request.op
        if op is PeopleRpcOp.CREATE:
            if request.person is None:
                raise RpcRequestError("create needs a person")
            person = request.person
            number, kind = _identity(person)
            candidate = await records.find_or_create_candidate(
                conn,
                tenant,
                records.PersonIn(
                    name=person.full_name.strip(),
                    email=str(person.email).lower() if person.email else None,
                    phone=person.phone,
                    identity=number,
                    identity_kind=kind,
                ),
                keys,
                ref=_ref("PPL"),
            )
            placement_id = await _add_placement(
                conn, tenant, candidate.candidate_id, person.placement
            )
            log.info(
                "person added",
                extra={"person_id": str(candidate.candidate_id), "returning": candidate.returning},
            )
            return PeopleRpcResult(
                person_id=candidate.candidate_id,
                placement_id=placement_id,
                returning=candidate.returning,
            )
        if op is PeopleRpcOp.UPDATE_PLACEMENT:
            if request.placement_id is None or request.placement_update is None:
                raise RpcRequestError("update_placement needs a placement and the fields")
            row = (
                await conn.execute(
                    text(
                        "SELECT candidate_id, start_date, end_date FROM placements WHERE id = :id"
                    ),
                    {"id": request.placement_id},
                )
            ).first()
            if row is None:
                raise RpcRequestError("no such placement")
            fields = request.placement_update.model_dump(
                exclude_none=True, exclude={"pay"}, mode="json"
            )
            if "status" in fields and fields["status"] not in EDITABLE_STATUSES:
                raise RpcRequestError("a placement can be set active, withdrawn or ended")
            start = fields.get("start_date", str(row.start_date))
            end = fields.get("end_date", str(row.end_date) if row.end_date else None)
            if end is not None and start is not None and str(end) < str(start):
                raise RpcRequestError("the end date is before the start date")
            sets = {
                k: v
                for k, v in fields.items()
                if k in ("role", "contract_type", "start_date", "end_date", "status", "location")
            }
            if request.placement_update.pay is not None:
                sets.update(records.pay_columns(request.placement_update.pay))
            if sets:
                casts = {
                    "start_date": "CAST(:start_date AS date)",
                    "end_date": "CAST(:end_date AS date)",
                    "pay_amount": "CAST(:pay_amount AS numeric)",
                }
                assignments = ", ".join(f"{k} = {casts.get(k, ':' + k)}" for k in sets)
                await conn.execute(
                    text(f"UPDATE placements SET {assignments}, updated_at = now() WHERE id = :id"),  # noqa: S608 - keys are from a fixed list
                    {**sets, "id": request.placement_id},
                )
            return PeopleRpcResult(
                person_id=uuid.UUID(str(row.candidate_id)), placement_id=request.placement_id
            )
        person_id = request.person_id
        if person_id is None:
            raise RpcRequestError("the request names no person")
        if op is PeopleRpcOp.ADD_PLACEMENT:
            if request.placement is None:
                raise RpcRequestError("add_placement needs a placement")
            await _person_exists(conn, person_id)
            placement_id = await _add_placement(conn, tenant, person_id, request.placement)
            return PeopleRpcResult(person_id=person_id, placement_id=placement_id)
        if op is PeopleRpcOp.UPDATE_PERSON:
            update = request.person_update
            if update is None:
                raise RpcRequestError("update_person needs the fields to change")
            await _person_exists(conn, person_id)
            fields = update.model_dump(exclude_none=True)
            if "email" in fields and fields["email"] is not None:
                fields["email"] = str(fields["email"]).lower()
            sets = {k: v for k, v in fields.items() if k in ("full_name", "email", "phone")}
            if sets:
                assignments = ", ".join(f"{k} = :{k}" for k in sets)
                await conn.execute(
                    text(f"UPDATE candidates SET {assignments}, updated_at = now() WHERE id = :id"),  # noqa: S608 - keys are from a fixed list
                    {**sets, "id": person_id},
                )
            return PeopleRpcResult(person_id=person_id)
        # MASKED
        found = (
            await conn.execute(
                text("SELECT nic_ciphertext, passport_ciphertext FROM candidates WHERE id = :id"),
                {"id": person_id},
            )
        ).first()
        if found is None:
            raise RpcRequestError("no such person")
        return PeopleRpcResult(
            person_id=person_id,
            nic_masked=mask(keys.decrypt(found.nic_ciphertext)) if found.nic_ciphertext else None,
            passport_masked=(
                mask(keys.decrypt(found.passport_ciphertext)) if found.passport_ciphertext else None
            ),
        )
