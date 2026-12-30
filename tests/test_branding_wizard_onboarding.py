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
        'id="input-legal-entity"',
        'id="input-street-address"',
        'id="input-phone"',
        'id="input-industry"',
        'id="input-core-services"',
        'id="input-brand-tone"',
        'id="btn-reset-mark"',
        'id="btn-reset-logo"',
        'id="btn-reset-hero_graphic"',
        'id="select-font-mono"',
        'id="toggle-zola-website"',
        'id="step4-templates-summary"',
        'id="step4-templates-enabled-count"',
        'id="btn-open-templates-tab"',
        'id="template-unsaved-indicator"',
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


def test_branding_studio_consolidated_controls_and_collapsed_assistant_markup() -> None:
    import re as _re

    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    branding_ui_js = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    # 1. Header action bar reduced to 3 primary buttons
    header_match = _re.search(
        r'<div id="branding-header-actions"[^>]*>(.*?)</div>',
        branding_html,
        _re.DOTALL,
    )
    assert header_match is not None, "Missing #branding-header-actions container"
    header_button_ids = _re.findall(r'<button[^>]*\bid="([^"]+)"', header_match.group(1))
    assert header_button_ids == [
        "btn-save-kit",
        "btn-publish-subdomain",
        "btn-apply-launchpad",
    ]

    # Secondary utilities live inside #branding-more-menu and More button is visible on desktop
    assert 'id="branding-more-wrap" class="fd-overflow-wrap shrink-0"' in branding_html
    more_match = _re.search(
        r'<div id="branding-more-menu"[^>]*>(.*?)</div>',
        branding_html,
        _re.DOTALL,
    )
    assert more_match is not None, "Missing #branding-more-menu dropdown"
    more_button_ids = _re.findall(r'<button[^>]*\bid="([^"]+)"', more_match.group(1))
    assert more_button_ids == [
        "btn-save-draft",
        "btn-export-kit",
        "btn-export-brand-kit-pdf",
        "btn-reset-draft",
    ]

    # 2. Step 5 deduplicated: only Publish Subdomain + Apply & Open Launchpad
    review_actions_match = _re.search(
        r'<div id="wizard-review-actions"[^>]*>(.*?)</div>',
        branding_html,
        _re.DOTALL,
    )
    assert review_actions_match is not None, "Missing #wizard-review-actions container"
    review_button_ids = _re.findall(r'<button[^>]*\bid="([^"]+)"', review_actions_match.group(1))
    assert review_button_ids == [
        "btn-review-publish-subdomain",
        "btn-review-apply-launchpad",
    ]
    for removed_id in ("btn-review-save-draft", "btn-review-export-kit", "btn-review-save-kit"):
        assert f'id="{removed_id}"' not in branding_html

    # 3. Single Reset to SVG control per asset slot (no duplicate Remove button)
    for slot in ("mark", "logo", "hero_graphic"):
        assert f'id="btn-reset-{slot}"' in branding_html
        assert f'id="btn-remove-{slot}"' not in branding_html
        assert f'data-reset-slot="{slot}"' in branding_html
    assert branding_html.count(">Reset to SVG</button>") == 3
    assert ">Remove / Reset</button>" not in branding_html

    # 4. Step 1 Local AI Dossier Assist box removed; Column 3 AI Assistant collapsed by default
    assert "Local AI Dossier Assist" not in branding_html
    assert 'id="btn-ai-autofill"' not in branding_html
    assert 'id="input-ai-summary"' not in branding_html
    assert 'id="brand-studio-shell" class="fd-brand-shell"' in branding_html
    assert 'id="brand-studio-shell" class="fd-brand-shell has-assistant"' not in branding_html
    assert _re.search(r'<aside id="onboarding-assistant-panel"[^>]*\bhidden\b', branding_html) is not None
    assert _re.search(r'<button id="btn-toggle-assistant"[^>]*aria-expanded="false"', branding_html) is not None
    assert "function runAiAutofill(" not in branding_ui_js


def test_branding_studio_runtime_autosave_isolation_reset_and_assistant_busy() -> None:
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    branding_js_path = (DASHBOARD_DIR / "assets" / "flightdeck-branding.js").resolve()
    branding_ui_path = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").resolve()

    harness = f"""
const fs = require('fs');
const vm = require('vm');

const brandingSrc = fs.readFileSync({json.dumps(str(branding_js_path))}, 'utf8');
const brandingUiSrc = fs.readFileSync({json.dumps(str(branding_ui_path))}, 'utf8');

function makeClassList(el) {{
  const set = new Set();
  return {{
    add(...cls) {{ cls.forEach(c => set.add(c)); el.className = Array.from(set).join(' '); }},
    remove(...cls) {{ cls.forEach(c => set.delete(c)); el.className = Array.from(set).join(' '); }},
    toggle(c, force) {{
      const next = force === undefined ? !set.has(c) : Boolean(force);
      if (next) set.add(c); else set.delete(c);
      el.className = Array.from(set).join(' ');
      return next;
    }},
    contains(c) {{ return set.has(c); }}
  }};
}}

function createEl(tag, id, init) {{
  const listeners = {{}};
  const attrs = {{}};
  const el = {{
    tagName: tag.toUpperCase(),
    id: id || '',
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    textContent: '',
    className: '',
    dataset: {{}},
    style: {{ setProperty(k, v) {{ this[k] = v; }} }},
    children: [],
    options: [],
    scrollTop: 0,
    scrollHeight: 0,
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    removeAttribute(k) {{ delete attrs[k]; }},
    hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    addEventListener(type, fn) {{ (listeners[type] = listeners[type] || []).push(fn); }},
    dispatch(type, extra) {{
      const ev = Object.assign({{ type, target: el, preventDefault() {{}} }}, extra || {{}});
      (listeners[type] || []).forEach(fn => fn(ev));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{}},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  if (init) Object.assign(el, init);
  return el;
}}

function flushMicrotasks() {{
  return new Promise(r => setImmediate(r)).then(() => new Promise(r => setImmediate(r)));
}}

async function run() {{
  const byId = {{}};
  const add = (tag, id, init) => (byId[id] = createEl(tag, id, init));

  add('div', 'brand-studio-shell');
  add('aside', 'onboarding-assistant-panel', {{ hidden: true }});
  add('button', 'btn-toggle-assistant');
  add('button', 'btn-close-assistant');
  add('button', 'btn-clear-assistant');
  add('select', 'saved-tenants-select', {{ value: '' }});
  add('button', 'btn-save-kit', {{ textContent: 'Save Brand Kit' }});
  add('button', 'btn-publish-subdomain', {{ textContent: 'Publish Subdomain' }});
  add('button', 'btn-review-publish-subdomain', {{ textContent: 'Publish Subdomain' }});
  add('button', 'btn-apply-launchpad', {{ textContent: 'Apply & Open Launchpad' }});
  add('button', 'btn-review-apply-launchpad', {{ textContent: 'Apply & Open Launchpad' }});
  add('div', 'brand-status-banner', {{ hidden: true }});
  add('span', 'brand-unsaved-badge', {{ hidden: true }});
  add('span', 'subdomain-publish-pill');
  add('span', 'subdomain-publish-pill-text');
  add('a', 'subdomain-live-link');

  add('input', 'input-brand-name', {{ value: 'Apex Field Systems' }});
  add('input', 'input-slug', {{ value: 'apex-field' }});
  add('input', 'input-workspace-title', {{ value: 'OPERATIONS COMMAND' }});
  add('input', 'input-domain', {{ value: 'ops.apexfield.example' }});
  add('input', 'input-tagline', {{ value: 'Deterministic Field Engineering' }});
  add('input', 'input-footer-label', {{ value: 'Apex Field Systems · Private Workspace' }});
  add('input', 'input-support-label', {{ value: 'noc@apexfield.example' }});
  add('select', 'select-isolation-mode', {{ value: 'STANDARD' }});

  add('input', 'upload-mark', {{ value: 'custom.svg' }});
  add('button', 'btn-reset-mark', {{ textContent: 'Reset to SVG' }});
  add('span', 'asset-status-mark', {{ textContent: 'Custom mark uploaded' }});
  add('input', 'toggle-gen-consent', {{ type: 'checkbox', checked: false }});
  add('button', 'btn-gen-draft', {{ textContent: 'Generate Draft' }});
  add('span', 'gen-consent-pill');
  add('p', 'gen-policy-notice');

  add('span', 'assistant-isolation-badge');
  add('div', 'assistant-isolated-notice', {{ hidden: true }});
  add('input', 'toggle-assist-gemini', {{ type: 'checkbox', checked: false }});
  add('input', 'input-assist-url', {{ value: '' }});
  add('button', 'btn-assist-scrape', {{ textContent: 'Scrape' }});
  add('textarea', 'input-assist-prompt', {{ value: '' }});
  add('button', 'btn-assist-send', {{ textContent: 'Send →' }});
  add('span', 'assistant-status-text', {{ textContent: 'Proposals require explicit approval' }});
  add('div', 'assistant-messages');
  add('span', 'pv-status-badge');

  const apiCalls = [];
  let failSave = false;
  let pendingAssistResolve = null;

  const storage = {{}};
  const makeStorage = () => ({{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
    setItem(k, v) {{ storage[k] = String(v); }},
    removeItem(k) {{ delete storage[k]; }}
  }});

  const ctx = {{
    console,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    Promise,
    Date,
    Math,
    JSON,
    encodeURIComponent,
    decodeURIComponent,
    localStorage: makeStorage(),
    sessionStorage: makeStorage(),
    document: {{
      readyState: 'complete',
      body: {{ dataset: {{ brandingStudio: 'true' }}, appendChild() {{}} }},
      documentElement: {{ dataset: {{}}, style: {{ setProperty() {{}} }} }},
      getElementById(id) {{ return byId[id] || null; }},
      createElement(tag) {{ return createEl(tag, ''); }},
      querySelector() {{ return null; }},
      querySelectorAll() {{ return []; }},
      addEventListener() {{}}
    }},
    window: {{
      location: {{ pathname: '/branding.html', href: 'http://localhost/branding.html', search: '', hash: '' }},
      addEventListener() {{}},
      FlightDeckCore: {{
        apiFetch(url, opts) {{
          const method = (opts && opts.method) || 'GET';
          const body = opts && opts.body ? JSON.parse(opts.body) : null;
          apiCalls.push({{ url, method, body }});
          if (url.endsWith('/onboarding/assist') || url.endsWith('/onboarding/scrape')) {{
            return new Promise(resolve => {{ pendingAssistResolve = resolve; }});
          }}
          if (url.endsWith('/brand') && method === 'POST') {{
            if (failSave) {{
              return Promise.resolve({{ ok: false, status: 422, data: {{ message: 'Validation failed' }} }});
            }}
            return Promise.resolve({{
              ok: true,
              status: 200,
              data: {{
                brand_kit: {{
                  slug: body.slug,
                  identity: body.identity,
                  theme: body.theme,
                  visuals: body.visuals || {{}},
                  tokens: {{}}
                }}
              }}
            }});
          }}
          if (url.endsWith('/assets') && method === 'POST') {{
            return Promise.resolve({{ ok: true, status: 200, data: {{ asset: {{ removed: true }} }} }});
          }}
          if (url.endsWith('/brand/publish') && method === 'POST') {{
            return Promise.resolve({{
              ok: true,
              status: 200,
              data: {{
                status: 'published',
                subdomain_slug: 'apex-field',
                subdomain_url: 'https://apex-field.fieldit.app',
                sha256: 'abcdef1234567890'
              }}
            }});
          }}
          if (url.endsWith('/generative/consent') && method === 'POST') {{
            return Promise.resolve({{ ok: true, status: 200, data: {{ consent: {{ cloud_egress_consent: Boolean(body.cloud_egress_consent) }} }} }});
          }}
          return Promise.resolve({{ ok: true, status: 200, data: {{}} }});
        }}
      }}
    }}
  }};
  ctx.window.document = ctx.document;
  ctx.window.localStorage = ctx.localStorage;
  ctx.window.sessionStorage = ctx.sessionStorage;
  ctx.apiFetch = ctx.window.FlightDeckCore.apiFetch;
  ctx.window.apiFetch = ctx.apiFetch;
  ctx.self = ctx.window;

  vm.createContext(ctx);
  vm.runInContext(brandingSrc, ctx);
  vm.runInContext(brandingUiSrc, ctx);
  await flushMicrotasks();

  // 1. Assistant starts collapsed by default
  const initialAssistant = {{
    panelHidden: byId['onboarding-assistant-panel'].hidden,
    shellHasClass: byId['brand-studio-shell'].classList.contains('has-assistant'),
    toggleExpanded: byId['btn-toggle-assistant'].getAttribute('aria-expanded')
  }};
  byId['btn-toggle-assistant'].click();
  const openedAssistant = {{
    panelHidden: byId['onboarding-assistant-panel'].hidden,
    shellHasClass: byId['brand-studio-shell'].classList.contains('has-assistant'),
    toggleExpanded: byId['btn-toggle-assistant'].getAttribute('aria-expanded')
  }};

  // 2. CLIENT-ISOLATED locks Gemini chat AND Step 2 generative consent + Generate Draft button
  byId['toggle-gen-consent'].checked = true;
  byId['toggle-gen-consent'].dispatch('change');
  await flushMicrotasks();
  const standardConsent = {{
    checked: byId['toggle-gen-consent'].checked,
    disabled: byId['toggle-gen-consent'].disabled,
    genBtnDisabled: byId['btn-gen-draft'].disabled
  }};

  byId['toggle-assist-gemini'].checked = true;
  byId['select-isolation-mode'].value = 'CLIENT-ISOLATED';
  byId['select-isolation-mode'].dispatch('change');
  await flushMicrotasks();
  const isolatedState = {{
    geminiChecked: byId['toggle-assist-gemini'].checked,
    geminiDisabled: byId['toggle-assist-gemini'].disabled,
    genConsentChecked: byId['toggle-gen-consent'].checked,
    genConsentDisabled: byId['toggle-gen-consent'].disabled,
    genBtnDisabled: byId['btn-gen-draft'].disabled,
    urlDisabled: byId['input-assist-url'].disabled,
    scrapeDisabled: byId['btn-assist-scrape'].disabled
  }};

  // Switch back to STANDARD for assistant busy & publish checks
  byId['select-isolation-mode'].value = 'STANDARD';
  byId['select-isolation-mode'].dispatch('change');
  await flushMicrotasks();

  // 3. Reset to SVG clears local state without immediate server delete, then Save Brand Kit removes persisted asset
  apiCalls.length = 0;
  byId['btn-reset-mark'].click();
  await flushMicrotasks();
  const callsAfterResetClick = apiCalls.map(c => c.method + ' ' + c.url);
  byId['btn-save-kit'].click();
  await flushMicrotasks();
  const callsAfterSave = apiCalls.map(c => ({{ method: c.method, url: c.url, body: c.body }}));

  // 4. publishSubdomain() auto-saves dirty edits first and publishes saved state
  apiCalls.length = 0;
  byId['input-brand-name'].value = 'Apex Updated Ops';
  byId['input-brand-name'].dispatch('input');
  byId['btn-publish-subdomain'].click();
  await flushMicrotasks();
  const publishDirtyCalls = apiCalls.map(c => c.method + ' ' + c.url);

  // 5. publishSubdomain() aborts if saveBrandKit() fails
  apiCalls.length = 0;
  failSave = true;
  byId['input-brand-name'].value = 'Apex Failing Save';
  byId['input-brand-name'].dispatch('input');
  byId['btn-publish-subdomain'].click();
  await flushMicrotasks();
  const publishAbortCalls = apiCalls.map(c => c.method + ' ' + c.url);
  failSave = false;

  // 6. sendAssistantRequest() disables all 4 controls with aria-busy="true" while busy and restores in finally
  byId['input-assist-prompt'].value = 'Sharpen tagline';
  byId['btn-assist-send'].click();
  const duringBusy = {{
    sendDisabled: byId['btn-assist-send'].disabled,
    sendAriaBusy: byId['btn-assist-send'].getAttribute('aria-busy'),
    sendLabel: byId['btn-assist-send'].textContent,
    scrapeDisabled: byId['btn-assist-scrape'].disabled,
    scrapeAriaBusy: byId['btn-assist-scrape'].getAttribute('aria-busy'),
    promptDisabled: byId['input-assist-prompt'].disabled,
    promptAriaBusy: byId['input-assist-prompt'].getAttribute('aria-busy'),
    urlDisabled: byId['input-assist-url'].disabled,
    urlAriaBusy: byId['input-assist-url'].getAttribute('aria-busy')
  }};

  pendingAssistResolve({{ ok: true, status: 200, data: {{ reply: 'Draft ready', provider: 'ollama', proposed_diff: [] }} }});
  await flushMicrotasks();
  const afterBusy = {{
    sendDisabled: byId['btn-assist-send'].disabled,
    sendAriaBusy: byId['btn-assist-send'].getAttribute('aria-busy'),
    sendLabel: byId['btn-assist-send'].textContent,
    scrapeDisabled: byId['btn-assist-scrape'].disabled,
    scrapeAriaBusy: byId['btn-assist-scrape'].getAttribute('aria-busy'),
    promptDisabled: byId['input-assist-prompt'].disabled,
    promptAriaBusy: byId['input-assist-prompt'].getAttribute('aria-busy'),
    urlDisabled: byId['input-assist-url'].disabled,
    urlAriaBusy: byId['input-assist-url'].getAttribute('aria-busy')
  }};

  console.log(JSON.stringify({{
    initialAssistant,
    openedAssistant,
    standardConsent,
    isolatedState,
    callsAfterResetClick,
    callsAfterSave,
    publishDirtyCalls,
    publishAbortCalls,
    duringBusy,
    afterBusy
  }}));
}}

run().catch(err => {{ console.error(err); process.exit(1); }});
"""
    res = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node harness failed: {res.stderr or res.stdout}"
    out = json.loads(res.stdout.strip().splitlines()[-1])

    # 1. Collapsed by default, toggles open on click
    assert out["initialAssistant"] == {
        "panelHidden": True,
        "shellHasClass": False,
        "toggleExpanded": "false",
    }
    assert out["openedAssistant"] == {
        "panelHidden": False,
        "shellHasClass": True,
        "toggleExpanded": "true",
    }

    # 2. CLIENT-ISOLATED disables Gemini AND Step 2 generative consent/draft button
    assert out["standardConsent"] == {"checked": True, "disabled": False, "genBtnDisabled": False}
    assert out["isolatedState"] == {
        "geminiChecked": False,
        "geminiDisabled": True,
        "genConsentChecked": False,
        "genConsentDisabled": True,
        "genBtnDisabled": True,
        "urlDisabled": True,
        "scrapeDisabled": True,
    }

    # 3. Reset to SVG does not immediately DELETE on server; Save Brand Kit persists removal
    assert not any("/assets" in call for call in out["callsAfterResetClick"])
    asset_remove_calls = [
        c for c in out["callsAfterSave"]
        if c["method"] == "POST" and c["url"].endswith("/assets") and (c["body"] or {}).get("action") == "remove"
    ]
    assert len(asset_remove_calls) == 1
    assert asset_remove_calls[0]["body"]["slot"] == "mark"

    # 4. publishSubdomain() saves dirty edits before publishing
    brand_save_idx = out["publishDirtyCalls"].index("POST /api/tenants/apex-field/brand")
    publish_idx = out["publishDirtyCalls"].index("POST /api/tenants/apex-field/brand/publish")
    assert brand_save_idx < publish_idx

    # 5. publishSubdomain() aborts publish when saveBrandKit() fails
    assert "POST /api/tenants/apex-field/brand" in out["publishAbortCalls"]
    assert "POST /api/tenants/apex-field/brand/publish" not in out["publishAbortCalls"]

    # 6. sendAssistantRequest() disables inputs + aria-busy="true" while busy and restores in finally
    assert out["duringBusy"] == {
        "sendDisabled": True,
        "sendAriaBusy": "true",
        "sendLabel": "Sending…",
        "scrapeDisabled": True,
        "scrapeAriaBusy": "true",
        "promptDisabled": True,
        "promptAriaBusy": "true",
        "urlDisabled": True,
        "urlAriaBusy": "true",
    }
    assert out["afterBusy"] == {
        "sendDisabled": False,
        "sendAriaBusy": None,
        "sendLabel": "Send →",
        "scrapeDisabled": False,
        "scrapeAriaBusy": None,
        "promptDisabled": False,
        "promptAriaBusy": None,
        "urlDisabled": False,
        "urlAriaBusy": None,
    }


def test_unified_5_step_wizard_tabs_and_single_site_surface() -> None:
    import re as _re

    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    branding_ui_js = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    # 1. Exactly 5 numbered wizard steps with unique badges 1..5 and zero duplicate 4. or 5. prefixes
    tablist_match = _re.search(
        r'<div class="fd-brand-tabs fd-step-progress"[^>]*>(.*?)</div>',
        branding_html,
        _re.DOTALL,
    )
    assert tablist_match is not None, "Missing wizard tablist"
    tablist_html = tablist_match.group(1)

    step_tabs = _re.findall(
        r'<button[^>]*\bid="(tab-[^"]+)"[^>]*data-step="(\d+)"[^>]*>(.*?)</button>',
        tablist_html,
        _re.DOTALL,
    )
    assert [(tid, step) for tid, step, _ in step_tabs] == [
        ("tab-identity", "1"),
        ("tab-visuals", "2"),
        ("tab-theme", "3"),
        ("tab-schemas", "4"),
        ("tab-review", "5"),
    ]
    step_titles = [
        _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", body)).strip()
        for _, _, body in step_tabs
    ]
    assert step_titles == [
        "1 1. Business Profile",
        "2 2. Brand Kit &amp; Logos",
        "3 3. Theme &amp; Typography",
        "4 4. Website &amp; Schemas",
        "5 5. Review &amp; Publish",
    ]
    # Zero duplicate 4. or 5. prefixes anywhere inside the tablist
    assert len(_re.findall(r"\b4\.\s", tablist_html)) == 1
    assert len(_re.findall(r"\b5\.\s", tablist_html)) == 1

    # 2. Duplicate tab-website, panel-website, and toggle-site-enabled are removed
    for removed_id in ('id="tab-website"', 'id="panel-website"', 'id="toggle-site-enabled"'):
        assert removed_id not in branding_html

    # 3. tab-templates is an unnumbered secondary utility tab ("Templates & PDF Preview")
    tpl_tab_match = _re.search(
        r'<button[^>]*\bid="tab-templates"[^>]*>(.*?)</button>',
        tablist_html,
        _re.DOTALL,
    )
    assert tpl_tab_match is not None, "Missing #tab-templates"
    tpl_label = _re.sub(r"\s+", " ", _re.sub(r"<[^>]+>", " ", tpl_tab_match.group(1))).strip()
    assert tpl_label == "Templates &amp; PDF Preview"
    assert not _re.match(r"^\d+\.", tpl_label)

    # 4. Unified Zola controls live inside #panel-schemas under #zola-site-fields
    schemas_match = _re.search(
        r'<div id="panel-schemas"[^>]*>(.*?)<!-- STEP 5: REVIEW',
        branding_html,
        _re.DOTALL,
    )
    assert schemas_match is not None, "Missing #panel-schemas"
    schemas_html = schemas_match.group(1)
    assert 'id="toggle-zola-website"' in schemas_html
    assert 'id="zola-site-fields"' in schemas_html
    zola_fields_html = schemas_html.split('id="zola-site-fields"', 1)[1]
    for required_id in (
        'id="input-zola-site-title"',
        'id="input-site-base-url"',
        'id="input-zola-site-description"',
        'id="input-site-contact-email"',
        'id="input-site-index-body"',
        'id="site-subtab-services"',
        'id="site-subtab-contact"',
        'id="site-subtab-terms"',
        'id="site-page-panel-services"',
        'id="site-page-panel-contact"',
        'id="site-page-panel-terms"',
        'id="btn-build-site"',
        'id="site-build-result"',
        'id="site-preview-link"',
    ):
        assert required_id in zola_fields_html, f"Missing {required_id} inside #zola-site-fields"

    # 5. Dead buildTenantSite() and split state.website removed; zero .innerHTML
    assert "buildTenantSite" not in branding_ui_js
    assert "state.website" not in branding_ui_js
    assert ".innerHTML" not in branding_ui_js


def test_unified_site_state_runtime_toggle_build_and_templates_tab() -> None:
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    branding_js_path = (DASHBOARD_DIR / "assets" / "flightdeck-branding.js").resolve()
    branding_ui_path = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").resolve()

    harness = f"""
const fs = require('fs');
const vm = require('vm');

const brandingSrc = fs.readFileSync({json.dumps(str(branding_js_path))}, 'utf8');
const brandingUiSrc = fs.readFileSync({json.dumps(str(branding_ui_path))}, 'utf8');

function makeClassList(el) {{
  const set = new Set();
  return {{
    add(...cls) {{ cls.forEach(c => set.add(c)); el.className = Array.from(set).join(' '); }},
    remove(...cls) {{ cls.forEach(c => set.delete(c)); el.className = Array.from(set).join(' '); }},
    toggle(c, force) {{
      const next = force === undefined ? !set.has(c) : Boolean(force);
      if (next) set.add(c); else set.delete(c);
      el.className = Array.from(set).join(' ');
      return next;
    }},
    contains(c) {{ return set.has(c); }}
  }};
}}

function createEl(tag, id, init) {{
  const listeners = {{}};
  const attrs = {{}};
  const el = {{
    tagName: tag.toUpperCase(),
    id: id || '',
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    textContent: '',
    className: '',
    dataset: {{}},
    style: {{ setProperty(k, v) {{ this[k] = v; }} }},
    children: [],
    options: [],
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    removeAttribute(k) {{ delete attrs[k]; }},
    hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    addEventListener(type, fn) {{ (listeners[type] = listeners[type] || []).push(fn); }},
    dispatch(type, extra) {{
      const ev = Object.assign({{ type, target: el, preventDefault() {{}} }}, extra || {{}});
      (listeners[type] || []).forEach(fn => fn(ev));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{}},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  if (init) Object.assign(el, init);
  return el;
}}

function flushMicrotasks() {{
  return new Promise(r => setImmediate(r)).then(() => new Promise(r => setImmediate(r)));
}}

async function run() {{
  const byId = {{}};
  const add = (tag, id, init) => (byId[id] = createEl(tag, id, init));

  // Wizard tabs & panels
  const stepTabs = [
    add('button', 'tab-identity', {{ dataset: {{ tab: 'identity', step: '1' }} }}),
    add('button', 'tab-visuals', {{ dataset: {{ tab: 'visuals', step: '2' }} }}),
    add('button', 'tab-theme', {{ dataset: {{ tab: 'theme', step: '3' }} }}),
    add('button', 'tab-schemas', {{ dataset: {{ tab: 'schemas', step: '4' }} }}),
    add('button', 'tab-review', {{ dataset: {{ tab: 'review', step: '5' }} }})
  ];
  const templatesTab = add('button', 'tab-templates', {{ dataset: {{ tab: 'templates' }} }});
  const stepPanels = [
    add('div', 'panel-identity', {{ dataset: {{ stepPanel: '1' }}, hidden: false }}),
    add('div', 'panel-visuals', {{ dataset: {{ stepPanel: '2' }}, hidden: true }}),
    add('div', 'panel-theme', {{ dataset: {{ stepPanel: '3' }}, hidden: true }}),
    add('div', 'panel-schemas', {{ dataset: {{ stepPanel: '4' }}, hidden: true }}),
    add('div', 'panel-review', {{ dataset: {{ stepPanel: '5' }}, hidden: true }})
  ];
  const templatesPanel = add('div', 'panel-templates', {{ hidden: true }});

  // Identity + Theme required inputs
  add('select', 'saved-tenants-select', {{ value: '' }});
  add('input', 'input-brand-name', {{ value: 'Apex Field Systems' }});
  add('input', 'input-slug', {{ value: 'apex-field' }});
  add('input', 'input-workspace-title', {{ value: 'OPERATIONS COMMAND' }});
  add('input', 'input-domain', {{ value: 'ops.apexfield.example' }});
  add('input', 'input-tagline', {{ value: 'Deterministic Field Engineering' }});
  add('input', 'input-footer-label', {{ value: 'Apex Field Systems · Private Workspace' }});
  add('input', 'input-support-label', {{ value: 'noc@apexfield.example' }});
  add('input', 'hex-primary', {{ value: '#38BDF8' }});
  add('input', 'hex-secondary', {{ value: '#818CF8' }});
  add('input', 'hex-canvas', {{ value: '#0B0D14' }});
  add('input', 'hex-surface', {{ value: '#111827' }});

  // Unified Step 4 Zola controls
  add('input', 'toggle-zola-website', {{ type: 'checkbox', checked: false }});
  add('div', 'zola-site-fields', {{ hidden: true }});
  add('span', 'site-enabled-pill', {{ textContent: 'DISABLED' }});
  add('span', 'site-subdomain-hint', {{ textContent: 'https://apex-field.fieldit.app/site/' }});
  add('input', 'input-zola-site-title', {{ value: 'Apex Field Systems Portal' }});
  add('input', 'input-site-base-url', {{ value: 'https://ops.apexfield.example' }});
  add('input', 'input-zola-site-description', {{ value: '24/7 field operations portal' }});
  add('input', 'input-site-contact-email', {{ value: 'noc@apexfield.example' }});
  add('textarea', 'input-site-index-body', {{ value: '# Apex Field Systems\\n\\nTelemetry & Dispatch.' }});
  add('button', 'btn-build-site', {{ textContent: 'Build & Publish Site' }});
  add('div', 'site-build-result', {{ hidden: true }});
  add('span', 'site-build-summary');
  add('a', 'site-preview-link');
  add('div', 'site-build-meta');
  add('div', 'brand-status-banner', {{ hidden: true }});

  const apiCalls = [];
  const storage = {{}};
  const makeStorage = () => ({{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
    setItem(k, v) {{ storage[k] = String(v); }},
    removeItem(k) {{ delete storage[k]; }}
  }});

  const ctx = {{
    console,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    Promise,
    Date,
    Math,
    JSON,
    encodeURIComponent,
    decodeURIComponent,
    localStorage: makeStorage(),
    sessionStorage: makeStorage(),
    document: {{
      readyState: 'complete',
      body: {{ dataset: {{ brandingStudio: 'true' }}, appendChild() {{}} }},
      documentElement: {{ dataset: {{}}, style: {{ setProperty() {{}} }} }},
      getElementById(id) {{ return byId[id] || null; }},
      createElement(tag) {{ return createEl(tag, ''); }},
      querySelector() {{ return null; }},
      querySelectorAll(sel) {{
        if (sel === '.fd-brand-tab[data-step]') return stepTabs;
        if (sel === '.fd-brand-tab[data-tab]') return stepTabs.concat([templatesTab]);
        if (sel === '[data-step-panel]') return stepPanels;
        return [];
      }},
      addEventListener() {{}}
    }},
    window: {{
      location: {{ pathname: '/branding.html', href: 'http://localhost/branding.html', search: '', hash: '' }},
      addEventListener() {{}},
      FlightDeckCore: {{
        apiFetch(url, opts) {{
          const method = (opts && opts.method) || 'GET';
          const body = opts && opts.body ? JSON.parse(opts.body) : null;
          apiCalls.push({{ url, method, body }});
          if (url.endsWith('/brand') && method === 'POST') {{
            return Promise.resolve({{
              ok: true,
              status: 200,
              data: {{
                brand_kit: {{
                  slug: body.slug,
                  identity: body.identity,
                  theme: body.theme,
                  visuals: body.visuals || {{}},
                  site: body.site,
                  website: body.website,
                  tokens: {{}}
                }}
              }}
            }});
          }}
          if (url.endsWith('/site/build') && method === 'POST') {{
            return Promise.resolve({{
              ok: true,
              status: 200,
              data: {{
                zola_version: '0.23.6',
                manifest_sha256: '0123456789abcdef0123456789abcdef',
                file_count: 6,
                pages: ['/', '/services/', '/contact/', '/terms/'],
                published: {{ site_published: true }},
                preview_url: 'https://apex-field.fieldit.app/site/'
              }}
            }});
          }}
          return Promise.resolve({{ ok: true, status: 200, data: {{}} }});
        }}
      }}
    }}
  }};
  ctx.window.document = ctx.document;
  ctx.window.localStorage = ctx.localStorage;
  ctx.window.sessionStorage = ctx.sessionStorage;
  ctx.apiFetch = ctx.window.FlightDeckCore.apiFetch;
  ctx.window.apiFetch = ctx.apiFetch;
  ctx.self = ctx.window;

  vm.createContext(ctx);
  vm.runInContext(brandingSrc, ctx);
  vm.runInContext(brandingUiSrc, ctx);
  await flushMicrotasks();

  const beforeToggle = {{
    fieldsHidden: byId['zola-site-fields'].hidden,
    pillText: byId['site-enabled-pill'].textContent
  }};

  // Enable #toggle-zola-website in Step 4 and immediately click Build & Publish Site
  byId['toggle-zola-website'].checked = true;
  byId['toggle-zola-website'].dispatch('change');
  byId['input-zola-site-title'].value = 'Apex Field Systems Portal';
  byId['input-site-base-url'].value = 'https://ops.apexfield.example';
  byId['input-zola-site-description'].value = '24/7 field operations portal';
  byId['input-site-contact-email'].value = 'noc@apexfield.example';
  byId['input-site-index-body'].value = '# Apex Field Systems\\n\\nTelemetry & Dispatch.';

  const afterToggle = {{
    fieldsHidden: byId['zola-site-fields'].hidden,
    pillText: byId['site-enabled-pill'].textContent
  }};

  apiCalls.length = 0;
  byId['btn-build-site'].click();
  await flushMicrotasks();

  const brandSaveCall = apiCalls.find(c => c.method === 'POST' && c.url.endsWith('/brand'));
  const siteBuildCall = apiCalls.find(c => c.method === 'POST' && c.url.endsWith('/site/build'));

  // Switch to unnumbered Templates utility tab, then return to Step 4
  byId['tab-templates'].click();
  const onTemplates = {{
    templatesHidden: byId['panel-templates'].hidden,
    schemasHidden: byId['panel-schemas'].hidden,
    templatesActive: byId['tab-templates'].classList.contains('is-active')
  }};
  byId['tab-schemas'].click();
  const backToStep4 = {{
    templatesHidden: byId['panel-templates'].hidden,
    schemasHidden: byId['panel-schemas'].hidden,
    templatesActive: byId['tab-templates'].classList.contains('is-active')
  }};

  console.log(JSON.stringify({{
    beforeToggle,
    afterToggle,
    brandSaveBody: brandSaveCall ? brandSaveCall.body : null,
    siteBuildUrl: siteBuildCall ? siteBuildCall.url : null,
    siteBuildBody: siteBuildCall ? siteBuildCall.body : null,
    resultHidden: byId['site-build-result'].hidden,
    onTemplates,
    backToStep4
  }}));
}}

run().catch(err => {{ console.error(err); process.exit(1); }});
"""
    res = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node harness failed: {res.stderr or res.stdout}"
    out = json.loads(res.stdout.strip().splitlines()[-1])

    assert out["beforeToggle"] == {"fieldsHidden": True, "pillText": "DISABLED"}
    assert out["afterToggle"] == {"fieldsHidden": False, "pillText": "ENABLED"}

    # Build & Publish Site succeeds on first click after toggling #toggle-zola-website
    assert out["siteBuildUrl"] == "/api/tenants/apex-field/site/build"
    assert out["siteBuildBody"]["publish"] is True
    assert out["siteBuildBody"]["site"]["enabled"] is True
    assert out["siteBuildBody"]["site"]["contact_email"] == "noc@apexfield.example"
    assert out["resultHidden"] is False

    # buildRequestPayload() emits agreeing site and website objects
    saved = out["brandSaveBody"]
    assert saved["site"]["enabled"] is True
    assert saved["website"]["enabled"] is True
    assert saved["website"]["website_enabled"] is True
    assert saved["site"]["title"] == saved["website"]["site_title"] == "Apex Field Systems Portal"
    assert saved["site"]["description"] == saved["website"]["site_description"] == "24/7 field operations portal"
    assert saved["site"]["base_url"] == saved["website"]["base_url"] == "https://ops.apexfield.example"
    assert saved["site"]["contact_email"] == saved["website"]["contact_email"] == "noc@apexfield.example"

    # Templates utility tab opens and cleanly hides when returning to Step 4
    assert out["onTemplates"] == {"templatesHidden": False, "schemasHidden": True, "templatesActive": True}
    assert out["backToStep4"] == {"templatesHidden": True, "schemasHidden": False, "templatesActive": False}


def test_backend_reconciles_conflicting_site_and_website_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    # 1. Both keys present with conflicting values -> canonical `site` wins and reconciles `website`
    payload_enable = {
        "slug": "harbor-grid",
        "identity": {
            "brand_name": "Harbor Grid Systems",
            "workspace_title": "HARBOR COMMAND",
            "tagline": "Coastal Telemetry & Field Dispatch",
            "domain": "ops.harborgrid.example",
            "footer_label": "Harbor Grid Systems · Private Workspace",
            "support_label": "ops@harborgrid.example",
        },
        "site": {
            "enabled": True,
            "title": "Harbor Grid Portal",
            "description": "Canonical site description",
            "base_url": "https://portal.harborgrid.example",
            "contact_email": "noc@harborgrid.example",
            "index_body": "# Harbor Grid\n\nLive operations portal.",
        },
        "website": {
            "enabled": False,
            "website_enabled": False,
            "site_title": "Stale Legacy Title",
            "site_description": "Stale legacy description",
            "base_url": "https://stale.harborgrid.example",
            "contact_email": "stale@harborgrid.example",
        },
    }
    h1 = _DummyHandler("/api/tenants/harbor-grid/brand")
    assert routes_branding.handle_post_branding(h1, "/api/tenants/harbor-grid/brand", payload_enable) is True
    assert h1.status_code == 200
    kit1 = h1.json_body["brand_kit"]
    assert kit1["site"]["enabled"] is True
    assert kit1["website"]["enabled"] is True
    assert kit1["website"]["website_enabled"] is True
    assert kit1["website_enabled"] is True
    assert kit1["site"]["title"] == kit1["website"]["site_title"] == kit1["site_title"] == "Harbor Grid Portal"
    assert (
        kit1["site"]["description"]
        == kit1["website"]["site_description"]
        == kit1["website"]["description"]
        == kit1["site_description"]
        == "Canonical site description"
    )
    assert kit1["site"]["base_url"] == kit1["website"]["base_url"] == kit1["base_url"] == "https://portal.harborgrid.example"
    assert kit1["site"]["contact_email"] == kit1["website"]["contact_email"] == "noc@harborgrid.example"

    # 2. Disabling via `site.enabled = False` overrides stale `website.enabled = True`
    payload_disable = dict(payload_enable)
    payload_disable["site"] = dict(payload_enable["site"], enabled=False)
    payload_disable["website"] = dict(payload_enable["website"], enabled=True, website_enabled=True)
    h2 = _DummyHandler("/api/tenants/harbor-grid/brand")
    assert routes_branding.handle_post_branding(h2, "/api/tenants/harbor-grid/brand", payload_disable) is True
    assert h2.status_code == 200
    kit2 = h2.json_body["brand_kit"]
    assert kit2["site"]["enabled"] is False
    assert kit2["website"]["enabled"] is False
    assert kit2["website"]["website_enabled"] is False
    assert kit2["website_enabled"] is False


def test_step5_render_review_summary_dedup_and_isolation_pill() -> None:
    import re as _re
    import shutil
    import subprocess

    branding_ui_path = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").resolve()
    branding_js_path = (DASHBOARD_DIR / "assets" / "flightdeck-branding.js").resolve()
    branding_ui_js = branding_ui_path.read_text(encoding="utf-8")

    # 1. Exactly one renderReviewSummary declaration and zero .innerHTML writes
    decls = _re.findall(r"\bfunction\s+renderReviewSummary\b", branding_ui_js)
    assert len(decls) == 1, f"Expected exactly 1 renderReviewSummary declaration, found {len(decls)}"
    assert ".innerHTML" not in branding_ui_js
    assert "review-summary-grid" not in branding_ui_js

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")

    harness = f"""
const fs = require('fs');
const vm = require('vm');

const brandingSrc = fs.readFileSync({json.dumps(str(branding_js_path))}, 'utf8');
const brandingUiSrc = fs.readFileSync({json.dumps(str(branding_ui_path))}, 'utf8');

function makeClassList(el) {{
  const set = new Set();
  return {{
    add(...cls) {{ cls.forEach(c => set.add(c)); el.className = Array.from(set).join(' '); }},
    remove(...cls) {{ cls.forEach(c => set.delete(c)); el.className = Array.from(set).join(' '); }},
    toggle(c, force) {{
      const next = force === undefined ? !set.has(c) : Boolean(force);
      if (next) set.add(c); else set.delete(c);
      el.className = Array.from(set).join(' ');
      return next;
    }},
    contains(c) {{ return set.has(c); }}
  }};
}}

function createEl(tag, id, init) {{
  const listeners = {{}};
  const attrs = {{}};
  let _text = '';
  const el = {{
    tagName: tag.toUpperCase(),
    id: id || '',
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    className: '',
    dataset: {{}},
    style: {{ setProperty(k, v) {{ this[k] = v; }} }},
    children: [],
    options: [],
    get textContent() {{
      if (this.children.length === 0) return _text;
      return this.children.map(c => c.textContent).join(' ');
    }},
    set textContent(v) {{
      _text = String(v);
      this.children = [];
    }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
    removeAttribute(k) {{ delete attrs[k]; }},
    hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    addEventListener(type, fn) {{ (listeners[type] = listeners[type] || []).push(fn); }},
    dispatch(type, extra) {{
      const ev = Object.assign({{ type, target: el, preventDefault() {{}} }}, extra || {{}});
      (listeners[type] || []).forEach(fn => fn(ev));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{}},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  if (init) Object.assign(el, init);
  return el;
}}

function flushMicrotasks() {{
  return new Promise(r => setImmediate(r)).then(() => new Promise(r => setImmediate(r)));
}}

function buildHarness(minimalFB) {{
  const byId = {{}};
  const add = (tag, id, init) => (byId[id] = createEl(tag, id, init));

  const stepTabs = [
    add('button', 'tab-identity', {{ dataset: {{ tab: 'identity', step: '1' }} }}),
    add('button', 'tab-visuals', {{ dataset: {{ tab: 'visuals', step: '2' }} }}),
    add('button', 'tab-theme', {{ dataset: {{ tab: 'theme', step: '3' }} }}),
    add('button', 'tab-schemas', {{ dataset: {{ tab: 'schemas', step: '4' }} }}),
    add('button', 'tab-review', {{ dataset: {{ tab: 'review', step: '5' }} }})
  ];
  const stepPanels = [
    add('div', 'panel-identity', {{ dataset: {{ stepPanel: '1' }}, hidden: false }}),
    add('div', 'panel-visuals', {{ dataset: {{ stepPanel: '2' }}, hidden: true }}),
    add('div', 'panel-theme', {{ dataset: {{ stepPanel: '3' }}, hidden: true }}),
    add('div', 'panel-schemas', {{ dataset: {{ stepPanel: '4' }}, hidden: true }}),
    add('div', 'panel-review', {{ dataset: {{ stepPanel: '5' }}, hidden: true }})
  ];

  add('select', 'saved-tenants-select', {{ value: '' }});
  add('input', 'input-brand-name', {{ value: 'Apex Field Systems' }});
  add('input', 'input-slug', {{ value: 'apex-field' }});
  add('input', 'input-workspace-title', {{ value: 'OPERATIONS COMMAND' }});
  add('input', 'input-domain', {{ value: 'ops.apexfield.example' }});
  add('input', 'input-tagline', {{ value: 'Deterministic Field Engineering' }});
  add('input', 'input-footer-label', {{ value: 'Apex Field Systems · Private Workspace' }});
  add('input', 'input-support-label', {{ value: 'noc@apexfield.example' }});
  add('input', 'hex-primary', {{ value: '#38BDF8' }});
  add('input', 'hex-secondary', {{ value: '#818CF8' }});
  add('input', 'hex-canvas', {{ value: '#0B0D14' }});
  add('input', 'hex-surface', {{ value: '#111827' }});
  add('div', 'wizard-review-summary');
  add('span', 'review-isolation-pill', {{ textContent: 'ZERO PARENT MARKS', className: 'fd-wcag-badge is-pass' }});
  add('button', 'btn-reset-draft', {{ textContent: 'Reset Draft' }});

  const storage = {{}};
  const makeStorage = () => ({{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
    setItem(k, v) {{ storage[k] = String(v); }},
    removeItem(k) {{ delete storage[k]; }}
  }});

  const ctx = {{
    console,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    Promise,
    Date,
    Math,
    JSON,
    encodeURIComponent,
    decodeURIComponent,
    localStorage: makeStorage(),
    sessionStorage: makeStorage(),
    document: {{
      readyState: 'complete',
      body: {{ dataset: {{ brandingStudio: 'true' }}, appendChild() {{}} }},
      documentElement: {{ dataset: {{}}, style: {{ setProperty() {{}} }} }},
      getElementById(id) {{ return byId[id] || null; }},
      createElement(tag) {{ return createEl(tag, ''); }},
      querySelector() {{ return null; }},
      querySelectorAll(sel) {{
        if (sel === '.fd-brand-tab[data-step]') return stepTabs;
        if (sel === '.fd-brand-tab[data-tab]') return stepTabs;
        if (sel === '[data-step-panel]') return stepPanels;
        return [];
      }},
      addEventListener() {{}}
    }},
    window: {{
      location: {{ pathname: '/branding.html', href: 'http://localhost/branding.html', search: '', hash: '' }},
      addEventListener() {{}},
      FlightDeckCore: {{
        apiFetch(url, opts) {{
          if (url === '/api/tenants/preview') {{
            const body = opts && opts.body ? JSON.parse(opts.body) : {{}};
            return Promise.resolve({{
              ok: true,
              status: 200,
              data: {{
                brand_kit: {{
                  slug: body.slug || 'apex-field',
                  identity: body.identity || {{}},
                  theme: body.theme || {{}},
                  visuals: body.visuals || {{}},
                  wcag_contrast: null
                }}
              }}
            }});
          }}
          return Promise.resolve({{ ok: true, status: 200, data: {{}} }});
        }}
      }}
    }}
  }};
  ctx.window.document = ctx.document;
  ctx.window.localStorage = ctx.localStorage;
  ctx.window.sessionStorage = ctx.sessionStorage;
  ctx.apiFetch = ctx.window.FlightDeckCore.apiFetch;
  ctx.window.apiFetch = ctx.apiFetch;
  ctx.self = ctx.window;

  vm.createContext(ctx);
  if (minimalFB) {{
    ctx.window.FlightDeckBranding = {{
      getActiveTenantSlug() {{ return ''; }},
      setActiveTenantSlug() {{}},
      loadLocalDraft() {{ return null; }},
      saveLocalDraft() {{}},
      clearLocalDraft() {{}},
      applyBrandKit() {{}},
      hydrateBrandingStudioChrome() {{}},
      getDefaultKit() {{ return null; }}
    }};
  }} else {{
    vm.runInContext(brandingSrc, ctx);
  }}
  vm.runInContext(brandingUiSrc, ctx);
  return {{ byId, ctx }};
}}

async function run() {{
  const {{ byId }} = buildHarness(false);
  await flushMicrotasks();

  // 1. Enter Step 5 with clean payload (preview kit has wcag_contrast: null -> PENDING PREVIEW)
  byId['tab-review'].click();
  await flushMicrotasks();
  const host = byId['wizard-review-summary'];
  const pill = byId['review-isolation-pill'];

  const cleanStep5 = {{
    cardCount: host.children.length,
    cardTitles: host.children.map(c => c.children[0].textContent),
    identityText: host.children[0] ? host.children[0].textContent : '',
    themeText: host.children[1] ? host.children[1].textContent : '',
    pillText: pill.textContent,
    pillClass: pill.className
  }};

  // 2. Inject parent-brand term while on Step 5 and re-render
  byId['input-brand-name'].value = 'Apex Powered by FlightDeck';
  byId['tab-review'].click();
  await flushMicrotasks();
  const leakedStep5 = {{
    cardCount: host.children.length,
    identityText: host.children[0] ? host.children[0].textContent : '',
    pillText: pill.textContent,
    pillClass: pill.className
  }};

  // 3. Restore clean payload and re-render
  byId['input-brand-name'].value = 'Apex Field Systems';
  byId['tab-review'].click();
  await flushMicrotasks();
  const restoredStep5 = {{
    pillText: pill.textContent,
    pillClass: pill.className
  }};

  // 4. Partial DOM: #wizard-review-summary absent -> #review-isolation-pill still updates
  delete byId['wizard-review-summary'];
  byId['input-tagline'].value = 'Managed by FieldIT Operations';
  byId['tab-review'].click();
  await flushMicrotasks();
  const pillOnlyPartial = {{
    pillText: pill.textContent,
    pillClass: pill.className
  }};

  // 5. Partial DOM: #review-isolation-pill absent -> #wizard-review-summary still populates
  byId['wizard-review-summary'] = host;
  delete byId['review-isolation-pill'];
  byId['input-brand-name'].value = 'Cascade Telemetry';
  byId['input-tagline'].value = 'Deterministic Field Engineering';
  byId['tab-review'].click();
  await flushMicrotasks();
  const hostOnlyPartial = {{
    cardCount: host.children.length,
    identityText: host.children[0] ? host.children[0].textContent : ''
  }};

  // 6. Missing FB.containsParentBrand at render time does not throw and still renders cards
  const minimal = buildHarness(false);
  await flushMicrotasks();
  minimal.byId['tab-review'].click();
  await flushMicrotasks();
  delete minimal.ctx.window.FlightDeckBranding.containsParentBrand;
  minimal.byId['input-brand-name'].value = 'Minimal Harness Ops';
  minimal.byId['tab-review'].click();
  await flushMicrotasks();
  const minimalHarnessStep5 = {{
    cardCount: minimal.byId['wizard-review-summary'].children.length,
    identityText: minimal.byId['wizard-review-summary'].children[0]
      ? minimal.byId['wizard-review-summary'].children[0].textContent
      : '',
    themeText: minimal.byId['wizard-review-summary'].children[1]
      ? minimal.byId['wizard-review-summary'].children[1].textContent
      : ''
  }};

  console.log(JSON.stringify({{
    cleanStep5,
    leakedStep5,
    restoredStep5,
    pillOnlyPartial,
    hostOnlyPartial,
    minimalHarnessStep5
  }}));
}}

run().catch(err => {{ console.error(err); process.exit(1); }});
"""
    res = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node harness failed: {res.stderr or res.stdout}"
    out = json.loads(res.stdout.strip().splitlines()[-1])

    assert out["cleanStep5"]["cardCount"] == 4
    assert out["cleanStep5"]["cardTitles"] == [
        "Identity & Dossier",
        "Theme & Typography",
        "Brand Kit & Assets",
        "Website & Schemas",
    ]
    assert "Apex Field Systems" in out["cleanStep5"]["identityText"]
    assert "PENDING PREVIEW" in out["cleanStep5"]["themeText"]
    assert out["cleanStep5"]["pillText"] == "ZERO PARENT MARKS"
    assert out["cleanStep5"]["pillClass"] == "fd-wcag-badge is-pass"

    assert out["leakedStep5"]["cardCount"] == 4
    assert "Apex Powered by FlightDeck" in out["leakedStep5"]["identityText"]
    assert out["leakedStep5"]["pillText"] == "PARENT BRAND DETECTED"
    assert out["leakedStep5"]["pillClass"] == "fd-wcag-badge is-fail"

    assert out["restoredStep5"]["pillText"] == "ZERO PARENT MARKS"
    assert out["restoredStep5"]["pillClass"] == "fd-wcag-badge is-pass"

    assert out["pillOnlyPartial"]["pillText"] == "PARENT BRAND DETECTED"
    assert out["pillOnlyPartial"]["pillClass"] == "fd-wcag-badge is-fail"

    assert out["hostOnlyPartial"]["cardCount"] == 4
    assert "Cascade Telemetry" in out["hostOnlyPartial"]["identityText"]

    assert out["minimalHarnessStep5"]["cardCount"] == 4
    assert "Minimal Harness Ops" in out["minimalHarnessStep5"]["identityText"]
    assert "PENDING PREVIEW" in out["minimalHarnessStep5"]["themeText"]
