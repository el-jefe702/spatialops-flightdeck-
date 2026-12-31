"""Regression tests for server-authoritative brand resolution, safe font allowlists, and parse_color."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app as backend_app
import branding
import db
import font_manifest
import print_pack
import template_schemas

TYPST_AVAILABLE = shutil.which("typst") is not None


def _valid_tenant_brand(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "entity": "it_whitelabel",
        "display_name": "Northstar Field IT",
        "tagline": "MANAGED INFRASTRUCTURE · REGIONAL DISPATCH",
        "issuer_line": "Northstar Field IT · Technical Operations",
        "logo_path": "",
        "primary": "#0EA5E9",
        "background": "#0F172A",
        "accent": "#64748B",
        "panel": "#1E293B",
        "masthead_text": "#F8FAFC",
        "rule": "#0EA5E9",
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }
    payload.update(overrides)
    return payload


class _FakeHTTPHandler(backend_app.FlightDeckAPIHandler):
    """Minimal in-memory FlightDeckAPIHandler harness for PUT /api/tenant/brand tests."""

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


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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


# ---------------------------------------------------------------------------
# 1. Safe font allowlist in brand.schema.json, validate_brand_config & API
# ---------------------------------------------------------------------------


def test_brand_schema_font_enums_match_canonical_safe_font_names() -> None:
    schema_path = REPO_ROOT / "backend" / "brands" / "brand.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    expected = sorted(font_manifest.SAFE_FONT_NAMES)
    for key in ("font_heading", "font_body", "font_mono", "font_caption"):
        prop = schema["properties"][key]
        assert prop.get("enum") == expected, (
            f"brand.schema.json property {key!r} enum must match font_manifest.SAFE_FONT_NAMES"
        )


def test_all_static_brand_configs_pass_validate_brand_config() -> None:
    brands_dir = REPO_ROOT / "backend" / "brands"
    brand_files = sorted(p for p in brands_dir.glob("*.json") if p.name != "brand.schema.json")
    assert len(brand_files) >= 4
    for path in brand_files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        validated = branding.validate_brand_config(raw, source=path.name)
        assert validated == raw


@pytest.mark.parametrize("font_key", ("font_heading", "font_body", "font_mono", "font_caption"))
@pytest.mark.parametrize("bad_font", ("Helvetica", "Arial", "Comic Sans MS", "Times New Roman", " Inter "))
def test_validate_brand_config_rejects_unbundled_fonts(font_key: str, bad_font: str) -> None:
    candidate = _valid_tenant_brand(**{font_key: bad_font})
    with pytest.raises(ValueError, match=f"Unsupported font for brand config key '{font_key}'"):
        branding.validate_brand_config(candidate, source="test")


def test_validate_brand_config_accepts_all_canonical_safe_fonts() -> None:
    for font_name in sorted(font_manifest.SAFE_FONT_NAMES):
        candidate = _valid_tenant_brand(
            font_heading=font_name,
            font_body=font_name,
            font_mono=font_name,
            font_caption=font_name,
        )
        validated = branding.validate_brand_config(candidate, source="test")
        assert validated["font_heading"] == font_name
        assert validated["font_body"] == font_name
        assert validated["font_mono"] == font_name
        assert validated["font_caption"] == font_name


@pytest.mark.parametrize(
    ("font_key", "bad_font"),
    [
        ("font_heading", "Helvetica"),
        ("font_body", "Arial"),
        ("font_mono", "Courier New"),
        ("font_caption", "Comic Sans MS"),
    ],
)
def test_put_tenant_brand_rejects_unbundled_fonts_with_422_and_no_db_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    font_key: str,
    bad_font: str,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)

    payload = _valid_tenant_brand(**{font_key: bad_font})
    raw = json.dumps(payload).encode("utf-8")
    handler = _FakeHTTPHandler(
        "/api/tenant/brand?tenant_id=northstar",
        {"Content-Type": "application/json", "Content-Length": str(len(raw))},
        raw,
    )
    handler.do_PUT()
    assert handler.status_code == 422
    body = handler.json_body()
    assert body["error"] == "invalid_brand_config"
    assert bad_font in body["detail"]
    assert db.get_tenant_brand("northstar") is None


def test_put_tenant_brand_persists_valid_bundled_fonts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)

    payload = _valid_tenant_brand(
        font_heading="Space Grotesk",
        font_body="Barlow",
        font_mono="Fira Code",
        font_caption="Lora",
    )
    raw = json.dumps(payload).encode("utf-8")
    handler = _FakeHTTPHandler(
        "/api/tenant/brand?tenant_id=northstar",
        {"Content-Type": "application/json", "Content-Length": str(len(raw))},
        raw,
    )
    handler.do_PUT()
    assert handler.status_code == 200
    saved = db.get_tenant_brand("northstar")
    assert saved is not None
    assert saved["font_heading"] == "Space Grotesk"
    assert saved["font_body"] == "Barlow"
    assert saved["font_mono"] == "Fira Code"
    assert saved["font_caption"] == "Lora"


# ---------------------------------------------------------------------------
# 2. Strip inline payload.brand overrides in Print Pack & Template Preview
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("white_label", (False, True))
def test_sanitize_print_pack_payload_strips_inline_brand(white_label: bool) -> None:
    original = {
        "title": "Edge Compute Datasheet",
        "brand": {
            "display_name": "Spoofed Corp",
            "tagline": "SPOOFED TAGLINE",
            "issuer_line": "Spoofed Issuer",
            "logo_path": "nonexistent/spoof.png",
            "font_heading": "Comic Sans MS",
            "primary": "#ZZZZZZ",
        },
    }
    sanitized = print_pack.sanitize_print_pack_payload(original, white_label=white_label)
    assert "brand" not in sanitized
    assert "brand" in original  # caller dict is not mutated
    assert sanitized["title"] == "Edge Compute Datasheet"


@pytest.mark.parametrize("white_label", (False, True))
def test_sanitize_for_preview_strips_inline_brand(white_label: bool) -> None:
    original = {
        "title": "Edge Compute Datasheet",
        "brand": {
            "display_name": "Spoofed Corp",
            "logo_path": "nonexistent/spoof.png",
            "font_heading": "Comic Sans MS",
            "primary": "#ZZZZZZ",
        },
    }
    sanitized = template_schemas._sanitize_for_preview(original, white_label=white_label)
    assert "brand" not in sanitized
    assert "brand" in original
    assert sanitized["title"] == "Edge Compute Datasheet"


def test_datasheet_schema_removes_inline_brand_override_block() -> None:
    schema = template_schemas.load_template_schema("print_pack_datasheet")
    assert "brand" not in schema.get("properties", {})


def test_print_pack_helpers_resolve_brand_never_reads_data_brand() -> None:
    helpers_src = (REPO_ROOT / "templates" / "print_pack_helpers.typ").read_text(encoding="utf-8")
    assert 'get_dict(data, "brand")' not in helpers_src
    assert "_contains_parent_mark(raw_name)" in helpers_src
    assert "_contains_parent_mark(raw_tagline)" in helpers_src
    assert "_contains_parent_mark(raw_issuer)" in helpers_src
    assert "_contains_parent_mark(raw_logo)" in helpers_src


# ---------------------------------------------------------------------------
# 3 & 4. Live strict Typst 0.15.1 verification for all 4 failure modes
# ---------------------------------------------------------------------------


_SPOOFED_BRAND_BLOCK: dict[str, Any] = {
    "entity": "defiant_fungi",
    "display_name": "Spoofed Identity Inc.",
    "tagline": "UNTRUSTED OVERRIDE TAGLINE",
    "issuer_line": "Spoofed Issuer · Mars Colony",
    "logo_path": "nonexistent/unstaged-spoof-logo.png",
    "primary": "#ZZZZZZ",
    "background": "#FF0000",
    "accent": "#00FF00",
    "panel": "#123456",
    "masthead_text": "#ABCDEF",
    "rule": "#ZZZZZZ",
    "muted": "#111111",
    "text": "#222222",
    "font_heading": "Comic Sans MS",
    "font_body": "Helvetica",
    "font_mono": "Arial",
    "font_caption": "Times New Roman",
}


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_compile_print_pack_ignores_spoofed_payload_brand_with_byte_parity(
    tmp_path: Path,
) -> None:
    base_payload = {
        "output_mode": "digital",
        "page_size": "us-letter",
        "title": "Server-Authoritative Brand Test",
        "subtitle": "Payload brand overrides must be stripped",
        "executive_summary": "Deterministic compilation check.",
    }
    spoofed_payload = {**base_payload, "brand": dict(_SPOOFED_BRAND_BLOCK)}

    pdf_clean = tmp_path / "clean.pdf"
    pdf_spoof = tmp_path / "spoof.pdf"

    res_clean = print_pack.compile_print_pack(
        "datasheet",
        base_payload,
        str(pdf_clean),
        entity="SpatialOps",
        creation_timestamp=0,
        strict_warnings=True,
    )
    res_spoof = print_pack.compile_print_pack(
        "datasheet",
        spoofed_payload,
        str(pdf_spoof),
        entity="SpatialOps",
        creation_timestamp=0,
        strict_warnings=True,
    )

    assert res_clean["status"] == "PASS"
    assert res_spoof["status"] == "PASS"
    assert res_clean["warnings"] == []
    assert res_spoof["warnings"] == []
    assert res_clean["brand"] == "spatialops"
    assert res_spoof["brand"] == "spatialops"
    assert res_clean["pdf_sha256"] == res_spoof["pdf_sha256"]
    assert pdf_clean.read_bytes() == pdf_spoof.read_bytes()

    meta_clean = json.loads((tmp_path / "clean.meta.json").read_text(encoding="utf-8"))
    meta_spoof = json.loads((tmp_path / "spoof.meta.json").read_text(encoding="utf-8"))
    assert meta_clean["brand"] == "spatialops"
    assert meta_spoof["brand"] == "spatialops"
    assert meta_clean["pdf_sha256"] == meta_spoof["pdf_sha256"]


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_compile_template_preview_ignores_spoofed_payload_brand_with_byte_parity() -> None:
    base_overrides = {
        "title": "Preview Authoritative Brand Test",
        "subtitle": "Inline payload.brand must not alter preview identity",
    }
    spoofed_overrides = {**base_overrides, "brand": dict(_SPOOFED_BRAND_BLOCK)}

    res_clean = template_schemas.compile_template_preview(
        "print_pack_datasheet",
        payload_overrides=base_overrides,
        entity="SpatialOps",
        white_label=False,
        creation_timestamp=0,
        strict_warnings=True,
    )
    res_spoof = template_schemas.compile_template_preview(
        "print_pack_datasheet",
        payload_overrides=spoofed_overrides,
        entity="SpatialOps",
        white_label=False,
        creation_timestamp=0,
        strict_warnings=True,
    )

    assert res_clean["warnings"] == []
    assert res_spoof["warnings"] == []
    assert res_clean["meta"]["brand"] == "spatialops"
    assert res_spoof["meta"]["brand"] == "spatialops"
    assert res_clean["pdf_sha256"] == res_spoof["pdf_sha256"]
    assert res_clean["pdf_bytes"] == res_spoof["pdf_bytes"]
    assert res_clean["pdf_base64"] == res_spoof["pdf_base64"]


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_typst_resolve_brand_ignores_data_brand_and_preserves_wl_scrub(
    tmp_path: Path,
) -> None:
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "templates" / "brand_theme.typ", stage_dir / "brand_theme.typ")
    shutil.copy2(REPO_ROOT / "templates" / "print_pack_helpers.typ", stage_dir / "print_pack_helpers.typ")

    harness = stage_dir / "test_resolve_brand.typ"
    harness.write_text(
        """#import "brand_theme.typ": brand_primary, brand_bg, brand_font_heading
#import "print_pack_helpers.typ": resolve_brand

#let hostile = (
  white_label: false,
  brand: (
    entity: "defiant_fungi",
    display_name: "Spoofed Corp",
    tagline: "SPOOF",
    issuer_line: "Spoof Issuer",
    logo_path: "nonexistent/spoof.png",
    primary: "#ZZZZZZ",
    background: "#FF0000",
    font_heading: "Comic Sans MS",
  ),
)
#let b = resolve_brand(hostile)
#assert.eq(b.entity, "spatialops")
#assert.eq(b.name, "SpatialOps, LLC")
#assert.eq(b.tagline, "AUTHORITATIVE TAGLINE")
#assert.eq(b.issuer, "Authoritative Issuer")
#assert.eq(b.logo, "")
#assert.eq(b.primary, brand_primary)
#assert.eq(b.bg, brand_bg)
#assert.eq(b.heading_font.at(0), brand_font_heading)

// White-label defense-in-depth scrubbing of parent marks on server-supplied tokens
#let wl_data = (white_label: true, brand: (display_name: "Spoofed"))
#let b_wl = resolve_brand(wl_data)
#assert.eq(b_wl.white_label, true)
#assert.eq(b_wl.entity, "it_whitelabel")
#assert.eq(b_wl.name, "IT Field Services")
#assert.eq(b_wl.logo, "")

#set text(font: ("Inter", "DejaVu Sans"), size: 10pt)
OK
""",
        encoding="utf-8",
    )

    out_pdf = tmp_path / "resolve_brand.pdf"
    cmd = [
        "typst",
        "compile",
        "--root",
        str(stage_dir),
        "--creation-timestamp",
        "0",
        "--input",
        "brand_entity=spatialops",
        "--input",
        "brand_name=SpatialOps, LLC",
        "--input",
        "brand_tagline=AUTHORITATIVE TAGLINE",
        "--input",
        "brand_issuer=Authoritative Issuer",
        "--input",
        "brand_logo=",
        "--input",
        "brand_primary=#00F2FF",
        "--input",
        "brand_bg=#0B0A10",
        "--input",
        "brand_font_heading=Space Grotesk",
        str(harness),
        str(out_pdf),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=os.environ.copy())
    assert proc.returncode == 0, f"typst failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert "warning:" not in proc.stderr.lower(), f"unexpected warnings:\n{proc.stderr}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 100


@pytest.mark.skipif(not TYPST_AVAILABLE, reason="typst binary not installed on PATH")
def test_typst_parse_color_rejects_malformed_hex_and_returns_fallback(
    tmp_path: Path,
) -> None:
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "templates" / "brand_theme.typ", stage_dir / "brand_theme.typ")

    harness = stage_dir / "test_parse_color.typ"
    harness.write_text(
        """#import "brand_theme.typ": parse_color, brand_primary

// Malformed / non-hex strings must return fallback without panicking
#assert.eq(parse_color("#ZZZZZZ", brand_primary), brand_primary)
#assert.eq(parse_color("#ZZZ", brand_primary), brand_primary)
#assert.eq(parse_color("#ZZZZZZZZ", brand_primary), brand_primary)
#assert.eq(parse_color("#12345G", brand_primary), brand_primary)
#assert.eq(parse_color("#12", brand_primary), brand_primary)
#assert.eq(parse_color("#1234", brand_primary), brand_primary)
#assert.eq(parse_color("#12345", brand_primary), brand_primary)
#assert.eq(parse_color("00F2FF", brand_primary), brand_primary)
#assert.eq(parse_color("not-a-color", brand_primary), brand_primary)
#assert.eq(parse_color("", brand_primary), brand_primary)
#assert.eq(parse_color(none, brand_primary), brand_primary)
#assert.eq(parse_color(123456, brand_primary), brand_primary)

// Valid hex strings and Typst color values must parse cleanly
#assert.eq(parse_color("#ABC", brand_primary), rgb("#ABC"))
#assert.eq(parse_color("#0F172A", brand_primary), rgb("#0F172A"))
#assert.eq(parse_color("#0f172a80", brand_primary), rgb("#0f172a80"))
#assert.eq(parse_color(rgb("#10B981"), brand_primary), rgb("#10B981"))

#set text(font: ("Inter", "DejaVu Sans"), size: 10pt)
OK
""",
        encoding="utf-8",
    )

    out_pdf = tmp_path / "parse_color.pdf"
    cmd = [
        "typst",
        "compile",
        "--root",
        str(stage_dir),
        "--creation-timestamp",
        "0",
        str(harness),
        str(out_pdf),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=os.environ.copy())
    assert proc.returncode == 0, f"typst failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert "warning:" not in proc.stderr.lower(), f"unexpected warnings:\n{proc.stderr}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 100
