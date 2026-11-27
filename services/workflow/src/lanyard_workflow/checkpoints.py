"""LangGraph's Postgres checkpointer: its tables and its connection pool (SPEC-09 commit 2).

The checkpointer manages its own tables. They are created once with admin rights, by
`python -m lanyard_workflow.checkpoints setup` (run by `make migrate`), and the workflow role is
granted what it needs; the workflow itself never creates tables. Checkpoints hold only a
thread's position (case and tenant IDs, pass numbers), never personal data.

    async with checkpointer() as saver:
        graph = build_case_graph(nodes, saver)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from py_common.settings import PostgresSettings, postgres_url
from sqlalchemy import URL

TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations")
ROLE = "lanyard_workflow"


def conninfo(role: str = "WORKFLOW") -> str:
    """A libpq URL for a service role (`postgresql://...`, no SQLAlchemy driver suffix)."""
    return postgres_url(role).set(drivername="postgresql").render_as_string(hide_password=False)


@asynccontextmanager
async def checkpointer(*, max_size: int = 10) -> AsyncIterator[AsyncPostgresSaver]:
    """A saver over a pool of the workflow role's connections (autocommit, dict rows)."""
    async with AsyncConnectionPool(
        conninfo(),
        min_size=1,
        max_size=max_size,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=False,
    ) as pool:
        yield AsyncPostgresSaver(pool)  # type: ignore[arg-type]


async def setup(url: str) -> None:
    """Create or upgrade the checkpoint tables and grant them to the workflow role."""
    async with await AsyncConnection.connect(url, autocommit=True, row_factory=dict_row) as conn:
        await AsyncPostgresSaver(conn).setup()
        await conn.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(TABLES)} TO {ROLE}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_workflow.checkpoints")
    parser.add_argument("command", choices=["setup"])
    parser.parse_args(argv)
    where = PostgresSettings()
    admin = URL.create(
        "postgresql",
        username=os.environ["POSTGRES_ADMIN_USER"],
        password=os.environ["POSTGRES_ADMIN_PASSWORD"],
        host=where.host,
        port=where.port,
        database=where.db,
    )
    asyncio.run(setup(admin.render_as_string(hide_password=False)))
    print("checkpoint tables ready and granted to", ROLE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
