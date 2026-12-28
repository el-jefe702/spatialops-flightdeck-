"""Tests for explicit tenant subdomain publish endpoint and live publish status transitions."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app as backend_app  # noqa: E402
import db  # noqa: E402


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


def _setup_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    tenants_dir = tmp_path / "nginx_tenants"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    tenants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tenants_dir))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    db.reset_init_state()
    db.init_db()
    return data_dir, assets_dir, tenants_dir


def _studio_payload(
    slug: str,
    brand_name: str,
    *,
    primary: str = "#10B981",
    tagline: str = "Independent Partner Infrastructure",
) -> dict[str, Any]:
    return {
        "slug": slug,
        "identity": {
            "brand_name": brand_name,
            "workspace_title": "FIELD OPERATIONS",
            "tagline": tagline,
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


def test_publish_lifecycle_unpublished_to_published_to_stale_and_republish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, _, tenants_dir = _setup_env(monkeypatch, tmp_path)

    # 1. Save initial brand kit -> status must be unpublished
    h_save = _send(
        "POST",
        "/api/tenants/acme-field/brand",
        payload=_studio_payload("acme-field", "Acme Field Systems", primary="#38BDF8"),
    )
    assert h_save.status_code == 200
    assert h_save.json_body["ok"] is True
    assert h_save.json_body["publish_status"] == "unpublished"
    assert h_save.json_body["subdomain_url"] == "https://acme-field.fieldit.app"
    assert h_save.json_body["brand_kit"]["publish_status"] == "unpublished"
    assert not (tenants_dir / "acme-field" / "brand.css").exists()

    # GET /brand also reports unpublished
    h_get_1 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_1.status_code == 200
    assert h_get_1.json_body["publish_status"] == "unpublished"
    assert h_get_1.json_body["subdomain_url"] == "https://acme-field.fieldit.app"

    # 2. Publish subdomain -> HTTP 200, atomic symlink created, metadata returned
    h_pub = _send("POST", "/api/tenants/acme-field/brand/publish", payload={})
    assert h_pub.status_code == 200
    pub_body = h_pub.json_body
    assert pub_body["ok"] is True
    assert pub_body["status"] == "published"
    assert pub_body["published"] is True
    assert pub_body["subdomain_slug"] == "acme-field"
    assert pub_body["subdomain_url"] == "https://acme-field.fieldit.app"
    assert isinstance(pub_body["sha256"], str) and len(pub_body["sha256"]) == 64
    assert isinstance(pub_body["published_at"], str) and pub_body["published_at"].endswith("Z")
    assert "brand.css" in pub_body["files"]
    assert "index.html" in pub_body["files"]

    bundle_link = tenants_dir / "acme-field"
    assert bundle_link.is_symlink()
    css_v1 = (bundle_link / "brand.css").read_text(encoding="utf-8")
    assert "--fd-brand-primary: #38BDF8;" in css_v1

    # GET /brand now reports published with matching sha256
    h_get_2 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_2.status_code == 200
    assert h_get_2.json_body["publish_status"] == "published"
    assert h_get_2.json_body["publish"]["sha256"] == pub_body["sha256"]
    assert h_get_2.json_body["publish"]["published_at"] == pub_body["published_at"]

    # 3. Edit brand kit and save without republishing -> status becomes stale, live bundle unchanged
    h_save_2 = _send(
        "POST",
        "/api/tenants/acme-field/brand",
        payload=_studio_payload(
            "acme-field",
            "Acme Field Systems",
            primary="#F59E0B",
            tagline="Updated Tagline Pending Publish",
        ),
    )
    assert h_save_2.status_code == 200
    assert h_save_2.json_body["publish_status"] == "stale"
    assert h_save_2.json_body["subdomain_url"] == "https://acme-field.fieldit.app"
    assert "--fd-brand-primary: #38BDF8;" in (bundle_link / "brand.css").read_text(encoding="utf-8")

    h_get_3 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_3.status_code == 200
    assert h_get_3.json_body["publish_status"] == "stale"

    # 4. Republish -> status returns to published and live bundle updates atomically
    h_pub_2 = _send("POST", "/api/tenants/acme-field/brand/publish", payload={})
    assert h_pub_2.status_code == 200
    assert h_pub_2.json_body["status"] == "published"
    assert h_pub_2.json_body["sha256"] != pub_body["sha256"]
    assert "--fd-brand-primary: #F59E0B;" in (bundle_link / "brand.css").read_text(encoding="utf-8")

    h_get_4 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_4.status_code == 200
    assert h_get_4.json_body["publish_status"] == "published"


def test_publish_enforces_rbac_and_tenant_scope_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, _, tenants_dir = _setup_env(monkeypatch, tmp_path)

    # Seed two tenants
    assert _send("POST", "/api/tenants/tenant-alpha/brand", payload=_studio_payload("tenant-alpha", "Alpha Ops")).status_code == 200
    assert _send("POST", "/api/tenants/tenant-beta/brand", payload=_studio_payload("tenant-beta", "Beta Ops")).status_code == 200

    alpha_op_key = db.create_tenant_api_key("tenant-alpha", role="tenant_operator", label="alpha-op")["api_key"]
    alpha_viewer_key = db.create_tenant_api_key("tenant-alpha", role="tenant_viewer", label="alpha-viewer")["api_key"]

    # Read-only viewer fails closed with 403 FORBIDDEN_READ_ONLY
    h_viewer = _send(
        "POST",
        "/api/tenants/tenant-alpha/brand/publish",
        headers={"Authorization": f"Bearer {alpha_viewer_key}"},
        payload={},
    )
    assert h_viewer.status_code == 403
    assert h_viewer.json_body["error"] == "FORBIDDEN_READ_ONLY"
    assert not (tenants_dir / "tenant-alpha").exists()

    # Cross-tenant operator fails closed with 403 FORBIDDEN_TENANT_SCOPE
    h_cross = _send(
        "POST",
        "/api/tenants/tenant-beta/brand/publish",
        headers={"Authorization": f"Bearer {alpha_op_key}"},
        payload={},
    )
    assert h_cross.status_code == 403
    assert h_cross.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"
    assert not (tenants_dir / "tenant-beta").exists()

    # Own-tenant operator succeeds with 200
    h_own = _send(
        "POST",
        "/api/tenants/tenant-alpha/brand/publish",
        headers={"Authorization": f"Bearer {alpha_op_key}"},
        payload={},
    )
    assert h_own.status_code == 200
    assert h_own.json_body["status"] == "published"
    assert (tenants_dir / "tenant-alpha" / "brand.css").is_file()


def test_publish_missing_tenant_404_and_invalid_kit_422(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, _, tenants_dir = _setup_env(monkeypatch, tmp_path)

    # Missing tenant in SQLite -> 404
    h_missing = _send("POST", "/api/tenants/does-not-exist/brand/publish", payload={})
    assert h_missing.status_code == 404
    assert h_missing.json_body["error"] == "tenant_not_found"

    # Invalid slug -> 422
    h_bad_slug = _send("POST", "/api/tenants/spatialops/brand/publish", payload={})
    assert h_bad_slug.status_code == 422
    assert h_bad_slug.json_body["error"] == "invalid_brand_publish"

    # Saved tenant referencing a missing logo file -> 422 with clear error message
    db.upsert_tenant_brand(
        "broken-logo",
        {
            "entity": "it_whitelabel",
            "display_name": "Broken Logo Co",
            "tagline": "Testing missing logo failure",
            "issuer_line": "Broken Logo Co · Ops",
            "logo_path": "nonexistent-logo.png",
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
        },
    )
    h_missing_logo = _send("POST", "/api/tenants/broken-logo/brand/publish", payload={})
    assert h_missing_logo.status_code == 422
    assert h_missing_logo.json_body["error"] == "invalid_brand_publish"
    assert "logo" in h_missing_logo.json_body["message"].lower()
    assert not (tenants_dir / "broken-logo").exists()


def test_branding_studio_frontend_publish_controls_contract() -> None:
    html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "branding.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    assert 'id="btn-publish-subdomain"' in html
    assert 'id="subdomain-publish-pill"' in html
    assert 'id="subdomain-live-link"' in html
    assert "/brand/publish" in js
    assert "publishSubdomain" in js
    assert "renderPublishStatus" in js
