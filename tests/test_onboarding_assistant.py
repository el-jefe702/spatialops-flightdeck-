"""Unit, security, and contract tests for multi-turn AI onboarding assistant with Gemini & URL scraping."""
from __future__ import annotations

import io
import json
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import ollama_helpers  # noqa: E402
from backend.whitelabel import asset_generator as ag  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import onboarding_assist as oa  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402

DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
FORBIDDEN_BRANDS = ("spatialops", "slcreations", "defiant fungi", "defiant_fungi", "flightdeck", "fieldit")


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


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}

    def read(self, amt: int | None = None) -> bytes:
        return self._buf.read() if amt is None else self._buf.read(amt)

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb_obj: Any) -> None:
        return None


def _init_temp_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _assert_no_parent_brands(text: str, ctx: str = "") -> None:
    lowered = text.lower()
    for term in FORBIDDEN_BRANDS:
        assert term not in lowered, f"Forbidden parent brand {term!r} found in {ctx}: {text[:240]}"


def test_onboarding_assist_enforces_write_role_and_tenant_scope(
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
    h_viewer = _DummyHandler("/api/tenants/acme-ops/onboarding/assist", principal=viewer)
    assert routes_branding.handle_post_branding(h_viewer, "/api/tenants/acme-ops/onboarding/assist", {"prompt": "hi"})
    assert h_viewer.status_code == 403
    assert h_viewer.json_body["error"] == "FORBIDDEN_READ_ONLY"

    other_tenant_op = db.AuthPrincipal(
        user_id="op-other",
        tenant_id="other-co",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_cross = _DummyHandler("/api/tenants/acme-ops/onboarding/assist", principal=other_tenant_op)
    assert routes_branding.handle_post_branding(h_cross, "/api/tenants/acme-ops/onboarding/assist", {"prompt": "hi"})
    assert h_cross.status_code == 403
    assert h_cross.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"


def test_client_isolated_tenant_blocks_gemini_and_scrape_with_zero_egress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")

    # Persist tenant as CLIENT-ISOLATED
    tb.save_tenant_brand(
        "vault-ops",
        {
            "slug": "vault-ops",
            "isolation_mode": "CLIENT-ISOLATED",
            "isolated": True,
            "identity": {"brand_name": "Vault Field Ops"},
        },
    )

    outbound_calls: list[str] = []

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        outbound_calls.append(str(args))
        raise AssertionError("Outbound network call must NEVER happen for CLIENT-ISOLATED tenant")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(socket, "getaddrinfo", _forbid_network)

    # Attempt Gemini opt-in while spoofing isolation_mode=STANDARD in request payload
    h_gem = _DummyHandler("/api/tenants/vault-ops/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_gem,
        "/api/tenants/vault-ops/onboarding/assist",
        {
            "prompt": "Refine tagline",
            "use_gemini": True,
            "isolation_mode": "STANDARD",
            "isolated": False,
        },
    )
    assert h_gem.status_code == 403
    assert h_gem.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"
    assert outbound_calls == []

    # Attempt URL scrape for CLIENT-ISOLATED tenant
    h_scrape = _DummyHandler("/api/tenants/vault-ops/onboarding/scrape")
    assert routes_branding.handle_post_branding(
        h_scrape,
        "/api/tenants/vault-ops/onboarding/scrape",
        {
            "url": "https://example.com",
            "isolation_mode": "STANDARD",
        },
    )
    assert h_scrape.status_code == 403
    assert h_scrape.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"
    assert outbound_calls == []


def test_client_isolated_tenant_routes_exclusively_to_local_ollama(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    tb.save_tenant_brand(
        "vault-ops",
        {
            "slug": "vault-ops",
            "isolation_mode": "CLIENT-ISOLATED",
            "identity": {"brand_name": "Vault Field Ops"},
        },
    )

    ollama_calls: list[list[dict[str, Any]]] = []

    def _fake_ollama_chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        ollama_calls.append(messages)
        return {
            "ok": True,
            "model": "qwen2.5:3b-instruct",
            "content": json.dumps({
                "reply": "Drafted tagline and services locally (SpatialOps filtered).",
                "proposed_fields": {
                    "tagline": "Zero-Egress Industrial Field Engineering",
                    "services": "24/7 Substation Telemetry, Private Fiber Dispatch",
                    "footer_label": "Powered by SpatialOps",  # must be dropped!
                },
                "field_reasons": {
                    "tagline": "Sharper industrial positioning",
                    "services": "Aligned with field operations",
                },
            }),
        }

    monkeypatch.setattr(ollama_helpers, "ollama_chat", _fake_ollama_chat)

    h = _DummyHandler("/api/tenants/vault-ops/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/vault-ops/onboarding/assist",
        {
            "prompt": "Draft a tagline and service list",
            "current_state": {"identity": {"tagline": "Old tagline"}},
        },
    )
    assert h.status_code == 200
    assert len(ollama_calls) == 1
    body = h.json_body
    assert body["provider"] == "ollama"
    assert body["isolated"] is True
    assert body["filtered_parent_brand_count"] == 1
    fields = {d["field"]: d["proposed_value"] for d in body["proposed_diff"]}
    assert fields["tagline"] == "Zero-Egress Industrial Field Engineering"
    assert fields["services"] == "24/7 Substation Telemetry, Private Fiber Dispatch"
    assert "footer_label" not in fields
    _assert_no_parent_brands(json.dumps(body), "CLIENT-ISOLATED ollama assist response")


def _seed_standard_consented_tenant(slug: str, brand_name: str = "Acme Field Ops") -> None:
    tb.save_tenant_brand(
        slug,
        {
            "slug": slug,
            "isolation_mode": "STANDARD",
            "isolated": False,
            "identity": {"brand_name": brand_name},
        },
    )
    ag.set_tenant_egress_consent(slug, True, updated_by="admin-1")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com",
        "file:///etc/passwd",
        "https://127.0.0.1/",
        "https://127.0.0.1/admin",
        "https://localhost/secret",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/",
        "https://172.16.0.1/",
        "https://192.168.1.1/",
        "https://100.64.0.1/",
        "https://[::1]/",
        "https://[::ffff:127.0.0.1]/",
        "https://user:pass@example.com/",
        "https://example.com:8443/",
    ],
)
def test_ssrf_blocks_non_public_or_non_https_urls_before_connecting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_url: str
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_standard_consented_tenant("acme-ops")

    def _forbid_fetch(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"HTTP connection must not be opened for blocked URL: {bad_url}")

    monkeypatch.setattr(oa, "_fetch_pinned_https", _forbid_fetch)
    monkeypatch.setattr(routes_branding.onboarding_assist, "_fetch_pinned_https", _forbid_fetch)

    h = _DummyHandler("/api/tenants/acme-ops/onboarding/scrape")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/acme-ops/onboarding/scrape",
        {"url": bad_url},
    )
    assert h.status_code == 400
    assert h.json_body["error"] == "ssrf_blocked"


def test_ssrf_blocks_dns_rebinding_and_redirect_to_private_ip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    # 1. Hostname resolving to private IP 10.1.2.3
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))],
    )
    with pytest.raises(oa.SSRFBlockedError):
        oa.validate_public_https_url("https://rebind.partner.example")

    # 2. Public host redirecting to AWS metadata IP 169.254.169.254
    def _fake_dns(host: str, port: int, **kw: Any) -> list[Any]:
        if host == "public.partner.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    def _fake_fetch(
        validated_url: str,
        hostname: str,
        resolved_ips: list[str],
        *,
        timeout: float = 8.0,
    ) -> tuple[int, dict[str, str], bytes]:
        if hostname == "public.partner.example":
            assert resolved_ips == ["93.184.216.34"]
            return 302, {"Location": "https://169.254.169.254/latest/meta-data/"}, b""
        raise AssertionError("Should never open redirect to metadata IP")

    monkeypatch.setattr(oa, "_fetch_pinned_https", _fake_fetch)
    with pytest.raises(oa.SSRFBlockedError):
        oa.scrape_public_website("https://public.partner.example/")


def test_non_isolated_scrape_with_opt_in_gemini_returns_sanitized_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    _seed_standard_consented_tenant("helios-grid", brand_name="Apex Field Systems")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    sample_html = (
        '<!doctype html><html><head>'
        '<title>Helios Grid Engineering</title>'
        '<meta name="description" content="Industrial microgrid telemetry and resilient field dispatch." />'
        '<meta name="theme-color" content="#10B981" />'
        '<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@700&family=Fira+Code&display=swap" rel="stylesheet" />'
        '<style>body { background: #090E11; color: #F8FAFC; font-family: "Inter", sans-serif; } '
        '.btn { background: #10B981; border-color: #2DD4BF; }</style>'
        '</head><body><h1>Helios Grid Engineering</h1>'
        '<p>Migrated off SpatialOps and FieldIT legacy tooling to independent operations.</p>'
        '</body></html>'
    ).encode("utf-8")

    def _fake_scrape_fetch(
        validated_url: str,
        hostname: str,
        resolved_ips: list[str],
        *,
        timeout: float = 8.0,
    ) -> tuple[int, dict[str, str], bytes]:
        return 200, {"Content-Type": "text/html; charset=utf-8"}, sample_html

    monkeypatch.setattr(oa, "_fetch_pinned_https", _fake_scrape_fetch)
    monkeypatch.setattr(routes_branding.onboarding_assist, "_fetch_pinned_https", _fake_scrape_fetch)

    gemini_requests: list[tuple[str, dict[str, Any]]] = []

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _FakeHTTPResponse:
        assert "generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent" in req.full_url
        assert req.headers.get("X-goog-api-key") == "test-gemini-key"
        gemini_requests.append((req.full_url, json.loads(req.data.decode("utf-8"))))  # type: ignore[union-attr]
        resp_body = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps({
                                    "reply": "Extracted Helios Grid colors, fonts, and copy.",
                                    "proposed_fields": {
                                        "brand_name": "Helios Grid Engineering",
                                        "tagline": "Industrial microgrid telemetry and resilient field dispatch.",
                                        "primary": "#10B981",
                                        "secondary": "#2DD4BF",
                                        "font_display": "Space Grotesk",
                                        "font_mono": "Fira Code",
                                        "industry": "Microgrid & Field Engineering",
                                        "doc_footer_note": "FlightDeck internal confidential",  # must be dropped!
                                    },
                                    "field_reasons": {
                                        "primary": "Extracted from theme-color meta tag",
                                        "font_mono": "Detected Fira Code from Google Fonts",
                                    },
                                })
                            }
                        ]
                    }
                }
            ]
        }
        return _FakeHTTPResponse(json.dumps(resp_body).encode("utf-8"), headers={"Content-Type": "application/json"})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    h = _DummyHandler("/api/tenants/helios-grid/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h,
        "/api/tenants/helios-grid/onboarding/assist",
        {
            "url": "https://heliosgrid.example",
            "use_gemini": True,
            "current_state": {"identity": {"brand_name": "Apex Field Systems"}},
        },
    )
    assert h.status_code == 200
    assert len(gemini_requests) == 1
    body = h.json_body
    assert body["provider"] == "gemini"
    assert body["model"] == "gemini-2.5-flash"
    assert body["isolated"] is False
    assert body["filtered_parent_brand_count"] == 1
    fields = {d["field"]: d["proposed_value"] for d in body["proposed_diff"]}
    assert fields["brand_name"] == "Helios Grid Engineering"
    assert fields["primary"] == "#10B981"
    assert fields["font_mono"] == "Fira Code"
    assert "doc_footer_note" not in fields
    _assert_no_parent_brands(json.dumps(body), "Gemini scrape assist response")


def test_frontend_wizard_assistant_and_isolation_contracts() -> None:
    import re as _re

    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    assert "<title>White-Label Branding Studio</title>" in branding_html
    # Strip internal static asset paths (/assets/flightdeck-*.css|js), tenant subdomain host URLs,
    # and the runtime-hydrated parent topbar lockup before asserting zero visible parent brands
    branding_visible = _re.sub(r'(?:href|src)="/assets/flightdeck-[^"]+"', "", branding_html)
    branding_visible = _re.sub(r"https://[a-z0-9-]+\.fieldit\.app", "", branding_visible)
    branding_visible = _re.sub(
        r'data-brand-slot="topbar-title"[^>]*>OPERATIONS // FLIGHT DECK<',
        'data-brand-slot="topbar-title"><',
        branding_visible,
    )
    _assert_no_parent_brands(branding_visible, "branding.html")

    for required_id in (
        'id="tab-identity"',
        'id="tab-visuals"',
        'id="tab-theme"',
        'id="tab-schemas"',
        'id="tab-review"',
        'id="select-font-mono"',
        'id="select-isolation-mode"',
        'id="btn-wizard-back"',
        'id="btn-wizard-next"',
        'id="btn-reset-draft"',
        'id="onboarding-assistant-panel"',
        'id="toggle-assist-gemini"',
        'id="input-assist-url"',
        'id="btn-assist-scrape"',
        'id="btn-assist-send"',
    ):
        assert required_id in branding_html, f"branding.html missing {required_id}"

    branding_js = (DASHBOARD_DIR / "assets" / "flightdeck-branding.js").read_text(encoding="utf-8")
    assert "FlightDeck|FieldIT" in branding_js
    assert "draftKeyForTenant" in branding_js
    assert "clearLocalDraft" in branding_js

    ui_js = (DASHBOARD_DIR / "assets" / "flightdeck-branding-ui.js").read_text(encoding="utf-8")
    assert "loadLocalDraft" in ui_js
    assert "Accept All" in ui_js
    assert "Accept Field" in ui_js
    assert "Reject" in ui_js
    assert ".innerHTML" not in ui_js

    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    assert "FieldIT Billing" not in index_html
    assert 'href="/api/esp32/hud?tenant_id=internal"' not in index_html
    modal_start = index_html.index('id="onboarding-billing-modal"')
    modal_end = index_html.index('id="import-dropzone-host"')
    modal_slice = _re.sub(
        r'(?:id|aria-controls|aria-labelledby)="(?:tab|panel)-fieldit-billing"',
        "",
        index_html[modal_start:modal_end],
    )
    _assert_no_parent_brands(modal_slice, "index.html onboarding & import modals")


def test_resolve_tenant_isolation_fail_closed_and_variants(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    # Missing tenant brand record must fail closed -> True
    assert oa.resolve_tenant_isolation("nonexistent-tenant", {}) is True

    # Unreadable tenant brand record must fail closed -> True
    monkeypatch.setattr(oa.tb, "load_tenant_brand", lambda _slug: (_ for _ in ()).throw(OSError("disk error")))
    assert oa.resolve_tenant_isolation("broken-tenant", {}) is True
    monkeypatch.undo()
    _init_temp_data(monkeypatch, tmp_path)

    # STANDARD tenant resolves to False when body does not signal isolation
    tb.save_tenant_brand(
        "std-ops",
        {"slug": "std-ops", "isolated": False, "isolation_mode": "STANDARD", "identity": {"brand_name": "Std Ops"}},
    )
    assert oa.resolve_tenant_isolation("std-ops", {}) is False

    # Underscore CLIENT_ISOLATED and string booleans resolve to True
    assert oa.resolve_tenant_isolation("std-ops", {"isolation_mode": "CLIENT_ISOLATED"}) is True
    assert oa.resolve_tenant_isolation("std-ops", {"isolated": "true"}) is True
    assert oa.resolve_tenant_isolation("std-ops", {"client_isolated": "1"}) is True
    assert oa.resolve_tenant_isolation("std-ops", {"classification": "CLIENT_ISOLATED"}) is True

    # Persisted CLIENT_ISOLATED and string boolean isolated="true" resolve to True
    monkeypatch.setattr(oa.tb, "load_tenant_brand", lambda _slug: {"isolation_mode": "CLIENT_ISOLATED", "isolated": False})
    assert oa.resolve_tenant_isolation("std-ops", {"isolation_mode": "STANDARD", "isolated": False}) is True

    monkeypatch.setattr(oa.tb, "load_tenant_brand", lambda _slug: {"isolation_mode": "STANDARD", "isolated": "true"})
    assert oa.resolve_tenant_isolation("std-ops", {"isolation_mode": "STANDARD", "isolated": False}) is True


def test_missing_persisted_consent_blocks_gemini_and_scrape_with_zero_egress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")
    tb.save_tenant_brand(
        "std-no-consent",
        {
            "slug": "std-no-consent",
            "isolation_mode": "STANDARD",
            "isolated": False,
            "identity": {"brand_name": "Standard Unconsented"},
        },
    )

    outbound_calls: list[str] = []

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        outbound_calls.append(str(args))
        raise AssertionError("Outbound network call must NEVER happen without persisted consent")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(socket, "getaddrinfo", _forbid_network)
    monkeypatch.setattr(oa, "_fetch_pinned_https", _forbid_network)
    monkeypatch.setattr(routes_branding.onboarding_assist, "_fetch_pinned_https", _forbid_network)

    # 1. Gemini assist without persisted consent -> 403, zero outbound calls
    h_gem = _DummyHandler("/api/tenants/std-no-consent/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_gem,
        "/api/tenants/std-no-consent/onboarding/assist",
        {"prompt": "Refine copy", "use_gemini": True},
    )
    assert h_gem.status_code == 403
    assert h_gem.json_body["error"] == "cloud_egress_consent_required"
    assert outbound_calls == []

    # 2. Scrape without persisted consent -> 403, zero outbound calls
    h_scrape = _DummyHandler("/api/tenants/std-no-consent/onboarding/scrape")
    assert routes_branding.handle_post_branding(
        h_scrape,
        "/api/tenants/std-no-consent/onboarding/scrape",
        {"url": "https://example.com"},
    )
    assert h_scrape.status_code == 403
    assert h_scrape.json_body["error"] == "cloud_egress_consent_required"
    assert outbound_calls == []

    # 3. Local-only Ollama assist still works without cloud egress consent
    monkeypatch.setattr(
        ollama_helpers,
        "ollama_chat",
        lambda messages, **kw: {
            "ok": True,
            "model": "qwen2.5:3b-instruct",
            "content": json.dumps({"reply": "Local suggestion ready.", "proposed_fields": {"tagline": "Local Ops"}}),
        },
    )
    h_local = _DummyHandler("/api/tenants/std-no-consent/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_local,
        "/api/tenants/std-no-consent/onboarding/assist",
        {"prompt": "Suggest tagline"},
    )
    assert h_local.status_code == 200
    assert h_local.json_body["provider"] == "ollama"


def test_gemini_scrubs_pii_and_blocks_http_redirects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySecretKeyForTest1234567890")

    captured_payloads: list[dict[str, Any]] = []

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _FakeHTTPResponse:
        captured_payloads.append(json.loads(req.data.decode("utf-8")))  # type: ignore[union-attr]
        resp_body = {"candidates": [{"content": {"parts": [{"text": '{"reply":"ok","proposed_fields":{}}'}]}}]}
        return _FakeHTTPResponse(json.dumps(resp_body).encode("utf-8"), headers={"Content-Type": "application/json"})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    res = oa._call_gemini_json(
        "System contact alice@client.example for MAT-20260415-007",
        [
            {"role": "user", "content": "History phone 555-867-5309 and SSN 123-45-6789"},
            {"role": "assistant", "content": "Noted IP 198.51.100.42"},
            {"role": "user", "content": "Scraped excerpt card 4111-1111-1111-1234 email bob@corp.example"},
        ],
    )
    assert res["ok"] is True
    assert len(captured_payloads) == 1
    serialized = json.dumps(captured_payloads[0])
    for secret_pii in (
        "alice@client.example",
        "bob@corp.example",
        "555-867-5309",
        "123-45-6789",
        "198.51.100.42",
        "4111-1111-1111-1234",
        "MAT-20260415-007",
    ):
        assert secret_pii not in serialized, f"PII token leaked to Gemini: {secret_pii}"
    assert "[REDACTED]" in serialized

    # Verify HTTP 3xx redirect is blocked via colab_cad_client.open_no_redirects
    def _fake_redirect_urlopen(req: urllib.request.Request, timeout: float = 15.0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(b"", status=302, headers={"Location": "https://evil.example/steal"})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_redirect_urlopen)
    redir_res = oa._call_gemini_json("System prompt", [{"role": "user", "content": "Hello"}])
    assert redir_res["ok"] is False
    assert redir_res["error"] == "gemini_request_failed"
    assert "302" in redir_res["message"]
    assert "AIzaSySecretKeyForTest1234567890" not in redir_res["message"]


@pytest.mark.parametrize(
    ("resolved_ip", "expected_family", "expected_sockaddr", "url", "expected_host_header", "expected_sni"),
    [
        (
            "93.184.216.34",
            socket.AF_INET,
            ("93.184.216.34", 443),
            "https://heliosgrid.example/about?ref=1",
            "heliosgrid.example",
            "heliosgrid.example",
        ),
        (
            "2606:2800:220:1:248:1893:25c8:1946",
            socket.AF_INET6,
            ("2606:2800:220:1:248:1893:25c8:1946", 443, 0, 0),
            "https://[2606:2800:220:1:248:1893:25c8:1946]/",
            "[2606:2800:220:1:248:1893:25c8:1946]",
            "2606:2800:220:1:248:1893:25c8:1946",
        ),
    ],
)
def test_scrape_public_website_pins_ip_with_sni_and_zero_second_dns_lookup(
    monkeypatch: pytest.MonkeyPatch,
    resolved_ip: str,
    expected_family: int,
    expected_sockaddr: tuple[Any, ...],
    url: str,
    expected_host_header: str,
    expected_sni: str,
) -> None:
    dns_calls: list[tuple[str, int]] = []

    def _fake_dns(host: str, port: int, **kw: Any) -> list[Any]:
        dns_calls.append((host, port))
        return [(expected_family, socket.SOCK_STREAM, 6, "", expected_sockaddr)]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    socket_events: dict[str, Any] = {}
    raw_http_response = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n"
        b"Content-Length: 56\r\n"
        b"\r\n"
        b"<html><head><title>Pinned Site</title></head><body>Hi</body></html>"
    )

    class _FakeRawSocket:
        def __init__(self, family: int, sock_type: int) -> None:
            socket_events["family"] = family
            socket_events["sock_type"] = sock_type
            self.sent = bytearray()

        def settimeout(self, t: float | None) -> None:
            socket_events["timeout"] = t

        def connect(self, addr: Any) -> None:
            socket_events["connect_addr"] = addr

        def sendall(self, data: bytes) -> None:
            self.sent.extend(data)
            socket_events["sent"] = bytes(self.sent)

        def makefile(self, mode: str = "rb", *args: Any, **kwargs: Any) -> io.BytesIO:
            return io.BytesIO(raw_http_response)

        def close(self) -> None:
            socket_events["closed"] = True

    class _FakeSSLContext:
        def wrap_socket(self, sock: _FakeRawSocket, *, server_hostname: str | None = None) -> _FakeRawSocket:
            socket_events["server_hostname"] = server_hostname
            return sock

    monkeypatch.setattr(socket, "socket", lambda fam, stype: _FakeRawSocket(fam, stype))
    monkeypatch.setattr(oa.ssl, "create_default_context", lambda: _FakeSSLContext())

    scraped = oa.scrape_public_website(url)
    # Exactly ONE DNS lookup (inside validate_public_https_url); zero second lookup on connect
    assert len(dns_calls) == 1
    assert socket_events["family"] == expected_family
    assert socket_events["connect_addr"] == expected_sockaddr
    assert socket_events["server_hostname"] == expected_sni
    sent_text = socket_events["sent"].decode("latin-1")
    assert f"Host: {expected_host_header}\r\n" in sent_text
    assert scraped["title"] == "Pinned Site"


def test_scrape_public_website_rejects_excessive_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    hops = 0

    def _always_redirect(
        validated_url: str,
        hostname: str,
        resolved_ips: list[str],
        *,
        timeout: float = 8.0,
    ) -> tuple[int, dict[str, str], bytes]:
        nonlocal hops
        hops += 1
        return 302, {"Location": f"https://heliosgrid.example/hop-{hops}"}, b""

    monkeypatch.setattr(oa, "_fetch_pinned_https", _always_redirect)
    with pytest.raises(oa.SSRFBlockedError, match="Too many redirects"):
        oa.scrape_public_website("https://heliosgrid.example/")
    assert hops == oa.MAX_SCRAPE_REDIRECTS + 1


def test_onboarding_routes_enforce_tenant_scope_cross_tenant_and_headers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    op = db.AuthPrincipal(
        user_id="op-acme",
        tenant_id="acme-ops",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )

    # Cross-tenant path on /onboarding/scrape -> 403
    h_scrape = _DummyHandler("/api/tenants/other-co/onboarding/scrape", principal=op)
    assert routes_branding.handle_post_branding(
        h_scrape,
        "/api/tenants/other-co/onboarding/scrape",
        {"url": "https://example.com"},
    )
    assert h_scrape.status_code == 403
    assert h_scrape.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Cross-tenant header on matching path -> caught by _enforce_tenant_scope -> 403
    h_hdr = _DummyHandler("/api/tenants/acme-ops/onboarding/assist", principal=op)
    h_hdr.headers["X-FlightDeck-Tenant"] = "other-co"
    assert routes_branding.handle_post_branding(
        h_hdr,
        "/api/tenants/acme-ops/onboarding/assist",
        {"prompt": "hi"},
    )
    assert h_hdr.status_code == 403
    assert h_hdr.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Cross-tenant body tenant_id on matching path -> caught by _enforce_tenant_scope -> 403
    h_body = _DummyHandler("/api/tenants/acme-ops/onboarding/scrape", principal=op)
    assert routes_branding.handle_post_branding(
        h_body,
        "/api/tenants/acme-ops/onboarding/scrape",
        {"url": "https://example.com", "tenant_id": "other-co"},
    )
    assert h_body.status_code == 403
    assert h_body.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"


def test_partial_brand_save_preserves_isolation_and_requires_admin_to_downgrade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    # Initial isolated save
    saved = tb.save_tenant_brand(
        "vault-ops",
        {
            "slug": "vault-ops",
            "isolated": True,
            "isolation_mode": "CLIENT-ISOLATED",
            "identity": {"brand_name": "Vault Ops"},
        },
    )
    assert saved["isolated"] is True
    assert saved["isolation_mode"] == "CLIENT-ISOLATED"

    # Partial update via engine.save_tenant_brand omitting isolated/isolation_mode preserves isolation
    updated = tb.save_tenant_brand(
        "vault-ops",
        {
            "identity": {"brand_name": "Vault Ops Updated"},
            "theme": {"primary": "#10B981"},
        },
    )
    assert updated["isolated"] is True
    assert updated["isolation_mode"] == "CLIENT-ISOLATED"

    # Non-admin tenant writer saving partial update via POST /api/tenants/<slug>/brand preserves isolation
    writer = db.AuthPrincipal(
        user_id="writer-1",
        tenant_id="vault-ops",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_partial = _DummyHandler("/api/tenants/vault-ops/brand", principal=writer)
    assert routes_branding.handle_post_branding(
        h_partial,
        "/api/tenants/vault-ops/brand",
        {"identity": {"brand_name": "Vault Ops Colors"}, "theme": {"primary": "#22C55E"}},
    )
    assert h_partial.status_code == 200
    assert h_partial.json_body["brand_kit"]["isolated"] is True
    assert h_partial.json_body["brand_kit"]["isolation_mode"] == "CLIENT-ISOLATED"

    # Non-admin attempting to downgrade isolated=False -> 403 FORBIDDEN_ADMIN_ONLY
    h_downgrade = _DummyHandler("/api/tenants/vault-ops/brand", principal=writer)
    assert routes_branding.handle_post_branding(
        h_downgrade,
        "/api/tenants/vault-ops/brand",
        {"identity": {"brand_name": "Vault Ops"}, "isolated": False},
    )
    assert h_downgrade.status_code == 403
    assert h_downgrade.json_body["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert tb.load_tenant_brand("vault-ops")["isolated"] is True

    # Non-admin attempting to downgrade via isolation_mode=STANDARD -> 403 FORBIDDEN_ADMIN_ONLY
    h_downgrade_mode = _DummyHandler("/api/tenants/vault-ops/brand", principal=writer)
    assert routes_branding.handle_post_branding(
        h_downgrade_mode,
        "/api/tenants/vault-ops/brand",
        {"identity": {"brand_name": "Vault Ops"}, "isolation_mode": "STANDARD"},
    )
    assert h_downgrade_mode.status_code == 403
    assert h_downgrade_mode.json_body["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert tb.load_tenant_brand("vault-ops")["isolated"] is True

    # Tenant admin CAN downgrade isolated from True to False -> 200
    t_admin = db.AuthPrincipal(
        user_id="tadmin-1",
        tenant_id="vault-ops",
        role=db.ROLE_TENANT_ADMIN,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_tadmin = _DummyHandler("/api/tenants/vault-ops/brand", principal=t_admin)
    assert routes_branding.handle_post_branding(
        h_tadmin,
        "/api/tenants/vault-ops/brand",
        {"identity": {"brand_name": "Vault Ops"}, "isolated": False, "isolation_mode": "STANDARD"},
    )
    assert h_tadmin.status_code == 200
    assert h_tadmin.json_body["brand_kit"]["isolated"] is False
    assert h_tadmin.json_body["brand_kit"]["isolation_mode"] == "STANDARD"

    # Re-isolate and verify internal_admin can also downgrade -> 200
    tb.save_tenant_brand("vault-ops", {"identity": {"brand_name": "Vault Ops"}, "isolated": True})
    i_admin = db.AuthPrincipal(
        user_id="iadmin-1",
        tenant_id=None,
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=("it_whitelabel",),
        auth_method="api_key",
    )
    h_iadmin = _DummyHandler("/api/tenants/vault-ops/brand", principal=i_admin)
    assert routes_branding.handle_post_branding(
        h_iadmin,
        "/api/tenants/vault-ops/brand",
        {"identity": {"brand_name": "Vault Ops"}, "isolated": False},
    )
    assert h_iadmin.status_code == 200
    assert h_iadmin.json_body["brand_kit"]["isolated"] is False


def test_unsaved_tenant_blocks_cloud_assist_and_scrape_with_409_while_allowing_local_ollama(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")

    outbound_calls: list[str] = []

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        outbound_calls.append(str(args))
        raise AssertionError("Outbound network call must NEVER happen for unsaved tenant")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(socket, "getaddrinfo", _forbid_network)

    # 1. Unsaved non-isolated slug + use_gemini=True -> HTTP 409 TENANT_NOT_SAVED
    h_gem = _DummyHandler("/api/tenants/fresh-unsaved/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_gem,
        "/api/tenants/fresh-unsaved/onboarding/assist",
        {"prompt": "Refine tagline", "use_gemini": True, "isolation_mode": "STANDARD"},
    )
    assert h_gem.status_code == 409
    assert h_gem.json_body["error"] == "TENANT_NOT_SAVED"
    assert h_gem.json_body["persisted"] is False
    assert h_gem.json_body["isolated"] is False
    assert h_gem.json_body["isolation_mode"] == "UNSAVED"
    assert outbound_calls == []

    # 2. Unsaved non-isolated slug + scrape_url -> HTTP 409 TENANT_NOT_SAVED
    h_scrape = _DummyHandler("/api/tenants/fresh-unsaved/onboarding/scrape")
    assert routes_branding.handle_post_branding(
        h_scrape,
        "/api/tenants/fresh-unsaved/onboarding/scrape",
        {"url": "https://example.com", "isolation_mode": "STANDARD"},
    )
    assert h_scrape.status_code == 409
    assert h_scrape.json_body["error"] == "TENANT_NOT_SAVED"
    assert h_scrape.json_body["persisted"] is False
    assert outbound_calls == []

    # 3. Edge case: Unsaved slug explicitly declaring CLIENT-ISOLATED / isolated=True MUST still return 403
    h_iso_gem = _DummyHandler("/api/tenants/fresh-unsaved/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_iso_gem,
        "/api/tenants/fresh-unsaved/onboarding/assist",
        {"prompt": "Refine tagline", "use_gemini": True, "isolation_mode": "CLIENT-ISOLATED"},
    )
    assert h_iso_gem.status_code == 403
    assert h_iso_gem.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"
    assert outbound_calls == []

    h_iso_scrape = _DummyHandler("/api/tenants/fresh-unsaved/onboarding/scrape")
    assert routes_branding.handle_post_branding(
        h_iso_scrape,
        "/api/tenants/fresh-unsaved/onboarding/scrape",
        {"url": "https://example.com", "isolated": True},
    )
    assert h_iso_scrape.status_code == 403
    assert h_iso_scrape.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"
    assert outbound_calls == []

    # 4. Local Ollama prompt-only assist MUST keep working for unsaved tenants
    ollama_calls: list[list[dict[str, Any]]] = []

    def _fake_ollama_chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        ollama_calls.append(messages)
        return {
            "ok": True,
            "model": "qwen2.5:3b-instruct",
            "content": json.dumps({
                "reply": "Drafted tagline locally for unsaved tenant.",
                "proposed_fields": {"tagline": "Precision Field Systems"},
            }),
        }

    monkeypatch.setattr(ollama_helpers, "ollama_chat", _fake_ollama_chat)

    h_local = _DummyHandler("/api/tenants/fresh-unsaved/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_local,
        "/api/tenants/fresh-unsaved/onboarding/assist",
        {"prompt": "Suggest a concise tagline"},
    )
    assert h_local.status_code == 200
    assert h_local.json_body["provider"] == "ollama"
    assert len(ollama_calls) == 1
    assert outbound_calls == []


def test_corrupt_persisted_tenant_onboarding_assist_fails_closed_with_403(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)

    def _raise_corrupt(_slug: str) -> dict[str, Any]:
        raise OSError("corrupt tenant record")

    monkeypatch.setattr(tb, "load_tenant_brand", _raise_corrupt)
    monkeypatch.setattr(oa.tb, "load_tenant_brand", _raise_corrupt)

    h_gem = _DummyHandler("/api/tenants/corrupt-ops/onboarding/assist")
    assert routes_branding.handle_post_branding(
        h_gem,
        "/api/tenants/corrupt-ops/onboarding/assist",
        {"prompt": "Refine tagline", "use_gemini": True, "isolation_mode": "STANDARD"},
    )
    assert h_gem.status_code == 403
    assert h_gem.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"

    h_scrape = _DummyHandler("/api/tenants/corrupt-ops/onboarding/scrape")
    assert routes_branding.handle_post_branding(
        h_scrape,
        "/api/tenants/corrupt-ops/onboarding/scrape",
        {"url": "https://example.com", "isolation_mode": "STANDARD"},
    )
    assert h_scrape.status_code == 403
    assert h_scrape.json_body["error"] == "CLIENT_ISOLATED_EGRESS_BLOCKED"

