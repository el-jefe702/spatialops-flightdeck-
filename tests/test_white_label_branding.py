"""Comprehensive unit and API tests for white-label visual asset architecture & Branding Onboarding."""
from __future__ import annotations

import base64
import io
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import branding  # noqa: E402
import db  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402
from backend import routes_get  # noqa: E402

FORBIDDEN_PARENT_BRANDS = ("spatialops", "slcreations", "defiant fungi", "defiant_fungi")
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass


def _init_temp_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _assert_zero_parent_brands(text: str, context: str = "") -> None:
    lowered = text.lower()
    for forbidden in FORBIDDEN_PARENT_BRANDS:
        assert forbidden not in lowered, f"Parent-brand leak {forbidden!r} found in {context}"


def test_presets_and_neutral_default_contain_zero_parent_brands() -> None:
    h = _DummyHandler("/api/branding/presets")
    routes_get.handle_get(h, send_body=True)
    assert h.status_code == 200
    serialized = json.dumps(h.json_body)
    _assert_zero_parent_brands(serialized, "GET /api/branding/presets")
    assert len(h.json_body["presets"]) >= 5
    assert h.json_body["neutral_default"]["white_label"] is True
    assert h.json_body["neutral_default"]["wcag_contrast"]["passes_aa"] is True


def test_all_curated_presets_and_emblem_styles_pass_wcag_and_leak_zero_parent_brands() -> None:
    for preset in tb.CURATED_PRESETS:
        tokens = tb.derive_theme_tokens(
            primary=preset["primary"],
            secondary=preset["secondary"],
            canvas=preset["canvas"],
            surface=preset["surface"],
        )
        wcag = tb.evaluate_wcag_contrast(tokens)
        assert wcag["passes_aa"] is True, f"Preset {preset['id']} failed WCAG AA: {wcag}"

    tokens = tb.derive_theme_tokens("#38BDF8", "#818CF8", "#0B0D14", "#111827")
    identity = {
        "brand_name": "Meridian Infra Co",
        "workspace_title": "DISPATCH COMMAND",
        "tagline": "Isolated Partner Operations",
    }
    for style in tb.ALLOWED_EMBLEM_STYLES:
        for backdrop in tb.ALLOWED_BACKDROP_STYLES:
            pack = tb.generate_svg_asset_pack(identity, tokens, emblem_style=style, backdrop_style=backdrop)
            for slot, svg_text in pack.items():
                _assert_zero_parent_brands(svg_text, f"generated SVG {style}/{backdrop}/{slot}")
                root = ET.fromstring(svg_text)
                assert root.tag.endswith("svg")


def test_wcag_contrast_and_accessible_foreground_derivation() -> None:
    assert tb.contrast_ratio("#F8FAFC", "#0B0D14") >= 15.0
    assert tb.contrast_ratio("#000000", "#FFFFFF") == 21.0

    # Bright accent -> dark button text (#0B0A10)
    bright_tokens = tb.derive_theme_tokens(primary="#38BDF8", secondary="#F59E0B")
    assert bright_tokens["on_primary"] == "#0B0A10"
    assert bright_tokens["on_secondary"] == "#0B0A10"
    assert tb.contrast_ratio(bright_tokens["on_primary"], bright_tokens["accent_primary"]) >= 4.5

    # Dark accent -> light button text (#F8FAFC)
    dark_tokens = tb.derive_theme_tokens(primary="#1D4ED8", secondary="#4C1D95")
    assert dark_tokens["on_primary"] == "#F8FAFC"
    assert dark_tokens["on_secondary"] == "#F8FAFC"
    assert tb.contrast_ratio(dark_tokens["on_primary"], dark_tokens["accent_primary"]) >= 4.5


def test_borderline_wcag_2_2_unrounded_threshold_and_report_rounding() -> None:
    # #7E8081 on #0F172A has WCAG 2.2 contrast ~4.498659:1: fails 4.5:1 unrounded,
    # even though rounding to 2 decimals displays 4.5.
    raw = tb.contrast_ratio("#7E8081", "#0F172A")
    assert raw == pytest.approx(4.498659, abs=1e-5)
    assert raw < 4.5
    assert tb.contrast_ratio("#7E8081", "#0F172A", round_digits=2) == 4.5

    nudged = tb._ensure_min_contrast("#7E8081", "#0F172A", 4.5, "#FFFFFF")
    assert nudged != "#7E8081"
    assert tb.contrast_ratio(nudged, "#0F172A") >= 4.5

    tokens = tb.derive_theme_tokens(
        primary="#38BDF8",
        secondary="#818CF8",
        canvas="#0B0D14",
        surface="#0F172A",
    )
    tokens["text_muted"] = "#7E8081"
    report = tb.evaluate_wcag_contrast(tokens)
    assert report["passes_aa"] is False
    muted_check = next(c for c in report["checks"] if c["key"] == "muted_on_panel")
    assert muted_check["ratio"] == 4.5
    assert muted_check["pass_aa"] is False
    assert muted_check["grade"] == "FAIL"


@pytest.mark.parametrize(
    "bad_slug",
    [
        "spatialops",
        "spatialops-llc",
        "slcreations",
        "defiant-fungi",
        "../etc/passwd",
        "UPPERCASE",
        "a",
        "bad slug with spaces",
        "",
    ],
)
def test_fail_closed_slug_validation(bad_slug: str) -> None:
    with pytest.raises(ValueError):
        tb.validate_tenant_slug(bad_slug)


def test_fail_closed_unknown_tenant_lookup_returns_404_with_zero_parent_brands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    h = _DummyHandler("/api/tenants/nonexistent-partner/brand")
    routes_get.handle_get(h, send_body=True)
    assert h.status_code == 404
    assert h.json_body["error"] == "tenant_not_found"
    _assert_zero_parent_brands(json.dumps(h.json_body), "404 unknown tenant")

    h_exp = _DummyHandler("/api/tenants/nonexistent-partner/brand/export")
    routes_get.handle_get(h_exp, send_body=True)
    assert h_exp.status_code == 404
    _assert_zero_parent_brands(json.dumps(h_exp.json_body), "404 unknown export")

    h_asset = _DummyHandler("/api/tenants/nonexistent-partner/assets/logo")
    routes_get.handle_get(h_asset, send_body=True)
    assert h_asset.status_code == 404
    _assert_zero_parent_brands(json.dumps(h_asset.json_body), "404 unknown asset")


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("brand_name", "SpatialOps Partner"),
        ("brand_name", "SLCreations, LLC Dispatch"),
        ("workspace_title", "Defiant Fungi Ops"),
        ("tagline", "Powered by SpatialOps"),
        ("footer_label", "Copyright SLCreations"),
    ],
)
def test_white_label_rejects_parent_brand_names_in_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str, bad_value: str
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    payload: dict[str, Any] = {
        "slug": "clean-partner",
        "identity": {
            "brand_name": "Clean Partner",
            "workspace_title": "OPS COMMAND",
            "tagline": "Independent engineering",
            "footer_label": "Clean Partner Workspace",
        },
    }
    payload["identity"][field] = bad_value

    h = _DummyHandler("/api/tenants/clean-partner/brand")
    assert routes_branding.handle_post_branding(h, "/api/tenants/clean-partner/brand", payload) is True
    assert h.status_code == 422
    assert h.json_body["error"] == "invalid_brand_kit"


def test_svg_sanitizer_strips_xss_and_ssrf_vectors_while_preserving_geometry() -> None:
    malicious_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'viewBox="0 0 64 64" onload="alert(1)" onclick="steal()">'
        '<script>alert("xss")</script>'
        '<foreignObject width="64" height="64"><body xmlns="http://www.w3.org/1999/xhtml"><script>evil()</script></body></foreignObject>'
        '<use href="https://evil.example/sprite.svg#x" xlink:href="https://evil.example/sprite.svg#y"/>'
        '<image href="http://169.254.169.254/latest/meta-data/" width="64" height="64"/>'
        '<a href="javascript:alert(2)"><rect x="0" y="0" width="10" height="10"/></a>'
        '<circle cx="32" cy="32" r="24" fill="#38BDF8" onmouseover="alert(3)" style="background:url(javascript:alert(4))"/>'
        '<rect x="10" y="10" width="44" height="44" fill="url(http://evil.example/p)" stroke="#818CF8" stroke-width="2"/>'
        "</svg>"
    ).encode("utf-8")

    cleaned = tb.sanitize_brand_svg(malicious_svg).decode("utf-8")
    lowered = cleaned.lower()
    for forbidden in (
        "<script", "onload", "onclick", "onmouseover", "javascript:",
        "foreignobject", "<use", "<image", "169.254.169.254", "evil.example", "style=",
    ):
        assert forbidden not in lowered, f"Unsanitized vector remained in SVG: {forbidden}"

    root = ET.fromstring(cleaned)
    tags = [el.tag.rsplit("}", 1)[-1].lower() for el in root.iter()]
    assert "circle" in tags
    assert "rect" in tags


def test_svg_sanitizer_rejects_xxe_doctype() -> None:
    xxe_svg = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="XML declarations"):
        tb.sanitize_brand_svg(xxe_svg)


@pytest.mark.parametrize(
    "bad_svg",
    [
        b'<svg xmlns="http://www.w3.org/1999/xhtml"><rect width="10" height="10"/></svg>',
        b'<?xml-stylesheet type="text/xsl" href="evil.xsl"?><svg xmlns="http://www.w3.org/2000/svg"/>',
        b'<?xml version="1.0"?><?xml-stylesheet type="text/xsl" href="evil.xsl"?><svg xmlns="http://www.w3.org/2000/svg"/>',
    ],
)
def test_svg_sanitizer_rejects_non_svg_namespace_and_processing_instructions(bad_svg: bytes) -> None:
    with pytest.raises(ValueError):
        tb.sanitize_brand_svg(bad_svg)


def test_svg_sanitizer_strips_control_char_obfuscated_and_external_url_schemes() -> None:
    obfuscated_svg = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>'
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:custom="https://evil.example/ns" '
        'viewBox="0 0 64 64" custom:id="drop-me">'
        '<custom:rect width="5" height="5"/>'
        '<rect id="safe-rect" width="20" height="20" '
        'fill="java&#x09;script:alert(1)" '
        'stroke="ht&#x0a;tp://evil.example/a" '
        'aria-label="https://evil.example/b" '
        'class="file:///etc/passwd" '
        'font-family="ftp://evil.example/font" '
        'transform="@im&#x0d;port url(x)"/>'
        '<circle cx="32" cy="32" r="16" fill="#38BDF8" stroke-miterlimit="4" visibility="visible"/>'
        "</svg>"
    ).encode("utf-8")

    cleaned = tb.sanitize_brand_svg(obfuscated_svg).decode("utf-8")
    lowered = cleaned.lower()
    for forbidden in ("evil.example", "javascript", "file:", "ftp:", "@import", "drop-me"):
        assert forbidden not in lowered

    root = ET.fromstring(cleaned)
    rects = [el for el in root.iter() if el.tag.endswith("rect")]
    assert len(rects) == 1
    assert rects[0].attrib == {"id": "safe-rect", "width": "20", "height": "20"}
    circles = [el for el in root.iter() if el.tag.endswith("circle")]
    assert len(circles) == 1
    assert circles[0].attrib.get("fill") == "#38BDF8"
    assert circles[0].attrib.get("stroke-miterlimit") == "4"
    assert circles[0].attrib.get("visibility") == "visible"


@pytest.mark.parametrize(
    "parent_svg",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><text x="4" y="20">SpatialOps, LLC</text></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><title>SLCreations</title><rect width="10" height="10"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" aria-label="Defiant Fungi"><circle cx="16" cy="16" r="8"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><text x="4" y="20">&#83;patialOps</text></svg>',
    ],
)
def test_sanitize_brand_svg_rejects_parent_brand_marks(parent_svg: bytes) -> None:
    with pytest.raises(branding.ParentBrandInSvgError):
        tb.sanitize_brand_svg(parent_svg)


@pytest.mark.parametrize(
    "empty_svg",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"/>',
        b'<svg xmlns="http://www.w3.org/2000/svg">   </svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><!-- comment only --></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    ],
)
def test_sanitize_brand_svg_rejects_empty_comment_only_and_script_only_svgs(empty_svg: bytes) -> None:
    with pytest.raises(branding.UnsafeSvgContentError, match="no safe renderable elements"):
        tb.sanitize_brand_svg(empty_svg)


def test_studio_asset_upload_rejects_parent_brand_and_non_renderable_svgs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    slug = "veridian-ops"
    brand_payload = {
        "slug": slug,
        "identity": {
            "brand_name": "Veridian Ops",
            "workspace_title": "FIELD COMMAND",
            "tagline": "Independent Engineering",
            "footer_label": "Veridian Ops Workspace",
        },
    }
    h_save = _DummyHandler(f"/api/tenants/{slug}/brand")
    assert routes_branding.handle_post_branding(h_save, f"/api/tenants/{slug}/brand", brand_payload) is True
    assert h_save.status_code == 200

    rejected_svgs = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><text x="4" y="20">SpatialOps, LLC</text></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><text x="4" y="20">&#83;patialOps</text></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"/>',
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- comment only --></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    ]
    for bad_svg in rejected_svgs:
        h_bad = _DummyHandler(f"/api/tenants/{slug}/assets")
        assert routes_branding.handle_post_branding(
            h_bad,
            f"/api/tenants/{slug}/assets",
            {
                "slot": "logo",
                "filename": "logo.svg",
                "content_type": "image/svg+xml",
                "svg_text": bad_svg,
            },
        ) is True
        assert h_bad.status_code == 422
        assert h_bad.json_body["error"] == "invalid_asset_upload"

    # Valid SVG still succeeds with HTTP 200
    valid_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="20" fill="#10B981"/></svg>'
    h_ok = _DummyHandler(f"/api/tenants/{slug}/assets")
    assert routes_branding.handle_post_branding(
        h_ok,
        f"/api/tenants/{slug}/assets",
        {
            "slot": "logo",
            "filename": "logo.svg",
            "content_type": "image/svg+xml",
            "svg_text": valid_svg,
        },
    ) is True
    assert h_ok.status_code == 200
    assert h_ok.json_body["ok"] is True


def test_asset_upload_validates_mime_magic_bytes_and_size() -> None:
    # Spoofed PNG (not PNG header)
    with pytest.raises(ValueError, match="PNG magic header"):
        tb.validate_uploaded_asset("logo", "logo.png", "image/png", b"NOT_A_PNG_PAYLOAD")

    # Spoofed WebP
    with pytest.raises(ValueError, match="WebP magic header"):
        tb.validate_uploaded_asset("logo", "logo.webp", "image/webp", b"RIFF0000FAKE")

    # Unsupported extension / MIME
    with pytest.raises(ValueError, match="Unsupported asset format"):
        tb.validate_uploaded_asset("logo", "payload.html", "text/html", b"<html></html>")

    # Valid minimal PNG header
    valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    ext, ctype, raw = tb.validate_uploaded_asset("mark", "mark.png", "image/png", valid_png)
    assert ext == ".png"
    assert ctype == "image/png"
    assert raw == valid_png

    # Valid WebP header
    valid_webp = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 16
    ext_w, ctype_w, _ = tb.validate_uploaded_asset("hero_graphic", "hero.webp", "image/webp", valid_webp)
    assert ext_w == ".webp"
    assert ctype_w == "image/webp"

    # Oversized SVG
    huge_svg = b'<svg xmlns="http://www.w3.org/2000/svg">' + (b" " * (tb.MAX_SVG_UPLOAD_BYTES + 10)) + b"</svg>"
    with pytest.raises(ValueError, match="maximum allowed size"):
        tb.validate_uploaded_asset("logo", "huge.svg", "image/svg+xml", huge_svg)


def test_end_to_end_onboarding_api_preview_save_upload_and_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    payload = {
        "slug": "cobalt-field",
        "identity": {
            "brand_name": "Cobalt Field Engineering",
            "workspace_title": "FIELD COMMAND",
            "tagline": "Precision Infrastructure & Partner Dispatch",
            "domain": "ops.cobaltfield.example",
            "footer_label": "Cobalt Field Engineering · Private Workspace",
            "support_label": "ops@cobaltfield.example",
        },
        "theme": {
            "preset_id": "cobalt-precision",
            "primary": "#60A5FA",
            "secondary": "#A78BFA",
            "canvas": "#0A0C16",
            "surface": "#12172A",
            "font_display": "Space Grotesk",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
        },
        "visuals": {
            "emblem_style": "orbital-aperture",
            "backdrop_style": "blueprint-datum",
        },
    }

    # 1. Stateless preview
    h_prev = _DummyHandler("/api/tenants/preview")
    assert routes_branding.handle_post_branding(h_prev, "/api/tenants/preview", payload) is True
    assert h_prev.status_code == 200
    assert h_prev.json_body["preview"] is True
    _assert_zero_parent_brands(json.dumps(h_prev.json_body), "POST /api/tenants/preview")

    # 2. Persist brand kit
    h_save = _DummyHandler("/api/tenants/cobalt-field/brand")
    assert routes_branding.handle_post_branding(h_save, "/api/tenants/cobalt-field/brand", payload) is True
    assert h_save.status_code == 200
    _assert_zero_parent_brands(json.dumps(h_save.json_body), "POST /api/tenants/cobalt-field/brand")

    # 3. List tenants
    h_list = _DummyHandler("/api/tenants")
    routes_get.handle_get(h_list, send_body=True)
    assert h_list.status_code == 200
    assert h_list.json_body["count"] == 1
    assert h_list.json_body["tenants"][0]["slug"] == "cobalt-field"
    _assert_zero_parent_brands(json.dumps(h_list.json_body), "GET /api/tenants")

    # 4. Upload custom SVG logo with injected script -> script stripped, served with CSP sandbox
    dirty_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><script>alert(1)</script><circle cx="32" cy="32" r="20" fill="#60A5FA"/></svg>'
    h_up = _DummyHandler("/api/tenants/cobalt-field/assets")
    assert routes_branding.handle_post_branding(
        h_up,
        "/api/tenants/cobalt-field/assets",
        {
            "slot": "logo",
            "filename": "cobalt-logo.svg",
            "content_type": "image/svg+xml",
            "content_base64": "data:image/svg+xml;base64," + base64.b64encode(dirty_svg.encode("utf-8")).decode("ascii"),
        },
    ) is True
    assert h_up.status_code == 200
    assert h_up.json_body["asset"]["slot"] == "logo"

    h_asset = _DummyHandler("/api/tenants/cobalt-field/assets/logo")
    routes_get.handle_get(h_asset, send_body=True)
    assert h_asset.status_code == 200
    assert h_asset.headers_out["Content-Type"] == "image/svg+xml"
    assert h_asset.headers_out["X-Content-Type-Options"] == "nosniff"
    assert h_asset.headers_out["Content-Security-Policy"] == "sandbox; default-src 'none'"
    served_svg = h_asset.wfile.getvalue().decode("utf-8")
    assert "<script" not in served_svg.lower()
    assert "circle" in served_svg.lower()

    # 5. Fetch generated emblem SVG directly
    h_gen = _DummyHandler("/api/tenants/cobalt-field/assets/emblem?generated=1")
    routes_get.handle_get(h_gen, send_body=True)
    assert h_gen.status_code == 200
    assert h_gen.headers_out["Content-Security-Policy"] == "sandbox; default-src 'none'"
    _assert_zero_parent_brands(h_gen.wfile.getvalue().decode("utf-8"), "generated emblem SVG")

    # 6. Export manifest JSON
    h_exp = _DummyHandler("/api/tenants/cobalt-field/brand/export")
    routes_get.handle_get(h_exp, send_body=True)
    assert h_exp.status_code == 200
    assert 'filename="cobalt-field-brand-kit.json"' in h_exp.headers_out["Content-Disposition"]
    manifest_text = h_exp.wfile.getvalue().decode("utf-8")
    _assert_zero_parent_brands(manifest_text, "exported brand kit manifest")
    manifest = json.loads(manifest_text)
    assert manifest["manifest_type"] == "flightdeck-whitelabel-brand-kit"
    assert manifest["white_label"] is True
    assert manifest["wcag_contrast"]["passes_aa"] is True


def test_branding_studio_html_and_js_have_zero_parent_brands_and_safe_dom() -> None:
    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    _assert_zero_parent_brands(branding_html, "branding.html")
    assert 'href="#main-content"' in branding_html
    assert 'id="main-content"' in branding_html
    assert "<h1" in branding_html

    for js_name in ("flightdeck-branding.js", "flightdeck-branding-ui.js"):
        src = (DASHBOARD_DIR / "assets" / js_name).read_text(encoding="utf-8")
        assert ".innerHTML" not in src, f"{js_name} must not use innerHTML"


def test_rendered_whitelabel_onboarding_and_launchpad_have_zero_parent_brand_leaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end Playwright test for Branding Studio and hydrated white-label Launchpad."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    import mimetypes
    import threading
    from http.server import ThreadingHTTPServer
    from backend import app as flightdeck_app

    _init_temp_data(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    class _StaticAndApiHandler(flightdeck_app.FlightDeckAPIHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/"):
                super().do_GET()
                return
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            fpath = (DASHBOARD_DIR / rel).resolve()
            if not fpath.is_file() or not str(fpath).startswith(str(DASHBOARD_DIR.resolve())):
                self.send_response(404)
                self.end_headers()
                return
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticAndApiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 960})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/branding.html", wait_until="networkidle")
            page.wait_for_timeout(300)
            _assert_zero_parent_brands(page.inner_text("body"), "rendered branding.html")

            page.click("#tab-theme")
            page.click('[data-preset-id="emerald-avionics"]')
            page.click("#btn-save-kit")
            page.wait_for_timeout(300)
            assert "Saved white-label brand kit" in page.inner_text("#brand-status-banner")

            page.goto(f"http://127.0.0.1:{port}/?tenant=apex-field", wait_until="networkidle")
            page.wait_for_timeout(400)
            lp_text = page.inner_text("body")
            assert "Apex Field Systems" in lp_text
            _assert_zero_parent_brands(lp_text, "rendered white-label Launchpad")
            assert not page_errors, f"Unexpected JS errors: {page_errors}"
            browser.close()
    finally:
        server.shutdown()
