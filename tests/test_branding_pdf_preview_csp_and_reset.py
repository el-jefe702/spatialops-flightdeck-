"""Regression tests for Branding Studio live Typst PDF preview CSP, Open in New Tab fallback,
and preview state reset on template switch, tenant slug change, and beforeunload.
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

# Minimal valid single-page PDF bytes for deterministic headless browser preview checks
MINIMAL_PDF_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
    b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\n"
    b"xref\n0 4\n"
    b"0000000000 65535 f \n"
    b"0000000009 00000 n \n"
    b"0000000058 00000 n \n"
    b"0000000115 00000 n \n"
    b"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n190\n%%EOF\n"
)


def _extract_html_csp() -> str:
    html_conf = (REPO_ROOT / "nginx-security-headers-html.conf").read_text(encoding="utf-8")
    match = re.search(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', html_conf)
    assert match is not None, "Content-Security-Policy header not found in nginx-security-headers-html.conf"
    return match.group(1)


def _extract_server_blocks(nginx_text: str) -> list[str]:
    blocks: list[str] = []
    idx = 0
    while True:
        start = nginx_text.find("server {", idx)
        if start == -1:
            break
        depth = 0
        for pos in range(start, len(nginx_text)):
            ch = nginx_text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(nginx_text[start : pos + 1])
                    idx = pos + 1
                    break
        else:
            raise AssertionError("Unclosed server {} block in nginx.conf")
    return blocks


def test_nginx_html_csp_allows_blob_frames_and_preserves_guardrails() -> None:
    csp = _extract_html_csp()
    assert "default-src 'self'" in csp
    assert "frame-src 'self' blob:" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert (
        "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org "
        "https://t.me https://webk.telegram.org https://webz.telegram.org tg:"
    ) in csp

    # Both primary portal and wildcard *.fieldit.app blocks must inherit the shared HTML snippet
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    server_blocks = _extract_server_blocks(nginx)
    assert len(server_blocks) >= 2
    for block in server_blocks:
        assert "include /etc/nginx/snippets/security-headers-html.conf;" in block

    # Non-HTML security header snippet must not be broadened with blob: frame-src
    non_html_conf = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    assert "frame-src 'self' blob:" not in non_html_conf


def test_branding_html_and_js_wire_open_in_tab_and_clear_preview_helper() -> None:
    html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    open_tab_match = re.search(r'<a\b[^>]*id="template-preview-open-tab"[^>]*>', html)
    assert open_tab_match is not None, "branding.html must include #template-preview-open-tab"
    tag = open_tab_match.group(0)
    assert 'href="#"' in tag
    assert 'target="_blank"' in tag
    assert 'rel="noopener noreferrer"' in tag

    # Ensure it appears inside #template-pdf-preview-panel alongside #template-preview-download
    panel_start = html.index('id="template-pdf-preview-panel"')
    iframe_pos = html.index('id="template-preview-iframe"', panel_start)
    panel_header = html[panel_start:iframe_pos]
    assert 'id="template-preview-open-tab"' in panel_header
    assert 'id="template-preview-download"' in panel_header

    js = (ASSETS_DIR / "flightdeck-branding-ui.js").read_text(encoding="utf-8")
    assert "function clearTemplatePdfPreview()" in js
    assert "window.URL.revokeObjectURL(state.previewObjectUrl)" in js
    assert "iframe.src = 'about:blank'" in js
    assert "$('template-preview-open-tab')" in js
    assert re.search(
        r"function\s+selectTemplate\s*\([^)]*\)\s*\{\s*clearTemplatePdfPreview\(\);",
        js,
    )
    assert re.search(
        r"window\.addEventListener\('beforeunload',\s*function\s*\([^)]*\)\s*\{\s*clearTemplatePdfPreview\(\);",
        js,
    )


def test_branding_pdf_preview_csp_and_state_reset_e2e_playwright() -> None:
    """End-to-end headless Chromium verification under production HTML CSP header."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    import template_schemas

    html_csp = _extract_html_csp()
    preview_b64 = base64.b64encode(MINIMAL_PDF_BYTES).decode("ascii")
    preview_sha = hashlib.sha256(MINIMAL_PDF_BYTES).hexdigest()
    preview_calls: list[dict[str, Any]] = []

    catalog_payload = {
        "templates": [
            {
                "name": "discovery_brief",
                "title": "Discovery Brief",
                "category": "lifecycle",
                "description": "Stage 01 Discovery Brief",
                "schema_url": "/api/templates/discovery_brief/schema",
            },
            {
                "name": "quote_sow",
                "title": "Quote & SOW",
                "category": "lifecycle",
                "description": "Stage 02 Quote & Statement of Work",
                "schema_url": "/api/templates/quote_sow/schema",
            },
        ]
    }

    class _BrandingPreviewHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == "/api/templates":
                self._send_json(200, catalog_payload)
                return
            if path == "/api/templates/defaults":
                self._send_json(200, {"defaults": {}})
                return
            schema_match = re.match(r"^/api/templates/([a-z0-9_]+)/schema$", path)
            if schema_match:
                schema = template_schemas.load_template_schema(schema_match.group(1))
                self._send_json(200, schema)
                return
            if path == "/api/tenants":
                self._send_json(200, {"tenants": []})
                return
            if path.startswith("/api/"):
                self._send_json(200, {"ok": True})
                return

            rel = path.lstrip("/") or "branding.html"
            candidate = (DASHBOARD_DIR / rel).resolve()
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
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            if candidate.suffix.lower() == ".html":
                self.send_header("Content-Security-Policy", html_csp)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            req_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}

            preview_match = re.match(r"^/api/templates/([a-z0-9_]+)/preview$", path)
            if preview_match:
                tname = preview_match.group(1)
                preview_calls.append({"template": tname, "body": req_json})
                self._send_json(
                    200,
                    {
                        "template": tname,
                        "pdf_base64": preview_b64,
                        "pdf_sha256": preview_sha,
                        "pdf_bytes": len(MINIMAL_PDF_BYTES),
                        "warning_count": 1 if tname == "discovery_brief" else 0,
                        "creation_timestamp": 0,
                    },
                )
                return

            self._send_json(200, {"ok": True})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _BrandingPreviewHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with playwright_sync.sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
            chrome_bin = Path("/usr/bin/google-chrome")
            if chrome_bin.exists():
                launch_kwargs["executable_path"] = str(chrome_bin)
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(viewport={"width": 1280, "height": 960})
            page = context.new_page()

            page.add_init_script(
                """
                window.__revokedBlobUrls = [];
                const _origRevoke = window.URL.revokeObjectURL.bind(window.URL);
                window.URL.revokeObjectURL = function (u) {
                  window.__revokedBlobUrls.push(u);
                  return _origRevoke(u);
                };
                """
            )

            page_errors: list[str] = []
            csp_violations: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: csp_violations.append(msg.text)
                if "content security policy" in msg.text.lower()
                else None,
            )

            page.goto(f"{base_url}/branding.html", wait_until="networkidle")

            # Open the Templates tab and wait for schema options to populate
            page.locator("#tab-templates").click()
            page.wait_for_function(
                "document.querySelectorAll('#template-select option').length >= 2",
                timeout=5000,
            )
            page.locator("#template-select").select_option("discovery_brief")
            page.wait_for_timeout(150)

            # 1. Click Preview PDF -> verify blob: iframe renders with zero CSP violations
            page.locator("#btn-preview-template-pdf").click()
            panel = page.locator("#template-pdf-preview-panel")
            panel.wait_for(state="visible", timeout=5000)

            first_blob_url = page.locator("#template-preview-iframe").get_attribute("src") or ""
            assert first_blob_url.startswith("blob:"), f"Expected blob: iframe src, got {first_blob_url!r}"
            assert page.locator("#template-preview-sha256").inner_text().strip() == preview_sha
            assert f"{len(MINIMAL_PDF_BYTES)} bytes" in page.locator("#template-preview-meta").inner_text()
            assert page.locator("#template-preview-warnings").inner_text().strip() == "1 WARNING"

            open_tab = page.locator("#template-preview-open-tab")
            assert open_tab.is_visible()
            assert open_tab.get_attribute("href") == first_blob_url
            assert open_tab.get_attribute("target") == "_blank"
            assert open_tab.get_attribute("rel") == "noopener noreferrer"

            dl_link = page.locator("#template-preview-download")
            assert dl_link.get_attribute("href") == first_blob_url
            assert (dl_link.get_attribute("download") or "").endswith("_discovery_brief_preview.pdf")

            # Give the iframe a brief beat to load and surface any CSP console violations
            page.wait_for_timeout(300)
            assert csp_violations == [], f"Unexpected CSP violations: {csp_violations}"

            # 2. Switch template to quote_sow -> panel hides, iframe resets, old blob URL revoked
            page.locator("#template-select").select_option("quote_sow")
            panel.wait_for(state="hidden", timeout=5000)

            assert page.locator("#template-preview-iframe").get_attribute("src") == "about:blank"
            assert page.locator("#template-preview-sha256").inner_text().strip() == "—"
            assert page.locator("#template-preview-meta").inner_text().strip() == ""
            assert page.locator("#template-preview-warnings").inner_text().strip() == "0 WARNINGS"
            assert dl_link.get_attribute("href") == "#"
            assert dl_link.get_attribute("download") == "preview.pdf"
            assert open_tab.get_attribute("href") == "#"

            revoked_after_switch = page.evaluate("window.__revokedBlobUrls.slice()")
            assert first_blob_url in revoked_after_switch

            # 3. Preview quote_sow, then change tenant slug -> preview clears and revokes blob URL
            page.locator("#btn-preview-template-pdf").click()
            panel.wait_for(state="visible", timeout=5000)
            second_blob_url = page.locator("#template-preview-iframe").get_attribute("src") or ""
            assert second_blob_url.startswith("blob:")
            assert second_blob_url != first_blob_url

            page.evaluate(
                """
                const el = document.getElementById('input-slug');
                el.value = 'beta-tenant-ops';
                el.dispatchEvent(new Event('input', { bubbles: true }));
                """
            )
            panel.wait_for(state="hidden", timeout=5000)
            assert page.locator("#template-preview-iframe").get_attribute("src") == "about:blank"
            assert open_tab.get_attribute("href") == "#"
            assert dl_link.get_attribute("href") == "#"

            revoked_after_slug = page.evaluate("window.__revokedBlobUrls.slice()")
            assert second_blob_url in revoked_after_slug

            assert page_errors == [], f"Unexpected page errors: {page_errors}"
            assert csp_violations == [], f"Unexpected CSP violations: {csp_violations}"
            assert len(preview_calls) == 2
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
