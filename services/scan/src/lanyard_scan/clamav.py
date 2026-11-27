"""A small async client for the ClamAV daemon (clamd) over TCP (SPEC-07 commit 2).

Uses the documented `z`-prefixed (NUL-terminated) commands: `zPING`, `zVERSION` and
`zINSTREAM`, which streams the file as length-prefixed chunks ending with a zero-length chunk.
Anything other than a clear `OK` or `FOUND` answer, including a timeout or a refused
connection, raises `ScannerUnavailable`: the file is never passed on an error (fail closed).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from lanyard_scan.errors import ScannerUnavailable

_CHUNK = 64 * 1024
_VERSION = re.compile(r"^ClamAV (?P<engine>[^/]+)/(?P<db>\d+)/(?P<date>.+)$")


@dataclass(frozen=True)
class ClamVersion:
    engine: str
    database_version: int
    signatures_built_at: datetime


@dataclass(frozen=True)
class ScanResult:
    infected: bool
    signature: str | None = None


def parse_version(answer: str) -> ClamVersion:
    match = _VERSION.match(answer.strip())
    if not match:
        raise ScannerUnavailable(f"unexpected VERSION answer: {answer[:100]!r}")
    try:
        built = datetime.strptime(match["date"].strip(), "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
    except ValueError:
        raise ScannerUnavailable("could not read the signature date") from None
    return ClamVersion(match["engine"], int(match["db"]), built)


def parse_scan(answer: str) -> ScanResult:
    text = answer.strip()
    if text.endswith(" OK") or text == "stream: OK":
        return ScanResult(infected=False)
    if text.endswith(" FOUND"):
        signature = text.removeprefix("stream:").removesuffix("FOUND").strip()
        return ScanResult(infected=True, signature=signature[:200] or "unknown")
    raise ScannerUnavailable(f"clamd could not scan the file: {text[:200]}")


class ClamdClient:
    def __init__(self, host: str, port: int, *, timeout_s: float = 60.0) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout_s

    async def _exchange(self, command: bytes, payload: bytes | None = None) -> str:
        try:
            return await asyncio.wait_for(self._talk(command, payload), timeout=self._timeout)
        except ScannerUnavailable:
            raise
        except (OSError, TimeoutError, asyncio.IncompleteReadError) as error:
            raise ScannerUnavailable(
                f"clamd unreachable: {type(error).__name__}: {error}"
            ) from None

    async def _talk(self, command: bytes, payload: bytes | None) -> str:
        reader, writer = await asyncio.open_connection(self._host, self._port)
        try:
            writer.write(command)
            if payload is not None:
                view = memoryview(payload)
                for start in range(0, len(view), _CHUNK):
                    chunk = view[start : start + _CHUNK]
                    writer.write(len(chunk).to_bytes(4, "big"))
                    writer.write(chunk)
                    await writer.drain()
                writer.write((0).to_bytes(4, "big"))
            await writer.drain()
            answer = await reader.readuntil(b"\0")
            return answer.rstrip(b"\0").decode("utf-8", "replace")
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def ping(self) -> bool:
        return (await self._exchange(b"zPING\0")).strip() == "PONG"

    async def version(self) -> ClamVersion:
        return parse_version(await self._exchange(b"zVERSION\0"))

    async def scan(self, data: bytes) -> ScanResult:
        return parse_scan(await self._exchange(b"zINSTREAM\0", data))
