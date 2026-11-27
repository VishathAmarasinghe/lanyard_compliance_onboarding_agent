"""Archives as containers only (SPEC-07 R07-2, architecture section 20: ASI05).

A ZIP is opened in memory inside the scan sandbox, within limits on member count, total
expanded size and expansion ratio (per member and overall). Header sizes are never trusted:
every member is read in bounded chunks, so an archive bomb stops at the limit instead of
filling memory. System entries (`__MACOSX/`, `.DS_Store`, `Thumbs.db`, `desktop.ini`) are
skipped without counting. Any encrypted entry makes the whole archive `encrypted`. Each member
that remains becomes its own file and goes through every check, ClamAV included.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath

from lanyard_contracts.events import FailureReason

from lanyard_scan.errors import FileRejected

_SYSTEM_NAMES = {".ds_store", "thumbs.db", "desktop.ini", ".localized"}
_CHUNK = 64 * 1024


@dataclass(frozen=True)
class ArchiveLimits:
    max_members: int
    max_uncompressed_bytes: int
    max_expansion_ratio: float


@dataclass(frozen=True)
class Member:
    path: str
    data: bytes


def is_system_entry(name: str) -> bool:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if any(part == "__MACOSX" for part in parts):
        return True
    base = parts[-1].lower() if parts else ""
    return base in _SYSTEM_NAMES or base.startswith("._")


def _safe_path(name: str) -> str:
    """A display path inside the archive; never used to write to disk."""
    parts = [
        p for p in PurePosixPath(name.replace("\\", "/")).parts if p not in {"", ".", "..", "/"}
    ]
    return "/".join(parts)[-255:] or "member"


def _read_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, budget: int) -> bytes:
    """Read one member, stopping as soon as it passes `budget` bytes."""
    out = bytearray()
    with archive.open(info) as stream:
        while chunk := stream.read(_CHUNK):
            out.extend(chunk)
            if len(out) > budget:
                raise FileRejected(
                    FailureReason.ARCHIVE_LIMIT, "the archive expands past the size limit"
                )
    return bytes(out)


def unpack(data: bytes, limits: ArchiveLimits) -> list[Member]:
    """The archive's members, or `FileRejected` (`archive_limit`, `encrypted`, `corrupt`)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, EOFError) as error:
        raise FileRejected(FailureReason.CORRUPT, f"unreadable ZIP: {error}") from None

    with archive:
        entries = [info for info in archive.infolist() if not info.is_dir()]
        if any(info.flag_bits & 0x1 for info in entries):
            raise FileRejected(FailureReason.ENCRYPTED, "the archive is password-protected")
        members = [info for info in entries if not is_system_entry(info.filename)]
        if len(members) > limits.max_members:
            raise FileRejected(
                FailureReason.ARCHIVE_LIMIT,
                f"{len(members)} files; the limit is {limits.max_members}",
            )
        total = 0
        out: list[Member] = []
        for info in members:
            budget = limits.max_uncompressed_bytes - total
            try:
                content = _read_bounded(archive, info, budget)
            except FileRejected:
                raise
            except (
                zipfile.BadZipFile,
                EOFError,
                NotImplementedError,
                OSError,
                ValueError,
            ) as error:
                raise FileRejected(FailureReason.CORRUPT, f"damaged entry: {error}") from None
            compressed = max(info.compress_size, 1)
            if len(content) / compressed > limits.max_expansion_ratio:
                raise FileRejected(
                    FailureReason.ARCHIVE_LIMIT, "an entry expands past the ratio limit"
                )
            total += len(content)
            out.append(Member(_safe_path(info.filename), content))
        if total / max(len(data), 1) > limits.max_expansion_ratio:
            raise FileRejected(
                FailureReason.ARCHIVE_LIMIT, "the archive expands past the ratio limit"
            )
        return out


def check_container_limits(data: bytes, limits: ArchiveLimits) -> None:
    """Bomb limits for ZIP-based documents (DOCX, XLSX) without unpacking their members."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if any(info.flag_bits & 0x1 for info in entries):
                raise FileRejected(FailureReason.ENCRYPTED, "the document is password-protected")
            declared = sum(info.file_size for info in entries)
            if len(entries) > 10_000 or declared > limits.max_uncompressed_bytes:
                raise FileRejected(FailureReason.ARCHIVE_LIMIT, "the document expands too far")
            # Declared sizes can lie, so also read everything within the same budget.
            total = 0
            for info in entries:
                total += len(_read_bounded(archive, info, limits.max_uncompressed_bytes - total))
            if total / max(len(data), 1) > limits.max_expansion_ratio:
                raise FileRejected(FailureReason.ARCHIVE_LIMIT, "the document expands too far")
    except FileRejected:
        raise
    except (zipfile.BadZipFile, EOFError, NotImplementedError, OSError, ValueError) as error:
        raise FileRejected(FailureReason.CORRUPT, f"damaged document: {error}") from None
