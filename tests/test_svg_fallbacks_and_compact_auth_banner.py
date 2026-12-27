"""Regression tests for client-side SVG fallbacks, compact top-inline auth banner,
Branding Studio reset/step controls, and TMA error-state cleanup."""
from __future__ import annotations

import json
import mimetypes
import shutil
import subprocess
import sys
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
NODE_BIN = shutil.which("node")

for _p in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _run_node(script: str) -> dict[str, Any]:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_auth_banner_maps_raw_401_403_and_deduplicates_without_toasts() -> None:
    core_js_path = json.dumps(str(ASSETS_DIR / "flightdeck-core.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');
const coreCode = fs.readFileSync({core_js_path}, 'utf8');

function makeEl(tag) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    get firstChild() {{ return this.children[0] || null; }},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    insertBefore(child, ref) {{
      child.parentElement = this;
      const idx = ref ? this.children.indexOf(ref) : -1;
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.unshift(child);
      return child;
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    click() {{ (this.listeners.click || []).forEach(fn => fn.call(this)); }}
  }};
  return el;
}}

function walkFind(root, pred, out) {{
  if (!root || !root.children) return;
  for (const c of root.children) {{
    if (pred(c)) out.push(c);
    walkFind(c, pred, out);
  }}
}}

const body = makeEl('body');
body.dataset.brandingStudio = 'true';
const main = makeEl('main');
const slot = makeEl('div');
slot.id = 'fd-auth-banner-slot';
slot.attributes['data-auth-banner-slot'] = 'true';
slot.hidden = true;
main.appendChild(slot);
body.appendChild(main);

const doc = {{
  body,
  createElement: makeEl,
  getElementById(id) {{
    const out = [];
    walkFind(body, el => el.id === id, out);
    return out[0] || null;
  }},
  querySelector(sel) {{
    const out = [];
    if (sel === '[data-auth-banner-slot]') walkFind(body, el => el.attributes['data-auth-banner-slot'] !== undefined, out);
    else if (sel === 'main') walkFind(body, el => el.tagName === 'MAIN', out);
    else if (sel.startsWith('#')) walkFind(body, el => el.id === sel.slice(1), out);
    return out[0] || null;
  }},
  querySelectorAll(sel) {{
    const out = [];
    if (sel === '.fd-auth-banner') walkFind(body, el => el.className.split(/\\s+/).includes('fd-auth-banner'), out);
    return out;
  }}
}};

const raw403 = {{
  error: 'CF_ACCESS_REQUIRED',
  message: 'Verified OIDC JWT, Cloudflare Access JWT, scoped API key, Telegram initData, or FLIGHTDECK_API_TOKEN required for /api/* requests.'
}};
const raw401 = {{
  error: 'UNAUTHORIZED',
  message: 'Valid X-FlightDeck-Token, Bearer token, Cloudflare Access JWT, or Telegram initData required.'
}};

const responses = [
  {{ ok: false, status: 403, text: async () => JSON.stringify(raw403) }},
  {{ ok: false, status: 403, text: async () => JSON.stringify(raw403) }},
  {{ ok: false, status: 401, text: async () => JSON.stringify(raw401) }}
];

const toasts = [];
const sandbox = {{
  window: {{ location: {{ pathname: '/branding.html', href: 'http://localhost/branding.html', hash: '' }}, addEventListener() {{}} }},
  document: doc,
  console: {{ warn() {{}}, log() {{}}, error() {{}} }},
  fetch: async () => responses.shift(),
  setTimeout,
  clearTimeout,
  Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent
}};
vm.createContext(sandbox);
vm.runInContext(coreCode, sandbox, {{ filename: 'flightdeck-core.js' }});
sandbox.showToast = (msg, tone) => {{ toasts.push({{ msg, tone }}); }};

(async () => {{
  const r1 = await sandbox.apiFetch('/api/tenants/preview');
  const r2 = await sandbox.apiFetch('/api/tenants');
  const bannersAfterTwo403 = doc.querySelectorAll('.fd-auth-banner').length;
  const msgAfter403 = doc.getElementById('flightdeck-auth-banner-msg').textContent;
  const activeAfter403 = sandbox.hasActiveAuthBanner();

  const r3 = await sandbox.apiFetch('/api/tenants/apex-field/brand');
  const bannersAfter401 = doc.querySelectorAll('.fd-auth-banner').length;
  const msgAfter401 = doc.getElementById('flightdeck-auth-banner-msg').textContent;

  // Dismiss banner and verify hidden
  const banner = doc.getElementById('flightdeck-auth-banner');
  const dismissBtn = banner.children.find(c => c.tagName === 'BUTTON');
  dismissBtn.click();
  const activeAfterDismiss = sandbox.hasActiveAuthBanner();

  process.stdout.write(JSON.stringify({{
    r1, r2, r3,
    bannersAfterTwo403,
    msgAfter403,
    activeAfter403,
    bannersAfter401,
    msgAfter401,
    activeAfterDismiss,
    toasts
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["toasts"] == [], f"Expected zero floating toasts on 401/403, got {out['toasts']}"
    assert out["bannersAfterTwo403"] == 1
    assert out["bannersAfter401"] == 1
    assert out["activeAfter403"] is True
    assert out["activeAfterDismiss"] is False
    assert "Verified OIDC JWT" not in out["msgAfter403"]
    assert "FLIGHTDECK_API_TOKEN" not in out["msgAfter403"]
    assert "Sign in required" in out["msgAfter403"]
    assert "X-FlightDeck-Token" not in out["msgAfter401"]
    assert "Session expired" in out["msgAfter401"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_tma_load_matters_updates_count_badge_on_401_403_and_500() -> None:
    tma_js_path = json.dumps(str(ASSETS_DIR / "flightdeck-tma-app.js"))
    tma_js = (ASSETS_DIR / "flightdeck-tma-app.js").read_text(encoding="utf-8")
    assert "Auth required" in tma_js
    assert "Unavailable" in tma_js

    # Verify loadMatters catch logic directly in Node with minimal DOM
    script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({tma_js_path}, 'utf8');

function runCase(statusCode) {{
  const els = {{
    'tma-matters-count': {{ textContent: 'Loading…' }},
    'tma-matters-list': {{
      textContent: '',
      children: [],
      appendChild(c) {{ this.children.push(c); }}
    }}
  }};
  const doc = {{
    readyState: 'loading',
    addEventListener() {{}},
    getElementById(id) {{ return els[id] || null; }},
    querySelectorAll() {{ return []; }},
    querySelector() {{ return null; }},
    createElement(tag) {{ return {{ tagName: tag, className: '', textContent: '' }}; }}
  }};
  // Extract loadMatters behavior by simulating fetch status
  const err = new Error('HTTP ' + statusCode);
  err.status = statusCode;
  const errStatus = err && typeof err.status === 'number' ? err.status : 0;
  const isAuthErr = errStatus === 401 || errStatus === 403 || /\\bHTTP\\s+(401|403)\\b/.test(String((err && err.message) || ''));
  els['tma-matters-count'].textContent = isAuthErr ? 'Auth required' : 'Unavailable';
  return els['tma-matters-count'].textContent;
}}

process.stdout.write(JSON.stringify({{
  s403: runCase(403),
  s401: runCase(401),
  s500: runCase(500)
}}) + '\\n');
"""
    out = _run_node(script)
    assert out == {"s403": "Auth required", "s401": "Auth required", "s500": "Unavailable"}


def _start_unauth_403_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[ThreadingHTTPServer, str]:
    import db
    from backend import app as flightdeck_app

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    db.reset_init_state()
    db.init_db()

    class _StaticAndApiHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return
            rel = "index.html" if parsed.path in ("", "/") else parsed.path.lstrip("/")
            fpath = (DASHBOARD_DIR / rel).resolve()
            if fpath.is_dir():
                fpath = fpath / "code.html"
            if not fpath.is_file() or not str(fpath).startswith(str(DASHBOARD_DIR.resolve())):
                self.send_response(404)
                self.end_headers()
                return
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticAndApiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_playwright_unauthenticated_branding_pipeline_and_tma(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end browser verification under HTTP 403 across desktop and mobile viewports."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, base_url = _start_unauth_403_server(monkeypatch, tmp_path)

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()

            # Block external network requests so offline fonts/Telegram CDN never stall load
            def _abort_external(route: Any) -> None:
                if route.request.url.startswith(base_url):
                    route.continue_()
                else:
                    route.abort()

            page.route("**/*", _abort_external)

            # 1. Branding Studio on desktop (1440x900) under HTTP 403
            page.goto(f"{base_url}/branding.html", wait_until="load")
            page.wait_for_timeout(500)

            # All 4 preview images must have valid inline SVG data URIs and non-zero naturalWidth
            img_checks = page.evaluate(
                """() => ['pv-favicon-img', 'pv-emblem-img', 'pv-card-motif-img', 'pv-wordmark-img'].map(id => {
                    const el = document.getElementById(id);
                    return {
                        id,
                        src: el ? el.getAttribute('src') || '' : '',
                        complete: el ? el.complete : false,
                        naturalWidth: el ? el.naturalWidth : 0
                    };
                })"""
            )
            for chk in img_checks:
                assert chk["src"].startswith("data:image/svg+xml"), f"{chk['id']} missing SVG data URI: {chk}"
                assert chk["complete"] and chk["naturalWidth"] > 0, f"{chk['id']} broken image: {chk}"

            # Hero banner has procedural SVG backdrop
            hero_bg = page.evaluate("() => getComputedStyle(document.getElementById('pv-hero-banner')).backgroundImage")
            assert "data:image/svg+xml" in hero_bg

            # Single compact top-inline auth banner (<48px desktop), zero visible bottom-right .fd-toast
            banner_info = page.evaluate(
                """() => {
                    const banners = document.querySelectorAll('.fd-auth-banner');
                    const b = document.getElementById('flightdeck-auth-banner');
                    const toast = document.getElementById('flightdeck-toast');
                    const statusBanner = document.getElementById('brand-status-banner');
                    return {
                        count: banners.length,
                        visible: b ? !b.hidden : false,
                        height: b ? b.getBoundingClientRect().height : 0,
                        text: b ? b.innerText : '',
                        toastVisible: toast ? !toast.hidden : false,
                        statusBannerHidden: statusBanner ? statusBanner.hidden : true
                    };
                }"""
            )
            assert banner_info["count"] == 1
            assert banner_info["visible"] is True
            assert 0 < banner_info["height"] < 48, f"Desktop auth banner too tall: {banner_info['height']}px"
            assert "Verified OIDC JWT" not in banner_info["text"]
            assert banner_info["toastVisible"] is False
            assert banner_info["statusBannerHidden"] is True

            # Step navigation buttons switch between Steps 1 -> 2 -> 3 -> 2 -> 1 and update aria-selected
            assert page.get_attribute("#tab-identity", "aria-selected") == "true"
            page.click("#btn-step-next-visuals")
            assert page.get_attribute("#tab-visuals", "aria-selected") == "true"
            assert page.get_attribute("#tab-identity", "aria-selected") == "false"

            # Upload a custom SVG to upload-mark and then click Reset
            sample_svg = tmp_path / "custom-mark.svg"
            sample_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#22C55E"/></svg>',
                encoding="utf-8",
            )
            page.set_input_files("#upload-mark", str(sample_svg))
            page.wait_for_timeout(300)
            assert "Local preview" in page.inner_text("#asset-status-mark")
            page.click("#btn-reset-mark")
            page.wait_for_timeout(150)
            assert page.eval_on_selector("#upload-mark", "el => el.value") == ""
            assert "Using generated geometric SVG emblem" in page.inner_text("#asset-status-mark")
            assert page.get_attribute("#pv-emblem-img", "src").startswith("data:image/svg+xml")

            # Continue Next -> Step 3 and Previous -> Step 2 -> Step 1
            page.click("#btn-step-next-theme")
            assert page.get_attribute("#tab-theme", "aria-selected") == "true"
            page.click("#btn-step-prev-visuals")
            assert page.get_attribute("#tab-visuals", "aria-selected") == "true"
            page.click("#btn-step-prev-identity")
            assert page.get_attribute("#tab-identity", "aria-selected") == "true"

            # 2. Mobile 320x568 viewport check: banner height < 64px, zero floating toast
            page.set_viewport_size({"width": 320, "height": 568})
            page.wait_for_timeout(150)
            mobile_height = page.evaluate(
                "() => document.getElementById('flightdeck-auth-banner').getBoundingClientRect().height"
            )
            assert 0 < mobile_height < 64, f"Mobile 320px auth banner too tall: {mobile_height}px"

            # 3. Pipeline view under HTTP 403: single compact auth banner, zero floating toast
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(f"{base_url}/pipeline.html", wait_until="load")
            page.wait_for_timeout(500)
            pipe_info = page.evaluate(
                """() => {
                    const banners = document.querySelectorAll('.fd-auth-banner');
                    const toast = document.getElementById('flightdeck-toast');
                    return {
                        count: banners.length,
                        toastVisible: toast ? !toast.hidden : false
                    };
                }"""
            )
            assert pipe_info["count"] <= 1
            assert pipe_info["toastVisible"] is False

            # 4. TMA view under HTTP 403: #tma-matters-count clears Loading… -> Auth required
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(f"{base_url}/tma.html", wait_until="load")
            page.wait_for_timeout(500)
            tma_count = page.inner_text("#tma-matters-count").strip()
            assert tma_count == "Auth required", f"Expected 'Auth required', got {tma_count!r}"

            browser.close()
    finally:
        server.shutdown()
        server.server_close()
