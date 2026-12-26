"""Regression tests for Content-Disposition header sanitization, nosniff headers, and SVG sandboxing."""
from __future__ import annotations

import json
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402


def _start_test_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Tuple[ThreadingHTTPServer, str]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    db.init_db()

    server = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _http_request(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: Dict[str, Any] | None = None,
) -> Tuple[int, Dict[str, str], bytes]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, hdrs, err.read()


def test_live_http_content_disposition_sanitization_and_svg_sandbox_headers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end HTTP check against FlightDeckAPIHandler for header injection, nosniff, and SVG CSP."""
    server, base_url = _start_test_server(monkeypatch, tmp_path)
    try:
        mid = db.get_state()["matter_id"]

        # 1. JSON endpoints emit X-Content-Type-Options: nosniff
        status, hdrs, _ = _http_request(base_url, "/api/health")
        assert status == 200
        assert hdrs.get("x-content-type-options") == "nosniff"

        # 2. POST /api/state rejects header-injection revision canary with 400
        marker_rev = 'v1"; filename="injected_canary.zip\r\nX-Canary-Header: injected-marker'
        status, hdrs, body = _http_request(
            base_url,
            "/api/state",
            method="POST",
            payload={"matter_id": mid, "revision": marker_rev},
        )
        assert status == 400
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert json.loads(body.decode("utf-8"))["error"] == "invalid_revision"

        # 3. Even if SQLite already holds the poisoned revision, GET /api/stage05/bundle sanitizes it
        db.update_state({"matter_id": mid, "gates": {"03-m1": "APPROVED", "04": "COMMITTED_V1_1"}})
        with db.get_conn() as conn:
            conn.execute("UPDATE matters SET revision = ? WHERE matter_id = ?", (marker_rev, mid))

        status, hdrs, _ = _http_request(base_url, f"/api/stage05/bundle?matter_id={mid}")
        assert status == 200
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert "x-canary-header" not in hdrs
        cd = hdrs.get("content-disposition", "")
        assert cd.startswith('attachment; filename="')
        assert cd.endswith('"')
        assert cd.count('"') == 2
        assert cd.lower().count("filename=") == 1
        assert "\r" not in cd and "\n" not in cd and "\\" not in cd
        # Only the separator semicolon between attachment and filename="..." is allowed
        assert cd.count(";") == 1

        # 4. If revision sanitizes to empty string, bundle filename falls back to v1.1
        with db.get_conn() as conn:
            conn.execute("UPDATE matters SET revision = ? WHERE matter_id = ?", ('";\r\n\\/...', mid))

        status, hdrs, _ = _http_request(base_url, f"/api/stage05/bundle?matter_id={mid}")
        assert status == 200
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert hdrs.get("content-disposition") == f'attachment; filename="{mid}_release_bundle_v1.1.zip"'

        # 5. Stage 02 SVG save + fetch emits nosniff and sandbox CSP
        status, hdrs, _ = _http_request(
            base_url,
            "/api/stage02/save",
            method="POST",
            payload={
                "matter_id": mid,
                "name": "canary.svg",
                "content": "<svg xmlns='http://www.w3.org/2000/svg'/>",
            },
        )
        assert status == 200
        assert hdrs.get("x-content-type-options") == "nosniff"

        status, hdrs, _ = _http_request(
            base_url,
            f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote('canary.svg')}",
        )
        assert status == 200
        assert hdrs.get("content-type") == "image/svg+xml"
        assert hdrs.get("x-content-type-options") == "nosniff"
        csp = hdrs.get("content-security-policy", "")
        cd_svg = hdrs.get("content-disposition", "")
        assert cd_svg.startswith("attachment;") or "sandbox" in csp
        assert csp == "sandbox; default-src 'none'"

        # 6. GET /api/events?format=jsonl emits nosniff and safe Content-Disposition
        status, hdrs, _ = _http_request(base_url, f"/api/events?matter_id={mid}&format=jsonl")
        assert status == 200
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert hdrs.get("content-disposition") == 'attachment; filename="flightdeck_events.jsonl"'
    finally:
        server.shutdown()
        server.server_close()


def test_db_update_state_strips_control_chars_from_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Direct db.update_state writes strip ASCII control characters from revision and fall back to v1.1."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    mid = db.get_state()["matter_id"]

    updated = db.update_state({"matter_id": mid, "revision": "v1.2\r\nX-Injected: 1\x00"})
    assert "\r" not in updated["revision"]
    assert "\n" not in updated["revision"]
    assert "\x00" not in updated["revision"]

    fallback = db.update_state({"matter_id": mid, "revision": "\r\n\t\x00"})
    assert fallback["revision"] == "v1.1"


def test_nginx_api_location_preserves_security_headers() -> None:
    """nginx.conf location /api/ preserves nosniff, Referrer-Policy, and X-Frame-Options alongside Cache-Control."""
    nginx_conf = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    nginx_expanded = nginx_conf.replace("include /etc/nginx/snippets/security-headers.conf;", sec_snippet)
    match = re.search(r"location\s+/api/\s*\{([^}]*)\}", nginx_expanded, flags=re.DOTALL)
    assert match is not None, "location /api/ block not found in nginx.conf"
    api_block = match.group(1).replace("include /etc/nginx/snippets/security-headers.conf;", sec_snippet)

    assert 'add_header Cache-Control "no-store";' in api_block
    effective_headers = api_block
    if "include /etc/nginx/snippets/security-headers.conf;" in api_block:
        snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
        effective_headers = api_block + "\n" + snippet

    assert 'add_header X-Content-Type-Options "nosniff" always;' in effective_headers
    assert 'add_header Referrer-Policy "strict-origin-when-cross-origin" always;' in effective_headers
    assert 'add_header X-Frame-Options "SAMEORIGIN" always;' in effective_headers
