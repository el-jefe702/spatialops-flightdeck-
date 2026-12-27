"""Tests for the 5-step Branding Studio wizard, local Ollama onboarding assist, and isolation."""
from __future__ import annotations

import base64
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

import branding  # noqa: E402
import db  # noqa: E402
import ollama_helpers  # noqa: E402
from backend import routes_get  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402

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


@pytest.mark.parametrize("brand_term", ["FlightDeck", "FieldIT", "DefiantFungi", "SpatialOps", "SLCreations"])
def test_expanded_parent_brand_regex_matches_all_restricted_terms(brand_term: str) -> None:
    assert branding.contains_parent_brand(f"Powered by {brand_term}") is True
    assert tb.contains_parent_brand(f"Powered by {brand_term}") is True


def test_presets_expose_mono_fonts_and_document_schemas() -> None:
    h = _DummyHandler("/api/branding/presets")
    routes_get.handle_get(h, send_body=True)
    assert h.status_code == 200
    mono_fonts = h.json_body["fonts"]["mono"]
    assert "JetBrains Mono" in mono_fonts
    assert "IBM Plex Mono" in mono_fonts
    assert len(mono_fonts) >= 2
    schemas = h.json_body["document_schemas"]
    schema_ids = {s["id"] for s in schemas}
    assert {"discovery_brief", "quote_sow", "field_runsheet", "handoff_signoff"}.issubset(schema_ids)


def test_dossier_font_mono_website_schemas_and_asset_removal_roundtrip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    payload = {
        "slug": "cascadia-fiber",
        "identity": {
            "brand_name": "Cascadia Fiber Engineering",
            "workspace_title": "FIBER DISPATCH",
            "tagline": "Regional Optical Infrastructure & Commissioning",
            "domain": "ops.cascadiafiber.example",
            "footer_label": "Cascadia Fiber Engineering · Private Workspace",
            "support_label": "noc@cascadiafiber.example",
            "legal_entity": "Cascadia Fiber Engineering, LLC",
            "street_address": "420 Industrial Way, Suite 300, Portland, OR 97209",
            "phone": "+1 (503) 555-0194",
            "industry": "Telecom & Fiber Engineering",
            "core_services": "Dark fiber splicing, OTDR testing, and cabinet turn-up",
            "brand_tone": "Technical & Precise",
        },
        "theme": {
            "preset_id": "emerald-avionics",
            "primary": "#34D399",
            "secondary": "#2DD4BF",
            "canvas": "#090E11",
            "surface": "#101B21",
            "font_display": "Space Grotesk",
            "font_body": "Inter",
            "font_mono": "IBM Plex Mono",
        },
        "visuals": {
            "emblem_style": "hex-frame",
            "backdrop_style": "blueprint-datum",
        },
        "website": {
            "enabled": True,
            "site_title": "Cascadia Fiber Engineering",
            "base_url": "https://ops.cascadiafiber.example",
            "description": "Isolated optical infrastructure dispatch portal",
            "contact_email": "noc@cascadiafiber.example",
        },
        "document_schemas": ["discovery_brief", "quote_sow", "qa_audit_certificate"],
    }

    h_save = _DummyHandler("/api/tenants/cascadia-fiber/brand")
    assert routes_branding.handle_post_branding(h_save, "/api/tenants/cascadia-fiber/brand", payload) is True
    assert h_save.status_code == 200
    kit = h_save.json_body["brand_kit"]
    assert kit["theme"]["font_mono"] == "IBM Plex Mono"
    assert kit["tokens"]["font_mono"] == "IBM Plex Mono"
    assert kit["identity"]["legal_entity"] == "Cascadia Fiber Engineering, LLC"
    assert kit["identity"]["industry"] == "Telecom & Fiber Engineering"
    assert kit["website"]["enabled"] is True
    assert kit["document_schemas"] == ["discovery_brief", "quote_sow", "qa_audit_certificate"]

    # Upload custom logo, then remove it so it reverts to generated SVG
    svg_raw = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#34D399"/></svg>'
    h_up = _DummyHandler("/api/tenants/cascadia-fiber/assets")
    assert routes_branding.handle_post_branding(
        h_up,
        "/api/tenants/cascadia-fiber/assets",
        {
            "slot": "logo",
            "filename": "cascadia.svg",
            "content_type": "image/svg+xml",
            "content_base64": base64.b64encode(svg_raw.encode("utf-8")).decode("ascii"),
        },
    ) is True
    assert h_up.status_code == 200

    h_rm = _DummyHandler("/api/tenants/cascadia-fiber/assets")
    assert routes_branding.handle_post_branding(
        h_rm,
        "/api/tenants/cascadia-fiber/assets",
        {"slot": "logo", "action": "remove"},
    ) is True
    assert h_rm.status_code == 200
    assert h_rm.json_body["asset"]["removed"] is True

    reloaded = tb.load_tenant_brand("cascadia-fiber")
    assert "logo" not in reloaded["visuals"]["custom_assets"]
    assert "logo" not in reloaded["visuals"]["asset_urls"]

    # Export manifest succeeds and preserves manifest_type while blocking parent brands
    manifest = tb.build_export_manifest("cascadia-fiber")
    assert manifest["manifest_type"] == "flightdeck-whitelabel-brand-kit"
    assert manifest["website"]["enabled"] is True
    assert manifest["document_schemas"] == ["discovery_brief", "quote_sow", "qa_audit_certificate"]


def test_onboarding_assist_non_admin_write_ollama_and_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    # Non-admin write-authorized session: require_write returns True, require_admin would fail if called
    monkeypatch.setattr(db, "require_write", lambda _h: True)

    def _forbid_admin(_h: Any) -> bool:
        raise AssertionError("onboarding/assist must not require admin privileges")

    monkeypatch.setattr(db, "require_admin", _forbid_admin)

    # 1. Successful Ollama JSON response with a tainted field that must be sanitized fail-closed
    captured: dict[str, Any] = {}

    def _fake_ollama_chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return {
            "ok": True,
            "model": "qwen2.5:3b-instruct",
            "content": json.dumps({
                "brand_name": "Meridian Grid Ops",
                "workspace_title": "GRID COMMAND",
                "tagline": "Substation Telemetry & Protection Engineering",
                "footer_label": "Powered by FlightDeck",  # tainted -> must be rejected!
                "support_label": "ops@meridiangrid.example",
                "legal_entity": "Meridian Grid Operations, LLC",
                "industry": "Power & Utility Engineering",
                "core_services": "Relay testing, SCADA commissioning, and compliance audits",
                "brand_tone": "Technical & Precise",
                "recommended_preset": "emerald-avionics",
                "recommended_schemas": ["discovery_brief", "qa_audit_certificate"],
            }),
        }

    monkeypatch.setattr(ollama_helpers, "ollama_chat", _fake_ollama_chat)

    h = _DummyHandler("/api/tenants/meridian-grid/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/meridian-grid/onboarding/assist",
        {"summary": "Utility substation telemetry and relay protection firm."},
    ) is True
    assert h.status_code == 200
    assert captured["kwargs"]["format_mode"] == "json"
    assert h.json_body["source"] == "ollama"
    assert h.json_body["suggestions"]["brand_name"] == "Meridian Grid Ops"
    assert "footer_label" in h.json_body["rejected_fields"]
    assert not tb.contains_parent_brand(json.dumps(h.json_body["suggestions"]))

    # 2. Circuit breaker open / offline -> deterministic fallback payload
    monkeypatch.setattr(
        ollama_helpers,
        "ollama_chat",
        lambda *_a, **_kw: {
            "ok": False,
            "degraded": True,
            "circuit_open": True,
            "error": "ollama_circuit_open",
            "content": "",
        },
    )
    h_fb = _DummyHandler("/api/tenants/meridian-grid/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_fb,
        "/api/tenants/meridian-grid/onboarding/assist",
        {"summary": "Utility substation telemetry firm."},
    ) is True
    assert h_fb.status_code == 200
    assert h_fb.json_body["source"] == "fallback"
    assert h_fb.json_body["circuit_open"] is True
    assert h_fb.json_body["suggestions"]["brand_name"] == "Meridian Grid"
    assert not tb.contains_parent_brand(json.dumps(h_fb.json_body["suggestions"]))

    # 3. Parent brand in input summary -> HTTP 422
    h_bad = _DummyHandler("/api/tenants/meridian-grid/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_bad,
        "/api/tenants/meridian-grid/onboarding/assist",
        {"summary": "A FieldIT and FlightDeck partner firm"},
    ) is True
    assert h_bad.status_code == 422
    assert h_bad.json_body["error"] == "parent_brand_forbidden"


def test_frontend_wizard_and_isolation_contracts() -> None:
    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    branding_js = (DASHBOARD_DIR / "assets" / "flightdeck-branding.js").read_text(encoding="utf-8")
    branding_ui_js = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    # branding.html has zero static parent brand leaks (excluding asset script filenames)
    for marker in ("White-Label Branding Studio — FlightDeck", "FieldIT", "SpatialOps", "SLCreations", "Defiant Fungi"):
        assert marker not in branding_html

    # All 5 wizard steps, controls, dossier fields, mono font, Zola toggle, schema grid, and review summary exist
    for required_id in (
        'id="wizard-progress-bar"',
        'id="tab-identity"',
        'id="tab-visuals"',
        'id="tab-theme"',
        'id="tab-schemas"',
        'id="tab-review"',
        'id="btn-wizard-back"',
        'id="btn-wizard-next"',
        'id="btn-reset-draft"',
        'id="btn-ai-autofill"',
        'id="input-legal-entity"',
        'id="input-street-address"',
        'id="input-phone"',
        'id="input-industry"',
        'id="input-core-services"',
        'id="input-brand-tone"',
        'id="btn-remove-mark"',
        'id="btn-remove-logo"',
        'id="btn-remove-hero_graphic"',
        'id="select-font-mono"',
        'id="toggle-zola-website"',
        'id="document-schemas-grid"',
        'id="wizard-review-summary"',
    ):
        assert required_id in branding_html, f"Missing {required_id} in branding.html"

    # index.html cleaned of FieldIT Billing, hardcoded tenant_id=internal HUD link, and modal parent entity leaks
    assert 'tenant_id=internal' not in index_html
    assert 'FieldIT Billing' not in index_html
    assert 'FieldIT Plan:' not in index_html
    assert 'FieldIT Subscription Plans' not in index_html
    assert 'Internal avenues (SpatialOps, SLCreations, Defiant Fungi)' not in index_html
    assert 'FieldIT-WhiteLabel isolation defaults' not in index_html

    # flightdeck-branding.js uses tenant-scoped keys, expanded regex, and hydrates branding.html
    assert "flightdeck_brand_draft_v1:" in branding_js
    assert "flightdeck_active_tenant_v1:" in branding_js
    assert r"Flight\s*Deck|FieldIT" in branding_js
    assert "hydrateBrandingStudioChrome" in branding_js
    assert "if (!document.body.dataset.brandingStudio)" not in branding_js

    # flightdeck-branding-ui.js restores drafts, resets on empty tenant selection, and has zero innerHTML
    assert "FB.loadLocalDraft(" in branding_ui_js
    assert "FB.clearLocalDraft(" in branding_ui_js
    assert "/onboarding/assist" in branding_ui_js
    assert ".innerHTML" not in branding_ui_js
