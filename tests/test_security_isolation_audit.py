"""Unit tests for Priority 1 (Security & Zero Trust) and Priority 2 (Data & Brand Isolation) audit fixes."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402
from backend import branding  # noqa: E402
from backend import integrations as integ  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import routes_stage02  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers for pure-stdlib RS256 test JWT generation
# ---------------------------------------------------------------------------

# Two fixed 512-bit test primes (1024-bit RSA modulus) for deterministic unit tests only.
_TEST_P = (
    0xD4B5A7E9C3F1A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F708192A3B
    << 256
) + 0x4C5D6E7F8091A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F708192B7D
_TEST_Q = (
    0xE1F2A3B4C5D6E7F8091A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E6F70
    << 256
) + 0x8192A3B4C5D6E7F8091A2B3C4D5E6F708192A3B4C5D6E7F8091A2B3C4D5E70E1


def _next_prime(start: int) -> int:
    n = start | 1
    while True:
        # Deterministic Miller-Rabin with small bases (sufficient for test key generation)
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


_RSA_P = _next_prime(_TEST_P)
_RSA_Q = _next_prime(_TEST_Q)
_RSA_N = _RSA_P * _RSA_Q
_RSA_E = 65537
_RSA_D = pow(_RSA_E, -1, (_RSA_P - 1) * (_RSA_Q - 1))


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _int_to_b64url(val: int) -> str:
    length = (val.bit_length() + 7) // 8
    return _b64url_encode(val.to_bytes(length, "big"))


def _make_test_jwk(kid: str = "test-kid-1") -> Dict[str, Any]:
    return {
        "kty": "RSA",
        "kid": kid,
        "alg": "RS256",
        "use": "sig",
        "n": _int_to_b64url(_RSA_N),
        "e": _int_to_b64url(_RSA_E),
    }


def _sign_rs256_jwt(header: Dict[str, Any], payload: Dict[str, Any]) -> str:
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    k = (_RSA_N.bit_length() + 7) // 8
    digest = hashlib.sha256(signing_input).digest()
    t = flightdeck_app._SHA256_DIGEST_INFO + digest
    ps_len = k - len(t) - 3
    em = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t
    sig_int = pow(int.from_bytes(em, "big"), _RSA_D, _RSA_N)
    sig_b64 = _b64url_encode(sig_int.to_bytes(k, "big"))
    return f"{h_b64}.{p_b64}.{sig_b64}"


# ---------------------------------------------------------------------------
# 1 & 2. Auth Verification Tests
# ---------------------------------------------------------------------------


def test_auth_verifies_valid_cf_access_jwt_and_rejects_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    flightdeck_app.reset_cf_jwks_cache()
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "spatialops.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "test-aud-tag-123")
    monkeypatch.setattr(flightdeck_app, "_fetch_cf_jwks", lambda url, force_refresh=False: [_make_test_jwk("kid-1")])

    now = int(time.time())
    valid_jwt = _sign_rs256_jwt(
        {"alg": "RS256", "kid": "kid-1", "typ": "JWT"},
        {
            "aud": ["test-aud-tag-123"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "sub": "operator@spatialops.llc",
            "exp": now + 300,
            "iat": now,
        },
    )
    ok, code, err = flightdeck_app.check_request_auth(
        {"Cf-Access-Jwt-Assertion": valid_jwt}, "/api/matters"
    )
    assert (ok, code, err) == (True, 200, {})

    # Expired JWT -> rejected
    expired_jwt = _sign_rs256_jwt(
        {"alg": "RS256", "kid": "kid-1"},
        {
            "aud": ["test-aud-tag-123"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "exp": now - 120,
        },
    )
    ok_exp, code_exp, err_exp = flightdeck_app.check_request_auth(
        {"Cf-Access-Jwt-Assertion": expired_jwt}, "/api/matters"
    )
    assert (ok_exp, code_exp, err_exp["error"]) == (False, 403, "CF_ACCESS_INVALID_JWT")

    # Wrong audience -> rejected
    wrong_aud_jwt = _sign_rs256_jwt(
        {"alg": "RS256", "kid": "kid-1"},
        {
            "aud": ["other-aud"],
            "iss": "https://spatialops.cloudflareaccess.com",
            "exp": now + 300,
        },
    )
    ok_aud, code_aud, err_aud = flightdeck_app.check_request_auth(
        {"Cf-Access-Jwt-Assertion": wrong_aud_jwt}, "/api/matters"
    )
    assert (ok_aud, code_aud, err_aud["error"]) == (False, 403, "CF_ACCESS_INVALID_JWT")

    # Tampered payload -> signature mismatch
    h, p, s = valid_jwt.split(".")
    tampered_p = _b64url_encode(
        json.dumps(
            {
                "aud": ["test-aud-tag-123"],
                "iss": "https://spatialops.cloudflareaccess.com",
                "sub": "attacker@evil.example",
                "exp": now + 300,
            }
        ).encode("utf-8")
    )
    ok_tamper, code_tamper, err_tamper = flightdeck_app.check_request_auth(
        {"Cf-Access-Jwt-Assertion": f"{h}.{tampered_p}.{s}"}, "/api/matters"
    )
    assert (ok_tamper, code_tamper, err_tamper["error"]) == (False, 403, "CF_ACCESS_INVALID_JWT")

    # Spoofed email header alone -> rejected
    ok_email, code_email, err_email = flightdeck_app.check_request_auth(
        {"Cf-Access-Authenticated-User-Email": "admin@spatialops.llc"}, "/api/matters"
    )
    assert (ok_email, code_email, err_email["error"]) == (False, 403, "CF_ACCESS_REQUIRED")


def test_auth_accepts_flightdeck_api_token_and_rejects_wrong_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "super-secret-token-726")
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")

    assert flightdeck_app.check_request_auth({"X-FlightDeck-Token": "super-secret-token-726"}, "/api/state")[0] is True
    assert flightdeck_app.check_request_auth({"Authorization": "Bearer super-secret-token-726"}, "/api/state")[0] is True

    ok_bad, code_bad, err_bad = flightdeck_app.check_request_auth({"X-FlightDeck-Token": "wrong"}, "/api/state")
    assert (ok_bad, code_bad, err_bad["error"]) == (False, 401, "UNAUTHORIZED")

    ok_none, code_none, err_none = flightdeck_app.check_request_auth({}, "/api/state")
    assert (ok_none, code_none, err_none["error"]) == (False, 401, "UNAUTHORIZED")


# ---------------------------------------------------------------------------
# Fake HTTP Handler for Stage 02 & Stage 04 Route Tests
# ---------------------------------------------------------------------------


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.status_code: int = 0
        self.headers_out: Dict[str, str] = {}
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

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> Tuple[str, str]:
        return "", "fallback"


# ---------------------------------------------------------------------------
# 6. Stage 02 Extension Allowlist & SVG CSP Sandbox Headers
# ---------------------------------------------------------------------------


def test_stage02_save_enforces_extension_allowlist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    state = db.get_state()
    mid = state["matter_id"]

    # Disallowed extensions must return 400
    for bad_name in ("evil.html", "payload.js", "shell.sh", "script.py", "noext", "bad.exe"):
        h = _DummyHandler("/api/stage02/save")
        routes_stage02.handle_post_stage02(
            h, "/api/stage02/save", {"matter_id": mid, "name": bad_name, "content": "x"}
        )
        assert h.status_code == 400, f"Expected 400 for {bad_name}"
        assert h.json_body["error"] == "disallowed_file_extension"

    # Allowed extensions succeed
    for good_name in ("notes.md", "layout.svg", "part.scad"):
        h = _DummyHandler("/api/stage02/save")
        routes_stage02.handle_post_stage02(
            h, "/api/stage02/save", {"matter_id": mid, "name": good_name, "content": "<svg/>"}
        )
        assert h.status_code == 200, f"Expected 200 for {good_name}"
        assert h.json_body["saved"] == good_name


def test_stage02_file_serves_svg_with_csp_sandbox_and_nosniff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    state = db.get_state()
    mid = state["matter_id"]

    h_save = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_save,
        "/api/stage02/save",
        {"matter_id": mid, "name": "preview.svg", "content": '<svg xmlns="http://www.w3.org/2000/svg"/>'},
    )
    assert h_save.status_code == 200

    h_get = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name=preview.svg")
    routes_get.handle_get(h_get, send_body=True)
    assert h_get.status_code == 200
    assert h_get.headers_out.get("Content-Type") == "image/svg+xml"
    assert h_get.headers_out.get("Content-Security-Policy") == "sandbox; default-src 'none'"
    assert h_get.headers_out.get("X-Content-Type-Options") == "nosniff"
    assert b"<svg" in h_get.wfile.getvalue()


# ---------------------------------------------------------------------------
# 7. Strict Isolation for isolated=True Matters
# ---------------------------------------------------------------------------


def test_push_two_tier_short_circuits_when_isolated_true(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    gemini_calls: List[str] = []
    ollama_calls: List[str] = []
    qdrant_puts: List[str] = []

    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL))
    monkeypatch.setattr(integ, "embed_768", lambda text: ollama_calls.append(text) or ([0.1] * 768, "ollama"))
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"})

    # Case A: isolated=True in state
    res1 = integ.push_two_tier(
        {"matter_slug": "iso_01", "entity": "spatialops", "qdrant_firewall": "ALLOWED"},
        [{"id": "d1", "text": "Confidential client NDA spec"}],
        {"isolated": True},
    )
    assert res1["status"] == "BLOCKED"
    assert res1["mode"] == "blocked_client_isolated"
    assert gemini_calls == []
    assert ollama_calls == []
    assert qdrant_puts == []

    # Case B: isolated=True in manifest
    res2 = integ.push_two_tier(
        {"matter_slug": "iso_02", "entity": "slcreations", "isolated": True},
        [{"id": "d2", "text": "Confidential client NDA spec"}],
        {},
    )
    assert res2["status"] == "BLOCKED"
    assert gemini_calls == []
    assert qdrant_puts == []


def test_stage04_commit_isolated_matter_makes_zero_gemini_or_qdrant_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    state = db.update_state(
        {
            "entity": "SpatialOps",
            "isolated": True,
            "intake_summary": "Top secret client prototype under strict NDA",
        }
    )
    mid = state["matter_id"]

    gemini_calls: List[str] = []
    qdrant_puts: List[str] = []
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL))
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"})

    h = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})
    assert h.status_code == 200
    assert h.json_body["qdrant"]["status"] == "BLOCKED"
    assert h.json_body["qdrant_two_tier"]["status"] == "BLOCKED"
    assert gemini_calls == []
    assert qdrant_puts == []


# ---------------------------------------------------------------------------
# 8. Brand & Collection Isolation (FieldIT / it_whitelabel & Stage 02 SVGs)
# ---------------------------------------------------------------------------


def test_fieldit_and_it_whitelabel_isolated_from_spatialops_qdrant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")

    puts: List[str] = []
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )

    for entity_in in ("fieldit", "FieldIT", "FieldIT-WhiteLabel", "it_whitelabel"):
        puts.clear()
        res = integ.push_two_tier(
            {"matter_slug": "rack_dispatch", "entity": entity_in, "qdrant_firewall": "ALLOWED"},
            [{"id": "d1", "text": "Cat6A patch panel rack layout"}],
            {"isolated": False},
        )
        assert res["kb_collection"] == "flightdeck_it_whitelabel_768d"
        assert "flightdeck_it_whitelabel_768d" in puts
        assert "flightdeck_spatialops_768d" not in puts
        assert "drive_knowledge_768d" not in puts
        assert res["shared_collection"] is None


def test_stage02_svg_uses_per_avenue_branding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

    # FieldIT -> it_whitelabel branding (no SpatialOps colors or marks)
    st_fit = db.update_state(
        {"entity": "FieldIT", "nickname": "Rack Switch", "intake_summary": "Rack mount plate"}
    )
    h = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h, "/api/stage02/generate", {"matter_id": st_fit["matter_id"], "kind": "cad"})
    assert h.status_code == 200
    svg_files = [f for f in h.json_body["generated"] if f.endswith(".svg")]
    assert len(svg_files) == 1
    svg_text = (tmp_path / st_fit["matter_id"] / svg_files[0]).read_text(encoding="utf-8")
    fit_brand = branding.load_brand("FieldIT")
    assert fit_brand["entity"] == "it_whitelabel"
    assert fit_brand["background"] in svg_text
    assert fit_brand["rule"] in svg_text
    assert fit_brand["display_name"].upper() in svg_text
    assert "SPATIALOPS" not in svg_text.upper()
    assert "#00F2FF" not in svg_text

    # SLCreations -> gold/obsidian branding
    st_slc = db.update_state(
        {"entity": "SLCreations", "nickname": "Walnut Jewelry Tree", "intake_summary": "Laser-cut walnut jewelry tree"}
    )
    h2 = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h2, "/api/stage02/generate", {"matter_id": st_slc["matter_id"], "kind": "cad"})
    assert h2.status_code == 200
    svg_files2 = [f for f in h2.json_body["generated"] if f.endswith(".svg")]
    svg_text2 = (tmp_path / st_slc["matter_id"] / svg_files2[0]).read_text(encoding="utf-8")
    slc_brand = branding.load_brand("SLCreations")
    assert slc_brand["background"] in svg_text2
    assert slc_brand["rule"] in svg_text2
    assert slc_brand["display_name"].upper() in svg_text2


# ---------------------------------------------------------------------------
# Static Hardening Checks (docker-compose.yml, nginx.conf, Dockerfile)
# ---------------------------------------------------------------------------


def test_infra_configs_hardened() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '127.0.0.1:${FLIGHTDECK_PORT:-8726}:8080' in compose
    assert "FLIGHTDECK_API_TOKEN=${FLIGHTDECK_API_TOKEN:-}" in compose

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "-kfsSL" not in dockerfile
    assert "--insecure" not in dockerfile
    assert "TYPST_VERSION=" in dockerfile
    assert "TYPST_SHA256=" in dockerfile
    assert "sha256sum -c" in dockerfile

    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    location_blocks = re.findall(r"location\s+[^{]+\{([^}]*)\}", nginx, flags=re.DOTALL)
    assert len(location_blocks) >= 7
    for block in location_blocks:
        assert "X-Content-Type-Options" in block
        assert "Referrer-Policy" in block
        assert "X-Frame-Options" in block
        assert "Content-Security-Policy" in block


def test_dockerfile_typst_download_enforces_tls_and_sha256(tmp_path: Path) -> None:
    import http.server
    import shlex
    import shutil
    import ssl
    import subprocess
    import threading

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    # Verify pinned version and 64-hex SHA-256 digest
    assert re.search(r"^ARG TYPST_VERSION=[0-9]+\.[0-9]+\.[0-9]+\b", dockerfile, re.MULTILINE)
    assert re.search(r"^ARG TYPST_SHA256=[0-9a-f]{64}\b", dockerfile, re.MULTILINE)
    assert "typst/typst/releases/latest" not in dockerfile

    # Extract the Typst curl command and verify its flags and ordering before tar -xf
    typst_curl_match = re.search(
        r"curl\s+([^\n]+typst-x86_64-unknown-linux-musl\.tar\.xz[^\n]*)",
        dockerfile,
    )
    assert typst_curl_match is not None, "Typst curl download command not found in Dockerfile"
    raw_cmd = typst_curl_match.group(0).rstrip("\\").strip()
    tokens = shlex.split(raw_cmd)
    assert tokens[0] == "curl"

    url_idx = next(i for i, tok in enumerate(tokens) if "typst-x86_64-unknown-linux-musl.tar.xz" in tok)
    curl_flags = tokens[1:url_idx]

    # Ensure no insecure TLS flags and strict HTTPS / TLS 1.2+ enforcement
    for flag in curl_flags:
        assert flag not in ("-k", "--insecure")
        if flag.startswith("-") and not flag.startswith("--"):
            assert "k" not in flag, f"Insecure -k flag found in {flag}"
    assert "--proto" in curl_flags
    assert curl_flags[curl_flags.index("--proto") + 1] == "=https"
    assert "--tlsv1.2" in curl_flags

    # Verify sha256sum -c runs after downloading /tmp/typst.tar.xz and before tar -xf
    dl_pos = dockerfile.index("-o /tmp/typst.tar.xz")
    sha_pos = dockerfile.index('echo "${TYPST_SHA256}  /tmp/typst.tar.xz" | sha256sum -c -')
    tar_pos = dockerfile.index("tar -xf /tmp/typst.tar.xz")
    assert dl_pos < sha_pos < tar_pos

    # Live regression check against a local untrusted self-signed HTTPS server
    curl_bin = shutil.which("curl")
    openssl_bin = shutil.which("openssl")
    assert curl_bin is not None, "curl must be installed to run TLS verification test"
    assert openssl_bin is not None, "openssl must be installed to run TLS verification test"

    cert_file = tmp_path / "selfsigned.crt"
    key_file = tmp_path / "selfsigned.key"
    subprocess.run(
        [
            openssl_bin,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_file),
            "-out",
            str(cert_file),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )

    class _MarkerHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"INERT_TLS_BYPASS_MARKER"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _MarkerHandler)
    port = server.server_address[1]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)

    # Strip retry flags when running curl locally against expected error endpoints
    # so --retry-all-errors does not sleep/timeout on intentional exit codes 60 / 1.
    local_curl_flags: List[str] = []
    idx = 0
    while idx < len(curl_flags):
        flag = curl_flags[idx]
        if flag in ("--retry", "--retry-delay"):
            idx += 2
            continue
        if flag == "--retry-all-errors" or flag.startswith(("--retry=", "--retry-delay=")):
            idx += 1
            continue
        local_curl_flags.append(flag)
        idx += 1

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out_https = tmp_path / "typst_https.tar.xz"
        res_https = subprocess.run(
            [
                curl_bin,
                *local_curl_flags,
                f"https://127.0.0.1:{port}/typst-x86_64-unknown-linux-musl.tar.xz",
                "-o",
                str(out_https),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        # curl exit code 60: peer certificate cannot be authenticated with given CA certificates
        assert res_https.returncode == 60, (
            f"Expected curl exit 60 for untrusted self-signed cert, got {res_https.returncode}: {res_https.stderr}"
        )
        assert not out_https.exists() or b"INERT_TLS_BYPASS_MARKER" not in out_https.read_bytes()

        # Verify --proto =https rejects plaintext HTTP downgrade attempts (exit code 1)
        out_http = tmp_path / "typst_http.tar.xz"
        res_http = subprocess.run(
            [
                curl_bin,
                *local_curl_flags,
                f"http://127.0.0.1:{port}/typst-x86_64-unknown-linux-musl.tar.xz",
                "-o",
                str(out_http),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res_http.returncode == 1, (
            f"Expected curl exit 1 for blocked HTTP protocol, got {res_http.returncode}: {res_http.stderr}"
        )
        assert not out_http.exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

