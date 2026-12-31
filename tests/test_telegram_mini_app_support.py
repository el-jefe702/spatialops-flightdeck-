"""Regression tests for Telegram Mini App framing, vendored SDK, bridge lifecycle, and responsive viewport support."""

from __future__ import annotations

import gzip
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
        assert "telegram-web-app.js" not in html, (
            f"{rel} must not load telegram-web-app.js synchronously; flightdeck-tma.js lazy-loads it on demand"
        )
        assert re.search(
            r'<script\s+src="/assets/flightdeck-tma\.js(?:\?v=\d+)?"\s+defer></script>',
            html,
        ), f"{rel} missing deferred flightdeck-tma.js bridge script"

    tma_bridge_src = TMA_BRIDGE_JS.read_text(encoding="utf-8")
    assert "/assets/vendor/telegram-web-app.js" in tma_bridge_src

    for page in STAGE_AND_COCKPIT_HTML:
        rel = page.relative_to(REPO_ROOT)
        html = page.read_text(encoding="utf-8")
        assert "min-h-[1024px]" not in html, f"{rel} still forces min-h-[1024px]"
        assert "min-h-[100dvh]" in html, f"{rel} missing min-h-[100dvh] shell wrapper"


def test_non_tma_html_asset_audit_cache_keys_and_nginx_gzip_level() -> None:
    non_tma_html = [
        DASHBOARD_DIR / "index.html",
        DASHBOARD_DIR / "pipeline.html",
        DASHBOARD_DIR / "branding.html",
        *sorted(DASHBOARD_DIR.glob("stage_*/code.html")),
    ]
    assert len(non_tma_html) == 10

    all_html = [*non_tma_html, DASHBOARD_DIR / "tma.html"]
    version_by_script: dict[str, set[str]] = {}

    for page in non_tma_html:
        rel = page.relative_to(REPO_ROOT)
        html = page.read_text(encoding="utf-8")
        assert "telegram-web-app.js" not in html, f"{rel} must not include synchronous telegram-web-app.js"
        if page.parent.name == "stage_02_build_doc_executor_02b":
            assert '<script src="/assets/flightdeck-stage02.js?v=3"></script>' in html, (
                f"{rel} must retain flightdeck-stage02.js?v=3"
            )
        else:
            assert "flightdeck-stage02.js" not in html, (
                f"{rel} must not load unused flightdeck-stage02.js"
            )

    tma_html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")
    assert '<script src="/assets/vendor/telegram-web-app.js" defer></script>' in tma_html
    assert "https://telegram.org/js/telegram-web-app.js" not in tma_html

    for page in all_html:
        rel = page.relative_to(REPO_ROOT)
        html = page.read_text(encoding="utf-8")
        for match in re.finditer(
            r'<script\s+src="/assets/(flightdeck-[a-z0-9-]+\.js)(\?v=\d+)?"',
            html,
        ):
            script_name, version = match.group(1), match.group(2) or ""
            assert version == "?v=3", f"{rel} script {script_name} has version {version!r}, expected '?v=3'"
            version_by_script.setdefault(script_name, set()).add(version)

    assert version_by_script, "Expected shared flightdeck-*.js script tags across HTML pages"
    for script_name, versions in version_by_script.items():
        assert versions == {"?v=3"}, f"{script_name} has mismatched cache versions: {versions}"

    # Verify both server blocks in nginx.conf configure gzip_comp_level 6;
    nginx_text = NGINX_CONF.read_text(encoding="utf-8")
    server_starts = [m.start() for m in re.finditer(r"(?m)^server\s*\{", nginx_text)]
    assert len(server_starts) >= 2, "Expected primary and tenant server blocks in nginx.conf"
    for idx, start in enumerate(server_starts):
        end = server_starts[idx + 1] if idx + 1 < len(server_starts) else len(nginx_text)
        block = nginx_text[start:end]
        assert "gzip on;" in block, f"server block #{idx + 1} missing gzip on;"
        assert "gzip_comp_level 6;" in block, f"server block #{idx + 1} missing gzip_comp_level 6;"

    # Verify compressed byte savings from removing synchronous SDK, trimming Stage 02, and gzip level 6
    tma_gz6 = len(gzip.compress(TMA_SDK_JS.read_bytes(), compresslevel=6))
    stage02_gz6 = len(gzip.compress((ASSETS_DIR / "flightdeck-stage02.js").read_bytes(), compresslevel=6))
    assert tma_gz6 >= 20_900, f"Expected telegram-web-app.js gz6 >= 20,900 bytes, got {tma_gz6}"
    assert stage02_gz6 >= 11_400, f"Expected flightdeck-stage02.js gz6 >= 11,400 bytes, got {stage02_gz6}"

    asset_files = sorted(list(ASSETS_DIR.rglob("*.js")) + list(ASSETS_DIR.rglob("*.css")))
    gz1_total = sum(len(gzip.compress(p.read_bytes(), compresslevel=1)) for p in asset_files)
    gz6_total = sum(len(gzip.compress(p.read_bytes(), compresslevel=6)) for p in asset_files)
    assert (gz1_total - gz6_total) >= 54_000, (
        f"Expected >= 54,000 bytes saved at gzip level 6 vs 1 across assets/, got {gz1_total - gz6_total}"
    )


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

// 6. Lazy-loader does NOT inject telegram-web-app.js in a standard desktop browser
function makeMockDoc() {
  const appended = [];
  return {
    appended,
    documentElement: {
      style: { setProperty: () => {} },
      classList: { add: () => {} },
    },
    head: {
      appendChild: (node) => { appended.push(node); return node; },
    },
    querySelector: (sel) => {
      return appended.find((n) => sel === 'script[src="' + n.src + '"]') || null;
    },
    createElement: (tag) => ({ tagName: tag.toUpperCase(), src: '', async: false, onload: null, onerror: null }),
  };
}

const desktopDoc = makeMockDoc();
const desktopWin = {
  location: { pathname: '/', search: '?matter=MAT-20261226-001', hash: '' },
  sessionStorage: { getItem: () => null },
};
assert.strictEqual(tma.hasTelegramHostSignal(desktopWin, desktopWin.location), false);
const desktopRes = tma.ensureTelegramSdkAndInit({ window: desktopWin, document: desktopDoc, location: desktopWin.location });
assert.strictEqual(desktopRes.active, false);
assert.strictEqual(desktopRes.sdkInjected, false);
assert.strictEqual(desktopDoc.appended.length, 0);

// 7. Lazy-loader injects /assets/vendor/telegram-web-app.js and runs initFlightDeckTMA() when location.hash has tgWebAppData
const hashDoc = makeMockDoc();
const hashCalls = [];
const hashWin = {
  location: { pathname: '/stage_02_build_doc_executor_02b/code.html', search: '?matter=MAT-20261226-001', hash: '#tgWebAppData=user%3D1&tgWebAppVersion=7.0' },
  sessionStorage: { getItem: () => null },
};
assert.strictEqual(tma.hasTelegramHostSignal(hashWin, hashWin.location), true);
const hashRes = tma.ensureTelegramSdkAndInit({ window: hashWin, document: hashDoc, location: hashWin.location });
assert.strictEqual(hashRes.sdkInjected, true);
assert.strictEqual(hashDoc.appended.length, 1);
assert.strictEqual(hashDoc.appended[0].src, '/assets/vendor/telegram-web-app.js');
// Simulate SDK script finishing load and populating window.Telegram.WebApp
hashWin.Telegram = {
  WebApp: {
    initData: 'user=%7B%22id%22%3A1%7D',
    platform: 'ios',
    ready: () => hashCalls.push('ready'),
    expand: () => hashCalls.push('expand'),
    setHeaderColor: () => {},
    setBackgroundColor: () => {},
    setBottomBarColor: () => {},
    BackButton: { show: () => hashCalls.push('back.show'), hide: () => {}, onClick: () => {}, offClick: () => {} },
  },
};
hashDoc.appended[0].onload();
assert.deepStrictEqual(hashCalls, ['ready', 'expand', 'back.show']);

// 8. Lazy-loader injects SDK and initializes when window.TelegramWebviewProxy exists
const proxyDoc = makeMockDoc();
const proxyCalls = [];
const proxyWin = {
  TelegramWebviewProxy: { postEvent: () => {} },
  location: { pathname: '/', search: '', hash: '' },
  sessionStorage: { getItem: () => null },
};
assert.strictEqual(tma.hasTelegramHostSignal(proxyWin, proxyWin.location), true);
const proxyRes = tma.ensureTelegramSdkAndInit({ window: proxyWin, document: proxyDoc, location: proxyWin.location });
assert.strictEqual(proxyRes.sdkInjected, true);
assert.strictEqual(proxyDoc.appended.length, 1);
assert.strictEqual(proxyDoc.appended[0].src, '/assets/vendor/telegram-web-app.js');
proxyWin.Telegram = {
  WebApp: {
    initData: 'user=%7B%22id%22%3A2%7D',
    platform: 'android',
    ready: () => proxyCalls.push('ready'),
    expand: () => proxyCalls.push('expand'),
    setHeaderColor: () => {},
    setBackgroundColor: () => {},
    setBottomBarColor: () => {},
    BackButton: { show: () => {}, hide: () => proxyCalls.push('back.hide'), onClick: () => {}, offClick: () => {} },
  },
};
proxyDoc.appended[0].onload();
assert.deepStrictEqual(proxyCalls, ['ready', 'expand', 'back.hide']);

// 9. Signal detection also recognizes location.search tgWebApp params and sessionStorage.__telegram__initParams
assert.strictEqual(
  tma.hasTelegramHostSignal({ location: { search: '?tgWebAppStartParam=MAT-20261226-001', hash: '' } }),
  true
);
assert.strictEqual(
  tma.hasTelegramHostSignal({
    location: { search: '', hash: '' },
    sessionStorage: { getItem: (k) => (k === '__telegram__initParams' ? '{"tgWebAppVersion":"7.0"}' : null) },
  }),
  true
);

console.log('OK: all flightdeck-tma.js assertions passed');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(TMA_BRIDGE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node TMA bridge check failed:\n{proc.stdout}\n{proc.stderr}"


def test_flightdeck_tma_root_to_tma_fallback_redirect() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    script = r"""
const assert = require('assert');
const tma = require(process.argv[1]);

function makeMockDoc() {
  const appended = [];
  return {
    appended,
    documentElement: {
      style: { setProperty: () => {} },
      classList: { add: () => {} },
    },
    head: { appendChild: (node) => { appended.push(node); return node; } },
    querySelector: () => null,
    createElement: (tag) => ({ tagName: tag.toUpperCase(), src: '', async: false, onload: null, onerror: null }),
  };
}

// 1. Root '/' with Telegram hash signal redirects via location.replace preserving query & hash
const replaced1 = [];
const doc1 = makeMockDoc();
const win1 = {
  location: {
    pathname: '/',
    search: '?matter=MAT-20261226-001&tenant=apex-field',
    hash: '#tgWebAppData=user%3D1&tgWebAppVersion=7.0',
    replace: (u) => replaced1.push(u),
  },
  sessionStorage: { getItem: () => null },
};
const res1 = tma.ensureTelegramSdkAndInit({ window: win1, document: doc1, location: win1.location });
assert.strictEqual(res1.redirected, true);
assert.strictEqual(res1.sdkInjected, false);
assert.deepStrictEqual(replaced1, ['/tma?matter=MAT-20261226-001&tenant=apex-field#tgWebAppData=user%3D1&tgWebAppVersion=7.0']);
assert.strictEqual(doc1.appended.length, 0);

// 2. '/index.html' with TelegramWebviewProxy redirects via location.replace preserving query & hash
const replaced2 = [];
const win2 = {
  TelegramWebviewProxy: { postEvent: () => {} },
  location: {
    pathname: '/index.html',
    search: '?matter=MAT-20261226-002',
    hash: '#inbox',
    replace: (u) => replaced2.push(u),
  },
  sessionStorage: { getItem: () => null },
};
const res2 = tma.ensureTelegramSdkAndInit({ window: win2, document: makeMockDoc(), location: win2.location });
assert.strictEqual(res2.redirected, true);
assert.deepStrictEqual(replaced2, ['/tma?matter=MAT-20261226-002#inbox']);

// 3. Active Telegram.WebApp on '/' redirects via init() without calling ready()
const replaced3 = [];
const tgCalls3 = [];
const activeTg3 = {
  initData: 'user=%7B%22id%22%3A9%7D',
  platform: 'ios',
  ready: () => tgCalls3.push('ready'),
  expand: () => tgCalls3.push('expand'),
};
const loc3 = {
  pathname: '/',
  search: '?tenant=spatialops',
  hash: '#top',
  replace: (u) => replaced3.push(u),
};
const res3 = tma.init({ webApp: activeTg3, location: loc3, document: makeMockDoc() });
assert.strictEqual(res3.redirected, true);
assert.deepStrictEqual(replaced3, ['/tma?tenant=spatialops#top']);
assert.deepStrictEqual(tgCalls3, []);

// 4. Explicit opt-out (?desktop=1 or ?desktop=true) stays on '/' and '/index.html'
const replaced4 = [];
const win4 = {
  TelegramWebviewProxy: { postEvent: () => {} },
  location: {
    pathname: '/',
    search: '?desktop=1&matter=MAT-20261226-001',
    hash: '#tgWebAppData=user%3D1',
    replace: (u) => replaced4.push(u),
  },
  sessionStorage: { getItem: () => null },
};
const doc4 = makeMockDoc();
const res4 = tma.ensureTelegramSdkAndInit({ window: win4, document: doc4, location: win4.location });
assert.strictEqual(Boolean(res4.redirected), false);
assert.deepStrictEqual(replaced4, []);
assert.strictEqual(res4.sdkInjected, true);

assert.strictEqual(
  tma.resolveRootToTmaRedirect(
    { TelegramWebviewProxy: {} },
    { pathname: '/index.html', search: '?desktop=true', hash: '' },
    null
  ),
  null
);

// 5. Normal desktop browser and standalone empty Telegram.WebApp stub stay on '/'
const replaced5 = [];
const desktopWin = {
  location: { pathname: '/', search: '?matter=MAT-1', hash: '', replace: (u) => replaced5.push(u) },
  sessionStorage: { getItem: () => null },
};
const res5 = tma.ensureTelegramSdkAndInit({ window: desktopWin, document: makeMockDoc(), location: desktopWin.location });
assert.strictEqual(Boolean(res5.redirected), false);
assert.deepStrictEqual(replaced5, []);

const stubWin = {
  Telegram: { WebApp: { initData: '', initDataUnsafe: {}, platform: 'unknown' } },
  location: { pathname: '/', search: '', hash: '', replace: (u) => replaced5.push(u) },
  sessionStorage: { getItem: () => null },
};
const resStub = tma.ensureTelegramSdkAndInit({ window: stubWin, document: makeMockDoc(), location: stubWin.location });
assert.strictEqual(Boolean(resStub.redirected), false);
assert.strictEqual(resStub.active, false);
assert.deepStrictEqual(replaced5, []);

// 6. Non-root routes ('/tma', stage routes) never redirect
assert.strictEqual(
  tma.resolveRootToTmaRedirect(
    { TelegramWebviewProxy: {} },
    { pathname: '/tma', search: '?matter=MAT-1', hash: '#tgWebAppData=1' },
    null
  ),
  null
);
assert.strictEqual(
  tma.resolveRootToTmaRedirect(
    { TelegramWebviewProxy: {} },
    { pathname: '/stage_00_intake_router_canonical_json/code.html', search: '', hash: '' },
    null
  ),
  null
);

console.log('OK: all root-to-/tma fallback redirect assertions passed');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(TMA_BRIDGE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node TMA redirect test failed:\n{proc.stdout}\n{proc.stderr}"


def test_tma_html_defers_vendored_sdk_with_no_sync_or_external_scripts() -> None:
    """Regression test: tma.html must have zero synchronous scripts, zero telegram.org CDN tags,
    and load /assets/vendor/telegram-web-app.js with defer before all flightdeck-*.js scripts."""
    tma_html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")

    assert "https://telegram.org/js/telegram-web-app.js" not in tma_html, (
        "tma.html must not reference external https://telegram.org/js/telegram-web-app.js"
    )

    script_tags = re.findall(r"<script\b[^>]*>", tma_html, flags=re.IGNORECASE)
    assert script_tags, "tma.html must declare deferred application scripts"

    for tag in script_tags:
        assert re.search(r"\bsrc=", tag, flags=re.IGNORECASE), (
            f"tma.html must not contain inline synchronous <script> tag: {tag}"
        )
        assert re.search(r"\bdefer\b", tag, flags=re.IGNORECASE), (
            f"tma.html must not contain synchronous <script> tag without defer: {tag}"
        )

    sdk_match = re.search(
        r'<script\s+src="/assets/vendor/telegram-web-app\.js"\s+defer\s*></script>',
        tma_html,
    )
    assert sdk_match is not None, (
        "tma.html must load /assets/vendor/telegram-web-app.js with defer"
    )

    for app_script in (
        "/assets/flightdeck-tma.js?v=3",
        "/assets/flightdeck-core.js?v=3",
        "/assets/flightdeck-branding.js?v=3",
        "/assets/flightdeck-tma-app.js?v=3",
    ):
        app_match = re.search(
            rf'<script\s+src="{re.escape(app_script)}"\s+defer\s*></script>',
            tma_html,
        )
        assert app_match is not None, f"tma.html missing deferred script {app_script}"
        assert sdk_match.start() < app_match.start(), (
            f"Deferred vendored Telegram SDK must appear before {app_script} in tma.html"
        )


def test_sw_match_navigation_fallback_checks_tma_and_tma_html() -> None:
    """Verify sw.js matchNavigationFallback checks both /tma and /tma.html for /tma, /tma/, and /tma.html."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    sw_path = DASHBOARD_DIR / "sw.js"
    script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const swCode = fs.readFileSync(process.argv[1], 'utf8');

async function runCase(initialEntries) {
  const store = new Map(Object.entries(initialEntries));
  const cacheObj = {
    async match(req, opts) {
      const raw = typeof req === 'string' ? req : req.url;
      const u = raw.startsWith('http') ? new URL(raw) : new URL(raw, 'https://flightdeck.spatialops.llc');
      const fullKey = u.pathname + u.search;
      if (store.has(fullKey)) return store.get(fullKey);
      if (opts && opts.ignoreSearch && store.has(u.pathname)) return store.get(u.pathname);
      return undefined;
    },
  };
  const listeners = {};
  const sandbox = {
    URL, Promise, Array, Object, String, Set, Map,
    self: {
      location: { origin: 'https://flightdeck.spatialops.llc' },
      addEventListener: (ev, fn) => { listeners[ev] = fn; },
    },
    caches: {
      open: async () => cacheObj,
    },
  };
  vm.runInNewContext(swCode, sandbox);
  const results = {};
  for (const path of ['/tma', '/tma/', '/tma.html', '/tma?matter=MAT-1', '/tma.html?matter=MAT-1']) {
    const req = { url: 'https://flightdeck.spatialops.llc' + path, method: 'GET', mode: 'navigate' };
    const u = new URL(req.url);
    results[path] = await sandbox.matchNavigationFallback(req, u);
  }
  return results;
}

(async () => {
  // 1. Only /tma cached (runtime navigation cache)
  const fromTma = await runCase({ '/tma': 'cached:/tma' });
  for (const [k, v] of Object.entries(fromTma)) {
    assert.strictEqual(v, 'cached:/tma', `Expected /tma hit for ${k}, got ${v}`);
  }

  // 2. Only /tma.html cached (precache or /tma.html visit)
  const fromTmaHtml = await runCase({ '/tma.html': 'cached:/tma.html' });
  for (const [k, v] of Object.entries(fromTmaHtml)) {
    assert.strictEqual(v, 'cached:/tma.html', `Expected /tma.html hit for ${k}, got ${v}`);
  }

  // 3. Neither cached -> returns undefined so fetch handler serves neutral 503 offline page
  const fromEmpty = await runCase({});
  for (const [k, v] of Object.entries(fromEmpty)) {
    assert.strictEqual(v, undefined, `Expected undefined for ${k}, got ${v}`);
  }

  console.log('OK: sw.js matchNavigationFallback TMA assertions passed');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(sw_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node SW fallback test failed:\n{proc.stdout}\n{proc.stderr}"


def test_tma_desktop_opt_out_links_and_start_param_boot_routing() -> None:
    """Verify desktop opt-out links include desktop=1 (preventing redirect loops) and initTmaApp routes start_param deep links."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    tma_html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")
    assert 'id="tma-btn-open-desktop" href="/?desktop=1"' in tma_html
    assert 'id="tma-btn-status-desktop" href="/?desktop=1"' in tma_html

    tma_app_js = ASSETS_DIR / "flightdeck-tma-app.js"
    core_js = ASSETS_DIR / "flightdeck-core.js"
    script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const tma = require(process.argv[1]);
const coreSrc = fs.readFileSync(process.argv[2], 'utf8');
const appSrc = fs.readFileSync(process.argv[3], 'utf8');

function runBootCase({ search = '', hash = '', startParam = '' }) {
  const byId = {};
  const makeEl = (tag, id) => {
    const el = {
      tagName: tag.toUpperCase(),
      id: id || '',
      href: '/?desktop=1',
      hidden: false,
      textContent: '',
      value: '',
      dataset: {},
      children: [],
      style: { setProperty: () => {} },
      classList: {
        _set: new Set(),
        add(c) { this._set.add(c); },
        remove(c) { this._set.delete(c); },
        toggle(c, f) { if (f === undefined ? !this._set.has(c) : f) this._set.add(c); else this._set.delete(c); },
        contains(c) { return this._set.has(c); },
      },
      appendChild(c) { this.children.push(c); return c; },
      addEventListener() {},
      setAttribute() {},
      removeAttribute() {},
      querySelectorAll() { return []; },
      querySelector() { return null; },
    };
    if (id) byId[id] = el;
    return el;
  };

  makeEl('a', 'tma-btn-open-desktop');
  makeEl('a', 'tma-btn-status-desktop');
  makeEl('a', 'tma-btn-open-branding');
  makeEl('a', 'tma-btn-open-stage-window');
  makeEl('span', 'tma-header-matter');
  makeEl('section', 'tma-view-home');
  makeEl('section', 'tma-view-pipeline');
  makeEl('section', 'tma-view-intake');
  makeEl('section', 'tma-view-status');

  const loc = { pathname: '/tma', search, hash, origin: 'https://flightdeck.spatialops.llc' };
  const tg = {
    initData: 'user=%7B%22id%22%3A7%7D',
    initDataUnsafe: startParam ? { user: { id: 7 }, start_param: startParam } : { user: { id: 7 } },
    platform: 'ios',
    colorScheme: 'dark',
    ready() {},
    expand() {},
    onEvent() {},
    BackButton: { show() {}, hide() {}, onClick() {} },
    MainButton: { setText() {}, show() {}, onClick() {}, setParams() {} },
  };
  const doc = {
    readyState: 'complete',
    documentElement: makeEl('html'),
    body: Object.assign(makeEl('body'), { getAttribute: (k) => (k === 'data-tma-app' ? 'true' : null) }),
    getElementById: (id) => byId[id] || null,
    createElement: (tag) => makeEl(tag),
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener: () => {},
  };
  const win = {
    location: loc,
    document: doc,
    history: { replaceState: () => {} },
    Telegram: { WebApp: tg },
    FlightDeckTMA: tma,
    URLSearchParams,
    URL,
    Promise,
    Set,
    Map,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Math,
    Date,
    RegExp,
    JSON,
    encodeURIComponent,
    decodeURIComponent,
    setTimeout,
    clearTimeout,
    console,
    addEventListener: () => {},
    fetch: async () => ({ ok: true, status: 200, text: async () => '{}', json: async () => ({}) }),
  };
  win.window = win;
  win.globalThis = win;
  win.self = win;

  const ctx = vm.createContext(win);
  vm.runInContext(coreSrc, ctx, { filename: 'flightdeck-core.js' });
  vm.runInContext(appSrc, ctx, { filename: 'flightdeck-tma-app.js' });

  return {
    state: win.FlightDeckTmaApp.state,
    openDesktopHref: byId['tma-btn-open-desktop'].href,
    statusDesktopHref: byId['tma-btn-status-desktop'].href,
  };
}

// 1. start_param opens target matter in pipeline view & desktop links include desktop=1 + matter_id
const r1 = runBootCase({ startParam: 'MAT-20260410-002' });
assert.strictEqual(r1.state.activeMatterId, 'MAT-20260410-002');
assert.strictEqual(r1.state.view, 'pipeline');
assert.ok(r1.openDesktopHref.includes('desktop=1'), 'open-desktop missing desktop=1: ' + r1.openDesktopHref);
assert.ok(r1.openDesktopHref.includes('MAT-20260410-002'), 'open-desktop missing matter_id: ' + r1.openDesktopHref);
assert.ok(r1.statusDesktopHref.includes('desktop=1'), 'status-desktop missing desktop=1: ' + r1.statusDesktopHref);
assert.ok(r1.statusDesktopHref.includes('MAT-20260410-002'), 'status-desktop missing matter_id: ' + r1.statusDesktopHref);

// Verify resolveRootToTmaRedirect returns null for both desktop links inside Telegram WebView
for (const href of [r1.openDesktopHref, r1.statusDesktopHref]) {
  const u = new URL(href, 'https://flightdeck.spatialops.llc');
  const redir = tma.resolveRootToTmaRedirect(
    { TelegramWebviewProxy: {} },
    { pathname: u.pathname, search: u.search, hash: u.hash },
    null
  );
  assert.strictEqual(redir, null, 'Expected null redirect for desktop opt-out link: ' + href);
}

// 2. ?tgWebAppStartParam in query resolves matter and opens pipeline view
const r2 = runBootCase({ search: '?tgWebAppStartParam=MAT-20261226-001' });
assert.strictEqual(r2.state.activeMatterId, 'MAT-20261226-001');
assert.strictEqual(r2.state.view, 'pipeline');

// 3. #tgWebAppStartParam with __stage suffix resolves both matter and stage
const r3 = runBootCase({ hash: '#tgWebAppStartParam=MAT-20261226-001__02c' });
assert.strictEqual(r3.state.activeMatterId, 'MAT-20261226-001');
assert.strictEqual(r3.state.selectedStage, '02c');
assert.strictEqual(r3.state.view, 'pipeline');

// 4. Explicit ?view=status&matter=MAT-20260410-001 takes precedence over start_param
const r4 = runBootCase({ search: '?view=status&matter=MAT-20260410-001', startParam: 'MAT-20260410-002' });
assert.strictEqual(r4.state.activeMatterId, 'MAT-20260410-001');
assert.strictEqual(r4.state.view, 'status');

// 5. Invalid start_param falls back cleanly to home view with no active matter
const r5 = runBootCase({ startParam: '../etc/passwd' });
assert.strictEqual(r5.state.activeMatterId, '');
assert.strictEqual(r5.state.view, 'home');
assert.strictEqual(r5.openDesktopHref, '/?desktop=1');
assert.strictEqual(r5.statusDesktopHref, '/?desktop=1');

console.log('OK: desktop opt-out links and start_param deep-link assertions passed');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(TMA_BRIDGE_JS), str(core_js), str(tma_app_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node deep-link test failed:\n{proc.stdout}\n{proc.stderr}"
