"""The `scan.requested` handler (SPEC-07).

For one file: read it from quarantine, check it, write clean copies, record its marker, publish
`scan.passed` or `scan.failed` for each verdict, then, if the upload is settled, publish
`case.files_ready` (case uploads) or `ingest.requested` (policy uploads: the passed files to
index and the refused ones to record).

The worker has no database, so every effect is idempotent by construction: object keys and
message IDs are derived from the file and upload IDs. A redelivered job finds its marker,
skips the scan, and republishes the same messages, which consumers deduplicate.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Any, Protocol

from lanyard_contracts.events import (
    AnyEnvelope,
    EventPayload,
    FailedVerdict,
    FailureReason,
    FilesReady,
    IngestRequested,
    PassedVerdict,
    ScanFailed,
    ScanPassed,
    ScanRequested,
    ScanRequestedEnvelope,
    build_envelope,
)
from lanyard_contracts.intake import UploadPurpose
from py_common.log import log_context
from py_common.messaging.consumer import StatelessContext
from py_common.messaging.errors import DependencyUnavailable, PermanentError
from py_common.storage import ObjectStore
from py_common.telemetry import current_traceparent, scan_span, set_attributes
from py_common.telemetry import metrics as m

from lanyard_scan.errors import ScannerUnavailable
from lanyard_scan.pipeline import Item, Scanner, ScanOutput
from lanyard_scan.settlement import Marker, Settlement

log = logging.getLogger(__name__)

NAMESPACE = uuid.UUID("6f2b9a1e-3c4d-4e5f-8a9b-0c1d2e3f4a5b")


def message_id(tenant_id: str, kind: str, key: uuid.UUID) -> uuid.UUID:
    """The same message for the same effect, every time (consumers dedupe on it)."""
    return uuid.uuid5(NAMESPACE, f"{tenant_id}:{kind}:{key}")


class EnvelopePublisher(Protocol):
    async def publish(self, envelope: AnyEnvelope, *, routing_key: str | None = None) -> None: ...


class ScanWorker:
    def __init__(
        self,
        scanner: Scanner,
        store: ObjectStore,
        settlement: Settlement,
        publisher: EnvelopePublisher,
        *,
        outage_hold_s: float = 0.0,
    ) -> None:
        self._scanner = scanner
        self._store = store
        self._settlement = settlement
        self._publisher = publisher
        self._outage_hold_s = outage_hold_s

    async def handle(self, context: StatelessContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, ScanRequestedEnvelope):
            raise PermanentError(f"the scan worker cannot handle {envelope.type.value}")
        request = envelope.payload
        file = request.file
        with (
            log_context(upload_id=str(file.upload_id), file_id=str(file.file_id)),
            scan_span(
                file_id=str(file.file_id),
                upload_id=str(file.upload_id),
                tenant_id=envelope.tenant_id,
            ) as span,
        ):
            marker = await self._settlement.read(envelope.tenant_id, file.upload_id, file.file_id)
            replayed = marker is not None
            if marker is None:
                try:
                    marker = await self._check(envelope)
                except ScannerUnavailable as error:
                    if self._outage_hold_s <= 0:
                        raise
                    # Hold, do not drop: the file waits for the scanner (ADR-0044).
                    raise DependencyUnavailable(str(error), hold_s=self._outage_hold_s) from error
            self._record(span, marker, replayed)
            await self._announce(envelope, marker)
            await self._settle(envelope)

    def _record(self, span: Any, marker: Marker, replayed: bool) -> None:
        """Verdict, true file type and signature age on the `scan` span (R21-1)."""
        verdicts = marker.verdicts
        failed = [v for v in verdicts if isinstance(v, FailedVerdict)]
        set_attributes(
            span,
            {
                "lanyard.scan.verdict": "failed" if failed else "passed",
                "lanyard.scan.verdicts": [
                    v.status if isinstance(v, PassedVerdict) else f"failed:{v.reason.value}"
                    for v in verdicts
                ],
                "lanyard.scan.true_type": [v.true_type for v in verdicts if v.true_type],
                "lanyard.scan.files": len(verdicts),
                "lanyard.scan.signature_age_s": getattr(self._scanner, "signature_age_s", None),
                "lanyard.scan.replayed": replayed,
            },
        )
        if replayed:
            return
        for verdict in verdicts:
            reason = verdict.reason.value if isinstance(verdict, FailedVerdict) else "none"
            m.scan_verdicts.add(1, {"status": verdict.status, "reason": reason})

    async def _check(self, envelope: ScanRequestedEnvelope) -> Marker:
        request = envelope.payload
        file = request.file
        item = Item(file.file_id, file.filename, file.sha256, file.source, file.parent_file_id)
        data = await self._store.get(self._store.buckets.quarantine, request.quarantine_key)
        if hashlib.sha256(data).hexdigest() != file.sha256:
            outputs = [
                ScanOutput(
                    FailedVerdict(
                        file_id=file.file_id,
                        filename=file.filename,
                        sha256=file.sha256,
                        source=file.source,
                        parent_file_id=file.parent_file_id,
                        reason=FailureReason.CORRUPT,
                        detail="the stored content does not match its recorded hash",
                    ),
                    None,
                )
            ]
        else:
            outputs = await self._scanner.scan(
                item,
                data,
                tenant_id=envelope.tenant_id,
                upload_id=file.upload_id,
                purpose=file.purpose,
            )
        # Clean copies first, then the marker: a marker always means its copies exist.
        for output in outputs:
            if output.clean is not None:
                await self._store.put(
                    self._store.buckets.clean,
                    output.clean.key,
                    output.clean.data,
                    content_type=output.clean.content_type,
                    metadata={
                        "file-id": str(output.verdict.file_id),
                        "sha256": output.verdict.sha256,
                    },
                )
        marker = Marker(
            file_id=file.file_id,
            purpose=file.purpose,
            case_id=envelope.case_id,
            client_id=request.client_id,
            verdicts=[output.verdict for output in outputs],
        )
        await self._settlement.write(envelope.tenant_id, file.upload_id, marker)
        passed = sum(isinstance(v, PassedVerdict) for v in marker.verdicts)
        log.info("file checked", extra={"passed": passed, "failed": len(marker.verdicts) - passed})
        return marker

    async def _publish(
        self, envelope: ScanRequestedEnvelope, payload: EventPayload, kind: str, key: uuid.UUID
    ) -> None:
        await self._publisher.publish(
            build_envelope(
                payload,
                tenant_id=envelope.tenant_id,
                idempotency_key=f"{kind}:{key}",
                case_id=envelope.case_id,
                traceparent=current_traceparent() or envelope.traceparent,
                message_id=message_id(envelope.tenant_id, kind, key),
            )
        )

    async def _announce(self, envelope: ScanRequestedEnvelope, marker: Marker) -> None:
        file = envelope.payload.file
        for verdict in marker.verdicts:
            if isinstance(verdict, PassedVerdict):
                payload: EventPayload = ScanPassed(
                    upload_id=file.upload_id, purpose=file.purpose, verdict=verdict
                )
                await self._publish(envelope, payload, "scan.passed", verdict.file_id)
            else:
                payload = ScanFailed(
                    upload_id=file.upload_id, purpose=file.purpose, verdict=verdict
                )
                await self._publish(envelope, payload, "scan.failed", verdict.file_id)

    async def _settle(self, envelope: ScanRequestedEnvelope) -> None:
        request: ScanRequested = envelope.payload
        upload_id = request.file.upload_id
        markers = await self._settlement.settled(
            envelope.tenant_id, upload_id, request.expected_file_count
        )
        if markers is None:
            return
        verdicts = [verdict for marker in markers for verdict in marker.verdicts]
        if request.file.purpose is UploadPurpose.POLICY:
            if request.client_id is None:  # the contract forbids it; never drop silently
                raise PermanentError("a policy upload settled without its knowledge scope")
            # Sent even when every file was refused: ingestion records each verdict on the
            # upload, so a refused policy shows as refused instead of scanning forever.
            ingest = IngestRequested(
                upload_id=upload_id,
                client_id=request.client_id,
                files=[v for v in verdicts if isinstance(v, PassedVerdict)],
                refused=[v for v in verdicts if isinstance(v, FailedVerdict)],
            )
            await self._publish(envelope, ingest, "ingest.requested", upload_id)
        else:
            ready = FilesReady(upload_id=upload_id, verdicts=verdicts)
            await self._publish(envelope, ready, "case.files_ready", upload_id)
        log.info("upload settled", extra={"files": len(verdicts)})
