"""A read-only login role for the database UI (SPEC-25 R25-5).

`lanyard_readonly` is what pgAdmin connects as by default on the VM: operators browse cases,
documents and runs without being able to change them. It stays inside row-level security like
every other role (no BYPASSRLS): `make migrate` sets its default `app.tenant_id` to the first
tenant in `LANYARD_TENANTS`, so a session sees that tenant's rows, and `SET app.tenant_id = ...`
switches tenant. Every transaction it opens is read-only, and it holds SELECT only.

It cannot read secrets that the schema keeps, even hashed: `users.password_hash` and the
`sessions` table are withheld. Identity numbers are stored encrypted, so it sees ciphertext.

Its password comes from `POSTGRES_READONLY_PASSWORD`; without one the role cannot log in.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-28
"""

from __future__ import annotations

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | None = None
depends_on: str | None = None

READONLY = "lanyard_readonly"
SCHEMAS = "public, app"


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_readonly') "
        "THEN CREATE ROLE lanyard_readonly LOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(f"ALTER ROLE {READONLY} SET default_transaction_read_only = on")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMAS} TO {READONLY}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id() TO {READONLY}")
    op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {SCHEMAS} TO {READONLY}")
    # Tables added by later migrations (run as the same admin role) are readable too.
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {SCHEMAS} GRANT SELECT ON TABLES TO {READONLY}")
    # Withheld: session token hashes, and password hashes (every other users column stays).
    op.execute(f"REVOKE ALL ON sessions FROM {READONLY}")
    op.execute(f"REVOKE SELECT ON users FROM {READONLY}")  # noqa: S608 - constants only
    # The role name is a module constant.
    op.execute(
        f"""
        DO $$
        DECLARE cols text;
        BEGIN
            SELECT string_agg(quote_ident(column_name), ', ' ORDER BY ordinal_position) INTO cols
              FROM information_schema.columns
             WHERE table_schema = 'public' AND table_name = 'users'
               AND column_name <> 'password_hash';
            EXECUTE format('GRANT SELECT (%s) ON users TO {READONLY}', cols);
        END
        $$
        """  # noqa: S608
    )


def downgrade() -> None:
    # Role and schema names are module constants, never input.
    revoke = (
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {SCHEMAS} REVOKE SELECT ON TABLES FROM {READONLY}; "  # noqa: S608
        f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMAS} FROM {READONLY}; "
        f"REVOKE EXECUTE ON FUNCTION app.tenant_id() FROM {READONLY}; "
        f"REVOKE ALL ON SCHEMA {SCHEMAS} FROM {READONLY}; "
        f"DROP ROLE {READONLY};"
    )
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_readonly') "
        f"THEN {revoke} END IF; END $$"
    )
