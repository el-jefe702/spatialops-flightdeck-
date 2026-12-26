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
    gemini_calls: List[str] = []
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


def test_unknown_entity_fails_closed_across_integrations_and_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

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
        {
            "entity": "Field-IT",
            "nickname": "Unknown Alias Test",
            "intake_summary": "Rack install",
            "isolated": False,
        }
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

    st_fit = db.update_state(
        {
            "entity": "FieldIT",
            "nickname": "SpatialOps Rack Switch",
            "intake_summary": "Deploy switch for SpatialOps, LLC and SLCreations, LLC with Defiant Fungi backup",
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
        }
    )
    mid = st_fit["matter_id"]

    class _OllamaHandler(_DummyHandler):
        def _ollama_generate(self, *args: Any, **kwargs: Any) -> Tuple[str, str]:
            return (
                "1. Mount rack bracket from SpatialOps, LLC.\n"
                "2. Label cables per SLCreations and Defiant Fungi SOP.",
                "ollama",
            )

    h_gen = _OllamaHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "all"})
    assert h_gen.status_code == 200

    spec_file = next(f for f in h_gen.json_body["generated"] if f.endswith(".md"))
    scad_file = next(f for f in h_gen.json_body["generated"] if f.endswith(".scad"))
    spec_text = (tmp_path / mid / spec_file).read_text(encoding="utf-8")
    scad_text = (tmp_path / mid / scad_file).read_text(encoding="utf-8")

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
    rev_scad_text = (tmp_path / mid / rev_scad_file).read_text(encoding="utf-8")
    rev_svg_text = (tmp_path / mid / rev_svg_file).read_text(encoding="utf-8")
    for artifact in (rev_scad_text, rev_svg_text):
        lower = artifact.lower()
        assert "spatialops" not in lower
        assert "slcreations" not in lower
        assert "defiant fungi" not in lower

    # Non-white-label SpatialOps matter keeps its legitimate brand intact
    st_so = db.update_state(
        {
            "entity": "SpatialOps",
            "nickname": "SpatialOps Sensor Mount",
            "intake_summary": "SpatialOps, LLC sensor bracket",
        }
    )
    h_so = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_so, "/api/stage02/generate", {"matter_id": st_so["matter_id"], "kind": "spec"})
    assert h_so.status_code == 200
    so_spec = (tmp_path / st_so["matter_id"] / h_so.json_body["generated"][0]).read_text(encoding="utf-8")
    assert "SpatialOps, LLC" in so_spec


def test_fieldit_locks_whitelabel_and_scrubs_stage02c_and_stage03m2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess

    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "flightdeck.db"))
    db.init_db()

    captured_cmds: List[List[str]] = []

    def _fake_check_output(cmd: List[str], **kwargs: Any) -> str:
        return "typst 0.13.1"

    def _fake_check_call(cmd: List[str], **kwargs: Any) -> int:
        captured_cmds.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
        return 0

    monkeypatch.setattr(subprocess, "check_output", _fake_check_output)
    monkeypatch.setattr(subprocess, "check_call", _fake_check_call)
    monkeypatch.setattr(integ, "create_gmail_draft", lambda payload, pdf: {"status": "staged_mock"})

    st_fit = db.update_state(
        {
            "entity": "FieldIT",
            "nickname": "SpatialOps Rack Audit",
            "intake_summary": "On-site rack work for SpatialOps, LLC, SLCreations, and Defiant Fungi",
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
        }
    )
    mid = st_fit["matter_id"]
    rev = st_fit["revision"]
    mdir = tmp_path / mid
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

    typ_02c = (tmp_path / f"{mid}_Deliverable_{rev}.typ").read_text(encoding="utf-8")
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

    inv_typ = (tmp_path / f"INV-{mid}_{rev}.typ").read_text(encoding="utf-8")
    inv_typ_body = "\n".join(line for line in inv_typ.splitlines() if not line.startswith("#import "))
    draft = h_inv.json_body["draft"]
    assert "IT Field Services" in draft["subject"]
    for text_blob in (inv_typ_body, draft["subject"], draft["body"]):
        lower = text_blob.lower()
        assert "spatialops" not in lower
        assert "slcreations" not in lower
        assert "defiant fungi" not in lower

    # Non-white-label brand_override continues to work for SpatialOps
    st_so = db.update_state(
        {
            "entity": "SpatialOps",
            "nickname": "SpatialOps Custom Part",
            "intake_summary": "SpatialOps, LLC custom fabrication",
        }
    )
    h_so_02c = _DummyHandler("/api/stage02c/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_so_02c,
        "/api/stage02c/compile",
        {"matter_id": st_so["matter_id"], "brand_override": "SLCreations"},
    )
    assert h_so_02c.status_code == 200
    assert h_so_02c.json_body["brand"] == "slcreations"
    so_typ = (tmp_path / f"{st_so['matter_id']}_Deliverable_{st_so['revision']}.typ").read_text(encoding="utf-8")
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
    nginx_expanded = nginx.replace("include /etc/nginx/snippets/security-headers.conf;", sec_snippet)
    location_blocks = re.findall(r"location\s+[^{]+\{([^}]*)\}", nginx_expanded, flags=re.DOTALL)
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

