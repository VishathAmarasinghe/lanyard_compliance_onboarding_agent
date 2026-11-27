"""When is an upload settled, without a database (SPEC-07 R07-5, REVIEW C10)?

After each uploaded file is checked, the worker writes a marker to the quarantine bucket:
`verdicts/{tenant}/{upload_id}/{file_id}.json`, holding that file's verdicts (one, or one per
archive member). The upload is settled when the markers under its prefix number the upload's
`expected_file_count`. Two workers finishing the last two files at once may both see the
upload settled and both emit `case.files_ready`; it carries a deterministic message ID, so the
workflow's inbox makes the second one harmless.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from lanyard_contracts.common import CaseId, ContractModel, KnowledgeScope
from lanyard_contracts.events import FileVerdict
from lanyard_contracts.intake import UploadPurpose
from py_common.storage import ObjectNotFoundError, ObjectStore
from pydantic import Field, TypeAdapter


class Marker(ContractModel):
    """One checked upload file and what became of it (stored as JSON in quarantine)."""

    file_id: uuid.UUID
    purpose: UploadPurpose
    case_id: CaseId | None = None
    client_id: KnowledgeScope | None = None
    verdicts: list[Annotated[FileVerdict, Field()]]


_MARKERS = TypeAdapter(Marker)


def prefix(tenant_id: str, upload_id: uuid.UUID) -> str:
    return f"verdicts/{tenant_id}/{upload_id}/"


def marker_key(tenant_id: str, upload_id: uuid.UUID, file_id: uuid.UUID) -> str:
    return f"{prefix(tenant_id, upload_id)}{file_id}.json"


class Settlement:
    def __init__(self, store: ObjectStore) -> None:
        self._store = store
        self._bucket = store.buckets.quarantine

    async def read(self, tenant_id: str, upload_id: uuid.UUID, file_id: uuid.UUID) -> Marker | None:
        try:
            raw = await self._store.get(self._bucket, marker_key(tenant_id, upload_id, file_id))
        except ObjectNotFoundError:
            return None
        return _MARKERS.validate_json(raw)

    async def write(self, tenant_id: str, upload_id: uuid.UUID, marker: Marker) -> None:
        await self._store.put(
            self._bucket,
            marker_key(tenant_id, upload_id, marker.file_id),
            marker.model_dump_json().encode(),
            content_type="application/json",
        )

    async def settled(
        self, tenant_id: str, upload_id: uuid.UUID, expected: int
    ) -> list[Marker] | None:
        """Every marker of the upload once all `expected` files are checked, else None."""
        keys = [
            key
            for key in await self._store.list_keys(self._bucket, prefix(tenant_id, upload_id))
            if key.endswith(".json")
        ]
        if len(keys) < expected:
            return None
        markers = [_MARKERS.validate_json(await self._store.get(self._bucket, key)) for key in keys]
        return sorted(markers, key=lambda marker: str(marker.file_id))
