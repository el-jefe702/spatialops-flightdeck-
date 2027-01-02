"""Tests for Service Worker app-shell precaching, nginx cache headers, and offline sync queue."""
from __future__ import annotations

import json
import mimetypes
import re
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

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_nginx_cache_headers_for_html_sw_and_api() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")

    # location = / uses no-cache (not no-store / expires -1)
    root_block = re.search(r"location\s*=\s*/\s*\{([^}]+)\}", nginx)
    assert root_block is not None
    assert 'add_header Cache-Control "no-cache";' in root_block.group(1)
    assert "no-store" not in root_block.group(1)
    assert "expires -1" not in root_block.group(1)

    # location = /sw.js exists and uses no-cache
    sw_block = re.search(r"location\s*=\s*/sw\.js\s*\{([^}]+)\}", nginx)
    assert sw_block is not None
    assert 'add_header Cache-Control "no-cache";' in sw_block.group(1)
    assert "try_files /sw.js =404;" in sw_block.group(1)

    # location ~* \.(?:html)$ uses no-cache (not no-store / expires -1)
    html_block = re.search(r"location\s*~\*\s*\\\.\(\?:html\)\$\s*\{([^}]+)\}", nginx)
    assert html_block is not None
    assert 'add_header Cache-Control "no-cache";' in html_block.group(1)
    assert "no-store" not in html_block.group(1)
    assert "expires -1" not in html_block.group(1)

    # location /api/ keeps Cache-Control: no-store
    api_block = re.search(r"location\s+/api/\s*\{([^}]+)\}", nginx)
    assert api_block is not None
    assert 'add_header Cache-Control "no-store";' in api_block.group(1)


def test_sw_registration_present_in_core_and_launchpad() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    assert "navigator.serviceWorker.register('/sw.js'" in core_js
    assert "navigator.serviceWorker.register('/sw.js'" in index_html
    assert (DASHBOARD_DIR / "sw.js").is_file()


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_service_worker_precache_activate_and_fetch_strategies() -> None:
    sw_path = DASHBOARD_DIR / "sw.js"
    core_path = ASSETS_DIR / "flightdeck-core.js"
    script = f"""
const fs = require('fs');
const vm = require('vm');

const swCode = fs.readFileSync({json.dumps(str(sw_path))}, 'utf8');
const coreCode = fs.readFileSync({json.dumps(str(core_path))}, 'utf8');

// Extract STAGE_ROUTES from flightdeck-core.js
const coreSandbox = {{ window: {{ location: {{ pathname: '/', hash: '' }}, localStorage: {{ getItem: () => null, setItem() {{}} }} }} }};
vm.createContext(coreSandbox);
vm.runInContext(coreCode, coreSandbox);
const stageRoutesObj = vm.runInContext('STAGE_ROUTES', coreSandbox);
const stageRoutePaths = Array.from(new Set(
  Object.values(stageRoutesObj).map(r => r.split('#')[0].split('?')[0])
));

// Mock Service Worker global environment
const cacheStorage = new Map();
cacheStorage.set('flightdeck-app-shell-v0', new Map([['/old.html', {{ status: 200, body: 'old' }}]]));
cacheStorage.set('flightdeck-static-v1', new Map([['/legacy.html', {{ status: 200, body: 'legacy-v1' }}]]));
cacheStorage.set('flightdeck-static-v2', new Map([['/legacy-v2.html', {{ status: 200, body: 'legacy-v2' }}]]));
cacheStorage.set('flightdeck-static-v3', new Map([['/legacy-v3.html', {{ status: 200, body: 'legacy-v3' }}]]));
cacheStorage.set('flightdeck-static-v4', new Map([['/legacy-v4.html', {{ status: 200, body: 'legacy-v4' }}]]));
cacheStorage.set('flightdeck-static-v5', new Map([['/legacy-v5.html', {{ status: 200, body: 'legacy-v5' }}]]));
cacheStorage.set('flightdeck-static-v6', new Map([['/legacy-v6.html', {{ status: 200, body: 'legacy-v6' }}]]));
cacheStorage.set('unrelated-cache', new Map([['/keep.txt', {{ status: 200, body: 'keep' }}]]));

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
      if (opts && opts.ignoreSearch) {{
        if (store.has(u.pathname)) return store.get(u.pathname);
        for (const [k, v] of store.entries()) {{
          const ku = k.startsWith('http') ? new URL(k) : new URL(k, 'http://localhost');
          if (ku.pathname === u.pathname) return v;
        }}
      }}
      return undefined;
    }}
  }};
}}

let networkOnline = true;
let networkCalls = [];
let skipWaitingCalled = false;
let clientsClaimCalled = false;
const listeners = {{}};

const swSandbox = {{
  URL,
  Promise,
  Array,
  Object,
  String,
  Request: function(url, opts) {{ this.url = url.startsWith('http') ? url : ('http://localhost' + url); this.method = (opts && opts.method) || 'GET'; this.mode = (opts && opts.mode) || 'cors'; }},
  fetch: async (req) => {{
    const rawUrl = typeof req === 'string' ? req : req.url;
    const u = rawUrl.startsWith('http') ? new URL(rawUrl) : new URL(rawUrl, 'http://localhost');
    networkCalls.push(u.pathname + u.search);
    if (!networkOnline) throw new Error('offline');
    return {{
      ok: true,
      status: 200,
      body: 'live:' + u.pathname + u.search,
      clone() {{ return {{ ok: true, status: 200, body: 'cached:' + u.pathname + u.search }}; }}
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
    async skipWaiting() {{ skipWaitingCalled = true; }},
    clients: {{ async claim() {{ clientsClaimCalled = true; }} }}
  }}
}};

vm.createContext(swSandbox);
vm.runInContext(swCode, swSandbox);

(async () => {{
  // 1. Install
  let installPromise;
  listeners.install({{ waitUntil(p) {{ installPromise = p; }} }});
  await installPromise;

  // 2. Activate
  let activatePromise;
  listeners.activate({{ waitUntil(p) {{ activatePromise = p; }} }});
  await activatePromise;

  const activeCacheKeys = Array.from(cacheStorage.get('flightdeck-static-v7').keys());
  const precachedSecondaryStages = stageRoutePaths.filter(p => p !== '/' && p !== '/tma.html' && activeCacheKeys.includes(p));

  // 3. /api/ must NOT be intercepted
  let apiIntercepted = false;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/api/state', mode: 'cors' }},
    respondWith() {{ apiIntercepted = true; }}
  }});

  // 4. /sw.js must NOT be intercepted
  let swIntercepted = false;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/sw.js', mode: 'same-origin' }},
    respondWith() {{ swIntercepted = true; }}
  }});

  // 5. Query-keyed /assets/ cache-first: precached ?v=3 serves from cache with 0 network calls; ?v=4 fetches fresh online
  networkCalls = [];
  let pendingWaits = [];
  let assetV3Promise1;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/assets/flightdeck-core.js?v=3', mode: 'no-cors' }},
    respondWith(p) {{ assetV3Promise1 = p; }},
    waitUntil(p) {{ pendingWaits.push(p); }}
  }});
  const assetV3Resp1 = await assetV3Promise1;
  await Promise.all(pendingWaits);
  const assetV3FirstCalls = networkCalls.slice();

  networkCalls = [];
  let assetV3Promise2;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/assets/flightdeck-core.js?v=3', mode: 'no-cors' }},
    respondWith(p) {{ assetV3Promise2 = p; }}
  }});
  const assetV3Resp2 = await assetV3Promise2;
  const assetV3SecondCalls = networkCalls.slice();

  networkCalls = [];
  pendingWaits = [];
  let assetV4Promise;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/assets/flightdeck-core.js?v=4', mode: 'no-cors' }},
    respondWith(p) {{ assetV4Promise = p; }},
    waitUntil(p) {{ pendingWaits.push(p); }}
  }});
  const assetV4Resp = await assetV4Promise;
  await Promise.all(pendingWaits);
  const assetV4Calls = networkCalls.slice();

  // 6. Runtime on-demand caching of secondary JS module & non-preloaded font
  networkCalls = [];
  pendingWaits = [];
  let secondaryJsPromise1;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/assets/flightdeck-stages.js', mode: 'no-cors' }},
    respondWith(p) {{ secondaryJsPromise1 = p; }},
    waitUntil(p) {{ pendingWaits.push(p); }}
  }});
  await secondaryJsPromise1;
  await Promise.all(pendingWaits);
  const secondaryFirstCalls = networkCalls.slice();

  networkCalls = [];
  let secondaryJsPromise2;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/assets/flightdeck-stages.js', mode: 'no-cors' }},
    respondWith(p) {{ secondaryJsPromise2 = p; }}
  }});
  const secondaryJsResp2 = await secondaryJsPromise2;
  const secondarySecondCalls = networkCalls.slice();

  // 7. Online navigation to stage 03 caches it on demand; offline reload serves cached HTML
  pendingWaits = [];
  let onlineNavPromise;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/stage_03_rev_invoicer_mode_1_mode_2/code.html', mode: 'navigate' }},
    respondWith(p) {{ onlineNavPromise = p; }},
    waitUntil(p) {{ pendingWaits.push(p); }}
  }});
  await onlineNavPromise;
  await Promise.all(pendingWaits);

  networkOnline = false;
  let navPromise;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/stage_03_rev_invoicer_mode_1_mode_2/code.html', mode: 'navigate' }},
    respondWith(p) {{ navPromise = p; }}
  }});
  const navOfflineResp = await navPromise;

  // 8. Offline navigation to unvisited route returns neutral 503 offline HTML; /index.html falls back to precached '/'
  let unvisitedNavPromise;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/stage_05_self_improvement_architect/code.html', mode: 'navigate' }},
    respondWith(p) {{ unvisitedNavPromise = p; }}
  }});
  const unvisitedOfflineResp = await unvisitedNavPromise;

  let indexAliasPromise;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/index.html', mode: 'navigate' }},
    respondWith(p) {{ indexAliasPromise = p; }}
  }});
  const indexAliasOfflineResp = await indexAliasPromise;

  // 9. Offline request for uncached query-busted static asset falls back via ignoreSearch to cached version
  let assetV5OfflinePromise;
  listeners.fetch({{
    request: {{ method: 'GET', url: 'http://localhost/assets/flightdeck-core.js?v=5', mode: 'no-cors' }},
    respondWith(p) {{ assetV5OfflinePromise = p; }}
  }});
  const assetV5OfflineResp = await assetV5OfflinePromise;

  process.stdout.write(JSON.stringify({{
    skipWaitingCalled,
    clientsClaimCalled,
    oldCacheDeleted: !cacheStorage.has('flightdeck-app-shell-v0'),
    legacyV1Deleted: !cacheStorage.has('flightdeck-static-v1'),
    legacyV2Deleted: !cacheStorage.has('flightdeck-static-v2'),
    legacyV3Deleted: !cacheStorage.has('flightdeck-static-v3'),
    legacyV4Deleted: !cacheStorage.has('flightdeck-static-v4'),
    legacyV5Deleted: !cacheStorage.has('flightdeck-static-v5'),
    legacyV6Deleted: !cacheStorage.has('flightdeck-static-v6'),
    unrelatedCacheKept: cacheStorage.has('unrelated-cache'),
    precacheCount: activeCacheKeys.length,
    precachedSecondaryStages,
    apiIntercepted,
    swIntercepted,
    assetV3Body1: assetV3Resp1 && assetV3Resp1.body,
    assetV3FirstCalls,
    assetV3Body2: assetV3Resp2 && assetV3Resp2.body,
    assetV3SecondCalls,
    assetV4Body: assetV4Resp && assetV4Resp.body,
    assetV4Calls,
    assetV5OfflineBody: assetV5OfflineResp && assetV5OfflineResp.body,
    secondaryFirstCalls,
    secondarySecondCalls,
    secondaryCachedBody: secondaryJsResp2 && secondaryJsResp2.body,
    navOfflineBody: navOfflineResp && navOfflineResp.body,
    unvisitedOfflineStatus: unvisitedOfflineResp && unvisitedOfflineResp.status,
    unvisitedOfflineBody: unvisitedOfflineResp && unvisitedOfflineResp.body,
    indexAliasOfflineBody: indexAliasOfflineResp && indexAliasOfflineResp.body
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["skipWaitingCalled"] is True
    assert out["clientsClaimCalled"] is True
    assert out["oldCacheDeleted"] is True
    assert out["legacyV1Deleted"] is True
    assert out["legacyV2Deleted"] is True
    assert out["legacyV3Deleted"] is True
    assert out["legacyV4Deleted"] is True
    assert out["legacyV5Deleted"] is True
    assert out["legacyV6Deleted"] is True
    assert out["unrelatedCacheKept"] is True
    assert out["precacheCount"] == 19
    assert out["precachedSecondaryStages"] == []
    assert out["apiIntercepted"] is False
    assert out["swIntercepted"] is False
    assert out["assetV3Body1"] == "live:/assets/flightdeck-core.js?v=3"
    assert out["assetV3FirstCalls"] == []
    assert out["assetV3Body2"] == "live:/assets/flightdeck-core.js?v=3"
    assert out["assetV3SecondCalls"] == []
    assert out["assetV4Body"] == "live:/assets/flightdeck-core.js?v=4"
    assert out["assetV4Calls"] == ["/assets/flightdeck-core.js?v=4"]
    assert out["assetV5OfflineBody"] in (
        "live:/assets/flightdeck-core.js?v=3",
        "cached:/assets/flightdeck-core.js?v=3",
        "cached:/assets/flightdeck-core.js?v=4",
    )
    assert out["secondaryFirstCalls"] == ["/assets/flightdeck-stages.js"]
    assert out["secondarySecondCalls"] == []
    assert out["secondaryCachedBody"] == "cached:/assets/flightdeck-stages.js"
    assert out["navOfflineBody"] == "cached:/stage_03_rev_invoicer_mode_1_mode_2/code.html"
    assert out["unvisitedOfflineStatus"] == 503
    assert "Page Unavailable Offline" in out["unvisitedOfflineBody"]
    assert "Retry" in out["unvisitedOfflineBody"]
    assert 'href="/"' in out["unvisitedOfflineBody"]
    for forbidden in ("SpatialOps", "FlightDeck", "FieldIT", "SLCreations", "Defiant Fungi"):
        assert forbidden.lower() not in out["unvisitedOfflineBody"].lower()
    assert out["indexAliasOfflineBody"] == "live:/"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_offline_queue_fifo_replay_badge_and_hydration_guards() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');

const coreCode = fs.readFileSync({json.dumps(str(ASSETS_DIR / 'flightdeck-core.js'))}, 'utf8');
const shellCode = fs.readFileSync({json.dumps(str(ASSETS_DIR / 'flightdeck-shell.js'))}, 'utf8');

const storage = {{}};
const winListeners = {{}};
let navOnline = true;
const postPayloads = [];
let postMode = 'ok';
let getStatePayload = null;

function makeEl(tag) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    title: '',
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    classList: {{ add() {{}}, remove() {{}}, toggle() {{}}, contains() {{ return false; }} }},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] || null; }},
    appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }},
    insertBefore(c, ref) {{ c.parentElement = this; this.children.unshift(c); return c; }},
    addEventListener(evt, fn) {{ (this.listeners[evt] = this.listeners[evt] || []).push(fn); }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    closest() {{ return null; }}
  }};
  Object.defineProperty(el, 'firstChild', {{ get() {{ return this.children[0] || null; }} }});
  return el;
}}

const body = makeEl('body');
const header = makeEl('header');
const leftGroup = makeEl('div');
const rightGroup = makeEl('div');
header.appendChild(leftGroup);
header.appendChild(rightGroup);
body.appendChild(header);

function findById(node, id) {{
  if (!node) return null;
  if (node.id === id) return node;
  for (const c of (node.children || [])) {{
    const found = findById(c, id);
    if (found) return found;
  }}
  return null;
}}

const doc = {{
  readyState: 'complete',
  body,
  createElement: makeEl,
  getElementById(id) {{ return findById(body, id); }},
  querySelector(sel) {{ return sel === 'header' ? header : null; }},
  querySelectorAll() {{ return []; }},
  addEventListener() {{}}
}};

const win = {{
  location: {{ pathname: '/stage_00_intake_router_canonical_json/code.html', hash: '' }},
  localStorage: {{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
    setItem(k, v) {{ storage[k] = String(v); }},
    removeItem(k) {{ delete storage[k]; }}
  }},
  matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
  addEventListener(evt, fn) {{ (winListeners[evt] = winListeners[evt] || []).push(fn); }}
}};

const nav = {{
  get onLine() {{ return navOnline; }}
}};

const unrefSetTimeout = (fn, ms, ...args) => {{
  const handle = setTimeout(fn, ms, ...args);
  if (handle && typeof handle.unref === 'function') handle.unref();
  return handle;
}};

const sandbox = {{
  window: win,
  document: doc,
  navigator: nav,
  console: {{ warn() {{}}, log() {{}}, error() {{}} }},
  setTimeout: unrefSetTimeout,
  clearTimeout,
  Promise,
  JSON,
  Object,
  Array,
  Number,
  String,
  Boolean,
  Math,
  Date,
  RegExp,
  Error,
  encodeURIComponent,
  fetch: async (url, opts) => {{
    if (url.startsWith('/api/state') && (!opts || opts.method !== 'POST')) {{
      return {{
        ok: true,
        status: 200,
        json: async () => getStatePayload
      }};
    }}
    if (url === '/api/state' && opts && opts.method === 'POST') {{
      const parsed = JSON.parse(opts.body);
      if (postMode === 'fail503') {{
        return {{ ok: false, status: 503, text: async () => JSON.stringify({{ error: 'unavailable' }}) }};
      }}
      if (postMode === 'throw') {{
        throw new Error('ECONNRESET');
      }}
      postPayloads.push(parsed);
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{
          matter_id: parsed.matter_id,
          updated_at: '2026-12-26T01:00:00Z'
        }})
      }};
    }}
    return {{ ok: true, status: 200, text: async () => '{{}}' }};
  }}
}};

vm.createContext(sandbox);
vm.runInContext(coreCode, sandbox);
vm.runInContext(shellCode, sandbox);

(async () => {{
  const badgeHistory = [];
  sandbox.mountSyncStatusBadge();
  const badge = doc.getElementById('fd-sync-status-badge');
  sandbox.onSyncStatusChange((info) => badgeHistory.push(Object.assign({{}}, info)));

  // Seed initial synced matter
  sandbox.saveLocalOnly({{ matter_id: 'MAT-20261226-001', nickname: 'Initial', entity: 'SpatialOps', selectedStage: '00', gates: {{}} }});
  sandbox.recordMatterSyncedAt('MAT-20261226-001', '2026-12-26T00:00:00Z');

  // 1. Go offline and make two sequential edits
  navOnline = false;
  (winListeners.offline || []).forEach(fn => fn());
  sandbox.saveState({{ nickname: 'Field Edit 1' }}, 'Edit 1');
  sandbox.saveState({{ gates: {{ '00': 'LOCKED' }} }}, 'Edit 2');
  await new Promise(r => setTimeout(r, 25));

  const offlineQueueAfterTwo = await sandbox.getOfflineQueue();
  const badgeWhileOffline = {{ state: badge.dataset.syncState, count: badge.dataset.pendingCount, text: badge.children[1].textContent }};

  // 2. While offline, wireHeaderShell() must NOT overwrite local edits
  getStatePayload = {{
    matter_id: 'MAT-20261226-001',
    nickname: 'Stale Server Value',
    entity: 'SpatialOps',
    selectedStage: '00',
    gates: {{}},
    updated_at: '2026-12-26T00:00:00Z'
  }};
  sandbox.wireHeaderShell();
  await new Promise(r => setTimeout(r, 25));
  const localAfterOfflineHydrate = sandbox.loadState();

  // 3. Reconnect with concurrent server change -> conflict warning, preserves local queued changes
  navOnline = true;
  getStatePayload = {{
    matter_id: 'MAT-20261226-001',
    nickname: 'Other Operator Edit',
    entity: 'SpatialOps',
    selectedStage: '00',
    gates: {{}},
    updated_at: '2026-12-26T00:30:00Z'
  }};
  sandbox.wireHeaderShell();
  await new Promise(r => setTimeout(r, 25));
  const toastAfterConflict = doc.getElementById('flightdeck-toast') ? doc.getElementById('flightdeck-toast').textContent : '';
  const localAfterConflict = sandbox.loadState();
  const queueAfterConflict = await sandbox.getOfflineQueue();

  // 4. Online event triggers automatic FIFO replay of queued mutations
  (winListeners.online || []).forEach(fn => fn());
  await new Promise(r => setTimeout(r, 35));
  const queueAfterReplay = await sandbox.getOfflineQueue();
  const badgeAfterReplay = {{ state: badge.dataset.syncState, count: badge.dataset.pendingCount, text: badge.children[1].textContent }};
  const sawSyncingState = badgeHistory.some(h => h.status === 'syncing');

  // 5. Server 503 failure while online also queues mutation and preserves it on failed flush
  postMode = 'fail503';
  sandbox.saveState({{ nickname: 'Queued On 503' }}, 'Edit 3');
  await new Promise(r => setTimeout(r, 25));
  const queueAfter503 = await sandbox.getOfflineQueue();
  await sandbox.flushOfflineQueue();
  const queueAfterFailedFlush = await sandbox.getOfflineQueue();

  process.stdout.write(JSON.stringify({{
    offlineQueueLen: offlineQueueAfterTwo.length,
    badgeWhileOffline,
    localNicknameAfterOfflineHydrate: localAfterOfflineHydrate.nickname,
    toastAfterConflict,
    localNicknameAfterConflict: localAfterConflict.nickname,
    queueLenAfterConflict: queueAfterConflict.length,
    replayedNicknamesAndGates: postPayloads.map(p => ({{ nickname: p.nickname || null, gates: p.gates || null, event: p.event }})),
    queueLenAfterReplay: queueAfterReplay.length,
    badgeAfterReplay,
    sawSyncingState,
    queueLenAfter503: queueAfter503.length,
    queueLenAfterFailedFlush: queueAfterFailedFlush.length
  }}) + '\\n');
  process.exit(0);
}})();
"""
    out = _run_node(script)
    assert out["offlineQueueLen"] == 2
    assert out["badgeWhileOffline"]["state"] == "offline"
    assert out["badgeWhileOffline"]["count"] == "2"
    assert "OFFLINE" in out["badgeWhileOffline"]["text"]
    assert "2" in out["badgeWhileOffline"]["text"]

    assert out["localNicknameAfterOfflineHydrate"] == "Field Edit 1"
    assert "conflict" in out["toastAfterConflict"].lower()
    assert out["localNicknameAfterConflict"] == "Field Edit 1"
    assert out["queueLenAfterConflict"] == 2

    assert out["replayedNicknamesAndGates"] == [
        {"nickname": "Field Edit 1", "gates": None, "event": "Edit 1"},
        {"nickname": None, "gates": {"00": "LOCKED"}, "event": "Edit 2"},
    ]
    assert out["queueLenAfterReplay"] == 0
    assert out["badgeAfterReplay"]["state"] == "online"
    assert out["badgeAfterReplay"]["count"] == "0"
    assert out["badgeAfterReplay"]["text"] == "ONLINE"
    assert out["sawSyncingState"] is True

    assert out["queueLenAfter503"] == 1
    assert out["queueLenAfterFailedFlush"] == 1


def test_playwright_sw_precache_offline_navigation_and_sync_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end Chromium test: SW install/cache, offline stage navigation, offline edit, and reconnect replay."""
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
    db.seed_demo_matter("internal")

    class _TestSWHandler(flightdeck_app.FlightDeckAPIHandler):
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
            if candidate.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif candidate.suffix == ".webmanifest":
                ctype = "application/manifest+json; charset=utf-8"
            body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            if candidate.name == "sw.js" or candidate.suffix == ".html":
                self.send_header("Cache-Control", "no-cache")
            else:
                self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestSWHandler)
    port = server.server_address[1]
    base_url = f"http://localhost:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with playwright_sync.sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
            chrome_bin = Path("/usr/bin/google-chrome")
            if chrome_bin.exists():
                launch_kwargs["executable_path"] = str(chrome_bin)
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(viewport={"width": 1280, "height": 840})
            page = context.new_page()

            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Load app online -> install & activate /sw.js and populate cache
            page.goto(f"{base_url}/stage_00_intake_router_canonical_json/code.html", wait_until="networkidle")
            page.wait_for_selector("#fd-sync-status-badge", state="visible", timeout=5000)

            sw_info = page.evaluate(
                """async () => {
                    const reg = await navigator.serviceWorker.ready;
                    const cacheNames = await caches.keys();
                    const shellCache = await caches.open('flightdeck-static-v7');
                    const reqs = await shellCache.keys();
                    return {
                        activeScript: reg.active ? reg.active.scriptURL : null,
                        cacheNames,
                        cachedPaths: reqs.map(r => new URL(r.url).pathname)
                    };
                }"""
            )
            assert sw_info["activeScript"] and sw_info["activeScript"].endswith("/sw.js")
            assert "flightdeck-static-v7" in sw_info["cacheNames"]
            for expected_path in (
                "/",
                "/assets/flightdeck-core.js",
                "/assets/flightdeck-shell.js",
                "/assets/flightdeck-actions.js",
                "/assets/flightdeck-upload.js",
                "/assets/vendor/tailwind.min.css",
                "/assets/fonts/font_fd19e771c0.woff2",
            ):
                assert expected_path in sw_info["cachedPaths"], f"{expected_path} missing from SW cache"

            # Reload once so page is controlled by the active Service Worker
            page.reload(wait_until="networkidle")
            assert page.evaluate("Boolean(navigator.serviceWorker.controller)") is True
            assert page.locator("#fd-sync-status-badge").get_attribute("data-sync-state") == "online"

            # Visit stage routes online so runtime caching populates STATIC_CACHE on demand
            for stage_slug in (
                "stage_01_build_solution_planner_01b/code.html",
                "stage_02_build_doc_executor_02b/code.html",
                "stage_03_rev_invoicer_mode_1_mode_2/code.html",
            ):
                page.goto(f"{base_url}/{stage_slug}", wait_until="networkidle")
                page.wait_for_selector("#fd-sync-status-badge", state="visible", timeout=5000)

            page.goto(f"{base_url}/stage_00_intake_router_canonical_json/code.html", wait_until="networkidle")
            page.wait_for_selector("#fd-sync-status-badge", state="visible", timeout=5000)

            # 2. Switch offline -> navigate across stages via navigateTo()
            context.set_offline(True)
            page.wait_for_function(
                "() => document.getElementById('fd-sync-status-badge')?.dataset.syncState === 'offline'",
                timeout=5000,
            )

            for stage_key, expected_slug in (
                ("00", "stage_00_intake_router_canonical_json/code.html"),
                ("01", "stage_01_build_solution_planner_01b/code.html"),
                ("02", "stage_02_build_doc_executor_02b/code.html"),
                ("03-m1", "stage_03_rev_invoicer_mode_1_mode_2/code.html"),
            ):
                page.evaluate(f"navigateTo(STAGE_ROUTES[{json.dumps(stage_key)}])")
                page.wait_for_url(f"**/{expected_slug}**", timeout=8000)
                page.wait_for_selector("#fd-sync-status-badge", state="visible", timeout=5000)
                assert page.locator("#fd-sync-status-badge").get_attribute("data-sync-state") == "offline"

            # 3. Edit matter state offline -> verify localStorage, queue, and badge pending count
            page.evaluate(
                """() => {
                    saveState({ nickname: 'Offline Field Rig' }, 'Offline nickname edit');
                    saveState({ gates: { '00': 'LOCKED' } }, 'Offline gate 00 lock');
                }"""
            )
            page.wait_for_function(
                "() => document.getElementById('fd-sync-status-badge')?.dataset.pendingCount === '2'",
                timeout=5000,
            )
            badge_text_offline = page.locator("#fd-sync-status-badge").inner_text().strip()
            assert "OFFLINE" in badge_text_offline
            assert "2" in badge_text_offline

            # 4. Restore connectivity -> automatic FIFO replay drains queue & persists to SQLite backend
            context.set_offline(False)
            page.wait_for_function(
                "() => { const b = document.getElementById('fd-sync-status-badge'); return b && b.dataset.syncState === 'online' && b.dataset.pendingCount === '0'; }",
                timeout=8000,
            )

            server_state = db.get_state("internal", "MAT-20261216-001")
            assert server_state["nickname"] == "Offline Field Rig"
            assert server_state["gates"].get("00") == "LOCKED"
            assert page_errors == [], f"Unexpected page errors: {page_errors}"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_sw_offline_primary_button_contrast_regression() -> None:
    """Verify sw.js offline 503 Retry button uses high-contrast sky-blue primary colors."""
    sw_js = (DASHBOARD_DIR / "sw.js").read_text(encoding="utf-8")
    sw_js_lower = sw_js.lower()

    assert "#0284c7" not in sw_js_lower, (
        "sw.js must not use low-contrast #0284C7 (4.09:1 with #FFFFFF fails WCAG 2.2 AA 4.5:1)"
    )
    assert "#0369a1" not in sw_js_lower, (
        "sw.js must not use #0369A1 for .btn-primary:hover (2.99:1 card-boundary dip against #111827)"
    )
    assert ".btn-primary{background:#38BDF8;color:#0B0F1A}" in sw_js
    assert ".btn-primary:hover{background:#7DD3FC}" in sw_js
    assert ".btn:focus-visible{outline:2px solid #38BDF8;outline-offset:2px}" in sw_js
