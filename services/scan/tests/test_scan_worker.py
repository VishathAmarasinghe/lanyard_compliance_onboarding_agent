"""The scan.requested handler: clean copies, markers, events and settlement (R07-5, R07-6)."""

from __future__ import annotations

import asyncio
import hashlib
import uuid

import pytest
from lanyard_contracts.events import (
    AnyEnvelope,
    EventType,
    FilesReadyEnvelope,
    IngestRequestedEnvelope,
    ScanRequested,
    build_envelope,
)
from lanyard_contracts.intake import FileSource, UploadFile, UploadPurpose
from lanyard_scan.errors import ScannerUnavailable
from lanyard_scan.pipeline import Scanner
from lanyard_scan.settings import ScanSettings
from lanyard_scan.settlement import Settlement
from lanyard_scan.worker import ScanWorker
from py_common.messaging.consumer import StatelessContext
from py_common.messaging.errors import DependencyUnavailable
from scan_samples import FakeClamd, MemoryObjectStore, eicar, image_bytes, pdf_bytes

TENANT = "talentbridge"


class RecordingPublisher:
    def __init__(self) -> None:
        self.published: list[AnyEnvelope] = []

    async def publish(self, envelope: AnyEnvelope, *, routing_key: str | None = None) -> None:
        self.published.append(envelope)

    def of(self, kind: EventType) -> list[AnyEnvelope]:
        return [e for e in self.published if e.type is kind]


def request(
    store: MemoryObjectStore,
    upload_id: uuid.UUID,
    name: str,
    data: bytes,
    expected: int,
    *,
    purpose: UploadPurpose = UploadPurpose.CASE,
    case_id: str | None = None,
) -> StatelessContext:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{TENANT}/{upload_id}/{sha}"
    store.objects[("quarantine", key)] = (data, "application/octet-stream")
    payload = ScanRequested(
        file=UploadFile(
            upload_id=upload_id,
            file_id=uuid.uuid4(),
            sha256=sha,
            filename=name,
            declared_type="application/pdf",
            size=len(data),
            source=FileSource.ATTACHMENT,
            purpose=purpose,
        ),
        quarantine_key=key,
        expected_file_count=expected,
        client_id="lumio" if purpose is UploadPurpose.POLICY else None,
    )
    envelope = build_envelope(
        payload, tenant_id=TENANT, idempotency_key=f"scan:{payload.file.file_id}", case_id=case_id
    )
    return StatelessContext(envelope, 0, "scan.requested")


def worker(store: MemoryObjectStore, clamd: FakeClamd, publisher: RecordingPublisher) -> ScanWorker:
    return ScanWorker(Scanner(ScanSettings(), clamd), store, Settlement(store), publisher)


async def test_an_upload_settles_once_every_file_is_checked(clamd: FakeClamd) -> None:
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    upload = uuid.uuid4()
    scan = worker(store, clamd, publisher)
    await scan.handle(request(store, upload, "degree.pdf", pdf_bytes(), 2, case_id="TB-2026-0142"))
    assert publisher.of(EventType.CASE_FILES_READY) == []
    await scan.handle(request(store, upload, "nic.pdf", eicar(), 2, case_id="TB-2026-0142"))

    (ready,) = publisher.of(EventType.CASE_FILES_READY)
    assert isinstance(ready, FilesReadyEnvelope)
    assert ready.case_id == "TB-2026-0142"
    assert sorted(v.status for v in ready.payload.verdicts) == ["failed", "passed"]
    assert len(publisher.of(EventType.SCAN_PASSED)) == 1
    assert len(publisher.of(EventType.SCAN_FAILED)) == 1
    clean = store.keys("clean")
    assert len(clean) == 1 and clean[0].startswith(f"{TENANT}/{upload}/")


async def test_a_redelivered_job_repeats_the_same_messages_without_rescanning(
    clamd: FakeClamd,
) -> None:
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    scan = worker(store, clamd, publisher)
    context = request(store, uuid.uuid4(), "degree.pdf", pdf_bytes(), 1)
    await scan.handle(context)
    scanned = clamd.scanned
    await scan.handle(context)
    assert clamd.scanned == scanned
    first, second = publisher.of(EventType.CASE_FILES_READY)
    assert first.message_id == second.message_id


async def test_two_workers_finishing_together_emit_the_same_files_ready(clamd: FakeClamd) -> None:
    store = MemoryObjectStore()
    publisher_a, publisher_b = RecordingPublisher(), RecordingPublisher()
    upload = uuid.uuid4()
    a = request(store, upload, "a.pdf", pdf_bytes(pages=1), 2)
    b = request(store, upload, "b.pdf", pdf_bytes(pages=2), 2)
    await asyncio.gather(
        worker(store, clamd, publisher_a).handle(a), worker(store, clamd, publisher_b).handle(b)
    )
    ready = publisher_a.of(EventType.CASE_FILES_READY) + publisher_b.of(EventType.CASE_FILES_READY)
    assert ready, "at least one worker sees the upload settled"
    assert len({envelope.message_id for envelope in ready}) == 1, "one message ID: one case update"


async def test_policy_uploads_go_to_ingestion_with_passed_files_only(clamd: FakeClamd) -> None:
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    upload = uuid.uuid4()
    scan = worker(store, clamd, publisher)
    await scan.handle(
        request(store, upload, "policy.pdf", pdf_bytes(), 2, purpose=UploadPurpose.POLICY)
    )
    await scan.handle(request(store, upload, "bad.pdf", eicar(), 2, purpose=UploadPurpose.POLICY))
    assert publisher.of(EventType.CASE_FILES_READY) == []
    (ingest,) = publisher.of(EventType.INGEST_REQUESTED)
    assert isinstance(ingest, IngestRequestedEnvelope)
    assert ingest.payload.client_id == "lumio"
    assert [f.filename for f in ingest.payload.files] == ["policy.pdf"]
    assert [f.filename for f in ingest.payload.refused] == ["bad.pdf"]


async def test_a_policy_upload_with_every_file_refused_still_settles(clamd: FakeClamd) -> None:
    # Ingestion records the refusal, so the knowledge screen never shows it as scanning forever.
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    upload = uuid.uuid4()
    await worker(store, clamd, publisher).handle(
        request(store, upload, "notes.txt", b"plain words", 1, purpose=UploadPurpose.POLICY)
    )
    (ingest,) = publisher.of(EventType.INGEST_REQUESTED)
    assert isinstance(ingest, IngestRequestedEnvelope)
    assert ingest.payload.files == []
    (refused,) = ingest.payload.refused
    assert refused.filename == "notes.txt"
    assert refused.reason.value == "unsupported"


async def test_a_markdown_policy_reaches_ingestion(clamd: FakeClamd) -> None:
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    upload = uuid.uuid4()
    data = b"# Policy\n\nVersion: 1.0\nEffective date: 2026-01-01\n"
    await worker(store, clamd, publisher).handle(
        request(store, upload, "policy.md", data, 1, purpose=UploadPurpose.POLICY)
    )
    (ingest,) = publisher.of(EventType.INGEST_REQUESTED)
    assert isinstance(ingest, IngestRequestedEnvelope)
    (file,) = ingest.payload.files
    assert file.true_type == "text/markdown"
    assert ingest.payload.refused == []


async def test_with_clamav_down_nothing_reaches_clean_and_nothing_settles(clamd: FakeClamd) -> None:
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    clamd.down = True
    with pytest.raises(ScannerUnavailable):
        await worker(store, clamd, publisher).handle(
            request(store, uuid.uuid4(), "nic.jpg", image_bytes("JPEG"), 1)
        )
    assert store.keys("clean") == []
    assert [k for k in store.keys("quarantine") if k.startswith("verdicts/")] == []
    assert publisher.published == []


async def test_a_scanner_outage_holds_the_file_instead_of_dropping_it(clamd: FakeClamd) -> None:
    """ADR-0044: the consumer holds the message (DependencyUnavailable) while the scanner is
    down; nothing is passed, stored or announced meanwhile."""
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    clamd.down = True
    scan = ScanWorker(
        Scanner(ScanSettings(), clamd), store, Settlement(store), publisher, outage_hold_s=86400
    )
    with pytest.raises(DependencyUnavailable) as held:
        await scan.handle(request(store, uuid.uuid4(), "nic.pdf", pdf_bytes(), 1))
    assert held.value.hold_s == 86400
    assert isinstance(held.value.__cause__, ScannerUnavailable)
    assert publisher.published == [] and store.keys("clean") == []


async def test_content_that_does_not_match_its_hash_fails_as_corrupt(clamd: FakeClamd) -> None:
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    context = request(store, uuid.uuid4(), "nic.pdf", pdf_bytes(), 1)
    envelope = context.envelope
    assert envelope.type is EventType.SCAN_REQUESTED
    store.objects[("quarantine", envelope.payload.quarantine_key)] = (b"tampered", "x")  # type: ignore[union-attr]
    await worker(store, clamd, publisher).handle(context)
    (failed,) = publisher.of(EventType.SCAN_FAILED)
    assert failed.payload.verdict.reason.value == "corrupt"  # type: ignore[union-attr]
    assert store.keys("clean") == []


def test_message_ids_are_stable() -> None:
    from lanyard_scan.worker import message_id

    upload = uuid.uuid4()
    assert message_id(TENANT, "case.files_ready", upload) == message_id(
        TENANT, "case.files_ready", upload
    )
    assert message_id(TENANT, "case.files_ready", upload) != message_id(
        "rival", "case.files_ready", upload
    )


async def test_each_file_is_a_scan_span_in_the_uploads_trace(clamd: FakeClamd) -> None:
    """SPEC-21 R21-1: `scan` carries the verdict, the true file type and the signature age, and
    joins the trace the request carried; the events it publishes continue that trace."""
    from py_common.telemetry import continue_trace, current_traceparent, trace_id_of, workflow_span
    from py_common.telemetry.testing import capture_spans

    spans = capture_spans()
    store, publisher = MemoryObjectStore(), RecordingPublisher()
    scan = worker(store, clamd, publisher)
    with workflow_span("webhook"):
        traceparent = current_traceparent()
    with continue_trace(traceparent):
        await scan.handle(request(store, uuid.uuid4(), "degree.pdf", pdf_bytes(), 1))
    (span,) = [s for s in spans.get_finished_spans() if s.name == "scan"]
    attributes = span.attributes or {}
    assert f"{span.context.trace_id:032x}" == trace_id_of(traceparent)
    assert attributes["lanyard.scan.verdict"] == "passed"
    assert list(attributes["lanyard.scan.true_type"]) == ["application/pdf"]  # type: ignore[arg-type]
    assert float(attributes["lanyard.scan.signature_age_s"]) >= 0  # type: ignore[arg-type]
    assert attributes["lanyard.scan.replayed"] is False
    assert all(trace_id_of(e.traceparent) == trace_id_of(traceparent) for e in publisher.published)
