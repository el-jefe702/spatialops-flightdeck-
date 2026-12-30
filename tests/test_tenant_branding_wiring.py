"""Targeted unit tests for wiring tenant branding into Typst, Nginx publishing, SVG sanitization, and CSP headers."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
import subprocess
import sys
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
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import typst_runner  # noqa: E402

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

_CLEAN_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
    '<rect width="64" height="64" rx="12" fill="#0F172A"/>'
    '<circle cx="32" cy="32" r="18" fill="#10B981"/>'
    "</svg>"
)


class _FakeHTTPHandler(backend_app.FlightDeckAPIHandler):
    """In-memory FlightDeckAPIHandler harness exercising full routing and headers."""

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
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tenants_dir))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    doc_helpers.reset_storage_cache()
    db.reset_init_state()
    db.init_db()
    return data_dir, assets_dir, tenants_dir


def _tenant_brand_payload(
    display_name: str = "Northwind Field IT",
    primary: str = "#10B981",
    logo_path: str = "",
) -> dict[str, Any]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "MANAGED INFRASTRUCTURE · 24/7 DISPATCH",
        "issuer_line": f"{display_name} · Technical Operations",
        "logo_path": logo_path,
        "primary": primary,
        "background": "#0F172A",
        "accent": "#2DD4BF",
        "panel": "#1E293B",
        "masthead_text": "#F8FAFC",
        "rule": primary,
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Space Grotesk",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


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


def _parse_typst_inputs(cmd: list[str]) -> dict[str, str]:
    inputs: dict[str, str] = {}
    idx = 0
    while idx < len(cmd):
        if cmd[idx] == "--input" and idx + 1 < len(cmd):
            key, _, val = cmd[idx + 1].partition("=")
            inputs[key] = val
            idx += 2
        else:
            idx += 1
    return inputs


def _install_fake_typst(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Intercept subprocess.run in typst_runner so Typst CLI argv & staged files can be asserted without binary."""
    captured: list[dict[str, Any]] = []

    def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, f"typst {typst_runner.REQUIRED_TYPST_VERSION}\n", "")
        if len(cmd) >= 2 and cmd[1] == "compile":
            root_idx = cmd.index("--root")
            staged_root = Path(cmd[root_idx + 1])
            pdf_out = Path(cmd[-1])
            inputs = _parse_typst_inputs(cmd)
            logo_rel = inputs.get("brand_logo", "")
            logo_staged_exists = bool(logo_rel) and (staged_root / logo_rel.lstrip("/")).is_file()
            captured.append(
                {
                    "cmd": list(cmd),
                    "root": str(staged_root),
                    "inputs": inputs,
                    "logo_staged_exists": logo_staged_exists,
                }
            )
            pdf_out.parent.mkdir(parents=True, exist_ok=True)
            pdf_out.write_bytes(b"%PDF-1.7\n%mock-compiled\n")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(typst_runner.subprocess, "run", _fake_run)
    return captured


def test_all_four_typst_compile_paths_thread_tenant_branding_and_stage_uploaded_logos(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """All 4 compile paths (dynamic, lifecycle, print_pack, letterhead) resolve tenant palette, fonts, and staged logo."""
    data_dir, assets_dir, _ = _setup_env(monkeypatch, tmp_path)
    captured = _install_fake_typst(monkeypatch)

    slug = "northwind-ops"
    logo_file = assets_dir / slug / "logo.png"
    logo_file.parent.mkdir(parents=True, exist_ok=True)
    logo_file.write_bytes(_MINIMAL_PNG)
    db.upsert_tenant_brand(slug, _tenant_brand_payload("Northwind Field IT", "#10B981", f"{slug}/logo.png"))

    # 1. branding.compile_dynamic_template
    dyn_pdf = tmp_path / "out" / "dyn.pdf"
    res_dyn = branding.compile_dynamic_template(
        "whitelabel_brand_kit",
        str(dyn_pdf),
        "FieldIT-WhiteLabel",
        white_label=True,
        tenant_id=slug,
        tenant_slug=slug,
        creation_timestamp=1797379200,
    )
    assert res_dyn["status"] == "PASS"
    assert res_dyn["white_label"] is True

    # 2. doc_helpers.compile_lifecycle_template
    lc_pdf = tmp_path / "out" / "lc.pdf"
    res_lc = doc_helpers.compile_lifecycle_template(
        "discovery_brief",
        str(lc_pdf),
        entity="FieldIT-WhiteLabel",
        white_label=True,
        tenant_id=slug,
        tenant_slug=slug,
        creation_timestamp_override=1797379200,
    )
    assert res_lc["status"] == "PASS"
    assert res_lc["white_label"] is True

    # 3. print_pack.compile_print_pack + compile_print_pack_batch (with explicit null item tenant_id)
    pp_pdf = tmp_path / "out" / "pp.pdf"
    res_pp = print_pack.compile_print_pack(
        "brochure",
        {"title": "Northwind Managed Ops"},
        str(pp_pdf),
        entity="FieldIT-WhiteLabel",
        white_label=True,
        tenant_id=slug,
        tenant_slug=slug,
        creation_timestamp=1797379200,
    )
    assert res_pp["status"] == "PASS"

    batch_res = print_pack.compile_print_pack_batch(
        [{"template": "datasheet", "tenant_id": None, "tenant_slug": None, "payload": {"title": "Edge Kit"}}],
        str(tmp_path / "out" / "batch"),
        entity="FieldIT-WhiteLabel",
        white_label=True,
        tenant_id=slug,
        tenant_slug=slug,
        creation_timestamp=1797379200,
    )
    assert batch_res["status"] == "PASS"

    # 4. POST /api/templates/letterhead/compile (authenticated non-admin tenant principal)
    db.upsert_subscription(slug, "fieldit_pro", status="active", provisioned=True)
    api_key = db.create_tenant_api_key(
        slug,
        role="tenant_operator",
        label="nw-op",
        allowed_avenues=("it_whitelabel",),
    )["api_key"]
    h_lh = _send(
        "POST",
        "/api/templates/letterhead/compile",
        headers={"Authorization": f"Bearer {api_key}"},
        payload={
            "recipient": {"name": "Client Operations"},
            "subject": "Quarterly Review",
            "body_paragraphs": ["All edge nodes nominal."],
        },
    )
    assert h_lh.status_code == 200, h_lh.wfile.getvalue()
    assert h_lh.json_body["white_label"] is True

    assert len(captured) == 5
    for idx, call in enumerate(captured):
        inputs = call["inputs"]
        assert inputs["brand_entity"] == "it_whitelabel", f"call {idx}"
        assert inputs["brand_name"] == "Northwind Field IT", f"call {idx}"
        assert inputs["brand_primary"] == "#10B981", f"call {idx}"
        assert inputs["brand_font_heading"] == "Space Grotesk", f"call {idx}"
        assert inputs["brand_logo"] == "/templates/assets/brand/logo.png", f"call {idx}"
        assert call["logo_staged_exists"] is True, f"call {idx} must stage external logo inside --root"
        assert Path(call["root"]) != REPO_ROOT, f"call {idx} must use temp staging --root for external logo"


def test_white_label_blocks_parent_logo_but_allows_tenant_logo_under_repo_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """White-label compiles block parent-brand logos even when supplied, while allowing tenant logos under repo paths."""
    _setup_env(monkeypatch, tmp_path)

    # 1. Parent-brand entity with white_label=True and no tenant logo emits zero parent marks and empty brand_logo
    typ_file = tmp_path / "sample.typ"
    typ_file.write_text('#import "/templates/brand_theme.typ": *\n= White Label\n', encoding="utf-8")
    pdf_out = tmp_path / "wl.pdf"
    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_out),
        "SpatialOps",
        white_label=True,
        creation_timestamp=1797379200,
    ) as cmd:
        inputs = _parse_typst_inputs(cmd)
        assert inputs["brand_entity"] == "it_whitelabel"
        assert inputs["brand_logo"] == ""
        joined = " ".join(f"{k}={v}" for k, v in inputs.items()).lower()
        assert "spatialops" not in joined
        assert "slcreations" not in joined
        assert "defiant" not in joined

    # 2. Explicit parent-brand logo_path in brand_config is still stripped in white-label mode
    parent_logo = tmp_path / "spatialops-compass-emblem.png"
    parent_logo.write_bytes(_MINIMAL_PNG)
    poisoned_cfg = branding.load_static_brand_defaults("it_whitelabel")
    poisoned_cfg["logo_path"] = str(parent_logo)
    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_out),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1797379200,
        brand_config=poisoned_cfg,
    ) as cmd:
        inputs = _parse_typst_inputs(cmd)
        assert inputs["brand_logo"] == ""

    # 3. Legitimate tenant logo under a parent directory containing "spatialops" (e.g. repo data dir) is NOT dropped
    repo_like_dir = tmp_path / "spatialops-flightdeck-" / "data"
    slug = "cedar-ops"
    logo_dir = repo_like_dir / "tenants" / slug / "logos"
    logo_dir.mkdir(parents=True, exist_ok=True)
    logo_file = logo_dir / "logo.png"
    logo_file.write_bytes(_MINIMAL_PNG)
    monkeypatch.setattr(db, "DATA_DIR", str(repo_like_dir))
    monkeypatch.setattr(db, "DB_PATH", str(repo_like_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    db.upsert_tenant_brand(slug, _tenant_brand_payload("Cedar Ops", "#0EA5E9", f"{slug}/logo.png"))

    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_out),
        "FieldIT-WhiteLabel",
        white_label=True,
        creation_timestamp=1797379200,
        tenant_id=slug,
        tenant_slug=slug,
    ) as cmd:
        inputs = _parse_typst_inputs(cmd)
        assert inputs["brand_logo"] == "/templates/assets/brand/logo.png"
        staged_root = Path(cmd[cmd.index("--root") + 1])
        assert (staged_root / "templates" / "assets" / "brand" / "logo.png").is_file()


def test_brand_saves_and_logo_uploads_publish_nginx_bundles_across_all_four_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PUT /api/tenant/brand, POST/PUT /api/tenant/brand/logo, POST /api/tenants/<slug>/brand & /assets all publish."""
    _, _, tenants_dir = _setup_env(monkeypatch, tmp_path)

    # 1. PUT /api/tenant/brand publishes brand.css
    h_put = _send(
        "PUT",
        "/api/tenant/brand?tenant_id=alpha-net",
        payload=_tenant_brand_payload("Alpha Net Systems", "#22C55E"),
    )
    assert h_put.status_code == 200
    assert h_put.json_body["publish_status"] == "published"
    assert h_put.json_body["publish"]["published"] is True
    css_alpha = (tenants_dir / "alpha-net" / "brand.css").read_text(encoding="utf-8")
    assert "--fd-brand-primary: #22C55E;" in css_alpha

    # 2. POST and PUT /api/tenant/brand/logo publish updated logo into /brand/
    h_logo_post = _send(
        "POST",
        "/api/tenant/brand/logo?tenant_id=alpha-net",
        payload={
            "filename": "alpha.png",
            "content_type": "image/png",
            "base64_data": base64.b64encode(_MINIMAL_PNG).decode("ascii"),
        },
    )
    assert h_logo_post.status_code == 200
    assert h_logo_post.json_body["publish_status"] == "published"
    assert (tenants_dir / "alpha-net" / "brand" / "logo.png").is_file()

    h_logo_put = _send(
        "PUT",
        "/api/tenant/brand/logo?tenant_id=alpha-net",
        payload={
            "filename": "alpha.svg",
            "content_type": "image/svg+xml",
            "content": _CLEAN_SVG,
        },
    )
    assert h_logo_put.status_code == 200
    assert h_logo_put.json_body["publish_status"] == "published"
    assert (tenants_dir / "alpha-net" / "brand" / "logo.svg").is_file()

    # 3. POST /api/tenants/<slug>/brand publishes brand.css
    h_studio = _send(
        "POST",
        "/api/tenants/beta-field/brand",
        payload=_studio_payload("beta-field", "Beta Field Works", primary="#F97316"),
    )
    assert h_studio.status_code == 200
    assert h_studio.json_body["publish_status"] == "published"
    css_beta = (tenants_dir / "beta-field" / "brand.css").read_text(encoding="utf-8")
    assert "--fd-brand-primary: #F97316;" in css_beta

    # 4. POST /api/tenants/<slug>/assets publishes updated logo asset
    h_asset = _send(
        "POST",
        "/api/tenants/beta-field/assets",
        payload={
            "slot": "logo",
            "filename": "beta.svg",
            "content_type": "image/svg+xml",
            "svg_text": _CLEAN_SVG,
        },
    )
    assert h_asset.status_code == 200
    assert h_asset.json_body["publish_status"] == "published"
    assert (tenants_dir / "beta-field" / "brand" / "logo.svg").is_file()


def test_publish_failure_resilience_preserves_saved_db_row_and_logs_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """When publish_tenant_brand raises OSError (e.g. read-only Nginx dir), DB rows remain intact and routes return 200."""
    _setup_env(monkeypatch, tmp_path)

    def _ro_publish(slug: str, **kwargs: Any) -> dict[str, Any]:
        raise PermissionError(f"Read-only file system: /usr/share/nginx/tenants/{slug}")

    monkeypatch.setattr(brand_publisher, "publish_tenant_brand", _ro_publish)

    with caplog.at_level(logging.WARNING):
        h_put = _send(
            "PUT",
            "/api/tenant/brand?tenant_id=ro-tenant",
            payload=_tenant_brand_payload("ReadOnly Dev Ops", "#38BDF8"),
        )
        assert h_put.status_code == 200
        assert h_put.json_body["ok"] is True
        assert h_put.json_body["publish_status"] == "publish_failed"
        assert h_put.json_body["publish"]["published"] is False
        assert "Read-only file system" in h_put.json_body["publish"]["error"]
        assert db.get_tenant_brand("ro-tenant")["display_name"] == "ReadOnly Dev Ops"

        h_logo = _send(
            "POST",
            "/api/tenant/brand/logo?tenant_id=ro-tenant",
            payload={
                "filename": "ro.svg",
                "content_type": "image/svg+xml",
                "content": _CLEAN_SVG,
            },
        )
        assert h_logo.status_code == 200
        assert h_logo.json_body["publish_status"] == "publish_failed"
        assert db.get_tenant_brand("ro-tenant")["logo_path"] == "ro-tenant/logo.svg"

        h_wl = _send(
            "POST",
            "/api/tenants/ro-studio/brand",
            payload=_studio_payload("ro-studio", "RO Studio Ops", primary="#A855F7"),
        )
        assert h_wl.status_code == 200
        assert h_wl.json_body["publish_status"] == "publish_failed"
        assert "Read-only file system" in h_wl.json_body["publish"]["error"]
        assert db.get_tenant_brand("ro-studio")["display_name"] == "RO Studio Ops"

        h_wl_asset = _send(
            "POST",
            "/api/tenants/ro-studio/assets",
            payload={
                "slot": "logo",
                "filename": "ro.svg",
                "content_type": "image/svg+xml",
                "svg_text": _CLEAN_SVG,
            },
        )
        assert h_wl_asset.status_code == 200
        assert h_wl_asset.json_body["publish_status"] == "publish_failed"
        assert db.get_tenant_brand("ro-studio")["logo_path"] == "ro-studio/logo.svg"

    assert any("Failed to publish tenant brand bundle" in rec.message for rec in caplog.records)


def test_svg_logo_upload_sanitizes_active_vectors_and_serves_sandbox_csp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SVG uploads strip <animate>, <set>, <use>, <feImage>, <style>, <script>, and external href via sanitize_svg."""
    _, assets_dir, _ = _setup_env(monkeypatch, tmp_path)

    crafted_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'viewBox="0 0 64 64" onload="alert(1)">'
        '<rect width="64" height="64" fill="#10B981" onclick="evil()"/>'
        '<script>alert("xss")</script>'
        '<animate attributeName="x" from="0" to="10" dur="1s"/>'
        '<set attributeName="fill" to="red"/>'
        '<use href="https://evil.example/payload.svg#x" xlink:href="https://evil.example/p.svg#y"/>'
        '<feImage href="https://evil.example/leak.png"/>'
        "<style>@import url(https://evil.example/s.css);</style>"
        "</svg>"
    )

    h_up = _send(
        "POST",
        "/api/tenant/brand/logo?tenant_id=sec-tenant",
        payload={
            "filename": "crafted.svg",
            "content_type": "image/svg+xml",
            "content": crafted_svg,
        },
    )
    assert h_up.status_code == 200, h_up.wfile.getvalue()

    stored_path = assets_dir / "sec-tenant" / "logo.svg"
    assert stored_path.is_file()
    stored_text = stored_path.read_text(encoding="utf-8")
    lower_stored = stored_text.lower()
    assert "<rect" in lower_stored
    for forbidden in ("<script", "<animate", "<set", "<use", "<feimage", "<style", "onload", "onclick", "evil.example", "href"):
        assert forbidden not in lower_stored, f"Sanitized SVG must not contain {forbidden!r}: {stored_text}"

    # Verify GET /api/tenant/brand/logo serves sanitized bytes with sandbox CSP and nosniff
    h_get = _send("GET", "/api/tenant/brand/logo?tenant_id=sec-tenant")
    assert h_get.status_code == 200
    assert h_get.resp_headers["Content-Type"] == "image/svg+xml"
    assert h_get.resp_headers["X-Content-Type-Options"] == "nosniff"
    assert h_get.resp_headers["Content-Security-Policy"] == "sandbox; default-src 'none'"
    assert hashlib.sha256(h_get.wfile.getvalue()).hexdigest() == hashlib.sha256(stored_path.read_bytes()).hexdigest()


def test_nginx_tenant_svg_locations_enforce_sandbox_csp_and_nosniff() -> None:
    """nginx.conf enforces sandbox CSP and nosniff on tenant /favicon.svg and /brand/ static locations."""
    nginx_conf = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    expanded = nginx_conf.replace("include /etc/nginx/snippets/security-headers.conf;", sec_snippet)

    for pattern, label in (
        (r"location\s+=\s+/favicon\.svg\s*\{([^}]*)\}", "location = /favicon.svg"),
        (r"location\s+\^~\s+/brand/\s*\{([^}]*)\}", "location ^~ /brand/"),
    ):
        match = re.search(pattern, expanded, flags=re.DOTALL)
        assert match is not None, f"{label} not found in nginx.conf"
        block = match.group(1)
        assert 'add_header Content-Security-Policy "sandbox; default-src \'none\'" always;' in block, label
        assert 'add_header X-Content-Type-Options "nosniff" always;' in block, label


def test_settings_logo_upload_rejects_parent_brand_and_non_renderable_svgs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """POST /api/tenant/brand/logo preserves 422 parent_brand_forbidden_in_logo and 400 unsafe_svg_content contracts."""
    _, assets_dir, _ = _setup_env(monkeypatch, tmp_path)

    for parent_svg in (
        '<svg xmlns="http://www.w3.org/2000/svg"><text>SpatialOps, LLC</text></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><text>&#83;patialOps</text></svg>',
    ):
        h_parent = _send(
            "POST",
            "/api/tenant/brand/logo?tenant_id=svg-guard-tenant",
            payload={
                "filename": "logo.svg",
                "content_type": "image/svg+xml",
                "content": parent_svg,
            },
        )
        assert h_parent.status_code == 422
        assert h_parent.json_body["error"] == "parent_brand_forbidden_in_logo"

    for empty_svg in (
        '<svg xmlns="http://www.w3.org/2000/svg"/>',
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- comment only --></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    ):
        h_empty = _send(
            "POST",
            "/api/tenant/brand/logo?tenant_id=svg-guard-tenant",
            payload={
                "filename": "logo.svg",
                "content_type": "image/svg+xml",
                "content": empty_svg,
            },
        )
        assert h_empty.status_code == 400
        assert h_empty.json_body["error"] == "unsafe_svg_content"

    assert not (assets_dir / "svg-guard-tenant" / "logo.svg").exists()

    h_valid = _send(
        "POST",
        "/api/tenant/brand/logo?tenant_id=svg-guard-tenant",
        payload={
            "filename": "logo.svg",
            "content_type": "image/svg+xml",
            "content": _CLEAN_SVG,
        },
    )
    assert h_valid.status_code == 200
    assert (assets_dir / "svg-guard-tenant" / "logo.svg").is_file()


def test_prepare_typst_compile_drops_parent_brand_svg_logos_in_white_label_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """prepare_typst_compile inspects .svg logos when effective_wl is true, drops parent-brand SVGs, and handles non-UTF-8 safely."""
    _setup_env(monkeypatch, tmp_path)
    typ_file = tmp_path / "sample.typ"
    typ_file.write_text('#import "/templates/brand_theme.typ": *\n= White Label\n', encoding="utf-8")
    pdf_out = tmp_path / "wl.pdf"

    # 1. Parent-brand text inside a neutrally named .svg is dropped with a warning in white-label mode
    leaked_svg = tmp_path / "logo.svg"
    leaked_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><text>SpatialOps, LLC</text></svg>',
        encoding="utf-8",
    )
    cfg_leaked = branding.load_static_brand_defaults("it_whitelabel")
    cfg_leaked["logo_path"] = str(leaked_svg)
    with caplog.at_level(logging.WARNING):
        with branding.prepare_typst_compile(
            str(typ_file),
            str(pdf_out),
            "it_whitelabel",
            white_label=True,
            creation_timestamp=1797379200,
            brand_config=cfg_leaked,
        ) as cmd:
            inputs = _parse_typst_inputs(cmd)
            assert inputs["brand_logo"] == ""
            staged_root = Path(cmd[cmd.index("--root") + 1])
            assert not (staged_root / "templates" / "assets" / "brand" / "logo.svg").exists()
    assert any("parent-brand text detected" in rec.message for rec in caplog.records)

    # 2. Non-UTF-8 bytes in a .svg with parent-brand text are decoded safely and dropped without crashing
    caplog.clear()
    bad_utf8_parent_svg = tmp_path / "corrupt-parent.svg"
    bad_utf8_parent_svg.write_bytes(
        b"\xff\xfe<svg xmlns=\"http://www.w3.org/2000/svg\"><text>SpatialOps</text></svg>"
    )
    cfg_bad_utf8 = branding.load_static_brand_defaults("it_whitelabel")
    cfg_bad_utf8["logo_path"] = str(bad_utf8_parent_svg)
    with caplog.at_level(logging.WARNING):
        with branding.prepare_typst_compile(
            str(typ_file),
            str(pdf_out),
            "it_whitelabel",
            white_label=True,
            creation_timestamp=1797379200,
            brand_config=cfg_bad_utf8,
        ) as cmd:
            inputs = _parse_typst_inputs(cmd)
            assert inputs["brand_logo"] == ""
    assert any("parent-brand text detected" in rec.message for rec in caplog.records)

    # 3. Non-UTF-8 bytes without parent-brand text do not crash prepare_typst_compile
    bad_utf8_clean_svg = tmp_path / "corrupt-clean.svg"
    bad_utf8_clean_svg.write_bytes(
        b"\xff\xfe<svg xmlns=\"http://www.w3.org/2000/svg\"><rect width=\"10\" height=\"10\"/></svg>"
    )
    cfg_bad_utf8_clean = branding.load_static_brand_defaults("it_whitelabel")
    cfg_bad_utf8_clean["logo_path"] = str(bad_utf8_clean_svg)
    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_out),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1797379200,
        brand_config=cfg_bad_utf8_clean,
    ) as cmd:
        inputs = _parse_typst_inputs(cmd)
        assert inputs["brand_logo"] == "/templates/assets/brand/corrupt-clean.svg"

    # 4. Valid clean tenant .svg logo is staged normally in white-label mode
    clean_svg = tmp_path / "tenant-clean.svg"
    clean_svg.write_text(_CLEAN_SVG, encoding="utf-8")
    cfg_clean = branding.load_static_brand_defaults("it_whitelabel")
    cfg_clean["logo_path"] = str(clean_svg)
    with branding.prepare_typst_compile(
        str(typ_file),
        str(pdf_out),
        "it_whitelabel",
        white_label=True,
        creation_timestamp=1797379200,
        brand_config=cfg_clean,
    ) as cmd:
        inputs = _parse_typst_inputs(cmd)
        assert inputs["brand_logo"] == "/templates/assets/brand/tenant-clean.svg"
        staged_root = Path(cmd[cmd.index("--root") + 1])
        assert (staged_root / "templates" / "assets" / "brand" / "tenant-clean.svg").is_file()
