#!/bin/sh
# Idempotent set-up that needs the stores running (deploy.sh step 2; SPEC-25 R25-5). Runs as the
# `ops-setup` job (deploy/compose/prod.yml) with the decrypted settings in its environment:
#   - Langfuse's read-only database role for pgAdmin (`langfuse_readonly`, SELECT only);
#   - pgAdmin's password file in its data volume (owner pgadmin, mode 600), so the two
#     pre-registered read-only connections (deploy/pgadmin/servers.json) open without a password.
set -eu

export PGPASSWORD="$LANGFUSE_DB_PASSWORD"
psql -h langfuse-postgres -U langfuse -d langfuse -q -v ON_ERROR_STOP=1 \
  -v pw="$LANGFUSE_DB_READONLY_PASSWORD" <<'SQL'
SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'langfuse_readonly') AS create_role \gset
\if :create_role
CREATE ROLE langfuse_readonly LOGIN NOINHERIT;
\endif
ALTER ROLE langfuse_readonly WITH LOGIN PASSWORD :'pw';
ALTER ROLE langfuse_readonly SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE langfuse TO langfuse_readonly;
GRANT USAGE ON SCHEMA public TO langfuse_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO langfuse_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE langfuse IN SCHEMA public GRANT SELECT ON TABLES TO langfuse_readonly;
SQL
unset PGPASSWORD
echo "ops-setup: langfuse_readonly ready"

umask 077
chown 5050:5050 /var/lib/pgadmin
printf 'postgres:5432:*:%s:%s\nlangfuse-postgres:5432:*:langfuse_readonly:%s\n' \
  "${POSTGRES_READONLY_USER:-lanyard_readonly}" "$POSTGRES_READONLY_PASSWORD" \
  "$LANGFUSE_DB_READONLY_PASSWORD" > /var/lib/pgadmin/pgpass
chown 5050:5050 /var/lib/pgadmin/pgpass
chmod 600 /var/lib/pgadmin/pgpass
echo "ops-setup: pgAdmin password file written"
