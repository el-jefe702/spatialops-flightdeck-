"""Regression tests for branding studio unification on db.tenant_brands and tenant isolation."""
from __future__ import annotations

import io
import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app as backend_app  # noqa: E402
import brand_publisher  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402


_SAFE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
    '<rect width="64" height="64" rx="10" fill="#0B0D14"/>'
    '<circle cx="32" cy="32" r="18" fill="#10B981"/>'
    "</svg>"
)


class _FakeHTTPHandler(backend_app.FlightDeckAPIHandler):
    """In-memory FlightDeckAPIHandler harness exercising full auth + routing pipeline."""

    def __init__(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        raw_body: bytes = b"",
    ) -> None:
        self.path = path
        self.headers = headers or {}  # type: ignore[assignment]
        self.rfile = io.BytesIO(raw_body)
        self.wfile = io.BytesIO()
        self.status_code: int = 0
        self.resp_headers: dict[str, str] = {}

    def send_response(self, code: int, message: str | None = None) -> None:
        self.status_code = code

    def send_header(self, keyword: str, value: str) -> None:
        self.resp_headers[keyword] = value

    def end_headers(self) -> None:
        pass

    @property
    def json_body(self) -> Any:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def _setup_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    db.reset_init_state()
    db.init_db()
    return data_dir, assets_dir


def _studio_payload(slug: str, brand_name: str, primary: str = "#10B981") -> dict[str, Any]:
    return {
        "slug": slug,
        "identity": {
            "brand_name": brand_name,
            "workspace_title": "FIELD OPERATIONS",
            "tagline": "Independent Partner Infrastructure",
            "domain": f"ops.{slug}.example",
            "footer_label": f"{brand_name} · Technical Dispatch",
            "support_label": f"ops@{slug}.example",
        },
        "theme": {
            "preset_id": "emerald-avionics",
            "primary": primary,
            "secondary": "#2DD4BF",
            "canvas": "#090E11",
            "surface": "#101B21",
            "font_display": "Space Grotesk",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
        },
        "visuals": {
            "emblem_style": "hex-frame",
            "backdrop_style": "blueprint-datum",
        },
    }


def _valid_put_payload(display_name: str = "Alpha Ops") -> dict[str, Any]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "Managed Field Services",
        "issuer_line": f"{display_name} · Field Ops",
        "logo_path": "",
        "primary": "#10B981",
        "background": "#0F172A",
        "accent": "#64748B",
        "panel": "#1E293B",
        "masthead_text": "#F8FAFC",
        "rule": "#10B981",
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


def _send(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> _FakeHTTPHandler:
    hdrs = dict(headers or {})
    raw = b""
    if payload is not None:
        raw = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
        hdrs["Content-Length"] = str(len(raw))
    h = _FakeHTTPHandler(path, hdrs, raw)
    getattr(h, f"do_{method}")()
    return h


def test_studio_save_and_logo_upload_unify_on_tenant_brands_and_canonical_assets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir, assets_dir = _setup_env(monkeypatch, tmp_path)

    # 1. Save theme via Branding Studio POST /api/tenants/<slug>/brand
    h_save = _send(
        "POST",
        "/api/tenants/northwind-it/brand",
        payload=_studio_payload("northwind-it", "Northwind Field IT", primary="#34D399"),
    )
    assert h_save.status_code == 200
    assert h_save.json_body["ok"] is True

    # No legacy brand.json file written on local disk
    assert not (data_dir / "tenants" / "northwind-it" / "brand.json").exists()

    # Persisted directly in db.tenant_brands with canonical tenant_id and studio_kit_json
    row = db.get_tenant_brand("northwind-it")
    assert row is not None
    assert row["subdomain_slug"] == "northwind-it"
    assert row["tenant_id"] == "tenant-fieldit-northwind-it"
    assert row["display_name"] == "Northwind Field IT"
    assert row["primary"] == "#34D399"
    assert row["studio_kit_json"]

    # 2. Upload logo via Studio POST /api/tenants/<slug>/assets
    h_logo = _send(
        "POST",
        "/api/tenants/northwind-it/assets",
        payload={
            "slot": "logo",
            "filename": "northwind.svg",
            "content_type": "image/svg+xml",
            "svg_text": _SAFE_SVG,
        },
    )
    assert h_logo.status_code == 200
    expected_logo_file = assets_dir / "northwind-it" / "logo.svg"
    assert expected_logo_file.is_file()

    # 3. Downstream load_brand(entity="it_whitelabel", tenant_id=slug) immediately sees theme + logo
    loaded = branding.load_brand("it_whitelabel", tenant_id="northwind-it")
    assert loaded["display_name"] == "Northwind Field IT"
    assert loaded["primary"] == "#34D399"
    assert Path(loaded["logo_path"]).resolve() == expected_logo_file.resolve()

    # 4. GET /api/brand, GET /api/tenant/brand, and brand_publisher all see the saved theme
    h_brand = _send("GET", "/api/brand", headers={"X-Tenant-Slug": "northwind-it"})
    assert h_brand.status_code == 200
    assert h_brand.json_body["display_name"] == "Northwind Field IT"
    assert h_brand.json_body["primary"] == "#34D399"

    h_tbrand = _send("GET", "/api/tenant/brand?tenant_id=northwind-it")
    assert h_tbrand.status_code == 200
    assert h_tbrand.json_body["display_name"] == "Northwind Field IT"
    assert h_tbrand.json_body["has_logo"] is True

    pub_dir = tmp_path / "published"
    pub = brand_publisher.publish_tenant_brand("northwind-it", output_dir=str(pub_dir))
    assert pub["subdomain_slug"] == "northwind-it"
    assert "--fd-brand-primary: #34D399;" in (pub_dir / "northwind-it" / "brand.css").read_text(encoding="utf-8")


def test_cross_tenant_probes_fail_closed_403_across_all_14_branding_endpoints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_env(monkeypatch, tmp_path)

    # Seed two tenants as admin
    assert _send("POST", "/api/tenants/tenant-alpha/brand", payload=_studio_payload("tenant-alpha", "Alpha Ops")).status_code == 200
    assert _send("POST", "/api/tenants/tenant-beta/brand", payload=_studio_payload("tenant-beta", "Beta Ops", primary="#F59E0B")).status_code == 200
    assert _send(
        "POST",
        "/api/tenants/tenant-beta/assets",
        payload={"slot": "logo", "filename": "beta.svg", "content_type": "image/svg+xml", "svg_text": _SAFE_SVG},
    ).status_code == 200

    # Create non-admin operator key scoped to tenant-alpha
    alpha_key = db.create_tenant_api_key("tenant-alpha", role="tenant_operator", label="alpha-op")["api_key"]
    auth_hdr = {"Authorization": f"Bearer {alpha_key}"}

    # GET /api/tenants returns ONLY tenant-alpha for non-admin
    h_list = _send("GET", "/api/tenants", headers=auth_hdr)
    assert h_list.status_code == 200
    assert [t["slug"] for t in h_list.json_body["tenants"]] == ["tenant-alpha"]

    # Admin sees both tenants
    h_list_admin = _send("GET", "/api/tenants")
    assert h_list_admin.status_code == 200
    assert sorted(t["slug"] for t in h_list_admin.json_body["tenants"]) == ["tenant-alpha", "tenant-beta"]

    # Cross-tenant probes across all 14 branding endpoints must return HTTP 403
    probes: list[tuple[str, str, dict[str, str], dict[str, Any] | None]] = [
        # 1. GET /api/branding/presets (conflicting header/query)
        ("GET", "/api/branding/presets?tenant_id=tenant-beta", auth_hdr, None),
        ("GET", "/api/branding/presets", {**auth_hdr, "X-FlightDeck-Tenant": "tenant-beta"}, None),
        # 2. GET /api/tenants (conflicting query/header)
        ("GET", "/api/tenants?tenant_id=tenant-beta", auth_hdr, None),
        ("GET", "/api/tenants", {**auth_hdr, "X-Tenant-Id": "tenant-beta"}, None),
        # 3. GET /api/tenants/<slug>/brand
        ("GET", "/api/tenants/tenant-beta/brand", auth_hdr, None),
        # 4. GET /api/tenants/<slug>/brand/export
        ("GET", "/api/tenants/tenant-beta/brand/export", auth_hdr, None),
        # 5. GET /api/tenants/<slug>/assets/<slot>
        ("GET", "/api/tenants/tenant-beta/assets/logo", auth_hdr, None),
        # 6. POST /api/tenants/preview (conflicting slug in body)
        ("POST", "/api/tenants/preview", auth_hdr, _studio_payload("tenant-beta", "Spoofed")),
        # 7. POST /api/tenants/<slug>/brand
        ("POST", "/api/tenants/tenant-beta/brand", auth_hdr, _studio_payload("tenant-beta", "Hijacked")),
        # 8. POST /api/tenants/<slug>/assets
        ("POST", "/api/tenants/tenant-beta/assets", auth_hdr, {"slot": "logo", "filename": "x.svg", "content_type": "image/svg+xml", "svg_text": _SAFE_SVG}),
        # 9. GET /api/brand
        ("GET", "/api/brand", {**auth_hdr, "X-Tenant-Slug": "tenant-beta"}, None),
        # 10. GET /api/tenant/brand (query, X-FlightDeck-Tenant, X-Tenant-Id)
        ("GET", "/api/tenant/brand?tenant_id=tenant-beta", auth_hdr, None),
        ("GET", "/api/tenant/brand", {**auth_hdr, "X-FlightDeck-Tenant": "tenant-beta"}, None),
        ("GET", "/api/tenant/brand", {**auth_hdr, "X-Tenant-Id": "tenant-beta"}, None),
        # 11. GET /api/tenant/brand/logo
        ("GET", "/api/tenant/brand/logo?tenant_id=tenant-beta", auth_hdr, None),
        ("GET", "/api/tenant/brand/logo", {**auth_hdr, "X-FlightDeck-Tenant": "tenant-beta"}, None),
        # 12. GET /api/tenant/manifest
        ("GET", "/api/tenant/manifest?tenant_id=tenant-beta", auth_hdr, None),
        # 13. PUT /api/tenant/brand (query, header, JSON body)
        ("PUT", "/api/tenant/brand?tenant_id=tenant-beta", auth_hdr, _valid_put_payload("Hijacked")),
        ("PUT", "/api/tenant/brand", {**auth_hdr, "X-FlightDeck-Tenant": "tenant-beta"}, _valid_put_payload("Hijacked")),
        ("PUT", "/api/tenant/brand", auth_hdr, {**_valid_put_payload("Hijacked"), "tenant_id": "tenant-beta"}),
        # 14. POST & PUT /api/tenant/brand/logo
        ("POST", "/api/tenant/brand/logo?tenant_id=tenant-beta", auth_hdr, {"filename": "x.svg", "content_type": "image/svg+xml", "content": _SAFE_SVG}),
        ("PUT", "/api/tenant/brand/logo", {**auth_hdr, "X-Tenant-Id": "tenant-beta"}, {"filename": "x.svg", "content_type": "image/svg+xml", "content": _SAFE_SVG}),
    ]

    for method, path, hdrs, body in probes:
        h = _send(method, path, headers=hdrs, payload=body)
        assert h.status_code == 403, f"Expected 403 for {method} {path} ({hdrs}), got {h.status_code}: {h.wfile.getvalue()!r}"

    # Verify tenant-beta was never modified
    beta_row = db.get_tenant_brand("tenant-beta")
    assert beta_row is not None
    assert beta_row["display_name"] == "Beta Ops"
    assert beta_row["primary"] == "#F59E0B"

    # Verify tenant-alpha can still access and update its own brand
    assert _send("GET", "/api/tenants/tenant-alpha/brand", headers=auth_hdr).status_code == 200
    assert _send("GET", "/api/tenant/brand", headers=auth_hdr).status_code == 200
    assert _send("PUT", "/api/tenant/brand", headers=auth_hdr, payload=_valid_put_payload("Alpha Updated")).status_code == 200


def test_read_only_principal_receives_403_on_every_brand_and_asset_write_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_env(monkeypatch, tmp_path)
    assert _send("POST", "/api/tenants/tenant-alpha/brand", payload=_studio_payload("tenant-alpha", "Alpha Ops")).status_code == 200

    viewer_key = db.create_tenant_api_key("tenant-alpha", role="tenant_viewer", label="alpha-viewer")["api_key"]
    auth_hdr = {"Authorization": f"Bearer {viewer_key}"}

    # Own-tenant read succeeds
    assert _send("GET", "/api/tenants/tenant-alpha/brand", headers=auth_hdr).status_code == 200
    assert _send("GET", "/api/tenant/brand", headers=auth_hdr).status_code == 200

    # Every write route returns 403 FORBIDDEN_READ_ONLY
    write_probes: list[tuple[str, str, dict[str, Any]]] = [
        ("POST", "/api/tenants/tenant-alpha/brand", _studio_payload("tenant-alpha", "Viewer Write")),
        ("POST", "/api/tenants/tenant-alpha/assets", {"slot": "logo", "filename": "v.svg", "content_type": "image/svg+xml", "svg_text": _SAFE_SVG}),
        ("PUT", "/api/tenant/brand", _valid_put_payload("Viewer Write")),
        ("POST", "/api/tenant/brand/logo", {"filename": "v.svg", "content_type": "image/svg+xml", "content": _SAFE_SVG}),
        ("PUT", "/api/tenant/brand/logo", {"filename": "v.svg", "content_type": "image/svg+xml", "content": _SAFE_SVG}),
    ]
    for method, path, body in write_probes:
        h = _send(method, path, headers=auth_hdr, payload=body)
        assert h.status_code == 403, f"Expected 403 for viewer {method} {path}, got {h.status_code}"
        assert h.json_body["error"] == "FORBIDDEN_READ_ONLY"


def test_wildcard_put_unknown_route_returns_404_without_mutating_tenant_brands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_env(monkeypatch, tmp_path)

    called = False
    orig_upsert = db.upsert_tenant_brand

    def _spy_upsert(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        return orig_upsert(*args, **kwargs)

    monkeypatch.setattr(db, "upsert_tenant_brand", _spy_upsert)

    h = _send("PUT", "/api/not-a-brand-route", payload=_valid_put_payload("Should Not Write"))
    assert h.status_code == 404
    assert h.json_body["error"] == "not_found"
    assert called is False
    assert db.list_tenant_brands() == []


def test_rls_tables_includes_tenant_brands_and_backfills_tenant_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expected_rls_tables = (
        "tenants",
        "matter_sequences",
        "matters",
        "quote_line_items",
        "stage_gates",
        "triage_items",
        "webhook_idempotency",
        "events",
        "subscriptions",
        "usage_events",
        "billing_sync_events",
        "stripe_webhook_events",
        "tenant_brands",
        "tenant_api_keys",
    )
    # 1. _RLS_TABLES and init-rls.sql enforce RLS on all tenant-scoped tables (including billing & API keys)
    init_rls = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")
    init_sh = (REPO_ROOT / "deploy" / "postgres" / "01-init-rls.sh").read_text(encoding="utf-8")
    compose_yml = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "flightdeck_app_dev" not in init_rls
    assert "flightdeck_app_dev" not in init_sh
    assert "flightdeck_app_dev" not in compose_yml
    assert "FLIGHTDECK_APP_DB_PASSWORD:?" in compose_yml

    for tbl in expected_rls_tables:
        assert tbl in db._RLS_TABLES, f"{tbl} missing from db._RLS_TABLES"
        assert f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;" in init_rls
        assert f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;" in init_rls
        assert f"CREATE POLICY tenant_isolation ON {tbl}" in init_rls

    assert "CREATE OR REPLACE FUNCTION resolve_tenant_api_key_by_prefix" in init_rls
    assert "CREATE OR REPLACE FUNCTION resolve_subscription_by_stripe" in init_rls
    assert "SECURITY DEFINER" in init_rls
    assert "SET search_path = public, pg_temp" in init_rls

    # 2. _apply_postgres_schema enables/forces RLS, creates SECURITY DEFINER resolvers, and backfills tenant_id
    executed_sql: list[str] = []

    class _FakeConn:
        def __enter__(self) -> "_FakeConn":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> None:
            executed_sql.append(sql)

        def commit(self) -> None:
            pass

    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda *args, **kwargs: _FakeConn()  # type: ignore[attr-defined]
    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)

    db._apply_postgres_schema("postgresql://test/test")
    for tbl in expected_rls_tables:
        assert any(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY" in s for s in executed_sql)
        assert any(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY" in s for s in executed_sql)
        assert any(f"CREATE POLICY tenant_isolation ON {tbl}" in s for s in executed_sql)
    assert any("resolve_tenant_api_key_by_prefix" in s and "SECURITY DEFINER" in s for s in executed_sql)
    assert any("resolve_subscription_by_stripe" in s and "SECURITY DEFINER" in s for s in executed_sql)
    assert any("UPDATE tenant_brands SET tenant_id = subdomain_slug" in s for s in executed_sql)

    # 3. SQLite migration backfills tenant_id from subdomain_slug on legacy DBs
    data_dir = tmp_path / "legacy_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE tenant_brands (
            subdomain_slug TEXT PRIMARY KEY,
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
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO tenant_brands VALUES (
            'legacy-co', 'it_whitelabel', 'Legacy Co', 'Tagline', 'Legacy Co · Ops',
            '', '', '#10B981', '#0F172A', '#64748B', '#1E293B', '#F8FAFC',
            '#10B981', '#94A3B8', '#0F172A', 'Inter', 'Inter', 'JetBrains Mono', 'Inter',
            '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
        )
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.reset_init_state()
    db.init_db()

    migrated = db.get_tenant_brand("legacy-co")
    assert migrated is not None
    assert migrated["tenant_id"] == "legacy-co"
    assert migrated["studio_kit_json"] == ""


@pytest.mark.parametrize(
    "forbidden_name",
    ["SpatialOps Partner", "SLCreations Dispatch", "Defiant Fungi Ops", "DefiantFungi Labs"],
)
def test_load_brand_tenant_id_path_rejects_all_parent_brand_marks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, forbidden_name: str
) -> None:
    _setup_env(monkeypatch, tmp_path)

    assert branding.contains_parent_brand(forbidden_name) is True

    # PUT /api/tenant/brand rejects DefiantFungi and all other parent marks
    h_put = _send(
        "PUT",
        "/api/tenant/brand?tenant_id=clean-co",
        payload=_valid_put_payload(display_name=forbidden_name),
    )
    assert h_put.status_code == 422
    assert h_put.json_body["error"] == "parent_brand_forbidden"

    # Even if a poisoned row is injected directly into db.tenant_brands, load_brand() fails closed
    poisoned = _valid_put_payload(display_name=forbidden_name)
    db.upsert_tenant_brand("poisoned-co", poisoned)
    with pytest.raises(ValueError, match="forbidden parent brand mark"):
        branding.load_brand(entity="it_whitelabel", tenant_id="poisoned-co")


def test_postgres_bootstrap_fail_fast_and_billing_apikey_tx_scoping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib
    import os
    import subprocess

    # 1. 01-init-rls.sh fails fast when FLIGHTDECK_APP_DB_PASSWORD is unset
    script_path = REPO_ROOT / "deploy" / "postgres" / "01-init-rls.sh"
    env_without_pw = {k: v for k, v in os.environ.items() if k != "FLIGHTDECK_APP_DB_PASSWORD"}
    proc = subprocess.run(
        ["/bin/sh", str(script_path)],
        env=env_without_pw,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "FLIGHTDECK_APP_DB_PASSWORD" in proc.stderr

    # 2. Verify PostgreSQL transactions bind target tenant_id and use SECURITY DEFINER resolvers
    recorded_tx: list[tuple[str | None, list[str]]] = []

    class _FakeCursor:
        def __init__(self, sql: str) -> None:
            self._sql = sql
            self.rowcount = 1

        def fetchone(self) -> dict[str, Any] | None:
            if "RETURNING id" in self._sql:
                return {"id": 42}
            if "FROM billing_sync_events" in self._sql:
                return None
            if "FROM stripe_webhook_events" in self._sql:
                return None
            if "SELECT 1 FROM plans" in self._sql:
                return {"?column?": 1}
            if "FROM plans" in self._sql:
                return {
                    "plan_code": "starter",
                    "plan_id": "fieldit_starter",
                    "display_name": "FieldIT Starter",
                    "name": "FieldIT Starter",
                    "description": "",
                    "monthly_price_usd": 49.0,
                    "monthly_price_cents": 4900,
                    "currency": "usd",
                    "stripe_price_id": "price_1",
                    "seat_limit": 2,
                    "max_matters": 10,
                    "monthly_matter_quota": 15,
                    "max_compiles_per_month": 30,
                    "monthly_compile_quota": 40,
                    "features_json": "[]",
                    "active": 1,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
            if "FROM subscriptions" in self._sql or "resolve_subscription_by_stripe" in self._sql:
                return {
                    "tenant_id": "tenant-target",
                    "entity": "FieldIT",
                    "plan_code": "starter",
                    "plan_id": "fieldit_starter",
                    "status": "active",
                    "stripe_customer_id": "cus_123",
                    "stripe_subscription_id": "sub_123",
                    "seat_count": 2,
                    "active_seats": 1,
                    "current_period_start": None,
                    "current_period_end": "",
                    "grace_until": "",
                    "cancel_at_period_end": 0,
                    "provisioned": 1,
                    "last_payment_error": "",
                    "last_synced_at": "2026-01-01T00:00:00Z",
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
            if "COUNT(*)" in self._sql or "SUM(quantity)" in self._sql:
                return {"c": 0}
            return None

        def fetchall(self) -> list[dict[str, Any]]:
            return []

    class _FakePgConn:
        def __init__(self, sql_log: list[str]) -> None:
            self._sql_log = sql_log

        def execute(self, sql: str, params: Any = None) -> _FakeCursor:
            self._sql_log.append(sql)
            return _FakeCursor(sql)

    @contextlib.contextmanager
    def _fake_pg_transaction(tenant_id: str | None = None, *, dsn: str | None = None) -> Any:
        sql_log: list[str] = []
        recorded_tx.append((tenant_id, sql_log))
        yield _FakePgConn(sql_log)

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)

    target = "tenant-target"
    db.create_tenant_api_key(target, role="tenant_operator", label="scoped")
    assert recorded_tx[-1][0] == target

    db.list_tenant_api_keys(tenant_id=target)
    assert recorded_tx[-1][0] == target

    db.revoke_tenant_api_key(key_id=42, tenant_id=target)
    assert recorded_tx[-1][0] == target

    db.lookup_tenant_api_key("fd_live_0123456789abcdef")
    assert any("resolve_tenant_api_key_by_prefix(%s)" in s for s in recorded_tx[-1][1])

    db.get_subscription(target)
    assert recorded_tx[-1][0] == target

    db.find_subscription_by_stripe(stripe_subscription_id="sub_123")
    assert any("resolve_subscription_by_stripe(%s, %s)" in s for s in recorded_tx[-1][1])

    db.apply_billing_sync_event(
        event_id="evt_sync_1",
        tenant_id=target,
        event_type="billing.sync",
        payload_sha256="abc",
        subscription_data={"plan_code": "starter", "status": "active"},
    )
    assert recorded_tx[-1][0] == target

    db.upsert_subscription(target, "fieldit_starter", status="active")
    assert recorded_tx[-1][0] == target

    db.record_usage_event(target, "typst_compile", quantity=1)
    assert recorded_tx[-1][0] == target

    db.get_usage_summary(target)
    assert recorded_tx[-1][0] == target

    db.get_monthly_usage(target)
    assert recorded_tx[-1][0] == target

    db.record_stripe_webhook_event("evt_wh_1", "invoice.paid", target, "sha123")
    assert recorded_tx[-1][0] == target
