"""Regression tests for Telegram Mini App framing, vendored SDK, bridge lifecycle, and responsive viewport support."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
NGINX_CONF = REPO_ROOT / "nginx.conf"
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
VENDOR_DIR = ASSETS_DIR / "vendor"
POLISH_CSS = ASSETS_DIR / "flightdeck-polish.css"
TMA_BRIDGE_JS = ASSETS_DIR / "flightdeck-tma.js"
TMA_SDK_JS = VENDOR_DIR / "telegram-web-app.js"
TMA_SDK_META = VENDOR_DIR / "telegram-web-app.meta.json"

ALL_HTML_FILES = [
    DASHBOARD_DIR / "index.html",
    DASHBOARD_DIR / "branding.html",
    *sorted(DASHBOARD_DIR.glob("*/code.html")),
]
STAGE_AND_COCKPIT_HTML = sorted(DASHBOARD_DIR.glob("*/code.html"))

EXPECTED_TMA_FRAME_ANCESTORS = (
    "frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org https://t.me https://webk.telegram.org https://webz.telegram.org tg:;"
)


def _extract_primary_server_block(nginx_text: str) -> str:
    """Return the primary default (server_name _) server {} block from nginx.conf."""
    marker = "server {"
    start = nginx_text.find(marker)
    assert start != -1, "Could not locate primary server {} block in nginx.conf"
    depth = 0
    for idx in range(start, len(nginx_text)):
        ch = nginx_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return nginx_text[start : idx + 1]
    raise AssertionError("Unclosed primary server {} block in nginx.conf")


def _extract_server_top_level(nginx_text: str) -> str:
    """Return directives in the primary server {} block before the first location block."""
    primary = _extract_primary_server_block(nginx_text)
    match = re.search(r"server\s*\{(.*?)location\s+", primary, flags=re.DOTALL)
    assert match is not None, "Could not locate server {} block in nginx.conf"
    return match.group(1)


def _extract_location_map(nginx_text: str) -> dict[str, str]:
    primary = _extract_primary_server_block(nginx_text)
    entries = re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", primary, flags=re.DOTALL)
    return {" ".join(loc.split()): body for loc, body in entries}


def test_nginx_allows_telegram_framing_on_html_and_locks_down_non_html() -> None:
    nginx_raw = NGINX_CONF.read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    html_sec_snippet = (REPO_ROOT / "nginx-security-headers-html.conf").read_text(encoding="utf-8")
    nginx = nginx_raw.replace(
        "include /etc/nginx/snippets/security-headers.conf;", sec_snippet
    ).replace(
        "include /etc/nginx/snippets/security-headers-html.conf;", html_sec_snippet
    )

    # Server block defaults: no X-Frame-Options, explicit Telegram frame-ancestors
    server_top = _extract_server_top_level(nginx)
    assert "X-Frame-Options" not in server_top
    assert EXPECTED_TMA_FRAME_ANCESTORS in server_top
    assert "frame-ancestors *" not in server_top

    locations = _extract_location_map(nginx)
    for html_loc in ("= /", "= /tma", r"~* \.(?:html)$", "/"):
        assert html_loc in locations, f"Missing HTML location {html_loc!r}"
        block = locations[html_loc]
        assert "X-Frame-Options" not in block, f"{html_loc} must omit X-Frame-Options"
        assert EXPECTED_TMA_FRAME_ANCESTORS in block, f"{html_loc} missing Telegram frame-ancestors"
        assert "script-src 'self' 'unsafe-inline'" in block
        assert "frame-ancestors *" not in block

    strict_locations = (
        "= /healthz",
        "/api/",
        "= /favicon.ico",
        r"~* ^/assets/fonts/.*\.woff2$",
        "/assets/",
    )
    for loc in strict_locations:
        assert loc in locations, f"Missing non-HTML location {loc!r}"
        block = locations[loc]
        assert 'add_header X-Frame-Options "SAMEORIGIN" always;' in block
        assert "frame-ancestors 'self';" in block or "frame-ancestors 'none';" in block
        assert "web.telegram.org" not in block


def test_vendored_telegram_sdk_has_valid_metadata_and_sha256() -> None:
    assert TMA_SDK_JS.is_file(), "Vendored telegram-web-app.js must exist"
    assert TMA_SDK_META.is_file(), "Vendored telegram-web-app.meta.json must exist"

    raw = TMA_SDK_JS.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "telegram-web-app.js must not have a UTF-8 BOM"
    assert len(raw) > 10_000, "Vendored telegram-web-app.js appears truncated"

    meta = json.loads(TMA_SDK_META.read_text(encoding="utf-8"))
    assert meta["source_url"] == "https://telegram.org/js/telegram-web-app.js"
    assert meta["upstream_version"]
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    assert meta["sha256"] == actual_sha256, "telegram-web-app.js SHA-256 mismatch with metadata"


def test_all_eight_html_pages_include_viewport_cover_and_tma_scripts() -> None:
    assert len(ALL_HTML_FILES) == 9
    assert len(STAGE_AND_COCKPIT_HTML) == 7

    for page in ALL_HTML_FILES:
        rel = page.relative_to(REPO_ROOT)
        html = page.read_text(encoding="utf-8")
        assert re.search(
            r'<meta\s+name="viewport"\s+content="[^"]*width=device-width[^"]*initial-scale=1\.0[^"]*viewport-fit=cover[^"]*"',
            html,
        ), f"{rel} missing viewport-fit=cover meta tag"
        assert '<script src="/assets/vendor/telegram-web-app.js"></script>' in html, (
            f"{rel} missing vendored telegram-web-app.js script"
        )
        assert '<script src="/assets/flightdeck-tma.js"' in html, (
            f"{rel} missing flightdeck-tma.js bridge script"
        )

    for page in STAGE_AND_COCKPIT_HTML:
        rel = page.relative_to(REPO_ROOT)
        html = page.read_text(encoding="utf-8")
        assert "min-h-[1024px]" not in html, f"{rel} still forces min-h-[1024px]"
        assert "min-h-[100dvh]" in html, f"{rel} missing min-h-[100dvh] shell wrapper"


def test_polish_css_defines_safe_area_insets_and_dynamic_viewport_rules() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")
    for token in (
        "env(safe-area-inset-top",
        "env(safe-area-inset-right",
        "env(safe-area-inset-bottom",
        "env(safe-area-inset-left",
        "100dvh",
        "--tg-viewport-stable-height",
    ):
        assert token in css, f"flightdeck-polish.css missing {token!r}"

    assert "calc(100vh - 80px)" not in css, "Static 100vh rule must be replaced on #fd-header-actions-popover"

    tw_css = (VENDOR_DIR / "tailwind.min.css").read_text(encoding="utf-8")
    assert r".min-h-\[100dvh\]{min-height:100dvh}" in tw_css
    assert r".min-h-\[1024px\]" not in tw_css


def test_flightdeck_tma_bridge_lifecycle_and_standalone_noop() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    script = r"""
const assert = require('assert');
const tma = require(process.argv[1]);

// 1. Standalone browser with empty Telegram.WebApp stub must exit safely (no-op)
let called = [];
const stubTg = {
  initData: '',
  initDataUnsafe: {},
  platform: 'unknown',
  ready: () => called.push('ready'),
  expand: () => called.push('expand'),
  setHeaderColor: (c) => called.push('header:' + c),
  setBackgroundColor: (c) => called.push('bg:' + c),
  onEvent: () => called.push('onEvent'),
  BackButton: {
    show: () => called.push('back.show'),
    hide: () => called.push('back.hide'),
    onClick: () => called.push('back.onClick'),
  },
};
const noopRes = tma.init({ webApp: stubTg, location: { pathname: '/stage_00_intake_router_canonical_json/code.html', search: '' } });
assert.strictEqual(noopRes.active, false);
assert.deepStrictEqual(called, []);

// 2. Active Telegram host on a stage route
const events = {};
const props = {};
const classes = new Set();
let navigatedTo = null;
let backCb = null;
let backVisible = false;
const activeCalls = [];

const mockDoc = {
  documentElement: {
    style: { setProperty: (k, v) => { props[k] = v; } },
    classList: { add: (c) => classes.add(c) },
  },
};
const activeTg = {
  initData: 'query_id=AAHdF6IQAAAAAN0XohDhrOrc&user=%7B%22id%22%3A1%7D',
  initDataUnsafe: { user: { id: 1 } },
  platform: 'ios',
  viewportStableHeight: 682.4,
  ready: () => activeCalls.push('ready'),
  expand: () => activeCalls.push('expand'),
  setHeaderColor: (c) => activeCalls.push('header:' + c),
  setBackgroundColor: (c) => activeCalls.push('bg:' + c),
  setBottomBarColor: (c) => activeCalls.push('bottom:' + c),
  onEvent: (ev, fn) => { events[ev] = fn; },
  BackButton: {
    show: () => { backVisible = true; },
    hide: () => { backVisible = false; },
    onClick: (fn) => { backCb = fn; },
    offClick: () => { backCb = null; },
  },
};
const mockLoc = {
  pathname: '/stage_02_build_doc_executor_02b/code.html',
  search: '?matter=MAT-20261226-001',
  assign: (url) => { navigatedTo = url; },
};

const res = tma.init({ webApp: activeTg, document: mockDoc, location: mockLoc });
assert.strictEqual(res.active, true);
assert.deepStrictEqual(activeCalls, ['ready', 'expand', 'header:#0B0A10', 'bg:#0B0A10', 'bottom:#0B0A10']);
assert.strictEqual(props['--tg-viewport-stable-height'], '682px');
assert.strictEqual(classes.has('fd-tma-active'), true);
assert.strictEqual(backVisible, true);
assert.strictEqual(typeof backCb, 'function');

// Simulate viewportChanged resize
activeTg.viewportStableHeight = 790;
events.viewportChanged();
assert.strictEqual(props['--tg-viewport-stable-height'], '790px');

// Simulate BackButton tap -> returns to previous stage (Stage 01) preserving matter param
backCb();
assert.strictEqual(navigatedTo, '/stage_01_build_solution_planner_01b/code.html?matter=MAT-20261226-001');

// 2b. Stage route with both matter and tenant preserves both query params
navigatedTo = null;
tma.wireBackButton(activeTg, {
  pathname: '/stage_00_intake_router_canonical_json/code.html',
  search: '?matter=MAT-20261226-001&tenant=apex-field',
  assign: (u) => { navigatedTo = u; },
});
assert.strictEqual(backVisible, true);
backCb();
assert.strictEqual(navigatedTo, '/?matter=MAT-20261226-001&tenant=apex-field');

// 3. Stage 00 route without query returns to Operations Hub '/'
navigatedTo = null;
tma.wireBackButton(activeTg, { pathname: '/stage_00_intake_router_canonical_json/code.html', search: '', assign: (u) => { navigatedTo = u; } });
assert.strictEqual(backVisible, true);
backCb();
assert.strictEqual(navigatedTo, '/');

// 4. Operations Hub route '/' hides BackButton
tma.wireBackButton(activeTg, { pathname: '/', search: '', assign: () => {} });
assert.strictEqual(backVisible, false);

// 5. Computed tenant --fd-brand-bg / --fd-brand-primary tokens sync Telegram chrome & MainButton
let mainClicked = 0;
let mainCb = null;
let mainParams = null;
let mainVisible = false;
const brandCalls = [];
const mockActionEl = {
  hidden: false,
  disabled: false,
  textContent: 'Lock Constants & Route to 01',
  getAttribute: (k) => (k === 'data-tma-primary-action' ? 'Run Stage 00 Intake' : null),
  closest: () => null,
  click: () => { mainClicked += 1; },
};
const brandDoc = {
  documentElement: {
    style: { setProperty: () => {} },
    classList: { add: () => {} },
  },
  querySelectorAll: (sel) => (sel === '[data-tma-primary-action]' ? [mockActionEl] : []),
};
const brandWin = {
  getComputedStyle: () => ({
    getPropertyValue: (name) => {
      if (name === '--fd-brand-bg') return '#0B101B';
      if (name === '--fd-brand-primary') return '#F59E0B';
      return '';
    },
  }),
};
const brandTg = {
  initData: 'user=%7B%22id%22%3A1%7D',
  platform: 'ios',
  ready: () => {},
  expand: () => {},
  setHeaderColor: (c) => brandCalls.push('header:' + c),
  setBackgroundColor: (c) => brandCalls.push('bg:' + c),
  setBottomBarColor: (c) => brandCalls.push('bottom:' + c),
  BackButton: { show: () => {}, hide: () => {}, onClick: () => {}, offClick: () => {} },
  MainButton: {
    setParams: (p) => { mainParams = Object.assign({}, mainParams || {}, p); },
    show: () => { mainVisible = true; },
    hide: () => { mainVisible = false; },
    onClick: (fn) => { mainCb = fn; },
    offClick: () => { mainCb = null; },
  },
};
const brandRes = tma.init({
  webApp: brandTg,
  window: brandWin,
  document: brandDoc,
  location: { pathname: '/stage_00_intake_router_canonical_json/code.html', search: '?tenant=apex-field', assign: () => {} },
});
assert.strictEqual(brandRes.active, true);
assert.strictEqual(brandRes.bgColor, '#0B101B');
assert.strictEqual(brandRes.primaryColor, '#F59E0B');
assert.strictEqual(brandRes.mainButtonShown, true);
assert.deepStrictEqual(brandCalls, ['header:#0B101B', 'bg:#0B101B', 'bottom:#0B101B']);
assert.strictEqual(mainVisible, true);
assert.strictEqual(mainParams.text, 'Run Stage 00 Intake');
assert.strictEqual(mainParams.color, '#F59E0B');
assert.strictEqual(mainParams.text_color, '#0B0A10');
mainCb();
assert.strictEqual(mainClicked, 1);

console.log('OK: all flightdeck-tma.js assertions passed');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(TMA_BRIDGE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node TMA bridge check failed:\n{proc.stdout}\n{proc.stderr}"
