"""Regression tests for SW precache completeness, tenant brand network-first caching,
tenant boot hydration, scoped outbox/sync keys, clearTenantState purge, queued X-Tenant-Slug,
4xx/409 replay notifications, skipOfflineQueue ephemeral POSTs, and TMA apiFetch routing."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
SW_PATH = DASHBOARD_DIR / "sw.js"
NODE_BIN = shutil.which("node")

for _p in (str(REPO_ROOT), str(REPO_ROOT / "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import brand_publisher  # noqa: E402


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    res = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


_MOCK_IDB_JS = """
function createMockIndexedDB() {
  const databases = new Map();
  function makeReq() {
    const req = { result: undefined, error: null, onsuccess: null, onerror: null, onupgradeneeded: null };
    req._succeed = (val) => {
      req.result = val;
      Promise.resolve().then(() => { if (typeof req.onsuccess === 'function') req.onsuccess({ target: req }); });
    };
    return req;
  }
  return {
    _databases: databases,
    open(name) {
      const req = makeReq();
      Promise.resolve().then(() => {
        let db = databases.get(name);
        let isNew = false;
        if (!db) {
          isNew = true;
          const stores = new Map();
          db = {
            name,
            _stores: stores,
            objectStoreNames: { contains: (s) => stores.has(s) },
            createObjectStore(s) {
              const map = new Map();
              map._seq = 0;
              stores.set(s, map);
              return map;
            },
            transaction(s) {
              const storeMap = stores.get(s) || new Map();
              const tx = {
                oncomplete: null,
                onerror: null,
                onabort: null,
                objectStore() {
                  return {
                    add(val) {
                      const r = makeReq();
                      storeMap._seq = (storeMap._seq || 0) + 1;
                      const id = storeMap._seq;
                      const rec = Object.assign({}, val, { id });
                      storeMap.set(id, rec);
                      r._succeed(id);
                      Promise.resolve().then(() => { if (typeof tx.oncomplete === 'function') tx.oncomplete(); });
                      return r;
                    },
                    getAll() {
                      const r = makeReq();
                      r._succeed(Array.from(storeMap.values()));
                      return r;
                    },
                    delete(id) {
                      const r = makeReq();
                      storeMap.delete(id);
                      r._succeed(undefined);
                      Promise.resolve().then(() => { if (typeof tx.oncomplete === 'function') tx.oncomplete(); });
                      return r;
                    },
                    clear() {
                      const r = makeReq();
                      storeMap.clear();
                      r._succeed(undefined);
                      Promise.resolve().then(() => { if (typeof tx.oncomplete === 'function') tx.oncomplete(); });
                      return r;
                    },
                    count() {
                      const r = makeReq();
                      r._succeed(storeMap.size);
                      return r;
                    }
                  };
                }
              };
              return tx;
            },
            close() {}
          };
          databases.set(name, db);
        }
        req.result = db;
        if (isNew && typeof req.onupgradeneeded === 'function') {
          req.onupgradeneeded({ target: req });
        }
        if (typeof req.onsuccess === 'function') {
          req.onsuccess({ target: req });
        }
      });
      return req;
    },
    deleteDatabase(name) {
      const req = makeReq();
      databases.delete(name);
      req._succeed(undefined);
      return req;
    }
  };
}
"""


def test_sw_precache_includes_all_html_assets_and_bumps_cache_version_to_v2() -> None:
    sw_src = SW_PATH.read_text(encoding="utf-8")
    assert "const CACHE_VERSION = 'v7';" in sw_src

    match = re.search(r"const\s+PRECACHE_URLS\s*=\s*\[(.*?)\];", sw_src, re.DOTALL)
    assert match is not None
    precache_set = set(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))
    precache_paths = {urllib.parse.urlsplit(u).path for u in precache_set}

    # Core shell & tenant brand assets are eagerly precached
    for core_asset in (
        "/",
        "/assets/flightdeck-core.js?v=3",
        "/assets/flightdeck-shell.js?v=3",
        "/assets/flightdeck-actions.js?v=3",
        "/assets/flightdeck-upload.js?v=3",
        "/brand.css",
        "/site.webmanifest",
        "/favicon.svg",
    ):
        assert core_asset in precache_set, f"{core_asset} missing from PRECACHE_URLS"

    # Secondary branding assets are not eagerly precached; they exist on disk and are cached at runtime via /assets/
    assert "pathname.startsWith('/assets/')" in sw_src
    for runtime_asset in (
        "/assets/flightdeck-branding.js",
        "/assets/flightdeck-branding-ui.js",
        "/assets/flightdeck-branding.css",
    ):
        assert runtime_asset not in precache_paths, f"{runtime_asset} should be runtime-cached, not eagerly precached"
        assert (DASHBOARD_DIR / runtime_asset.lstrip("/")).is_file(), f"{runtime_asset} missing from disk"

    # Tenant icon paths are not eagerly precached; they remain on disk and are classified as network-first tenant brand assets
    tenant_icon_paths = ("/favicon.ico", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png")
    for icon_path in tenant_icon_paths:
        assert icon_path not in precache_set and icon_path not in precache_paths, (
            f"{icon_path} should be network-first tenant brand asset, not eagerly precached"
        )
        assert (DASHBOARD_DIR / icon_path.lstrip("/")).is_file(), f"{icon_path} missing from disk"
    tenant_brand_match = re.search(r"const\s+TENANT_BRAND_PATHS\s*=\s*new\s+Set\(\[(.*?)\]\);", sw_src, re.DOTALL)
    assert tenant_brand_match is not None
    tenant_brand_set = set(re.findall(r"['\"]([^'\"]+)['\"]", tenant_brand_match.group(1)))
    for expected_brand_path in ("/brand.json", "/brand.css", "/site.webmanifest", "/favicon.svg", *tenant_icon_paths):
        assert expected_brand_path in tenant_brand_set, (
            f"{expected_brand_path} missing from TENANT_BRAND_PATHS"
        )
    root_static_match = re.search(r"const\s+ROOT_STATIC_PATHS\s*=\s*new\s+Set\(\[(.*?)\]\);", sw_src, re.DOTALL)
    assert root_static_match is not None
    root_static_set = set(re.findall(r"['\"]([^'\"]+)['\"]", root_static_match.group(1)))
    for icon_path in tenant_icon_paths:
        assert icon_path not in root_static_set, f"{icon_path} must not be in ROOT_STATIC_PATHS"
    assert "if (isTenantBrandPath(pathname))" in sw_src
    assert "ROOT_STATIC_PATHS.has(pathname)" in sw_src
    assert "pathname.endsWith('.ico')" in sw_src

    # Every local href/src referenced across all HTML pages must exist on disk and be covered by precache or runtime cache
    html_pages = [
        *sorted(DASHBOARD_DIR.glob("*.html")),
        *sorted(DASHBOARD_DIR.glob("stage_*/code.html")),
    ]
    missing: list[str] = []
    for page in html_pages:
        refs = re.findall(r'(?:href|src)=["\'](/[^"\'#?]*)', page.read_text(encoding="utf-8"))
        for ref in refs:
            if (
                ref in ("/", "/tma")
                or ref.startswith("/api/")
                or re.match(r"^/assets/brand/(?:spatialops|slcreations|defiant-fungi)-", ref, re.IGNORECASE)
            ):
                continue
            target = (DASHBOARD_DIR / ref.lstrip("/")).resolve()
            is_runtime_covered = (
                ref in precache_paths
                or ref.startswith("/assets/")
                or ref.endswith((".html", ".woff2", ".css", ".js", ".svg", ".png", ".ico", ".webmanifest"))
            )
            if not target.is_file() or not is_runtime_covered:
                missing.append(f"{page.name}:{ref}")
    assert missing == [], f"HTML-referenced assets missing or uncovered by SW caching: {missing}"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_sw_serves_tenant_brand_assets_network_first_with_offline_fallback() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');

const swCode = fs.readFileSync({json.dumps(str(SW_PATH))}, 'utf8');
const cacheStorage = new Map();
cacheStorage.set('flightdeck-static-v1', new Map([['/old', {{ status: 200, body: 'v1' }}]]));
cacheStorage.set('flightdeck-static-v2', new Map([['/old-v2', {{ status: 200, body: 'v2' }}]]));
cacheStorage.set('flightdeck-static-v3', new Map([['/old-v3', {{ status: 200, body: 'v3' }}]]));
cacheStorage.set('flightdeck-static-v4', new Map([['/old-v4', {{ status: 200, body: 'v4' }}]]));
cacheStorage.set('flightdeck-static-v5', new Map([['/old-v5', {{ status: 200, body: 'v5' }}]]));
cacheStorage.set('flightdeck-static-v6', new Map([['/old-v6', {{ status: 200, body: 'v6' }}]]));

function makeCacheObj(name) {{
  if (!cacheStorage.has(name)) cacheStorage.set(name, new Map());
  const store = cacheStorage.get(name);
  return {{
    async put(req, resp) {{
      const key = typeof req === 'string' ? req : req.url;
      const pathname = key.startsWith('http') ? new URL(key).pathname + new URL(key).search : key;
      store.set(pathname, resp);
    }},
    async match(req, opts) {{
      const key = typeof req === 'string' ? req : req.url;
      const u = key.startsWith('http') ? new URL(key) : new URL(key, 'http://localhost');
      const exactKey = u.pathname + u.search;
      if (store.has(exactKey)) return store.get(exactKey);
      if (opts && opts.ignoreSearch && store.has(u.pathname)) return store.get(u.pathname);
      return undefined;
    }},
    async keys() {{
      return Array.from(store.keys()).map((k) => ({{ url: 'http://localhost' + k }}));
    }},
    async delete(req) {{
      const key = typeof req === 'string' ? req : req.url;
      const u = key.startsWith('http') ? new URL(key) : new URL(key, 'http://localhost');
      return store.delete(u.pathname + u.search) || store.delete(u.pathname);
    }}
  }};
}}

let networkOnline = true;
let versionTag = 'v1-brand';
const listeners = {{}};
const swSandbox = {{
  URL, Promise, Array, Object, String, Set,
  Request: function(url, opts) {{
    this.url = url.startsWith('http') ? url : ('http://localhost' + url);
    this.method = (opts && opts.method) || 'GET';
    this.mode = (opts && opts.mode) || 'cors';
  }},
  fetch: async (req) => {{
    const rawUrl = typeof req === 'string' ? req : req.url;
    const u = rawUrl.startsWith('http') ? new URL(rawUrl) : new URL(rawUrl, 'http://localhost');
    if (!networkOnline) throw new Error('offline');
    const body = versionTag + ':' + u.pathname;
    return {{
      ok: true,
      status: 200,
      type: 'basic',
      body,
      clone() {{ return {{ ok: true, status: 200, type: 'basic', body }}; }}
    }};
  }},
  caches: {{
    async open(name) {{ return makeCacheObj(name); }},
    async keys() {{ return Array.from(cacheStorage.keys()); }},
    async delete(name) {{ return cacheStorage.delete(name); }}
  }},
  self: {{
    location: {{ origin: 'http://localhost' }},
    addEventListener(evt, fn) {{ listeners[evt] = fn; }},
    async skipWaiting() {{}},
    clients: {{ async claim() {{}} }}
  }}
}};

vm.createContext(swSandbox);
vm.runInContext(swCode, swSandbox);

(async () => {{
  let p;
  listeners.install({{ waitUntil(x) {{ p = x; }} }});
  await p;
  listeners.activate({{ waitUntil(x) {{ p = x; }} }});
  await p;

  // Update brand on server -> online fetch MUST return fresh v2-brand (not stale cache-first)
  versionTag = 'v2-brand';
  const tenantIconPaths = ['/favicon.ico', '/apple-touch-icon.png', '/icon-192.png', '/icon-512.png'];
  const brandPaths = [
    '/brand.json',
    '/brand.css',
    '/site.webmanifest',
    '/favicon.svg',
    ...tenantIconPaths,
    '/brand/logo.svg',
    '/brand/mark.png'
  ];
  const onlineResults = {{}};
  for (const path of brandPaths) {{
    let rp;
    let wp;
    listeners.fetch({{
      request: {{ method: 'GET', url: 'http://localhost' + path, mode: 'cors' }},
      respondWith(x) {{ rp = x; }},
      waitUntil(x) {{ wp = x; }}
    }});
    const resp = await rp;
    if (wp) await wp;
    onlineResults[path] = resp.body;
  }}

  // Update brand again -> /brand/* and tenant icons MUST still fetch fresh v3-brand Network-First (never Cache-First)
  versionTag = 'v3-brand';
  const refreshedPaths = ['/brand/logo.svg', ...tenantIconPaths];
  const refreshedResults = {{}};
  for (const path of refreshedPaths) {{
    let rp;
    let wp;
    listeners.fetch({{
      request: {{ method: 'GET', url: 'http://localhost' + path, mode: 'cors' }},
      respondWith(x) {{ rp = x; }},
      waitUntil(x) {{ wp = x; }}
    }});
    const resp = await rp;
    if (wp) await wp;
    refreshedResults[path] = resp.body;
  }}
  const refreshedBrandLogo = refreshedResults['/brand/logo.svg'];

  // Go offline -> MUST fall back to updated cached brand assets
  networkOnline = false;
  const offlineResults = {{}};
  for (const path of brandPaths) {{
    let rp;
    listeners.fetch({{
      request: {{ method: 'GET', url: 'http://localhost' + path, mode: 'cors' }},
      respondWith(x) {{ rp = x; }}
    }});
    const resp = await rp;
    offlineResults[path] = resp.body;
  }}

  // Verify /brand/* and tenant icons are excluded from isStaticAsset() while /assets/* remains Cache-First
  const brandIsStatic = swSandbox.isStaticAsset(new URL('http://localhost/brand/mark.png'));
  const iconIsStatic = {{}};
  const iconIsBrand = {{}};
  for (const path of tenantIconPaths) {{
    iconIsStatic[path] = swSandbox.isStaticAsset(new URL('http://localhost' + path));
    iconIsBrand[path] = swSandbox.isTenantBrandPath(path);
  }}
  const assetIsStatic = swSandbox.isStaticAsset(new URL('http://localhost/assets/flightdeck-core.js'));

  // Dispatch CLEAR_TENANT_CACHE message -> must evict all TENANT_BRAND_PATHS and /brand/* while preserving app shell
  let mp;
  listeners.message({{
    data: {{ type: 'CLEAR_TENANT_CACHE', tenantId: 'tenant-a' }},
    waitUntil(x) {{ mp = x; }}
  }});
  await mp;
  const v7KeysAfterPurge = Array.from(cacheStorage.get('flightdeck-static-v7').keys()).sort();

  process.stdout.write(JSON.stringify({{
    oldV1Deleted: !cacheStorage.has('flightdeck-static-v1'),
    oldV2Deleted: !cacheStorage.has('flightdeck-static-v2'),
    oldV3Deleted: !cacheStorage.has('flightdeck-static-v3'),
    oldV4Deleted: !cacheStorage.has('flightdeck-static-v4'),
    oldV5Deleted: !cacheStorage.has('flightdeck-static-v5'),
    oldV6Deleted: !cacheStorage.has('flightdeck-static-v6'),
    hasV7Cache: cacheStorage.has('flightdeck-static-v7'),
    onlineResults,
    refreshedBrandLogo,
    refreshedResults,
    offlineResults,
    brandIsStatic,
    iconIsStatic,
    iconIsBrand,
    assetIsStatic,
    v7KeysAfterPurge
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    tenant_icon_paths = ("/favicon.ico", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png")
    all_brand_paths = (
        "/brand.json",
        "/brand.css",
        "/site.webmanifest",
        "/favicon.svg",
        *tenant_icon_paths,
        "/brand/logo.svg",
        "/brand/mark.png",
    )
    assert out["oldV1Deleted"] is True
    assert out["oldV2Deleted"] is True
    assert out["oldV3Deleted"] is True
    assert out["oldV4Deleted"] is True
    assert out["oldV5Deleted"] is True
    assert out["oldV6Deleted"] is True
    assert out["hasV7Cache"] is True
    assert out["brandIsStatic"] is False
    for path in tenant_icon_paths:
        assert out["iconIsStatic"][path] is False, f"isStaticAsset({path}) must return False"
        assert out["iconIsBrand"][path] is True, f"isTenantBrandPath({path}) must return True"
    assert out["assetIsStatic"] is True
    assert out["refreshedBrandLogo"] == "v3-brand:/brand/logo.svg"
    for path in tenant_icon_paths:
        assert out["refreshedResults"][path] == f"v3-brand:{path}"
    for path in all_brand_paths:
        assert out["onlineResults"][path] == f"v2-brand:{path}"
    assert out["offlineResults"]["/brand/logo.svg"] == "v3-brand:/brand/logo.svg"
    for path in tenant_icon_paths:
        assert out["offlineResults"][path] == f"v3-brand:{path}"
    for path in ("/brand.json", "/brand.css", "/site.webmanifest", "/favicon.svg", "/brand/mark.png"):
        assert out["offlineResults"][path] == f"v2-brand:{path}"
    for evicted in all_brand_paths:
        assert evicted not in out["v7KeysAfterPurge"], f"{evicted} should be purged on CLEAR_TENANT_CACHE"
    assert "/" in out["v7KeysAfterPurge"]
    assert "/assets/flightdeck-core.js?v=3" in out["v7KeysAfterPurge"]
    assert "/assets/flightdeck-actions.js?v=3" in out["v7KeysAfterPurge"]
    assert "/assets/flightdeck-upload.js?v=3" in out["v7KeysAfterPurge"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_sw_best_effort_brand_json_precache_and_parent_png_exclusion() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const swCode = fs.readFileSync({json.dumps(str(SW_PATH))}, 'utf8');

async function runInstall(brandJsonStatus) {{
  const cacheStorage = new Map();
  function makeCacheObj(name) {{
    if (!cacheStorage.has(name)) cacheStorage.set(name, new Map());
    const store = cacheStorage.get(name);
    return {{
      async addAll(urls) {{
        for (const u of urls) {{
          const resp = await sandbox.fetch(new sandbox.Request(u));
          if (!resp.ok) throw new Error('HTTP ' + resp.status + ' for ' + u);
          store.set(u, resp);
        }}
      }},
      async put(req, resp) {{
        const key = typeof req === 'string' ? req : req.url;
        const u = key.startsWith('http') ? new URL(key) : new URL(key, 'https://acme.fieldit.app');
        store.set(u.pathname + u.search, resp);
      }},
      async match(req) {{
        const key = typeof req === 'string' ? req : req.url;
        const u = key.startsWith('http') ? new URL(key) : new URL(key, 'https://acme.fieldit.app');
        return store.get(u.pathname + u.search);
      }}
    }};
  }}
  const listeners = {{}};
  const sandbox = {{
    URL, Promise, Array, Object, String, Set,
    Request: function(url, opts) {{
      this.url = url.startsWith('http') ? url : ('https://acme.fieldit.app' + url);
      this.method = (opts && opts.method) || 'GET';
      this.mode = (opts && opts.mode) || 'cors';
    }},
    fetch: async (req) => {{
      const rawUrl = typeof req === 'string' ? req : req.url;
      const u = rawUrl.startsWith('http') ? new URL(rawUrl) : new URL(rawUrl, 'https://acme.fieldit.app');
      if (u.pathname === '/brand.json' && brandJsonStatus !== 200) {{
        return {{ ok: false, status: brandJsonStatus, type: 'basic', body: 'not found', clone() {{ return this; }} }};
      }}
      return {{ ok: true, status: 200, type: 'basic', body: 'ok:' + u.pathname, clone() {{ return this; }} }};
    }},
    caches: {{
      async open(name) {{ return makeCacheObj(name); }},
      async keys() {{ return Array.from(cacheStorage.keys()); }},
      async delete(name) {{ return cacheStorage.delete(name); }}
    }},
    self: {{
      location: {{ origin: 'https://acme.fieldit.app' }},
      addEventListener(evt, fn) {{ listeners[evt] = fn; }},
      async skipWaiting() {{}},
      clients: {{ async claim() {{}} }}
    }},
    console: {{ warn() {{}}, log() {{}}, error() {{}} }}
  }};
  vm.createContext(sandbox);
  vm.runInContext(swCode, sandbox);
  let p;
  listeners.install({{ waitUntil(x) {{ p = x; }} }});
  await p;
  let parentPngIntercepted = false;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'https://acme.fieldit.app/assets/brand/spatialops-compass-icon.png', mode: 'no-cors' }},
    respondWith() {{ parentPngIntercepted = true; }}
  }});
  const cachedKeys = Array.from(cacheStorage.get('flightdeck-static-v7').keys());
  return {{
    hasBrandJson: cachedKeys.includes('/brand.json'),
    hasRoot: cachedKeys.includes('/'),
    parentPngIsStatic: sandbox.isStaticAsset(new URL('https://acme.fieldit.app/assets/brand/spatialops-compass-icon.png')),
    parentPngIntercepted
  }};
}}

(async () => {{
  const rootHost = await runInstall(404);
  const tenantHost = await runInstall(200);
  process.stdout.write(JSON.stringify({{ rootHost, tenantHost }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["rootHost"]["hasRoot"] is True
    assert out["rootHost"]["hasBrandJson"] is False
    assert out["tenantHost"]["hasRoot"] is True
    assert out["tenantHost"]["hasBrandJson"] is True
    assert out["tenantHost"]["parentPngIsStatic"] is False
    assert out["tenantHost"]["parentPngIntercepted"] is False


def test_brand_publisher_emits_data_tenant_id_alongside_data_tenant_slug() -> None:
    sample_brand = {
        "display_name": "Acme Field Networks",
        "tagline": "MANAGED RACK OPERATIONS",
        "background": "#0B132B",
    }
    html_out = brand_publisher.render_tenant_index_html(
        "acme-net",
        sample_brand,
        '<!DOCTYPE html><html lang="en"><head><meta name="theme-color" content="#000"/><title>T</title></head><body></body></html>',
    )
    assert 'data-tenant-id="acme-net"' in html_out
    assert 'data-tenant-slug="acme-net"' in html_out


def test_no_undefined_storage_key_references_and_ephemeral_skip_offline_queue() -> None:
    core_src = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    shell_src = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    actions_src = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    branding_ui_src = (ASSETS_DIR / "flightdeck-branding-ui.js").read_text(encoding="utf-8")
    lightbox_src = (ASSETS_DIR / "flightdeck-lightbox.js").read_text(encoding="utf-8")

    bare_storage_key = re.compile(r"\bSTORAGE_KEY\b")
    assert not bare_storage_key.findall(core_src), "flightdeck-core.js still references undefined STORAGE_KEY"
    assert not bare_storage_key.findall(shell_src), "flightdeck-shell.js still references undefined STORAGE_KEY"
    assert not bare_storage_key.findall(actions_src), "flightdeck-actions.js still references undefined STORAGE_KEY"

    assert branding_ui_src.count("skipOfflineQueue: true") >= 2
    assert "skipOfflineQueue: true" in lightbox_src


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_tenant_boot_hydration_scoped_outbox_clear_state_queued_headers_4xx_toast_and_tma() -> None:
    script = _MOCK_IDB_JS + f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function makeLocalStorage() {{
  const map = new Map();
  return {{
    _map: map,
    get length() {{ return map.size; }},
    key(i) {{ return Array.from(map.keys())[i] || null; }},
    getItem(k) {{ return map.has(k) ? map.get(k) : null; }},
    setItem(k, v) {{ map.set(String(k), String(v)); }},
    removeItem(k) {{ map.delete(String(k)); }}
  }};
}}

function makeSandbox(opts) {{
  const ls = makeLocalStorage();
  const ss = makeLocalStorage();
  const idb = createMockIndexedDB();
  const dispatched = [];
  const toasts = [];
  const docEl = {{ dataset: Object.assign({{}}, (opts && opts.dataset) || {{}}) }};
  const body = {{ appendChild() {{}}, children: [] }};
  const win = {{
    location: {{
      pathname: '/',
      search: '',
      hash: '',
      hostname: (opts && opts.hostname) || 'localhost',
      href: 'http://' + ((opts && opts.hostname) || 'localhost') + '/'
    }},
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: {{ onLine: opts && opts.onLine !== undefined ? opts.onLine : true }},
    addEventListener() {{}},
    dispatchEvent(evt) {{ dispatched.push(evt); }}
  }};
  const doc = {{
    readyState: 'complete',
    documentElement: docEl,
    body,
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    getElementById() {{ return null; }},
    createElement(tag) {{ return {{ tagName: tag, dataset: {{}}, classList: {{ add() {{}}, remove() {{}} }}, setAttribute() {{}}, appendChild() {{}} }}; }},
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
    document: doc,
    navigator: win.navigator,
    localStorage: ls,
    sessionStorage: ss,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: (opts && opts.fetch) || (async () => ({{ ok: true, status: 200, text: async () => '{{}}' }})),
    setTimeout, clearTimeout, Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent,
    URLSearchParams
  }};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox, {{ filename: 'flightdeck-core.js' }});
  // Override showToast to capture calls cleanly
  sandbox.showToast = (msg, tone, o) => {{ toasts.push({{ msg, tone, persist: Boolean(o && o.persist) }}); }};
  return {{ sandbox, win, ls, ss, idb, dispatched, toasts }};
}}

(async () => {{
  // 1. Tenant boot resolution from data-tenant-slug, subdomain hostname, and /api/auth/whoami
  const envSlug = makeSandbox({{ dataset: {{ tenantSlug: 'acme-slug' }} }});
  const tidFromSlug = envSlug.sandbox.getActiveTenantId();

  const envHost = makeSandbox({{ hostname: 'northwind.fieldit.app' }});
  const tidFromHost = envHost.sandbox.getActiveTenantId();

  const envWhoami = makeSandbox({{
    fetch: async (url) => {{
      if (url === '/api/auth/whoami') {{
        return {{ ok: true, status: 200, text: async () => JSON.stringify({{ tenant_id: 'whoami-tenant', role: 'operator' }}) }};
      }}
      return {{ ok: true, status: 200, text: async () => '{{}}' }};
    }}
  }});
  const tidFromWhoami = await envWhoami.sandbox.hydrateTenantOnBoot();

  // 2. Scoped outbox & sync meta + complete clearTenantState purge + clearAuthSession (no ReferenceError)
  const envIso = makeSandbox({{ dataset: {{ tenantId: 'tenant-a', tenantSlug: 'tenant-a' }}, onLine: false }});
  envIso.sandbox.writeOutboxMap({{ 'MAT-20261226-001': [{{ id: 1 }}] }});
  envIso.sandbox.writeSyncMetaMap({{ 'MAT-20261226-001': {{ updated_at: '2026-12-26T00:00:00Z' }} }});
  envIso.sandbox.saveLocalOnly({{ matter_id: 'MAT-20261226-001' }});
  envIso.ls.setItem('spatialops_flightdeck_draft_v1:MAT-20261226-001:00', 'draft1');
  envIso.ls.setItem('spatialops_flightdeck_draft_v1::MAT-20261226-001::00::scope', 'draft2');
  envIso.ls.setItem('spatialops_flightdeck_state_v1', '{{"legacy":true}}');

  // Switch to tenant-b and write separate outbox/sync meta
  envIso.sandbox.setActiveTenantId('tenant-b');
  const tenantBOutboxEmptyBefore = Object.keys(envIso.sandbox.readOutboxMap()).length === 0;
  envIso.sandbox.writeOutboxMap({{ 'MAT-20261226-002': [{{ id: 2 }}] }});
  envIso.sandbox.writeSyncMetaMap({{ 'MAT-20261226-002': {{ updated_at: '2026-12-26T01:00:00Z' }} }});

  // Queue an offline mutation for tenant-a -> check X-Tenant-Slug + Idempotency-Key + skipOfflineQueue
  envIso.sandbox.setActiveTenantId('tenant-a');
  const queuedRes = await envIso.sandbox.apiFetch('/api/state', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ matter_id: 'MAT-20261226-001' }})
  }});
  const skippedRes = await envIso.sandbox.apiFetch('/api/tenants/preview', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ slug: 'tenant-a' }}),
    skipOfflineQueue: true
  }});
  const queuedItems = await envIso.sandbox.readOfflineMutations('tenant-a');

  // Clear tenant-a via clearAuthSession() (must not throw ReferenceError on STORAGE_KEY)
  let clearAuthError = null;
  try {{
    envIso.sandbox.clearAuthSession();
  }} catch (e) {{
    clearAuthError = String(e);
  }}
  await new Promise(r => setTimeout(r, 20));
  const remainingKeysAfterClearA = Array.from(envIso.ls._map.keys()).sort();
  const pendingAfterClearA = await envIso.sandbox.getPendingMutationCount('tenant-a');

  // 3. Replay 409 & 422 -> preserves 409 in IndexedDB (conflicts=1, remaining=1), drops 422 with persistent toast + flightdeck:queue-dropped
  let onlineReplay = false;
  const envReplay = makeSandbox({{
    dataset: {{ tenantId: 'tenant-r', tenantSlug: 'tenant-r' }},
    onLine: false,
    fetch: async (url) => {{
      if (!onlineReplay) throw new Error('offline');
      if (url === '/api/conflict-test') return {{ ok: false, status: 409, text: async () => '{{"error":"conflict"}}' }};
      if (url === '/api/invalid-test') return {{ ok: false, status: 422, text: async () => '{{"error":"invalid"}}' }};
      return {{ ok: true, status: 200, text: async () => '{{}}' }};
    }}
  }});
  await envReplay.sandbox.apiFetch('/api/conflict-test', {{ method: 'POST', body: '{{}}' }});
  await envReplay.sandbox.apiFetch('/api/invalid-test', {{ method: 'POST', body: '{{}}' }});
  onlineReplay = true;
  envReplay.win.navigator.onLine = true;
  const replaySummary = await envReplay.sandbox.replayOfflineQueue('tenant-r');
  const dropEvents = envReplay.dispatched.filter(e => e && e.type === 'flightdeck:queue-dropped').map(e => e.detail);

  // 4. TMA routing through globalScope.apiFetch queues offline with X-Tenant-Slug & Idempotency-Key
  const envTma = makeSandbox({{ dataset: {{ tenantId: 'tma-tenant', tenantSlug: 'tma-tenant' }}, onLine: false }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-tma-app.js', 'utf8'), envTma.sandbox, {{ filename: 'flightdeck-tma-app.js' }});
  // Verify flightdeck-tma-app.js delegates to globalScope.apiFetch by testing tmaApiFetch via apiFetch spy
  let tmaApiFetchCalled = false;
  const origApiFetch = envTma.win.apiFetch;
  envTma.win.apiFetch = function(u, o) {{
    tmaApiFetchCalled = true;
    return origApiFetch(u, o);
  }};
  const tmaRes = await envTma.win.apiFetch('/api/matters', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ entity: 'FieldIT-WhiteLabel', nickname: 'Offline TMA WO' }})
  }});
  const tmaQueued = await envTma.sandbox.readOfflineMutations('tma-tenant');

  process.stdout.write(JSON.stringify({{
    tidFromSlug,
    tidFromHost,
    tidFromWhoami,
    tenantBOutboxEmptyBefore,
    queuedOk: Boolean(queuedRes && queuedRes.queued),
    skippedQueued: Boolean(skippedRes && skippedRes.queued),
    queuedCount: queuedItems.length,
    queuedHeaders: queuedItems[0] ? queuedItems[0].headers : {{}},
    clearAuthError,
    remainingKeysAfterClearA,
    pendingAfterClearA,
    replaySummary,
    replayToasts: envReplay.toasts,
    dropEvents,
    tmaApiFetchCalled,
    tmaQueuedOk: Boolean(tmaRes && tmaRes.queued),
    tmaQueuedHeaders: tmaQueued[0] ? tmaQueued[0].headers : {{}}
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["tidFromSlug"] == "acme-slug"
    assert out["tidFromHost"] == "northwind"
    assert out["tidFromWhoami"] == "whoami-tenant"
    assert out["tenantBOutboxEmptyBefore"] is True
    assert out["queuedOk"] is True
    assert out["skippedQueued"] is False
    assert out["queuedCount"] == 1
    assert out["queuedHeaders"].get("X-Tenant-Slug") == "tenant-a"
    assert out["queuedHeaders"].get("X-Tenant-Id") == "tenant-a"
    assert str(out["queuedHeaders"].get("Idempotency-Key", "")).startswith("fd-")
    assert out["clearAuthError"] is None
    # Tenant A keys, legacy key, and both draft prefixes are gone; tenant B outbox/sync_meta remain
    for key in out["remainingKeysAfterClearA"]:
        assert not key.startswith("spatialops_flightdeck_draft_v1:")
        assert not key.startswith("spatialops_flightdeck_draft_v1::")
        assert key != "flightdeck_state_v2:tenant-a"
        assert key != "spatialops_flightdeck_state_v1"
        assert key != "spatialops_flightdeck_outbox_v1:tenant-a"
        assert key != "spatialops_flightdeck_sync_meta_v1:tenant-a"
    assert "spatialops_flightdeck_outbox_v1:tenant-b" in out["remainingKeysAfterClearA"]
    assert "spatialops_flightdeck_sync_meta_v1:tenant-b" in out["remainingKeysAfterClearA"]
    assert out["pendingAfterClearA"] == 0

    assert out["replaySummary"]["conflicts"] == 1
    assert out["replaySummary"]["droppedClientError"] == 1
    assert out["replaySummary"]["remaining"] == 1
    assert len(out["replayToasts"]) == 2
    assert out["replayToasts"][0]["tone"] == "error"
    assert "conflict" in out["replayToasts"][0]["msg"].lower()
    assert out["replayToasts"][1]["tone"] == "error" and out["replayToasts"][1]["persist"] is True
    assert "422" in out["replayToasts"][1]["msg"] and "/api/invalid-test" in out["replayToasts"][1]["msg"]
    assert [e["status"] for e in out["dropEvents"]] == [422]

    assert out["tmaApiFetchCalled"] is True
    assert out["tmaQueuedOk"] is True
    assert out["tmaQueuedHeaders"].get("X-Tenant-Slug") == "tma-tenant"
    assert str(out["tmaQueuedHeaders"].get("Idempotency-Key", "")).startswith("fd-")


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_branding_storage_tenant_scoping_and_clear_tenant_state_sw_purge() -> None:
    script = _MOCK_IDB_JS + f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function makeLocalStorage() {{
  const map = new Map();
  return {{
    _map: map,
    get length() {{ return map.size; }},
    key(i) {{ return Array.from(map.keys())[i] || null; }},
    getItem(k) {{ return map.has(k) ? map.get(k) : null; }},
    setItem(k, v) {{ map.set(String(k), String(v)); }},
    removeItem(k) {{ map.delete(String(k)); }}
  }};
}}

function makeBrandingEnv(opts) {{
  const ls = (opts && opts.ls) || makeLocalStorage();
  const docEl = {{
    dataset: Object.assign({{}}, (opts && opts.dataset) || {{}}),
    style: {{ setProperty() {{}} }}
  }};
  const body = {{
    dataset: {{ brandingStudio: (opts && opts.brandingStudio) ? 'true' : '' }},
    style: {{}},
    appendChild() {{}}
  }};
  const win = {{
    location: {{
      search: (opts && opts.search) || '',
      hostname: (opts && opts.hostname) || 'localhost',
      reload() {{}}
    }},
    localStorage: ls
  }};
  const doc = {{
    readyState: 'complete',
    title: '',
    documentElement: docEl,
    head: {{ appendChild() {{}} }},
    body,
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    getElementById() {{ return null; }},
    createElement(tag) {{
      return {{
        tagName: tag,
        style: {{}},
        dataset: {{}},
        setAttribute() {{}},
        appendChild() {{}},
        addEventListener() {{}}
      }};
    }},
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
    document: doc,
    localStorage: ls,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: async () => ({{ ok: false, status: 404, json: async () => null }}),
    Promise, JSON, Object, Array, Number, String, Boolean, Math, RegExp, Error,
    encodeURIComponent, URLSearchParams
  }};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-branding.js', 'utf8'), sandbox, {{ filename: 'flightdeck-branding.js' }});
  return {{ sandbox, win, ls, doc }};
}}

function makeCoreEnv(opts) {{
  const ls = makeLocalStorage();
  const ss = makeLocalStorage();
  const idb = createMockIndexedDB();
  const swMessages = [];
  const nav = {{
    onLine: true
  }};
  if (opts && opts.withServiceWorker) {{
    nav.serviceWorker = {{
      controller: {{
        postMessage(msg) {{ swMessages.push(msg); }}
      }}
    }};
  }} else if (opts && opts.withNullController) {{
    nav.serviceWorker = {{ controller: null }};
  }}
  const docEl = {{ dataset: Object.assign({{}}, (opts && opts.dataset) || {{}}) }};
  const win = {{
    location: {{ pathname: '/', search: '', hash: '', hostname: 'localhost', href: 'http://localhost/' }},
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: nav,
    addEventListener() {{}},
    dispatchEvent() {{}}
  }};
  const doc = {{
    readyState: 'complete',
    documentElement: docEl,
    body: {{ appendChild() {{}}, children: [] }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    getElementById() {{ return null; }},
    createElement(tag) {{ return {{ tagName: tag, dataset: {{}}, classList: {{ add() {{}}, remove() {{}} }}, setAttribute() {{}}, appendChild() {{}} }}; }},
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
    document: doc,
    navigator: nav,
    localStorage: ls,
    sessionStorage: ss,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: async () => ({{ ok: true, status: 200, text: async () => '{{}}' }}),
    setTimeout, clearTimeout, Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent,
    URLSearchParams
  }};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox, {{ filename: 'flightdeck-core.js' }});
  return {{ sandbox, ls, swMessages }};
}}

(async () => {{
  // 1. Tenant-scoped draft storage in flightdeck-branding.js
  const sharedLs = makeLocalStorage();
  const bEnv = makeBrandingEnv({{ ls: sharedLs, brandingStudio: true }});
  const FB = bEnv.win.FlightDeckBranding;

  // No active slug and no draft.slug -> skip writing and return null
  const savedWithoutSlug = FB.saveLocalDraft({{ white_label: true, identity: {{ brand_name: 'Orphan' }} }});
  const loadedWithoutSlug = FB.loadLocalDraft();
  const hasUnscopedAfterOrphan = sharedLs._map.has('flightdeck_brand_draft_v1');

  // Save drafts for tenant-a and tenant-b using draft.slug / explicit slug
  const savedA = FB.saveLocalDraft({{ slug: 'tenant-a', white_label: true, identity: {{ brand_name: 'Tenant A' }} }});
  const savedB = FB.saveLocalDraft({{ slug: 'tenant-b', white_label: true, identity: {{ brand_name: 'Tenant B' }} }});

  // Load via explicit slug and via active tenant slug
  const loadedAExplicit = FB.loadLocalDraft('tenant-a');
  const loadedBExplicit = FB.loadLocalDraft('tenant-b');
  FB.setActiveTenantSlug('tenant-a');
  const loadedAActive = FB.loadLocalDraft();

  // hydrateActiveTenantIfPresent() reads only tenant-scoped draft, never unscoped global key
  const hydrateLs = makeLocalStorage();
  hydrateLs.setItem('flightdeck_brand_draft_v1', JSON.stringify({{ slug: 'tenant-c', white_label: true, identity: {{ brand_name: 'Global Leak' }} }}));
  hydrateLs.setItem('flightdeck_brand_draft_v1:tenant-c', JSON.stringify({{ slug: 'tenant-c', white_label: true, identity: {{ brand_name: 'Scoped C' }} }}));
  const hEnv = makeBrandingEnv({{ ls: hydrateLs, search: '?tenant=tenant-c', brandingStudio: true }});
  const hydratedC = await hEnv.win.FlightDeckBranding.hydrateActiveTenantIfPresent();

  const hydrateNoScopedLs = makeLocalStorage();
  hydrateNoScopedLs.setItem('flightdeck_brand_draft_v1', JSON.stringify({{ slug: 'tenant-d', white_label: true, identity: {{ brand_name: 'Global Leak D' }} }}));
  const hEnvD = makeBrandingEnv({{ ls: hydrateNoScopedLs, search: '?tenant=tenant-d', brandingStudio: true }});
  const hydratedD = await hEnvD.win.FlightDeckBranding.hydrateActiveTenantIfPresent();

  // 2. clearTenantState() clears branding + tenant keys and notifies SW controller
  const coreWithSw = makeCoreEnv({{ dataset: {{ tenantId: 'tenant-a', tenantSlug: 'tenant-a' }}, withServiceWorker: true }});
  coreWithSw.ls.setItem('flightdeck_active_tenant_v1', 'tenant-a');
  coreWithSw.ls.setItem('spatialops_flightdeck_tenant_v1', 'tenant-a');
  coreWithSw.ls.setItem('flightdeck_brand_draft_v1', '{{"legacy":true}}');
  coreWithSw.ls.setItem('flightdeck_brand_draft_v1:tenant-a', '{{"slug":"tenant-a"}}');
  coreWithSw.ls.setItem('flightdeck_brand_draft_v1:tenant-b', '{{"slug":"tenant-b"}}');
  coreWithSw.ls.setItem('unrelated_key', 'keep-me');
  await coreWithSw.sandbox.clearTenantState('tenant-a');
  const remainingWithSw = Array.from(coreWithSw.ls._map.keys()).sort();

  // 3. clearTenantState() safely handles missing navigator.serviceWorker and null controller
  let noSwError = null;
  try {{
    const coreNoSw = makeCoreEnv({{ dataset: {{ tenantId: 'tenant-x' }} }});
    await coreNoSw.sandbox.clearTenantState('tenant-x');
    const coreNullCtrl = makeCoreEnv({{ dataset: {{ tenantId: 'tenant-y' }}, withNullController: true }});
    await coreNullCtrl.sandbox.clearTenantState('tenant-y');
  }} catch (err) {{
    noSwError = String(err);
  }}

  process.stdout.write(JSON.stringify({{
    exportedDraftKey: FB.DRAFT_BRAND_KEY,
    savedWithoutSlug,
    loadedWithoutSlug,
    hasUnscopedAfterOrphan,
    savedA,
    savedB,
    storedKeys: Array.from(sharedLs._map.keys()).sort(),
    loadedAName: loadedAExplicit && loadedAExplicit.identity && loadedAExplicit.identity.brand_name,
    loadedBName: loadedBExplicit && loadedBExplicit.identity && loadedBExplicit.identity.brand_name,
    loadedAActiveName: loadedAActive && loadedAActive.identity && loadedAActive.identity.brand_name,
    hydratedCName: hydratedC && hydratedC.identity && hydratedC.identity.brand_name,
    hydratedD,
    remainingWithSw,
    swMessages: coreWithSw.swMessages,
    noSwError
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["exportedDraftKey"] == "flightdeck_brand_draft_v1"
    assert out["savedWithoutSlug"] is False
    assert out["loadedWithoutSlug"] is None
    assert out["hasUnscopedAfterOrphan"] is False
    assert out["savedA"] is True
    assert out["savedB"] is True
    assert "flightdeck_brand_draft_v1" not in out["storedKeys"]
    assert "flightdeck_brand_draft_v1:tenant-a" in out["storedKeys"]
    assert "flightdeck_brand_draft_v1:tenant-b" in out["storedKeys"]
    assert out["loadedAName"] == "Tenant A"
    assert out["loadedBName"] == "Tenant B"
    assert out["loadedAActiveName"] == "Tenant A"
    assert out["hydratedCName"] == "Scoped C"
    assert out["hydratedD"] is None
    assert out["remainingWithSw"] == ["unrelated_key"]
    assert out["swMessages"] == [{"type": "CLEAR_TENANT_CACHE", "tenantId": "tenant-a"}]
    assert out["noSwError"] is None
