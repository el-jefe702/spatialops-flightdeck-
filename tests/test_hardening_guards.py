import hashlib
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from backend import app as flightdeck_app  # noqa: E402
from backend import integrations as integ  # noqa: E402
from backend import ollama_helpers  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402


def test_allowed_push_blocks_non_gemini_from_shared_collection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    puts: list[str] = []
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(integ, "embed_768", lambda text: ([], "ollama_unavailable"))

    res = integ.push_two_tier(
        {"matter_slug": "guard_01", "entity": "spatialops", "qdrant_firewall": "ALLOWED"},
        [{"id": "d1", "text": "kerf 0.12mm plywood"}],
        {},
    )

    assert "drive_knowledge_768d" not in puts
    assert "flightdeck_spatialops_768d" not in puts
    assert "client_guard_01_nomic_768d" not in puts
    assert res["shared_collection"] is None
    assert res["pending_vault_chunks"] == 1
    assert res["pending_shared_chunks"] == 1
    assert "models/gemini-embedding-001" in res["shared_vector_guard"]
    pending = tmp_path / "data" / "qdrant_stage" / "guard_01" / "shared_gemini_pending.json"
    pending_vault = tmp_path / "data" / "qdrant_stage" / "guard_01" / "vault_nomic_pending.json"
    assert pending.is_file()
    assert pending_vault.is_file()
    assert len(json.loads(pending.read_text(encoding="utf-8"))) == 1
    assert len(json.loads(pending_vault.read_text(encoding="utf-8"))) == 1


def test_push_qdrant_768d_never_writes_fake_vector_or_blank_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    manifest = {
        "matter_id": "MAT-TEST-1",
        "drive_path": "/INTERNAL/MAT-TEST-1/",
        "classification": "INTERNAL",
        "committed_at": "2026-12-19T00:00:00Z",
        "qdrant_firewall": "ALLOWED",
    }
    res_blank = integ.push_qdrant_768d(manifest)
    assert res_blank["status"] == "FAIL_BLANK_QDRANT_KEY"

    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: ([], "gemini_key_unset"))
    res_guard = integ.push_qdrant_768d(manifest)
    assert res_guard["status"] == "STAGED_VECTOR_SPACE_GUARD"
    assert res_guard["indexed"] == 0


def test_push_two_tier_fails_fast_on_blank_qdrant_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_ENABLE_PUSH", "1")
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))

    with pytest.raises(ValueError, match="QDRANT_API_KEY is blank"):
        integ.push_two_tier(
            {"matter_slug": "blank_01", "entity": "spatialops", "qdrant_firewall": "ALLOWED"},
            [{"id": "d1", "text": "hello"}],
            {},
        )


def test_ollama_embed_circuit_breaker_skips_repeat_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integ.reset_embed_circuit_breaker()
    calls = {"n": 0}

    def fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        raise TimeoutError("ollama stalled")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    v1, s1 = integ.embed_768("first chunk")
    v2, s2 = integ.embed_768("second chunk")
    v3, s3 = integ.embed_768("third chunk")

    assert (v1, v2, v3) == ([], [], [])
    assert s1 == "ollama_unavailable"
    assert (s2, s3) == ("ollama_circuit_open", "ollama_circuit_open")
    assert calls["n"] == 1
    integ.reset_embed_circuit_breaker()


def test_ollama_generate_circuit_breaker_trips_on_tags_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ollama_helpers.reset_ollama_circuit_breaker()
    calls = {"n": 0}

    def fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        raise TimeoutError("ollama stalled")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    r1 = ollama_helpers._ollama_generate("prompt 1")
    r2 = ollama_helpers._ollama_generate("prompt 2")
    assert r1 == ("", "fallback")
    assert r2 == ("", "fallback")
    assert calls["n"] == 1
    ollama_helpers.reset_ollama_circuit_breaker()


def test_cf_tunnel_auth_guard_protects_api_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    monkeypatch.delenv("CF_ACCESS_JWKS_URL", raising=False)
    flightdeck_app.reset_cf_jwks_cache()

    assert flightdeck_app.check_request_auth({"Cf-Ray": "abc"}, "/api/health")[0] is True
    ok, code, err = flightdeck_app.check_request_auth({"Cf-Ray": "abc"}, "/api/events")
    assert (ok, code, err["error"]) == (False, 403, "CF_ACCESS_REQUIRED")
    ok2, code2, _ = flightdeck_app.check_request_auth({"Cf-Ray": "abc"}, "/api/stage04/commit")
    assert (ok2, code2) == (False, 403)
    # Unverified/forged JWT header must be rejected
    ok_fake, code_fake, err_fake = flightdeck_app.check_request_auth(
        {"Cf-Ray": "abc", "Cf-Access-Jwt-Assertion": "eyJhbGciOiJSUzI1NiJ9.test.sig"},
        "/api/events",
    )
    assert (ok_fake, code_fake, err_fake["error"]) == (False, 403, "CF_ACCESS_INVALID_JWT")
    # Omitting Cf-Ray must NOT bypass auth when REQUIRE_CF_ACCESS_JWT=true
    ok_no_ray, code_no_ray, err_no_ray = flightdeck_app.check_request_auth({}, "/api/events")
    assert (ok_no_ray, code_no_ray, err_no_ray["error"]) == (False, 403, "CF_ACCESS_REQUIRED")
    # Loopback without explicit FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN=true must fail closed
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    ok_no_optin, code_no_optin, err_no_optin = flightdeck_app.check_request_auth({}, "/api/events")
    assert (ok_no_optin, code_no_optin, err_no_optin["error"]) == (False, 403, "CF_ACCESS_REQUIRED")
    # Explicit local/test opt-out allows unauthenticated local requests when bound to loopback
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    assert flightdeck_app.check_request_auth({}, "/api/events")[0] is True
    # Non-loopback bind must still fail closed even when REQUIRE_CF_ACCESS_JWT=false and opt-in is set
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "0.0.0.0")
    ok_nonlocal, code_nonlocal, err_nonlocal = flightdeck_app.check_request_auth({}, "/api/events")
    assert (ok_nonlocal, code_nonlocal, err_nonlocal["error"]) == (False, 403, "CF_ACCESS_REQUIRED")


def _make_rs256_test_helpers() -> tuple[Any, Any]:
    import base64
    import hashlib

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

    def _make_jwk(kid: str = "guard-kid-1", use: str = "sig") -> dict[str, Any]:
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


def test_cf_access_jwt_crypto_verification_and_spoofed_header_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    make_jwk, sign_jwt = _make_rs256_test_helpers()
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "guard-aud-726")
    monkeypatch.setenv("CF_ACCESS_ADMIN_EMAILS", "operator@spatialops.llc")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    jwks_calls = {"n": 0, "keys": [make_jwk("kid-v1")]}

    def _fake_urlopen(req: Any, timeout: float = 5.0) -> Any:
        jwks_calls["n"] += 1

        class _Resp:
            def read(self) -> bytes:
                return json.dumps({"keys": jwks_calls["keys"]}).encode("utf-8")

            def __enter__(self) -> "_Resp":
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    now = int(time.time())

    # 1. Valid signed RS256 JWT succeeds and populates JWKS cache
    valid_jwt = sign_jwt(
        {"alg": "RS256", "kid": "kid-v1", "typ": "JWT"},
        {
            "aud": ["guard-aud-726"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "operator@spatialops.llc",
            "exp": now + 300,
            "nbf": now - 10,
        },
    )
    assert flightdeck_app.check_request_auth({"Cf-Access-Jwt-Assertion": valid_jwt}, "/api/matters") == (
        True,
        200,
        {},
    )
    assert flightdeck_app.check_request_auth({"Cf-Access-Jwt-Assertion": valid_jwt}, "/api/matters")[0] is True
    assert jwks_calls["n"] == 1  # cached in memory

    # 2. Key rotation: unknown kid triggers automatic JWKS refresh
    jwks_calls["keys"] = [make_jwk("kid-v2")]
    rotated_jwt = sign_jwt(
        {"alg": "RS256", "kid": "kid-v2", "typ": "JWT"},
        {
            "aud": ["guard-aud-726"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "operator@spatialops.llc",
            "exp": now + 300,
        },
    )
    assert flightdeck_app.check_request_auth({"Cf-Access-Jwt-Assertion": rotated_jwt}, "/api/matters")[0] is True
    assert jwks_calls["n"] == 2

    # 3. Wrong aud, wrong iss, expired exp, future nbf, malformed JWT -> 403
    bad_cases = [
        sign_jwt(
            {"alg": "RS256", "kid": "kid-v2"},
            {"aud": ["wrong-aud"], "iss": "https://spatialops.cloudflareaccess.com", "exp": now + 300},
        ),
        sign_jwt(
            {"alg": "RS256", "kid": "kid-v2"},
            {"aud": ["guard-aud-726"], "iss": "https://evil.cloudflareaccess.com", "exp": now + 300},
        ),
        sign_jwt(
            {"alg": "RS256", "kid": "kid-v2"},
            {"aud": ["guard-aud-726"], "iss": "https://spatialops.cloudflareaccess.com", "exp": now - 120},
        ),
        sign_jwt(
            {"alg": "RS256", "kid": "kid-v2"},
            {
                "aud": ["guard-aud-726"],
                "iss": "https://spatialops.cloudflareaccess.com",
                "exp": now + 600,
                "nbf": now + 300,
            },
        ),
        "not-a-valid-jwt",
    ]
    for bad_tok in bad_cases:
        ok, code, err = flightdeck_app.check_request_auth(
            {"Cf-Ray": "verify-test-ray", "Cf-Access-Jwt-Assertion": bad_tok},
            "/api/matters",
        )
        assert (ok, code, err["error"]) == (False, 403, "CF_ACCESS_INVALID_JWT")
        assert bad_tok not in json.dumps(err)

    # 4. Spoofed Cf-Access-Authenticated-User-Email alone is always rejected (token unset & token set)
    ok_email_unset, code_email_unset, _ = flightdeck_app.check_request_auth(
        {"Cf-Ray": "verify-test-ray", "Cf-Access-Authenticated-User-Email": "test@example.invalid"},
        "/api/matters",
    )
    assert ok_email_unset is False
    assert code_email_unset in (401, 403)

    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "verify-configured-token-value")
    ok_email_set, code_email_set, err_email_set = flightdeck_app.check_request_auth(
        {"Cf-Ray": "verify-test-ray", "Cf-Access-Authenticated-User-Email": "test@example.invalid"},
        "/api/matters",
    )
    assert (ok_email_set, code_email_set) == (False, 401)
    assert "verify-configured-token-value" not in json.dumps(err_email_set)

    ok_bad_jwt_set, code_bad_jwt_set, _ = flightdeck_app.check_request_auth(
        {"Cf-Ray": "verify-test-ray", "Cf-Access-Jwt-Assertion": "not-a-valid-jwt"},
        "/api/matters",
    )
    assert (ok_bad_jwt_set, code_bad_jwt_set) == (False, 403)


def test_http_matters_auth_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import http.client
    import threading
    import time
    from http.server import ThreadingHTTPServer

    make_jwk, sign_jwt = _make_rs256_test_helpers()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(flightdeck_app.db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(flightdeck_app.db, "DB_PATH", str(data_dir / "flightdeck.db"))
    flightdeck_app.db.init_db()
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "http-aud-726")
    monkeypatch.setenv("CF_ACCESS_ADMIN_EMAILS", "operator@spatialops.llc")
    monkeypatch.setattr(
        flightdeck_app,
        "_fetch_cf_jwks",
        lambda url, force_refresh=False: [make_jwk("http-kid-1")],
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _get(path: str, headers: dict[str, str] | None = None) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    try:
        # /api/health remains unauthenticated
        monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
        assert _get("/api/health") == 200

        # Case 2: FLIGHTDECK_API_TOKEN unset, REQUIRE_CF_ACCESS_JWT=true -> 403
        assert _get("/api/matters") in (401, 403)

        # Case 1: FLIGHTDECK_API_TOKEN set, spoofed email / malformed JWT -> 401/403
        monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "verify-configured-token-value")
        assert (
            _get(
                "/api/matters",
                {"Cf-Ray": "verify-test-ray", "Cf-Access-Authenticated-User-Email": "test@example.invalid"},
            )
            in (401, 403)
        )
        assert (
            _get(
                "/api/matters",
                {"Cf-Ray": "verify-test-ray", "Cf-Access-Jwt-Assertion": "not-a-valid-jwt"},
            )
            in (401, 403)
        )

        # Valid X-FlightDeck-Token and Bearer token -> 200 OK
        assert _get("/api/matters", {"X-FlightDeck-Token": "verify-configured-token-value", "X-Tenant-Id": "internal"}) == 200
        assert _get("/api/matters", {"Authorization": "Bearer verify-configured-token-value", "X-Tenant-Id": "internal"}) == 200

        # Valid signed RS256 JWT matching CF_ACCESS_AUD and CF_ACCESS_TEAM_DOMAIN -> 200 OK
        now = int(time.time())
        valid_jwt = sign_jwt(
            {"alg": "RS256", "kid": "http-kid-1", "typ": "JWT"},
            {
                "aud": ["http-aud-726"],
                "iss": "https://spatialops.cloudflareaccess.com",
                "sub": "operator@spatialops.llc",
                "exp": now + 300,
            },
        )
        assert _get("/api/matters", {"Cf-Access-Jwt-Assertion": valid_jwt, "X-Tenant-Id": "internal"}) == 200
    finally:
        server.shutdown()
        server.server_close()


def test_nginx_strips_untrusted_cf_headers_on_api_proxy() -> None:
    import re

    nginx_raw = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    proxy_snippet = (REPO_ROOT / "nginx-proxy-headers.conf").read_text(encoding="utf-8")
    nginx = nginx_raw.replace("include /etc/nginx/snippets/proxy-api-headers.conf;", proxy_snippet)
    assert "geo $cf_tunnel_trusted" in nginx
    assert "map $cf_tunnel_trusted $proxy_cf_access_jwt" in nginx
    assert "map $cf_tunnel_trusted $proxy_cf_ray" in nginx
    assert "map $cf_tunnel_trusted $proxy_cf_connecting_ip" in nginx

    api_match = re.search(r"location\s+/api/\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert api_match is not None
    api_block = api_match.group(1)
    assert "proxy_set_header Cf-Ray $proxy_cf_ray;" in api_block
    assert "proxy_set_header Cf-Connecting-Ip $proxy_cf_connecting_ip;" in api_block
    assert "proxy_set_header Cf-Access-Jwt-Assertion $proxy_cf_access_jwt;" in api_block
    assert 'proxy_set_header Cf-Access-Authenticated-User-Email "";' in api_block


def test_rsi_audit_only_does_not_mutate_and_splits_counters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(tmp_path / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(tmp_path / "pipeline_state.json"))
    mutated = {"called": False}

    def boom() -> tuple[bool, str]:
        mutated["called"] = True
        return True, "should not run"

    monkeypatch.setattr(rsi, "MUTATION_PIPELINE", [("MUT-TEST", boom)])
    entry = rsi.run_single_generation(allow_mutations=False)

    assert mutated["called"] is False
    assert entry["mode"] == "audit_only"
    assert entry["audit_cycle"] == 1
    assert entry["generation"] == 0
    assert entry["applied_mutations"] == []


def test_nginx_static_asset_caching_and_js_gzip() -> None:
    import re

    nginx_raw = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    html_sec_snippet = (REPO_ROOT / "nginx-security-headers-html.conf").read_text(encoding="utf-8")
    nginx = nginx_raw.replace(
        "include /etc/nginx/snippets/security-headers.conf;", sec_snippet
    ).replace(
        "include /etc/nginx/snippets/security-headers-html.conf;", html_sec_snippet
    )

    # 1. text/javascript included alongside application/javascript in gzip_types
    gzip_match = re.search(r"gzip_types\s+([^;]+);", nginx)
    assert gzip_match is not None
    gzip_types = gzip_match.group(1).split()
    assert "application/javascript" in gzip_types
    assert "text/javascript" in gzip_types
    assert "text/css" in gzip_types

    # 2. Immutable 1-year caching for hashed WOFF2 fonts with all 4 security headers
    woff2_match = re.search(
        r"location\s+~\*\s+\^/assets/fonts/\.\*\\\.woff2\$\s*\{([^}]*)\}",
        nginx,
        re.DOTALL,
    )
    assert woff2_match is not None, "Missing immutable location block for /assets/fonts/*.woff2"
    woff2_block = woff2_match.group(1)
    assert 'Cache-Control "public, max-age=31536000, immutable"' in woff2_block
    for hdr in ("X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options", "Content-Security-Policy"):
        assert hdr in woff2_block

    # 3. Bounded 24h caching for /assets/ with all 4 security headers (no longer no-cache)
    assets_match = re.search(r"location\s+/assets/\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert assets_match is not None
    assets_block = assets_match.group(1)
    assert 'Cache-Control "public, max-age=86400"' in assets_block
    assert 'Cache-Control "no-cache"' not in assets_block
    for hdr in ("X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options", "Content-Security-Policy"):
        assert hdr in assets_block

    # 4. HTML routes use ETag revalidation (no-cache without no-store/expires -1) for SW precaching and allow Telegram framing via CSP, while /api/ keeps no-store
    html_match = re.search(r"location\s+~\*\s+\\\.\(\?:html\)\$\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert html_match is not None
    html_block = html_match.group(1)
    assert 'Cache-Control "no-cache"' in html_block
    assert "no-store" not in html_block
    assert "expires -1" not in html_block
    assert "X-Frame-Options" not in html_block
    assert (
        "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org https://t.me https://webk.telegram.org https://webz.telegram.org tg:;"
        in html_block
    )
    api_match = re.search(r"location\s+/api/\s*\{([^}]*)\}", nginx, re.DOTALL)
    assert api_match is not None
    assert 'Cache-Control "no-store"' in api_match.group(1)

    # 5. RSI fitness evaluation maintains full delivery_hardening & offline_sovereignty scores
    fitness = rsi.evaluate_fitness()
    assert fitness["breakdown"]["delivery_hardening"] == 15.0
    assert fitness["breakdown"]["offline_sovereignty"] == 20.0
    ok, _ = rsi.verify_invariants()
    assert ok is True


def test_precompiled_tailwind_css_replaces_runtime_compiler() -> None:
    dash = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
    tw_css = dash / "assets" / "vendor" / "tailwind.min.css"
    tw_js = dash / "assets" / "vendor" / "tailwindcss.js"

    assert tw_css.is_file(), "Precompiled tailwind.min.css must exist"
    assert not tw_js.exists(), "Runtime tailwindcss.js compiler must be removed"
    size = tw_css.stat().st_size
    assert 5_000 < size < 100_000, f"Unexpected tailwind.min.css size: {size}"

    css_text = tw_css.read_text(encoding="utf-8")
    for selector in (
        ".bg-surface",
        ".text-on-surface",
        ".bg-primary-container",
        ".px-md",
        ".text-mono-sm",
        ".duration-state-change",
        "min(20rem,calc(100vw - 2rem))",
        ".sr-only",
        ".focus\\:not-sr-only",
    ):
        assert selector in css_text, f"Missing expected utility {selector!r} in tailwind.min.css"

    all_html = [dash / "index.html", *sorted(dash.glob("*/code.html"))]
    assert len(all_html) == 8
    for page in all_html:
        html = page.read_text(encoding="utf-8")
        assert "/assets/vendor/tailwind.min.css" in html, f"{page.name} missing tailwind.min.css link"
        assert "tailwindcss.js" not in html, f"{page.name} still references tailwindcss.js"
        assert "cdn.tailwindcss.com" not in html, f"{page.name} references external Tailwind CDN"
        assert 'id="tailwind-config"' not in html, f"{page.name} still embeds inline tailwind-config"

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "AS tailwind-builder" in dockerfile
    assert "TAILWIND_VERSION=" in dockerfile
    assert "TAILWIND_SHA256=" in dockerfile
    assert "COPY --from=tailwind-builder /build/tailwind.min.css /usr/share/nginx/html/assets/vendor/tailwind.min.css" in dockerfile


def test_material_symbols_woff2_subsetted_and_font_display_swap() -> None:
    import re
    import subset_material_symbols as sms

    dash = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
    fonts_css = (dash / "assets" / "fonts" / "fonts.css").read_text(encoding="utf-8")
    ms_block = re.search(
        r"@font-face\s*\{[^}]*font-family:\s*'Material Symbols Outlined'[^}]*\}",
        fonts_css,
        re.DOTALL,
    )
    assert ms_block is not None
    assert "font-display: swap;" in ms_block.group(0)
    assert "font-display: block;" not in ms_block.group(0)

    font_path = dash / "assets" / "fonts" / "font_fd19e771c0.woff2"
    raw = font_path.read_bytes()
    assert raw[:4] == b"wOF2"
    assert 1_000 < len(raw) < 100_000, f"Expected subsetted WOFF2 < 100 KB, got {len(raw)} bytes"

    icons = sms.collect_used_icons(dash)
    assert len(icons) >= 40
    ok, missing = sms.verify_ligatures_in_font(font_path, icons)
    assert ok, f"Subsetted Material Symbols WOFF2 missing ligatures: {missing}"


def test_split_dashboard_modules_replace_flightdeck_nav_stub(tmp_path: Path) -> None:
    import re
    import subprocess
    import smoke_test

    expected_modules = (
        "flightdeck-core.js",
        "flightdeck-shell.js",
        "flightdeck-stages.js",
        "flightdeck-stage02.js",
        "flightdeck-actions.js",
    )

    # 1. Dead stub file is deleted
    assets_dir = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
    assert not (assets_dir / "flightdeck-nav.js").exists()

    # 2. audit_inner_quality reports metrics for all 5 active modules and omits flightdeck-nav.js
    iq = rsi.audit_inner_quality()
    audited_files = {entry["file"]: entry for entry in iq["files"]}
    assert "stitch_spatialops_flightdeck_dashboard/assets/flightdeck-nav.js" not in audited_files
    for mod in expected_modules:
        rel = f"stitch_spatialops_flightdeck_dashboard/assets/{mod}"
        assert rel in audited_files, f"audit_inner_quality missing {rel}"
        assert audited_files[rel]["lines"] > 10

    # 3. smoke_test.REQUIRED_ASSETS lists all 5 active modules and omits flightdeck-nav.js
    assert "/assets/flightdeck-nav.js" not in smoke_test.REQUIRED_ASSETS
    for mod in expected_modules:
        assert f"/assets/{mod}" in smoke_test.REQUIRED_ASSETS

    # 4. self_repair.sh HTML repair snippet strips stale flightdeck-nav.js, injects all 5 modules in order, and is idempotent
    self_repair_text = (REPO_ROOT / "scripts" / "self_repair.sh").read_text(encoding="utf-8")
    m = re.search(r"REPAIRED_HTML=\$\(DASHBOARD_DIR=\"\$\{DASHBOARD_DIR\}\" python3 - <<'PY'\n(.*?)\nPY\n\)", self_repair_text, re.DOTALL)
    assert m is not None, "Could not locate HTML repair python block in scripts/self_repair.sh"
    repair_script = m.group(1)

    stage_dir = tmp_path / "spatialops_flight_deck"
    stage_dir.mkdir()
    sample_html = stage_dir / "code.html"
    sample_html.write_text(
        '<!doctype html><html><head><link rel="icon" type="image/svg+xml" href="/favicon.svg">'
        '<link href="/assets/fonts/fonts.css?v=2" rel="stylesheet"></head><body>\n'
        '  <script src="/assets/flightdeck-nav.js?v=2"></script>\n'
        '</body></html>\n',
        encoding="utf-8",
    )

    env = {"DASHBOARD_DIR": str(tmp_path)}
    first_run = subprocess.run([sys.executable, "-c", repair_script], env=env, capture_output=True, text=True, check=True)
    assert first_run.stdout.strip() == "1"

    repaired = sample_html.read_text(encoding="utf-8")
    assert "flightdeck-nav.js" not in repaired
    positions = [repaired.index(f'<script src="/assets/{mod}?v=2"></script>') for mod in expected_modules]
    assert positions == sorted(positions), "Split modules must preserve canonical load order"

    second_run = subprocess.run([sys.executable, "-c", repair_script], env=env, capture_output=True, text=True, check=True)
    assert second_run.stdout.strip() == "0"
    assert sample_html.read_text(encoding="utf-8") == repaired


def test_quote_brake_enforced_from_persisted_state_across_api_and_stage02(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import http.client
    import threading
    from http.server import ThreadingHTTPServer

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(flightdeck_app.db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(flightdeck_app.db, "DB_PATH", str(data_dir / "flightdeck.db"))
    flightdeck_app.db.reset_init_state()
    flightdeck_app.db.init_db()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setattr(
        flightdeck_app.FlightDeckAPIHandler,
        "_ollama_generate",
        staticmethod(lambda *args, **kwargs: ("", "fallback")),
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            body = json.dumps(payload).encode("utf-8")
            conn.request(
                "POST",
                path,
                body=body,
                headers={"Content-Type": "application/json", "X-Tenant-Id": "internal"},
            )
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
        finally:
            conn.close()

    try:
        mid = "MAT-20261216-001"
        mid_skip = "MAT-20261225-101"
        mid_inline = "MAT-20261225-102"
        mid_pz = "MAT-20261225-103"
        mid_fail = "MAT-20261225-104"
        flightdeck_app.db.seed_demo_matter("internal")
        flightdeck_app.db.create_matter("internal", mid_skip)
        flightdeck_app.db.create_matter("internal", mid_inline)
        flightdeck_app.db.create_matter("internal", mid_pz)
        flightdeck_app.db.create_matter("internal", mid_fail)

        # 1. Spoofed pilot_zero=True on a PARTNER_25 matter -> 409 QUOTE_BRAKE_ENGAGED
        code, res = _post("/api/state", {"matter_id": mid, "selectedStage": "02", "pilot_zero": True})
        assert (code, res["error"]) == (409, "QUOTE_BRAKE_ENGAGED")
        assert flightdeck_app.db.get_state("internal", mid)["selectedStage"] == "03-m1"

        # 2. Direct jumps to 02c, 03-m2, 04, 05 -> 409 QUOTE_BRAKE_ENGAGED
        for stage in ("02", "02c", "03-m2", "04", "05"):
            code_skip, res_skip = _post("/api/state", {"matter_id": mid_skip, "selectedStage": stage})
            assert (code_skip, res_skip["error"]) == (409, "QUOTE_BRAKE_ENGAGED")

        # 3. Inline self-approval in POST /api/state (with or without selectedStage) -> 409 QUOTE_BRAKE_ENGAGED
        code_in1, res_in1 = _post(
            "/api/state",
            {"matter_id": mid_inline, "selectedStage": "02", "gates": {"03-m1": "APPROVED"}},
        )
        assert (code_in1, res_in1["error"]) == (409, "QUOTE_BRAKE_ENGAGED")
        assert flightdeck_app.db.get_state("internal", mid_inline)["gates"]["03-m1"] == "UNAPPROVED"

        code_in2, res_in2 = _post(
            "/api/state",
            {"matter_id": mid_inline, "gates": {"03-m1": "APPROVED"}},
        )
        assert (code_in2, res_in2["error"]) == (409, "QUOTE_BRAKE_ENGAGED")
        assert flightdeck_app.db.get_state("internal", mid_inline)["gates"]["03-m1"] == "UNAPPROVED"

        # Direct db.update_state without allow_quote_approval also refuses to set 03-m1=APPROVED
        st_direct = flightdeck_app.db.update_state("internal", {"matter_id": mid_inline, "gates": {"03-m1": "APPROVED"}})
        assert st_direct["gates"]["03-m1"] == "UNAPPROVED"

        # Inline pricing_tier=PILOT_ZERO combined with Stage 02 jump in same request -> still 409
        code_combo, res_combo = _post(
            "/api/state",
            {"matter_id": mid_inline, "pricing_tier": "PILOT_ZERO", "selectedStage": "02"},
        )
        assert (code_combo, res_combo["error"]) == (409, "QUOTE_BRAKE_ENGAGED")
        assert flightdeck_app.db.get_state("internal", mid_inline)["pricing_tier"] == "PARTNER_25"

        # 4. Stage 02 execution route (/api/stage02/generate) also enforces 03-m1 quote brake
        code_gen_blocked, res_gen_blocked = _post(
            "/api/stage02/generate",
            {"matter_id": mid, "kind": "spec"},
        )
        assert (code_gen_blocked, res_gen_blocked["error"]) == (409, "QUOTE_BRAKE_ENGAGED")
        assert not (data_dir / "tenants" / "internal" / mid / f"{mid}_Spec_v1.1.md").exists()

        # 5. Pre-quote transitions and HELD verdict remain allowed via POST /api/state
        for pre_stage in ("00", "01", "01b", "03-m1"):
            code_pre, _ = _post("/api/state", {"matter_id": mid, "selectedStage": pre_stage})
            assert code_pre == 200
        code_held, st_held = _post("/api/state", {"matter_id": mid, "gates": {"03-m1": "HELD"}})
        assert code_held == 200
        assert st_held["gates"]["03-m1"] == "HELD"

        # 6. Dedicated POST /api/stage03m1/approve records pricing parity, sets APPROVED, logs audit event
        code_app, res_app = _post(
            "/api/stage03m1/approve",
            {
                "matter_id": mid,
                "pricing_tier": "PARTNER_25",
                "full_value_usd": 4800.0,
                "overhead_floor_usd": 1420.0,
                "quote_usd": 3600.0,
            },
        )
        assert code_app == 200
        assert res_app["status"] == "APPROVED"
        assert res_app["state"]["gates"]["03-m1"] == "APPROVED"
        assert res_app["state"]["quote_usd"] == 3600.0
        assert any("03-M1 Commercial Quote Gate APPROVED" in ev["msg"] for ev in res_app["state"]["events"])

        # After explicit approval, POST /api/state to Stage 02 and /api/stage02/generate succeed
        code_s02, st_s02 = _post("/api/state", {"matter_id": mid, "selectedStage": "02"})
        assert code_s02 == 200
        assert st_s02["selectedStage"] == "02"

        code_gen_ok, res_gen_ok = _post("/api/stage02/generate", {"matter_id": mid, "kind": "spec"})
        assert code_gen_ok == 200
        assert f"{mid}_Spec_v1.1.md" in res_gen_ok["generated"]

        # An unseeded/unknown matter must fail closed with 404 (must NOT inherit approval or auto-seed)
        code_new_blocked, res_new_blocked = _post(
            "/api/state",
            {"matter_id": "MAT-20261225-999", "selectedStage": "02"},
        )
        assert (code_new_blocked, res_new_blocked["error"]) == (404, "matter_not_found")
        assert flightdeck_app.db.get_matter("MAT-20261225-999") is None

        # 7. Saving pricing_tier == PILOT_ZERO without approval keeps 03-m1 UNAPPROVED and blocks Stage 02
        code_set_pz, st_pz = _post(
            "/api/state",
            {"matter_id": mid_pz, "pricing_tier": "PILOT_ZERO", "quote_usd": 0.0},
        )
        assert code_set_pz == 200
        assert st_pz["pricing_tier"] == "PILOT_ZERO"
        assert st_pz["gates"]["03-m1"] == "UNAPPROVED"

        code_pz_blocked, res_pz_blocked = _post("/api/state", {"matter_id": mid_pz, "selectedStage": "02"})
        assert (code_pz_blocked, res_pz_blocked["error"]) == (409, "QUOTE_BRAKE_ENGAGED")

        code_pz_gen_blocked, res_pz_gen_blocked = _post("/api/stage02/generate", {"matter_id": mid_pz, "kind": "spec"})
        assert (code_pz_gen_blocked, res_pz_gen_blocked["error"]) == (409, "QUOTE_BRAKE_ENGAGED")

        # Explicit POST /api/stage03m1/approve sets gates["03-m1"] == PILOT_ZERO and unlocks Stage 02
        code_pz_app, res_pz_app = _post(
            "/api/stage03m1/approve",
            {"matter_id": mid_pz, "pricing_tier": "PILOT_ZERO", "quote_usd": 0.0},
        )
        assert code_pz_app == 200
        assert res_pz_app["state"]["gates"]["03-m1"] == "PILOT_ZERO"

        code_pz_s02, st_pz_s02 = _post("/api/state", {"matter_id": mid_pz, "selectedStage": "02"})
        assert code_pz_s02 == 200
        assert st_pz_s02["selectedStage"] == "02"

        code_pz_gen, _ = _post("/api/stage02/generate", {"matter_id": mid_pz, "kind": "spec"})
        assert code_pz_gen == 200

        # 8. POST /api/matter/fail_hard still transitions directly to Stage 05 even when 03-m1 is UNAPPROVED
        code_fail, res_fail = _post(
            "/api/matter/fail_hard",
            {"matter_id": mid_fail, "reason": "Unrecoverable mechanical interference"},
        )
        assert code_fail == 200
        assert res_fail["selectedStage"] == "05"
        assert res_fail["state"]["gates"]["03-m1"] == "UNAPPROVED"
    finally:
        server.shutdown()
        server.server_close()


def test_db_create_and_update_state_enforce_canonical_matter_id_and_preserve_legacy_reads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if str(REPO_ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "backend"))
    import db as backend_db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(backend_db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(backend_db, "DB_PATH", str(data_dir / "flightdeck.db"))
    backend_db.reset_init_state()
    backend_db.init_db()

    for bad_id in ("db", "MAT", "MAT-20260401", "MAT-20260401-0001", "../evil", "", "   ", 123):
        with pytest.raises(ValueError, match="invalid_matter_id"):
            backend_db.create_matter("internal", bad_id)  # type: ignore[arg-type]

    for bad_id in ("db", "MAT", "MAT-20260401", "../evil", 123):
        with pytest.raises(ValueError, match="invalid_matter_id"):
            backend_db.update_state("internal", {"matter_id": bad_id, "entity": "SpatialOps"})

    # None / blank matter_id in update_state continues to target the latest matter
    backend_db.seed_demo_matter("internal")
    updated = backend_db.update_state("internal", {"nickname": "Latest Rig"})
    assert updated["nickname"] == "Latest Rig"

    # Malformed IDs were never inserted into SQLite
    existing_ids = {m["matter_id"] for m in backend_db.list_matters("internal", archived="all")}
    assert "db" not in existing_ids
    assert "MAT" not in existing_ids

    # Pre-existing legacy rows already in SQLite remain readable via get_state
    now = backend_db.utc_now()
    with backend_db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO matters (
                tenant_id, matter_id, revision, entity, isolated, selected_stage, frozen_release,
                pricing_tier, full_value_usd, overhead_floor_usd, quote_usd, quote_breakdown,
                webhook_queue_count, idempotency_locked, nickname, intake_summary, created_at, updated_at
            ) VALUES ('internal', 'LEGACY-001', 'v1.0', 'SpatialOps', 1, '00', 0, 'PARTNER_25', 4800.0, 1420.0, 3600.0, '', 0, 1, 'Legacy Row', '', ?, ?)
            """,
            (now, now),
        )
    legacy_state = backend_db.get_state("internal", "LEGACY-001")
    assert legacy_state["matter_id"] == "LEGACY-001"
    assert legacy_state["nickname"] == "Legacy Row"


def test_http_matter_id_validation_blocks_db_and_cross_matter_root_file_disclosure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import io
    import threading
    import urllib.error
    import zipfile
    from http.server import ThreadingHTTPServer

    if str(REPO_ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "backend"))
    import db as backend_db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(backend_db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(backend_db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setattr(integ, "sync_drive_catalog", lambda manifest, path: {"status": "ok"})
    monkeypatch.setattr(integ, "push_qdrant_768d", lambda manifest: {"status": "ok"})

    backend_db.reset_init_state()
    backend_db.init_db()

    mid_a = "MAT-20260401-001"
    mid_b = "MAT-20260401-002"
    backend_db.create_matter("internal", mid_a, entity="SpatialOps", isolated=True)
    backend_db.create_matter("internal", mid_b, entity="SLCreations", isolated=True)
    backend_db.update_state(
        "internal",
        {
            "matter_id": mid_b,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"},
        },
        allow_quote_approval=True,
    )

    tdir = data_dir / "tenants" / "internal"
    tdir.mkdir(parents=True, exist_ok=True)
    canary_name = f"{mid_a}_canary.txt"
    own_deliv = f"{mid_b}_Deliverable_v1.1.pdf"
    own_inv = f"INV-{mid_b}_v1.1.pdf"
    deliv_bytes = b"%PDF-1.4 matter B deliverable"
    inv_bytes = b"%PDF-1.4 matter B invoice"
    (tdir / canary_name).write_text("MATTER_A_CANARY_SECRET", encoding="utf-8")
    (tdir / own_deliv).write_bytes(deliv_bytes)
    (tdir / f"{own_deliv[:-4]}.meta.json").write_text(
        json.dumps(
            {
                "tenant_id": "internal",
                "matter_id": mid_b,
                "stage": "02c",
                "brand": "slcreations",
                "pdf_file": own_deliv,
                "pdf_bytes": len(deliv_bytes),
                "pdf_sha256": hashlib.sha256(deliv_bytes).hexdigest(),
                "typst_version": "typst 0.15.1",
            }
        ),
        encoding="utf-8",
    )
    (tdir / own_inv).write_bytes(inv_bytes)
    (tdir / f"{own_inv}.meta.json").write_text(
        json.dumps(
            {
                "tenant_id": "internal",
                "matter_id": mid_b,
                "brand": "slcreations",
                "pdf": own_inv,
                "pdf_bytes": len(inv_bytes),
                "pdf_sha256": hashlib.sha256(inv_bytes).hexdigest(),
                "typst_version": "typst 0.15.1",
            }
        ),
        encoding="utf-8",
    )
    (tdir / "pipeline_state.json").write_text('{"secret": true}', encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def req(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, bytes]:
        url = f"http://127.0.0.1:{port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"X-Tenant-Id": "internal"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5.0) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        # Short matter_id values rejected on POST /api/matters and POST /api/state
        for bad_id in ("db", "MAT"):
            st_create, _ = req("POST", "/api/matters", {"matter_id": bad_id, "entity": "SpatialOps"})
            assert st_create == 400
            st_state, _ = req("POST", "/api/state", {"matter_id": bad_id, "entity": "SpatialOps"})
            assert st_state == 400

        # Local proof checks: flightdeck.db and cross-matter canary never disclosed
        st_db, body_db = req("GET", "/api/stage02/file?matter_id=db&name=flightdeck.db")
        assert st_db == 400
        assert not (st_db == 200 and body_db.startswith(b"SQLite format 3\x00"))

        st_db_valid_mid, body_db_valid_mid = req("GET", f"/api/stage02/file?matter_id={mid_b}&name=flightdeck.db")
        assert st_db_valid_mid == 403
        assert not body_db_valid_mid.startswith(b"SQLite format 3\x00")

        st_pipe, _ = req("GET", f"/api/stage02/file?matter_id={mid_b}&name=pipeline_state.json")
        assert st_pipe == 404

        st_file_short, _ = req("GET", f"/api/stage02/file?matter_id=MAT&name={canary_name}")
        assert st_file_short == 400

        st_file_cross, _ = req("GET", f"/api/stage02/file?matter_id={mid_b}&name={canary_name}")
        assert st_file_cross == 404

        # Legitimate root artifacts for matter B still served
        st_own, body_own = req("GET", f"/api/stage02/file?matter_id={mid_b}&name={own_deliv}")
        assert st_own == 200
        assert b"matter B deliverable" in body_own

        # Stage 05 bundle excludes other matters' root files, flightdeck.db, and pipeline_state.json
        st_bundle, body_bundle = req("GET", f"/api/stage05/bundle?matter_id={mid_b}")
        assert st_bundle == 200
        with zipfile.ZipFile(io.BytesIO(body_bundle), "r") as zf:
            bundle_names = set(zf.namelist())
        assert canary_name not in bundle_names
        assert "flightdeck.db" not in bundle_names
        assert "pipeline_state.json" not in bundle_names
        assert own_deliv in bundle_names
        assert own_inv in bundle_names

        # Stage 04 catalog commit excludes other matters' root files, flightdeck.db, and pipeline_state.json
        st_commit, body_commit = req("POST", "/api/stage04/commit", {"matter_id": mid_b})
        assert st_commit == 200
        manifest_files = {a["file"] for a in json.loads(body_commit.decode("utf-8"))["manifest"]["artifacts"]}
        assert canary_name not in manifest_files
        assert "flightdeck.db" not in manifest_files
        assert "pipeline_state.json" not in manifest_files
        assert own_deliv in manifest_files
        assert own_inv in manifest_files
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "bad_branch",
    [
        "main",
        "master",
        "HEAD",
        "--help",
        "-f",
        "../bad",
        "rsi/../main",
        "rsi/foo..bar",
        "rsi/foo bar",
        "rsi/foo\nbar",
        "rsi/.hidden",
        "rsi/-flag",
        "rsi/foo.lock",
        "rsi/foo.",
        "feature/not-rsi",
        "rsi/",
    ],
)
def test_validate_stage_branch_rejects_unsafe_names(bad_branch: str) -> None:
    with pytest.raises(ValueError):
        rsi.validate_stage_branch(bad_branch)


def test_validate_stage_branch_accepts_valid_rsi_branches() -> None:
    assert rsi.validate_stage_branch("") == ""
    assert rsi.validate_stage_branch("rsi/auto-stage") == "rsi/auto-stage"
    assert rsi.validate_stage_branch("rsi/gen_01.v2") == "rsi/gen_01.v2"


def test_rsi_run_enforces_server_side_mode_and_validates_stage_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import http.client
    import subprocess
    import threading
    from http.server import ThreadingHTTPServer

    # Set up an isolated temporary git repository so no real repo state is mutated
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "README.md").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo_dir, check=True, capture_output=True)
    initial_main_sha = subprocess.check_output(
        ["git", "rev-parse", "main"], cwd=repo_dir, text=True
    ).strip()

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(flightdeck_app.db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(flightdeck_app.db, "DB_PATH", str(data_dir / "flightdeck.db"))
    flightdeck_app.db.reset_init_state()
    flightdeck_app.db.init_db()

    monkeypatch.setattr(rsi, "PROJECT_DIR", str(repo_dir))
    monkeypatch.setattr(rsi, "DASHBOARD_DIR", str(repo_dir / "dashboard"))
    monkeypatch.setattr(rsi, "NGINX_CONF", str(repo_dir / "nginx.conf"))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "MUTATION_PIPELINE", [])
    monkeypatch.setattr(rsi, "verify_invariants", lambda: (True, "ok"))
    monkeypatch.setattr(
        rsi,
        "evaluate_fitness",
        lambda: {
            "score": 100.0,
            "findings": [],
            "manifest_digest": "deadbeef",
            "breakdown": {},
        },
    )
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _post(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            body = json.dumps(payload).encode("utf-8")
            conn.request("POST", "/api/rsi/run", body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    try:
        # 1. RSI_MODE=audit blocks approve_mutations=True and valid stage_branch with HTTP 403
        monkeypatch.setenv("RSI_MODE", "audit")
        status, data = _post({"cycles": 1, "max_mutations": 1, "approve_mutations": True})
        assert status == 403
        assert data["error"] == "RSI_MUTATIONS_DISABLED"

        status, data = _post({"cycles": 1, "max_mutations": 1, "stage_branch": "rsi/auto-stage"})
        assert status == 403
        assert data["error"] == "RSI_MUTATIONS_DISABLED"

        # Default UI audit-only request still succeeds under RSI_MODE=audit
        status, data = _post({"cycles": 1, "max_mutations": 1})
        assert status == 200
        assert data["runs"][0]["mode"] == "audit_only"

        # 2. Protected branch names and git flag injection are rejected with HTTP 400
        for bad_branch in ("main", "--help", "../bad"):
            status, data = _post(
                {"cycles": 1, "max_mutations": 1, "approve_mutations": True, "stage_branch": bad_branch}
            )
            assert status == 400
            assert data["error"] == "invalid_stage_branch"

        # Verify main branch was never moved or overwritten
        assert (
            subprocess.check_output(["git", "rev-parse", "main"], cwd=repo_dir, text=True).strip()
            == initial_main_sha
        )

        # 3. RSI_MODE=mutate accepts valid rsi/auto-stage branch and checks it out
        monkeypatch.setenv("RSI_MODE", "mutate")
        status, data = _post(
            {"cycles": 1, "max_mutations": 1, "approve_mutations": True, "stage_branch": "rsi/auto-stage"}
        )
        assert status == 200
        assert data["runs"][0]["mode"] == "branch:rsi/auto-stage"
        active_branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir, text=True
        ).strip()
        assert active_branch == "rsi/auto-stage"

        # 4. Invalid branch still rejected with 400 even under RSI_MODE=mutate
        status, data = _post(
            {"cycles": 1, "max_mutations": 1, "approve_mutations": True, "stage_branch": "main"}
        )
        assert status == 400
        assert data["error"] == "invalid_stage_branch"

        # 5. Subprocess git failure returns clean HTTP 500 JSON error instead of crashing
        def fail_run(*args: Any, **kwargs: Any) -> Any:
            raise subprocess.CalledProcessError(128, ["git", "checkout"])

        monkeypatch.setattr(rsi, "run_single_generation", fail_run)
        status, data = _post(
            {"cycles": 1, "max_mutations": 1, "approve_mutations": True, "stage_branch": "rsi/auto-stage"}
        )
        assert status == 500
        assert data["error"] == "rsi_git_error"
    finally:
        server.shutdown()
        server.server_close()


def test_rsi_cli_rejects_invalid_stage_branch() -> None:
    import subprocess

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "recursive_self_improve.py"), "--once", "--stage-branch", "main"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert "Invalid stage_branch" in proc.stderr
