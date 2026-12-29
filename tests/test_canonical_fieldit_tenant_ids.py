"""Regression tests for canonical FieldIT tenant_id persistence, lookup, defaults, and publishing.

Covers both SQLite and simulated PostgreSQL FORCE ROW LEVEL SECURITY (tenant_id = current_tenant_id)
for:
- Partner & admin brand kit saves and GET /api/tenants listing
- Legacy SQLite row backward compatibility (tenant_id == subdomain_slug)
- branding.load_brand / branding.resolve_brand with tenant_id='tenant-fieldit-<slug>' (no tenant_slug)
- Admin PUT /api/templates/<name>/defaults with tenant_slug readable by tenant-fieldit-<slug>
- Static publishing (publish_tenant_brand + get_tenant_publish_status) with zero parent-brand marks
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher
import branding
import db
import routes_get
import template_schemas
from whitelabel import engine as tb
from whitelabel import routes as whitelabel_routes


class _DummyHandler:
    def __init__(
        self,
        path: str = "/",
        *,
        headers: dict[str, str] | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.path = path
        self.headers = headers or {}
        self.status_code: int | None = None
        self.json_body: Any = None
        self.principal = principal
        self.client_address = ("127.0.0.1", 50000)

    def _send_json(self, status: int, payload: Any, *, send_body: bool = True) -> None:
        self.status_code = status
        self.json_body = payload


def _studio_payload(slug: str, display_name: str, *, primary: str = "#10B981") -> dict[str, Any]:
    return {
        "slug": slug,
        "identity": {
            "brand_name": display_name,
            "tagline": "Verified Field Operations",
            "issuer_line": f"ISSUED BY {display_name.upper()}",
        },
        "theme": {
            "primary": primary,
            "accent": "#F59E0B",
            "background": "#0B1120",
            "panel": "#111827",
            "masthead_text": "#F8FAFC",
            "rule": "#334155",
            "muted": "#94A3B8",
            "text": "#E2E8F0",
            "font_heading": "Inter",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
            "font_caption": "Inter",
        },
    }


def _brand_config(display_name: str, *, primary: str = "#10B981", logo_path: str = "") -> dict[str, Any]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "Verified Field Operations",
        "issuer_line": f"ISSUED BY {display_name.upper()}",
        "logo_path": logo_path,
        "primary": primary,
        "background": "#0B1120",
        "accent": "#F59E0B",
        "panel": "#111827",
        "masthead_text": "#F8FAFC",
        "rule": "#334155",
        "muted": "#94A3B8",
        "text": "#E2E8F0",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


def _setup_sqlite_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    pub_dir = tmp_path / "published"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    pub_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(pub_dir))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setattr(db, "is_postgres_enabled", lambda: False)
    db.init_db()
    return data_dir, assets_dir, pub_dir


class _FakePgCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = [dict(r) for r in rows]

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _RlsPgSimulator:
    """In-memory PostgreSQL FORCE ROW LEVEL SECURITY simulator for tenant_brands & tenant_template_defaults."""

    def __init__(self) -> None:
        self.brands: dict[str, dict[str, Any]] = {}
        self.defaults: dict[tuple[str, str], dict[str, Any]] = {}
        self.tx_log: list[str] = []

    @contextlib.contextmanager
    def pg_transaction(self, tenant_id: str | None = None, *, dsn: str | None = None) -> Iterator[Any]:
        active_tid = str(tenant_id or "").strip()
        self.tx_log.append(active_tid)
        sim = self

        class _Conn:
            def execute(self, sql: str, params: Any = None) -> _FakePgCursor:
                norm = " ".join(sql.split())
                p = tuple(params or ())

                # --- tenant_brands ---
                if "FROM list_tenant_brands_admin()" in norm:
                    rows = sorted(sim.brands.values(), key=lambda r: r["subdomain_slug"])
                    return _FakePgCursor(rows)

                if norm.startswith("INSERT INTO tenant_brands"):
                    slug, row_tid = p[0], p[1]
                    if row_tid != active_tid:
                        raise PermissionError(
                            f"RLS WITH CHECK violation on tenant_brands: row tenant_id={row_tid!r} != {active_tid!r}"
                        )
                    existing = sim.brands.get(slug)
                    if existing is not None and existing["tenant_id"] != active_tid:
                        raise PermissionError(
                            f"RLS USING violation on tenant_brands update: existing={existing['tenant_id']!r} != {active_tid!r}"
                        )
                    sim.brands[slug] = {
                        "subdomain_slug": p[0],
                        "tenant_id": p[1],
                        "entity": p[2],
                        "display_name": p[3],
                        "tagline": p[4],
                        "issuer_line": p[5],
                        "logo_path": p[6],
                        "logo_mime": p[7],
                        "primary_color": p[8],
                        "background_color": p[9],
                        "accent_color": p[10],
                        "panel_color": p[11],
                        "masthead_text_color": p[12],
                        "rule_color": p[13],
                        "muted_color": p[14],
                        "text_color": p[15],
                        "font_heading": p[16],
                        "font_body": p[17],
                        "font_mono": p[18],
                        "font_caption": p[19],
                        "website_enabled": p[20],
                        "site_title": p[21],
                        "site_description": p[22],
                        "base_url": p[23],
                        "index_body": p[24],
                        "studio_kit_json": p[25],
                        "site_enabled": p[26],
                        "site_config_json": p[27],
                        "created_at": existing["created_at"] if existing else p[28],
                        "updated_at": p[29],
                    }
                    return _FakePgCursor([])

                if "FROM tenant_brands" in norm:
                    visible = [r for r in sim.brands.values() if r["tenant_id"] == active_tid]
                    if "WHERE subdomain_slug = %s OR tenant_id = %s" in norm:
                        ident = p[0]
                        matched = [r for r in visible if r["subdomain_slug"] == ident or r["tenant_id"] == ident]
                        matched.sort(key=lambda r: 0 if r["subdomain_slug"] == ident else 1)
                        return _FakePgCursor(matched[:1])
                    if "WHERE tenant_id = %s OR subdomain_slug = %s OR subdomain_slug = %s" in norm:
                        ident, _, can_slug = p[0], p[1], p[2]
                        matched = [
                            r
                            for r in visible
                            if r["tenant_id"] == ident
                            or r["subdomain_slug"] == ident
                            or r["subdomain_slug"] == can_slug
                        ]
                        matched.sort(
                            key=lambda r: 0
                            if r["tenant_id"] == ident
                            else (1 if r["subdomain_slug"] == ident else 2)
                        )
                        return _FakePgCursor(matched[:1])
                    if "WHERE tenant_id = %s ORDER BY subdomain_slug ASC" in norm:
                        tid_q = p[0]
                        matched = sorted(
                            [r for r in visible if r["tenant_id"] == tid_q],
                            key=lambda r: r["subdomain_slug"],
                        )
                        return _FakePgCursor(matched)
                    if "WHERE subdomain_slug = %s" in norm:
                        slug_q = p[0]
                        matched = [r for r in visible if r["subdomain_slug"] == slug_q]
                        return _FakePgCursor(matched[:1])

                # --- tenant_template_defaults ---
                if norm.startswith("INSERT INTO tenant_template_defaults"):
                    row_tid, tname, enabled, defaults_json, updated_at = p[0], p[1], p[2], p[3], p[4]
                    if row_tid != active_tid:
                        raise PermissionError(
                            f"RLS WITH CHECK violation on tenant_template_defaults: {row_tid!r} != {active_tid!r}"
                        )
                    sim.defaults[(row_tid, tname)] = {
                        "tenant_id": row_tid,
                        "template_name": tname,
                        "defaults_json": defaults_json,
                        "enabled": enabled,
                        "updated_at": updated_at,
                    }
                    return _FakePgCursor([])

                if "FROM tenant_template_defaults" in norm:
                    visible_d = [r for r in sim.defaults.values() if r["tenant_id"] == active_tid]
                    if "AND template_name = %s" in norm:
                        tid_q, tname_q = p[0], p[1]
                        matched = [
                            r for r in visible_d if r["tenant_id"] == tid_q and r["template_name"] == tname_q
                        ]
                        return _FakePgCursor(matched[:1])
                    if "WHERE tenant_id = %s" in norm:
                        tid_q = p[0]
                        matched = sorted(
                            [r for r in visible_d if r["tenant_id"] == tid_q],
                            key=lambda r: r["template_name"],
                        )
                        return _FakePgCursor(matched)

                raise AssertionError(f"Unhandled SQL in RLS simulator: {norm!r} params={p!r}")

        yield _Conn()


def test_sqlite_partner_brand_save_list_resolve_defaults_and_publish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, assets_dir, pub_dir = _setup_sqlite_env(monkeypatch, tmp_path)

    partner = db.AuthPrincipal(
        user_id="acme-owner",
        tenant_id="tenant-fieldit-acme",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    admin = db.AuthPrincipal(
        user_id="ops-admin",
        tenant_id="internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=("SpatialOps", "SLCreations", "Defiant Fungi", "FieldIT"),
        auth_method="internal_token",
    )

    # 1. Partner saves brand kit for slug 'acme' -> stores subdomain_slug='acme', tenant_id='tenant-fieldit-acme'
    h_save = _DummyHandler("/api/tenants/acme/brand", principal=partner)
    assert (
        whitelabel_routes.handle_post_branding(
            h_save,
            "/api/tenants/acme/brand",
            _studio_payload("acme", "Acme Field Networks", primary="#10B981"),
        )
        is True
    )
    assert h_save.status_code == 200
    assert h_save.json_body["ok"] is True
    assert h_save.json_body["publish_status"] == "published"

    row = db.get_tenant_brand("acme")
    assert row is not None
    assert row["subdomain_slug"] == "acme"
    assert row["tenant_id"] == "tenant-fieldit-acme"
    assert db.get_tenant_brand("tenant-fieldit-acme") == row

    # 2. GET /api/tenants as partner returns the saved kit
    h_list = _DummyHandler("/api/tenants", principal=partner)
    assert whitelabel_routes.handle_get_branding(h_list, "/api/tenants", {}) is True
    assert h_list.status_code == 200
    assert h_list.json_body["count"] == 1
    assert h_list.json_body["tenants"][0]["slug"] == "acme"

    # 3. branding.resolve_brand & branding.load_brand without tenant_slug resolve saved acme config
    logo_dir = assets_dir / "acme"
    logo_dir.mkdir(parents=True, exist_ok=True)
    logo_file = logo_dir / "logo.png"
    logo_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    db.upsert_tenant_brand(
        "acme",
        _brand_config("Acme Field Networks", primary="#10B981", logo_path="acme/logo.png"),
        tenant_id="tenant-fieldit-acme",
    )

    resolved = branding.resolve_brand("it_whitelabel", tenant_id="tenant-fieldit-acme")
    assert resolved["display_name"] == "Acme Field Networks"
    assert resolved["primary"] == "#10B981"
    assert Path(resolved["logo_path"]).resolve() == logo_file.resolve()

    loaded = branding.load_brand("it_whitelabel", tenant_id="tenant-fieldit-acme")
    assert loaded == resolved

    # 4. Admin PUT /api/templates/<name>/defaults with tenant_slug='acme' is readable by partner tenant-fieldit-acme
    h_put = _DummyHandler("/api/templates/letterhead/defaults", principal=admin)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_put,
            "/api/templates/letterhead/defaults",
            {"tenant_slug": "acme", "defaults": {"doc_title": "Acme Standard Brief"}},
            method="PUT",
        )
        is True
    )
    assert h_put.status_code == 200
    assert h_put.json_body["tenant_id"] == "tenant-fieldit-acme"

    h_get_defs = _DummyHandler("/api/templates/defaults", principal=partner)
    assert template_schemas.handle_get_template_schemas(h_get_defs, "/api/templates/defaults", {}) is True
    assert h_get_defs.status_code == 200
    assert h_get_defs.json_body["tenant_id"] == "tenant-fieldit-acme"
    assert h_get_defs.json_body["defaults"]["letterhead"]["defaults"]["doc_title"] == "Acme Standard Brief"

    # 5. Static publish succeeds with zero parent-brand marks and emits public slug in brand.json and HTML
    pub = brand_publisher.publish_tenant_brand("acme", output_dir=str(pub_dir))
    assert pub["status"] == "published"
    assert pub["subdomain_slug"] == "acme"

    brand_json_text = (pub_dir / "acme" / "brand.json").read_text(encoding="utf-8")
    brand_json = json.loads(brand_json_text)
    assert brand_json["subdomain_slug"] == "acme"
    assert brand_json["tenant_id"] == "acme"
    assert not branding.contains_parent_brand(brand_json_text)

    index_html = (pub_dir / "acme" / "index.html").read_text(encoding="utf-8")
    assert 'data-tenant-slug="acme"' in index_html
    assert 'data-tenant-id="acme"' in index_html
    assert "tenant-fieldit-acme" not in index_html

    status = brand_publisher.get_tenant_publish_status("acme", output_dir=str(pub_dir))
    assert status["status"] == "published"


def test_sqlite_legacy_row_backward_compatibility(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_sqlite_env(monkeypatch, tmp_path)

    # Legacy SQLite row saved without tenant_id -> tenant_id == subdomain_slug == 'legacy-co'
    saved = db.upsert_tenant_brand("legacy-co", _brand_config("Legacy Co Ops", primary="#0EA5E9"))
    assert saved["subdomain_slug"] == "legacy-co"
    assert saved["tenant_id"] == "legacy-co"

    # Lookup works via both bare slug and canonical tenant-fieldit-<slug>
    assert db.get_tenant_brand("legacy-co")["display_name"] == "Legacy Co Ops"
    assert db.get_tenant_brand("tenant-fieldit-legacy-co")["display_name"] == "Legacy Co Ops"
    assert [r["subdomain_slug"] for r in db.list_tenant_brands(tenant_id="tenant-fieldit-legacy-co")] == [
        "legacy-co"
    ]

    # branding.resolve_brand works for legacy row when passed canonical tenant-fieldit-<slug>
    resolved = branding.resolve_brand("it_whitelabel", tenant_id="tenant-fieldit-legacy-co")
    assert resolved["display_name"] == "Legacy Co Ops"

    # Admin updating legacy row preserves existing row's tenant_id ('legacy-co')
    admin = db.AuthPrincipal(
        user_id="ops-admin",
        tenant_id="internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=("SpatialOps", "FieldIT"),
        auth_method="internal_token",
    )
    h_save = _DummyHandler("/api/tenants/legacy-co/brand", principal=admin)
    assert (
        whitelabel_routes.handle_post_branding(
            h_save,
            "/api/tenants/legacy-co/brand",
            _studio_payload("legacy-co", "Legacy Co Updated", primary="#22C55E"),
        )
        is True
    )
    assert h_save.status_code == 200
    assert db.get_tenant_brand("legacy-co")["tenant_id"] == "legacy-co"


def test_postgres_rls_canonical_fieldit_tenant_scoping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, _assets_dir, pub_dir = _setup_sqlite_env(monkeypatch, tmp_path)
    pg_sim = _RlsPgSimulator()
    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", pg_sim.pg_transaction)

    partner_acme = db.AuthPrincipal(
        user_id="acme-user",
        tenant_id="tenant-fieldit-acme",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    partner_beta = db.AuthPrincipal(
        user_id="beta-user",
        tenant_id="tenant-fieldit-beta",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    admin = db.AuthPrincipal(
        user_id="ops-admin",
        tenant_id="internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=("SpatialOps", "FieldIT"),
        auth_method="internal_token",
    )

    # 1. Partner acme saves brand kit under PG RLS -> opens pg_transaction('tenant-fieldit-acme')
    h_save = _DummyHandler("/api/tenants/acme/brand", principal=partner_acme)
    assert (
        whitelabel_routes.handle_post_branding(
            h_save,
            "/api/tenants/acme/brand",
            _studio_payload("acme", "Acme PG Ops", primary="#10B981"),
        )
        is True
    )
    assert h_save.status_code == 200
    assert pg_sim.brands["acme"]["tenant_id"] == "tenant-fieldit-acme"
    assert "tenant-fieldit-acme" in pg_sim.tx_log

    # 2. GET /api/tenants returns acme for partner_acme and 0 rows for partner_beta (RLS isolation)
    h_list_acme = _DummyHandler("/api/tenants", principal=partner_acme)
    assert whitelabel_routes.handle_get_branding(h_list_acme, "/api/tenants", {}) is True
    assert h_list_acme.status_code == 200
    assert [t["slug"] for t in h_list_acme.json_body["tenants"]] == ["acme"]

    h_list_beta = _DummyHandler("/api/tenants", principal=partner_beta)
    assert whitelabel_routes.handle_get_branding(h_list_beta, "/api/tenants", {}) is True
    assert h_list_beta.status_code == 200
    assert h_list_beta.json_body["tenants"] == []

    # 3. branding.resolve_brand without tenant_slug succeeds under PG RLS
    resolved = branding.resolve_brand("it_whitelabel", tenant_id="tenant-fieldit-acme")
    assert resolved["display_name"] == "Acme PG Ops"
    assert resolved["primary"] == "#10B981"

    # Cross-tenant lookup returns static fallback, never acme's brand
    resolved_beta = branding.resolve_brand("it_whitelabel", tenant_id="tenant-fieldit-beta")
    assert resolved_beta["display_name"] != "Acme PG Ops"

    # 4. Admin seeds template defaults with tenant_slug='acme' -> writes under tenant-fieldit-acme
    h_put = _DummyHandler("/api/templates/letterhead/defaults", principal=admin)
    assert (
        template_schemas.handle_post_put_template_schemas(
            h_put,
            "/api/templates/letterhead/defaults",
            {"tenant_slug": "acme", "defaults": {"doc_title": "PG Acme Default"}},
            method="PUT",
        )
        is True
    )
    assert h_put.status_code == 200
    assert h_put.json_body["tenant_id"] == "tenant-fieldit-acme"

    # Partner acme reads the admin-seeded defaults under PG RLS; partner beta sees none
    h_get_acme = _DummyHandler("/api/templates/defaults", principal=partner_acme)
    assert template_schemas.handle_get_template_schemas(h_get_acme, "/api/templates/defaults", {}) is True
    assert h_get_acme.status_code == 200
    assert h_get_acme.json_body["defaults"]["letterhead"]["defaults"]["doc_title"] == "PG Acme Default"

    h_get_beta = _DummyHandler("/api/templates/defaults", principal=partner_beta)
    assert template_schemas.handle_get_template_schemas(h_get_beta, "/api/templates/defaults", {}) is True
    assert h_get_beta.status_code == 200
    assert h_get_beta.json_body["defaults"] == {}

    # 5. Static publish succeeds under PG RLS with zero parent-brand marks
    pub = brand_publisher.publish_tenant_brand("acme", output_dir=str(pub_dir))
    assert pub["status"] == "published"
    meta = json.loads((pub_dir / "acme" / "brand.json").read_text(encoding="utf-8"))
    assert meta["subdomain_slug"] == "acme"
    assert meta["tenant_id"] == "acme"
    assert not branding.contains_parent_brand(json.dumps(meta))
    assert tb.load_tenant_brand("acme")["identity"]["brand_name"] == "Acme PG Ops"


class _BrandRouteHandler(_DummyHandler):
    """Handler stub supporting both JSON responses and raw binary logo responses."""

    def __init__(
        self,
        path: str = "/",
        *,
        headers: dict[str, str] | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        super().__init__(path=path, headers=headers, principal=principal)
        self.response_headers: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def send_response(self, status: int) -> None:
        self.status_code = status

    def send_header(self, key: str, value: str) -> None:
        self.response_headers[key] = value

    def end_headers(self) -> None:
        pass


_SAFE_SVG_LOGO = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="12" fill="#10B981"/>'
    '<circle cx="32" cy="32" r="16" fill="#0B1120"/>'
    "</svg>"
)


def test_canonical_fieldit_tenant_brand_routes_and_logo_publish_e2e(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end regression: PUT /api/tenant/brand, logo upload, GET, and publish for tenant-fieldit-acme-msp."""
    _data_dir, assets_dir, pub_dir = _setup_sqlite_env(monkeypatch, tmp_path)
    monkeypatch.setattr(brand_publisher, "DEFAULT_TENANTS_OUTPUT_DIR", str(pub_dir))

    partner = db.AuthPrincipal(
        user_id="acme-msp-admin",
        tenant_id="tenant-fieldit-acme-msp",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # 1. PUT /api/tenant/brand saves under subdomain_slug='acme-msp', tenant_id='tenant-fieldit-acme-msp'
    h_put = _BrandRouteHandler("/api/tenant/brand", principal=partner)
    assert (
        routes_get.handle_put_tenant_brand(
            h_put,
            "/api/tenant/brand",
            {},
            _brand_config("Acme MSP Ops", primary="#10B981"),
        )
        is True
    )
    assert h_put.status_code == 200
    assert h_put.json_body["ok"] is True
    assert h_put.json_body["tenant_id"] == "tenant-fieldit-acme-msp"
    assert h_put.json_body["publish_status"] == "published"
    assert h_put.json_body["publish"]["subdomain_slug"] == "acme-msp"

    row = db.get_tenant_brand("acme-msp")
    assert row is not None
    assert row["subdomain_slug"] == "acme-msp"
    assert row["tenant_id"] == "tenant-fieldit-acme-msp"

    # 2. POST /api/tenant/brand/logo stores under <assets_dir>/acme-msp/logo.svg and publishes cleanly
    h_logo = _BrandRouteHandler("/api/tenant/brand/logo", principal=partner)
    routes_get.handle_upload_tenant_logo(
        h_logo,
        "/api/tenant/brand/logo",
        {},
        json_body={
            "filename": "acme.svg",
            "content_type": "image/svg+xml",
            "content": _SAFE_SVG_LOGO,
        },
    )
    assert h_logo.status_code == 200
    assert h_logo.json_body["ok"] is True
    assert h_logo.json_body["has_logo"] is True
    assert h_logo.json_body["logo_path"] == "acme-msp/logo.svg"
    assert h_logo.json_body["publish_status"] == "published"
    assert (assets_dir / "acme-msp" / "logo.svg").is_file()
    assert not (assets_dir / "tenant-fieldit-acme-msp").exists()

    # 3. GET /api/tenant/brand and GET /api/tenant/brand/logo resolve the canonical slug row and asset
    h_get = _BrandRouteHandler("/api/tenant/brand", principal=partner)
    assert routes_get.handle_get_tenant_brand(h_get, "/api/tenant/brand", {}) is True
    assert h_get.status_code == 200
    assert h_get.json_body["configured"] is True
    assert h_get.json_body["has_logo"] is True
    assert h_get.json_body["display_name"] == "Acme MSP Ops"
    assert h_get.json_body["tenant_id"] == "tenant-fieldit-acme-msp"

    h_get_logo = _BrandRouteHandler("/api/tenant/brand/logo", principal=partner)
    assert routes_get.handle_get_tenant_brand(h_get_logo, "/api/tenant/brand/logo", {}) is True
    assert h_get_logo.status_code == 200
    assert h_get_logo.response_headers["Content-Type"] == "image/svg+xml"
    assert b"<svg" in h_get_logo.wfile.getvalue()

    # 4. Subsequent PUT /api/tenant/brand omitting logo_path preserves 'acme-msp/logo.svg' and republishes
    put_body_no_logo = _brand_config("Acme MSP Ops v2", primary="#0EA5E9")
    put_body_no_logo.pop("logo_path")
    h_put2 = _BrandRouteHandler("/api/tenant/brand", principal=partner)
    assert routes_get.handle_put_tenant_brand(h_put2, "/api/tenant/brand", {}, put_body_no_logo) is True
    assert h_put2.status_code == 200
    assert h_put2.json_body["logo_path"] == "acme-msp/logo.svg"
    assert h_put2.json_body["publish_status"] == "published"

    # 5. publish_tenant_brand and get_tenant_publish_status work with both bare slug and canonical tenant_id
    for ident in ("acme-msp", "tenant-fieldit-acme-msp"):
        pub = brand_publisher.publish_tenant_brand(ident, output_dir=str(pub_dir))
        assert pub["status"] == "published"
        assert pub["subdomain_slug"] == "acme-msp"
        status = brand_publisher.get_tenant_publish_status(ident, output_dir=str(pub_dir))
        assert status["status"] == "published"
        assert status["subdomain_slug"] == "acme-msp"

    # 6. Verify brand.json and all 11 rendered HTML pages emit bare slug and zero parent-brand leaks
    bundle_dir = pub_dir / "acme-msp"
    assert not (pub_dir / "tenant-fieldit-acme-msp").exists()
    brand_json_text = (bundle_dir / "brand.json").read_text(encoding="utf-8")
    brand_json = json.loads(brand_json_text)
    assert brand_json["subdomain_slug"] == "acme-msp"
    assert brand_json["tenant_id"] == "acme-msp"
    assert "fieldit" not in brand_json_text.lower()
    assert not branding.contains_parent_brand(brand_json_text)

    for rel_page in brand_publisher.TENANT_HTML_PAGES:
        page_html = (bundle_dir / rel_page).read_text(encoding="utf-8")
        assert 'data-tenant-slug="acme-msp"' in page_html
        assert 'data-tenant-id="acme-msp"' in page_html
        assert "tenant-fieldit-acme-msp" not in page_html
        brand_publisher._assert_clean_output(page_html, f"acme-msp/{rel_page}", html_mode=True)

    # 7. Principal authorization remains strict: cross-tenant scope is rejected with 403
    h_cross = _BrandRouteHandler(
        "/api/tenant/brand",
        headers={"X-Tenant-Slug": "beta-net"},
        principal=partner,
    )
    assert (
        routes_get.handle_put_tenant_brand(
            h_cross,
            "/api/tenant/brand",
            {},
            _brand_config("Spoofed", primary="#10B981"),
        )
        is True
    )
    assert h_cross.status_code == 403
    assert h_cross.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 8. Non-prefixed tenant slug remains backwards compatible
    legacy_partner = db.AuthPrincipal(
        user_id="alpha-admin",
        tenant_id="alpha-net",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    h_alpha = _BrandRouteHandler("/api/tenant/brand", principal=legacy_partner)
    assert (
        routes_get.handle_put_tenant_brand(
            h_alpha,
            "/api/tenant/brand",
            {},
            _brand_config("Alpha Net", primary="#22C55E"),
        )
        is True
    )
    assert h_alpha.status_code == 200
    assert h_alpha.json_body["publish_status"] == "published"
    assert h_alpha.json_body["tenant_id"] == "alpha-net"
    assert db.get_tenant_brand("alpha-net")["subdomain_slug"] == "alpha-net"


def test_postgres_rls_brand_routes_and_logo_upload_canonical_fieldit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PUT /api/tenant/brand and logo upload preserve canonical tenant_id under PostgreSQL FORCE RLS."""
    _data_dir, assets_dir, pub_dir = _setup_sqlite_env(monkeypatch, tmp_path)
    monkeypatch.setattr(brand_publisher, "DEFAULT_TENANTS_OUTPUT_DIR", str(pub_dir))
    pg_sim = _RlsPgSimulator()
    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", pg_sim.pg_transaction)

    partner = db.AuthPrincipal(
        user_id="acme-msp-admin",
        tenant_id="tenant-fieldit-acme-msp",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    h_put = _BrandRouteHandler("/api/tenant/brand", principal=partner)
    assert (
        routes_get.handle_put_tenant_brand(
            h_put,
            "/api/tenant/brand",
            {},
            _brand_config("Acme PG MSP", primary="#10B981"),
        )
        is True
    )
    assert h_put.status_code == 200
    assert h_put.json_body["publish_status"] == "published"
    assert pg_sim.brands["acme-msp"]["tenant_id"] == "tenant-fieldit-acme-msp"

    h_logo = _BrandRouteHandler("/api/tenant/brand/logo", principal=partner)
    routes_get.handle_upload_tenant_logo(
        h_logo,
        "/api/tenant/brand/logo",
        {},
        json_body={
            "filename": "acme.svg",
            "content_type": "image/svg+xml",
            "content": _SAFE_SVG_LOGO,
        },
    )
    assert h_logo.status_code == 200
    assert h_logo.json_body["publish_status"] == "published"
    assert h_logo.json_body["has_logo"] is True
    assert (assets_dir / "acme-msp" / "logo.svg").is_file()
    assert pg_sim.brands["acme-msp"]["logo_path"] == "acme-msp/logo.svg"
    assert pg_sim.brands["acme-msp"]["tenant_id"] == "tenant-fieldit-acme-msp"

