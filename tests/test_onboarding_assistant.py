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

    def _forbid_opener(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"HTTP connection must not be opened for blocked URL: {bad_url}")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", _forbid_opener)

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

    def _fake_open(self: Any, req: urllib.request.Request, timeout: float = 8.0) -> Any:
        if "public.partner.example" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url,
                302,
                "Found",
                hdrs={"Location": "https://169.254.169.254/latest/meta-data/"},  # type: ignore[arg-type]
                fp=None,
            )
        raise AssertionError("Should never open redirect to metadata IP")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", _fake_open)
    with pytest.raises(oa.SSRFBlockedError):
        oa.scrape_public_website("https://public.partner.example/")


def test_non_isolated_scrape_with_opt_in_gemini_returns_sanitized_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_data(monkeypatch, tmp_path)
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

    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        "open",
        lambda self, req, timeout=8.0: _FakeHTTPResponse(sample_html),
    )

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
