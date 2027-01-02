"""Regression tests for cold offline Mini App precaching and last-known tenant ID persistence."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
SW_PATH = DASHBOARD_DIR / "sw.js"
TMA_HTML_PATH = DASHBOARD_DIR / "tma.html"
CORE_JS_PATH = ASSETS_DIR / "flightdeck-core.js"
NODE_BIN = shutil.which("node")

EXPECTED_TMA_PRECACHE_URLS: tuple[str, ...] = (
    "/tma.html",
    "/assets/flightdeck-tma.js?v=3",
    "/assets/flightdeck-tma.css",
    "/assets/flightdeck-tma-app.js?v=3",
    "/assets/flightdeck-branding.js?v=3",
    "/assets/vendor/telegram-web-app.js",
)


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    res = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_tma_html_loads_vendored_telegram_sdk_synchronously_without_cdn() -> None:
    html = TMA_HTML_PATH.read_text(encoding="utf-8")
    assert "telegram.org" not in html, "tma.html must not reference telegram.org CDN"
    assert "<title>SpatialOps FlightDeck — Telegram Mini App</title>" in html
    assert 'data-tma-app="true"' in html

    sdk_match = re.search(r'<script\s+src="/assets/vendor/telegram-web-app\.js"\s+defer\s*></script>', html)
    assert sdk_match is not None, "tma.html must load /assets/vendor/telegram-web-app.js with defer"

    for deferred_script in (
        "/assets/flightdeck-tma.js",
        "/assets/flightdeck-core.js",
        "/assets/flightdeck-branding.js",
        "/assets/flightdeck-tma-app.js",
    ):
        idx = html.find(deferred_script)
        assert idx != -1, f"tma.html missing {deferred_script}"
        assert sdk_match.start() < idx, (
            f"Vendored Telegram SDK must appear before {deferred_script}"
        )


def test_sw_declares_tma_precache_urls_and_all_exist_on_disk() -> None:
    sw_src = SW_PATH.read_text(encoding="utf-8")
    assert "const CACHE_VERSION = 'v7';" in sw_src

    match = re.search(r"const\s+TMA_PRECACHE_URLS\s*=\s*\[(.*?)\];", sw_src, re.DOTALL)
    assert match is not None, "TMA_PRECACHE_URLS array not found in sw.js"
    tma_urls = re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))
    assert set(tma_urls) == set(EXPECTED_TMA_PRECACHE_URLS)

    for url in EXPECTED_TMA_PRECACHE_URLS:
        path_only = urllib.parse.urlsplit(url).path
        target = (DASHBOARD_DIR / path_only.lstrip("/")).resolve()
        assert target.is_file(), f"TMA precache asset missing on disk: {url}"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_sw_cold_offline_tma_navigation_serves_tma_html_and_precached_assets() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');

const swCode = fs.readFileSync({json.dumps(str(SW_PATH))}, 'utf8');
const cacheStorage = new Map();
cacheStorage.set('flightdeck-static-v3', new Map([['/stale', {{ status: 200, body: 'v3' }}]]));
cacheStorage.set('flightdeck-static-v4', new Map([['/stale-v4', {{ status: 200, body: 'v4' }}]]));
cacheStorage.set('flightdeck-static-v5', new Map([['/stale-v5', {{ status: 200, body: 'v5' }}]]));
cacheStorage.set('flightdeck-static-v6', new Map([['/stale-v6', {{ status: 200, body: 'v6' }}]]));

function makeCacheObj(name) {{
  if (!cacheStorage.has(name)) cacheStorage.set(name, new Map());
  const store = cacheStorage.get(name);
  return {{
    async addAll(urls) {{
      for (const u of urls) {{
        const resp = await swSandbox.fetch(new swSandbox.Request(u));
        store.set(u, resp);
      }}
    }},
    async put(req, resp) {{
      const key = typeof req === 'string' ? req : req.url;
      const u = key.startsWith('http') ? new URL(key) : new URL(key, 'https://flightdeck.spatialops.llc');
      store.set(u.pathname + u.search, resp);
    }},
    async match(req, opts) {{
      const key = typeof req === 'string' ? req : req.url;
      const u = key.startsWith('http') ? new URL(key) : new URL(key, 'https://flightdeck.spatialops.llc');
      const exactKey = u.pathname + u.search;
      if (store.has(exactKey)) return store.get(exactKey);
      if (opts && opts.ignoreSearch && store.has(u.pathname)) return store.get(u.pathname);
      return undefined;
    }}
  }};
}}

let online = true;
const networkHits = [];
const listeners = {{}};
const swSandbox = {{
  URL, Promise, Array, Object, String, Set,
  Request: function(url, opts) {{
    this.url = url.startsWith('http') ? url : ('https://flightdeck.spatialops.llc' + url);
    this.method = (opts && opts.method) || 'GET';
    this.mode = (opts && opts.mode) || 'cors';
  }},
  fetch: async (req) => {{
    const rawUrl = typeof req === 'string' ? req : req.url;
    const u = rawUrl.startsWith('http') ? new URL(rawUrl) : new URL(rawUrl, 'https://flightdeck.spatialops.llc');
    if (!online) throw new Error('offline');
    networkHits.push(u.pathname + u.search);
    const body = u.pathname === '/tma.html'
      ? '<title>SpatialOps FlightDeck — Telegram Mini App</title><body data-tma-app="true"></body>'
      : ('asset:' + u.pathname);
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
    location: {{ origin: 'https://flightdeck.spatialops.llc' }},
    addEventListener(evt, fn) {{ listeners[evt] = fn; }},
    async skipWaiting() {{}},
    clients: {{ async claim() {{}} }}
  }}
}};

vm.createContext(swSandbox);
vm.runInContext(swCode, swSandbox, {{ filename: 'sw.js' }});

(async () => {{
  let p;
  listeners.install({{ waitUntil(x) {{ p = x; }} }});
  await p;
  listeners.activate({{ waitUntil(x) {{ p = x; }} }});
  await p;

  // Go offline immediately (cold launch: /tma was never visited online)
  online = false;
  networkHits.length = 0;

  async function nav(path) {{
    let rp;
    listeners.fetch({{
      request: {{ method: 'GET', url: 'https://flightdeck.spatialops.llc' + path, mode: 'navigate' }},
      respondWith(x) {{ rp = x; }}
    }});
    return await rp;
  }}

  async function asset(path) {{
    let rp;
    listeners.fetch({{
      request: {{ method: 'GET', url: 'https://flightdeck.spatialops.llc' + path, mode: 'no-cors' }},
      respondWith(x) {{ rp = x; }}
    }});
    return await rp;
  }}

  const tmaResp = await nav('/tma');
  const tmaSlashResp = await nav('/tma/');
  const tmaQueryResp = await nav('/tma?tgWebAppStartParam=wo_123');
  const tmaHtmlResp = await nav('/tma.html');

  const assetHitsBefore = networkHits.length;
  const tmaAssets = {{}};
  for (const path of [
    '/assets/vendor/telegram-web-app.js',
    '/assets/flightdeck-tma.js?v=3',
    '/assets/flightdeck-tma.css',
    '/assets/flightdeck-tma-app.js?v=3',
    '/assets/flightdeck-branding.js?v=3'
  ]) {{
    const r = await asset(path);
    tmaAssets[path] = r ? r.body : null;
  }}
  const assetNetworkCalls = networkHits.length - assetHitsBefore;

  // Verify /api/ is never intercepted
  let apiIntercepted = false;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'https://flightdeck.spatialops.llc/api/auth/whoami', mode: 'cors' }},
    respondWith() {{ apiIntercepted = true; }}
  }});

  process.stdout.write(JSON.stringify({{
    v3Purged: !cacheStorage.has('flightdeck-static-v3'),
    v4Purged: !cacheStorage.has('flightdeck-static-v4'),
    v5Purged: !cacheStorage.has('flightdeck-static-v5'),
    v6Purged: !cacheStorage.has('flightdeck-static-v6'),
    v7Exists: cacheStorage.has('flightdeck-static-v7'),
    tmaBody: tmaResp && tmaResp.body,
    tmaSlashBody: tmaSlashResp && tmaSlashResp.body,
    tmaQueryBody: tmaQueryResp && tmaQueryResp.body,
    tmaHtmlBody: tmaHtmlResp && tmaHtmlResp.body,
    tmaAssets,
    assetNetworkCalls,
    apiIntercepted
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["v3Purged"] is True
    assert out["v4Purged"] is True
    assert out["v5Purged"] is True
    assert out["v6Purged"] is True
    assert out["v7Exists"] is True
    for key in ("tmaBody", "tmaSlashBody", "tmaQueryBody", "tmaHtmlBody"):
        assert 'data-tma-app="true"' in out[key], f"{key} did not serve cached /tma.html"
        assert "Telegram Mini App" in out[key]
    assert out["assetNetworkCalls"] == 0
    assert out["tmaAssets"]["/assets/vendor/telegram-web-app.js"] == "asset:/assets/vendor/telegram-web-app.js"
    assert out["tmaAssets"]["/assets/flightdeck-tma.js?v=3"] == "asset:/assets/flightdeck-tma.js"
    assert out["tmaAssets"]["/assets/flightdeck-tma.css"] == "asset:/assets/flightdeck-tma.css"
    assert out["tmaAssets"]["/assets/flightdeck-tma-app.js?v=3"] == "asset:/assets/flightdeck-tma-app.js"
    assert out["tmaAssets"]["/assets/flightdeck-branding.js?v=3"] == "asset:/assets/flightdeck-branding.js"
    assert out["apiIntercepted"] is False


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_tenant_id_persistence_cold_offline_primary_host_queue_whoami_overwrite_and_signout() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const CORE_JS = fs.readFileSync({json.dumps(str(CORE_JS_PATH))}, 'utf8');

function createMockIndexedDB() {{
  const databases = new Map();
  function makeReq() {{
    const req = {{ result: undefined, error: null, onsuccess: null, onerror: null, onupgradeneeded: null }};
    req._succeed = (val) => {{
      req.result = val;
      Promise.resolve().then(() => {{ if (typeof req.onsuccess === 'function') req.onsuccess({{ target: req }}); }});
    }};
    return req;
  }}
  return {{
    _databases: databases,
    open(name) {{
      const req = makeReq();
      Promise.resolve().then(() => {{
        let db = databases.get(name);
        let isNew = false;
        if (!db) {{
          isNew = true;
          const stores = new Map();
          db = {{
            name,
            objectStoreNames: {{ contains: (s) => stores.has(s) }},
            createObjectStore(s) {{ const m = new Map(); m._seq = 0; stores.set(s, m); return m; }},
            transaction(s) {{
              const storeMap = stores.get(s) || new Map();
              const tx = {{
                oncomplete: null, onerror: null, onabort: null,
                objectStore() {{
                  return {{
                    add(val) {{
                      const r = makeReq();
                      storeMap._seq = (storeMap._seq || 0) + 1;
                      const id = storeMap._seq;
                      storeMap.set(id, Object.assign({{}}, val, {{ id }}));
                      r._succeed(id);
                      Promise.resolve().then(() => {{ if (typeof tx.oncomplete === 'function') tx.oncomplete(); }});
                      return r;
                    }},
                    getAll() {{ const r = makeReq(); r._succeed(Array.from(storeMap.values())); return r; }},
                    delete(id) {{
                      const r = makeReq();
                      storeMap.delete(id);
                      r._succeed(undefined);
                      Promise.resolve().then(() => {{ if (typeof tx.oncomplete === 'function') tx.oncomplete(); }});
                      return r;
                    }},
                    clear() {{
                      const r = makeReq();
                      storeMap.clear();
                      r._succeed(undefined);
                      Promise.resolve().then(() => {{ if (typeof tx.oncomplete === 'function') tx.oncomplete(); }});
                      return r;
                    }},
                    count() {{ const r = makeReq(); r._succeed(storeMap.size); return r; }}
                  }};
                }}
              }};
              return tx;
            }},
            close() {{}}
          }};
          databases.set(name, db);
        }}
        req.result = db;
        if (isNew && typeof req.onupgradeneeded === 'function') req.onupgradeneeded({{ target: req }});
        if (typeof req.onsuccess === 'function') req.onsuccess({{ target: req }});
      }});
      return req;
    }},
    deleteDatabase(name) {{
      const req = makeReq();
      databases.delete(name);
      req._succeed(undefined);
      return req;
    }}
  }};
}}

function makeStorage(seed) {{
  const map = new Map(Object.entries(seed || {{}}));
  return {{
    _map: map,
    get length() {{ return map.size; }},
    key(i) {{ return Array.from(map.keys())[i] || null; }},
    getItem(k) {{ return map.has(k) ? map.get(k) : null; }},
    setItem(k, v) {{ map.set(String(k), String(v)); }},
    removeItem(k) {{ map.delete(String(k)); }}
  }};
}}

function makeEnv(opts) {{
  const ls = opts.ls || makeStorage(opts.lsSeed);
  const ss = makeStorage(opts.ssSeed);
  const idb = opts.idb || createMockIndexedDB();
  const hostname = opts.hostname || 'flightdeck.spatialops.llc';
  const nav = {{ onLine: opts.onLine !== undefined ? opts.onLine : true }};
  const win = {{
    location: {{
      pathname: '/tma',
      search: '',
      hash: '',
      hostname,
      href: 'https://' + hostname + '/tma'
    }},
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: nav,
    addEventListener() {{}},
    dispatchEvent() {{}}
  }};
  const doc = {{
    readyState: 'complete',
    documentElement: {{ dataset: {{}} }},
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
    fetch: opts.fetch || (async () => ({{ ok: true, status: 200, text: async () => '{{}}' }})),
    setTimeout, clearTimeout, Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error,
    encodeURIComponent, URLSearchParams
  }};
  vm.createContext(sandbox);
  vm.runInContext(CORE_JS, sandbox, {{ filename: 'flightdeck-core.js' }});
  return {{ sandbox, win, ls, ss, idb, nav }};
}}

(async () => {{
  // 1. Cold offline boot on flightdeck.spatialops.llc with empty sessionStorage & localStorage
  //    -> getActiveTenantId() falls back to 'internal' and tryQueueOffline() enqueues into IndexedDB
  let online = false;
  const replayedUrls = [];
  let whoamiPayload = {{ tenant_id: 'internal', user_id: 'op-field-1' }};
  const envCold = makeEnv({{
    hostname: 'flightdeck.spatialops.llc',
    onLine: false,
    fetch: async (url, opts) => {{
      if (!online) throw new Error('offline');
      if (String(url).startsWith('/api/auth/whoami')) {{
        return {{ ok: true, status: 200, text: async () => JSON.stringify(whoamiPayload) }};
      }}
      replayedUrls.push({{ url: String(url), method: (opts && opts.method) || 'GET' }});
      return {{ ok: true, status: 200, text: async () => JSON.stringify({{ ok: true }}) }};
    }}
  }});

  const coldOfflineTid = envCold.sandbox.getActiveTenantId();
  const coldQueuedRes = await envCold.sandbox.apiFetch('/api/matters', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ nickname: 'Cold Offline Matter' }})
  }});
  const coldPendingBeforeReplay = await envCold.sandbox.getPendingMutationCount('internal');

  // Reconnect online -> fetchWhoAmI() persists authoritative tenant ID & replayOfflineQueue() drains queue
  online = true;
  envCold.nav.onLine = true;
  await envCold.sandbox.fetchWhoAmI();
  const persistedAfterWhoAmIInternal = envCold.ls.getItem('spatialops_flightdeck_tenant_v1');
  const replayRes = await envCold.sandbox.replayOfflineQueue('internal');
  const coldPendingAfterReplay = await envCold.sandbox.getPendingMutationCount('internal');

  // Authoritative non-internal whoami overwrites localStorage tenant ID
  whoamiPayload = {{ tenant_id: 'acme-field', user_id: 'op-acme-1' }};
  await envCold.sandbox.fetchWhoAmI();
  const activeAfterAuthoritativeWhoAmI = envCold.sandbox.getActiveTenantId();
  const persistedAfterAuthoritativeWhoAmI = envCold.ls.getItem('spatialops_flightdeck_tenant_v1');

  // 2. Simulate WebView reload after sessionStorage eviction -> reads persisted tenant ID from localStorage
  const envReload = makeEnv({{
    hostname: 'flightdeck.spatialops.llc',
    onLine: false,
    lsSeed: {{ spatialops_flightdeck_tenant_v1: persistedAfterAuthoritativeWhoAmI }}
  }});
  const tidAfterReloadOffline = envReload.sandbox.getActiveTenantId();
  const reloadQueueRes = await envReload.sandbox.apiFetch('/api/state', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ matter_id: 'MAT-20261228-001', notes: 'Persisted tenant edit' }})
  }});
  const reloadPendingCount = await envReload.sandbox.getPendingMutationCount('acme-field');

  // 3. Explicit sign-out via clearAuthSession() removes persisted tenant ID from localStorage & memory
  envReload.nav.onLine = true;
  envReload.sandbox.clearAuthSession();
  const persistedAfterSignOut = envReload.ls.getItem('spatialops_flightdeck_tenant_v1');
  const activeAfterSignOutOnline = envReload.sandbox.getActiveTenantId();

  // 4. Unknown custom domain offline remains fail-closed (no 'internal' fallback)
  const envUnknown = makeEnv({{
    hostname: 'portal.unknown-client.example',
    onLine: false
  }});
  const unknownOfflineTid = envUnknown.sandbox.getActiveTenantId();

  process.stdout.write(JSON.stringify({{
    coldOfflineTid,
    coldQueued: Boolean(coldQueuedRes && coldQueuedRes.queued),
    coldPendingBeforeReplay,
    persistedAfterWhoAmIInternal,
    replayReplayed: replayRes.replayed,
    replayedUrls,
    coldPendingAfterReplay,
    activeAfterAuthoritativeWhoAmI,
    persistedAfterAuthoritativeWhoAmI,
    tidAfterReloadOffline,
    reloadQueued: Boolean(reloadQueueRes && reloadQueueRes.queued),
    reloadPendingCount,
    persistedAfterSignOut,
    activeAfterSignOutOnline,
    unknownOfflineTid
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["coldOfflineTid"] == "internal"
    assert out["coldQueued"] is True
    assert out["coldPendingBeforeReplay"] == 1
    assert out["persistedAfterWhoAmIInternal"] == "internal"
    assert out["replayReplayed"] == 1
    assert out["replayedUrls"] == [{"url": "/api/matters", "method": "POST"}]
    assert out["coldPendingAfterReplay"] == 0
    assert out["activeAfterAuthoritativeWhoAmI"] == "acme-field"
    assert out["persistedAfterAuthoritativeWhoAmI"] == "acme-field"
    assert out["tidAfterReloadOffline"] == "acme-field"
    assert out["reloadQueued"] is True
    assert out["reloadPendingCount"] == 1
    assert out["persistedAfterSignOut"] is None
    assert out["activeAfterSignOutOnline"] == ""
    assert out["unknownOfflineTid"] == ""
