"""The `ingest.requested` handler (SPEC-12): policy files that passed their scan get indexed.

The scan worker publishes `ingest.requested` once a policy upload settles, with the files that
passed (REVIEW C12) and the ones it refused. The handler first records every verdict on the
upload, so the knowledge screen shows a refused policy as refused and a passed one as being
indexed; then it reads each passed file's clean copy and runs one ingestion job for the
message's scope.

The verdicts are written in a short transaction of their own, committed before the job starts,
not in the consumer's transaction: that one commits only when the handler returns, so the screen
would show "Scanning" for the whole job, minutes for a long PDF. Writing them again on a
redelivery sets the same values, so committing early is safe.

The consumer's inbox makes a redelivered message a no-op once handled; a job that failed midway
is safe to run again, because it builds a fresh collection version and moves the alias only when
that version is complete.

When a failure is the last one (the consumer dead-letters the message: `gives_up`), the handler
first leaves a final state the knowledge screen can show, in its own transaction since the
consumer's rolls back: the upload's versions still `ingesting` become `failed`, and each file
gets an `ingest_failure_reason`. Without it they showed "Ingesting" forever.
"""

from __future__ import annotations

import logging
from uuid import UUID

from lanyard_contracts.events import FailedVerdict, IngestRequestedEnvelope, PassedVerdict
from py_common.db import Database
from py_common.log import log_context
from py_common.messaging.consumer import MessageContext, gives_up
from py_common.messaging.errors import PermanentError
from py_common.storage import ObjectStore

from lanyard_ingestion import registry
from lanyard_ingestion.pipeline import PolicyIngestor, PolicySource

log = logging.getLogger(__name__)


class IngestWorker:
    def __init__(self, ingestor: PolicyIngestor, store: ObjectStore, db: Database) -> None:
        self._ingestor = ingestor
        self._store = store
        self._db = db

    async def handle(self, context: MessageContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, IngestRequestedEnvelope):
            raise PermanentError(f"the ingestion worker cannot handle {envelope.type.value}")
        request = envelope.payload
        with log_context(upload_id=str(request.upload_id), scope=request.client_id):
            verdicts: list[PassedVerdict | FailedVerdict] = [*request.files, *request.refused]
            async with self._db.transaction(envelope.tenant_id) as connection:
                for verdict in verdicts:
                    await registry.record_scan_verdict(connection, request.upload_id, verdict)
            if request.refused:
                log.warning(
                    "policy files refused by the scan",
                    extra={"refused": [v.reason.value for v in request.refused]},
                )
            if not request.files:
                return
            stated_version, stated_effective = await registry.upload_metadata(
                context.connection, request.upload_id
            )
            sources = []
            for verdict in request.files:
                data = await self._store.get(self._store.buckets.clean, verdict.clean_key)
                sources.append(
                    PolicySource(
                        filename=verdict.filename,
                        data=data,
                        mime=verdict.true_type,
                        upload_id=request.upload_id,
                        file_id=verdict.file_id,
                        clean_key=verdict.clean_key,
                        stated_version=stated_version,
                        stated_effective_date=stated_effective,
                    )
                )
            try:
                result = await self._ingestor.ingest(envelope.tenant_id, request.client_id, sources)
            except Exception as error:
                if gives_up(error, context.attempt, envelope.occurred_at):
                    await self._give_up(envelope.tenant_id, request.upload_id, sources, error)
                raise
            for failed in result.failed:
                if failed.file_id is not None and not failed.registered:
                    await registry.record_ingest_failure(
                        context.connection, request.upload_id, failed.file_id, failed.reason
                    )
            if result.collection is None:
                log.warning(
                    "no policy file of the upload could be ingested",
                    extra={"failed": [f.reason for f in result.failed]},
                )

    async def _give_up(
        self, tenant_id: str, upload_id: UUID, sources: list[PolicySource], error: Exception
    ) -> None:
        reason = f"indexing stopped after its last retry ({type(error).__name__}); upload it again"
        async with self._db.transaction(tenant_id) as connection:
            failed = await registry.fail_unfinished(connection, upload_id)
            for source in sources:
                if source.file_id is not None:
                    await registry.record_ingest_failure(
                        connection, upload_id, source.file_id, reason
                    )
        log.warning(
            "ingestion given up; its versions are marked failed",
            extra={"versions": failed, "error": type(error).__name__},
        )
