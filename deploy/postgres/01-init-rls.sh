#!/bin/sh
# SpatialOps FlightDeck — PostgreSQL bootstrap wrapper for /docker-entrypoint-initdb.d/
# Provisions the non-superuser flightdeck_app role using an operator-supplied password
# (FLIGHTDECK_APP_DB_PASSWORD) and then applies deploy/postgres/init-rls.sql.
set -eu

if [ -z "${FLIGHTDECK_APP_DB_PASSWORD:-}" ]; then
    echo "ERROR: FLIGHTDECK_APP_DB_PASSWORD must be set and non-empty to initialize flightdeck_app." >&2
    exit 1
fi

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SCHEMA_SQL="${FLIGHTDECK_INIT_RLS_SQL:-/etc/flightdeck/postgres/init-rls.sql}"
if [ ! -f "$SCHEMA_SQL" ] && [ -f "$SCRIPT_DIR/init-rls.sql" ]; then
    SCHEMA_SQL="$SCRIPT_DIR/init-rls.sql"
fi
if [ ! -f "$SCHEMA_SQL" ]; then
    echo "ERROR: Could not locate init-rls.sql at '$SCHEMA_SQL'." >&2
    exit 1
fi

PG_USER="${POSTGRES_USER:-postgres}"
PG_DB="${POSTGRES_DB:-flightdeck}"

psql -v ON_ERROR_STOP=1 \
    --username "$PG_USER" \
    --dbname "$PG_DB" \
    -v flightdeck_app_password="$FLIGHTDECK_APP_DB_PASSWORD" <<'EOSQL'
SELECT format(
    'CREATE ROLE flightdeck_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    :'flightdeck_app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flightdeck_app')
\gexec

SELECT format(
    'ALTER ROLE flightdeck_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    :'flightdeck_app_password'
)
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flightdeck_app')
\gexec
EOSQL

psql -v ON_ERROR_STOP=1 \
    --username "$PG_USER" \
    --dbname "$PG_DB" \
    -f "$SCHEMA_SQL"
