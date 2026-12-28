"""Regression tests for stored-XSS innerHTML removal, escapeHtml hardening, and CSP headers."""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _extract_function_body(source: str, func_name: str) -> str:
    match = re.search(rf"function\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{", source)
    assert match is not None, f"Function {func_name!r} not found"
    start = match.start()
    depth = 0
    for idx in range(match.end() - 1, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unbalanced braces while parsing {func_name!r}")


def test_render_rsi_uses_dom_nodes_and_text_content() -> None:
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    body = _extract_function_body(stages_js, "renderRSI")

    assert "grid.innerHTML" not in body
    assert "document.createElement('div')" in body
    assert "document.createElement('span')" in body
    assert "keySpan.textContent" in body
    assert "valSpan.textContent" in body
    assert "grid.appendChild(card)" in body


def test_escape_html_lives_in_core_and_escapes_all_five_html_special_chars() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")

    for module_name in (
        "flightdeck-stages.js",
        "flightdeck-shell.js",
        "flightdeck-lightbox.js",
        "flightdeck-upload.js",
    ):
        module_js = (ASSETS_DIR / module_name).read_text(encoding="utf-8")
        assert not re.search(r"function\s+\w*escapeHtml\s*\(", module_js, re.IGNORECASE), (
            f"escapeHtml should be consolidated in flightdeck-core.js, not duplicated in {module_name}"
        )
        assert ".replace(/&/g, '&amp;')" not in module_js, (
            f"{module_name} should use canonical escapeHtml from flightdeck-core.js instead of a local escape helper"
        )
    body = _extract_function_body(core_js, "escapeHtml")

    assert ".replace(/&/g, '&amp;')" in body
    assert ".replace(/</g, '&lt;')" in body
    assert ".replace(/>/g, '&gt;')" in body
    assert ".replace(/\"/g, '&quot;')" in body
    assert ".replace(/'/g, '&#39;')" in body

    node_bin = shutil.which("node")
    if node_bin:
        script = (
            body
            + "\nconst out = escapeHtml(\"a&b<c>d\\\"e'f\");\n"
            + "if (out !== 'a&amp;b&lt;c&gt;d&quot;e&#39;f') { console.error(out); process.exit(1); }\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"escapeHtml JS check failed: {res.stderr or res.stdout}"


def test_launchpad_matter_switcher_and_stage00_badge_use_text_content() -> None:
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    assert "row.innerHTML" not in index_html
    assert "labelSpan.textContent = label;" in index_html
    assert "stageSpan.textContent = String(m.selectedStage || '00').toUpperCase();" in index_html

    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    switcher_body = _extract_function_body(actions_js, "wireMatterSwitcher")
    assert "row.innerHTML" not in switcher_body
    assert "titleEl.textContent" in switcher_body
    assert "subEl.textContent" in switcher_body
    assert "badgeEl.textContent" in switcher_body

    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    stage00_body = _extract_function_body(shell_js, "mountStage00LiveIntake")
    assert "s.nickname" not in stage00_body.split("nickBadge.textContent")[0]
    assert "nickBadge.textContent" in stage00_body


def _expanded_nginx_conf() -> str:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    html_sec_snippet = (REPO_ROOT / "nginx-security-headers-html.conf").read_text(encoding="utf-8")
    return nginx.replace(
        "include /etc/nginx/snippets/security-headers.conf;", sec_snippet
    ).replace(
        "include /etc/nginx/snippets/security-headers-html.conf;", html_sec_snippet
    )


def _primary_server_block(nginx_text: str) -> str:
    start = nginx_text.find("server {")
    assert start != -1, "Could not locate primary server {} block in nginx.conf"
    depth = 0
    for pos in range(start, len(nginx_text)):
        ch = nginx_text[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return nginx_text[start : pos + 1]
    raise AssertionError("Unclosed primary server {} block in nginx.conf")


def test_nginx_csp_headers_enforced_on_html_locations() -> None:
    nginx = _primary_server_block(_expanded_nginx_conf())
    server_only = re.sub(r"location\s+[^{]+\{[^}]*\}", "", nginx, flags=re.DOTALL)
    location_map = {
        " ".join(loc.split()): body
        for loc, body in re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", nginx, flags=re.DOTALL)
    }
    html_blocks = [server_only] + [location_map[k] for k in ("= /", r"~* \.(?:html)$", "/")]
    expected_ancestors = (
        "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org https://t.me"
    )
    for block in html_blocks:
        csp_matches = re.findall(
            r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', block
        )
        assert csp_matches, "Expected Content-Security-Policy directive in HTML block"
        policy = csp_matches[0]
        assert "default-src 'self'" in policy
        assert "script-src 'self' 'unsafe-inline'" in policy
        assert "frame-src 'self' blob:" in policy
        assert "object-src 'none'" in policy
        assert "base-uri 'self'" in policy
        assert expected_ancestors in policy
        assert "frame-ancestors *" not in policy


def _extract_html_csp_from_nginx() -> str:
    nginx = _expanded_nginx_conf()
    matches = re.findall(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', nginx)
    for policy in matches:
        if "base-uri 'self'" in policy:
            return policy
    raise AssertionError("HTML Content-Security-Policy directive not found in nginx.conf")


def test_stored_xss_canary_renders_as_literal_text_across_all_three_views(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end Playwright test verifying zero injected DOM nodes across all 3 views under CSP."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    import db
    from backend import app as flightdeck_app

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    db.init_db()

    html_csp = _extract_html_csp_from_nginx()

    class _TestFlightDeckHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return

            rel = parsed.path.lstrip("/")
            if not rel:
                rel = "index.html"
            candidate = (DASHBOARD_DIR / rel).resolve()
            if candidate.is_dir():
                candidate = candidate / "code.html"
            if not str(candidate).startswith(str(DASHBOARD_DIR.resolve())) or not candidate.is_file():
                self.send_response(404)
                self.end_headers()
                return

            ctype, _ = mimetypes.guess_type(str(candidate))
            body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            if candidate.suffix.lower() == ".html":
                self.send_header("Content-Security-Policy", html_csp)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestFlightDeckHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    canary_html = '<span data-xss-canary="fd-xss-canary">canary-marker-79</span>'
    canary_mid = "MAT-20261226-079"
    empty_mid = "MAT-20261226-080"

    def _post_matter(payload: dict[str, Any]) -> None:
        req = urllib.request.Request(
            f"{base_url}/api/matters",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Tenant-Id": "internal"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 201

    try:
        _post_matter(
            {
                "matter_id": canary_mid,
                "nickname": canary_html,
                "entity": "SpatialOps",
                "isolated": True,
                "selectedStage": "00",
            }
        )
        _post_matter(
            {
                "matter_id": empty_mid,
                "nickname": "",
                "entity": "SpatialOps",
                "isolated": False,
                "selectedStage": "",
            }
        )

        with playwright_sync.sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
            chrome_bin = Path("/usr/bin/google-chrome")
            if chrome_bin.exists():
                launch_kwargs["executable_path"] = str(chrome_bin)
            browser = p.chromium.launch(**launch_kwargs)
            page = browser.new_page(viewport={"width": 1280, "height": 900})

            page_errors: list[str] = []
            csp_violations: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: csp_violations.append(msg.text)
                if "content security policy" in msg.text.lower()
                else None,
            )

            # 1. Launchpad (/index.html)
            page.goto(f"{base_url}/index.html", wait_until="networkidle")
            canary_row = page.locator(f'button[data-mid="{canary_mid}"]')
            canary_row.wait_for(state="visible", timeout=5000)
            assert page.locator(f'button[data-mid="{canary_mid}"] [data-xss-canary="fd-xss-canary"]').count() == 0
            assert canary_html in canary_row.inner_text()

            empty_row = page.locator(f'button[data-mid="{empty_mid}"]')
            empty_row.wait_for(state="visible", timeout=5000)
            assert empty_mid in empty_row.inner_text()
            assert "00" in empty_row.inner_text()

            # 2. Click canary matter + Open Matter -> Stage 00
            canary_row.click()
            page.locator("#btn-open-matter").click()
            page.wait_for_url("**/stage_00_intake_router_canonical_json/code.html**", timeout=5000)
            nick_badge = page.locator("#fd-stage00-nick-badge")
            nick_badge.wait_for(state="visible", timeout=5000)
            assert page.locator('#fd-stage00-nick-badge [data-xss-canary="fd-xss-canary"]').count() == 0
            assert f"CALLSIGN: {canary_html}" == nick_badge.inner_text().strip()
            assert page.evaluate("typeof escapeHtml === 'function'") is True

            # 3. Top-bar matter switcher dropdown (#fd-matter-dropdown)
            page.locator("#fd-matter-list-btn").click()
            dropdown = page.locator("#fd-matter-dropdown")
            dropdown.wait_for(state="visible", timeout=5000)
            dropdown.locator("button").first.wait_for(state="visible", timeout=5000)
            assert page.locator('#fd-matter-dropdown [data-xss-canary="fd-xss-canary"]').count() == 0
            assert canary_html in dropdown.inner_text()

            # 4. Empty-nickname fallback check in Stage 00
            page.goto(f"{base_url}/index.html", wait_until="networkidle")
            page.locator(f'button[data-mid="{empty_mid}"]').click()
            page.locator("#btn-open-matter").click()
            page.wait_for_url("**/stage_00_intake_router_canonical_json/code.html**", timeout=5000)
            page.locator("#fd-stage00-nick-badge").wait_for(state="visible", timeout=5000)
            assert page.locator("#fd-stage00-nick-badge").inner_text().strip() == "NO CALLSIGN YET"

            assert page_errors == [], f"Unexpected page errors: {page_errors}"
            assert csp_violations == [], f"Unexpected CSP violations: {csp_violations}"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
