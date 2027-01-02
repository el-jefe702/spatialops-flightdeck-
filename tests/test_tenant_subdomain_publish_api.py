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

    # 1. Save initial brand kit via POST /brand -> automatically publishes atomic bundle
    h_save = _send(
        "POST",
        "/api/tenants/acme-field/brand",
        payload=_studio_payload("acme-field", "Acme Field Systems", primary="#38BDF8"),
    )
    assert h_save.status_code == 200
    assert h_save.json_body["ok"] is True
    assert h_save.json_body["publish_status"] == "published"
    assert h_save.json_body["subdomain_url"] == "https://acme-field.fieldit.app"
    assert h_save.json_body["brand_kit"]["publish_status"] == "published"
    pub_v1 = h_save.json_body["publish"]
    assert pub_v1["published"] is True
    assert isinstance(pub_v1["sha256"], str) and len(pub_v1["sha256"]) == 64
    assert isinstance(pub_v1["published_at"], str) and pub_v1["published_at"].endswith("Z")
    assert "brand.css" in pub_v1["files"]
    assert "index.html" in pub_v1["files"]

    bundle_link = tenants_dir / "acme-field"
    assert bundle_link.is_symlink()
    css_v1 = (bundle_link / "brand.css").read_text(encoding="utf-8")
    assert "--fd-brand-primary: #38BDF8;" in css_v1

    # GET /brand reports published with matching sha256
    h_get_1 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_1.status_code == 200
    assert h_get_1.json_body["publish_status"] == "published"
    assert h_get_1.json_body["subdomain_url"] == "https://acme-field.fieldit.app"
    assert h_get_1.json_body["publish"]["sha256"] == pub_v1["sha256"]
    assert h_get_1.json_body["publish"]["published_at"] == pub_v1["published_at"]

    # 2. Direct DB mutation without republishing -> status becomes stale, live bundle unchanged
    from whitelabel import engine as tb

    with db.STATE_LOCK:
        tb.save_tenant_brand(
            "acme-field",
            _studio_payload(
                "acme-field",
                "Acme Field Systems",
                primary="#F59E0B",
                tagline="Updated Tagline Pending Publish",
            ),
        )
    assert "--fd-brand-primary: #38BDF8;" in (bundle_link / "brand.css").read_text(encoding="utf-8")

    h_get_2 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_2.status_code == 200
    assert h_get_2.json_body["publish_status"] == "stale"

    # 3. Explicit POST /brand/publish -> status returns to published and live bundle updates atomically
    h_pub_2 = _send("POST", "/api/tenants/acme-field/brand/publish", payload={})
    assert h_pub_2.status_code == 200
    assert h_pub_2.json_body["status"] == "published"
    assert h_pub_2.json_body["sha256"] != pub_v1["sha256"]
    assert "--fd-brand-primary: #F59E0B;" in (bundle_link / "brand.css").read_text(encoding="utf-8")

    # 4. Subsequent POST /brand updates live bundle directly
    h_save_3 = _send(
        "POST",
        "/api/tenants/acme-field/brand",
        payload=_studio_payload("acme-field", "Acme Field Systems", primary="#10B981"),
    )
    assert h_save_3.status_code == 200
    assert h_save_3.json_body["publish_status"] == "published"
    assert "--fd-brand-primary: #10B981;" in (bundle_link / "brand.css").read_text(encoding="utf-8")

    h_get_4 = _send("GET", "/api/tenants/acme-field/brand")
    assert h_get_4.status_code == 200
    assert h_get_4.json_body["publish_status"] == "published"


def test_publish_enforces_rbac_and_tenant_scope_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, _, tenants_dir = _setup_env(monkeypatch, tmp_path)
    from whitelabel import engine as tb

    # Seed two unpublished tenants directly in DB so RBAC tests verify publish side-effects cleanly
    with db.STATE_LOCK:
        tb.save_tenant_brand("tenant-alpha", _studio_payload("tenant-alpha", "Alpha Ops"))
        tb.save_tenant_brand("tenant-beta", _studio_payload("tenant-beta", "Beta Ops"))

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


def test_brand_get_and_post_single_db_query_and_o1_file_opens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import builtins
    from collections import Counter

    import brand_publisher

    _, assets_dir, tenants_dir = _setup_env(monkeypatch, tmp_path)

    # Seed tenant with site_enabled=True
    payload = _studio_payload("perf-tenant", "Perf Tenant Ops", primary="#38BDF8")
    payload["site"] = {"enabled": True, "title": "Perf Portal"}
    h_init = _send("POST", "/api/tenants/perf-tenant/brand", payload=payload)
    assert h_init.status_code == 200

    # Verify POST /api/tenants/<slug>/brand executes only 1 db.get_tenant_brand call
    post_db_calls = 0
    real_get_brand = db.get_tenant_brand

    def _counting_get_brand(*args: Any, **kwargs: Any) -> Any:
        nonlocal post_db_calls
        post_db_calls += 1
        return real_get_brand(*args, **kwargs)

    monkeypatch.setattr(db, "get_tenant_brand", _counting_get_brand)
    h_post = _send("POST", "/api/tenants/perf-tenant/brand", payload=payload)
    assert h_post.status_code == 200
    assert post_db_calls == 1
    monkeypatch.setattr(db, "get_tenant_brand", real_get_brand)

    def _build_site_dir(name: str, page_count: int) -> Path:
        sdir = tmp_path / name
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "index.html").write_text(
            "<!DOCTYPE html><html><body><h1>Perf Portal</h1></body></html>",
            encoding="utf-8",
        )
        pages_dir = sdir / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(page_count - 1):
            (pages_dir / f"page-{idx:03d}.html").write_text(
                f"<!DOCTYPE html><html><body><p>Page {idx}</p></body></html>",
                encoding="utf-8",
            )
        return sdir

    real_open = builtins.open
    tracked_roots = (str(tenants_dir.resolve()), str(assets_dir.resolve()))
    observed_opens: list[int] = []
    for count in (10, 200):
        site_src = _build_site_dir(f"site_{count}", count)
        pub_res = brand_publisher.publish_tenant_site(
            "perf-tenant",
            str(site_src),
            output_dir=str(tenants_dir),
        )
        assert pub_res["status"] == "published"
        assert pub_res["site_published"] is True
        assert ".publish-meta.json" not in pub_res["files"]

        meta_file = (tenants_dir / "perf-tenant").resolve() / ".publish-meta.json"
        assert meta_file.is_file()
        meta_raw = meta_file.read_text(encoding="utf-8")
        assert "spatialops" not in meta_raw.lower()
        assert "slcreations" not in meta_raw.lower()
        assert "defiant" not in meta_raw.lower()

        # Measure DB calls and file opens on GET /api/tenants/<slug>/brand
        get_db_calls = 0

        def _counting_get_brand_read(*args: Any, **kwargs: Any) -> Any:
            nonlocal get_db_calls
            get_db_calls += 1
            return real_get_brand(*args, **kwargs)

        opened_paths: list[str] = []

        def _make_counting_open(bucket: list[str]) -> Any:
            def _counting_open(file: Any, *args: Any, **kwargs: Any) -> Any:
                if isinstance(file, (str, Path)):
                    resolved = str(Path(file).resolve())
                    if any(resolved.startswith(r) for r in tracked_roots):
                        bucket.append(resolved)
                return real_open(file, *args, **kwargs)

            return _counting_open

        monkeypatch.setattr(db, "get_tenant_brand", _counting_get_brand_read)
        monkeypatch.setattr(builtins, "open", _make_counting_open(opened_paths))
        try:
            h_get = _send("GET", "/api/tenants/perf-tenant/brand")
        finally:
            monkeypatch.setattr(builtins, "open", real_open)
            monkeypatch.setattr(db, "get_tenant_brand", real_get_brand)

        assert h_get.status_code == 200
        assert get_db_calls == 1
        assert len(opened_paths) <= 3, f"Expected <=3 opens, got {len(opened_paths)}: {opened_paths}"
        dup_opens = sum(c - 1 for c in Counter(opened_paths).values() if c > 1)
        assert dup_opens == 0, f"Unexpected duplicate file opens: {Counter(opened_paths)}"
        observed_opens.append(len(opened_paths))

        # Parity between explicit POST /brand/publish and GET /brand
        h_pub = _send("POST", "/api/tenants/perf-tenant/brand/publish", payload={})
        assert h_pub.status_code == 200
        h_get_after = _send("GET", "/api/tenants/perf-tenant/brand")
        assert h_get_after.status_code == 200
        assert h_get_after.json_body["publish_status"] == "published"
        assert h_get_after.json_body["publish"]["sha256"] == h_pub.json_body["sha256"]
        assert h_get_after.json_body["publish"]["published_at"] == h_pub.json_body["published_at"]
        assert h_get_after.json_body["publish"]["files"] == h_pub.json_body["files"]

    # File opens are O(1) — identical between 10-file and 200-file sites
    assert observed_opens[0] == observed_opens[1]


def test_publish_status_logo_replacement_flips_stale_and_republish_restores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, assets_dir, _ = _setup_env(monkeypatch, tmp_path)

    h_save = _send(
        "POST",
        "/api/tenants/logo-ops/brand",
        payload=_studio_payload("logo-ops", "Logo Ops Systems", primary="#10B981"),
    )
    assert h_save.status_code == 200

    svg_v1 = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><circle cx="16" cy="16" r="10" fill="#10B981"/></svg>'
    h_upload = _send(
        "POST",
        "/api/tenants/logo-ops/assets",
        payload={"slot": "logo", "filename": "logo.svg", "svg_text": svg_v1},
    )
    assert h_upload.status_code == 200
    assert h_upload.json_body["publish_status"] == "published"

    h_get_1 = _send("GET", "/api/tenants/logo-ops/brand")
    assert h_get_1.status_code == 200
    assert h_get_1.json_body["publish_status"] == "published"

    # Mutate the uploaded logo bytes in place without republishing -> must flip to stale
    row = db.get_tenant_brand("logo-ops")
    assert row is not None and row["logo_path"]
    logo_disk_path = assets_dir / "logo-ops" / Path(str(row["logo_path"])).name
    assert logo_disk_path.is_file()
    svg_v2 = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="4" y="4" width="24" height="24" fill="#F59E0B"/></svg>'
    logo_disk_path.write_text(svg_v2, encoding="utf-8")

    h_get_stale = _send("GET", "/api/tenants/logo-ops/brand")
    assert h_get_stale.status_code == 200
    assert h_get_stale.json_body["publish_status"] == "stale"

    # Republishing restores published status
    h_repub = _send("POST", "/api/tenants/logo-ops/brand/publish", payload={})
    assert h_repub.status_code == 200
    assert h_repub.json_body["status"] == "published"

    h_get_restored = _send("GET", "/api/tenants/logo-ops/brand")
    assert h_get_restored.status_code == 200
    assert h_get_restored.json_body["publish_status"] == "published"
    assert h_get_restored.json_body["publish"]["sha256"] == h_repub.json_body["sha256"]
    assert h_get_restored.json_body["publish"]["files"] == h_repub.json_body["files"]


def test_publish_status_legacy_fallback_when_sidecar_missing_or_corrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import brand_publisher

    _, _, tenants_dir = _setup_env(monkeypatch, tmp_path)

    payload = _studio_payload("legacy-ops", "Legacy Ops Systems", primary="#38BDF8")
    payload["site"] = {"enabled": True, "title": "Legacy Portal"}
    h_save = _send("POST", "/api/tenants/legacy-ops/brand", payload=payload)
    assert h_save.status_code == 200

    site_src = tmp_path / "legacy_site"
    site_src.mkdir(parents=True, exist_ok=True)
    (site_src / "index.html").write_text(
        "<!DOCTYPE html><html><body><h1>Legacy Portal</h1></body></html>",
        encoding="utf-8",
    )
    pub_res = brand_publisher.publish_tenant_site(
        "legacy-ops",
        str(site_src),
        output_dir=str(tenants_dir),
    )
    assert pub_res["status"] == "published"

    h_fast = _send("GET", "/api/tenants/legacy-ops/brand")
    assert h_fast.status_code == 200
    fast_pub = h_fast.json_body["publish"]
    assert fast_pub["status"] == "published"
    assert fast_pub["sha256"] == pub_res["sha256"]
    assert fast_pub["files"] == pub_res["files"]

    meta_path = (tenants_dir / "legacy-ops").resolve() / ".publish-meta.json"
    assert meta_path.is_file()

    # 1. Missing sidecar -> legacy full-scan fallback returns identical sha256, files, and status
    meta_path.unlink()
    h_missing = _send("GET", "/api/tenants/legacy-ops/brand")
    assert h_missing.status_code == 200
    missing_pub = h_missing.json_body["publish"]
    assert missing_pub["status"] == "published"
    assert missing_pub["sha256"] == fast_pub["sha256"]
    assert missing_pub["published_at"] == fast_pub["published_at"]
    assert missing_pub["files"] == fast_pub["files"]
    assert missing_pub["site_stale"] is False

    # 2. Malformed JSON sidecar -> legacy full-scan fallback
    meta_path.write_text("{not valid json", encoding="utf-8")
    h_corrupt = _send("GET", "/api/tenants/legacy-ops/brand")
    assert h_corrupt.status_code == 200
    assert h_corrupt.json_body["publish"]["status"] == "published"
    assert h_corrupt.json_body["publish"]["sha256"] == fast_pub["sha256"]

    # 3. Invalid schema sidecar -> legacy full-scan fallback
    meta_path.write_text(json.dumps({"sha256": "too-short", "files": []}), encoding="utf-8")
    h_invalid = _send("GET", "/api/tenants/legacy-ops/brand")
    assert h_invalid.status_code == 200
    assert h_invalid.json_body["publish"]["status"] == "published"
    assert h_invalid.json_body["publish"]["sha256"] == fast_pub["sha256"]

