"""Tests for opt-in tenant website toggle, persistence, validation, Zola build endpoint, and Stage 02c convergence."""
from __future__ import annotations

import io
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_stage02c_04  # noqa: E402
import zola_runner  # noqa: E402
from backend import routes_get  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402

DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"


class _DummyHandler:
    def __init__(self, path: str = "", principal: db.AuthPrincipal | None = None) -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()
        if principal is not None:
            self.principal = principal

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass


def _init_temp_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = data_dir / "tenant_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    tenants_dir = tmp_path / "tenants"
    tenants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tenants_dir))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _sample_brand_payload(
    *,
    slug: str = "meridian-ops",
    website_enabled: bool = True,
    site_title: str = "Meridian Field Operations",
    site_description: str = "Deterministic static deliverable portal",
    base_url: str = "https://ops.meridianfield.example",
    index_body: str = "Welcome to Meridian Field Operations static portal.",
) -> dict[str, Any]:
    return {
        "slug": slug,
        "identity": {
            "brand_name": "Meridian Field Engineering",
            "workspace_title": "DISPATCH COMMAND",
            "tagline": "Independent Field Telemetry",
            "domain": "ops.meridianfield.example",
            "footer_label": "Meridian Field Engineering · Private Workspace",
            "support_label": "noc@meridianfield.example",
        },
        "theme": {
            "preset_id": "arctic-telemetry",
            "primary": "#38BDF8",
            "secondary": "#818CF8",
            "canvas": "#0B0D14",
            "surface": "#111827",
            "font_display": "Space Grotesk",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
        },
        "visuals": {
            "emblem_style": "compass-grid",
            "backdrop_style": "coordinate-grid",
        },
        "website": {
            "website_enabled": website_enabled,
            "site_title": site_title,
            "site_description": site_description,
            "base_url": base_url,
            "index_body": index_body,
        },
    }


def _mock_zola_0236(
    monkeypatch: pytest.MonkeyPatch,
    *,
    inject_js: bool = False,
    inject_parent_brand: bool = False,
    captured_stage: dict[str, str] | None = None,
    captured_envs: list[dict[str, str]] | None = None,
) -> None:
    def _fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).name.lower()
        if "typst" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "zola" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="zola 0.23.6\n", stderr="")
            if captured_envs is not None and isinstance(kw.get("env"), dict):
                captured_envs.append(dict(kw["env"]))
            stage_root = Path(cmd[cmd.index("--root") + 1])
            out_dir = Path(cmd[cmd.index("--output-dir") + 1])
            if captured_stage is not None:
                for p in stage_root.rglob("*"):
                    if p.is_file():
                        rel = p.relative_to(stage_root).as_posix()
                        captured_stage[rel] = p.read_text(encoding="utf-8", errors="replace")
            out_dir.mkdir(parents=True, exist_ok=True)
            index_md = (stage_root / "content" / "_index.md").read_text(encoding="utf-8")
            extra_html = ""
            if inject_js:
                extra_html += "<script>alert(1)</script>"
            if inject_parent_brand:
                extra_html += "<p>Powered by SpatialOps, LLC</p>"
            (out_dir / "index.html").write_text(
                f"<!DOCTYPE html><html><body><main>{index_md}</main>{extra_html}</body></html>",
                encoding="utf-8",
            )
            static_dir = stage_root / "static"
            if static_dir.is_dir():
                for asset in static_dir.rglob("*"):
                    if asset.is_file():
                        dst = out_dir / asset.relative_to(static_dir)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(asset.read_bytes())
            return subprocess.CompletedProcess(cmd, 0, stdout="Done in 10ms.\n", stderr="")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)


def test_brand_kit_persists_website_fields_in_db_and_returns_on_get(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    payload = _sample_brand_payload(website_enabled=True)

    h_post = _DummyHandler("/api/tenants/meridian-ops/brand")
    assert routes_branding.handle_post_branding(h_post, "/api/tenants/meridian-ops/brand", payload) is True
    assert h_post.status_code == 200
    assert h_post.json_body["ok"] is True

    # Verify persistence in db.tenant_brands
    row = db.get_tenant_brand("meridian-ops")
    assert row is not None
    assert row["website_enabled"] is True
    assert row["site_title"] == "Meridian Field Operations"
    assert row["site_description"] == "Deterministic static deliverable portal"
    assert row["base_url"] == "https://ops.meridianfield.example"
    assert row["index_body"] == "Welcome to Meridian Field Operations static portal."

    # Verify GET /api/tenants/<slug>/brand returns all five website fields
    h_get = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_get.handle_get(h_get, send_body=True)
    assert h_get.status_code == 200
    assert h_get.json_body["website_enabled"] is True
    assert h_get.json_body["site_title"] == "Meridian Field Operations"
    assert h_get.json_body["site_description"] == "Deterministic static deliverable portal"
    assert h_get.json_body["base_url"] == "https://ops.meridianfield.example"
    assert h_get.json_body["index_body"] == "Welcome to Meridian Field Operations static portal."
    assert h_get.json_body["website"]["website_enabled"] is True


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("site_title", "SpatialOps Portal"),
        ("site_description", "Built by SLCreations, LLC"),
        ("index_body", "Partnering with Defiant Fungi lab"),
        ("base_url", "https://spatialops.example"),
        ("base_url", "http://insecure.example"),
        ("base_url", "javascript:alert(1)"),
        ("base_url", "not a url"),
        ("base_url", "https://user:pass@ops.example"),
    ],
)
def test_website_fields_reject_parent_brands_and_invalid_urls_with_422(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str, bad_value: str
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    payload = _sample_brand_payload()
    payload["website"][field] = bad_value

    h = _DummyHandler("/api/tenants/meridian-ops/brand")
    assert routes_branding.handle_post_branding(h, "/api/tenants/meridian-ops/brand", payload) is True
    assert h.status_code == 422
    assert h.json_body["error"] == "invalid_brand_kit"


def test_site_build_endpoint_enforces_write_rbac_tenant_isolation_and_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    payload = _sample_brand_payload(website_enabled=False)
    h_save = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_branding.handle_post_branding(h_save, "/api/tenants/meridian-ops/brand", payload)
    assert h_save.status_code == 200

    # Read-only viewer -> 403
    viewer = db.AuthPrincipal(
        user_id="viewer-1",
        tenant_id="meridian-ops",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_ro = _DummyHandler("/api/tenants/meridian-ops/site/build", principal=viewer)
    assert routes_branding.handle_post_branding(h_ro, "/api/tenants/meridian-ops/site/build", {}) is True
    assert h_ro.status_code == 403
    assert h_ro.json_body["error"] == "FORBIDDEN_READ_ONLY"

    # Cross-tenant operator -> 403
    other_op = db.AuthPrincipal(
        user_id="op-other",
        tenant_id="other-tenant",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_cross = _DummyHandler("/api/tenants/meridian-ops/site/build", principal=other_op)
    assert routes_branding.handle_post_branding(h_cross, "/api/tenants/meridian-ops/site/build", {}) is True
    assert h_cross.status_code == 403
    assert h_cross.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # website_enabled is False -> 409 site_disabled
    h_disabled = _DummyHandler("/api/tenants/meridian-ops/site/build")
    assert routes_branding.handle_post_branding(h_disabled, "/api/tenants/meridian-ops/site/build", {}) is True
    assert h_disabled.status_code == 409
    assert h_disabled.json_body["error"] == "site_disabled"


def test_site_build_endpoint_compiles_with_logo_determinism_and_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    captured_envs: list[dict[str, str]] = []
    _mock_zola_0236(monkeypatch, captured_stage=captured_stage, captured_envs=captured_envs)

    # Save tenant brand kit with website_enabled=True
    payload = _sample_brand_payload(website_enabled=True)
    h_save = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_branding.handle_post_branding(h_save, "/api/tenants/meridian-ops/brand", payload)
    assert h_save.status_code == 200

    # Upload a custom SVG logo for the tenant
    logo_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><circle cx="16" cy="16" r="12" fill="#38BDF8"/></svg>'
    h_logo = _DummyHandler("/api/tenants/meridian-ops/assets")
    routes_branding.handle_post_branding(
        h_logo,
        "/api/tenants/meridian-ops/assets",
        {"slot": "logo", "filename": "meridian-logo.svg", "svg_text": logo_svg},
    )
    assert h_logo.status_code == 200

    # Build twice with same SOURCE_DATE_EPOCH and confirm deterministic manifest_sha256
    h_b1 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(
        h_b1, "/api/tenants/meridian-ops/site/build", {"source_date_epoch": 1735200000}
    )
    assert h_b1.status_code == 200
    assert h_b1.json_body["ok"] is True
    assert h_b1.json_body["status"] == "PASS"
    assert h_b1.json_body["zola_version"] == "zola 0.23.6"
    assert h_b1.json_body["file_count"] >= 4
    assert len(h_b1.json_body["manifest_sha256"]) == 64

    h_b2 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(
        h_b2, "/api/tenants/meridian-ops/site/build", {"source_date_epoch": 1735200000}
    )
    assert h_b2.status_code == 200
    assert h_b2.json_body["manifest_sha256"] == h_b1.json_body["manifest_sha256"]

    # Confirm templates/zola/, tenant logo embedding, and SOURCE_DATE_EPOCH
    assert "templates/base.html" in captured_stage
    assert "static/brand/logo.svg" in captured_stage
    assert captured_envs and captured_envs[0]["SOURCE_DATE_EPOCH"] == "1735200000"

    # Confirm security violations (JS or parent brand marks) fail closed with HTTP 422
    _mock_zola_0236(monkeypatch, inject_js=True)
    h_js = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(h_js, "/api/tenants/meridian-ops/site/build", {})
    assert h_js.status_code == 422
    assert h_js.json_body["error_code"] == "zola_security_violation"

    _mock_zola_0236(monkeypatch, inject_parent_brand=True)
    h_pb = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(h_pb, "/api/tenants/meridian-ops/site/build", {})
    assert h_pb.status_code == 422
    assert h_pb.json_body["error_code"] == "zola_security_violation"


def test_site_build_endpoint_returns_unavailable_when_zola_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    payload = _sample_brand_payload(website_enabled=True)
    h_save = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_branding.handle_post_branding(h_save, "/api/tenants/meridian-ops/brand", payload)
    assert h_save.status_code == 200

    def _missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("zola not installed")

    monkeypatch.setattr(subprocess, "run", _missing)
    h_build = _DummyHandler("/api/tenants/meridian-ops/site/build")
    assert routes_branding.handle_post_branding(h_build, "/api/tenants/meridian-ops/site/build", {}) is True
    assert h_build.status_code == 503
    assert h_build.json_body["ok"] is False
    assert h_build.json_body["status"] == "UNAVAILABLE"
    assert h_build.json_body["available"] is False
    assert h_build.json_body["error_code"] == "zola_unavailable"
    assert "INSTALL_ZOLA=true" in h_build.json_body["hint"]


def test_stage02c_whitelabel_site_build_embeds_tenant_logo_and_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_zola_0236(monkeypatch, captured_stage=captured_stage)

    # Save tenant brand kit + logo
    payload = _sample_brand_payload(slug="northwind-ops", website_enabled=True)
    h_save = _DummyHandler("/api/tenants/northwind-ops/brand")
    routes_branding.handle_post_branding(h_save, "/api/tenants/northwind-ops/brand", payload)
    assert h_save.status_code == 200

    logo_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#38BDF8"/></svg>'
    h_logo = _DummyHandler("/api/tenants/northwind-ops/assets")
    routes_branding.handle_post_branding(
        h_logo,
        "/api/tenants/northwind-ops/assets",
        {"slot": "logo", "filename": "northwind.svg", "svg_text": logo_svg},
    )
    assert h_logo.status_code == 200

    mid = "MAT-20261226-201"
    db.create_matter(
        "northwind-ops",
        mid,
        entity="IT WhiteLabel",
        nickname="Edge Telemetry Node",
        intake_summary="Field rack deployment for independent partner",
    )
    db.update_state(
        "northwind-ops",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"}},
        allow_quote_approval=True,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n\nEdge rack enclosure.", tenant_id="northwind-ops")

    class _StageHandler:
        def __init__(self) -> None:
            self.headers = {"X-Tenant-Id": "northwind-ops"}
            self.status_code = 0
            self.payload: dict[str, Any] = {}

        def _send_json(self, code: int, body: dict[str, Any]) -> None:
            self.status_code = code
            self.payload = body

    sh = _StageHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        sh,
        "/api/stage02c/compile",
        {
            "matter_id": mid,
            "tenant_id": "northwind-ops",
            "tenant_slug": "northwind-ops",
            "include_static_site": True,
        },
    )
    assert sh.status_code == 200
    site_build = sh.payload["site_build"]
    assert site_build["status"] == "PASS"
    assert zola_runner.REQUIRED_ZOLA_VERSION in site_build["zola_version"]
    assert len(site_build["manifest_sha256"]) == 64

    assert "templates/base.html" in captured_stage
    assert "static/brand/logo.svg" in captured_stage

    zip_bytes = doc_helpers.get_matter_bytes(mid, f"{mid}_Site_v1.1.zip", tenant_id="northwind-ops")
    assert zip_bytes is not None
    zp = tmp_path / "stage02c_site.zip"
    zp.write_bytes(zip_bytes)
    with zipfile.ZipFile(zp, "r") as zf:
        names = set(zf.namelist())
        assert {"index.html", "brand.css", "site.css", "brand/logo.svg", "manifest.json"}.issubset(names)


def test_branding_ui_exposes_opt_in_website_toggle_and_fields() -> None:
    html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    js = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    for required_id in (
        'id="tab-schemas"',
        'id="panel-schemas"',
        'id="toggle-zola-website"',
        'id="input-zola-site-title"',
        'id="input-zola-site-description"',
        'id="input-site-base-url"',
        'id="input-site-index-body"',
        'id="btn-build-site"',
        'id="site-build-result"',
    ):
        assert required_id in html, f"Missing {required_id} in branding.html"

    for required_js in (
        "website_enabled",
        "site_title",
        "site_description",
        "base_url",
        "index_body",
        "/site/build",
    ):
        assert required_js in js, f"Missing {required_js} in flightdeck-branding-ui.js"


def test_build_and_publish_tenant_site_wires_contact_email_and_site_cta(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import tomllib

    _init_temp_env(monkeypatch, tmp_path)
    captured_stage: dict[str, str] = {}
    _mock_zola_0236(monkeypatch, captured_stage=captured_stage)

    payload = _sample_brand_payload(slug="meridian-ops", website_enabled=True)
    payload["website"]["contact_email"] = "dispatch@meridian-ops.example"
    payload["schemas"] = {"site_cta": "Request Field Survey"}
    h_save = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_branding.handle_post_branding(h_save, "/api/tenants/meridian-ops/brand", payload)
    assert h_save.status_code == 200

    # 1. Build uses persisted website.contact_email and schemas.site_cta
    h_b1 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(h_b1, "/api/tenants/meridian-ops/site/build", {})
    assert h_b1.status_code == 200
    cfg1 = tomllib.loads(captured_stage["config.toml"])
    assert cfg1["extra"]["contact_email"] == "dispatch@meridian-ops.example"
    assert cfg1["extra"]["site_cta"] == "Request Field Survey"

    # 2. Build honors web_override and schemas overrides
    captured_stage.clear()
    h_b2 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(
        h_b2,
        "/api/tenants/meridian-ops/site/build",
        {
            "website": {"contact_email": "noc@meridian-ops.example"},
            "schemas": {"site_cta": "Schedule Cutover"},
        },
    )
    assert h_b2.status_code == 200
    cfg2 = tomllib.loads(captured_stage["config.toml"])
    assert cfg2["extra"]["contact_email"] == "noc@meridian-ops.example"
    assert cfg2["extra"]["site_cta"] == "Schedule Cutover"

    # 3. Build honors top-level contact_email and site_cta overrides
    captured_stage.clear()
    h_b3 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(
        h_b3,
        "/api/tenants/meridian-ops/site/build",
        {"contact_email": "ops@meridian-ops.example", "site_cta": "Dispatch Now"},
    )
    assert h_b3.status_code == 200
    cfg3 = tomllib.loads(captured_stage["config.toml"])
    assert cfg3["extra"]["contact_email"] == "ops@meridian-ops.example"
    assert cfg3["extra"]["site_cta"] == "Dispatch Now"

    # 4. Parent brands or <script> in schemas.site_cta fail closed with 422
    for bad_cta in ("Contact SpatialOps Support", "<script>alert(1)</script>"):
        h_bad = _DummyHandler("/api/tenants/meridian-ops/site/build")
        routes_branding.handle_post_branding(
            h_bad,
            "/api/tenants/meridian-ops/site/build",
            {"schemas": {"site_cta": bad_cta}},
        )
        assert h_bad.status_code == 422


def test_site_stale_transitions_across_brand_and_asset_edits_and_rebuilds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from backend import brand_publisher

    _init_temp_env(monkeypatch, tmp_path)
    _mock_zola_0236(monkeypatch)

    payload = _sample_brand_payload(slug="meridian-ops", website_enabled=True)
    h_save = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_branding.handle_post_branding(h_save, "/api/tenants/meridian-ops/brand", payload)
    assert h_save.status_code == 200
    assert h_save.json_body["publish"]["site_stale"] is False

    # Initial site build -> fresh (site_stale == False)
    h_build1 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(h_build1, "/api/tenants/meridian-ops/site/build", {})
    assert h_build1.status_code == 200
    assert h_build1.json_body["published"]["site_stale"] is False
    assert brand_publisher.get_tenant_publish_status("meridian-ops")["site_stale"] is False

    # Updating brand palette without rebuilding marks site stale
    payload_v2 = _sample_brand_payload(slug="meridian-ops", website_enabled=True)
    payload_v2["theme"]["primary"] = "#10B981"
    h_save2 = _DummyHandler("/api/tenants/meridian-ops/brand")
    routes_branding.handle_post_branding(h_save2, "/api/tenants/meridian-ops/brand", payload_v2)
    assert h_save2.status_code == 200
    assert h_save2.json_body["publish"]["site_stale"] is True
    assert brand_publisher.get_tenant_publish_status("meridian-ops")["site_stale"] is True

    # Rebuilding site clears site_stale
    h_build2 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(h_build2, "/api/tenants/meridian-ops/site/build", {})
    assert h_build2.status_code == 200
    assert h_build2.json_body["published"]["site_stale"] is False
    assert brand_publisher.get_tenant_publish_status("meridian-ops")["site_stale"] is False

    # Uploading a new logo marks site stale until rebuilt
    logo_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#10B981"/></svg>'
    h_logo = _DummyHandler("/api/tenants/meridian-ops/assets")
    routes_branding.handle_post_branding(
        h_logo,
        "/api/tenants/meridian-ops/assets",
        {"slot": "logo", "filename": "meridian.svg", "svg_text": logo_svg},
    )
    assert h_logo.status_code == 200
    assert h_logo.json_body["publish"]["site_stale"] is True
    assert brand_publisher.get_tenant_publish_status("meridian-ops")["site_stale"] is True

    h_build3 = _DummyHandler("/api/tenants/meridian-ops/site/build")
    routes_branding.handle_post_branding(h_build3, "/api/tenants/meridian-ops/site/build", {})
    assert h_build3.status_code == 200
    assert h_build3.json_body["published"]["site_stale"] is False
    assert brand_publisher.get_tenant_publish_status("meridian-ops")["site_stale"] is False

