"""Open a robust broker connection, which reconnects and restores consumers on its own."""

from __future__ import annotations

import aio_pika
from aio_pika.abc import AbstractRobustConnection


async def connect(url: str, *, name: str) -> AbstractRobustConnection:
    """Connect to RabbitMQ; `name` shows up in the management UI."""
    return await aio_pika.connect_robust(url, client_properties={"connection_name": name})
