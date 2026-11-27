"""Apply the migrations, then give each service role its password from the environment.

    python -m lanyard_db.migrate              # upgrade to the latest revision (make migrate)
    python -m lanyard_db.migrate --to 0003    # upgrade or downgrade to a revision
    python -m lanyard_db.migrate --to base    # drop everything the migrations created

Role passwords are never written into a migration; they come from `POSTGRES_*_PASSWORD`.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine, text

from lanyard_db.settings import DatabaseSettings, service_role_passwords


def alembic_config(connection: Connection | None = None) -> Config:
    """An Alembic config for the packaged migrations, optionally bound to a connection."""
    config = Config()
    config.set_main_option("script_location", "lanyard_db:migrations")
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise RuntimeError("no migrations found")
    return head


def current_revision(connection: Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


def migrate_to(connection: Connection, target: str = "head") -> None:
    """Upgrade or downgrade the database behind `connection` to `target`."""
    current = current_revision(connection)
    config = alembic_config(connection)
    if target == "base" or _is_behind(target, current):
        command.downgrade(config, target)
    else:
        command.upgrade(config, target)


def _is_behind(target: str, current: str | None) -> bool:
    if current is None or target == "head":
        return False
    script = ScriptDirectory.from_config(alembic_config())
    order = [rev.revision for rev in reversed(list(script.walk_revisions()))]
    return order.index(target) < order.index(current)


def set_role_passwords(connection: Connection, passwords: Mapping[str, str]) -> list[str]:
    """Set each existing service role's password; return the roles that were updated."""
    updated: list[str] = []
    for role, password in passwords.items():
        exists = connection.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
        ).scalar()
        if not exists:
            continue
        # ALTER ROLE takes no bind parameters; quote the literal with Postgres itself.
        literal = connection.execute(text("SELECT quote_literal(:pw)"), {"pw": password}).scalar()
        connection.execute(text(f'ALTER ROLE "{role}" PASSWORD {literal}'))
        updated.append(role)
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_db.migrate")
    parser.add_argument("--to", default="head", help="revision to move to (default: head)")
    args = parser.parse_args(argv)

    settings = DatabaseSettings.from_env()
    passwords = service_role_passwords()
    engine = create_engine(settings.url())
    try:
        with engine.begin() as connection:
            before = current_revision(connection)
            migrate_to(connection, args.to)
            after = current_revision(connection)
            roles = set_role_passwords(connection, passwords)
    finally:
        engine.dispose()
    print(f"database {settings.database}: revision {before or 'empty'} -> {after or 'empty'}")
    if roles:
        print(f"passwords set for {', '.join(roles)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
