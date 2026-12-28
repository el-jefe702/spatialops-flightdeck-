"""Unit & integration tests for database-backed tenant branding API and parent-mark scrub."""
from __future__ import annotations

import base64
import io
import json
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app as backend_app  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402
import routes_stage02  # noqa: E402

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

_SAFE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
    '<rect width="64" height="64" rx="12" fill="#0F172A"/>'
    '<circle cx="32" cy="32" r="18" fill="#10B981"/>'
    "</svg>"
)

_PARENT_MARKS_RE = re.compile(
    r"SpatialOps|SLCreations|Defiant[\s_-]+Fungi",
    re.IGNORECASE,
)


def _valid_tenant_payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "entity": "it_whitelabel",
        "display_name": "Acme Field IT",
        "tagline": "MANAGED INFRASTRUCTURE · 24/7 DISPATCH",
        "issuer_line": "Acme Field IT · Technical Operations",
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
    base.update(overrides)
    return base


class _FakeHTTPHandler(backend_app.FlightDeckAPIHandler):
    """In-memory FlightDeckAPIHandler harness capturing status, headers, and body."""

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

    def json_body(self) -> Any:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


def _setup_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    assets_dir = tmp_path / "tenant_assets"
    data_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(assets_dir))
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    db.reset_init_state()
    db.init_db()
    return data_dir, assets_dir


def test_tenant_brand_get_put_roundtrip_and_schema_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)

    # 1. Unconfigured GET returns neutral defaults with configured=False
    h_get0 = _FakeHTTPHandler("/api/tenant/brand?tenant_id=acme")
    h_get0.do_GET()
    assert h_get0.status_code == 200
    b0 = h_get0.json_body()
    assert b0["configured"] is False
    assert b0["entity"] == "it_whitelabel"
    assert not _PARENT_MARKS_RE.search(json.dumps(b0))

    # 2. PUT persists schema-valid brand profile in SQLite WAL tenant_brands
    payload = _valid_tenant_payload()
    raw = json.dumps(payload).encode("utf-8")
    h_put = _FakeHTTPHandler(
        "/api/tenant/brand?tenant_id=acme",
        {"Content-Type": "application/json", "Content-Length": str(len(raw))},
        raw,
    )
    h_put.do_PUT()
    assert h_put.status_code == 200
    saved = h_put.json_body()
    assert saved["configured"] is True
    assert saved["tenant_id"] == "acme"
    assert saved["display_name"] == "Acme Field IT"
    assert saved["primary"] == "#10B981"

    # 3. Subsequent GET & branding.load_brand read from tenant_brands
    h_get1 = _FakeHTTPHandler("/api/tenant/brand?tenant_id=acme")
    h_get1.do_GET()
    assert h_get1.status_code == 200
    assert h_get1.json_body()["display_name"] == "Acme Field IT"

    loaded = branding.load_brand("FieldIT-WhiteLabel", tenant_id="acme")
    assert loaded["display_name"] == "Acme Field IT"
    assert loaded["primary"] == "#10B981"

    # 4. Reject additionalProperties, bad hex colors, and parent-brand names
    for bad_payload, expected_err in [
        (_valid_tenant_payload(extra_key="nope"), "invalid_brand_config"),
        (_valid_tenant_payload(primary="not-hex"), "invalid_brand_config"),
        (_valid_tenant_payload(entity="spatialops"), "invalid_tenant_entity"),
        (_valid_tenant_payload(display_name="SpatialOps Partner"), "parent_brand_forbidden"),
        (_valid_tenant_payload(tagline="Powered by SLCreations"), "parent_brand_forbidden"),
        (_valid_tenant_payload(issuer_line="Defiant Fungi Dispatch"), "parent_brand_forbidden"),
    ]:
        bad_raw = json.dumps(bad_payload).encode("utf-8")
        h_bad = _FakeHTTPHandler(
            "/api/tenant/brand?tenant_id=acme",
            {"Content-Type": "application/json", "Content-Length": str(len(bad_raw))},
            bad_raw,
        )
        h_bad.do_PUT()
        assert h_bad.status_code == 422, f"Expected 422 for {expected_err}, got {h_bad.status_code}"
        assert h_bad.json_body()["error"] == expected_err


def test_tenant_logo_upload_serve_security_and_typst_staging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir, assets_dir = _setup_isolated_env(monkeypatch, tmp_path)

    # Reject SVG script injection, event handlers, DTD/XXE, wrong MIME, fake PNG, path traversal, oversized
    bad_cases: list[tuple[dict[str, Any], int]] = [
        ({"filename": "evil.svg", "content_type": "image/svg+xml", "content": '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'}, 400),
        ({"filename": "evil.svg", "content_type": "image/svg+xml", "content": '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'}, 400),
        ({"filename": "evil.svg", "content_type": "image/svg+xml", "content": '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>'}, 400),
        ({"filename": "bad.exe", "content_type": "application/octet-stream", "base64_data": base64.b64encode(b"MZ").decode()}, 415),
        ({"filename": "fake.png", "content_type": "image/png", "base64_data": base64.b64encode(b"not-a-png").decode()}, 400),
        ({"filename": "../../escape.png", "content_type": "image/png", "base64_data": base64.b64encode(_MINIMAL_PNG).decode()}, 400),
        ({"filename": "parent.svg", "content_type": "image/svg+xml", "content": '<svg xmlns="http://www.w3.org/2000/svg"><text>SpatialOps</text></svg>'}, 422),
    ]
    for bad_body, expected_status in bad_cases:
        raw = json.dumps(bad_body).encode("utf-8")
        h = _FakeHTTPHandler(
            "/api/tenant/brand/logo?tenant_id=acme",
            {"Content-Type": "application/json", "Content-Length": str(len(raw))},
            raw,
        )
        h.do_POST()
        assert h.status_code == expected_status, f"Expected {expected_status} for {bad_body}, got {h.status_code}: {h.wfile.getvalue()}"

    # Upload valid PNG logo -> stored outside _PROJECT_ROOT in tenant-isolated dir
    png_body = json.dumps({
        "filename": "acme.png",
        "content_type": "image/png",
        "base64_data": base64.b64encode(_MINIMAL_PNG).decode("ascii"),
    }).encode("utf-8")
    h_png = _FakeHTTPHandler(
        "/api/tenant/brand/logo?tenant_id=acme",
        {"Content-Type": "application/json", "Content-Length": str(len(png_body))},
        png_body,
    )
    h_png.do_POST()
    assert h_png.status_code == 200
    png_resp = h_png.json_body()
    assert png_resp["ok"] is True
    assert png_resp["logo_path"] == "acme/logo.png"
    assert (assets_dir / "acme" / "logo.png").is_file()
    assert not branding._is_within_dir(str(assets_dir / "acme" / "logo.png"), str(REPO_ROOT))

    # Serve uploaded PNG via GET /api/tenant/brand/logo
    h_serve = _FakeHTTPHandler("/api/tenant/brand/logo?tenant_id=acme")
    h_serve.do_GET()
    assert h_serve.status_code == 200
    assert h_serve.resp_headers["Content-Type"] == "image/png"
    assert h_serve.wfile.getvalue() == _MINIMAL_PNG

    # Verify prepare_typst_compile stages external tenant logo safely inside scoped Typst --root
    typ_inside = REPO_ROOT / "data" / "test_tenant_logo.typ"
    typ_inside.parent.mkdir(parents=True, exist_ok=True)
    typ_inside.write_text('#import "/templates/brand_theme.typ": *\n= Tenant Doc\n', encoding="utf-8")
    pdf_out = data_dir / "test_tenant_logo.pdf"
    try:
        with branding.prepare_typst_compile(
            str(typ_inside),
            str(pdf_out),
            "FieldIT-WhiteLabel",
            white_label=True,
            creation_timestamp=1797379200,
            tenant_id="acme",
        ) as cmd:
            assert cmd[:3] == ["typst", "compile", "--root"]
            stage_root = Path(cmd[3])
            assert (stage_root / "templates" / "assets" / "brand" / "logo.png").is_file()
            assert "brand_logo=/templates/assets/brand/logo.png" in cmd
    finally:
        if typ_inside.exists():
            typ_inside.unlink()

    # Upload valid SVG logo -> replaces PNG and serves with sandbox CSP
    svg_body = json.dumps({
        "filename": "acme.svg",
        "content_type": "image/svg+xml",
        "content": _SAFE_SVG,
    }).encode("utf-8")
    h_svg = _FakeHTTPHandler(
        "/api/tenant/brand/logo?tenant_id=acme",
        {"Content-Type": "application/json", "Content-Length": str(len(svg_body))},
        svg_body,
    )
    h_svg.do_POST()
    assert h_svg.status_code == 200
    assert (assets_dir / "acme" / "logo.svg").is_file()
    assert not (assets_dir / "acme" / "logo.png").exists()

    h_serve_svg = _FakeHTTPHandler("/api/tenant/brand/logo?tenant_id=acme")
    h_serve_svg.do_GET()
    assert h_serve_svg.status_code == 200
    assert h_serve_svg.resp_headers["Content-Type"] == "image/svg+xml"
    assert "sandbox" in h_serve_svg.resp_headers["Content-Security-Policy"]


def test_dynamic_tenant_manifest_and_static_webmanifest_have_zero_parent_marks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    payload = _valid_tenant_payload(display_name="Northstar Field Ops", background="#111827")
    raw = json.dumps(payload).encode("utf-8")
    h_put = _FakeHTTPHandler(
        "/api/tenant/brand?tenant_id=northstar",
        {"Content-Type": "application/json", "Content-Length": str(len(raw))},
        raw,
    )
    h_put.do_PUT()
    assert h_put.status_code == 200

    h_man = _FakeHTTPHandler("/api/tenant/manifest?tenant_id=northstar")
    h_man.do_GET()
    assert h_man.status_code == 200
    assert "application/manifest+json" in h_man.resp_headers["Content-Type"]
    manifest = h_man.json_body()
    assert manifest["name"] == "Northstar Field Ops — Operations Portal"
    assert "Flight Deck" not in json.dumps(manifest)
    assert manifest["background_color"] == "#111827"
    assert not _PARENT_MARKS_RE.search(json.dumps(manifest))

    static_manifest = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "site.webmanifest").read_text(encoding="utf-8")
    assert not _PARENT_MARKS_RE.search(static_manifest)


def test_brand_theme_standalone_defaults_neutralized() -> None:
    theme_src = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    assert not _PARENT_MARKS_RE.search(theme_src)
    assert "#00F2FF" not in theme_src
    assert "#D030F0" not in theme_src
    assert 'default: "White-Label Operations"' in theme_src
    assert 'default: "#38BDF8"' in theme_src
    assert 'default: "#64748B"' in theme_src


def test_stage02_files_host_folder_and_openscad_colors_scrubbed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    st = db.create_matter("acme-it", "MAT-20261226-099", entity="FieldIT-WhiteLabel", isolated=True)

    h_files = _FakeHTTPHandler(
        f"/api/stage02/files?matter_id={urllib.parse.quote(st['matter_id'])}",
        headers={"X-Tenant-Id": "acme-it"},
    )
    h_files.do_GET()
    assert h_files.status_code == 200
    body = h_files.json_body()
    assert body["host_folder"] == "data/tenants/acme-it/MAT-20261226-099"
    assert "C:\\" not in body["host_folder"]
    assert not _PARENT_MARKS_RE.search(json.dumps(body))

    # OpenSCAD helper derives RGB from active brand palette, never SpatialOps cyan/magenta
    wl_pal = routes_stage02._svg_brand_palette("FieldIT-WhiteLabel")
    scad = routes_stage02._build_jewelry_tree_scad(
        header_lines=["White-Label Assembly"],
        brand_palette=wl_pal,
    )
    assert "[0.0, 0.95, 1.0, 0.9]" not in scad
    assert "[0.82, 0.19, 0.94, 0.9]" not in scad
    assert routes_stage02._hex_to_scad_rgba(wl_pal["primary"]) in scad
    assert routes_stage02._hex_to_scad_rgba(wl_pal["accent"]) in scad


def test_index_html_and_flightdeck_shell_scrubbed_of_hardcoded_parent_marks() -> None:
    index_html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "index.html").read_text(encoding="utf-8")
    # Head and top brand lockup (before entity picker/switcher controls) must have zero SpatialOps marks or hardcoded compass colors
    cutoff_indices = [
        idx
        for marker in ('aria-label="Matter Launchpad"', 'aria-label="Entity switcher"')
        if (idx := index_html.find(marker)) > 0
    ]
    hero_slice = index_html[: min(cutoff_indices)] if cutoff_indices else "\n".join(index_html.splitlines()[:70])
    assert "SpatialOps" not in hero_slice
    assert "SPATIALOPS" not in hero_slice
    assert 'stroke="#00F2FF"' not in index_html
    assert 'stroke="#D030F0"' not in index_html
    assert 'fill="#00F2FF"' not in index_html
    assert 'fill="#D030F0"' not in index_html
    assert "/api/tenant/brand" in index_html

    shell_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-shell.js"
    ).read_text(encoding="utf-8")
    assert "spatialops-compass-icon.png" not in shell_js
    assert "emblem.alt = 'SpatialOps, LLC'" not in shell_js
    assert "/api/tenant/brand" in shell_js
    assert "isFieldItWhiteLabelState" in shell_js


def test_demo_seed_enforces_avenue_access_and_neutral_whitelabel_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)
    db.upsert_subscription("acme-it", "fieldit_pro", status="active", provisioned=True)
    db.upsert_subscription("acme-empty", "fieldit_pro", status="active", provisioned=True)

    fieldit_principal = db.AuthPrincipal(
        user_id="fieldit-op",
        tenant_id="acme-it",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT-WhiteLabel",),
        auth_method="tenant_api_key",
    )
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=fieldit_principal),
    )

    # 1. FieldIT tenant requesting SpatialOps demo seed is rejected with 403 FORBIDDEN_AVENUE
    forbidden_raw = json.dumps({"entity": "SpatialOps"}).encode("utf-8")
    h_forbidden = _FakeHTTPHandler(
        "/api/matters/demo/seed",
        {
            "Content-Type": "application/json",
            "Content-Length": str(len(forbidden_raw)),
            "X-Tenant-Id": "acme-it",
        },
        forbidden_raw,
    )
    h_forbidden.do_POST()
    assert h_forbidden.status_code == 403
    assert h_forbidden.json_body()["error"] == "FORBIDDEN_AVENUE"

    # 2. FieldIT tenant with empty body defaults to its allowed avenue and receives neutral copy
    empty_raw = b"{}"
    h_seed = _FakeHTTPHandler(
        "/api/matters/demo/seed",
        {
            "Content-Type": "application/json",
            "Content-Length": str(len(empty_raw)),
            "X-Tenant-Id": "acme-it",
        },
        empty_raw,
    )
    h_seed.do_POST()
    assert h_seed.status_code == 201
    seeded = h_seed.json_body()
    matter = seeded["matter"]
    assert matter["entity"] == "FieldIT-WhiteLabel"
    assert matter["is_demo"] is True
    assert not _PARENT_MARKS_RE.search(matter["nickname"])
    assert not _PARENT_MARKS_RE.search(matter["intake_summary"])
    assert "FlightDeck" not in matter["intake_summary"]
    assert "Flight Deck" not in matter["intake_summary"]

    # 3. Repeat call is idempotent and returns the same demo matter
    h_repeat = _FakeHTTPHandler(
        "/api/matters/demo/seed",
        {
            "Content-Type": "application/json",
            "Content-Length": str(len(empty_raw)),
            "X-Tenant-Id": "acme-it",
        },
        empty_raw,
    )
    h_repeat.do_POST()
    assert h_repeat.status_code == 201
    assert h_repeat.json_body()["matter_id"] == seeded["matter_id"]

    # 4. Principal with no allowed avenues receives 403 on empty body
    no_avenue_principal = db.AuthPrincipal(
        user_id="empty-av-op",
        tenant_id="acme-empty",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=(),
        auth_method="tenant_api_key",
    )
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=no_avenue_principal),
    )
    h_no_av = _FakeHTTPHandler(
        "/api/matters/demo/seed",
        {
            "Content-Type": "application/json",
            "Content-Length": str(len(empty_raw)),
            "X-Tenant-Id": "acme-empty",
        },
        empty_raw,
    )
    h_no_av.do_POST()
    assert h_no_av.status_code == 403
    assert h_no_av.json_body()["error"] == "FORBIDDEN_AVENUE"

    # 5. Admin principal retains SpatialOps default on empty body
    admin_principal = db.LOCAL_ADMIN_PRINCIPAL
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=admin_principal),
    )
    h_admin = _FakeHTTPHandler(
        "/api/matters/demo/seed",
        {
            "Content-Type": "application/json",
            "Content-Length": str(len(empty_raw)),
            "X-Tenant-Id": "spatialops-internal",
        },
        empty_raw,
    )
    h_admin.do_POST()
    assert h_admin.status_code == 201
    assert h_admin.json_body()["matter"]["entity"] == "SpatialOps"


def test_templates_brands_filtered_by_allowed_avenues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)

    fieldit_principal = db.AuthPrincipal(
        user_id="fieldit-viewer",
        tenant_id="acme-it",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("FieldIT-WhiteLabel",),
        auth_method="tenant_api_key",
    )
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=fieldit_principal),
    )
    h_wl = _FakeHTTPHandler("/api/templates", headers={"X-Tenant-Id": "acme-it"})
    h_wl.do_GET()
    assert h_wl.status_code == 200
    assert h_wl.json_body()["brands"] == ["it_whitelabel"]

    # Admin / wildcard principal keeps all four brands
    monkeypatch.setattr(
        backend_app,
        "check_request_auth",
        lambda _hdrs, _path="": db.AuthResult(True, 200, {}, principal=db.LOCAL_ADMIN_PRINCIPAL),
    )
    h_admin = _FakeHTTPHandler("/api/templates")
    h_admin.do_GET()
    assert h_admin.status_code == 200
    assert h_admin.json_body()["brands"] == [
        "spatialops",
        "slcreations",
        "defiant_fungi",
        "it_whitelabel",
    ]
