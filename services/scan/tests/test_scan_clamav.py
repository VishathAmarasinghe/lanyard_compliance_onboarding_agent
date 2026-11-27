"""The clamd wire protocol against a local fake daemon, and fail-closed errors."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from lanyard_scan.clamav import ClamdClient, parse_scan, parse_version
from lanyard_scan.errors import ScannerUnavailable
from scan_samples import eicar

VERSION = b"ClamAV 1.5.5/28194/Wed Nov 25 06:26:59 2026\0"


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    command = await reader.readuntil(b"\0")
    if command == b"zPING\0":
        writer.write(b"PONG\0")
    elif command == b"zVERSION\0":
        writer.write(VERSION)
    elif command == b"zINSTREAM\0":
        data = bytearray()
        while size := int.from_bytes(await reader.readexactly(4), "big"):
            data.extend(await reader.readexactly(size))
        writer.write(
            b"stream: Eicar-Test-Signature FOUND\0" if eicar() in data else b"stream: OK\0"
        )
    await writer.drain()
    writer.close()


@pytest.fixture
async def daemon() -> AsyncIterator[int]:
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    async with server:
        yield server.sockets[0].getsockname()[1]


async def test_ping_version_and_instream(daemon: int) -> None:
    client = ClamdClient("127.0.0.1", daemon, timeout_s=5)
    assert await client.ping() is True
    version = await client.version()
    assert version.database_version == 28194
    assert version.signatures_built_at == datetime(2026, 11, 25, 6, 26, 59, tzinfo=UTC)
    assert (await client.scan(b"%PDF-1.7 clean" * 10_000)).infected is False
    infected = await client.scan(b"prefix " + eicar())
    assert infected.infected is True
    assert infected.signature == "Eicar-Test-Signature"


async def test_an_unreachable_daemon_is_a_scanner_error() -> None:
    server = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    with pytest.raises(ScannerUnavailable):
        await ClamdClient("127.0.0.1", port, timeout_s=2).scan(b"data")


def test_error_answers_never_mean_clean() -> None:
    with pytest.raises(ScannerUnavailable):
        parse_scan("INSTREAM size limit exceeded. ERROR")
    with pytest.raises(ScannerUnavailable):
        parse_scan("")
    with pytest.raises(ScannerUnavailable):
        parse_version("garbage")
