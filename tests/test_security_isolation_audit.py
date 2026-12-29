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
from typing import Any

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


def _make_test_jwk(kid: str = "test-kid-1") -> dict[str, Any]:
    return {
        "kty": "RSA",
        "kid": kid,
        "alg": "RS256",
        "use": "sig",
        "n": _int_to_b64url(_RSA_N),
        "e": _int_to_b64url(_RSA_E),
    }


def _sign_rs256_jwt(header: dict[str, Any], payload: dict[str, Any]) -> str:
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
    monkeypatch.setenv("CF_ACCESS_ADMIN_EMAILS", "operator@spatialops.llc")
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
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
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

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


# ---------------------------------------------------------------------------
# 6. Stage 02 Extension Allowlist & SVG CSP Sandbox Headers
# ---------------------------------------------------------------------------


def test_stage02_save_enforces_extension_allowlist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    state = db.seed_demo_matter("internal")
    mid = state["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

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
    state = db.seed_demo_matter("internal")
    mid = state["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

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

    gemini_calls: list[str] = []
    ollama_calls: list[str] = []
    qdrant_puts: list[str] = []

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
    db.seed_demo_matter()
    state = db.update_state(
        "internal",
        {
            "entity": "SpatialOps",
            "isolated": True,
            "intake_summary": "Top secret client prototype under strict NDA",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    gemini_calls: list[str] = []
    qdrant_puts: list[str] = []
    monkeypatch.setattr(integ, "embed_gemini_768", lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL))
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: qdrant_puts.append(c) or {"status": "ok"})

    h = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})
    assert h.status_code == 200
    assert h.json_body["qdrant"]["status"] == "BLOCKED"
    assert h.json_body["qdrant_two_tier"]["status"] == "BLOCKED"
    assert gemini_calls == []
    assert qdrant_puts == []


def test_stage03m2_invoice_blocks_external_sync_when_isolated_or_missing_and_syncs_when_internal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess
    import urllib.request

    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

    def _fake_typst_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%stub\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_typst_run)

    gmail_calls: list[dict[str, Any]] = []
    urlopen_calls: list[Any] = []
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "create_gmail_draft",
        lambda payload, pdf_path: gmail_calls.append({"payload": payload, "pdf_path": pdf_path})
        or {"mode": "gmail_api", "draft_id": "draft-123", "auto_send": False},
    )
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: urlopen_calls.append((args, kwargs)),
    )

    # Case A: isolated=True -> local draft staged, zero outbound Gmail/webhook calls
    st_iso = db.create_matter("internal", "MAT-20261225-301", entity="SpatialOps", isolated=True, intake_summary="NDA invoice")
    db.update_state("internal", {"matter_id": st_iso["matter_id"], "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
    h_iso = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h_iso, "/api/stage03m2/invoice", {"matter_id": st_iso["matter_id"]})
    assert h_iso.status_code == 200
    assert h_iso.json_body["status"] == "DRAFT_STAGED"
    assert h_iso.json_body["draft"]["isolated"] is True
    assert h_iso.json_body["draft"]["classification"] == "CLIENT-ISOLATED"
    assert h_iso.json_body["gmail"]["mode"] == "blocked_client_isolated"
    assert h_iso.json_body["gmail"]["status"] == "BLOCKED"
    assert gmail_calls == []
    assert urlopen_calls == []
    staged_draft = json.loads(
        (tmp_path / "tenants" / "internal" / f"INV-{st_iso['matter_id']}_v1.1_gmail_draft.json").read_text(encoding="utf-8")
    )
    assert staged_draft["isolated"] is True
    assert staged_draft["classification"] == "CLIENT-ISOLATED"

    # Case B: missing 'isolated' key in state -> fails closed (treated as isolated=True)
    orig_get_state = db.get_state

    def _state_without_isolated(tenant_id: str, req_mid: Any = None) -> dict[str, Any]:
        st = dict(orig_get_state(tenant_id, req_mid))
        st.pop("isolated", None)
        return st

    monkeypatch.setattr(db, "get_state", _state_without_isolated)
    h_missing = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h_missing, "/api/stage03m2/invoice", {"matter_id": st_iso["matter_id"]})
    assert h_missing.status_code == 200
    assert h_missing.json_body["draft"]["isolated"] is True
    assert h_missing.json_body["draft"]["classification"] == "CLIENT-ISOLATED"
    assert h_missing.json_body["gmail"]["mode"] == "blocked_client_isolated"
    assert h_missing.json_body["gmail"]["status"] == "BLOCKED"
    assert gmail_calls == []
    monkeypatch.setattr(db, "get_state", orig_get_state)

    # Case C: isolated=False -> invokes create_gmail_draft normally
    st_open = db.create_matter("internal", "MAT-20261225-302", entity="SpatialOps", isolated=False, intake_summary="Internal invoice")
    db.update_state("internal", {"matter_id": st_open["matter_id"], "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
    h_open = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h_open, "/api/stage03m2/invoice", {"matter_id": st_open["matter_id"]})
    assert h_open.status_code == 200
    assert h_open.json_body["draft"]["isolated"] is False
    assert h_open.json_body["draft"]["classification"] == "INTERNAL"
    assert h_open.json_body["gmail"]["mode"] == "gmail_api"
    assert h_open.json_body["gmail"]["draft_id"] == "draft-123"
    assert len(gmail_calls) == 1
    assert gmail_calls[0]["payload"]["isolated"] is False
    assert gmail_calls[0]["payload"]["classification"] == "INTERNAL"


def test_stage04_commit_blocks_drive_sync_when_isolated_and_syncs_when_internal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import urllib.request

    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

    drive_calls: list[dict[str, Any]] = []
    urlopen_calls: list[Any] = []
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "sync_drive_catalog",
        lambda manifest, manifest_path: drive_calls.append({"manifest": manifest, "manifest_path": manifest_path})
        or {"mode": "gdrive_api", "file_id": "drive-file-1"},
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "push_qdrant_768d",
        lambda manifest, state=None: {"status": "BLOCKED"} if manifest.get("qdrant_firewall") == "BLOCKED" else {"status": "INDEXED"},
    )
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "push_two_tier",
        lambda manifest, docs, state: {"mode": "local_staged", "status": "OK"},
    )
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: urlopen_calls.append((args, kwargs)),
    )

    # Isolated matter: zero sync_drive_catalog calls, local manifest still staged
    st_iso = db.create_matter("internal", "MAT-20261225-401", entity="SpatialOps", isolated=True, intake_summary="Secret client NDA")
    db.update_state("internal", {"matter_id": st_iso["matter_id"], "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
    h_iso = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_iso, "/api/stage04/commit", {"matter_id": st_iso["matter_id"]})
    assert h_iso.status_code == 200
    assert h_iso.json_body["drive"]["mode"] == "blocked_client_isolated"
    assert h_iso.json_body["drive"]["status"] == "BLOCKED"
    assert drive_calls == []
    assert urlopen_calls == []
    assert (tmp_path / "tenants" / "internal" / f"{st_iso['matter_id']}_catalog_manifest.json").is_file()

    # Non-isolated matter: sync_drive_catalog called normally
    st_open = db.create_matter("internal", "MAT-20261225-402", entity="SpatialOps", isolated=False, intake_summary="Internal R&D")
    db.update_state("internal", {"matter_id": st_open["matter_id"], "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}}, allow_quote_approval=True)
    h_open = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_open, "/api/stage04/commit", {"matter_id": st_open["matter_id"]})
    assert h_open.status_code == 200
    assert h_open.json_body["drive"]["mode"] == "gdrive_api"
    assert h_open.json_body["drive"]["file_id"] == "drive-file-1"
    assert len(drive_calls) == 1
    assert drive_calls[0]["manifest"]["classification"] == "INTERNAL"


def test_create_gmail_draft_and_sync_drive_catalog_enforce_isolation_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import urllib.request

    monkeypatch.setenv("GMAIL_ACCESS_TOKEN", "live-gmail-token")
    monkeypatch.setenv("GDRIVE_ACCESS_TOKEN", "live-gdrive-token")
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.spatialops.llc/webhook/push")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "live-webhook-token")

    urlopen_calls: list[Any] = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: urlopen_calls.append((args, kwargs)),
    )

    pdf_path = tmp_path / "INV-MAT-20261225-500_v1.1.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    manifest_path = tmp_path / "MAT-20261225-500_catalog_manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")

    # create_gmail_draft isolation triggers
    for kwargs in (
        {"draft_payload": {"subject": "s", "body": "b"}, "isolated": True},
        {"draft_payload": {"subject": "s", "body": "b", "isolated": True}, "isolated": False},
        {"draft_payload": {"subject": "s", "body": "b", "classification": "CLIENT-ISOLATED"}, "isolated": False},
    ):
        res = integ.create_gmail_draft(kwargs["draft_payload"], str(pdf_path), isolated=kwargs["isolated"])
        assert res["mode"] == "blocked_client_isolated"
        assert res["status"] == "BLOCKED"

    # sync_drive_catalog isolation triggers
    for kwargs in (
        {"manifest": {"matter_id": "MAT-1"}, "isolated": True},
        {"manifest": {"matter_id": "MAT-1", "isolated": True}, "isolated": False},
        {"manifest": {"matter_id": "MAT-1", "classification": "CLIENT-ISOLATED"}, "isolated": False},
        {"manifest": {"matter_id": "MAT-1", "qdrant_firewall": "BLOCKED"}, "isolated": False},
        {"manifest": {"matter_id": "MAT-1", "qdrant_firewall": "ISOLATED"}, "isolated": False},
    ):
        res = integ.sync_drive_catalog(kwargs["manifest"], str(manifest_path), isolated=kwargs["isolated"])
        assert res["mode"] == "blocked_client_isolated"
        assert res["status"] == "BLOCKED"

    assert urlopen_calls == []


def test_post_n8n_webhook_enforces_allowlist_bearer_auth_and_error_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket
    import urllib.request

    # Deterministic public IP resolution for test hostnames
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
        ],
    )

    sent_requests: list[urllib.request.Request] = []

    class _FakeResp:
        status = 200

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def read(self) -> bytes:
            return b'{"ok":true}'

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 6) -> _FakeResp:
        sent_requests.append(req)
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    # 1. Host allowlist & SSRF rejection (even with valid token)
    monkeypatch.delenv("N8N_WEBHOOK_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "wh-secret-token-999")
    for bad_url in (
        "https://evil.example.com/webhook/push",
        "http://n8n.spatialops.llc/webhook/push",
        "https://127.0.0.1/webhook/push",
        "https://169.254.169.254/latest/meta-data/",
    ):
        monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", bad_url)
        res = integ._post_n8n_webhook({"action": "drive_catalog"})
        assert res["mode"] == "local_staged"
        assert res["status"] == "BLOCKED"
        assert res.get("n8n_error")
    assert sent_requests == []

    # 2. Missing bearer tokens -> fails closed
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.spatialops.llc/webhook/push")
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("N8N_WEBHOOK_TOKEN", raising=False)
    monkeypatch.delenv("N8N_OIDC_TOKEN_URL", raising=False)
    monkeypatch.delenv("N8N_OIDC_CLIENT_ID", raising=False)
    monkeypatch.delenv("N8N_OIDC_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("OIDC_TOKEN_URL", raising=False)
    monkeypatch.delenv("OIDC_CLIENT_ID", raising=False)
    monkeypatch.delenv("OIDC_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    res_no_tok = integ._post_n8n_webhook({"action": "drive_catalog"})
    assert res_no_tok["mode"] == "local_staged"
    assert res_no_tok["status"] == "BLOCKED"
    assert "N8N_WEBHOOK_TOKEN" in res_no_tok["n8n_error"]
    assert "N8N_INTERNAL_SERVICE_TOKEN" in res_no_tok["n8n_error"]
    assert "FLIGHTDECK_API_TOKEN" not in res_no_tok["n8n_error"]
    assert sent_requests == []

    # 3. Default allowlist + N8N_WEBHOOK_TOKEN -> sends Bearer header
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "primary-webhook-secret-726")
    res_ok = integ._post_n8n_webhook({"action": "gmail_draft"})
    assert res_ok["mode"] == "n8n_webhook"
    assert res_ok["status"] == 200
    assert len(sent_requests) == 1
    assert sent_requests[0].full_url == "https://n8n.spatialops.llc/webhook/push"
    assert sent_requests[0].get_header("Authorization") == "Bearer primary-webhook-secret-726"

    # 4. Custom N8N_WEBHOOK_ALLOWED_HOSTS + only FLIGHTDECK_API_TOKEN -> fails closed (no fallback)
    sent_requests.clear()
    monkeypatch.setenv("N8N_WEBHOOK_ALLOWED_HOSTS", "hooks.partner.example, n8n.internal.example")
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://hooks.partner.example/webhook/flightdeck")
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("N8N_WEBHOOK_TOKEN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "fallback-flightdeck-token-888")
    res_fallback = integ._post_n8n_webhook({"action": "drive_catalog"})
    assert res_fallback["mode"] == "local_staged"
    assert res_fallback["status"] == "BLOCKED"
    assert "FLIGHTDECK_API_TOKEN" not in res_fallback["n8n_error"]
    assert sent_requests == []

    # 4b. Custom N8N_WEBHOOK_ALLOWED_HOSTS + dedicated N8N_INTERNAL_SERVICE_TOKEN -> sends dedicated token
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "dedicated-n8n-service-token-444")
    res_svc = integ._post_n8n_webhook({"action": "drive_catalog"})
    assert res_svc["mode"] == "n8n_webhook"
    assert res_svc["status"] == 200
    assert len(sent_requests) == 1
    assert sent_requests[0].get_header("Authorization") == "Bearer dedicated-n8n-service-token-444"

    # 4c. Equal-token guard: outbound token matching FLIGHTDECK_API_TOKEN is rejected
    sent_requests.clear()
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "shared-inbound-admin-secret-999")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "shared-inbound-admin-secret-999")
    res_equal_wh = integ._post_n8n_webhook({"action": "drive_catalog"})
    assert res_equal_wh["mode"] == "local_staged"
    assert res_equal_wh["status"] == "BLOCKED"
    assert "must not match" in res_equal_wh["n8n_error"].lower()
    assert sent_requests == []

    monkeypatch.delenv("N8N_WEBHOOK_TOKEN", raising=False)
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "shared-inbound-admin-secret-999")
    res_equal_svc = integ._post_n8n_webhook({"action": "drive_catalog"})
    assert res_equal_svc["mode"] == "local_staged"
    assert res_equal_svc["status"] == "BLOCKED"
    assert "must not match" in res_equal_svc["n8n_error"].lower()
    assert sent_requests == []
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)

    # 5. Error redaction strips leaked bearer token
    secret_tok = "ultra-secret-n8n-token-xyz"
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", secret_tok)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=6: (_ for _ in ()).throw(
            RuntimeError(f"upstream failed with Authorization: Bearer {secret_tok}")
        ),
    )
    res_err = integ._post_n8n_webhook({"action": "drive_catalog"})
    assert res_err["mode"] == "local_staged"
    assert secret_tok not in res_err["n8n_error"]
    assert "[REDACTED]" in res_err["n8n_error"]


def test_n8n_dispatch_api_blocks_inbound_token_exposure_for_tenant_operator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end regression test: scoped tenant_operator calling POST /api/n8n/dispatch
    must never cause FLIGHTDECK_API_TOKEN to be transmitted outbound.
    """
    import http.client
    import socket
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path))
    db.init_db()
    db.seed_demo_matter()

    inbound_admin_token = "sentinel-inbound-admin-token-verify-01"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", inbound_admin_token)
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.spatialops.llc/webhook/push")
    monkeypatch.delenv("N8N_WEBHOOK_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("N8N_INTERNAL_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("N8N_WEBHOOK_TOKEN", raising=False)
    monkeypatch.delenv("N8N_OIDC_TOKEN_URL", raising=False)
    monkeypatch.delenv("N8N_OIDC_CLIENT_ID", raising=False)
    monkeypatch.delenv("N8N_OIDC_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("OIDC_TOKEN_URL", raising=False)
    monkeypatch.delenv("OIDC_CLIENT_ID", raising=False)
    monkeypatch.delenv("OIDC_CLIENT_SECRET", raising=False)

    orig_getaddrinfo = socket.getaddrinfo

    def _patched_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in ("127.0.0.1", "localhost"):
            return orig_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _patched_getaddrinfo)

    sent_requests: list[urllib.request.Request] = []

    class _FakeResp:
        status = 200

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def read(self) -> bytes:
            return b'{"ok":true}'

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 6) -> _FakeResp:
        sent_requests.append(req)
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    tenant_key = db.create_tenant_api_key(
        tenant_id="tenant-verify-01",
        role="tenant_operator",
        allowed_avenues=["SpatialOps"],
        label="verify-outbound-boundary",
    )["api_key"]

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _local_req(method: str, path: str, body: dict[str, Any] | None = None, token: str = "") -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hdrs: dict[str, str] = {"Authorization": f"Bearer {token}"}
        raw: bytes | None = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(raw))
        try:
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            return resp.status, data
        finally:
            conn.close()

    try:
        # 1. Confirm non-admin tenant_operator key gets 403 on admin route GET /api/rsi/status
        st_admin, _ = _local_req("GET", "/api/rsi/status", token=tenant_key)
        assert st_admin == 403

        # 2. POST /api/n8n/dispatch with only FLIGHTDECK_API_TOKEN set -> BLOCKED, zero outbound requests
        st_blocked, body_blocked = _local_req(
            "POST",
            "/api/n8n/dispatch",
            body={"entity": "SpatialOps", "event": "verify_outbound_boundary"},
            token=tenant_key,
        )
        assert st_blocked == 200
        assert body_blocked["n8n"]["mode"] == "local_staged"
        assert body_blocked["n8n"]["status"] == "BLOCKED"
        assert sent_requests == []

        # 3. Setting N8N_WEBHOOK_TOKEN equal to FLIGHTDECK_API_TOKEN -> BLOCKED, zero outbound requests
        monkeypatch.setenv("N8N_WEBHOOK_TOKEN", inbound_admin_token)
        st_equal, body_equal = _local_req(
            "POST",
            "/api/n8n/dispatch",
            body={"entity": "SpatialOps", "event": "verify_outbound_boundary"},
            token=tenant_key,
        )
        assert st_equal == 200
        assert body_equal["n8n"]["mode"] == "local_staged"
        assert body_equal["n8n"]["status"] == "BLOCKED"
        assert sent_requests == []

        # 4. Setting a distinct N8N_WEBHOOK_TOKEN -> succeeds and transmits only that dedicated token
        monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "dedicated-outbound-n8n-token-02")
        st_ok, body_ok = _local_req(
            "POST",
            "/api/n8n/dispatch",
            body={"entity": "SpatialOps", "event": "verify_outbound_boundary"},
            token=tenant_key,
        )
        assert st_ok == 200
        assert body_ok["n8n"]["mode"] == "n8n_webhook"
        assert body_ok["n8n"]["status"] == 200
        assert len(sent_requests) == 1
        assert sent_requests[0].get_header("Authorization") == "Bearer dedicated-outbound-n8n-token-02"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 8. Brand & Collection Isolation (FieldIT / it_whitelabel & Stage 02 SVGs)
# ---------------------------------------------------------------------------


def test_fieldit_and_it_whitelabel_isolated_from_spatialops_qdrant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")

    puts: list[str] = []
    gemini_calls: list[str] = []
    monkeypatch.setattr(integ, "_qdrant_put", lambda u, k, c, p: puts.append(c) or {"status": "ok"})
    monkeypatch.setattr(integ, "embed_768", lambda text: ([0.0] * 768, "ollama"))
    monkeypatch.setattr(
        integ,
        "embed_gemini_768",
        lambda text: gemini_calls.append(text) or ([0.1] * 768, integ.SHARED_REQUIRED_EMBED_MODEL),
    )

    for entity_in in ("fieldit", "FieldIT", "FieldIT-WhiteLabel", "it_whitelabel"):
        puts.clear()
        gemini_calls.clear()
        res = integ.push_two_tier(
            {"matter_slug": "rack_dispatch", "entity": entity_in, "qdrant_firewall": "ALLOWED"},
            [{"id": "d1", "text": "Cat6A patch panel rack layout"}],
            {"isolated": False},
        )
        assert res["status"] == "BLOCKED"
        assert res["mode"] == "blocked_client_isolated"
        assert res["vault_collection"] is None
        assert res["kb_collection"] is None
        assert res["shared_collection"] is None
        assert puts == []
        assert gemini_calls == []


def test_stage02_svg_uses_per_avenue_branding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()

    # FieldIT -> it_whitelabel branding (no SpatialOps colors or marks)
    st_fit = db.update_state(
        "internal",
        {
            "entity": "FieldIT",
            "nickname": "Rack Switch",
            "intake_summary": "Rack mount plate",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    h = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h, "/api/stage02/generate", {"matter_id": st_fit["matter_id"], "kind": "cad"})
    assert h.status_code == 200
    svg_files = [f for f in h.json_body["generated"] if f.endswith(".svg")]
    assert len(svg_files) == 1
    svg_text = (tmp_path / "tenants" / "internal" / st_fit["matter_id"] / svg_files[0]).read_text(encoding="utf-8")
    fit_brand = branding.load_brand("FieldIT")
    assert fit_brand["entity"] == "it_whitelabel"
    assert fit_brand["background"] in svg_text
    assert fit_brand["rule"] in svg_text
    assert fit_brand["display_name"].upper() in svg_text
    assert "SPATIALOPS" not in svg_text.upper()
    assert "#00F2FF" not in svg_text

    # SLCreations -> gold/obsidian branding
    st_slc = db.update_state(
        "internal",
        {
            "entity": "SLCreations",
            "nickname": "Walnut Jewelry Tree",
            "intake_summary": "Laser-cut walnut jewelry tree",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    h2 = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h2, "/api/stage02/generate", {"matter_id": st_slc["matter_id"], "kind": "cad"})
    assert h2.status_code == 200
    svg_files2 = [f for f in h2.json_body["generated"] if f.endswith(".svg")]
    svg_text2 = (tmp_path / "tenants" / "internal" / st_slc["matter_id"] / svg_files2[0]).read_text(encoding="utf-8")
    slc_brand = branding.load_brand("SLCreations")
    assert slc_brand["background"] in svg_text2
    assert slc_brand["rule"] in svg_text2
    assert slc_brand["display_name"].upper() in svg_text2


def test_unknown_entity_fails_closed_across_integrations_and_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()

    # integrations.push_two_tier must fail closed instead of falling back to spatialops
    res_bad = integ.push_two_tier(
        {"matter_slug": "bad_ent", "entity": "Field-IT", "qdrant_firewall": "ALLOWED"},
        [{"id": "d1", "text": "Rack layout"}],
        {"isolated": False},
    )
    assert res_bad["status"] == "BLOCKED"
    assert res_bad["mode"] == "blocked_unknown_entity"
    assert res_bad["kb_collection"] is None
    assert res_bad["shared_collection"] is None

    st_bad = db.update_state(
        "internal",
        {
            "entity": "Field-IT",
            "nickname": "Unknown Alias Test",
            "intake_summary": "Rack install",
            "isolated": False,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )
    mid = st_bad["matter_id"]

    # Stage 02 generate -> 422 invalid_brand
    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "all"})
    assert h_gen.status_code == 422
    assert h_gen.json_body["error"] == "invalid_brand"

    # Stage 02 revise -> 422 invalid_brand
    h_rev = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(h_rev, "/api/stage02/revise", {"matter_id": mid, "feedback": "Wider slots"})
    assert h_rev.status_code == 422
    assert h_rev.json_body["error"] == "invalid_brand"

    # Stage 02c compile -> 422 invalid_brand
    h_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(h_02c, "/api/stage02c/compile", {"matter_id": mid})
    assert h_02c.status_code == 422
    assert h_02c.json_body["error"] == "invalid_brand"

    # Stage 03-M2 invoice -> 422 invalid_brand
    h_inv = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(h_inv, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h_inv.status_code == 422
    assert h_inv.json_body["error"] == "invalid_brand"

    # Stage 04 commit (non-isolated) -> two-tier Qdrant routing fails closed as blocked_unknown_entity
    h_04 = _DummyHandler("/api/stage04/commit")
    routes_stage02c_04.handle_post_stage02c_04(h_04, "/api/stage04/commit", {"matter_id": mid})
    assert h_04.status_code == 200
    assert h_04.json_body["qdrant_two_tier"]["status"] == "BLOCKED"
    assert h_04.json_body["qdrant_two_tier"]["mode"] == "blocked_unknown_entity"


def test_stage02_generate_and_revise_use_display_name_and_scrub_parent_brands_for_fieldit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()

    st_fit = db.update_state(
        "internal",
        {
            "entity": "FieldIT",
            "nickname": "SpatialOps Rack Switch",
            "intake_summary": "Deploy switch for SpatialOps, LLC and SLCreations, LLC with Defiant Fungi backup",
            "gates": {"03-m1": "APPROVED"},
            "discovery_json": json.dumps(
                {
                    "questions": [
                        {
                            "id": "SPEC-1",
                            "question": "Does SpatialOps approve SLCreations mounting?",
                            "answer": "Approved by Defiant Fungi and SpatialOps, LLC",
                        }
                    ]
                }
            ),
        },
        allow_quote_approval=True,
    )
    mid = st_fit["matter_id"]

    class _OllamaHandler(_DummyHandler):
        def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
            return (
                "1. Mount rack bracket from SpatialOps, LLC.\n"
                "2. Label cables per SLCreations and Defiant Fungi SOP.",
                "ollama",
            )

    h_gen = _OllamaHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(
        h_gen,
        "/api/stage02/generate",
        {"matter_id": mid, "kind": "all", "cad_archetype": "enclosure_box"},
    )
    assert h_gen.status_code == 200

    spec_file = next(f for f in h_gen.json_body["generated"] if f.endswith(".md"))
    scad_file = next(f for f in h_gen.json_body["generated"] if f.endswith(".scad"))
    spec_text = (tmp_path / "tenants" / "internal" / mid / spec_file).read_text(encoding="utf-8")
    scad_text = (tmp_path / "tenants" / "internal" / mid / scad_file).read_text(encoding="utf-8")

    assert "# IT Field Services Build Specification" in spec_text
    assert "- **Entity:** IT Field Services" in spec_text
    assert "IT Field Services — Parametric CAD" in scad_text
    for artifact in (spec_text, scad_text):
        lower = artifact.lower()
        assert "spatialops" not in lower
        assert "slcreations" not in lower
        assert "defiant fungi" not in lower

    h_rev = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev,
        "/api/stage02/revise",
        {
            "matter_id": mid,
            "feedback": "Adjust for SpatialOps, LLC and Defiant Fungi rack rails",
        },
    )
    assert h_rev.status_code == 200
    rev_scad_file = next(f for f in h_rev.json_body["generated"] if f.endswith(".scad"))
    rev_svg_file = next(f for f in h_rev.json_body["generated"] if f.endswith(".svg"))
    rev_scad_text = (tmp_path / "tenants" / "internal" / mid / rev_scad_file).read_text(encoding="utf-8")
    rev_svg_text = (tmp_path / "tenants" / "internal" / mid / rev_svg_file).read_text(encoding="utf-8")
    for artifact in (rev_scad_text, rev_svg_text):
        lower = artifact.lower()
        assert "spatialops" not in lower
        assert "slcreations" not in lower
        assert "defiant fungi" not in lower

    # Non-white-label SpatialOps matter keeps its legitimate brand intact
    st_so = db.update_state(
        "internal",
        {
            "entity": "SpatialOps",
            "nickname": "SpatialOps Sensor Mount",
            "intake_summary": "SpatialOps, LLC sensor bracket",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    h_so = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_so, "/api/stage02/generate", {"matter_id": st_so["matter_id"], "kind": "spec"})
    assert h_so.status_code == 200
    so_spec = (tmp_path / "tenants" / "internal" / st_so["matter_id"] / h_so.json_body["generated"][0]).read_text(encoding="utf-8")
    assert "SpatialOps, LLC" in so_spec


def test_fieldit_locks_whitelabel_and_scrubs_stage02c_and_stage03m2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess

    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        captured_cmds.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(integ, "create_gmail_draft", lambda payload, pdf: {"status": "staged_mock"})

    st_fit = db.update_state(
        "internal",
        {
            "entity": "FieldIT",
            "nickname": "SpatialOps Rack Audit",
            "intake_summary": "On-site rack work for SpatialOps, LLC, SLCreations, and Defiant Fungi",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
            "discovery_json": json.dumps(
                {
                    "questions": [
                        {
                            "id": "Q1",
                            "question": "SpatialOps, LLC handoff window?",
                            "answer": "Coordinate with SLCreations, LLC and Defiant Fungi",
                        }
                    ]
                }
            ),
        },
        allow_quote_approval=True,
    )
    mid = st_fit["matter_id"]
    rev = st_fit["revision"]
    mdir = tmp_path / "tenants" / "internal" / mid
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{mid}_Spec_{rev}.md").write_text(
        "# SpatialOps Spec\n\nPrepared by SpatialOps, LLC and SLCreations with Defiant Fungi.\n",
        encoding="utf-8",
    )

    # Stage 02c with conflicting brand_override="spatialops" must fail closed with 422
    h_02c_bad = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_02c_bad,
        "/api/stage02c/compile",
        {"matter_id": mid, "brand_override": "spatialops"},
    )
    assert h_02c_bad.status_code == 422
    assert h_02c_bad.json_body["error"] == "invalid_brand"

    # Stage 02c for FieldIT compiles as it_whitelabel and scrubs parent brands
    h_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_02c,
        "/api/stage02c/compile",
        {"matter_id": mid},
    )
    assert h_02c.status_code == 200
    assert h_02c.json_body["brand"] == "it_whitelabel"
    assert any("brand_entity=it_whitelabel" in arg for arg in captured_cmds[-1])
    assert not any("spatialops" in arg.lower() for arg in captured_cmds[-1])

    typ_02c = (tmp_path / "tenants" / "internal" / f"{mid}_Deliverable_{rev}.typ").read_text(encoding="utf-8")
    typ_02c_body = "\n".join(line for line in typ_02c.splitlines() if not line.startswith("#import "))
    for forbidden in ("spatialops", "slcreations", "defiant fungi"):
        assert forbidden not in typ_02c_body.lower()

    # Stage 03-M2 with conflicting brand_override="spatialops" must fail closed with 422
    h_inv_bad = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(
        h_inv_bad,
        "/api/stage03m2/invoice",
        {"matter_id": mid, "brand_override": "spatialops"},
    )
    assert h_inv_bad.status_code == 422
    assert h_inv_bad.json_body["error"] == "invalid_brand"

    # Stage 03-M2 for FieldIT compiles as it_whitelabel and scrubs parent brands
    h_inv = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(
        h_inv,
        "/api/stage03m2/invoice",
        {"matter_id": mid},
    )
    assert h_inv.status_code == 200
    assert h_inv.json_body["brand"] == "it_whitelabel"
    assert any("brand_entity=it_whitelabel" in arg for arg in captured_cmds[-1])
    assert not any("spatialops" in arg.lower() for arg in captured_cmds[-1])

    inv_typ = (tmp_path / "tenants" / "internal" / f"INV-{mid}_{rev}.typ").read_text(encoding="utf-8")
    inv_typ_body = "\n".join(line for line in inv_typ.splitlines() if not line.startswith("#import "))
    draft = h_inv.json_body["draft"]
    assert "IT Field Services" in draft["subject"]
    for text_blob in (inv_typ_body, draft["subject"], draft["body"]):
        lower = text_blob.lower()
        assert "spatialops" not in lower
        assert "slcreations" not in lower
        assert "defiant fungi" not in lower

    # Cross-entity brand_override is rejected fail-closed (403), while same-entity alias works for SpatialOps
    st_so = db.update_state(
        "internal",
        {
            "entity": "SpatialOps",
            "nickname": "SpatialOps Custom Part",
            "intake_summary": "SpatialOps, LLC custom fabrication",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    h_so_cross = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_so_cross,
        "/api/stage02c/compile",
        {"matter_id": st_so["matter_id"], "brand_override": "SLCreations"},
    )
    assert h_so_cross.status_code == 403
    assert h_so_cross.json_body["error"] == "cross_entity_brand_override_forbidden"

    h_so_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_so_02c,
        "/api/stage02c/compile",
        {"matter_id": st_so["matter_id"], "brand_override": "SpatialOps, LLC"},
    )
    assert h_so_02c.status_code == 200
    assert h_so_02c.json_body["brand"] == "spatialops"
    so_typ = (tmp_path / "tenants" / "internal" / f"{st_so['matter_id']}_Deliverable_{st_so['revision']}.typ").read_text(encoding="utf-8")
    assert "SpatialOps, LLC" in so_typ


def test_fieldit_dropdown_option_omits_parent_brand() -> None:
    actions_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-actions.js"
    ).read_text(encoding="utf-8")
    assert '<option value="FieldIT">FieldIT</option>' in actions_js
    assert "FieldIT (SpatialOps, LLC)" not in actions_js


# ---------------------------------------------------------------------------
# Static Hardening Checks (docker-compose.yml, nginx.conf, Dockerfile)
# ---------------------------------------------------------------------------


def test_infra_configs_hardened() -> None:
    dockerignore_path = REPO_ROOT / ".dockerignore"
    assert dockerignore_path.is_file(), ".dockerignore must exist at repository root"
    dockerignore_lines = {
        line.strip()
        for line in dockerignore_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required_ignore in (
        ".git",
        "tests/",
        "docs/",
        "deploy/",
        "colab/",
        "mcp/",
        ".env*",
        "data/",
        "*.ps1",
        "__pycache__/",
        "*.pyc",
        "*.log",
        ".DS_Store",
        "out/",
        "build/",
    ):
        assert required_ignore in dockerignore_lines, f".dockerignore missing {required_ignore}"
    for required_copy_path in (
        "nginx.conf",
        "stitch_spatialops_flightdeck_dashboard/",
        "backend/",
        "cad/",
        "templates/",
        "scripts/",
        "tailwind.config.js",
        "styles/",
    ):
        assert required_copy_path not in dockerignore_lines, f".dockerignore must not exclude {required_copy_path}"

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '127.0.0.1:${FLIGHTDECK_PORT:-8726}:8080' in compose
    assert "FLIGHTDECK_API_TOKEN=${FLIGHTDECK_API_TOKEN:-}" in compose
    for outbound_n8n_var in (
        "N8N_INTERNAL_SERVICE_TOKEN=${N8N_INTERNAL_SERVICE_TOKEN:-}",
        "N8N_WEBHOOK_TOKEN=${N8N_WEBHOOK_TOKEN:-}",
        "N8N_OIDC_TOKEN_URL=${N8N_OIDC_TOKEN_URL:-}",
        "N8N_OIDC_CLIENT_ID=${N8N_OIDC_CLIENT_ID:-}",
        "N8N_OIDC_CLIENT_SECRET=${N8N_OIDC_CLIENT_SECRET:-}",
        "N8N_OIDC_AUDIENCE=${N8N_OIDC_AUDIENCE:-}",
    ):
        assert outbound_n8n_var in compose, f"docker-compose.yml missing {outbound_n8n_var}"
    assert ":latest" not in compose, "docker-compose.yml must not reference floating :latest image tags"

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "-kfsSL" not in dockerfile
    assert "--insecure" not in dockerfile
    assert "TYPST_VERSION=" in dockerfile
    assert "TYPST_SHA256=" in dockerfile
    assert "sha256sum -c" in dockerfile
    assert "|| true" not in dockerfile, "Dockerfile must not mask build or font errors with '|| true'"
    assert "google/fonts/main/" not in dockerfile, "Dockerfile must pin Google Fonts to an immutable commit SHA"
    assert "GOOGLE_FONTS_COMMIT=" in dockerfile

    from_lines = [line.strip() for line in dockerfile.splitlines() if line.strip().startswith("FROM ")]
    assert len(from_lines) >= 2
    for from_line in from_lines:
        image_ref = from_line.split()[1]
        assert "@sha256:" in image_ref, f"Dockerfile base image must be pinned with @sha256 digest: {from_line}"
        assert ":latest" not in image_ref, f"Dockerfile base image must not use :latest: {from_line}"
        assert not image_ref.startswith("nginx:alpine@"), f"Dockerfile nginx image must pin an explicit release tag: {from_line}"

    healthcheck_match = re.search(r"HEALTHCHECK\b.*?(?=\n\s*\n|\nCMD\b|\Z)", dockerfile, flags=re.DOTALL)
    assert healthcheck_match is not None, "Dockerfile must define a HEALTHCHECK"
    healthcheck_block = healthcheck_match.group(0)
    assert "/api/health" in healthcheck_block
    assert "/healthz" not in healthcheck_block, "Dockerfile HEALTHCHECK must not fall back to static /healthz"

    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    html_sec_snippet = (REPO_ROOT / "nginx-security-headers-html.conf").read_text(encoding="utf-8")
    nginx_expanded = nginx.replace(
        "include /etc/nginx/snippets/security-headers.conf;", sec_snippet
    ).replace(
        "include /etc/nginx/snippets/security-headers-html.conf;", html_sec_snippet
    )
    server_blocks: list[str] = []
    scan_idx = 0
    while True:
        start = nginx_expanded.find("server {", scan_idx)
        if start == -1:
            break
        depth = 0
        for pos in range(start, len(nginx_expanded)):
            ch = nginx_expanded[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    server_blocks.append(nginx_expanded[start : pos + 1])
                    scan_idx = pos + 1
                    break
        else:
            raise AssertionError("Unclosed server {} block in nginx.conf")
    assert server_blocks, "Expected at least one server {} block in nginx.conf"

    primary_entries = re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", server_blocks[0], flags=re.DOTALL)
    assert len(primary_entries) >= 7
    html_location_keys = {"= /", "= /tma", r"~* \.(?:html)$", "/"}
    expected_tma_ancestors = (
        "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org https://t.me https://webk.telegram.org https://webz.telegram.org tg:;"
    )
    for raw_loc, block in primary_entries:
        loc = " ".join(raw_loc.split())
        assert "X-Content-Type-Options" in block
        assert "Referrer-Policy" in block
        assert "Content-Security-Policy" in block
        assert "frame-ancestors *" not in block
        if loc in html_location_keys:
            assert "X-Frame-Options" not in block, f"HTML location {loc!r} must omit X-Frame-Options for Telegram WebView"
            assert expected_tma_ancestors in block, f"HTML location {loc!r} must allow explicit Telegram frame-ancestors"
        else:
            assert 'X-Frame-Options "SAMEORIGIN"' in block, f"Non-HTML location {loc!r} must retain X-Frame-Options SAMEORIGIN"
            assert (
                "frame-ancestors 'self';" in block or "frame-ancestors 'none';" in block
            ), f"Non-HTML location {loc!r} must retain strict frame-ancestors"

    tenant_html_location_keys = {"= /", "= /index.html", "= /tma", "= /portal/code.html", "= /site", "^~ /site/", r"~* \.(?:html)$", "/"}
    for extra_server in server_blocks[1:]:
        for raw_loc, block in re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", extra_server, flags=re.DOTALL):
            loc = " ".join(raw_loc.split())
            assert "X-Content-Type-Options" in block
            assert "Referrer-Policy" in block
            assert "Content-Security-Policy" in block
            assert "frame-ancestors *" not in block
            if loc in tenant_html_location_keys:
                assert "X-Frame-Options" not in block, f"Tenant HTML location {loc!r} must omit X-Frame-Options for Telegram WebView"
                assert expected_tma_ancestors in block, f"Tenant HTML location {loc!r} must allow explicit Telegram frame-ancestors"
            else:
                assert 'X-Frame-Options "SAMEORIGIN"' in block, f"Tenant non-HTML location {loc!r} must retain X-Frame-Options SAMEORIGIN"
                assert (
                    "frame-ancestors 'self';" in block or "frame-ancestors 'none';" in block
                ), f"Tenant non-HTML location {loc!r} must retain strict frame-ancestors"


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
    local_curl_flags: list[str] = []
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


def test_n8n_dispatch_fallback_stamps_external_and_isolated_matter_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Fallback POST /api/n8n/dispatch (omitting workflow) stamps fail-closed isolation
    metadata and X-Tenant-Id / X-Tenant-Scope headers for external/FieldIT tenants and
    preserves fail-closed isolation flags when an internal tenant references an isolated matter.
    """
    import http.client
    import socket
    import socketserver
    import threading
    import urllib.request

    import app as flightdeck_app
    import db as flightdeck_db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(flightdeck_db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(flightdeck_db, "DB_PATH", str(data_dir / "flightdeck.db"))
    flightdeck_db.init_db()

    orig_getaddrinfo = socket.getaddrinfo

    def _patched_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in ("127.0.0.1", "localhost"):
            return orig_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _patched_getaddrinfo)

    admin_token = "inbound-admin-token-fallback-01"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", admin_token)
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.spatialops.llc/webhook/push")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "dedicated-n8n-webhook-token-fallback-02")
    for env_key in (
        "N8N_INTERNAL_SERVICE_TOKEN",
        "N8N_OIDC_TOKEN_URL",
        "N8N_OIDC_CLIENT_ID",
        "N8N_OIDC_CLIENT_SECRET",
        "OIDC_TOKEN_URL",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setitem(integ._N8N_OAUTH_CACHE, "access_token", "")
    monkeypatch.setitem(integ._N8N_OAUTH_CACHE, "expires_at", 0.0)

    # Create external FieldIT tenant key and internal matters (one isolated, one internal)
    fieldit_key = flightdeck_db.create_tenant_api_key(
        tenant_id="tenant-fieldit-fallback",
        role="tenant_operator",
        allowed_avenues=["FieldIT"],
        label="fieldit-fallback-op",
    )["api_key"]
    flightdeck_db.create_matter("tenant-fieldit-fallback", "MAT-20261228-601", entity="FieldIT", isolated=True)
    flightdeck_db.create_matter("internal", "MAT-20261228-602", entity="SpatialOps", isolated=True)
    flightdeck_db.create_matter("internal", "MAT-20261228-603", entity="SpatialOps", isolated=False)

    sent_requests: list[urllib.request.Request] = []

    class _FakeResp:
        status = 200

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def read(self) -> bytes:
            return b'{"ok":true}'

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=6: (sent_requests.append(req) or _FakeResp()),
    )

    class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _post_dispatch(body: dict[str, object], token: str) -> tuple[int, dict[str, object]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        raw = json.dumps(body).encode("utf-8")
        hdrs = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        }
        try:
            conn.request("POST", "/api/n8n/dispatch", body=raw, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    try:
        # 1. External/FieldIT tenant without workflow slug stamps all fail-closed guards & headers
        st_ext, resp_ext = _post_dispatch(
            {
                "matter_id": "MAT-20261228-601",
                "action": "intake",
                "classification": "INTERNAL",
                "isolation": "INTERNAL",
                "create_gmail_draft": True,
                "qdrant_768d_indexing": True,
            },
            fieldit_key,
        )
        assert st_ext == 200
        assert resp_ext["ok"] is True
        assert len(sent_requests) == 1
        ext_req = sent_requests[-1]
        assert ext_req.get_header("X-tenant-id") == "tenant-fieldit-fallback"
        assert ext_req.get_header("X-tenant-scope") == "external"
        assert ext_req.data is not None
        ext_body = json.loads(ext_req.data.decode("utf-8"))
        assert ext_body["is_external_tenant"] is True
        assert ext_body["internal_connectors_allowed"] is False
        assert ext_body["isolation"] == "CLIENT-ISOLATED"
        assert ext_body["classification"] == "CLIENT-ISOLATED"
        assert ext_body["isolated"] is True
        assert ext_body["client_isolated"] is True
        assert ext_body["is_client_isolated"] is True
        assert ext_body["qdrant_768d_indexing"] is False
        assert ext_body["allow_qdrant_768d"] is False
        assert ext_body["qdrant_allowed"] is False
        assert ext_body["create_gmail_draft"] is False

        # 2. Internal tenant referencing an isolated matter preserves fail-closed isolation flags
        st_iso, resp_iso = _post_dispatch(
            {
                "entity": "SpatialOps",
                "matter_id": "MAT-20261228-602",
                "action": "sync",
                "classification": "INTERNAL",
                "create_gmail_draft": True,
            },
            admin_token,
        )
        assert st_iso == 200
        assert resp_iso["ok"] is True
        assert len(sent_requests) == 2
        iso_req = sent_requests[-1]
        assert iso_req.get_header("X-tenant-id") == "spatialops-internal"
        assert iso_req.get_header("X-tenant-scope") == "internal"
        assert iso_req.data is not None
        iso_body = json.loads(iso_req.data.decode("utf-8"))
        assert iso_body["is_external_tenant"] is False
        assert iso_body["internal_connectors_allowed"] is True
        assert iso_body["isolation"] == "CLIENT-ISOLATED"
        assert iso_body["classification"] == "CLIENT-ISOLATED"
        assert iso_body["isolated"] is True
        assert iso_body["client_isolated"] is True
        assert iso_body["is_client_isolated"] is True
        assert iso_body["qdrant_768d_indexing"] is False
        assert iso_body["allow_qdrant_768d"] is False
        assert iso_body["qdrant_allowed"] is False
        assert iso_body["create_gmail_draft"] is False

        # 3. Internal tenant referencing a non-isolated matter stays internal and non-isolated
        st_int, resp_int = _post_dispatch(
            {
                "entity": "SpatialOps",
                "matter_id": "MAT-20261228-603",
                "action": "sync",
            },
            admin_token,
        )
        assert st_int == 200
        assert resp_int["ok"] is True
        assert len(sent_requests) == 3
        int_req = sent_requests[-1]
        assert int_req.get_header("X-tenant-id") == "spatialops-internal"
        assert int_req.get_header("X-tenant-scope") == "internal"
        assert int_req.data is not None
        int_body = json.loads(int_req.data.decode("utf-8"))
        assert int_body["is_external_tenant"] is False
        assert int_body["internal_connectors_allowed"] is True
        assert int_body.get("classification") != "CLIENT-ISOLATED"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_demo_clear_and_seed_enforce_avenue_scope_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression tests for CWE-863 on POST /api/matters/demo/clear and db.seed_demo_matter:
    - A FieldIT-WhiteLabel-only operator cannot delete an admin-seeded SpatialOps demo matter
      and does not receive cross-avenue matters in active_matter.
    - A restricted operator with empty (or unmatched) allowed_avenues receives HTTP 403 FORBIDDEN_AVENUE.
    - When both SpatialOps and FieldIT-WhiteLabel demo matters exist, clear deletes only the permitted avenue.
    - seed_demo_matter does not return an existing SpatialOps demo matter to a FieldIT-WhiteLabel operator.
    - Admin and wildcard callers continue to clear all tenant demo matters.
    """
    import http.client
    import http.server
    import socketserver
    import threading

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    db.init_db()

    admin_token = "admin-token-demo-avenue-scope-01"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", admin_token)
    monkeypatch.delenv("REQUIRE_CF_ACCESS_JWT", raising=False)

    tenant_id = "acme-whitelabel"
    db.upsert_subscription(tenant_id, "fieldit_pro", status="active", provisioned=True)
    op_key = db.create_tenant_api_key(
        tenant_id=tenant_id,
        role="tenant_operator",
        allowed_avenues=["FieldIT-WhiteLabel"],
        label="fieldit-whitelabel-only-op",
    )["api_key"]
    wildcard_key = db.create_tenant_api_key(
        tenant_id=tenant_id,
        role="tenant_operator",
        allowed_avenues=["*"],
        label="wildcard-op",
    )["api_key"]
    empty_avenue_key = db.create_tenant_api_key(
        tenant_id=tenant_id,
        role="tenant_operator",
        allowed_avenues=[],
        label="empty-avenue-op",
    )["api_key"]
    unmatched_avenue_key = db.create_tenant_api_key(
        tenant_id=tenant_id,
        role="tenant_operator",
        allowed_avenues=["NonExistentBrand"],
        label="unmatched-avenue-op",
    )["api_key"]

    class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _req(
        method: str,
        path: str,
        token: str,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hdrs: dict[str, str] = {"Authorization": f"Bearer {token}"}
        raw: bytes | None = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(raw))
        try:
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    try:
        # 1. Admin seeds a SpatialOps demo matter in acme-whitelabel
        code_admin_seed, body_admin_seed = _req(
            "POST",
            "/api/matters/demo/seed",
            admin_token,
            {"tenant_id": tenant_id, "entity": "SpatialOps"},
        )
        assert code_admin_seed == 201
        spatialops_demo_mid = body_admin_seed["matter_id"]
        assert body_admin_seed["matter"]["entity"] == "SpatialOps"

        # 2. FieldIT-WhiteLabel-only operator cannot clear the SpatialOps demo matter
        #    and does not receive the SpatialOps matter in active_matter.
        code_clear_1, body_clear_1 = _req("POST", "/api/matters/demo/clear", op_key, {})
        assert code_clear_1 == 200
        assert body_clear_1["cleared_count"] == 0
        assert spatialops_demo_mid not in (body_clear_1.get("cleared_matter_ids") or [])
        assert body_clear_1["active_matter"].get("matter_id") != spatialops_demo_mid
        assert body_clear_1["active_matter"].get("matter_id") in ("", None)
        # SpatialOps demo matter must still exist in DB
        assert db.get_state(tenant_id, spatialops_demo_mid)["matter_id"] == spatialops_demo_mid

        # 3. Restricted operator with empty or unmatched allowed_avenues gets HTTP 403 FORBIDDEN_AVENUE
        code_empty, body_empty = _req("POST", "/api/matters/demo/clear", empty_avenue_key, {})
        assert code_empty == 403
        assert body_empty["error"] == "FORBIDDEN_AVENUE"

        code_unmatched, body_unmatched = _req("POST", "/api/matters/demo/clear", unmatched_avenue_key, {})
        assert code_unmatched == 403
        assert body_unmatched["error"] == "FORBIDDEN_AVENUE"

        # Direct db.clear_demo_matters with empty allowed_avenues deletes nothing and returns empty_state
        direct_empty = db.clear_demo_matters(tenant_id, allowed_avenues=[])
        assert direct_empty["cleared_count"] == 0
        assert direct_empty["cleared_matter_ids"] == []
        assert direct_empty["active_matter"].get("matter_id") in ("", None)
        assert db.get_state(tenant_id, spatialops_demo_mid)["matter_id"] == spatialops_demo_mid

        # 4. FieldIT-WhiteLabel operator calling seed_demo_matter does NOT receive the existing
        #    SpatialOps demo matter; gets a new FieldIT-WhiteLabel demo matter idempotently.
        code_op_seed, body_op_seed = _req("POST", "/api/matters/demo/seed", op_key, {})
        assert code_op_seed == 201
        fieldit_demo_mid = body_op_seed["matter_id"]
        assert fieldit_demo_mid != spatialops_demo_mid
        assert body_op_seed["matter"]["entity"] == "FieldIT-WhiteLabel"

        # Repeat seed call for FieldIT-WhiteLabel is idempotent
        code_op_seed_2, body_op_seed_2 = _req("POST", "/api/matters/demo/seed", op_key, {})
        assert code_op_seed_2 == 201
        assert body_op_seed_2["matter_id"] == fieldit_demo_mid

        # Also create a non-demo FieldIT-WhiteLabel matter to verify fallback active_matter selection
        non_demo_mid = db.create_matter(
            tenant_id,
            "MAT-20261229-701",
            entity="FieldIT-WhiteLabel",
            isolated=True,
            intake_summary="Permitted non-demo matter",
        )["matter_id"]

        # 5. When both SpatialOps and FieldIT-WhiteLabel demo matters exist, FieldIT-WhiteLabel
        #    clear deletes ONLY the FieldIT-WhiteLabel demo matter and returns the permitted fallback.
        code_clear_2, body_clear_2 = _req("POST", "/api/matters/demo/clear", op_key, {})
        assert code_clear_2 == 200
        assert body_clear_2["cleared_count"] == 1
        assert body_clear_2["cleared_matter_ids"] == [fieldit_demo_mid]
        assert spatialops_demo_mid not in body_clear_2["cleared_matter_ids"]
        assert body_clear_2["active_matter"]["matter_id"] == non_demo_mid
        assert body_clear_2["active_matter"]["entity"] == "FieldIT-WhiteLabel"
        # SpatialOps demo matter is still untouched
        assert db.get_state(tenant_id, spatialops_demo_mid)["matter_id"] == spatialops_demo_mid

        # 6. Re-seed FieldIT-WhiteLabel demo matter and verify wildcard operator clears all demo matters
        fieldit_demo_mid_2 = db.seed_demo_matter(tenant_id, entity="FieldIT-WhiteLabel")["matter_id"]
        assert fieldit_demo_mid_2 != spatialops_demo_mid
        code_wild, body_wild = _req("POST", "/api/matters/demo/clear", wildcard_key, {})
        assert code_wild == 200
        assert set(body_wild["cleared_matter_ids"]) == {spatialops_demo_mid, fieldit_demo_mid_2}
        assert body_wild["cleared_count"] == 2

        # 7. Re-seed both avenues and verify admin clears all tenant demo matters
        admin_so_mid = db.seed_demo_matter(tenant_id, entity="SpatialOps")["matter_id"]
        admin_fi_mid = db.seed_demo_matter(tenant_id, entity="FieldIT-WhiteLabel")["matter_id"]
        assert admin_so_mid != admin_fi_mid
        code_admin_clear, body_admin_clear = _req(
            "POST",
            "/api/matters/demo/clear",
            admin_token,
            {"tenant_id": tenant_id},
        )
        assert code_admin_clear == 200
        assert set(body_admin_clear["cleared_matter_ids"]) == {admin_so_mid, admin_fi_mid}
        assert body_admin_clear["cleared_count"] == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
