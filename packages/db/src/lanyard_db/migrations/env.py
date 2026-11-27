"""Alembic environment. Migrations are hand-written; there is no autogenerate metadata.

`lanyard_db.migrate` passes an open connection in `config.attributes["connection"]`. Run through
the `alembic` command instead, it connects as the admin role from the environment.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection, create_engine

from lanyard_db.settings import DatabaseSettings


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if isinstance(connection, Connection):
        _run(connection)
        return
    engine = create_engine(DatabaseSettings.from_env().url())
    with engine.connect() as fresh:
        _run(fresh)
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported; run against a database.")
run_migrations_online()
