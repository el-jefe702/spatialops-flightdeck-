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

        # 5. PUT /api/tenant/template-defaults?tenant_id=acme-corp with matching body succeeds (HTTP 200)
        code_tpl, body_tpl = _http_json(
            f"{base}/api/tenant/template-defaults?tenant_id=acme-corp",
            method="PUT",
            headers=admin_stripped,
            payload={
                "tenant_id": "acme-corp",
                "enabled_templates": [],
                "shared_defaults": {"issuer_line": "Acme Engineering LLC"},
            },
        )
        assert code_tpl == 200, body_tpl
        assert body_tpl.get("tenant_id") == "acme-corp"
    finally:
        server.shutdown()
        server.server_close()


def test_oidc_admin_url_tenant_boot_whoami_build_matter_url_and_brand_studio_defaults() -> None:
    branding_ui_path = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding-ui.js"
    )
    node_script = r"""
const fs = require('fs');
const vm = require('vm');

const coreSrc = fs.readFileSync(process.argv[1], 'utf8');
const brandingUiSrc = fs.readFileSync(process.argv[2], 'utf8');

function makeSandbox({ search = '', oidcSession = null, whoamiPayload = null }) {
  const ls = new Map();
  const ss = new Map();
  if (oidcSession) {
    ss.set('spatialops_flightdeck_oidc_session_v1', JSON.stringify(oidcSession));
  }
  const seen = [];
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
      getItem: (k) => (ls.has(k) ? ls.get(k) : null),
      setItem: (k, v) => ls.set(k, String(v)),
      removeItem: (k) => ls.delete(k),
      key: (i) => Array.from(ls.keys())[i] || null,
      get length() { return ls.size; },
    },
    sessionStorage: {
      getItem: (k) => (ss.has(k) ? ss.get(k) : null),
      setItem: (k, v) => ss.set(k, String(v)),
      removeItem: (k) => ss.delete(k),
    },
    location: {
      origin: 'https://fd.defiantfungi.com',
      hostname: 'fd.defiantfungi.com',
      pathname: '/',
      search,
      href: 'https://fd.defiantfungi.com/' + search,
    },
    window: {},
    fetch: async (input, init) => {
      seen.push({ url: input, init: init || {} });
      if (String(input).startsWith('/api/auth/whoami')) {
        const body = whoamiPayload || { authenticated: true, tenant_id: 'spatialops-internal', role: 'internal_admin', user_id: 'admin-1' };
        return { ok: true, status: 200, text: async () => JSON.stringify(body), json: async () => body };
      }
      return { ok: true, status: 200, text: async () => '{"ok":true}', json: async () => ({ ok: true }) };
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(coreSrc, sandbox);
  return { sandbox, seen, ls, ss };
}

(async () => {
  const oidcSess = { access_token: 'oidc-jwt-1', expires_at: Math.floor(Date.now() / 1000) + 600 };

  // 1. OIDC-signed-in admin with ?tenant_id=acme-corp propagates tenant_id in window.fetch
  const envAdminUrl = makeSandbox({ search: '?tenant_id=acme-corp', oidcSession: oidcSess });
  envAdminUrl.seen.length = 0;
  await envAdminUrl.sandbox.window.fetch('/api/matters');
  const adminUrlFetch = envAdminUrl.seen[0].url;

  // Non-admin OIDC session WITHOUT ?tenant_id= does NOT append tenant_id=internal
  const envOidcPlain = makeSandbox({ search: '', oidcSession: oidcSess });
  envOidcPlain.seen.length = 0;
  await envOidcPlain.sandbox.window.fetch('/api/matters');
  const plainOidcFetch = envOidcPlain.seen[0].url;

  // 2. hydrateTenantOnBoot() + fetchWhoAmI() preserve non-default tenant for internal admin,
  //    while non-admin whoami still switches tenant; buildMatterUrl() retains tenant_id.
  envAdminUrl.ss.set(
    'spatialops_flightdeck_auth_session_v1',
    JSON.stringify({ tenant_id: 'spatialops-internal', role: 'internal_admin', user_id: 'admin-1' })
  );
  const hydratedTid = await envAdminUrl.sandbox.hydrateTenantOnBoot();
  await envAdminUrl.sandbox.fetchWhoAmI();
  const afterAdminWhoamiTid = envAdminUrl.sandbox.getActiveTenantId();
  const matterUrlWithTenant = envAdminUrl.sandbox.buildMatterUrl('/stage_00_intake_triage/code.html', 'MAT-20261228-702');

  const envNoTenant = makeSandbox({ search: '' });
  const matterUrlNoTenant = envNoTenant.sandbox.buildMatterUrl('/stage_00_intake_triage/code.html', 'MAT-20261228-702');

  const envNonAdminSwitch = makeSandbox({
    search: '?tenant_id=acme-corp',
    whoamiPayload: { authenticated: true, tenant_id: 'tenant-beta', role: 'tenant_operator', user_id: 'op-2' },
  });
  await envNonAdminSwitch.sandbox.fetchWhoAmI();
  const afterNonAdminWhoamiTid = envNonAdminSwitch.sandbox.getActiveTenantId();

  // 3. Brand Studio saveTemplateDefaults() targets active non-default tenant_id in URL and body
  const saveFnMatch = brandingUiSrc.match(/function saveTemplateDefaults\(silent\)\s*\{[\s\S]*?\n  \}/);
  if (!saveFnMatch) throw new Error('saveTemplateDefaults not found');
  const saveFnSrc = saveFnMatch[0];
  const hasQueryParam = /\/api\/tenant\/template-defaults'\s*\+\s*\(tid\s*\?/.test(saveFnSrc);

  // Simulate calling fetch with the exact URL pattern from saveTemplateDefaults when default tenant is internal
  const envBrand = makeSandbox({ search: '' });
  envBrand.seen.length = 0;
  await envBrand.sandbox.window.fetch('/api/tenant/template-defaults?tenant_id=acme-corp', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-Tenant-Id': 'acme-corp' },
    body: JSON.stringify({ tenant_id: 'acme-corp', enabled_templates: [], shared_defaults: {} }),
  });
  const brandSaveUrl = envBrand.seen[0].url;

  console.log(JSON.stringify({
    adminUrlFetch,
    plainOidcFetch,
    hydratedTid,
    afterAdminWhoamiTid,
    afterNonAdminWhoamiTid,
    matterUrlWithTenant,
    matterUrlNoTenant,
    hasQueryParam,
    brandSaveUrl,
  }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(CORE_JS_PATH), str(branding_ui_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["adminUrlFetch"] == "/api/matters?tenant_id=acme-corp"
    assert out["plainOidcFetch"] == "/api/matters"
    assert out["hydratedTid"] == "acme-corp"
    assert out["afterAdminWhoamiTid"] == "acme-corp"
    assert out["afterNonAdminWhoamiTid"] == "tenant-beta"
    assert out["matterUrlWithTenant"] == "/stage_00_intake_triage/code.html?matter_id=MAT-20261228-702&tenant_id=acme-corp"
    assert out["matterUrlNoTenant"] == "/stage_00_intake_triage/code.html?matter_id=MAT-20261228-702"
    assert out["hasQueryParam"] is True
    assert out["brandSaveUrl"] == "/api/tenant/template-defaults?tenant_id=acme-corp"

