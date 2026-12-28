"""Unit and end-to-end tests for OIDC proxy authentication, tenant/avenue RBAC,
frontend PKCE/offline read-only handling, MCP OAuth2 client credentials, Nginx
header forwarding/sanitization, and n8n jwtAuth migration.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import app as flightdeck_app  # noqa: E402
import db  # noqa: E402
import integrations  # noqa: E402


def _load_local_mcp_server() -> Any:
    spec = importlib.util.spec_from_file_location(
        "flightdeck_local_mcp_server",
        REPO_ROOT / "mcp" / "server.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mcp_server = _load_local_mcp_server()


def _make_rs256_signer(seed_offset: int = 0) -> Tuple[Any, Any]:
    """Pure-stdlib RSA-1024 keypair generator + RS256 JWT signer for unit tests."""

    def _next_prime(start: int) -> int:
        n = start | 1
        while True:
            d = n - 1
            r = 0
            while d % 2 == 0:
                d //= 2
                r += 1
            is_prime = True
            for a in (2, 3, 5, 7, 11, 13, 17, 19, 23):
                x = pow(a, d, n)
                if x == 1 or x == n - 1:
                    continue
                for _ in range(r - 1):
                    x = pow(x, 2, n)
                    if x == n - 1:
                        break
                else:
                    is_prime = False
                    break
            if is_prime:
                return n
            n += 2

    p = _next_prime(
        (0xD4B5A7E9C3F1A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F708192A3B << 256)
        + 0x103
        + seed_offset * 0x1000
    )
    q = _next_prime(
        (0xE1F2A3B4C5D6E7F8091A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F70 << 256)
        + 0x209
        + seed_offset * 0x1000
    )
    n = p * q
    e = 65537
    d = pow(e, -1, (p - 1) * (q - 1))

    def _b64url(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    def _make_jwk(kid: str = "oidc-kid-1") -> Dict[str, Any]:
        return {
            "kty": "RSA",
            "kid": kid,
            "alg": "RS256",
            "use": "sig",
            "n": _b64url(n.to_bytes((n.bit_length() + 7) // 8, "big")),
            "e": _b64url(e.to_bytes((e.bit_length() + 7) // 8, "big")),
        }

    def _sign_jwt(header: Dict[str, Any], payload: Dict[str, Any]) -> str:
        h_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        p_b64 = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        k = (n.bit_length() + 7) // 8
        t = flightdeck_app._SHA256_DIGEST_INFO + hashlib.sha256(signing_input).digest()
        em = b"\x00\x01" + (b"\xff" * (k - len(t) - 3)) + b"\x00" + t
        sig_int = pow(int.from_bytes(em, "big"), d, n)
        sig_b64 = _b64url(sig_int.to_bytes(k, "big"))
        return f"{h_b64}.{p_b64}.{sig_b64}"

    return _make_jwk, _sign_jwt


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: Dict[str, str] | None = None,
    payload: Dict[str, Any] | None = None,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json"}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"raw": raw}
        return exc.code, body


def _start_test_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    jwks_keys: List[Dict[str, Any]],
) -> Tuple[ThreadingHTTPServer, str]:
    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

    flightdeck_app.reset_jwks_cache()
    monkeypatch.setenv("OIDC_ISSUER", "https://auth.spatialops.test/realms/flightdeck")
    monkeypatch.setenv("OIDC_AUDIENCE", "flightdeck-api")
    monkeypatch.setenv("OIDC_JWKS_URL", "https://auth.spatialops.test/jwks")
    monkeypatch.setenv("OIDC_MAX_TOKEN_LIFETIME", "900")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.setattr(flightdeck_app, "_fetch_oidc_jwks", lambda url, force_refresh=False: jwks_keys)

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


# ---------------------------------------------------------------------------
# 1. Pure-stdlib OIDC RS256 JWT verification + AuthPrincipal + key rotation
# ---------------------------------------------------------------------------


def test_oidc_rs256_jwt_verification_and_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    make_jwk1, sign1 = _make_rs256_signer(seed_offset=0)
    make_jwk2, sign2 = _make_rs256_signer(seed_offset=1)
    jwk1 = make_jwk1("kid-v1")
    jwk2 = make_jwk2("kid-v2")

    now = int(time.time())
    issuer = "https://auth.spatialops.test/realms/flightdeck"
    audience = "flightdeck-api"
    monkeypatch.setenv("OIDC_ISSUER", issuer)
    monkeypatch.setenv("OIDC_AUDIENCE", audience)
    monkeypatch.setenv("OIDC_JWKS_URL", "https://auth.spatialops.test/jwks")
    monkeypatch.setenv("OIDC_MAX_TOKEN_LIFETIME", "900")
    flightdeck_app.reset_jwks_cache()

    active_keys: List[Dict[str, Any]] = [jwk1]
    refresh_calls: List[bool] = []

    def _fake_fetch(url: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
        refresh_calls.append(force_refresh)
        if force_refresh:
            return [jwk1, jwk2]
        return list(active_keys)

    monkeypatch.setattr(flightdeck_app, "_fetch_oidc_jwks", _fake_fetch)

    base_claims = {
        "iss": issuer,
        "aud": audience,
        "sub": "user-42",
        "email": "ops@acme-fieldit.test",
        "tenant_id": "tenant-acme",
        "role": "tenant_operator",
        "allowed_avenues": ["FieldIT"],
        "iat": now - 10,
        "exp": now + 600,
    }

    # Valid token
    token = sign1({"alg": "RS256", "kid": "kid-v1", "typ": "JWT"}, base_claims)
    ok, principal, err = flightdeck_app.verify_oidc_jwt(token)
    assert ok is True
    assert err == ""
    assert principal is not None
    assert principal.user_id == "user-42"
    assert principal.tenant_id == "tenant-acme"
    assert principal.role == "tenant_operator"
    assert principal.allowed_avenues == ("it_whitelabel",)
    assert principal.can_access_avenue("FieldIT") is True
    assert principal.can_access_avenue("SpatialOps") is False
    assert principal.auth_source == "oidc"

    # Expired token -> rejected
    expired_token = sign1(
        {"alg": "RS256", "kid": "kid-v1"},
        {**base_claims, "iat": now - 700, "exp": now - 120},
    )
    ok, principal, err = flightdeck_app.verify_oidc_jwt(expired_token)
    assert ok is False
    assert principal is None
    assert "expired" in err.lower()

    # Lifetime > 900s (15 min) -> rejected
    long_lived = sign1(
        {"alg": "RS256", "kid": "kid-v1"},
        {**base_claims, "iat": now, "exp": now + 3600},
    )
    ok, principal, err = flightdeck_app.verify_oidc_jwt(long_lived)
    assert ok is False
    assert "lifetime" in err.lower()

    # Tampered payload -> rejected
    parts = token.split(".")
    tampered_payload = base64.urlsafe_b64encode(
        json.dumps({**base_claims, "role": "internal_admin"}).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    tampered = f"{parts[0]}.{tampered_payload}.{parts[2]}"
    ok, _, err = flightdeck_app.verify_oidc_jwt(tampered)
    assert ok is False
    assert "signature" in err.lower()

    # Wrong audience -> rejected
    wrong_aud = sign1({"alg": "RS256", "kid": "kid-v1"}, {**base_claims, "aud": "other-api"})
    ok, _, err = flightdeck_app.verify_oidc_jwt(wrong_aud)
    assert ok is False
    assert "audience" in err.lower()

    # Wrong issuer -> rejected
    wrong_iss = sign1({"alg": "RS256", "kid": "kid-v1"}, {**base_claims, "iss": "https://evil.test"})
    ok, _, err = flightdeck_app.verify_oidc_jwt(wrong_iss)
    assert ok is False
    assert "issuer" in err.lower()

    # Missing tenant_id or unknown role -> rejected
    no_tenant = sign1({"alg": "RS256", "kid": "kid-v1"}, {k: v for k, v in base_claims.items() if k != "tenant_id"})
    ok, _, err = flightdeck_app.verify_oidc_jwt(no_tenant)
    assert ok is False
    assert "tenant_id" in err.lower()

    bad_role = sign1({"alg": "RS256", "kid": "kid-v1"}, {**base_claims, "role": "superuser"})
    ok, _, err = flightdeck_app.verify_oidc_jwt(bad_role)
    assert ok is False
    assert "role" in err.lower()

    # Key rotation: kid-v2 not in initial JWKS -> triggers force_refresh=True and verifies
    refresh_calls.clear()
    rotated = sign2({"alg": "RS256", "kid": "kid-v2"}, base_claims)
    ok, principal, err = flightdeck_app.verify_oidc_jwt(rotated)
    assert ok is True
    assert principal is not None
    assert refresh_calls == [False, True]


# ---------------------------------------------------------------------------
# 2. Internal operational routes restricted to role=internal_admin (HTTP 403)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role",
    ["tenant_operator", "tenant_admin", "tenant_viewer", "m2m_worker"],
)
def test_internal_admin_routes_return_403_for_non_admin_roles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    role: str,
) -> None:
    make_jwk, sign = _make_rs256_signer()
    server, base_url = _start_test_server(monkeypatch, tmp_path, [make_jwk("kid-1")])
    try:
        now = int(time.time())
        jwt_token = sign(
            {"alg": "RS256", "kid": "kid-1"},
            {
                "iss": "https://auth.spatialops.test/realms/flightdeck",
                "aud": "flightdeck-api",
                "sub": f"user-{role}",
                "tenant_id": "tenant-acme",
                "role": role,
                "allowed_avenues": ["FieldIT", "SpatialOps"],
                "iat": now - 5,
                "exp": now + 600,
            },
        )
        headers = {"Authorization": f"Bearer {jwt_token}"}

        checks = [
            ("POST", "/api/rsi/run", {"dry_run": True}),
            ("GET", "/api/rsi/status", None),
            ("GET", "/api/esp32/hud", None),
            ("GET", "/api/ollama/tags", None),
            ("POST", "/api/ollama/embeddings", {"model": "nomic-embed-text", "prompt": "hi"}),
            ("POST", "/api/ollama/chat", {"model": "llama3", "messages": [{"role": "user", "content": "hi"}]}),
        ]
        for method, route, body in checks:
            status, resp = _http_json(f"{base_url}{route}", method=method, headers=headers, payload=body)
            assert status == 403, f"Expected 403 for {role} on {method} {route}, got {status}: {resp}"
            assert resp.get("error") in ("FORBIDDEN", "FORBIDDEN_ADMIN_ONLY")
    finally:
        server.shutdown()
        server.server_close()


def test_internal_admin_and_public_endpoints_succeed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    make_jwk, sign = _make_rs256_signer()
    server, base_url = _start_test_server(monkeypatch, tmp_path, [make_jwk("kid-1")])
    try:
        # Public liveness and OIDC discovery endpoints require no auth
        status, health = _http_json(f"{base_url}/api/health")
        assert status == 200
        assert health.get("status") == "ok"

        status, cfg = _http_json(f"{base_url}/api/auth/config")
        assert status == 200
        assert "enabled" in cfg
        assert cfg["issuer"] == "https://auth.spatialops.test/realms/flightdeck"
        assert cfg["audience"] == "flightdeck-api"

        # Unauthenticated protected route -> 401
        status, err = _http_json(f"{base_url}/api/matters")
        assert status == 401
        assert err.get("error") == "OIDC_REQUIRED"

        # internal_admin succeeds on /api/auth/me, /api/rsi/status, /api/esp32/hud
        now = int(time.time())
        admin_jwt = sign(
            {"alg": "RS256", "kid": "kid-1"},
            {
                "iss": "https://auth.spatialops.test/realms/flightdeck",
                "aud": "flightdeck-api",
                "sub": "admin-01",
                "email": "boss@spatialops.test",
                "tenant_id": "spatialops-internal",
                "role": "internal_admin",
                "allowed_avenues": ["*"],
                "iat": now - 5,
                "exp": now + 600,
            },
        )
        admin_headers = {"Authorization": f"Bearer {admin_jwt}"}

        status, me = _http_json(f"{base_url}/api/auth/me", headers=admin_headers)
        assert status == 200
        assert me["role"] == "internal_admin"
        assert me["tenant_id"] == "spatialops-internal"
        assert me["user_id"] == "admin-01"

        status, hud = _http_json(f"{base_url}/api/esp32/hud", headers=admin_headers)
        assert status == 200
        assert "mid" in hud

        status, rsi_status = _http_json(f"{base_url}/api/rsi/status", headers=admin_headers)
        assert status == 200
        assert isinstance(rsi_status, dict)
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 3. End-to-end tenant isolation and avenue RBAC across live HTTP server
# ---------------------------------------------------------------------------


def test_end_to_end_external_tenant_isolation_and_avenue_rbac(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    make_jwk, sign = _make_rs256_signer()
    server, base_url = _start_test_server(monkeypatch, tmp_path, [make_jwk("kid-1")])
    try:
        for tid in ("tenant-acme", "tenant-beta"):
            db.upsert_subscription(
                tid,
                plan_id="fieldit_pro",
                status="active",
                provisioned=True,
                current_period_end="2099-12-31T23:59:59+00:00",
            )
        # Seed a matter belonging to another tenant (tenant-beta)
        db.create_matter(
            "tenant-beta",
            "MAT-20261225-901",
            entity="FieldIT",
            intake_summary="Beta secret matter",
        )

        now = int(time.time())
        acme_op_jwt = sign(
            {"alg": "RS256", "kid": "kid-1"},
            {
                "iss": "https://auth.spatialops.test/realms/flightdeck",
                "aud": "flightdeck-api",
                "sub": "acme-op-1",
                "tenant_id": "tenant-acme",
                "role": "tenant_operator",
                "allowed_avenues": ["FieldIT"],
                "iat": now - 5,
                "exp": now + 600,
            },
        )
        acme_viewer_jwt = sign(
            {"alg": "RS256", "kid": "kid-1"},
            {
                "iss": "https://auth.spatialops.test/realms/flightdeck",
                "aud": "flightdeck-api",
                "sub": "acme-viewer-1",
                "tenant_id": "tenant-acme",
                "role": "tenant_viewer",
                "allowed_avenues": ["FieldIT"],
                "iat": now - 5,
                "exp": now + 600,
            },
        )
        op_headers = {"Authorization": f"Bearer {acme_op_jwt}"}
        viewer_headers = {"Authorization": f"Bearer {acme_viewer_jwt}"}

        # 1) External FieldIT operator creates a FieldIT matter -> 201, tagged with tenant-acme
        status, created = _http_json(
            f"{base_url}/api/matters",
            method="POST",
            headers=op_headers,
            payload={
                "matter_id": "MAT-20261225-801",
                "entity": "FieldIT",
                "intake_summary": "Acme FieldIT roof survey",
            },
        )
        assert status == 201, f"Expected 201, got {status}: {created}"
        assert created["matter_id"] == "MAT-20261225-801"
        assert created["tenant_id"] == "tenant-acme"

        # 2) Same operator tries to create a SpatialOps matter -> 403 FORBIDDEN
        status, denied_avenue = _http_json(
            f"{base_url}/api/matters",
            method="POST",
            headers=op_headers,
            payload={
                "matter_id": "MAT-20261225-802",
                "entity": "SpatialOps",
                "intake_summary": "Unauthorized SpatialOps avenue",
            },
        )
        assert status == 403
        assert denied_avenue.get("error") in ("FORBIDDEN", "AVENUE_FORBIDDEN", "FORBIDDEN_AVENUE")

        # 3) GET /api/matters only returns tenant-acme matters (never tenant-beta)
        status, listing = _http_json(f"{base_url}/api/matters", headers=op_headers)
        assert status == 200
        returned_ids = [m["matter_id"] for m in listing["matters"]]
        assert returned_ids == ["MAT-20261225-801"]
        assert "MAT-20261225-901" not in returned_ids

        # 4) Cross-tenant read & write on MAT-20261225-901 -> 403 FORBIDDEN
        for method, route, body in [
            ("GET", "/api/state?matter_id=MAT-20261225-901", None),
            ("GET", "/api/events?matter_id=MAT-20261225-901", None),
            ("GET", "/api/stage02/files?matter_id=MAT-20261225-901", None),
            ("POST", "/api/state", {"matter_id": "MAT-20261225-901", "intake_summary": "hijack"}),
            ("POST", "/api/matters/MAT-20261225-901/reinject", {}),
        ]:
            status, denied = _http_json(f"{base_url}{route}", method=method, headers=op_headers, payload=body)
            assert status == 403, f"Expected 403 for cross-tenant {method} {route}, got {status}: {denied}"
            assert denied.get("error") in ("FORBIDDEN", "TENANT_FORBIDDEN", "FORBIDDEN_TENANT_SCOPE")

        # 5) tenant_viewer can read own tenant's matter but cannot mutate (403 FORBIDDEN)
        status, viewer_state = _http_json(
            f"{base_url}/api/state?matter_id=MAT-20261225-801",
            headers=viewer_headers,
        )
        assert status == 200
        assert viewer_state["matter_id"] == "MAT-20261225-801"

        status, viewer_denied = _http_json(
            f"{base_url}/api/state",
            method="POST",
            headers=viewer_headers,
            payload={"matter_id": "MAT-20261225-801", "intake_summary": "viewer write"},
        )
        assert status == 403
        assert viewer_denied.get("error") in ("FORBIDDEN", "WRITE_FORBIDDEN", "FORBIDDEN_READ_ONLY")
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 4. Frontend JS OIDC PKCE, Bearer attachment, 401 refresh, offline read-only
# ---------------------------------------------------------------------------


def test_frontend_oidc_pkce_refresh_and_offline_read_only() -> None:
    core_js = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-core.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const crypto = require('crypto');

const src = fs.readFileSync(process.argv[1], 'utf8');

function createHarness() {
  const storage = new Map();
  const fetchCalls = [];
  const redirects = [];
  let fetchResponder = null;

  const sandbox = {
    console,
    Date,
    Math,
    URL,
    URLSearchParams,
    Promise,
    Uint8Array,
    TextEncoder,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    setTimeout,
    clearTimeout,
    sessionStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    crypto: {
      getRandomValues: (arr) => {
        const buf = crypto.randomBytes(arr.length);
        for (let i = 0; i < arr.length; i++) arr[i] = buf[i];
        return arr;
      },
      subtle: {
        digest: async (alg, data) => {
          const h = crypto.createHash('sha256').update(Buffer.from(data)).digest();
          return h.buffer.slice(h.byteOffset, h.byteOffset + h.byteLength);
        },
      },
    },
    location: {
      origin: 'https://flightdeck.spatialops.test',
      pathname: '/dashboard/',
      search: '',
      href: 'https://flightdeck.spatialops.test/dashboard/',
      assign: (url) => { redirects.push(url); },
    },
    history: {
      replaceState: (_s, _t, url) => { sandbox.location.pathname = url; sandbox.location.search = ''; },
    },
    window: {},
    fetch: async (url, init) => {
      fetchCalls.push({ url, init: init || {} });
      return fetchResponder(url, init || {});
    },
  };
  sandbox.window = sandbox;
  sandbox.window.__FLIGHTDECK_OIDC_CONFIG__ = {
    enabled: true,
    client_id: 'flightdeck-web',
    authorize_url: 'https://auth.spatialops.test/auth',
    token_url: 'https://auth.spatialops.test/token',
    scopes: 'openid profile email',
    max_token_lifetime_seconds: 900,
  };
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);
  return { sandbox, storage, fetchCalls, redirects, setResponder: (fn) => { fetchResponder = fn; } };
}

(async () => {
  // Test A: PKCE login redirect + callback code exchange
  const h1 = createHarness();
  await h1.sandbox.FlightDeckAuth.init();
  await h1.sandbox.FlightDeckAuth.startLogin();
  if (h1.redirects.length !== 1) throw new Error('expected 1 redirect');
  const authUrl = new URL(h1.redirects[0]);
  if (authUrl.searchParams.get('code_challenge_method') !== 'S256') throw new Error('missing S256');
  const state = authUrl.searchParams.get('state');
  if (!state) throw new Error('missing state');

  function jsonResp(status, obj) {
    const raw = JSON.stringify(obj);
    return {
      ok: status >= 200 && status < 300,
      status,
      text: async () => raw,
      json: async () => obj,
    };
  }

  // Simulate callback return
  h1.sandbox.location.search = `?code=auth-code-123&state=${encodeURIComponent(state)}`;
  h1.setResponder(async (url, init) => {
    if (url === 'https://auth.spatialops.test/token') {
      return jsonResp(200, {
        access_token: 'jwt-initial',
        refresh_token: 'rt-initial',
        expires_in: 1800,
      });
    }
    throw new Error('unexpected url ' + url);
  });
  const handled = await h1.sandbox.FlightDeckAuth.handleCallback();
  if (!handled || !handled.ok) throw new Error('callback not handled: ' + JSON.stringify(handled));
  const sess = h1.sandbox.FlightDeckAuth.getSession();
  if (!sess || sess.access_token !== 'jwt-initial') throw new Error('token not stored');

  // Test B: apiFetch attaches Bearer token, refreshes on 401, and retries once
  let apiAttempts = 0;
  h1.setResponder(async (url, init) => {
    if (url === 'https://auth.spatialops.test/token') {
      return jsonResp(200, {
        access_token: 'jwt-refreshed',
        refresh_token: 'rt-refreshed',
        expires_in: 600,
      });
    }
    apiAttempts++;
    const authHeader = (init.headers || {}).Authorization;
    if (apiAttempts === 1) {
      if (authHeader !== 'Bearer jwt-initial') throw new Error('expected initial bearer, got ' + authHeader);
      return jsonResp(401, { error: 'OIDC_JWT_INVALID' });
    }
    if (authHeader !== 'Bearer jwt-refreshed') throw new Error('expected refreshed bearer, got ' + authHeader);
    return jsonResp(200, { status: 'ok', matters: [] });
  });
  const res = await h1.sandbox.apiFetch('/api/matters');
  if (res.status !== 200 || apiAttempts !== 2) throw new Error('401 refresh retry failed');

  // Test C: Offline-first read-only degradation (mutations fail closed with 503)
  h1.sandbox.FlightDeckAuth.setSession({
    access_token: 'jwt-expired',
    refresh_token: 'rt-offline',
    expires_at: Math.floor(Date.now() / 1000) - 60,
  });

  h1.setResponder(async (url, init) => {
    if (url === 'https://auth.spatialops.test/token') {
      throw new TypeError('Failed to fetch');
    }
    return jsonResp(200, { offline_ok: true });
  });

  const postRes = await h1.sandbox.apiFetch('/api/matters', {
    method: 'POST',
    body: JSON.stringify({ entity: 'FieldIT' }),
  });
  if (postRes.status !== 503) throw new Error('expected 503 fail-closed on POST, got ' + postRes.status);
  const postData = postRes.data || {};
  if (postData.error !== 'OIDC_UNREACHABLE_READ_ONLY') throw new Error('wrong error code ' + postData.error);
  if (!h1.sandbox.FlightDeckAuth.isOfflineReadOnly()) throw new Error('expected offlineReadOnly flag');

  const getRes = await h1.sandbox.apiFetch('/api/matters');
  if (getRes.offlineReadOnly !== true || getRes.status !== 0) {
    throw new Error('expected read-only GET to degrade cleanly to offlineReadOnly status=0, got ' + JSON.stringify(getRes));
  }
  if (h1.redirects.length !== 1) throw new Error('offline GET should not redirect away from cached UI');

  console.log('ALL_FRONTEND_OIDC_CHECKS_PASSED');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(core_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL_FRONTEND_OIDC_CHECKS_PASSED" in proc.stdout


# ---------------------------------------------------------------------------
# 5. MCP server OAuth2 client_credentials acquisition, caching, and 401 retry
# ---------------------------------------------------------------------------


def test_mcp_server_oauth2_client_credentials_and_401_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp_server.reset_oidc_token_cache()
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("OIDC_TOKEN_URL", "https://auth.spatialops.test/token")
    monkeypatch.setenv("OIDC_CLIENT_ID", "flightdeck-mcp")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "super-secret-m2m")
    monkeypatch.setenv("OIDC_AUDIENCE", "flightdeck-api")

    token_calls: List[str] = []
    api_auth_headers: List[str] = []
    token_seq = iter(["m2m-jwt-1", "m2m-jwt-2"])

    class _FakeResp:
        def __init__(self, payload: Dict[str, Any]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    api_call_count = {"n": 0}

    def _fake_urlopen(req: urllib.request.Request, timeout: int = 30) -> _FakeResp:
        if req.full_url == "https://auth.spatialops.test/token":
            body = req.data.decode("utf-8") if req.data else ""
            assert "grant_type=client_credentials" in body
            assert "client_id=flightdeck-mcp" in body
            tok = next(token_seq)
            token_calls.append(tok)
            return _FakeResp({"access_token": tok, "expires_in": 600})

        api_call_count["n"] += 1
        auth_header = req.get_header("Authorization") or ""
        api_auth_headers.append(auth_header)
        # Third API call simulates an expired token returning 401 -> triggers refresh + retry
        if api_call_count["n"] == 3:
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                hdrs={},  # type: ignore[arg-type]
                fp=io.BytesIO(b'{"error":"OIDC_JWT_INVALID"}'),
            )
        return _FakeResp({"ok": True, "call": api_call_count["n"]})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    # First two calls reuse cached token m2m-jwt-1
    r1 = mcp_server._http("GET", "/api/matters")
    r2 = mcp_server._http("GET", "/api/matters")
    assert r1["ok"] is True and r2["ok"] is True
    assert token_calls == ["m2m-jwt-1"]
    assert api_auth_headers == ["Bearer m2m-jwt-1", "Bearer m2m-jwt-1"]

    # Third call hits 401 -> refreshes to m2m-jwt-2 and retries transparently
    r3 = mcp_server._http("GET", "/api/matters")
    assert r3["ok"] is True
    assert token_calls == ["m2m-jwt-1", "m2m-jwt-2"]
    assert api_auth_headers[-2:] == ["Bearer m2m-jwt-1", "Bearer m2m-jwt-2"]


# ---------------------------------------------------------------------------
# 6. Nginx Authorization forwarding & spoofable header stripping
# ---------------------------------------------------------------------------


def test_nginx_conf_forwards_authorization_and_strips_spoofable_headers() -> None:
    nginx_raw = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    proxy_snippet = (REPO_ROOT / "nginx-proxy-headers.conf").read_text(encoding="utf-8")
    nginx_text = nginx_raw.replace("include /etc/nginx/snippets/proxy-api-headers.conf;", proxy_snippet)
    assert "proxy_set_header Authorization $http_authorization;" in nginx_text
    assert "proxy_pass_header Authorization;" in nginx_text
    for spoofable in (
        "X-Forwarded-User",
        "X-Auth-Request-User",
        "X-Auth-Request-Email",
        "X-Tenant-Id",
        "X-User-Role",
    ):
        assert f'proxy_set_header {spoofable} "";' in nginx_text
    # Cloudflare Access sanitization remains intact
    assert "proxy_set_header Cf-Access-Jwt-Assertion $proxy_cf_access_jwt;" in nginx_text
    assert "proxy_set_header Cf-Ray $proxy_cf_ray;" in nginx_text


# ---------------------------------------------------------------------------
# 7. n8n workflows migrated to jwtAuth & outbound OAuth2 client credentials
# ---------------------------------------------------------------------------


def test_n8n_workflows_migrated_to_jwt_auth_and_no_static_header_auth() -> None:
    for wf_name in (
        "WF_01_Lock_Gate_Planner.json",
        "WF_03_Rev_Invoicer.json",
        "WF_05_RSI_Audit.json",
    ):
        wf_path = REPO_ROOT / "n8n" / wf_name
        raw = wf_path.read_text(encoding="utf-8")
        assert "gXO4TxzGWO2SBo5R" not in raw, f"{wf_name} still references static headerAuth credential"
        data = json.loads(raw)
        webhook_nodes = [
            node for node in data.get("nodes", [])
            if node.get("type") == "n8n-nodes-base.webhook"
        ]
        assert webhook_nodes, f"{wf_name} has no webhook trigger node"
        for node in webhook_nodes:
            assert node.get("parameters", {}).get("authentication") == "headerAuth", (
                f"{wf_name} webhook node {node.get('name')} must use headerAuth"
            )
            assert "credentials" not in node, (
                f"{wf_name} webhook node {node.get('name')} must not commit credentials"
            )


def test_outbound_n8n_webhook_uses_oauth2_client_credentials_jwt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.spatialops.test/webhook/wf01")
    monkeypatch.setenv("N8N_WEBHOOK_ALLOWED_HOSTS", "n8n.spatialops.test")
    monkeypatch.setenv("N8N_OIDC_TOKEN_URL", "https://auth.spatialops.test/token")
    monkeypatch.setenv("N8N_OIDC_CLIENT_ID", "flightdeck-n8n-caller")
    monkeypatch.setenv("N8N_OIDC_CLIENT_SECRET", "n8n-secret")
    monkeypatch.setenv("N8N_OIDC_AUDIENCE", "flightdeck-n8n")
    monkeypatch.delenv("N8N_WEBHOOK_TOKEN", raising=False)

    seen_headers: Dict[str, str] = {}

    class _FakeResp:
        status = 200

        def __init__(self, payload: Dict[str, Any]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_urlopen(req: urllib.request.Request, timeout: int = 10) -> _FakeResp:
        if req.full_url == "https://auth.spatialops.test/token":
            return _FakeResp({"access_token": "n8n-m2m-jwt", "expires_in": 300})
        seen_headers["Authorization"] = req.get_header("Authorization") or ""
        return _FakeResp({"accepted": True})

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    result = integrations._post_n8n_webhook({"matter_id": "MAT-20261225-001"})
    assert result.get("status") == 200
    assert seen_headers["Authorization"] == "Bearer n8n-m2m-jwt"


# ---------------------------------------------------------------------------
# 8. OIDC discovery, Keycloak fallback defaults, token proxy, boot wiring
# ---------------------------------------------------------------------------


def test_oidc_discovery_caching_env_overrides_and_keycloak_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import auth as auth_mod

    make_jwk, sign = _make_rs256_signer(seed_offset=3)
    jwk = make_jwk("kid-disc")
    kc_issuer = "https://sso.spatialops.test/realms/spatialops-flightdeck"

    flightdeck_app.reset_jwks_cache()
    monkeypatch.setenv("OIDC_ISSUER", kc_issuer)
    monkeypatch.setenv("OIDC_AUDIENCE", "flightdeck-api")
    monkeypatch.setenv("OIDC_CLIENT_ID", "flightdeck-spa")
    for var in ("OIDC_AUTHORIZE_URL", "OIDC_TOKEN_URL", "OIDC_JWKS_URL", "OIDC_REDIRECT_URI"):
        monkeypatch.delenv(var, raising=False)

    discovery_calls: List[str] = []

    class _FakeResp:
        def __init__(self, payload: Dict[str, Any]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_discovery_urlopen(req: urllib.request.Request, timeout: float = 5.0) -> _FakeResp:
        discovery_calls.append(req.full_url)
        return _FakeResp(
            {
                "issuer": kc_issuer,
                "authorization_endpoint": f"{kc_issuer}/custom/auth",
                "token_endpoint": f"{kc_issuer}/custom/token",
                "jwks_uri": f"{kc_issuer}/custom/certs",
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _fake_discovery_urlopen)

    assert auth_mod.resolve_oidc_authorize_url() == f"{kc_issuer}/custom/auth"
    assert auth_mod.resolve_oidc_token_url() == f"{kc_issuer}/custom/token"
    assert auth_mod.resolve_oidc_jwks_url() == f"{kc_issuer}/custom/certs"
    # Discovery metadata was cached across all three endpoint resolutions
    assert discovery_calls == [f"{kc_issuer}/.well-known/openid-configuration"]

    # Explicit env overrides take precedence without extra discovery calls
    monkeypatch.setenv("OIDC_AUTHORIZE_URL", "https://override.test/auth")
    monkeypatch.setenv("OIDC_TOKEN_URL", "https://override.test/token")
    monkeypatch.setenv("OIDC_JWKS_URL", "https://override.test/jwks")
    assert auth_mod.resolve_oidc_authorize_url() == "https://override.test/auth"
    assert auth_mod.resolve_oidc_token_url() == "https://override.test/token"
    assert auth_mod.resolve_oidc_jwks_url() == "https://override.test/jwks"
    assert len(discovery_calls) == 1

    # Discovery failure -> Keycloak /realms/ fallback defaults + verify_oidc_jwt uses Keycloak certs URL
    for var in ("OIDC_AUTHORIZE_URL", "OIDC_TOKEN_URL", "OIDC_JWKS_URL"):
        monkeypatch.delenv(var, raising=False)
    flightdeck_app.reset_jwks_cache()

    def _failing_urlopen(req: urllib.request.Request, timeout: float = 5.0) -> Any:
        raise urllib.error.URLError("dns unavailable")

    monkeypatch.setattr(urllib.request, "urlopen", _failing_urlopen)
    assert auth_mod.resolve_oidc_authorize_url() == f"{kc_issuer}/protocol/openid-connect/auth"
    assert auth_mod.resolve_oidc_token_url() == f"{kc_issuer}/protocol/openid-connect/token"
    assert auth_mod.resolve_oidc_jwks_url() == f"{kc_issuer}/protocol/openid-connect/certs"

    seen_jwks_urls: List[str] = []

    def _capture_jwks(url: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
        seen_jwks_urls.append(url)
        return [jwk]

    monkeypatch.setattr(flightdeck_app, "_fetch_oidc_jwks", _capture_jwks)
    now = int(time.time())
    kc_jwt = sign(
        {"alg": "RS256", "kid": "kid-disc"},
        {
            "iss": kc_issuer,
            "aud": "flightdeck-api",
            "sub": "kc-user-1",
            "tenant_id": "tenant-acme",
            "role": "tenant_operator",
            "allowed_avenues": ["FieldIT"],
            "iat": now - 5,
            "exp": now + 600,
        },
    )
    ok, principal, err = flightdeck_app.verify_oidc_jwt(kc_jwt)
    assert ok is True, err
    assert principal is not None and principal.user_id == "kc-user-1"
    assert seen_jwks_urls == [f"{kc_issuer}/protocol/openid-connect/certs"]

    # Non-Keycloak issuer falls back to generic Auth0-style paths when discovery fails
    flightdeck_app.reset_jwks_cache()
    generic_issuer = "https://tenant.auth0.test"
    monkeypatch.setenv("OIDC_ISSUER", generic_issuer)
    assert auth_mod.resolve_oidc_authorize_url() == f"{generic_issuer}/authorize"
    assert auth_mod.resolve_oidc_token_url() == f"{generic_issuer}/oauth/token"
    assert auth_mod.resolve_oidc_jwks_url() == f"{generic_issuer}/.well-known/jwks.json"


def test_same_origin_token_proxy_and_multitenant_auth_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    make_jwk, _ = _make_rs256_signer()
    server, base_url = _start_test_server(monkeypatch, tmp_path, [make_jwk("kid-1")])
    try:
        upstream_token_url = "https://sso.spatialops.test/realms/flightdeck/protocol/openid-connect/token"
        monkeypatch.setenv("OIDC_CLIENT_ID", "flightdeck-spa")
        monkeypatch.setenv("OIDC_TOKEN_URL", upstream_token_url)
        monkeypatch.setenv("OIDC_AUTHORIZE_URL", "https://sso.spatialops.test/realms/flightdeck/protocol/openid-connect/auth")
        monkeypatch.setenv("OIDC_REDIRECT_URI", "https://fd.defiantfungi.com/")

        # 1) /api/auth/config returns same-origin /api/auth/oidc/token and derives tenant redirect_uri
        status, primary_cfg = _http_json(
            f"{base_url}/api/auth/config",
            headers={"X-Forwarded-Host": "fd.defiantfungi.com", "X-Forwarded-Proto": "https"},
        )
        assert status == 200
        assert primary_cfg["enabled"] is True
        assert primary_cfg["token_url"] == "/api/auth/oidc/token"
        assert primary_cfg["redirect_uri"] == "https://fd.defiantfungi.com/"

        status, tenant_cfg = _http_json(
            f"{base_url}/api/auth/config",
            headers={"X-Forwarded-Host": "acme.fieldit.app", "X-Forwarded-Proto": "https"},
        )
        assert status == 200
        assert tenant_cfg["token_url"] == "/api/auth/oidc/token"
        assert tenant_cfg["redirect_uri"] == "https://acme.fieldit.app/"

        monkeypatch.delenv("OIDC_REDIRECT_URI", raising=False)
        status, unset_cfg = _http_json(
            f"{base_url}/api/auth/config",
            headers={"X-Forwarded-Host": "bravo.fieldit.app", "X-Forwarded-Proto": "https"},
        )
        assert status == 200
        assert unset_cfg["redirect_uri"] == "https://bravo.fieldit.app/"

        # 2) POST /api/auth/oidc/token forwards authorization_code and refresh_token strictly to upstream_token_url
        proxied_calls: List[Tuple[str, Dict[str, List[str]]]] = []
        real_urlopen = urllib.request.urlopen

        class _FakeUpstreamResp:
            status = 200

            def __init__(self, payload: Dict[str, Any]) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> "_FakeUpstreamResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        def _intercept_urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
            url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
            if url.startswith(base_url):
                return real_urlopen(req, *args, **kwargs)
            body_text = req.data.decode("utf-8") if getattr(req, "data", None) else ""
            proxied_calls.append((url, urllib.parse.parse_qs(body_text)))
            form = urllib.parse.parse_qs(body_text)
            gt = form.get("grant_type", [""])[0]
            if gt == "authorization_code":
                return _FakeUpstreamResp({"access_token": "proxied-jwt-1", "refresh_token": "proxied-rt-1", "expires_in": 900})
            return _FakeUpstreamResp({"access_token": "proxied-jwt-2", "refresh_token": "proxied-rt-2", "expires_in": 900})

        monkeypatch.setattr(urllib.request, "urlopen", _intercept_urlopen)

        def _post_form(form_dict: Dict[str, str]) -> Tuple[int, Dict[str, Any]]:
            encoded = urllib.parse.urlencode(form_dict).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/api/auth/oidc/token",
                data=encoded,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                method="POST",
            )
            try:
                with real_urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        # authorization_code grant (even with injected SSRF target_url param -> stripped and ignored)
        code, tok_resp = _post_form(
            {
                "grant_type": "authorization_code",
                "client_id": "flightdeck-spa",
                "code": "auth-code-99",
                "code_verifier": "pkce-verifier-99",
                "redirect_uri": "https://acme.fieldit.app/",
                "token_url": "https://evil.attacker.test/steal",
            }
        )
        assert code == 200
        assert tok_resp["access_token"] == "proxied-jwt-1"
        assert len(proxied_calls) == 1
        assert proxied_calls[0][0] == upstream_token_url
        assert "token_url" not in proxied_calls[0][1]
        assert proxied_calls[0][1]["code"] == ["auth-code-99"]

        # refresh_token grant
        code, ref_resp = _post_form(
            {
                "grant_type": "refresh_token",
                "client_id": "flightdeck-spa",
                "refresh_token": "proxied-rt-1",
                "scope": "openid profile email",
            }
        )
        assert code == 200
        assert ref_resp["access_token"] == "proxied-jwt-2"
        assert len(proxied_calls) == 2
        assert proxied_calls[1][0] == upstream_token_url
        assert proxied_calls[1][1]["refresh_token"] == ["proxied-rt-1"]

        # Fail-closed rejections (must NOT hit upstream)
        for bad_form, expected_code, expected_err in [
            ({"grant_type": "client_credentials", "client_id": "flightdeck-spa"}, 400, "unsupported_grant_type"),
            ({"grant_type": "password", "client_id": "flightdeck-spa"}, 400, "unsupported_grant_type"),
            ({"grant_type": "refresh_token", "client_id": "wrong-client", "refresh_token": "rt"}, 400, "invalid_client"),
            ({"grant_type": "authorization_code", "client_id": "flightdeck-spa", "code": "c"}, 400, "invalid_request"),
            ({"grant_type": "refresh_token", "client_id": "flightdeck-spa"}, 400, "invalid_request"),
        ]:
            st, err_body = _post_form(bad_form)
            assert st == expected_code, f"Expected {expected_code} for {bad_form}, got {st}: {err_body}"
            assert err_body.get("error") == expected_err
        assert len(proxied_calls) == 2

        # Unconfigured OIDC -> fail closed 503
        monkeypatch.delenv("OIDC_ISSUER", raising=False)
        monkeypatch.delenv("OIDC_AUDIENCE", raising=False)
        st, err_body = _post_form({"grant_type": "refresh_token", "client_id": "flightdeck-spa", "refresh_token": "rt"})
        assert st == 503
        assert err_body.get("error") == "OIDC_NOT_CONFIGURED"
        assert len(proxied_calls) == 2
    finally:
        server.shutdown()
        server.server_close()


def test_frontend_boot_wiring_awaits_callback_and_derives_same_origin_redirect() -> None:
    core_js = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-core.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const crypto = require('crypto');

const src = fs.readFileSync(process.argv[1], 'utf8');
const storage = new Map();
storage.set('spatialops_flightdeck_oidc_pkce_v1', JSON.stringify({
  state: 'boot-state-42',
  code_verifier: 'boot-verifier-42',
  return_to: '/dashboard/#stage-01',
}));

const calls = [];
const historyUpdates = [];

function jsonResp(status, obj) {
  const raw = JSON.stringify(obj);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => raw,
    json: async () => obj,
  };
}

const sandbox = {
  console,
  Date,
  Math,
  URL,
  URLSearchParams,
  Promise,
  Uint8Array,
  TextEncoder,
  btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
  setTimeout,
  clearTimeout,
  sessionStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  },
  crypto: {
    getRandomValues: (arr) => {
      const buf = crypto.randomBytes(arr.length);
      for (let i = 0; i < arr.length; i++) arr[i] = buf[i];
      return arr;
    },
    subtle: {
      digest: async (_alg, data) => {
        const h = crypto.createHash('sha256').update(Buffer.from(data)).digest();
        return h.buffer.slice(h.byteOffset, h.byteOffset + h.byteLength);
      },
    },
  },
  location: {
    origin: 'https://acme.fieldit.app',
    pathname: '/dashboard/',
    search: '?code=boot-code-42&state=boot-state-42',
    href: 'https://acme.fieldit.app/dashboard/?code=boot-code-42&state=boot-state-42',
    assign: () => {},
  },
  history: {
    replaceState: (_s, _t, url) => {
      historyUpdates.push(url);
      sandbox.location.pathname = url;
      sandbox.location.search = '';
    },
  },
  window: {},
  fetch: async (url, init) => {
    calls.push({ url, init: init || {} });
    if (url === '/api/auth/config') {
      await new Promise((r) => setTimeout(r, 10));
      return jsonResp(200, {
        enabled: true,
        issuer: 'https://sso.spatialops.test/realms/spatialops-flightdeck',
        client_id: 'flightdeck-spa',
        authorize_url: 'https://sso.spatialops.test/realms/spatialops-flightdeck/protocol/openid-connect/auth',
        token_url: '/api/auth/oidc/token',
        redirect_uri: 'https://fd.defiantfungi.com/',
        scopes: 'openid profile email offline_access',
      });
    }
    if (url === '/api/auth/oidc/token') {
      await new Promise((r) => setTimeout(r, 10));
      const params = new URLSearchParams(init.body || '');
      if (params.get('grant_type') !== 'authorization_code') throw new Error('wrong grant_type: ' + params.get('grant_type'));
      if (params.get('code') !== 'boot-code-42') throw new Error('wrong code');
      if (params.get('code_verifier') !== 'boot-verifier-42') throw new Error('wrong verifier');
      if (params.get('redirect_uri') !== 'https://acme.fieldit.app/dashboard/') {
        throw new Error('expected same-origin redirect_uri, got ' + params.get('redirect_uri'));
      }
      return jsonResp(200, {
        access_token: 'boot-jwt-verified',
        refresh_token: 'boot-rt-verified',
        expires_in: 900,
      });
    }
    if (url === '/api/matters') {
      const authHdr = (init.headers || {}).Authorization;
      if (authHdr !== 'Bearer boot-jwt-verified') {
        throw new Error('apiFetch ran before boot OIDC exchange finished; Authorization=' + authHdr);
      }
      return jsonResp(200, { matters: [{ matter_id: 'MAT-20261228-001' }] });
    }
    throw new Error('unexpected fetch url: ' + url);
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);

(async () => {
  // Loading flightdeck-core.js triggers single-flight initOidcAuth() on boot
  vm.runInContext(src, sandbox);

  // Concurrently call init() again and apiFetch('/api/matters') while boot init is in-flight
  const [initRes, mattersRes] = await Promise.all([
    sandbox.FlightDeckAuth.init(),
    sandbox.apiFetch('/api/matters'),
  ]);

  if (!initRes || !initRes.config || !initRes.callback || !initRes.callback.ok) {
    throw new Error('boot init failed: ' + JSON.stringify(initRes));
  }
  if (initRes.config.redirect_uri !== 'https://acme.fieldit.app/dashboard/') {
    throw new Error('cross-origin redirect_uri was not overridden: ' + initRes.config.redirect_uri);
  }
  if (!mattersRes || !mattersRes.ok || mattersRes.status !== 200) {
    throw new Error('concurrent apiFetch failed: ' + JSON.stringify(mattersRes));
  }
  const configCalls = calls.filter((c) => c.url === '/api/auth/config');
  if (configCalls.length !== 1) {
    throw new Error('expected single-flight /api/auth/config call, got ' + configCalls.length);
  }
  const tokenCalls = calls.filter((c) => c.url === '/api/auth/oidc/token');
  if (tokenCalls.length !== 1) {
    throw new Error('expected 1 same-origin token proxy call, got ' + tokenCalls.length);
  }
  if (historyUpdates.length !== 1 || historyUpdates[0] !== '/dashboard/#stage-01') {
    throw new Error('expected history.replaceState to strip callback params, got ' + JSON.stringify(historyUpdates));
  }
  console.log('BOOT_OIDC_WIRING_PASSED');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(core_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "BOOT_OIDC_WIRING_PASSED" in proc.stdout


def test_keycloak_realm_includes_wildcard_fieldit_tenant_origins() -> None:
    realm_path = REPO_ROOT / "deploy" / "oidc" / "keycloak-realm-flightdeck.json"
    realm = json.loads(realm_path.read_text(encoding="utf-8"))
    spa_clients = [c for c in realm.get("clients", []) if c.get("clientId") == "flightdeck-spa"]
    assert len(spa_clients) == 1
    spa = spa_clients[0]
    assert "https://*.fieldit.app/*" in spa.get("redirectUris", [])
    assert "https://*.fieldit.app" in spa.get("webOrigins", [])

