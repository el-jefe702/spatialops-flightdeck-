"""Comprehensive tests for Cloudflare Access JWT claims, scoped tenant API keys,
RBAC enforcement across all protected routes, MCP bearer auth, and frontend apiFetch auth handling."""
from __future__ import annotations

import base64
import hashlib
import http.client
import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
NODE_BIN = shutil.which("node")

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402


def _make_rs256_test_helpers() -> tuple[Any, Any]:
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

    p = _next_prime((0xD4B5A7E9C3F1A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F708192A3B << 256) + 0x103)
    q = _next_prime((0xE1F2A3B4C5D6E7F8091A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F70 << 256) + 0x209)
    n = p * q
    e = 65537
    d = pow(e, -1, (p - 1) * (q - 1))

    def _b64url(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    def _make_jwk(kid: str = "rbac-kid-1", use: str = "sig") -> dict[str, Any]:
        return {
            "kty": "RSA",
            "kid": kid,
            "alg": "RS256",
            "use": use,
            "n": _b64url(n.to_bytes((n.bit_length() + 7) // 8, "big")),
            "e": _b64url(e.to_bytes((e.bit_length() + 7) // 8, "big")),
        }

    def _sign_jwt(header: dict[str, Any], payload: dict[str, Any]) -> str:
        h_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        p_b64 = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        k = (n.bit_length() + 7) // 8
        t = flightdeck_app._SHA256_DIGEST_INFO + hashlib.sha256(signing_input).digest()
        em = b"\x00\x01" + (b"\xff" * (k - len(t) - 3)) + b"\x00" + t
        sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
        return f"{h_b64}.{p_b64}.{_b64url(sig)}"

    return _make_jwk, _sign_jwt


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _start_test_server() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _http_req(
    port: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    raw_body = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    try:
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = raw
        return resp.status, parsed
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. verify_cf_access_jwt returns decoded claims and fails closed
# ---------------------------------------------------------------------------


def test_verify_cf_access_jwt_returns_claims_and_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    make_jwk, sign_jwt = _make_rs256_test_helpers()
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "rbac-aud-001")
    monkeypatch.setattr(
        flightdeck_app,
        "_fetch_cf_jwks",
        lambda url, force_refresh=False: [make_jwk("kid-claims")],
    )

    now = int(time.time())
    payload = {
        "aud": ["rbac-aud-001"],
        "iss": "https://spatialops.cloudflareaccess.com",
        "sub": "user-fieldit-42",
        "email": "ops@fieldit.example",
        "custom": {
            "tenant_id": "tenant-fieldit-acme",
            "role": "tenant_operator",
            "allowed_avenues": ["FieldIT"],
        },
        "exp": now + 300,
        "nbf": now - 5,
    }
    tok = sign_jwt({"alg": "RS256", "kid": "kid-claims", "typ": "JWT"}, payload)
    valid, reason, claims = flightdeck_app.verify_cf_access_jwt(tok, now=now)
    assert valid is True
    assert reason == ""
    assert claims is not None
    assert claims["sub"] == "user-fieldit-42"
    assert claims["email"] == "ops@fieldit.example"
    assert claims["custom"]["tenant_id"] == "tenant-fieldit-acme"
    assert claims["custom"]["allowed_avenues"] == ["FieldIT"]

    # Expired token fails closed with None claims
    exp_tok = sign_jwt(
        {"alg": "RS256", "kid": "kid-claims"},
        {**payload, "exp": now - 120},
    )
    ok_exp, _, claims_exp = flightdeck_app.verify_cf_access_jwt(exp_tok, now=now)
    assert ok_exp is False
    assert claims_exp is None

    # Unsigned (alg=none) fails closed
    unsigned_h = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=").decode()
    unsigned_p = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    ok_none, _, claims_none = flightdeck_app.verify_cf_access_jwt(f"{unsigned_h}.{unsigned_p}.sig", now=now)
    assert ok_none is False
    assert claims_none is None

    # Audience mismatch fails closed
    bad_aud = sign_jwt(
        {"alg": "RS256", "kid": "kid-claims"},
        {**payload, "aud": ["wrong-aud"]},
    )
    ok_aud, _, claims_aud = flightdeck_app.verify_cf_access_jwt(bad_aud, now=now)
    assert ok_aud is False
    assert claims_aud is None


# ---------------------------------------------------------------------------
# 2. tenant_api_keys storage, SHA-256 hashing, expiration, and revocation
# ---------------------------------------------------------------------------


def test_tenant_api_keys_hash_only_and_immediate_revocation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    created = db.create_tenant_api_key(
        tenant_id="tenant-fieldit-01",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="FieldIT n8n webhook key",
    )
    plaintext = created["api_key"]
    assert plaintext.startswith("fd_live_")
    assert created["key_prefix"] == plaintext[:12]

    # Plaintext secret must NEVER be stored in SQLite
    conn = sqlite3.connect(str(data_dir / "flightdeck.db"))
    rows = conn.execute("SELECT key_hash, key_prefix, tenant_id, role FROM tenant_api_keys").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0][0] == hashlib.sha256(plaintext.encode("utf-8")).hexdigest()
    assert plaintext not in str(rows)

    # list_tenant_api_keys never exposes key_hash or api_key
    listed = db.list_tenant_api_keys()
    assert len(listed) == 1
    assert "api_key" not in listed[0]
    assert "key_hash" not in listed[0]

    # Valid key authenticates via Bearer and X-FlightDeck-Token with structured AuthPrincipal
    res_bearer = flightdeck_app.check_request_auth({"Authorization": f"Bearer {plaintext}"}, "/api/matters")
    assert res_bearer == (True, 200, {})
    assert res_bearer.principal is not None
    assert res_bearer.principal.tenant_id == "tenant-fieldit-01"
    assert res_bearer.principal.role == "tenant_operator"
    assert res_bearer.principal.allowed_avenues == ("FieldIT",)

    res_hdr = flightdeck_app.check_request_auth({"X-FlightDeck-Token": plaintext}, "/api/matters")
    assert res_hdr[0] is True
    assert res_hdr.principal is not None
    assert res_hdr.principal.tenant_id == "tenant-fieldit-01"

    # Revoking the key immediately blocks subsequent requests with HTTP 401
    assert db.revoke_tenant_api_key(key_id=created["id"]) is True
    res_revoked = flightdeck_app.check_request_auth({"Authorization": f"Bearer {plaintext}"}, "/api/matters")
    assert res_revoked[0] is False
    assert res_revoked[1] == 401
    assert res_revoked.principal is None

    # Expired key is rejected with HTTP 401
    expired = db.create_tenant_api_key(
        tenant_id="tenant-fieldit-01",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        expires_at="2020-01-01T00:00:00Z",
    )
    res_exp = flightdeck_app.check_request_auth({"Authorization": f"Bearer {expired['api_key']}"}, "/api/matters")
    assert res_exp[0] is False
    assert res_exp[1] == 401


# ---------------------------------------------------------------------------
# 3. End-to-end HTTP RBAC & tenant/avenue isolation across protected routes
# ---------------------------------------------------------------------------


def test_http_rbac_admin_routes_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_jwk, sign_jwt = _make_rs256_test_helpers()
    _init_temp_db(monkeypatch, tmp_path)
    db.seed_demo_matter()
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "e2e-aud-726")
    monkeypatch.setattr(
        flightdeck_app,
        "_fetch_cf_jwks",
        lambda url, force_refresh=False: [make_jwk("e2e-kid")],
    )

    # Create keys for FieldIT Tenant A, FieldIT Tenant B, FieldIT Viewer, and Internal Admin
    key_a = db.create_tenant_api_key(
        tenant_id="tenant-fieldit-a",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="Tenant A",
    )["api_key"]
    key_b = db.create_tenant_api_key(
        tenant_id="tenant-fieldit-b",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="Tenant B",
    )["api_key"]
    key_viewer = db.create_tenant_api_key(
        tenant_id="tenant-fieldit-a",
        role="tenant_viewer",
        allowed_avenues=["FieldIT"],
        label="Tenant A Viewer",
    )["api_key"]
    key_admin = db.create_tenant_api_key(
        tenant_id="spatialops-internal",
        role="internal_admin",
        allowed_avenues=list(db.ALL_AVENUES),
        label="Internal Admin",
    )["api_key"]

    now = int(time.time())
    fieldit_jwt = sign_jwt(
        {"alg": "RS256", "kid": "e2e-kid"},
        {
            "aud": ["e2e-aud-726"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "fieldit-op@acme.example",
            "email": "fieldit-op@acme.example",
            "custom": {
                "tenant_id": "tenant-fieldit-a",
                "role": "tenant_operator",
                "allowed_avenues": ["FieldIT"],
            },
            "exp": now + 300,
        },
    )

    for tid in ("tenant-fieldit-a", "tenant-fieldit-b"):
        db.upsert_subscription(
            tid,
            plan_id="fieldit_pro",
            status="active",
            provisioned=True,
            current_period_end="2099-12-31T23:59:59+00:00",
        )

    server, port = _start_test_server()
    try:
        # Public health check works with no credentials and leaks no tenant data
        st, body = _http_req(port, "GET", "/api/health")
        assert st == 200
        assert body["status"] == "ok"
        assert "tenant_id" not in body

        # /api/auth/whoami returns resolved AuthPrincipal for both API key and CF JWT
        st, who_key = _http_req(port, "GET", "/api/auth/whoami", headers={"Authorization": f"Bearer {key_a}"})
        assert st == 200
        assert who_key["tenant_id"] == "tenant-fieldit-a"
        assert who_key["role"] == "tenant_operator"
        assert who_key["allowed_avenues"] == ["FieldIT"]

        st, who_jwt = _http_req(port, "GET", "/api/auth/whoami", headers={"Cf-Access-Jwt-Assertion": fieldit_jwt})
        assert st == 200
        assert who_jwt["tenant_id"] == "tenant-fieldit-a"
        assert who_jwt["role"] == "tenant_operator"
        assert who_jwt["allowed_avenues"] == ["FieldIT"]

        # Internal operational routes return HTTP 403 for FieldIT tenant_operator (both key and JWT)
        for cred_hdr in ({"Authorization": f"Bearer {key_a}"}, {"Cf-Access-Jwt-Assertion": fieldit_jwt}):
            for method, path, payload in (
                ("POST", "/api/rsi/run", {"cycles": 1}),
                ("GET", "/api/rsi/status", None),
                ("GET", "/api/esp32/hud", None),
                ("GET", "/api/ollama/tags", None),
                ("POST", "/api/ollama/embeddings", {"prompt": "test"}),
                ("POST", "/api/ollama/chat", {"prompt": "hello"}),
                ("GET", "/api/auth/keys", None),
                ("POST", "/api/auth/keys", {"tenant_id": "x", "role": "internal_admin"}),
            ):
                code, err = _http_req(port, method, path, body=payload, headers=cred_hdr)
                assert code == 403, f"Expected 403 on {method} {path}, got {code}: {err}"
                assert err["error"] == "FORBIDDEN_ADMIN_ONLY"

        # Internal admin CAN access /api/rsi/status, /api/esp32/hud, and /api/auth/keys
        st, _ = _http_req(port, "GET", "/api/rsi/status", headers={"Authorization": f"Bearer {key_admin}"})
        assert st == 200
        st, _ = _http_req(port, "GET", "/api/esp32/hud", headers={"Authorization": f"Bearer {key_admin}"})
        assert st == 200
        st, keys_resp = _http_req(port, "GET", "/api/auth/keys", headers={"Authorization": f"Bearer {key_admin}"})
        assert st == 200
        assert keys_resp["count"] == 4

        # Tenant A cannot access default SpatialOps matter MAT-20261216-001
        default_mid = "MAT-20261216-001"
        for method, path, payload in (
            ("GET", f"/api/state?matter_id={default_mid}", None),
            ("GET", f"/api/events?matter_id={default_mid}", None),
            ("GET", f"/api/stage02/files?matter_id={default_mid}", None),
            ("GET", f"/api/stage02/file?matter_id={default_mid}&name=test.md", None),
            ("GET", f"/api/stage05/bundle?matter_id={default_mid}", None),
            ("POST", "/api/state", {"matter_id": default_mid, "nickname": "hijack"}),
            ("POST", "/api/matter/fail_hard", {"matter_id": default_mid, "reason": "hijack"}),
            ("POST", "/api/matter/remove", {"matter_id": default_mid}),
            ("POST", "/api/stage02/generate", {"matter_id": default_mid, "kind": "spec"}),
            ("POST", "/api/stage04/commit", {"matter_id": default_mid}),
            ("POST", f"/api/matters/{default_mid}/reinject", {"matter_id": default_mid, "entity": "SpatialOps"}),
        ):
            code, err = _http_req(port, method, path, body=payload, headers={"Authorization": f"Bearer {key_a}"})
            assert code == 403, f"Expected 403 on cross-avenue {method} {path}, got {code}: {err}"

        # Tenant A cannot create a SpatialOps matter
        st, err = _http_req(
            port,
            "POST",
            "/api/matters",
            body={"matter_id": "MAT-20261226-010", "entity": "SpatialOps"},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert st == 403
        assert err["error"] == "FORBIDDEN_AVENUE"

        # Tenant A CAN create a FieldIT matter
        st, created_a = _http_req(
            port,
            "POST",
            "/api/matters",
            body={"matter_id": "MAT-20261226-011", "entity": "FieldIT", "nickname": "Acme PoE Roll"},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert st == 201
        assert created_a["matter_id"] == "MAT-20261226-011"
        assert created_a["tenant_id"] == "tenant-fieldit-a"
        assert created_a["entity"] == "FieldIT"

        # Tenant B creates its own FieldIT matter
        st, created_b = _http_req(
            port,
            "POST",
            "/api/matters",
            body={"matter_id": "MAT-20261226-012", "entity": "FieldIT", "nickname": "Beta Rack Audit"},
            headers={"Authorization": f"Bearer {key_b}"},
        )
        assert st == 201
        assert created_b["tenant_id"] == "tenant-fieldit-b"

        # Tenant A's GET /api/matters returns ONLY Tenant A's matter (never SpatialOps or Tenant B)
        st, list_a = _http_req(port, "GET", "/api/matters", headers={"Authorization": f"Bearer {key_a}"})
        assert st == 200
        mids_a = [m["matter_id"] for m in list_a["matters"]]
        assert mids_a == ["MAT-20261226-011"]
        assert list_a["total_count"] == 1

        # Tenant B CANNOT read or mutate Tenant A's FieldIT matter (same avenue, different tenant_id)
        st, _ = _http_req(
            port,
            "GET",
            "/api/state?matter_id=MAT-20261226-011",
            headers={"Authorization": f"Bearer {key_b}"},
        )
        assert st == 403
        st, _ = _http_req(
            port,
            "POST",
            "/api/state",
            body={"matter_id": "MAT-20261226-011", "nickname": "cross-tenant-edit"},
            headers={"Authorization": f"Bearer {key_b}"},
        )
        assert st == 403

        # Tenant A Viewer can read Tenant A's matter, but gets HTTP 403 on mutations
        st, viewer_state = _http_req(
            port,
            "GET",
            "/api/state?matter_id=MAT-20261226-011",
            headers={"Authorization": f"Bearer {key_viewer}"},
        )
        assert st == 200
        assert viewer_state["matter_id"] == "MAT-20261226-011"
        st, viewer_err = _http_req(
            port,
            "POST",
            "/api/state",
            body={"matter_id": "MAT-20261226-011", "nickname": "viewer-write"},
            headers={"Authorization": f"Bearer {key_viewer}"},
        )
        assert st == 403
        assert viewer_err["error"] == "FORBIDDEN_READ_ONLY"

        # /api/n8n/dispatch routes external tenant callers through FlightDeck auth and blocks cross-avenue
        dispatched_calls: list[tuple[dict[str, Any], str]] = []
        monkeypatch.setattr(
            flightdeck_app.integrations,
            "_post_n8n_webhook",
            lambda payload, tenant_id="": (dispatched_calls.append((payload, tenant_id)) or {"mode": "n8n_webhook", "status": 200}),
        )
        st, _ = _http_req(
            port,
            "POST",
            "/api/n8n/dispatch",
            body={"entity": "SpatialOps", "action": "intake"},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert st == 403
        st, disp_ok = _http_req(
            port,
            "POST",
            "/api/n8n/dispatch",
            body={"matter_id": "MAT-20261226-011", "action": "intake"},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert st == 200
        assert disp_ok["tenant_id"] == "tenant-fieldit-a"
        assert disp_ok["entity"] == "FieldIT"
        assert dispatched_calls and dispatched_calls[0][1] == "tenant-fieldit-a"

        # Malformed top-level or nested matter_id is rejected with HTTP 400 before DB access or webhook dispatch
        workflow_calls: list[tuple[Any, ...]] = []
        monkeypatch.setattr(
            flightdeck_app.integrations,
            "dispatch_tenant_n8n_workflow",
            lambda *args, **kwargs: (workflow_calls.append(args) or {"mode": "n8n_webhook", "status": 200}),
        )
        dispatched_calls.clear()
        for bad_body in (
            {"matter_id": "../INVALID-MATTER", "action": "intake"},
            {"workflow": "wf-00-intake", "payload": {"matter_id": "../INVALID-MATTER"}},
            {"matter_id": "MAT-20261226-011", "workflow": "wf-00-intake", "payload": {"matter_id": "BAD-ID"}},
            {"matter_id": "BAD-ID", "workflow": "wf-00-intake", "payload": {"matter_id": "MAT-20261226-011"}},
            {"matter_id": 12345, "action": "intake"},
        ):
            st, bad_resp = _http_req(
                port,
                "POST",
                "/api/n8n/dispatch",
                body=bad_body,
                headers={"Authorization": f"Bearer {key_a}"},
            )
            assert st == 400, f"Expected 400 for {bad_body!r}, got {st}: {bad_resp}"
            assert bad_resp["ok"] is False
            assert bad_resp["error"] == "invalid_matter_id"
        assert dispatched_calls == []
        assert workflow_calls == []

        # Nested payload.matter_id enforces tenant matter access when top-level matter_id is omitted
        st, cross_nested_err = _http_req(
            port,
            "POST",
            "/api/n8n/dispatch",
            body={"workflow": "wf-00-intake", "payload": {"matter_id": "MAT-20261226-012"}},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert st == 403
        assert cross_nested_err["error"] == "FORBIDDEN_TENANT_SCOPE"
        assert workflow_calls == []

        # Omitted, empty, or whitespace-only matter_id remains allowed; valid nested matter_id dispatches
        for ok_body in (
            {"action": "intake"},
            {"matter_id": "", "action": "intake"},
            {"matter_id": "   ", "action": "intake"},
        ):
            st, ok_resp = _http_req(
                port,
                "POST",
                "/api/n8n/dispatch",
                body=ok_body,
                headers={"Authorization": f"Bearer {key_a}"},
            )
            assert st == 200
            assert ok_resp["ok"] is True

        st, wf_ok = _http_req(
            port,
            "POST",
            "/api/n8n/dispatch",
            body={"workflow": "wf-00-intake", "payload": {"matter_id": "MAT-20261226-011"}},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert st == 200
        assert wf_ok["ok"] is True
        assert len(workflow_calls) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_cf_access_identity_map_and_loopback_principal(monkeypatch: pytest.MonkeyPatch) -> None:
    make_jwk, sign_jwt = _make_rs256_test_helpers()
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "map-aud")
    monkeypatch.setenv(
        "CF_ACCESS_IDENTITY_MAP",
        json.dumps(
            {
                "alice@fieldit.example": {
                    "tenant_id": "tenant-fieldit-map",
                    "role": "tenant_operator",
                    "allowed_avenues": ["FieldIT"],
                }
            }
        ),
    )
    monkeypatch.setattr(
        flightdeck_app,
        "_fetch_cf_jwks",
        lambda url, force_refresh=False: [make_jwk("map-kid")],
    )
    now = int(time.time())

    alice_jwt = sign_jwt(
        {"alg": "RS256", "kid": "map-kid"},
        {
            "aud": ["map-aud"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "sub-alice",
            "email": "alice@fieldit.example",
            "exp": now + 300,
        },
    )
    res_alice = flightdeck_app.check_request_auth({"Cf-Access-Jwt-Assertion": alice_jwt}, "/api/matters")
    assert res_alice[0] is True
    assert res_alice.principal is not None
    assert res_alice.principal.tenant_id == "tenant-fieldit-map"
    assert res_alice.principal.role == "tenant_operator"
    assert res_alice.principal.allowed_avenues == ("FieldIT",)

    # Unmapped user fails closed when CF_ACCESS_IDENTITY_MAP is configured
    stranger_jwt = sign_jwt(
        {"alg": "RS256", "kid": "map-kid"},
        {
            "aud": ["map-aud"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "sub-stranger",
            "email": "stranger@other.example",
            "exp": now + 300,
        },
    )
    res_stranger = flightdeck_app.check_request_auth({"Cf-Access-Jwt-Assertion": stranger_jwt}, "/api/matters")
    assert res_stranger[0] is False
    assert res_stranger[1] == 403
    assert res_stranger[2]["error"] == "TENANT_ACCESS_DENIED"

    # Loopback without FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true fails closed
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    res_local_denied = flightdeck_app.check_request_auth({}, "/api/matters")
    assert res_local_denied[0] is False
    assert res_local_denied[1] == 403
    assert res_local_denied[2]["error"] == "CF_ACCESS_REQUIRED"

    # Loopback opt-out with FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true binds local internal_admin principal
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    res_local = flightdeck_app.check_request_auth({}, "/api/matters")
    assert res_local[0] is True
    assert res_local.principal == db.LOCAL_ADMIN_PRINCIPAL
    assert res_local.principal.role == "internal_admin"


def test_cf_access_unmapped_identity_fails_closed_by_default_and_supports_deprecated_opt_in(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    make_jwk, sign_jwt = _make_rs256_test_helpers()
    _init_temp_db(monkeypatch, tmp_path)
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "example.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "test-aud-flightdeck")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_IDENTITY_MAP", raising=False)
    monkeypatch.delenv("CF_ACCESS_ADMIN_EMAILS", raising=False)
    monkeypatch.delenv("CF_ACCESS_ALLOW_UNMAPPED_ADMIN", raising=False)
    monkeypatch.setattr(
        flightdeck_app,
        "_fetch_cf_jwks",
        lambda url, force_refresh=False: [make_jwk("fail-closed-kid")],
    )

    now = int(time.time())
    unmapped_jwt = sign_jwt(
        {"alg": "RS256", "kid": "fail-closed-kid", "typ": "JWT"},
        {
            "aud": ["test-aud-flightdeck"],
            "iss": "https://example.cloudflareaccess.com",
            "sub": "viewer-sub-1",
            "email": "viewer@external.example",
            "exp": now + 300,
            "nbf": now - 5,
        },
    )
    admin_jwt = sign_jwt(
        {"alg": "RS256", "kid": "fail-closed-kid", "typ": "JWT"},
        {
            "aud": ["test-aud-flightdeck"],
            "iss": "https://example.cloudflareaccess.com",
            "sub": "admin-sub-1",
            "email": "admin@spatialops.example",
            "exp": now + 300,
            "nbf": now - 5,
        },
    )

    server, port = _start_test_server()
    try:
        # 1. Default deployment: unmapped CF Access JWT fails closed with 403 TENANT_ACCESS_DENIED
        whoami_st, whoami_body = _http_req(
            port, "GET", "/api/auth/whoami", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        rsi_st, rsi_body = _http_req(
            port, "GET", "/api/rsi/status", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        assert whoami_st == 403
        assert whoami_body["error"] == "TENANT_ACCESS_DENIED"
        assert rsi_st == 403
        assert rsi_body["error"] == "TENANT_ACCESS_DENIED"

        cfg_st, cfg_body = _http_req(port, "GET", "/api/auth/config")
        assert cfg_st == 200
        assert cfg_body["cf_access_allow_unmapped_admin"] is False
        assert flightdeck_app.log_startup_security_warnings() is False
        assert capsys.readouterr().err == ""

        # 2. Explicit deprecated opt-in (CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true, no mapping/allowlist):
        #    allows legacy internal_admin resolution, emits startup warning, and reports diagnostic boolean
        monkeypatch.setenv("CF_ACCESS_ALLOW_UNMAPPED_ADMIN", "true")
        whoami_opt_st, whoami_opt_body = _http_req(
            port, "GET", "/api/auth/whoami", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        rsi_opt_st, _ = _http_req(
            port, "GET", "/api/rsi/status", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        assert whoami_opt_st == 200
        assert whoami_opt_body["role"] == "internal_admin"
        assert whoami_opt_body["tenant_id"] == "spatialops-internal"
        assert rsi_opt_st == 200

        cfg_opt_st, cfg_opt_body = _http_req(port, "GET", "/api/auth/config")
        assert cfg_opt_st == 200
        assert cfg_opt_body["cf_access_allow_unmapped_admin"] is True

        assert flightdeck_app.log_startup_security_warnings() is True
        warn_err = capsys.readouterr().err
        assert "DEPRECATED" in warn_err
        assert "CF_ACCESS_ALLOW_UNMAPPED_ADMIN" in warn_err

        # 3. Allowlist precedence: setting CF_ACCESS_ADMIN_EMAILS ignores CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true
        #    and enforces fail-closed rejection for unmapped identities
        monkeypatch.setenv("CF_ACCESS_ADMIN_EMAILS", "admin@spatialops.example")
        unmapped_st, unmapped_body = _http_req(
            port, "GET", "/api/auth/whoami", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        unmapped_rsi_st, _ = _http_req(
            port, "GET", "/api/rsi/status", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        assert unmapped_st == 403
        assert unmapped_body["error"] == "TENANT_ACCESS_DENIED"
        assert unmapped_rsi_st == 403

        admin_st, admin_body = _http_req(
            port, "GET", "/api/auth/whoami", headers={"Cf-Access-Jwt-Assertion": admin_jwt}
        )
        assert admin_st == 200
        assert admin_body["role"] == "internal_admin"

        cfg_allow_st, cfg_allow_body = _http_req(port, "GET", "/api/auth/config")
        assert cfg_allow_st == 200
        assert cfg_allow_body["cf_access_allow_unmapped_admin"] is False
        assert flightdeck_app.log_startup_security_warnings() is False
        assert capsys.readouterr().err == ""

        # 4. Identity map precedence: CF_ACCESS_IDENTITY_MAP also overrides CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true
        monkeypatch.delenv("CF_ACCESS_ADMIN_EMAILS", raising=False)
        monkeypatch.setenv(
            "CF_ACCESS_IDENTITY_MAP",
            json.dumps(
                {
                    "admin@spatialops.example": {
                        "tenant_id": "spatialops-internal",
                        "role": "internal_admin",
                    }
                }
            ),
        )
        unmapped_map_st, unmapped_map_body = _http_req(
            port, "GET", "/api/auth/whoami", headers={"Cf-Access-Jwt-Assertion": unmapped_jwt}
        )
        assert unmapped_map_st == 403
        assert unmapped_map_body["error"] == "TENANT_ACCESS_DENIED"
        cfg_map_st, cfg_map_body = _http_req(port, "GET", "/api/auth/config")
        assert cfg_map_st == 200
        assert cfg_map_body["cf_access_allow_unmapped_admin"] is False
    finally:
        server.shutdown()
        server.server_close()

    # Verify docker-compose.yml wires CF Access mapping vars with fail-closed default
    compose_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "CF_ACCESS_IDENTITY_MAP=${CF_ACCESS_IDENTITY_MAP:-}" in compose_text
    assert "CF_ACCESS_ADMIN_EMAILS=${CF_ACCESS_ADMIN_EMAILS:-}" in compose_text
    assert "CF_ACCESS_ALLOW_UNMAPPED_ADMIN=${CF_ACCESS_ALLOW_UNMAPPED_ADMIN:-false}" in compose_text


# ---------------------------------------------------------------------------
# 4. MCP stdio server forwards tenant-scoped bearer token end-to-end
# ---------------------------------------------------------------------------


def test_mcp_server_forwards_scoped_bearer_token_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    scoped_key = db.create_tenant_api_key(
        tenant_id="tenant-fieldit-mcp",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="MCP FieldIT key",
    )["api_key"]
    db.upsert_subscription(
        "tenant-fieldit-mcp",
        plan_id="fieldit_pro",
        status="active",
        provisioned=True,
        current_period_end="2099-12-31T23:59:59+00:00",
    )

    spec = importlib.util.spec_from_file_location("flightdeck_mcp_stdio_test", REPO_ROOT / "mcp" / "server.py")
    assert spec and spec.loader
    mcp_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp_mod)

    server, port = _start_test_server()
    try:
        monkeypatch.setenv("FLIGHTDECK_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("FLIGHTDECK_TENANT_API_KEY", scoped_key)

        who = mcp_mod.call_tool("flightdeck_whoami", {})
        assert who["tenant_id"] == "tenant-fieldit-mcp"
        assert who["role"] == "tenant_operator"
        assert who["allowed_avenues"] == ["FieldIT"]

        created = mcp_mod.call_tool(
            "flightdeck_create_matter",
            {"matter_id": "MAT-20261226-099", "entity": "FieldIT", "isolated": True},
        )
        assert created["matter_id"] == "MAT-20261226-099"
        assert created["tenant_id"] == "tenant-fieldit-mcp"

        listed = mcp_mod.call_tool("flightdeck_list_matters", {})
        assert [m["matter_id"] for m in listed["matters"]] == ["MAT-20261226-099"]

        # Admin-only RSI tool is rejected with 403 for tenant_operator
        rsi_res = mcp_mod.call_tool("flightdeck_run_rsi", {"cycles": 1})
        assert rsi_res["http_status"] == 403
        assert rsi_res["error"] == "FORBIDDEN_ADMIN_ONLY"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 5. Frontend flightdeck-core.js attaches Bearer token and handles 401/403
# ---------------------------------------------------------------------------


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_frontend_api_fetch_bearer_token_whoami_and_401_403_handling() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const coreCode = fs.readFileSync({json.dumps(str(ASSETS_DIR / "flightdeck-core.js"))}, 'utf8');

const localStore = {{}};
const sessionStore = {{}};
const fetchCalls = [];
const toasts = [];
const authNotices = [];
let nextResponses = [
  {{ ok: true, status: 200, text: async () => JSON.stringify({{ authenticated: true, tenant_id: 'tenant-fieldit-ui', role: 'tenant_operator', allowed_avenues: ['FieldIT'] }}) }},
  {{ ok: false, status: 403, text: async () => JSON.stringify({{ error: 'FORBIDDEN_ADMIN_ONLY', message: 'This endpoint requires internal_admin role.' }}) }},
  {{ ok: false, status: 401, text: async () => JSON.stringify({{ error: 'UNAUTHORIZED', message: 'Invalid, expired, or revoked API key.' }}) }}
];

const win = {{
  location: {{ pathname: '/', hash: '', href: 'http://localhost/' }},
  localStorage: {{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(localStore, k) ? localStore[k] : null; }},
    setItem(k, v) {{ localStore[k] = String(v); }},
    removeItem(k) {{ delete localStore[k]; }}
  }},
  sessionStorage: {{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(sessionStore, k) ? sessionStore[k] : null; }},
    setItem(k, v) {{ sessionStore[k] = String(v); }},
    removeItem(k) {{ delete sessionStore[k]; }}
  }},
  addEventListener() {{}}
}};

const doc = {{
  body: {{ appendChild() {{}} }},
  getElementById() {{ return null; }},
  createElement() {{ return {{ setAttribute() {{}}, appendChild() {{}}, addEventListener() {{}}, classList: {{ add() {{}}, remove() {{}} }}, dataset: {{}} }}; }}
}};

const sandbox = {{
  window: win,
  document: doc,
  console: {{ warn() {{}}, log() {{}}, error() {{}} }},
  fetch: async (url, opts) => {{
    fetchCalls.push({{ url, opts }});
    return nextResponses.shift();
  }},
  setTimeout,
  clearTimeout,
  Promise,
  JSON,
  Object,
  Array,
  Number,
  String,
  Boolean,
  Math,
  Date,
  RegExp,
  Error,
  encodeURIComponent
}};
vm.createContext(sandbox);
vm.runInContext(coreCode, sandbox, {{ filename: 'flightdeck-core.js' }});
sandbox.showToast = (msg, tone) => {{ toasts.push({{ msg, tone }}); }};
const origAuthNotice = sandbox.showAuthNotification;
sandbox.showAuthNotification = (status, msg, data) => {{
  const rendered = origAuthNotice(status, msg, data);
  authNotices.push({{ status, msg, rendered }});
  return rendered;
}};

(async () => {{
  sandbox.saveLocalOnly({{ matter_id: 'MAT-20261226-011', entity: 'FieldIT' }});
  sandbox.setAuthToken('fd_live_test_scoped_token_12345');

  const who = await sandbox.fetchWhoAmI();
  const cachedSession = sandbox.getAuthSession();

  const res403 = await sandbox.apiFetch('/api/rsi/status');
  const tokenAfter403 = sandbox.getAuthToken();

  const res401 = await sandbox.apiFetch('/api/matters');
  const tokenAfter401 = sandbox.getAuthToken();
  const sessionAfter401 = sandbox.getAuthSession();
  const localStateAfter401 = localStore['spatialops_flightdeck_state_v1'] || null;

  process.stdout.write(JSON.stringify({{
    fetchCalls,
    who,
    cachedSession,
    res403,
    tokenAfter403,
    res401,
    tokenAfter401,
    sessionAfter401,
    localStateAfter401,
    toasts,
    authNotices
  }}) + '\\n');
}})();
"""
    proc = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])

    # Every call sent Authorization: Bearer <token>
    assert out["fetchCalls"][0]["opts"]["headers"]["Authorization"] == "Bearer fd_live_test_scoped_token_12345"
    assert out["fetchCalls"][0]["opts"]["credentials"] == "same-origin"
    assert out["who"]["ok"] is True
    assert out["cachedSession"]["tenant_id"] == "tenant-fieldit-ui"

    # HTTP 403 surfaces clear error message in unified auth slot without wiping token or spawning .fd-toast
    assert out["res403"]["ok"] is False
    assert out["res403"]["status"] == 403
    assert "internal_admin" in out["res403"]["errorMessage"]
    assert out["tokenAfter403"] == "fd_live_test_scoped_token_12345"

    # HTTP 401 clears token, session, and stale local state
    assert out["res401"]["ok"] is False
    assert out["res401"]["status"] == 401
    assert out["tokenAfter401"] == ""
    assert out["sessionAfter401"] is None
    assert out["localStateAfter401"] is None
    assert len(out["toasts"]) == 0
    assert len(out["authNotices"]) == 2
    assert out["authNotices"][0]["status"] == 403
    assert out["authNotices"][1]["status"] == 401


# ---------------------------------------------------------------------------
# 6. Diagnostics export & replay-pending require internal_admin role
# ---------------------------------------------------------------------------


def test_diagnostics_routes_require_internal_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import auth as flightdeck_auth
    import routes_get

    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    # Central path classification covers both routes, query strings, and trailing slashes
    for diag_path in (
        "/api/diagnostics/export",
        "/api/diagnostics/export?limit=10",
        "/api/diagnostics/export/",
        "/api/diagnostics/replay-pending",
        "/api/diagnostics/replay-pending/",
    ):
        assert flightdeck_auth.is_internal_admin_path(diag_path) is True

    # Seed an internal audit event canary that non-admin tenants must never observe
    db.create_matter(db.INTERNAL_TENANT_ID, "MAT-20261226-099", entity="SpatialOps")
    db.update_state(
        db.INTERNAL_TENANT_ID,
        {
            "matter_id": "MAT-20261226-099",
            "entity": "SpatialOps",
            "event": "CANARY_INTERNAL_DIAG_EVENT_9481",
        },
        create_if_missing=True,
    )

    key_viewer = db.create_tenant_api_key(
        tenant_id="tenant-a",
        role="tenant_viewer",
        allowed_avenues=["FieldIT"],
        label="Tenant A Viewer",
    )["api_key"]
    key_operator = db.create_tenant_api_key(
        tenant_id="tenant-a",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="Tenant A Operator",
    )["api_key"]
    key_tenant_admin = db.create_tenant_api_key(
        tenant_id="tenant-a",
        role="tenant_admin",
        allowed_avenues=["FieldIT"],
        label="Tenant A Admin",
    )["api_key"]
    key_internal_admin = db.create_tenant_api_key(
        tenant_id="spatialops-internal",
        role="internal_admin",
        allowed_avenues=list(db.ALL_AVENUES),
        label="Internal Admin",
    )["api_key"]

    server, port = _start_test_server()
    try:
        for role_name, api_key in (
            ("tenant_viewer", key_viewer),
            ("tenant_operator", key_operator),
            ("tenant_admin", key_tenant_admin),
        ):
            hdr = {"X-FlightDeck-Token": api_key}
            # GET /api/diagnostics/export -> 403
            st_get, body_get = _http_req(port, "GET", "/api/diagnostics/export?limit=10", headers=hdr)
            assert st_get == 403, f"Expected 403 for {role_name} on GET export, got {st_get}: {body_get}"
            assert body_get["error"] == "FORBIDDEN_ADMIN_ONLY"
            assert "CANARY_INTERNAL_DIAG_EVENT_9481" not in json.dumps(body_get)

            # HEAD /api/diagnostics/export -> 403 with empty body
            st_head, body_head = _http_req(port, "HEAD", "/api/diagnostics/export?limit=10", headers=hdr)
            assert st_head == 403, f"Expected 403 for {role_name} on HEAD export, got {st_head}"
            assert body_head == b""

            # POST /api/diagnostics/replay-pending -> 403
            st_post, body_post = _http_req(
                port,
                "POST",
                "/api/diagnostics/replay-pending",
                body={},
                headers=hdr,
            )
            assert st_post == 403, f"Expected 403 for {role_name} on POST replay-pending, got {st_post}: {body_post}"
            assert body_post["error"] == "FORBIDDEN_ADMIN_ONLY"

        # internal_admin continues to receive HTTP 200 on both endpoints
        admin_hdr = {"X-FlightDeck-Token": key_internal_admin}
        st_adm_get, body_adm_get = _http_req(port, "GET", "/api/diagnostics/export?limit=10", headers=admin_hdr)
        assert st_adm_get == 200
        assert isinstance(body_adm_get, dict)
        assert "events" in body_adm_get

        st_adm_post, body_adm_post = _http_req(
            port,
            "POST",
            "/api/diagnostics/replay-pending",
            body={},
            headers=admin_hdr,
        )
        assert st_adm_post == 200
        assert isinstance(body_adm_post, dict)
    finally:
        server.shutdown()
        server.server_close()

    # Defense-in-depth: direct handler invocation with non-admin principal returns 403
    class _DummyGetHandler:
        def __init__(self, path: str, principal: db.AuthPrincipal) -> None:
            self.path = path
            self.headers: dict[str, str] = {}
            self.principal = principal
            self.status_code: int | None = None
            self.payload: Any = None
            self.send_body_arg: bool | None = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload
            self.send_body_arg = send_body

    viewer_principal = db.AuthPrincipal(
        user_id="viewer-1",
        tenant_id="tenant-a",
        role="tenant_viewer",
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    h_get = _DummyGetHandler("/api/diagnostics/export?limit=10", viewer_principal)
    routes_get.handle_get(h_get, send_body=True)
    assert h_get.status_code == 403
    assert h_get.payload["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert h_get.send_body_arg is True

    h_head = _DummyGetHandler("/api/diagnostics/export?limit=10", viewer_principal)
    routes_get.handle_get(h_head, send_body=False)
    assert h_head.status_code == 403
    assert h_head.payload["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert h_head.send_body_arg is False


# ---------------------------------------------------------------------------
# 6. Diagnostics export & replay-pending require internal_admin role
# ---------------------------------------------------------------------------


def test_diagnostics_routes_require_internal_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import auth as flightdeck_auth
    import routes_get

    _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    # Central path classification covers both routes, query strings, and trailing slashes
    for diag_path in (
        "/api/diagnostics/export",
        "/api/diagnostics/export?limit=10",
        "/api/diagnostics/export/",
        "/api/diagnostics/replay-pending",
        "/api/diagnostics/replay-pending/",
    ):
        assert flightdeck_auth.is_internal_admin_path(diag_path) is True

    # Seed an internal audit event canary that non-admin tenants must never observe
    db.create_matter(db.INTERNAL_TENANT_ID, "MAT-20261226-099", entity="SpatialOps")
    db.update_state(
        db.INTERNAL_TENANT_ID,
        {
            "matter_id": "MAT-20261226-099",
            "entity": "SpatialOps",
            "event": "CANARY_INTERNAL_DIAG_EVENT_9481",
        },
        create_if_missing=True,
    )

    key_viewer = db.create_tenant_api_key(
        tenant_id="tenant-a",
        role="tenant_viewer",
        allowed_avenues=["FieldIT"],
        label="Tenant A Viewer",
    )["api_key"]
    key_operator = db.create_tenant_api_key(
        tenant_id="tenant-a",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="Tenant A Operator",
    )["api_key"]
    key_tenant_admin = db.create_tenant_api_key(
        tenant_id="tenant-a",
        role="tenant_admin",
        allowed_avenues=["FieldIT"],
        label="Tenant A Admin",
    )["api_key"]
    key_internal_admin = db.create_tenant_api_key(
        tenant_id="spatialops-internal",
        role="internal_admin",
        allowed_avenues=list(db.ALL_AVENUES),
        label="Internal Admin",
    )["api_key"]

    server, port = _start_test_server()
    try:
        for role_name, api_key in (
            ("tenant_viewer", key_viewer),
            ("tenant_operator", key_operator),
            ("tenant_admin", key_tenant_admin),
        ):
            hdr = {"X-FlightDeck-Token": api_key}
            # GET /api/diagnostics/export -> 403
            st_get, body_get = _http_req(port, "GET", "/api/diagnostics/export?limit=10", headers=hdr)
            assert st_get == 403, f"Expected 403 for {role_name} on GET export, got {st_get}: {body_get}"
            assert body_get["error"] == "FORBIDDEN_ADMIN_ONLY"
            assert "CANARY_INTERNAL_DIAG_EVENT_9481" not in json.dumps(body_get)

            # HEAD /api/diagnostics/export -> 403 with empty body
            st_head, body_head = _http_req(port, "HEAD", "/api/diagnostics/export?limit=10", headers=hdr)
            assert st_head == 403, f"Expected 403 for {role_name} on HEAD export, got {st_head}"
            assert body_head == b""

            # POST /api/diagnostics/replay-pending -> 403
            st_post, body_post = _http_req(
                port,
                "POST",
                "/api/diagnostics/replay-pending",
                body={},
                headers=hdr,
            )
            assert st_post == 403, f"Expected 403 for {role_name} on POST replay-pending, got {st_post}: {body_post}"
            assert body_post["error"] == "FORBIDDEN_ADMIN_ONLY"

        # internal_admin continues to receive HTTP 200 on both endpoints
        admin_hdr = {"X-FlightDeck-Token": key_internal_admin}
        st_adm_get, body_adm_get = _http_req(port, "GET", "/api/diagnostics/export?limit=10", headers=admin_hdr)
        assert st_adm_get == 200
        assert isinstance(body_adm_get, dict)
        assert "events" in body_adm_get

        st_adm_post, body_adm_post = _http_req(
            port,
            "POST",
            "/api/diagnostics/replay-pending",
            body={},
            headers=admin_hdr,
        )
        assert st_adm_post == 200
        assert isinstance(body_adm_post, dict)
    finally:
        server.shutdown()
        server.server_close()

    # Defense-in-depth: direct handler invocation with non-admin principal returns 403
    class _DummyGetHandler:
        def __init__(self, path: str, principal: db.AuthPrincipal) -> None:
            self.path = path
            self.headers: dict[str, str] = {}
            self.principal = principal
            self.status_code: int | None = None
            self.payload: Any = None
            self.send_body_arg: bool | None = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload
            self.send_body_arg = send_body

    viewer_principal = db.AuthPrincipal(
        user_id="viewer-1",
        tenant_id="tenant-a",
        role="tenant_viewer",
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )
    h_get = _DummyGetHandler("/api/diagnostics/export?limit=10", viewer_principal)
    routes_get.handle_get(h_get, send_body=True)
    assert h_get.status_code == 403
    assert h_get.payload["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert h_get.send_body_arg is True

    h_head = _DummyGetHandler("/api/diagnostics/export?limit=10", viewer_principal)
    routes_get.handle_get(h_head, send_body=False)
    assert h_head.status_code == 403
    assert h_head.payload["error"] == "FORBIDDEN_ADMIN_ONLY"
    assert h_head.send_body_arg is False


# ---------------------------------------------------------------------------
# 7. Explicit issuer enforcement & max token lifetime regression tests
# ---------------------------------------------------------------------------


def test_cf_access_jwt_requires_explicit_issuer_and_rejects_untrusted_or_missing_iss(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from http.server import BaseHTTPRequestHandler

    make_jwk, sign_jwt = _make_rs256_test_helpers()
    jwk = make_jwk("kid-iss-check")
    jwks_body = json.dumps({"keys": [jwk]}).encode("utf-8")

    class _JWKSHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(jwks_body)))
            self.end_headers()
            self.wfile.write(jwks_body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    jwks_server = ThreadingHTTPServer(("127.0.0.1", 0), _JWKSHandler)
    jwks_port = int(jwks_server.server_address[1])
    threading.Thread(target=jwks_server.serve_forever, daemon=True).start()

    _init_temp_db(monkeypatch, tmp_path)
    db.seed_demo_matter()
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("CF_ACCESS_JWKS_URL", f"http://127.0.0.1:{jwks_port}/certs")
    monkeypatch.setenv("CF_ACCESS_AUD", "test-aud-tag")
    monkeypatch.setenv("CF_ACCESS_ADMIN_EMAILS", "operator@example.com")
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_ISSUER", raising=False)
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    now = int(time.time())
    tok_wrong_iss = sign_jwt(
        {"alg": "RS256", "kid": "kid-iss-check", "typ": "JWT"},
        {
            "aud": ["test-aud-tag"],
            "iss": "https://untrusted-issuer.example",
            "email": "operator@example.com",
            "sub": "user-1",
            "iat": now,
            "exp": now + 3600,
        },
    )
    tok_missing_iss = sign_jwt(
        {"alg": "RS256", "kid": "kid-iss-check", "typ": "JWT"},
        {
            "aud": ["test-aud-tag"],
            "email": "operator@example.com",
            "sub": "user-1",
            "iat": now,
            "exp": now + 3600,
        },
    )
    tok_trusted_iss = sign_jwt(
        {"alg": "RS256", "kid": "kid-iss-check", "typ": "JWT"},
        {
            "aud": ["test-aud-tag"],
            "iss": "https://trusted-team.cloudflareaccess.com",
            "email": "operator@example.com",
            "sub": "user-1",
            "iat": now,
            "exp": now + 3600,
        },
    )

    # Direct verification fails closed when neither CF_ACCESS_TEAM_DOMAIN nor CF_ACCESS_ISSUER is set
    ok_direct, reason_direct, claims_direct = flightdeck_app.verify_cf_access_jwt(tok_trusted_iss, now=now)
    assert ok_direct is False
    assert claims_direct is None
    assert "issuer" in reason_direct.lower()

    server, port = _start_test_server()
    try:
        # Without CF_ACCESS_TEAM_DOMAIN or CF_ACCESS_ISSUER, both untrusted and missing iss return 403
        for tok in (tok_wrong_iss, tok_missing_iss, tok_trusted_iss):
            st, body = _http_req(
                port,
                "GET",
                "/api/matters?tenant_id=spatialops-internal",
                headers={"Cf-Access-Jwt-Assertion": tok},
            )
            assert st == 403, f"Expected 403, got {st}: {body}"
            assert body["error"] == "CF_ACCESS_INVALID_JWT"

        # With explicit CF_ACCESS_ISSUER (trailing slash normalized), untrusted/missing iss still fail with 403
        monkeypatch.setenv("CF_ACCESS_ISSUER", "https://trusted-team.cloudflareaccess.com/")
        for tok in (tok_wrong_iss, tok_missing_iss):
            st, body = _http_req(
                port,
                "GET",
                "/api/matters?tenant_id=spatialops-internal",
                headers={"Cf-Access-Jwt-Assertion": tok},
            )
            assert st == 403, f"Expected 403, got {st}: {body}"
            assert body["error"] == "CF_ACCESS_INVALID_JWT"

        # Valid token matching CF_ACCESS_ISSUER succeeds with HTTP 200
        st, body = _http_req(
            port,
            "GET",
            "/api/matters?tenant_id=spatialops-internal",
            headers={"Cf-Access-Jwt-Assertion": tok_trusted_iss},
        )
        assert st == 200, f"Expected 200, got {st}: {body}"
    finally:
        server.shutdown()
        server.server_close()
        jwks_server.shutdown()
        jwks_server.server_close()


def test_cf_access_jwt_max_lifetime_and_direct_rs256_and_oidc_issuer_enforcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend import auth

    make_jwk, sign_jwt = _make_rs256_test_helpers()
    jwk = make_jwk("kid-life")
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud-life")
    monkeypatch.setattr(
        flightdeck_app,
        "_fetch_cf_jwks",
        lambda url, force_refresh=False: [jwk],
    )

    now = int(time.time())
    long_tok = sign_jwt(
        {"alg": "RS256", "kid": "kid-life"},
        {
            "aud": ["aud-life"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "u1",
            "iat": now,
            "exp": now + 7200,
        },
    )

    # Exceeding configured CF_ACCESS_MAX_TOKEN_LIFETIME fails closed
    monkeypatch.setenv("CF_ACCESS_MAX_TOKEN_LIFETIME", "3600")
    ok_long, reason_long, claims_long = flightdeck_app.verify_cf_access_jwt(long_tok, now=now)
    assert ok_long is False
    assert claims_long is None
    assert "lifetime" in reason_long.lower()

    # Invalid / non-positive CF_ACCESS_MAX_TOKEN_LIFETIME fails closed
    for bad_life in ("not-a-number", "0", "-10"):
        monkeypatch.setenv("CF_ACCESS_MAX_TOKEN_LIFETIME", bad_life)
        ok_bad, _, claims_bad = flightdeck_app.verify_cf_access_jwt(long_tok, now=now)
        assert ok_bad is False
        assert claims_bad is None

    # Default 24h lifetime accepts a 2h token
    monkeypatch.delenv("CF_ACCESS_MAX_TOKEN_LIFETIME", raising=False)
    ok_default, reason_default, claims_default = flightdeck_app.verify_cf_access_jwt(long_tok, now=now)
    assert ok_default is True, reason_default
    assert claims_default is not None

    # Direct auth.verify_rs256_jwt rejects empty expected_issuer and missing iss claim
    ok_empty_iss, _, _ = auth.verify_rs256_jwt(
        long_tok,
        jwks_url="https://spatialops.cloudflareaccess.com/cdn-cgi/access/certs",
        expected_auds=["aud-life"],
        expected_issuer="",
        fetch_jwks_fn=lambda url, force_refresh=False: [jwk],
        verify_sig_fn=flightdeck_app._verify_rs256_jwk,
        now=now,
    )
    assert ok_empty_iss is False

    no_iss_tok = sign_jwt(
        {"alg": "RS256", "kid": "kid-life"},
        {"aud": ["aud-life"], "sub": "u1", "iat": now, "exp": now + 600},
    )
    ok_no_iss, _, reason_no_iss = auth.verify_rs256_jwt(
        no_iss_tok,
        jwks_url="https://spatialops.cloudflareaccess.com/cdn-cgi/access/certs",
        expected_auds=["aud-life"],
        expected_issuer="https://spatialops.cloudflareaccess.com",
        fetch_jwks_fn=lambda url, force_refresh=False: [jwk],
        verify_sig_fn=flightdeck_app._verify_rs256_jwk,
        now=now,
    )
    assert ok_no_iss is False
    assert "iss" in reason_no_iss.lower()

    # verify_oidc_jwt and is_oidc_configured fail closed when OIDC_JWKS_URL is set without OIDC_ISSUER
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.setenv("OIDC_JWKS_URL", "https://auth.spatialops.test/jwks")
    monkeypatch.setenv("OIDC_AUDIENCE", "flightdeck-api")
    assert auth.is_oidc_configured() is False
    ok_oidc, principal_oidc, reason_oidc = flightdeck_app.verify_oidc_jwt(long_tok, now=now)
    assert ok_oidc is False
    assert principal_oidc is None
    assert "oidc_issuer" in reason_oidc.lower()

