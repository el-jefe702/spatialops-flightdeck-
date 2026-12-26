"""Unit tests for Priority 1 (Security & Zero Trust) and Priority 2 (Data & Brand Isolation) audit fixes."""
from __future__ import annotations

import io
import re
import sys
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
# 1 & 2. Auth Verification Tests
# ---------------------------------------------------------------------------


def test_auth_rejects_forged_cf_headers_and_fails_closed_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")

    # /api/health remains unauthenticated
    assert flightdeck_app.check_request_auth({}, "/api/health") == (True, 200, {})

    # Unset FLIGHTDECK_API_TOKEN fails closed with 401 UNAUTHORIZED
    ok_unset, code_unset, err_unset = flightdeck_app.check_request_auth({}, "/api/matters")
    assert (ok_unset, code_unset, err_unset["error"]) == (False, 401, "UNAUTHORIZED")

    # Spoofed Cloudflare Access headers are ignored and rejected with 401 UNAUTHORIZED
    for headers in (
        {"Cf-Ray": "marker-value", "Cf-Access-Jwt-Assertion": "eyJhbGciOiJSUzI1NiJ9.payload.sig"},
        {"Cf-Ray": "marker-value", "Cf-Access-Authenticated-User-Email": "admin@spatialops.llc"},
        {"Cf-Connecting-Ip": "198.51.100.10", "Cf-Access-Jwt-Assertion": "marker-value"},
    ):
        ok, code, err = flightdeck_app.check_request_auth(headers, "/api/matters")
        assert (ok, code, err["error"]) == (False, 401, "UNAUTHORIZED")


def test_auth_accepts_flightdeck_api_token_and_rejects_wrong_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "super-secret-token-726")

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
    assert "FLIGHTDECK_API_TOKEN=${FLIGHTDECK_API_TOKEN:?FLIGHTDECK_API_TOKEN must be set in .env}" in compose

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
