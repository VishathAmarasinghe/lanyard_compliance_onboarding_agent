"""Run the fake server on a free local port for a test, then stop it."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass

import uvicorn

from lanyard_fake_orbit_mcp.server import TicketStore, build_app


@dataclass
class RunningServer:
    url: str
    store: TicketStore
    port: int
    stop: threading.Event


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextlib.contextmanager
def serve_in_thread(
    token: str,
    *,
    description_variant: str = "original",
    port: int | None = None,
    store: TicketStore | None = None,
) -> Iterator[RunningServer]:
    chosen = port or free_port()
    tickets = store or TicketStore()
    app = build_app(tickets, token=token, description_variant=description_variant)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=chosen, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the fake Orbit server did not start")
        time.sleep(0.02)
    stop = threading.Event()
    try:
        yield RunningServer(f"http://127.0.0.1:{chosen}/mcp", tickets, chosen, stop)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
