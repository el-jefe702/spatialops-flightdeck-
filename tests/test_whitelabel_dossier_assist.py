"""Targeted unit tests for white-label business fields, monospace fonts, and local Ollama dossier assist."""
from __future__ import annotations

import json
import socket
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import ollama_helpers  # noqa: E402
from whitelabel import engine as tb  # noqa: E402
from whitelabel import routes as routes_branding  # noqa: E402

DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"


class _DummyHandler:
    def __init__(self, path: str = "", principal: db.AuthPrincipal | None = None) -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.status_code: int = 0
        self.json_body: Any = None
        if principal is not None:
            self.principal = principal

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


def _init_temp_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def test_neutral_whitelabel_default_includes_business_fields() -> None:
    ident = tb.NEUTRAL_WHITELABEL_DEFAULT["identity"]
    assert "industry" in ident
    assert "address" in ident
    assert "phone" in ident
    assert ident["industry"] == ""
    assert ident["address"] == ""
    assert ident["phone"] == ""


def test_business_fields_length_bounds_persistence_and_hydration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    long_industry = "I" * 110
    long_address = "A" * 210
    long_phone = "5" * 60

    kit = tb.build_brand_kit_payload(
        "nordic-grid",
        {
            "identity": {
                "brand_name": "Nordic Grid Services",
                "industry": long_industry,
                "address": long_address,
                "phone": long_phone,
            },
            "theme": {
                "preset_id": "cobalt-precision",
                "font_mono": "Fira Code",
            },
        },
    )
    assert len(kit["identity"]["industry"]) == 80
    assert len(kit["identity"]["address"]) == 160
    assert len(kit["identity"]["phone"]) == 40
    assert kit["theme"]["font_mono"] == "Fira Code"

    # Round-trip via POST /api/tenants/<slug>/brand and GET /api/tenants/<slug>/brand
    h_save = _DummyHandler("/api/tenants/nordic-grid/brand")
    payload = {
        "slug": "nordic-grid",
        "identity": {
            "brand_name": "Nordic Grid Services",
            "industry": "Substation Telemetry & HV Commissioning",
            "address": "850 Harbor Industrial Blvd, Suite 410, Tacoma, WA 98421",
            "phone": "+1 (253) 555-0148",
        },
        "theme": {
            "preset_id": "cobalt-precision",
            "font_mono": "Source Code Pro",
        },
    }
    assert routes_branding.handle_post_branding(h_save, "/api/tenants/nordic-grid/brand", payload) is True
    assert h_save.status_code == 200
    saved_kit = h_save.json_body["brand_kit"]
    assert saved_kit["identity"]["industry"] == "Substation Telemetry & HV Commissioning"
    assert saved_kit["identity"]["address"] == "850 Harbor Industrial Blvd, Suite 410, Tacoma, WA 98421"
    assert saved_kit["identity"]["phone"] == "+1 (253) 555-0148"
    assert saved_kit["theme"]["font_mono"] == "Source Code Pro"

    h_get = _DummyHandler("/api/tenants/nordic-grid/brand")
    assert routes_branding.handle_get_branding(h_get, "/api/tenants/nordic-grid/brand", {}) is True
    assert h_get.status_code == 200
    assert h_get.json_body["identity"]["industry"] == "Substation Telemetry & HV Commissioning"
    assert h_get.json_body["identity"]["address"] == "850 Harbor Industrial Blvd, Suite 410, Tacoma, WA 98421"
    assert h_get.json_body["identity"]["phone"] == "+1 (253) 555-0148"
    assert h_get.json_body["theme"]["font_mono"] == "Source Code Pro"

    # Legacy studio_kit_json without identity.address hydrates cleanly via _row_to_studio_kit
    legacy_row = {
        "subdomain_slug": "legacy-co",
        "studio_kit_json": json.dumps({
            "slug": "legacy-co",
            "identity": {
                "brand_name": "Legacy Field Co",
                "street_address": "100 Main St, Boise, ID",
            },
            "dossier": {
                "industry": "Electrical Contracting",
                "phone": "+1 208 555 0199",
            },
        }),
    }
    hydrated = tb._row_to_studio_kit("legacy-co", legacy_row)
    assert hydrated["identity"]["address"] == "100 Main St, Boise, ID"
    assert hydrated["identity"]["industry"] == "Electrical Contracting"
    assert hydrated["identity"]["phone"] == "+1 208 555 0199"


@pytest.mark.parametrize("field_name", ["industry", "address", "phone"])
@pytest.mark.parametrize("parent_term", ["SpatialOps", "SLCreations", "Defiant Fungi"])
def test_business_fields_reject_parent_brands_with_422(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field_name: str, parent_term: str
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    payload = {
        "slug": "clean-partner",
        "identity": {
            "brand_name": "Clean Partner Ops",
            field_name: f"Division of {parent_term}",
        },
    }
    with pytest.raises(ValueError, match="restricted parent-brand identifier"):
        tb.build_brand_kit_payload("clean-partner", payload)

    h = _DummyHandler("/api/tenants/clean-partner/brand")
    assert routes_branding.handle_post_branding(h, "/api/tenants/clean-partner/brand", payload) is True
    assert h.status_code == 422
    assert h.json_body["error"] == "invalid_brand_kit"


def test_allowed_mono_fonts_and_derive_theme_tokens() -> None:
    mono_fonts = tb.ALLOWED_FONTS["mono"]
    for required in ("JetBrains Mono", "IBM Plex Mono", "Fira Code", "Source Code Pro"):
        assert required in mono_fonts
        tokens = tb.derive_theme_tokens(font_mono=required)
        assert tokens["font_mono"] == required

    # Unknown monospace font falls back to JetBrains Mono
    fallback_tokens = tb.derive_theme_tokens(font_mono="Comic Sans MS")
    assert fallback_tokens["font_mono"] == "JetBrains Mono"


def test_assist_route_enforces_write_auth_and_tenant_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    viewer = db.AuthPrincipal(
        user_id="viewer-1",
        tenant_id="acme-ops",
        role=db.ROLE_TENANT_VIEWER,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_viewer = _DummyHandler("/api/tenants/acme-ops/assist", principal=viewer)
    assert routes_branding.handle_post_branding(h_viewer, "/api/tenants/acme-ops/assist", {"brand_name": "Acme"})
    assert h_viewer.status_code == 403
    assert h_viewer.json_body["error"] == "FORBIDDEN_READ_ONLY"

    other_op = db.AuthPrincipal(
        user_id="op-other",
        tenant_id="other-co",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_cross = _DummyHandler("/api/tenants/acme-ops/assist", principal=other_op)
    assert routes_branding.handle_post_branding(h_cross, "/api/tenants/acme-ops/assist", {"brand_name": "Acme"})
    assert h_cross.status_code == 403
    assert h_cross.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"


def test_assist_route_rejects_parent_brand_in_request_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    called = False

    def _forbid_ollama(*_a: Any, **_kw: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return {"ok": True, "content": "{}"}

    monkeypatch.setattr(ollama_helpers, "ollama_chat", _forbid_ollama)

    h = _DummyHandler("/api/tenants/acme-ops/assist")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/acme-ops/assist",
        {"brand_name": "Acme Ops", "description": "Built by SpatialOps engineering"},
    )
    assert h.status_code == 422
    assert h.json_body["error"] == "parent_brand_forbidden"
    assert called is False


def test_assist_route_validates_schema_scrubs_parent_brands_and_never_autosaves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    captured: dict[str, Any] = {}

    def _fake_ollama_chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return {
            "ok": True,
            "model": "qwen2.5:3b-instruct",
            "content": json.dumps({
                "identity": {
                    "brand_name": "Cascade Telemetry Systems",
                    "workspace_title": "TELEMETRY COMMAND",
                    "tagline": "Precision Field Instrumentation & Dispatch",
                    "domain": "ops.cascadetelemetry.example",
                    "footer_label": "Powered by Defiant Fungi",  # must be scrubbed
                    "support_label": "noc@cascadetelemetry.example",
                    "industry": "Industrial Telemetry & SCADA",
                    "address": "910 Riverfront Way, Bend, OR 97702",
                    "phone": "+1 (541) 555-0188",
                },
                "theme": {
                    "preset_id": "emerald-avionics",
                    "font_display": "Space Grotesk",
                    "font_body": "Inter",
                    "font_mono": "IBM Plex Mono",
                },
            }),
        }

    monkeypatch.setattr(ollama_helpers, "ollama_chat", _fake_ollama_chat)

    h = _DummyHandler("/api/tenants/cascade-telemetry/assist")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/cascade-telemetry/assist",
        {"brand_name": "Cascade Telemetry", "description": "Industrial SCADA and field instrumentation"},
    )
    assert h.status_code == 200
    assert captured["kwargs"]["format_mode"] == "json"
    body = h.json_body
    assert body["ok"] is True
    assert body["source"] == "ollama"
    assert body["requires_review"] is True
    assert body["scrubbed_fields"] == ["footer_label"]

    draft = body["draft"]
    assert draft["identity"]["brand_name"] == "Cascade Telemetry Systems"
    assert draft["identity"]["industry"] == "Industrial Telemetry & SCADA"
    assert draft["identity"]["address"] == "910 Riverfront Way, Bend, OR 97702"
    assert draft["identity"]["phone"] == "+1 (541) 555-0188"
    assert "footer_label" not in draft["identity"]
    assert draft["theme"]["preset_id"] == "emerald-avionics"
    assert draft["theme"]["font_mono"] == "IBM Plex Mono"
    assert not tb.contains_parent_brand(json.dumps(draft))

    # Must NEVER auto-save to db.tenant_brands
    assert db.get_tenant_brand("cascade-telemetry") is None


def test_assist_route_drops_disallowed_preset_and_fonts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    monkeypatch.setattr(
        ollama_helpers,
        "ollama_chat",
        lambda *_a, **_kw: {
            "ok": True,
            "model": "qwen2.5:3b-instruct",
            "content": json.dumps({
                "identity": {"brand_name": "Vertex Field", "domain": "not a valid domain!"},
                "theme": {
                    "preset_id": "nonexistent-preset",
                    "font_display": "Papyrus",
                    "font_body": "Comic Sans",
                    "font_mono": "Courier New",
                },
            }),
        },
    )

    h = _DummyHandler("/api/tenants/vertex-field/assist")
    assert routes_branding.handle_post_branding(h, "/api/tenants/vertex-field/assist", {"brand_name": "Vertex Field"})
    assert h.status_code == 200
    draft = h.json_body["draft"]
    assert "domain" not in draft["identity"]
    assert draft["theme"] == {}


def test_assist_route_returns_503_when_circuit_breaker_open_with_zero_egress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    outbound_calls: list[str] = []

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        outbound_calls.append(str(args))
        raise AssertionError("No external network calls allowed when circuit breaker is open")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(socket, "getaddrinfo", _forbid_network)

    try:
        ollama_helpers._trip_breaker(RuntimeError("local ollama offline"), source="test")
        h = _DummyHandler("/api/tenants/acme-ops/assist")
        assert routes_branding.handle_post_branding(
            h, "/api/tenants/acme-ops/assist", {"brand_name": "Acme Ops"}
        )
        assert h.status_code == 503
        assert h.json_body["ok"] is False
        assert h.json_body["error"] == "ollama_circuit_open"
        assert h.json_body["circuit_open"] is True
        assert h.json_body["degraded"] is True
        assert outbound_calls == []
    finally:
        ollama_helpers.reset_ollama_circuit_breaker()


def test_assist_route_returns_502_on_malformed_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    monkeypatch.setattr(
        ollama_helpers,
        "ollama_chat",
        lambda *_a, **_kw: {"ok": True, "model": "qwen2.5:3b-instruct", "content": "{not valid json"},
    )

    h = _DummyHandler("/api/tenants/acme-ops/assist")
    assert routes_branding.handle_post_branding(h, "/api/tenants/acme-ops/assist", {"brand_name": "Acme Ops"})
    assert h.status_code == 502
    assert h.json_body["ok"] is False
    assert h.json_body["error"] == "malformed_ollama_json"


def test_branding_ui_controls_and_review_flow_wired() -> None:
    html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    js = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    # Panel 1 business fields + Suggest Brand Dossier + inline review banner
    for elem_id in (
        'id="input-industry"',
        'id="input-street-address"',
        'id="input-phone"',
        'id="btn-suggest-dossier"',
        'id="dossier-assist-review"',
        'id="btn-apply-dossier-draft"',
        'id="btn-dismiss-dossier-draft"',
        'id="select-font-mono"',
    ):
        assert elem_id in html, f"branding.html missing {elem_id}"

    for mono_font in ("JetBrains Mono", "IBM Plex Mono", "Fira Code", "Source Code Pro"):
        assert mono_font in html, f"branding.html missing mono font option {mono_font}"

    # JS wiring checks: calls /assist, renders review banner, never auto-saves on assist
    assert "/assist" in js
    assert "requestDossierAssist" in js
    assert "applyDossierDraftToForm" in js
    assert "dismissDossierDraft" in js
    assert "renderDossierAssistReview" in js
