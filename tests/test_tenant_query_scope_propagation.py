"""Tests for tenant_id query parameter propagation and backend request scope sync behind Nginx."""

from __future__ import annotations

import base64
import json
import re
import socketserver
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
CORE_JS_PATH = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-core.js"
BRANDING_UI_JS_PATH = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding-ui.js"


def _make_fake_jwt(payload: dict[str, Any]) -> str:
    def _b64u(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    header_b64 = _b64u(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    payload_b64 = _b64u(json.dumps(payload).encode("utf-8"))
    return f"{header_b64}.{payload_b64}.sig"


def _apply_nginx_api_stripping(client_headers: dict[str, str]) -> dict[str, str]:
    """Simulate nginx-proxy-headers.conf empty-string header stripping on proxied /api/ requests."""
    snippet = (REPO_ROOT / "nginx-proxy-headers.conf").read_text(encoding="utf-8")
    stripped_keys = {
        m.group(1).strip().lower()
        for m in re.finditer(r"proxy_set_header\s+([^\s;]+)\s+([^;]+);", snippet)
        if m.group(2).strip() in ('""', "''")
    }
    assert "x-tenant-id" in stripped_keys
    assert "x-flightdeck-tenant-id" in stripped_keys
    assert "x-flightdeck-tenant" in stripped_keys
    return {k: v for k, v in client_headers.items() if k.lower() not in stripped_keys}


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, json.loads(body) if body.strip().startswith("{") else {"raw": body}


def test_browser_fetch_wrapper_rewrites_api_urls_with_withTenantUrl() -> None:
    node_script = """
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[1], 'utf8');
const seen = [];
const storage = new Map();

const sandbox = {
  console,
  Date,
  Math,
  URL,
  URLSearchParams,
  Promise,
  setTimeout,
  clearTimeout,
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  },
  location: {
    origin: 'https://ops.spatialops.test',
    hostname: 'ops.spatialops.test',
    pathname: '/',
    search: '',
    href: 'https://ops.spatialops.test/',
  },
  window: {},
  fetch: async (input, init) => {
    seen.push({ input, init: init || {} });
    return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '{"ok":true}' };
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(src, sandbox);

(async () => {
  seen.length = 0;
  await sandbox.window.fetch('/api/events');
  await sandbox.window.fetch('/api/stage02/files?matter_id=MAT-20261228-001');
  await sandbox.window.fetch('/api/matters?tenant_id=explicit-tenant');
  await sandbox.window.fetch('/assets/flightdeck-core.js');

  storage.set('spatialops_flightdeck_tenant_v1', 'acme-corp');
  await sandbox.window.fetch('/api/matters', { method: 'POST', body: '{}' });

  console.log(JSON.stringify(seen.map((s) => ({
    url: s.input,
    xTenantId: (s.init.headers || {})['X-Tenant-Id'] || null,
  }))));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(CORE_JS_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    rows = json.loads(proc.stdout.strip().splitlines()[-1])
    assert rows[0]["url"] == "/api/events?tenant_id=internal"
    assert rows[0]["xTenantId"] == "internal"
    assert rows[1]["url"] == "/api/stage02/files?matter_id=MAT-20261228-001&tenant_id=internal"
    assert rows[2]["url"] == "/api/matters?tenant_id=explicit-tenant"
    assert rows[3]["url"] == "/assets/flightdeck-core.js"
    assert rows[3]["xTenantId"] is None
    assert rows[4]["url"] == "/api/matters?tenant_id=acme-corp"
    assert rows[4]["xTenantId"] == "acme-corp"


def test_smoke_test_with_tenant_query_appends_only_to_api_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import smoke_test

    monkeypatch.setattr(smoke_test, "TENANT_ID", "acme-smoke")
    assert smoke_test._with_tenant_query("/api/events") == "/api/events?tenant_id=acme-smoke"
    assert (
        smoke_test._with_tenant_query("/api/stage02/files?matter_id=MAT-20991231-001")
        == "/api/stage02/files?matter_id=MAT-20991231-001&tenant_id=acme-smoke"
    )
    assert smoke_test._with_tenant_query("/api/matters?tenant_id=other") == "/api/matters?tenant_id=other"
    assert smoke_test._with_tenant_query("/healthz") == "/healthz"
    assert smoke_test._with_tenant_query("/assets/flightdeck-core.js") == "/assets/flightdeck-core.js"

    monkeypatch.setattr(smoke_test, "TENANT_ID", "")
    assert smoke_test._with_tenant_query("/api/events") == "/api/events"


def test_resolve_request_tenant_id_query_precedence_and_non_admin_pinning() -> None:
    from backend import app as backend_app

    db = backend_app.db

    admin_principal = backend_app.AuthPrincipal(
        user_id="admin-1",
        tenant_id="spatialops-internal",
        role=db.ROLE_INTERNAL_ADMIN,
        allowed_avenues=db.ALL_AVENUES,
        auth_method="legacy_api_token",
    )
    non_admin_principal = backend_app.AuthPrincipal(
        user_id="user-1",
        tenant_id="tenant-a",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # Admin without JWT claim or headers resolves tenant_id from query string
    ok, tid, err = backend_app.resolve_request_tenant_id(
        {},
        principal=admin_principal,
        query={"tenant_id": ["acme-tenant"]},
    )
    assert (ok, tid, err) == (True, "acme-tenant", {})

    # Admin with invalid query tenant_id fails closed
    ok_bad, tid_bad, err_bad = backend_app.resolve_request_tenant_id(
        {},
        principal=admin_principal,
        query={"tenant_id": ["../evil"]},
    )
    assert ok_bad is False
    assert tid_bad == ""
    assert err_bad["error"] == "invalid_tenant_id"

    # Non-admin can never override principal.tenant_id via query string
    ok_user, tid_user, err_user = backend_app.resolve_request_tenant_id(
        {},
        principal=non_admin_principal,
        query={"tenant_id": ["victim-tenant"]},
    )
    assert (ok_user, tid_user, err_user) == (True, "tenant-a", {})


def test_nginx_header_stripping_end_to_end_admin_query_cf_jwt_and_non_admin_rejection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from backend import app as backend_app

    db = backend_app.db

    db_path = tmp_path / "flightdeck.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(tmp_path / "tenant_assets"))
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-secret-token")
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.delenv("OIDC_AUDIENCE", raising=False)
    monkeypatch.delenv("OIDC_JWKS_URL", raising=False)
    db.init_db()

    # Seed a non-default tenant and a tenant-scoped non-admin API key
    db.ensure_tenant("acme-corp", "Acme Corp")
    non_admin_key = db.create_tenant_api_key(
        tenant_id="acme-corp",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        label="acme-operator",
    )["api_key"]

    # Record active db.get_current_tenant_id() inside tenant_scope on a live server
    observed_scopes: list[str] = []
    orig_list_events = db.list_events

    def _spy_list_events(*args: Any, **kwargs: Any) -> Any:
        observed_scopes.append(db.get_current_tenant_id())
        return orig_list_events(*args, **kwargs)

    monkeypatch.setattr(db, "list_events", _spy_list_events)

    # Stub CF Access JWT verification for the verified-JWT admin test
    cf_admin_jwt = _make_fake_jwt({"email": "admin@spatialops.test", "tenant_id": "acme-corp"})

    def _fake_verify_cf(token: str) -> tuple[bool, str, dict[str, Any] | None]:
        if token == cf_admin_jwt:
            return True, "ok", {"email": "admin@spatialops.test", "tenant_id": "acme-corp"}
        return False, "invalid", None

    def _fake_resolve_cf(_claims: dict[str, Any]) -> tuple[Any, str]:
        return (
            backend_app.AuthPrincipal(
                user_id="cf:admin@spatialops.test",
                tenant_id="spatialops-internal",
                role=db.ROLE_INTERNAL_ADMIN,
                allowed_avenues=db.ALL_AVENUES,
                auth_method="cf_access_jwt",
            ),
            "",
        )

    monkeypatch.setattr(backend_app, "verify_cf_access_jwt", _fake_verify_cf)
    monkeypatch.setattr(backend_app, "_resolve_cf_jwt_principal", _fake_resolve_cf)

    server = socketserver.TCPServer(("127.0.0.1", 0), backend_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. Admin GET/POST/PUT with X-Tenant-Id stripped by Nginx succeeds via ?tenant_id=<slug>
        admin_stripped = _apply_nginx_api_stripping(
            {"X-FlightDeck-Token": "admin-secret-token", "X-Tenant-Id": "acme-corp"}
        )
        assert "X-Tenant-Id" not in admin_stripped

        observed_scopes.clear()
        code_ev, body_ev = _http_json(f"{base}/api/events?tenant_id=acme-corp", headers=admin_stripped)
        assert code_ev == 200, body_ev
        assert body_ev["tenant_id"] == "acme-corp"
        assert observed_scopes == ["acme-corp"]

        code_mat, body_mat = _http_json(f"{base}/api/matters?tenant_id=acme-corp", headers=admin_stripped)
        assert code_mat == 200, body_mat

        code_post, body_post = _http_json(
            f"{base}/api/matters?tenant_id=acme-corp",
            method="POST",
            headers=admin_stripped,
            payload={"matter_id": "MAT-20261228-701", "entity": "SpatialOps"},
        )
        assert code_post in (200, 201), body_post
        assert body_post.get("matter_id") == "MAT-20261228-701"

        from backend import branding

        valid_brand = dict(branding.load_static_brand_defaults("it_whitelabel"))
        valid_brand["display_name"] = "Acme Corp Brand"
        code_put, body_put = _http_json(
            f"{base}/api/tenant/brand?tenant_id=acme-corp",
            method="PUT",
            headers=admin_stripped,
            payload=valid_brand,
        )
        assert code_put == 200, body_put

        # 2. Admin WITHOUT JWT tenant claim and WITHOUT tenant_id in header/query/body fails closed (400 missing_tenant_id)
        code_missing, body_missing = _http_json(f"{base}/api/events", headers=admin_stripped)
        assert code_missing == 400, body_missing
        assert body_missing.get("error") == "missing_tenant_id"

        # 3. Admin WITH verified CF Access JWT carrying tenant_id succeeds WITHOUT duplicate query param
        cf_stripped = _apply_nginx_api_stripping(
            {"Cf-Access-Jwt-Assertion": cf_admin_jwt, "X-Tenant-Id": "spoofed-tenant"}
        )
        code_cf, body_cf = _http_json(f"{base}/api/events", headers=cf_stripped)
        assert code_cf == 200, body_cf
        assert body_cf["tenant_id"] == "acme-corp"

        # And conflicting query param against verified CF JWT tenant claim fails closed with 400 tenant_id_mismatch
        code_cf_bad, body_cf_bad = _http_json(f"{base}/api/events?tenant_id=other-tenant", headers=cf_stripped)
        assert code_cf_bad == 400, body_cf_bad
        assert body_cf_bad.get("error") == "tenant_id_mismatch"

        # 4. Non-admin with mismatched ?tenant_id= fails closed with 400 or 403
        non_admin_stripped = _apply_nginx_api_stripping(
            {"X-FlightDeck-Token": non_admin_key, "X-Tenant-Id": "internal"}
        )
        code_na_ev, body_na_ev = _http_json(
            f"{base}/api/events?tenant_id=internal",
            headers=non_admin_stripped,
        )
        assert code_na_ev == 400, body_na_ev
        assert body_na_ev.get("error") == "tenant_id_mismatch"

        code_na_bill, body_na_bill = _http_json(
            f"{base}/api/billing/status?tenant_id=internal",
            headers=non_admin_stripped,
        )
        assert code_na_bill == 403, body_na_bill
        assert body_na_bill.get("error") == "FORBIDDEN_TENANT_SCOPE"
    finally:
        server.shutdown()
        server.server_close()


def test_oidc_fetch_wrapper_and_non_default_tenant_boot_whoami_matter_url() -> None:
    node_script = """
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[1], 'utf8');
const seen = [];
const localMap = new Map();
const sessionMap = new Map();

// Pre-seed OIDC session + non-default tenant in localStorage, with empty _activeTenantId
sessionMap.set(
  'spatialops_flightdeck_oidc_session_v1',
  JSON.stringify({ access_token: 'oidc-admin-tok', expires_at: Math.floor(Date.now() / 1000) + 600 })
);
localMap.set('spatialops_flightdeck_tenant_v1', 'acme-corp');

const sandbox = {
  console,
  Date,
  Math,
  URL,
  URLSearchParams,
  Promise,
  setTimeout,
  clearTimeout,
  localStorage: {
    getItem: (k) => (localMap.has(k) ? localMap.get(k) : null),
    setItem: (k, v) => localMap.set(k, String(v)),
    removeItem: (k) => localMap.delete(k),
  },
  sessionStorage: {
    getItem: (k) => (sessionMap.has(k) ? sessionMap.get(k) : null),
    setItem: (k, v) => sessionMap.set(k, String(v)),
    removeItem: (k) => sessionMap.delete(k),
  },
  location: {
    origin: 'https://ops.spatialops.test',
    hostname: 'ops.spatialops.test',
    pathname: '/',
    search: '',
    href: 'https://ops.spatialops.test/',
  },
  window: {},
  fetch: async (input, init) => {
    seen.push({ input, init: init || {} });
    if (String(input).startsWith('/api/auth/whoami')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ tenant_id: 'spatialops-internal', user_id: 'admin-1', role: 'internal_admin' }),
        text: async () => JSON.stringify({ tenant_id: 'spatialops-internal', user_id: 'admin-1', role: 'internal_admin' }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '{"ok":true}' };
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(src, sandbox);

(async () => {
  seen.length = 0;
  // 1. OIDC session active + empty _activeTenantId: window.fetch still attaches ?tenant_id=acme-corp
  await sandbox.window.fetch('/api/events');
  await sandbox.window.fetch('/api/auth/whoami');

  // 2. hydrateTenantOnBoot preserves non-default tenant from localStorage instead of overwriting with internal
  const bootedTid = await sandbox.window.hydrateTenantOnBoot();
  const activeAfterBoot = sandbox.window.getActiveTenantId();

  // 3. fetchWhoAmI returning spatialops-internal preserves existing non-empty _activeTenantId
  await sandbox.window.fetchWhoAmI();
  const activeAfterWhoAmI = sandbox.window.getActiveTenantId();

  // 4. buildMatterUrl attaches tenant_id for non-default tenant and preserves explicit tenant_id
  const matterUrl = sandbox.buildMatterUrl('/stage_00_capture_intake/code.html', 'MAT-20261228-901');
  const matterUrlExplicit = sandbox.buildMatterUrl('/stage_00_capture_intake/code.html?tenant_id=other', 'MAT-20261228-901');

  // 5. buildMatterUrl does not append tenant_id on default internal tenant
  localMap.delete('spatialops_flightdeck_tenant_v1');
  sandbox.window.setActiveTenantId('internal');
  const matterUrlInternal = sandbox.buildMatterUrl('/stage_00_capture_intake/code.html', 'MAT-20261228-902');

  const urls = seen.map((s) => s.input);
  console.log(JSON.stringify({
    urls,
    bootedTid,
    activeAfterBoot,
    activeAfterWhoAmI,
    matterUrl,
    matterUrlExplicit,
    matterUrlInternal,
  }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(CORE_JS_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "/api/events?tenant_id=acme-corp" in out["urls"]
    assert "/api/auth/whoami" in out["urls"]
    assert all(not u.startswith("/api/auth/") or "tenant_id=" not in u for u in out["urls"])
    assert out["bootedTid"] == "acme-corp"
    assert out["activeAfterBoot"] == "acme-corp"
    assert out["activeAfterWhoAmI"] == "acme-corp"
    assert out["matterUrl"] == "/stage_00_capture_intake/code.html?matter_id=MAT-20261228-901&tenant_id=acme-corp"
    assert out["matterUrlExplicit"] == "/stage_00_capture_intake/code.html?tenant_id=other&matter_id=MAT-20261228-901"
    assert out["matterUrlInternal"] == "/stage_00_capture_intake/code.html?matter_id=MAT-20261228-902"


def test_branding_save_template_defaults_appends_active_non_default_tenant_id() -> None:
    node_script = """
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[1], 'utf8');
const calls = [];
let activeReqTenant = 'acme-corp';
const elements = {
  'input-slug': { value: '' },
};

const sandbox = {
  console,
  Date,
  Math,
  URL,
  URLSearchParams,
  Promise,
  setTimeout,
  clearTimeout,
  encodeURIComponent,
  getRequestTenantId: () => activeReqTenant,
  apiFetch: async (url, opts) => {
    calls.push({ url, opts });
    return { ok: true, status: 200, data: { enabled_templates: [], shared_defaults: {} } };
  },
  document: {
    getElementById: (id) => elements[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
    readyState: 'complete',
  },
  window: {},
};
sandbox.window = sandbox;
sandbox.FlightDeckBranding = {
  containsParentBrand: () => false,
};

// Extract and evaluate saveTemplateDefaults with minimal stubbed closure
const fnStart = src.indexOf('function resolveTemplateDefaultsTenantId(');
const fnEnd = src.indexOf('function renderDossierAssistReview(');
if (fnStart < 0 || fnEnd < 0 || fnEnd <= fnStart) {
  throw new Error('Could not locate saveTemplateDefaults block');
}
const snippet = `
const FB = FlightDeckBranding;
const $ = (id) => document.getElementById(id);
const state = { slug: '', enabledTemplates: ['proposal'], templatesCatalog: [{ name: 'proposal' }], sharedDefaults: { issuer_line: 'Acme' } };
function readFormIntoState() {}
function readTemplateDefaultsIntoState() {}
function writeTemplateDefaultsIntoForm() {}
function renderTemplateSwitches() {}
function showStatus() {}
${src.slice(fnStart, fnEnd)}
this.__saveTemplateDefaults = saveTemplateDefaults;
`;

vm.createContext(sandbox);
vm.runInContext(snippet, sandbox);

(async () => {
  // Case 1: Empty input-slug -> falls back to active non-default getRequestTenantId()
  await sandbox.__saveTemplateDefaults(true);

  // Case 2: Explicit input-slug -> uses explicit slug in URL and payload
  elements['input-slug'].value = 'northwind';
  await sandbox.__saveTemplateDefaults(true);

  // Case 3: Default internal tenant with empty slug -> no ?tenant_id= override
  elements['input-slug'].value = '';
  activeReqTenant = 'internal';
  await sandbox.__saveTemplateDefaults(true);

  console.log(JSON.stringify(calls.map((c) => ({
    url: c.url,
    xTenantId: (c.opts.headers || {})['X-Tenant-Id'] || null,
    payloadTenantId: JSON.parse(c.opts.body).tenant_id || null,
  }))));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(BRANDING_UI_JS_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    rows = json.loads(proc.stdout.strip().splitlines()[-1])
    assert rows[0] == {
        "url": "/api/tenant/template-defaults?tenant_id=acme-corp",
        "xTenantId": "acme-corp",
        "payloadTenantId": "acme-corp",
    }
    assert rows[1] == {
        "url": "/api/tenant/template-defaults?tenant_id=northwind",
        "xTenantId": "northwind",
        "payloadTenantId": "northwind",
    }
    assert rows[2] == {
        "url": "/api/tenant/template-defaults",
        "xTenantId": None,
        "payloadTenantId": None,
    }

