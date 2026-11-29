"""The checks every file goes through, in order (architecture section 10, flow 1 step 4).

1. Size.
2. True type from content (the name is only compared, never trusted).
3. Archive limits: depth, file count, expansion ratio, no encrypted archives. Bombs stop here,
   before anything else touches them.
4. ClamAV `INSTREAM`, for every file whatever its type, so an infected file is always reported
   as infected (and raises a security alert) rather than merely unsupported.
5. Refusals by type: unsupported content, macro-enabled Office types, and anything not
   accepted for the upload's purpose. A policy upload takes PDF, DOCX, Markdown (UTF-8 text
   named `.md` or `.markdown`) and ZIP; a case upload never takes plain text.
6. Archive members, each through every check again, one level of nesting.
7. Office macros and active content (oletools).
8. PDF encryption and active content (PyMuPDF).
9. Images: oriented, re-encoded without metadata, quality measured.

A refusal becomes a failed verdict. A scanner error (`ScannerUnavailable`) propagates, so the
job retries and then dead-letters: no file passes because a check could not run.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from lanyard_contracts.events import FailedVerdict, FailureReason, PassedVerdict
from lanyard_contracts.intake import FileSource, UploadPurpose
from opentelemetry import metrics

from lanyard_scan import archive, images, office, pdf
from lanyard_scan.clamav import ClamVersion, ScanResult
from lanyard_scan.errors import FileRejected, ScannerUnavailable
from lanyard_scan.filetypes import MIME, Detection, Kind, detect, name_mismatch
from lanyard_scan.freshness import Freshness, judge, read_status
from lanyard_scan.settings import ScanSettings

log = logging.getLogger(__name__)

_meter = metrics.get_meter("lanyard.scan")
_signature_age = _meter.create_gauge(
    "lanyard_clamav_signature_age_seconds",
    unit="s",
    description="Age of the ClamAV signature database (stale signatures fail closed)",
)
_updater_silence = _meter.create_gauge(
    "lanyard_clamav_updater_silence_seconds",
    unit="s",
    description="Time since the signature updater's last successful check (ADR-0044)",
)

_EXTENSION = {
    Kind.PDF: "pdf",
    Kind.DOCX: "docx",
    Kind.XLSX: "xlsx",
    Kind.CSV: "csv",
    Kind.MARKDOWN: "md",
}

# What a policy upload may hold (the knowledge screen: PDF, DOCX or Markdown). Markdown has no
# signature: it is UTF-8 text (detected as text, or as CSV when its first line has a comma)
# whose name says Markdown. ZIP is a container; each member is checked against this list.
_POLICY_KINDS = frozenset({Kind.PDF, Kind.DOCX, Kind.ZIP})
_TEXT_KINDS = frozenset({Kind.TEXT, Kind.CSV})
_MARKDOWN_SUFFIXES = (".md", ".markdown")
_POLICY_FORMATS = "a policy must be a PDF, DOCX or Markdown (.md) file"


def _markdown_name(filename: str) -> bool:
    return filename.lower().endswith(_MARKDOWN_SUFFIXES)


class VirusScanner(Protocol):
    async def scan(self, data: bytes) -> ScanResult: ...

    async def version(self) -> ClamVersion: ...


@dataclass(frozen=True)
class Item:
    """A file to check: an uploaded file, or a member unpacked from one."""

    file_id: uuid.UUID
    filename: str
    sha256: str
    source: FileSource
    parent_file_id: uuid.UUID | None


@dataclass(frozen=True)
class CleanCopy:
    key: str
    data: bytes
    content_type: str


@dataclass(frozen=True)
class ScanOutput:
    verdict: PassedVerdict | FailedVerdict
    clean: CleanCopy | None


def member_id(parent: uuid.UUID, path: str) -> uuid.UUID:
    """A stable ID for an archive member, so a redelivered job produces the same verdicts."""
    return uuid.uuid5(parent, path)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Scanner:
    def __init__(
        self,
        settings: ScanSettings,
        clamd: VirusScanner,
        *,
        clock: type[datetime] = datetime,
    ) -> None:
        self._settings = settings
        self._clamd = clamd
        self._clock = clock
        self._checked_at = float("-inf")
        self._age_s: float | None = None
        self._freshness: Freshness | None = None
        self._limits = archive.ArchiveLimits(
            max_members=settings.max_archive_members,
            max_uncompressed_bytes=settings.max_uncompressed_bytes,
            max_expansion_ratio=settings.max_expansion_ratio,
        )

    @property
    def signature_age_s(self) -> float | None:
        """The last signature age read from clamd, for the `scan` span."""
        return self._age_s

    async def ensure_fresh_signatures(self) -> float:
        """The signature age in seconds; `ScannerUnavailable` when the signatures are not
        trusted (R07-3, ADR-0044: `freshness.judge`). A reading is reused for
        `signature_check_interval_s`."""
        now = time.monotonic()
        if (
            self._freshness is None
            or now - self._checked_at >= self._settings.signature_check_interval_s
        ):
            version = await self._clamd.version()
            wall = self._clock.now(UTC)
            path = self._settings.updater_status_file
            status = await asyncio.to_thread(read_status, path) if path else None
            self._freshness = judge(
                self._settings,
                age_s=max((wall - version.signatures_built_at).total_seconds(), 0.0),
                loaded_version=version.database_version,
                status=status,
                now=wall,
            )
            self._age_s = self._freshness.age_s
            self._checked_at = now
            _signature_age.set(self._freshness.age_s)
            if self._freshness.silence_s is not None:
                _updater_silence.set(self._freshness.silence_s)
        if self._freshness.refusal is not None:
            raise ScannerUnavailable(self._freshness.refusal)
        return self._freshness.age_s

    async def scan(
        self,
        item: Item,
        data: bytes,
        *,
        tenant_id: str,
        upload_id: uuid.UUID,
        purpose: UploadPurpose = UploadPurpose.CASE,
    ) -> list[ScanOutput]:
        """Every check for one uploaded file; an archive yields one output per member."""
        await self.ensure_fresh_signatures()
        return await self._scan(
            item,
            data,
            depth=1,
            prefix=f"{tenant_id}/{upload_id}",
            policy=purpose is UploadPurpose.POLICY,
        )

    # ------------------------------------------------------------------------------ internals

    def _failed(
        self,
        item: Item,
        reason: FailureReason,
        detail: str,
        *,
        detection: Detection | None = None,
        true_type: str | None = None,
    ) -> list[ScanOutput]:
        verdict = FailedVerdict(
            file_id=item.file_id,
            filename=item.filename,
            sha256=item.sha256,
            source=item.source,
            parent_file_id=item.parent_file_id,
            name_mismatch=name_mismatch(item.filename, detection) if detection else False,
            reason=reason,
            true_type=true_type or (detection.mime if detection else None),
            detail=detail[:2000] or None,
        )
        log.info("file refused", extra={"file_id": str(item.file_id), "reason": reason.value})
        return [ScanOutput(verdict, None)]

    async def _scan(
        self, item: Item, data: bytes, *, depth: int, prefix: str, policy: bool
    ) -> list[ScanOutput]:
        if len(data) > self._settings.max_file_bytes:
            return self._failed(item, FailureReason.TOO_LARGE, f"{len(data)} bytes")

        detection = await asyncio.to_thread(detect, data)
        members: list[archive.Member] | None = None
        try:
            if detection.kind is Kind.ZIP:
                if depth > self._settings.max_archive_depth:
                    raise FileRejected(FailureReason.ARCHIVE_LIMIT, "archives nested too deeply")
                members = await asyncio.to_thread(archive.unpack, data, self._limits)
                if not members:
                    raise FileRejected(FailureReason.CORRUPT, "the archive holds no files")
            elif detection.kind in {Kind.DOCX, Kind.XLSX}:
                await asyncio.to_thread(archive.check_container_limits, data, self._limits)
        except FileRejected as rejected:
            return self._failed(item, rejected.reason, rejected.detail, detection=detection)

        result = await self._clamd.scan(data)
        if result.infected:
            return self._failed(
                item, FailureReason.INFECTED, f"ClamAV: {result.signature}", detection=detection
            )
        if detection.kind is Kind.UNSUPPORTED:
            return self._failed(
                item, FailureReason.UNSUPPORTED, detection.detail or "", detection=detection
            )
        if detection.kind is Kind.OFFICE_MACRO:
            return self._failed(
                item, FailureReason.MACRO, detection.detail or "", detection=detection
            )
        if policy:
            if detection.kind in _TEXT_KINDS and _markdown_name(item.filename):
                detection = Detection(Kind.MARKDOWN, MIME[Kind.MARKDOWN])
            elif detection.kind not in _POLICY_KINDS:
                return self._failed(
                    item,
                    FailureReason.UNSUPPORTED,
                    f"{detection.mime or detection.kind.value}: {_POLICY_FORMATS}",
                    detection=detection,
                )
        elif detection.kind is Kind.TEXT:
            return self._failed(
                item, FailureReason.UNSUPPORTED, "plain text file", detection=detection
            )

        if members is not None:
            parent = item.parent_file_id or item.file_id
            outputs: list[ScanOutput] = []
            for member in members:
                child = Item(
                    file_id=member_id(item.file_id, member.path),
                    filename=member.path,
                    sha256=_sha256(member.data),
                    source=FileSource.ARCHIVE_MEMBER,
                    parent_file_id=parent,
                )
                outputs.extend(
                    await self._scan(
                        child, member.data, depth=depth + 1, prefix=prefix, policy=policy
                    )
                )
            return outputs

        try:
            return [await self._check_document(item, data, detection, prefix)]
        except FileRejected as rejected:
            return self._failed(
                item,
                rejected.reason,
                rejected.detail,
                detection=detection,
                true_type=rejected.true_type,
            )

    async def _check_document(
        self, item: Item, data: bytes, detection: Detection, prefix: str
    ) -> ScanOutput:
        page_count: int | None = None
        quality = None
        clean_data = data
        content_type = MIME[detection.kind]
        extension = _EXTENSION.get(detection.kind, "bin")

        if detection.kind in {Kind.DOCX, Kind.XLSX}:
            await asyncio.to_thread(office.check_office, data, item.filename)
            if detection.kind is Kind.DOCX:
                page_count = office.docx_page_count(data)
        elif detection.kind is Kind.PDF:
            page_count = (await asyncio.to_thread(pdf.inspect_pdf, data)).page_count
        elif detection.kind in {Kind.JPEG, Kind.PNG, Kind.HEIF}:
            image = await asyncio.to_thread(
                images.normalise,
                data,
                detection.kind,
                max_pixels=self._settings.max_image_pixels,
                jpeg_quality=self._settings.jpeg_quality,
            )
            clean_data, content_type, extension = image.data, image.mime, image.extension
            quality = image.quality
            page_count = 1

        key = f"{prefix}/{item.file_id}.{extension}"
        verdict = PassedVerdict(
            file_id=item.file_id,
            filename=item.filename,
            sha256=item.sha256,
            source=item.source,
            parent_file_id=item.parent_file_id,
            name_mismatch=name_mismatch(item.filename, detection),
            clean_key=key,
            true_type=content_type,
            page_count=page_count,
            image_quality=quality,
        )
        return ScanOutput(verdict, CleanCopy(key, clean_data, content_type))
