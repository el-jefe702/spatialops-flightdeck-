# PostgreSQL Bootstrap & Upgrade Guide

## Fresh Deployments

`docker-compose.yml` mounts `deploy/postgres/01-init-rls.sh` into `/docker-entrypoint-initdb.d/01-init-rls.sh` and `deploy/postgres/init-rls.sql` into `/etc/flightdeck/postgres/init-rls.sql`.

Operators **must** set `FLIGHTDECK_APP_DB_PASSWORD` in `.env` (alongside `POSTGRES_PASSWORD`). Both Docker Compose and `01-init-rls.sh` fail fast if `FLIGHTDECK_APP_DB_PASSWORD` is unset or empty.

## Upgrading Existing PostgreSQL Volumes

PostgreSQL only executes `/docker-entrypoint-initdb.d/*` when initializing a brand-new data directory. On an existing `postgres_data` volume, run the following one-time migration as the `postgres` superuser (or database owner) to rotate the `flightdeck_app` password, enforce RLS on billing and API key tables, and install the narrow `SECURITY DEFINER` lookup functions:

```bash
docker compose exec -T \
  -e FLIGHTDECK_APP_DB_PASSWORD="$FLIGHTDECK_APP_DB_PASSWORD" \
  postgres /docker-entrypoint-initdb.d/01-init-rls.sh
```

Or run the role password rotation manually via `psql` before applying `deploy/postgres/init-rls.sql`:

```sql
-- 1. Rotate flightdeck_app password and enforce least-privilege role attributes
ALTER ROLE flightdeck_app WITH LOGIN PASSWORD '<NEW_STRONG_PASSWORD>'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
```

Then apply `deploy/postgres/init-rls.sql` (which is idempotent) to create `stripe_webhook_events` if missing, enable and force RLS on `subscriptions`, `usage_events`, `billing_sync_events`, `stripe_webhook_events`, and `tenant_api_keys`, create `resolve_tenant_api_key_by_prefix`, `list_tenant_api_keys_admin`, `revoke_tenant_api_key_scoped`, and `resolve_subscription_by_stripe`, and grant DML + `EXECUTE` privileges to `flightdeck_app`.
