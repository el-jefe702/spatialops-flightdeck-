-- SpatialOps FlightDeck — PostgreSQL Multi-Tenant Schema & Row-Level Security (RLS)
-- Executed on database bootstrap (owner/admin role) via deploy/postgres/01-init-rls.sh
-- before application connects as flightdeck_app.

-- 1. Verify non-superuser application role exists (provisioned by 01-init-rls.sh with
--    FLIGHTDECK_APP_DB_PASSWORD) and enforce NOBYPASSRLS so RLS policies can never be bypassed.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flightdeck_app') THEN
        RAISE EXCEPTION 'Role flightdeck_app must be provisioned via deploy/postgres/01-init-rls.sh with FLIGHTDECK_APP_DB_PASSWORD before running init-rls.sql';
    END IF;
    ALTER ROLE flightdeck_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
END
$$;

-- 2. Tenant registry
CREATE TABLE IF NOT EXISTS tenants (
    tenant_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    plan TEXT NOT NULL DEFAULT 'internal',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CONSTRAINT chk_tenants_tenant_id_nonempty CHECK (length(trim(tenant_id)) > 0)
);

-- 3. Per-tenant atomic matter ID sequence table (MAT-YYYYMMDD-NNN)
CREATE TABLE IF NOT EXISTS matter_sequences (
    tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    date_ymd TEXT NOT NULL,
    last_seq INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, date_ymd)
);

-- 4. Tenant-partitioned matters table
CREATE TABLE IF NOT EXISTS matters (
    tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
    matter_id TEXT NOT NULL,
    revision TEXT NOT NULL DEFAULT 'v1.1',
    entity TEXT NOT NULL DEFAULT 'SpatialOps',
    isolated INTEGER NOT NULL DEFAULT 1,
    selected_stage TEXT NOT NULL DEFAULT '03-m1',
    frozen_release INTEGER NOT NULL DEFAULT 0,
    pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
    full_value_usd DOUBLE PRECISION NOT NULL DEFAULT 4800.0,
    overhead_floor_usd DOUBLE PRECISION NOT NULL DEFAULT 1420.0,
    quote_usd DOUBLE PRECISION NOT NULL DEFAULT 3600.0,
    quote_breakdown TEXT NOT NULL DEFAULT '',
    webhook_queue_count INTEGER NOT NULL DEFAULT 4,
    idempotency_locked INTEGER NOT NULL DEFAULT 1,
    nickname TEXT NOT NULL DEFAULT '',
    intake_summary TEXT NOT NULL DEFAULT '',
    discovery_json TEXT NOT NULL DEFAULT '',
    viability_score DOUBLE PRECISION,
    viability_factors TEXT NOT NULL DEFAULT '',
    tax_rate_pct DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    tax_exempt INTEGER NOT NULL DEFAULT 0,
    deposit_type TEXT NOT NULL DEFAULT 'percent',
    deposit_value DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    payment_terms TEXT NOT NULL DEFAULT 'Net 15',
    issue_date TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL DEFAULT '',
    client_company TEXT NOT NULL DEFAULT '',
    client_email TEXT NOT NULL DEFAULT '',
    client_address TEXT NOT NULL DEFAULT '',
    cad_archetype TEXT NOT NULL DEFAULT '',
    payment_status TEXT NOT NULL DEFAULT 'UNPAID',
    payment_link_url TEXT NOT NULL DEFAULT '',
    deposit_paid_at TEXT NOT NULL DEFAULT '',
    paid_at TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, matter_id)
);
ALTER TABLE matters ADD COLUMN IF NOT EXISTS tax_rate_pct DOUBLE PRECISION NOT NULL DEFAULT 0.0;
ALTER TABLE matters ADD COLUMN IF NOT EXISTS tax_exempt INTEGER NOT NULL DEFAULT 0;
ALTER TABLE matters ADD COLUMN IF NOT EXISTS deposit_type TEXT NOT NULL DEFAULT 'percent';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS deposit_value DOUBLE PRECISION NOT NULL DEFAULT 0.0;
ALTER TABLE matters ADD COLUMN IF NOT EXISTS payment_terms TEXT NOT NULL DEFAULT 'Net 15';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS issue_date TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS due_date TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS client_name TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS client_company TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS client_email TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS client_address TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS cad_archetype TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS payment_status TEXT NOT NULL DEFAULT 'UNPAID';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS payment_link_url TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS deposit_paid_at TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS paid_at TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS viability_score DOUBLE PRECISION;
ALTER TABLE matters ADD COLUMN IF NOT EXISTS viability_factors TEXT NOT NULL DEFAULT '';
ALTER TABLE matters ADD COLUMN IF NOT EXISTS is_demo INTEGER NOT NULL DEFAULT 0;

-- 4b. Tenant-partitioned structured quote line items
CREATE TABLE IF NOT EXISTS quote_line_items (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    matter_id TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Services',
    quantity DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    unit_label TEXT NOT NULL DEFAULT 'hrs',
    unit_rate DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    taxable INTEGER NOT NULL DEFAULT 1,
    line_total DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
);

-- 5. Tenant-partitioned stage gates
CREATE TABLE IF NOT EXISTS stage_gates (
    tenant_id TEXT NOT NULL,
    matter_id TEXT NOT NULL,
    stage_code TEXT NOT NULL,
    verdict TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, matter_id, stage_code),
    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
);

-- 6. Tenant-partitioned triage items
CREATE TABLE IF NOT EXISTS triage_items (
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    matter_id TEXT NOT NULL,
    priority TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    status TEXT NOT NULL,
    resolved_at TEXT,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
);

-- 7. Tenant-partitioned webhook idempotency (composite PK on tenant_id, idempotency_key)
CREATE TABLE IF NOT EXISTS webhook_idempotency (
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    matter_id TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'n8n',
    received_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key),
    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
);

-- 8. Tenant-partitioned audit events
CREATE TABLE IF NOT EXISTS events (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    matter_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    msg TEXT NOT NULL,
    FOREIGN KEY (tenant_id, matter_id) REFERENCES matters(tenant_id, matter_id) ON DELETE CASCADE
);

-- 8b. Billing plans, subscriptions, usage metering, and sync deduplication
CREATE TABLE IF NOT EXISTS plans (
    plan_code TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    monthly_price_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    monthly_price_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'usd',
    stripe_price_id TEXT NOT NULL DEFAULT '',
    seat_limit INTEGER NOT NULL DEFAULT 1,
    max_matters INTEGER NOT NULL DEFAULT 10,
    monthly_matter_quota INTEGER NOT NULL DEFAULT 10,
    max_compiles_per_month INTEGER NOT NULL DEFAULT 30,
    monthly_compile_quota INTEGER NOT NULL DEFAULT 30,
    features_json TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    tenant_id TEXT PRIMARY KEY,
    entity TEXT NOT NULL DEFAULT 'FieldIT',
    plan_code TEXT NOT NULL DEFAULT 'starter' REFERENCES plans(plan_code),
    plan_id TEXT NOT NULL DEFAULT 'fieldit_starter',
    status TEXT NOT NULL DEFAULT 'inactive',
    stripe_customer_id TEXT NOT NULL DEFAULT '',
    stripe_subscription_id TEXT NOT NULL DEFAULT '',
    seat_count INTEGER NOT NULL DEFAULT 1,
    active_seats INTEGER NOT NULL DEFAULT 1,
    current_period_start TEXT,
    current_period_end TEXT DEFAULT '',
    grace_until TEXT DEFAULT '',
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    provisioned INTEGER NOT NULL DEFAULT 0,
    last_payment_error TEXT NOT NULL DEFAULT '',
    last_synced_at TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_events (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    matter_id TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    stage_code TEXT NOT NULL DEFAULT '',
    billing_period TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS billing_sync_events (
    event_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'applied',
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stripe_webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT '',
    payload_sha256 TEXT NOT NULL,
    received_at TEXT NOT NULL
);

-- 8c. Tenant white-label brand profiles
CREATE TABLE IF NOT EXISTS tenant_brands (
    subdomain_slug TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT '',
    entity TEXT NOT NULL DEFAULT 'it_whitelabel',
    display_name TEXT NOT NULL,
    tagline TEXT NOT NULL DEFAULT '',
    issuer_line TEXT NOT NULL,
    logo_path TEXT NOT NULL DEFAULT '',
    logo_mime TEXT NOT NULL DEFAULT '',
    primary_color TEXT NOT NULL,
    background_color TEXT NOT NULL,
    accent_color TEXT NOT NULL,
    panel_color TEXT NOT NULL,
    masthead_text_color TEXT NOT NULL,
    rule_color TEXT NOT NULL,
    muted_color TEXT NOT NULL,
    text_color TEXT NOT NULL,
    font_heading TEXT NOT NULL,
    font_body TEXT NOT NULL,
    font_mono TEXT NOT NULL,
    font_caption TEXT NOT NULL,
    website_enabled INTEGER NOT NULL DEFAULT 0,
    site_title TEXT NOT NULL DEFAULT '',
    site_description TEXT NOT NULL DEFAULT '',
    base_url TEXT NOT NULL DEFAULT '',
    index_body TEXT NOT NULL DEFAULT '',
    studio_kit_json TEXT NOT NULL DEFAULT '',
    site_enabled INTEGER NOT NULL DEFAULT 0,
    site_config_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS studio_kit_json TEXT NOT NULL DEFAULT '';
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS website_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_title TEXT NOT NULL DEFAULT '';
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_description TEXT NOT NULL DEFAULT '';
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS base_url TEXT NOT NULL DEFAULT '';
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS index_body TEXT NOT NULL DEFAULT '';
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS site_config_json TEXT NOT NULL DEFAULT '{}';

-- 8c2. Tenant-scoped Typst template onboarding defaults
CREATE TABLE IF NOT EXISTS tenant_template_defaults (
    tenant_id TEXT NOT NULL,
    template_name TEXT NOT NULL DEFAULT '__shared__',
    enabled INTEGER NOT NULL DEFAULT 1,
    defaults_json TEXT NOT NULL DEFAULT '{}',
    enabled_templates_json TEXT NOT NULL DEFAULT '[]',
    shared_defaults_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, template_name)
);

-- 8d. Scoped tenant API keys (SHA-256 hashes only)
CREATE TABLE IF NOT EXISTS tenant_api_keys (
    id BIGSERIAL PRIMARY KEY,
    key_hash TEXT NOT NULL UNIQUE,
    key_prefix TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'tenant_operator',
    allowed_avenues TEXT NOT NULL DEFAULT '[]',
    label TEXT NOT NULL DEFAULT '',
    expires_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);

-- 9. Tenant-prefixed secondary indexes
CREATE INDEX IF NOT EXISTS idx_events_matter_id ON events (tenant_id, matter_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_events_tenant_id_desc ON events (tenant_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_triage_items_matter_id ON triage_items (tenant_id, matter_id);
CREATE INDEX IF NOT EXISTS idx_matters_updated_at ON matters (tenant_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_webhook_idempotency_matter_id ON webhook_idempotency (tenant_id, matter_id);
CREATE INDEX IF NOT EXISTS idx_quote_line_items_matter_sort ON quote_line_items (tenant_id, matter_id, sort_order, id);
CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_hash ON tenant_api_keys (key_hash);
CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_prefix ON tenant_api_keys (key_prefix);
CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_tenant ON tenant_api_keys (tenant_id);
CREATE INDEX IF NOT EXISTS idx_subscriptions_status ON subscriptions (status);
CREATE INDEX IF NOT EXISTS idx_subscriptions_stripe_customer ON subscriptions (stripe_customer_id);
CREATE INDEX IF NOT EXISTS idx_subscriptions_stripe_sub ON subscriptions (stripe_subscription_id);
CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_created ON usage_events (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_usage_events_tenant_period ON usage_events (tenant_id, billing_period, event_type);
CREATE INDEX IF NOT EXISTS idx_usage_events_matter_id ON usage_events (matter_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_tenant_idempotency
    ON usage_events (tenant_id, idempotency_key)
    WHERE idempotency_key <> '';
CREATE INDEX IF NOT EXISTS idx_billing_sync_events_tenant ON billing_sync_events (tenant_id, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_stripe_webhook_events_tenant ON stripe_webhook_events (tenant_id, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_plans_plan_id ON plans (plan_id);
CREATE INDEX IF NOT EXISTS idx_tenant_brands_updated_at ON tenant_brands (updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tenant_template_defaults_updated_at ON tenant_template_defaults (updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tenant_template_defaults_tenant ON tenant_template_defaults (tenant_id, template_name);

-- 10. Enforce Row-Level Security (RLS) with FORCE ROW LEVEL SECURITY on all tenant tables.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON tenants;
CREATE POLICY tenant_isolation ON tenants
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE matter_sequences ENABLE ROW LEVEL SECURITY;
ALTER TABLE matter_sequences FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON matter_sequences;
CREATE POLICY tenant_isolation ON matter_sequences
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE matters ENABLE ROW LEVEL SECURITY;
ALTER TABLE matters FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON matters;
CREATE POLICY tenant_isolation ON matters
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE quote_line_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE quote_line_items FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON quote_line_items;
CREATE POLICY tenant_isolation ON quote_line_items
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE stage_gates ENABLE ROW LEVEL SECURITY;
ALTER TABLE stage_gates FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON stage_gates;
CREATE POLICY tenant_isolation ON stage_gates
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE triage_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE triage_items FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON triage_items;
CREATE POLICY tenant_isolation ON triage_items
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE webhook_idempotency ENABLE ROW LEVEL SECURITY;
ALTER TABLE webhook_idempotency FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON webhook_idempotency;
CREATE POLICY tenant_isolation ON webhook_idempotency
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE events ENABLE ROW LEVEL SECURITY;
ALTER TABLE events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON events;
CREATE POLICY tenant_isolation ON events
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE tenant_brands ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_brands FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON tenant_brands;
CREATE POLICY tenant_isolation ON tenant_brands
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE tenant_template_defaults ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_template_defaults FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON tenant_template_defaults;
CREATE POLICY tenant_isolation ON tenant_template_defaults
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE subscriptions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON subscriptions;
CREATE POLICY tenant_isolation ON subscriptions
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON usage_events;
CREATE POLICY tenant_isolation ON usage_events
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE billing_sync_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE billing_sync_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON billing_sync_events;
CREATE POLICY tenant_isolation ON billing_sync_events
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE stripe_webhook_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE stripe_webhook_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON stripe_webhook_events;
CREATE POLICY tenant_isolation ON stripe_webhook_events
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

ALTER TABLE tenant_api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_api_keys FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON tenant_api_keys;
CREATE POLICY tenant_isolation ON tenant_api_keys
    USING (tenant_id = current_setting('app.current_tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));

-- 10b. Narrow SECURITY DEFINER resolvers for pre-tenant-resolution auth and Stripe webhook lookups.
CREATE OR REPLACE FUNCTION resolve_tenant_api_key_by_prefix(p_key_prefix TEXT)
RETURNS TABLE (
    id BIGINT,
    key_hash TEXT,
    key_prefix TEXT,
    tenant_id TEXT,
    role TEXT,
    allowed_avenues TEXT,
    label TEXT,
    expires_at TEXT,
    revoked INTEGER,
    revoked_at TEXT,
    created_at TEXT
)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT id, key_hash, key_prefix, tenant_id, role, allowed_avenues,
           label, expires_at, revoked, revoked_at, created_at
    FROM tenant_api_keys
    WHERE key_prefix = p_key_prefix
$$;

CREATE OR REPLACE FUNCTION list_tenant_api_keys_admin()
RETURNS TABLE (
    id BIGINT,
    key_prefix TEXT,
    tenant_id TEXT,
    role TEXT,
    allowed_avenues TEXT,
    label TEXT,
    expires_at TEXT,
    revoked INTEGER,
    revoked_at TEXT,
    created_at TEXT
)
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT id, key_prefix, tenant_id, role, allowed_avenues,
           label, expires_at, revoked, revoked_at, created_at
    FROM tenant_api_keys
    ORDER BY id DESC
$$;

CREATE OR REPLACE FUNCTION revoke_tenant_api_key_scoped(
    p_key_id BIGINT,
    p_key_prefix TEXT,
    p_revoked_at TEXT
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    affected INTEGER := 0;
BEGIN
    IF p_key_id IS NOT NULL THEN
        UPDATE tenant_api_keys
        SET revoked = 1, revoked_at = p_revoked_at
        WHERE id = p_key_id AND revoked = 0;
    ELSE
        UPDATE tenant_api_keys
        SET revoked = 1, revoked_at = p_revoked_at
        WHERE key_prefix = p_key_prefix AND revoked = 0;
    END IF;
    GET DIAGNOSTICS affected = ROW_COUNT;
    RETURN affected;
END;
$$;

CREATE OR REPLACE FUNCTION resolve_subscription_by_stripe(
    p_sub_id TEXT,
    p_cust_id TEXT
)
RETURNS SETOF subscriptions
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT *
    FROM subscriptions
    WHERE (p_sub_id <> '' AND stripe_subscription_id = p_sub_id)
       OR (p_cust_id <> '' AND stripe_customer_id = p_cust_id)
    ORDER BY CASE WHEN p_sub_id <> '' AND stripe_subscription_id = p_sub_id THEN 0 ELSE 1 END
    LIMIT 1
$$;

CREATE OR REPLACE FUNCTION list_tenant_brands_admin()
RETURNS SETOF tenant_brands
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT *
    FROM tenant_brands
    ORDER BY subdomain_slug ASC
$$;
-- 11. Least-privilege grants for flightdeck_app (DML only, no DDL, no BYPASSRLS)
GRANT USAGE ON SCHEMA public TO flightdeck_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON
    tenants,
    matter_sequences,
    matters,
    quote_line_items,
    stage_gates,
    triage_items,
    webhook_idempotency,
    events,
    plans,
    subscriptions,
    usage_events,
    billing_sync_events,
    stripe_webhook_events,
    tenant_brands,
    tenant_template_defaults,
    tenant_api_keys
TO flightdeck_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO flightdeck_app;
REVOKE ALL ON FUNCTION resolve_tenant_api_key_by_prefix(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_tenant_api_key_by_prefix(TEXT) TO flightdeck_app;
REVOKE ALL ON FUNCTION list_tenant_api_keys_admin() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION list_tenant_api_keys_admin() TO flightdeck_app;
REVOKE ALL ON FUNCTION revoke_tenant_api_key_scoped(BIGINT, TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION revoke_tenant_api_key_scoped(BIGINT, TEXT, TEXT) TO flightdeck_app;
REVOKE ALL ON FUNCTION resolve_subscription_by_stripe(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_subscription_by_stripe(TEXT, TEXT) TO flightdeck_app;
REVOKE ALL ON FUNCTION list_tenant_brands_admin() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION list_tenant_brands_admin() TO flightdeck_app;
