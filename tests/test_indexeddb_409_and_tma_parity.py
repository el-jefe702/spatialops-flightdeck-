"""Regression tests for IndexedDB 409 conflict preservation/modal resolution and TMA parity."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
TMA_HTML = DASHBOARD_DIR / "tma.html"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    res = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


_SHARED_HARNESS = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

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
            _stores: stores,
            objectStoreNames: {{ contains: (s) => stores.has(s) }},
            createObjectStore(s) {{
              const map = new Map();
              map._seq = 0;
              stores.set(s, map);
              return map;
            }},
            transaction(s) {{
              const storeMap = stores.get(s) || new Map();
              const tx = {{
                oncomplete: null,
                objectStore() {{
                  return {{
                    add(val) {{
                      const r = makeReq();
                      storeMap._seq = (storeMap._seq || 0) + 1;
                      const id = storeMap._seq;
                      const rec = Object.assign({{}}, val, {{ id }});
                      storeMap.set(id, rec);
                      r._succeed(id);
                      Promise.resolve().then(() => {{ if (typeof tx.oncomplete === 'function') tx.oncomplete(); }});
                      return r;
                    }},
                    getAll() {{
                      const r = makeReq();
                      r._succeed(Array.from(storeMap.values()));
                      return r;
                    }},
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
                    }}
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

function makeClassList(el) {{
  return {{
    add(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.add(c));
      el.className = Array.from(set).join(' ');
    }},
    remove(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.delete(c));
      el.className = Array.from(set).join(' ');
    }},
    toggle(c, force) {{
      const has = this.contains(c);
      const next = force !== undefined ? Boolean(force) : !has;
      if (next) this.add(c); else this.remove(c);
      return next;
    }},
    contains(c) {{
      return (el.className || '').split(/\\s+/).includes(c);
    }}
  }};
}}

function createElement(tag) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    value: '',
    title: '',
    type: '',
    href: '',
    download: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    style: {{ setProperty() {{}} }},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    removeChild(child) {{
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      if (child) child.parentElement = null;
      return child;
    }},
    contains(node) {{
      if (node === this) return true;
      return this.children.some(c => c.contains && c.contains(node));
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}}, stopPropagation() {{}} }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{}},
    querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(this, sel); }},
    closest() {{ return null; }}
  }};
  el.classList = makeClassList(el);
  let _textContent = '';
  Object.defineProperty(el, 'textContent', {{
    configurable: true,
    get() {{ return _textContent; }},
    set(v) {{ _textContent = String(v == null ? '' : v); this.children = []; }}
  }});
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel.includes('[')) {{
    const m = sel.match(/\\[([a-z0-9-]+)(?:=["']?([^"'\\]]+)["']?)?\\]/i);
    if (m) {{
      const key = m[1].replace(/^data-/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      const val = el.dataset[key] !== undefined ? el.dataset[key] : el.attributes[m[1]];
      if (m[2] !== undefined) return String(val) === m[2];
      return val !== undefined;
    }}
  }}
  return el.tagName === sel.toUpperCase();
}}

function queryAll(root, sel) {{
  const out = [];
  function walk(node) {{
    if (!node || !node.children) return;
    for (const c of node.children) {{
      if (matchesSel(c, sel)) out.push(c);
      walk(c);
    }}
  }}
  walk(root);
  return out;
}}

function makeEnv(opts) {{
  const storage = {{}};
  const idb = createMockIndexedDB();
  const body = createElement('body');
  const docEl = {{ dataset: Object.assign({{}}, (opts && opts.dataset) || {{}}), style: {{ setProperty() {{}} }}, classList: makeClassList({{ className: '' }}) }};
  const winListeners = {{}};
  const createdUrls = [];
  const revokedUrls = [];
  const win = {{
    navigator: {{ onLine: opts && opts.onLine !== undefined ? opts.onLine : true }},
    location: {{
      pathname: (opts && opts.pathname) || '/tma.html',
      search: (opts && opts.search) || '',
      hash: '',
      hostname: (opts && opts.hostname) || 'localhost',
      href: 'http://localhost' + ((opts && opts.pathname) || '/tma.html')
    }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    indexedDB: idb,
    Telegram: (opts && opts.Telegram) || undefined,
    matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
    addEventListener(evt, fn) {{
      if (!winListeners[evt]) winListeners[evt] = [];
      winListeners[evt].push(fn);
    }},
    dispatchEvent() {{}},
    history: {{ replaceState() {{}} }}
  }};
  const doc = {{
    readyState: 'complete',
    documentElement: docEl,
    body,
    createElement,
    getElementById(id) {{ return queryAll(body, '#' + id)[0] || null; }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener() {{}},
    removeEventListener() {{}}
  }};
  const URLStub = {{
    createObjectURL(blob) {{
      const u = 'blob:mock/' + (createdUrls.length + 1);
      createdUrls.push({{ url: u, blob }});
      return u;
    }},
    revokeObjectURL(u) {{ revokedUrls.push(u); }}
  }};
  const sandbox = {{
    window: win,
    document: doc,
    navigator: win.navigator,
    localStorage: win.localStorage,
    indexedDB: idb,
    URL: URLStub,
    Blob: function(parts) {{ this.parts = parts; }},
    URLSearchParams,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: (opts && opts.fetch) || (async () => ({{ ok: true, status: 200, text: async () => '{{}}', json: async () => ({{}}) }})),
    setTimeout, clearTimeout, Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent, decodeURIComponent
  }};
  win.window = win;
  win.document = doc;
  win.fetch = sandbox.fetch;
  vm.createContext(sandbox);
  return {{ sandbox, win, doc, body, idb, createdUrls, revokedUrls }};
}}
"""


def test_tma_html_wires_branding_slots_and_hides_internal_env_vars_and_domains() -> None:
    html = TMA_HTML.read_text(encoding="utf-8")

    # flightdeck-branding.js loaded after flightdeck-core.js and before flightdeck-tma-app.js
    assert '<script src="/assets/flightdeck-branding.js?v=3" defer></script>' in html
    assert html.index("/assets/flightdeck-core.js") < html.index("/assets/flightdeck-branding.js")
    assert html.index("/assets/flightdeck-branding.js") < html.index("/assets/flightdeck-tma-app.js")

    # Header brand slots wired for flightdeck-branding.js
    assert 'data-brand-slot="topbar-emblem"' in html
    assert 'data-brand-slot="topbar-title"' in html
    assert 'data-brand-slot="topbar-subtitle"' in html

    # No leaked internal env vars or internal domains in tma.html
    for forbidden in (
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ALLOWED_USER_IDS",
        "defiantfungi.com",
        "spatialops.llc",
        "<code>.env</code>",
    ):
        assert forbidden not in html, f"tma.html must not expose {forbidden!r}"


def test_brand_publisher_rewrites_spatialops_and_legacy_defiantfungi_tma_urls() -> None:
    from backend import brand_publisher

    template_html = (
        "<html><head><title>Portal</title></head><body>"
        '<a href="https://fd.spatialops.llc/tma">Portal Primary</a>'
        '<a href="https://flightdeck.spatialops.llc/tma">Mobile Primary</a>'
        '<a href="https://fd.defiantfungi.com/tma">Portal Legacy</a>'
        '<a href="https://flightdeck.defiantfungi.com/tma">Mobile Legacy</a>'
        "</body></html>"
    )
    rendered = brand_publisher.render_tenant_html(
        "acme-ops",
        {
            "display_name": "Acme Ops",
            "tagline": "ACME FIELD OPERATIONS",
            "background": "#0F172A",
        },
        template_html,
        page_name="tma.html",
    )
    assert rendered.count('href="/tma"') == 4
    for host in (
        "fd.spatialops.llc",
        "flightdeck.spatialops.llc",
        "fd.defiantfungi.com",
        "flightdeck.defiantfungi.com",
    ):
        assert host not in rendered


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_indexeddb_409_preserves_mutation_halts_matter_and_resolves_via_modal() -> None:
    script = _SHARED_HARNESS + """
(async () => {
  let online = false;
  const fetchCalls = [];
  const env = makeEnv({
    dataset: { tenantId: 'wl-tenant', tenantSlug: 'wl-tenant' },
    onLine: false,
    fetch: async (url, opts) => {
      if (!online) throw new Error('offline');
      fetchCalls.push({ url, method: opts && opts.method, body: opts && opts.body });
      if (url === '/api/state' && opts && opts.method === 'POST') {
        const body = JSON.parse(opts.body);
        if (body.matter_id === 'MAT-20261227-001' && body.base_updated_at === '2026-12-27T01:00:00Z') {
          return {
            ok: false,
            status: 409,
            text: async () => JSON.stringify({
              error: 'STATE_CONFLICT',
              message: 'Newer server revision exists',
              base_updated_at: '2026-12-27T01:00:00Z',
              server_updated_at: '2026-12-27T01:15:00Z',
              server_state: {
                matter_id: 'MAT-20261227-001',
                intake_summary: 'Office updated scope',
                updated_at: '2026-12-27T01:15:00Z',
                gates: { '00': 'LOCKED' }
              }
            })
          };
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({ matter_id: body.matter_id, updated_at: '2026-12-27T01:30:00Z' })
        };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    }
  });

  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), env.sandbox, { filename: 'flightdeck-core.js' });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261227-001', intake_summary: 'Initial' });

  // Queue two edits for MAT-001 (1st hits 409, 2nd must be halted) and one for MAT-002 (must still replay)
  await env.sandbox.apiFetch('/api/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      matter_id: 'MAT-20261227-001',
      intake_summary: 'Field offline edit A',
      base_updated_at: '2026-12-27T01:00:00Z'
    })
  });
  await env.sandbox.apiFetch('/api/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      matter_id: 'MAT-20261227-001',
      intake_summary: 'Field offline edit B (halted)'
    })
  });
  await env.sandbox.apiFetch('/api/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      matter_id: 'MAT-20261227-002',
      intake_summary: 'Other matter edit'
    })
  });

  online = true;
  env.win.navigator.onLine = true;
  const replayRes = await env.sandbox.replayOfflineQueue('wl-tenant');
  const firstReplayCalls = fetchCalls.map(c => c.body ? JSON.parse(c.body).intake_summary : c.url);
  const afterReplayItems = await env.sandbox.readOfflineMutations('wl-tenant');
  const conflict = env.sandbox.getMatterConflict('MAT-20261227-001');
  const diffReport = env.sandbox.computeConflictFieldDiff('MAT-20261227-001');

  // Resolve via Keep Mine -> retries linked IndexedDB mutation without base_updated_at and deletes it
  env.sandbox.openConflictResolutionModal({ matterId: 'MAT-20261227-001' });
  env.doc.getElementById('fd-conflict-keep-mine-btn').click();
  await new Promise(r => setTimeout(r, 30));
  const afterKeepMineItems = await env.sandbox.readOfflineMutations('wl-tenant');
  const conflictAfterKeepMine = env.sandbox.getMatterConflict('MAT-20261227-001');

  // Now queue another 409 and resolve via Accept Server -> clears IndexedDB mutation for that matter
  online = false;
  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      matter_id: 'MAT-20261227-001',
      intake_summary: 'Stale edit 2',
      base_updated_at: '2026-12-27T01:00:00Z'
    })
  });
  online = true;
  env.win.navigator.onLine = true;
  await env.sandbox.replayOfflineQueue('wl-tenant');
  const pendingBeforeAccept = await env.sandbox.getPendingMutationCount('wl-tenant');
  env.sandbox.openConflictResolutionModal({ matterId: 'MAT-20261227-001' });
  env.doc.getElementById('fd-conflict-accept-server-btn').click();
  await new Promise(r => setTimeout(r, 30));
  const pendingAfterAccept = await env.sandbox.getPendingMutationCount('wl-tenant');
  const conflictAfterAccept = env.sandbox.getMatterConflict('MAT-20261227-001');

  process.stdout.write(JSON.stringify({
    replayRes,
    firstReplayCalls,
    afterReplayCount: afterReplayItems.length,
    conflictSource: conflict ? conflict.source : null,
    conflictMutationId: conflict ? conflict.offlineMutationId : null,
    diffKeys: diffReport.diffs.map(d => d.key),
    afterKeepMineCount: afterKeepMineItems.length,
    conflictAfterKeepMine,
    pendingBeforeAccept,
    pendingAfterAccept,
    conflictAfterAccept
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["replayRes"]["conflicts"] == 1
    assert out["replayRes"]["replayed"] == 1
    assert out["replayRes"]["droppedClientError"] == 0
    assert out["replayRes"]["remaining"] == 2
    assert out["replayRes"]["conflictMatterId"] == "MAT-20261227-001"
    # Second edit for MAT-001 was halted during first replay; MAT-002 still replayed
    assert out["firstReplayCalls"] == ["Field offline edit A", "Other matter edit"]
    assert out["conflictSource"] == "indexeddb"
    assert out["conflictMutationId"] is not None
    assert "intake_summary" in out["diffKeys"]
    # Keep Mine removed the linked mutation and cleared conflict
    assert out["afterKeepMineCount"] == 1
    assert out["conflictAfterKeepMine"] is None
    # Accept Server cleared the conflicted IndexedDB mutation for MAT-001
    assert out["pendingBeforeAccept"] == 1
    assert out["pendingAfterAccept"] == 0
    assert out["conflictAfterAccept"] is None


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_tma_sync_queue_never_shows_false_synced_toast_and_plain_conflict_copy() -> None:
    script = _SHARED_HARNESS + """
(async () => {
  let replayScenario = 'conflict';
  const env = makeEnv({
    dataset: { tenantId: 'tma-t1', tenantSlug: 'tma-t1' },
    search: '?matter=MAT-20261227-010',
    fetch: async (url) => {
      if (url.startsWith('/api/matters')) {
        return { ok: true, status: 200, text: async () => JSON.stringify({ items: [{ matter_id: 'MAT-20261227-010', nickname: 'Rig', entity: 'Client', isolated: true, selectedStage: '00' }] }) };
      }
      if (url.startsWith('/api/health')) return { ok: true, status: 200, text: async () => JSON.stringify({ status: 'healthy' }) };
      if (url.startsWith('/api/auth/whoami')) return { ok: true, status: 200, text: async () => JSON.stringify({ auth_method: 'telegram', user_id: 'u1' }) };
      return { ok: true, status: 200, text: async () => '{}' };
    }
  });

  [
    ['div', 'tma-conflict-banner'],
    ['span', 'tma-conflict-banner-text'],
    ['button', 'tma-btn-review-conflict'],
    ['div', 'tma-diag-conflict-row'],
    ['span', 'tma-diag-conflict'],
    ['button', 'tma-btn-status-review-conflict'],
    ['span', 'tma-diag-queue'],
    ['button', 'tma-btn-sync-queue'],
    ['div', 'tma-toast']
  ].forEach(([tag, id]) => {
    const el = createElement(tag);
    el.id = id;
    env.body.appendChild(el);
  });

  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), env.sandbox, { filename: 'flightdeck-core.js' });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261227-010' });

  let modalOpens = 0;
  env.win.openConflictResolutionModal = () => { modalOpens += 1; return Promise.resolve({ action: 'cancel' }); };
  env.win.replayOfflineQueue = () => {
    if (replayScenario === 'conflict') {
      return Promise.resolve({ replayed: 0, droppedAuth: 0, droppedClientError: 0, conflicts: 1, conflictMatterId: 'MAT-20261227-010', remaining: 1 });
    }
    if (replayScenario === 'dropped_client') {
      return Promise.resolve({ replayed: 0, droppedAuth: 0, droppedClientError: 2, conflicts: 0, remaining: 0 });
    }
    if (replayScenario === 'dropped_auth') {
      return Promise.resolve({ replayed: 0, droppedAuth: 1, droppedClientError: 0, conflicts: 0, remaining: 0 });
    }
    if (replayScenario === 'remaining') {
      return Promise.resolve({ replayed: 0, droppedAuth: 0, droppedClientError: 0, conflicts: 0, remaining: 3 });
    }
    return Promise.resolve({ replayed: 2, droppedAuth: 0, droppedClientError: 0, conflicts: 0, remaining: 0 });
  };

  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-tma-app.js', 'utf8'), env.sandbox, { filename: 'flightdeck-tma-app.js' });
  await new Promise(r => setTimeout(r, 20));

  // Verify plain conflict copy (no raw STATE_CONFLICT)
  env.sandbox.setMatterConflict('MAT-20261227-010', { message: 'Diverged', serverState: { matter_id: 'MAT-20261227-010' } });
  env.win.FlightDeckTmaApp.renderConflictUi();
  const diagConflictText = env.doc.getElementById('tma-diag-conflict').textContent;
  env.sandbox.setMatterConflict('MAT-20261227-010', null);

  const syncBtn = env.doc.getElementById('tma-btn-sync-queue');
  const toastEl = env.doc.getElementById('tma-toast');

  // 1. Replay conflict -> opens modal, no synced toast
  replayScenario = 'conflict';
  toastEl.textContent = '';
  syncBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const afterConflict = { modalOpens, toast: toastEl.textContent, cls: toastEl.className };

  // 2. Dropped client error -> error toast with count
  replayScenario = 'dropped_client';
  toastEl.textContent = '';
  syncBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const afterDroppedClient = { toast: toastEl.textContent, cls: toastEl.className };

  // 3. Dropped auth -> error toast with count
  replayScenario = 'dropped_auth';
  toastEl.textContent = '';
  syncBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const afterDroppedAuth = { toast: toastEl.textContent, cls: toastEl.className };

  // 4. Remaining > 0 -> error toast with count
  replayScenario = 'remaining';
  toastEl.textContent = '';
  syncBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const afterRemaining = { toast: toastEl.textContent, cls: toastEl.className };

  // 5. Clean sync -> ok toast
  replayScenario = 'ok';
  toastEl.textContent = '';
  syncBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const afterOk = { toast: toastEl.textContent, cls: toastEl.className };

  process.stdout.write(JSON.stringify({
    diagConflictText,
    afterConflict,
    afterDroppedClient,
    afterDroppedAuth,
    afterRemaining,
    afterOk
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert "STATE_CONFLICT" not in out["diagConflictText"]
    assert "Review required" in out["diagConflictText"]

    assert out["afterConflict"]["modalOpens"] == 1
    assert "Offline queue synced" not in out["afterConflict"]["toast"]

    assert "is-error" in out["afterDroppedClient"]["cls"]
    assert "2" in out["afterDroppedClient"]["toast"]
    assert "Offline queue synced" not in out["afterDroppedClient"]["toast"]

    assert "is-error" in out["afterDroppedAuth"]["cls"]
    assert "1" in out["afterDroppedAuth"]["toast"]

    assert "is-error" in out["afterRemaining"]["cls"]
    assert "3" in out["afterRemaining"]["toast"]

    assert "is-ok" in out["afterOk"]["cls"]
    assert out["afterOk"]["toast"] == "Offline queue synced"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_tma_client_entity_stage03_actions_busy_progress_and_deliverable_downloads() -> None:
    script = _SHARED_HARNESS + """
(async () => {
  const requests = [];
  const mainBtnProgressCalls = [];
  const filesFixture = Array.from({ length: 10 }, (_, idx) => ({ name: 'Deliverable_' + (idx + 1) + '.pdf' }));

  const env = makeEnv({
    dataset: { tenantId: 'acme-wl', tenantSlug: 'acme-wl' },
    search: '?view=pipeline&matter=MAT-20261227-020',
    Telegram: {
      WebApp: {
        initData: 'user=%7B%22id%22%3A42%7D&hash=abc123',
        platform: 'ios',
        ready() {},
        expand() {},
        MainButton: {
          setText() {},
          show() {},
          onClick() {},
          showProgress(leaveActive) { mainBtnProgressCalls.push('show:' + Boolean(leaveActive)); },
          hideProgress() { mainBtnProgressCalls.push('hide'); }
        },
        BackButton: { show() {}, hide() {}, onClick() {} }
      }
    },
    fetch: async (url, opts) => {
      requests.push({ url, method: (opts && opts.method) || 'GET', headers: (opts && opts.headers) || {}, body: opts && opts.body });
      if (url.startsWith('/api/matters')) {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            items: [{ matter_id: 'MAT-20261227-020', nickname: 'Client Job', entity: 'Client', isolated: true, selectedStage: '03-m1', pricing_tier: 'PARTNER_25', quote_usd: 1500 }]
          })
        };
      }
      if (url.startsWith('/api/state?')) {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: 'MAT-20261227-020',
            nickname: 'Client Job',
            entity: 'Client',
            isolated: true,
            selectedStage: '03-m1',
            pricing_tier: 'PARTNER_25',
            quote_usd: 1500,
            gates: { '00': 'LOCKED', '01': 'CLEARED', '02': 'CLEARED', '02c': 'CLEARED', '03-m1': 'UNAPPROVED' }
          })
        };
      }
      if (url.startsWith('/api/stage02/files')) {
        return { ok: true, status: 200, text: async () => JSON.stringify({ files: filesFixture }) };
      }
      if (url.startsWith('/api/stage02/file?')) {
        return { ok: true, status: 200, blob: async () => ({ size: 128, type: 'application/pdf' }) };
      }
      if (url === '/api/stage03m1/approve' || url === '/api/stage03m2/invoice') {
        return { ok: true, status: 200, text: async () => JSON.stringify({ status: 'OK' }) };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    }
  });

  [
    ['div', 'tma-entity-grid'],
    ['span', 'tma-intake-iso-badge'],
    ['button', 'tma-btn-toggle-isolation'],
    ['div', 'tma-stage-stepper'],
    ['h2', 'tma-stage-action-title'],
    ['button', 'tma-btn-run-stage-action'],
    ['textarea', 'tma-stage-action-notes'],
    ['div', 'tma-deliverables-list'],
    ['div', 'tma-toast']
  ].forEach(([tag, id]) => {
    const el = createElement(tag);
    el.id = id;
    env.body.appendChild(el);
  });

  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), env.sandbox, { filename: 'flightdeck-core.js' });
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-tma-app.js', 'utf8'), env.sandbox, { filename: 'flightdeck-tma-app.js' });
  await new Promise(r => setTimeout(r, 30));

  // 1. Check Client entity button & forced isolation
  const clientBtn = env.doc.querySelector('[data-entity="Client"]');
  clientBtn.click();
  const isoBadgeAfterClient = env.doc.getElementById('tma-intake-iso-badge').textContent;
  const isoToggleDisabledForClient = env.doc.getElementById('tma-btn-toggle-isolation').disabled;

  // 2. Check Stage 03-m1 and 03-m2 buttons exist in stepper
  const s03m1Btn = env.doc.querySelector('[data-stage-key="03-m1"]');
  const s03m2Btn = env.doc.querySelector('[data-stage-key="03-m2"]');

  // Run 03-m1 approve -> verify busy text, MainButton.showProgress/hideProgress, and /api/stage03m1/approve
  s03m1Btn.click();
  const runBtn = env.doc.getElementById('tma-btn-run-stage-action');
  const labelBefore03m1 = runBtn.textContent;
  runBtn.click();
  const busyTextDuringRun = runBtn.textContent;
  const busyDisabledDuringRun = runBtn.disabled;
  await new Promise(r => setTimeout(r, 30));

  // Switch to 03-m2 and run -> verify /api/stage03m2/invoice
  s03m2Btn.click();
  const labelBefore03m2 = runBtn.textContent;
  runBtn.click();
  await new Promise(r => setTimeout(r, 30));

  // 3. Check deliverables: initially 8 rows + toggle button, clicking toggle reveals all 10
  const initialRowCount = env.doc.querySelectorAll('.tma-file-row').length;
  const toggleBtn = env.doc.getElementById('tma-btn-toggle-deliverables');
  const toggleLabelBefore = toggleBtn ? toggleBtn.textContent : '';
  toggleBtn.click();
  const expandedRowCount = env.doc.querySelectorAll('.tma-file-row').length;

  // 4. Click deliverable button -> authenticated blob download with tenant_id + X-Telegram-Init-Data
  const firstDlBtn = env.doc.querySelector('[data-deliverable-name="Deliverable_1.pdf"]');
  firstDlBtn.click();
  await new Promise(r => setTimeout(r, 30));

  const fileReq = requests.find(r => r.url.startsWith('/api/stage02/file?'));
  const approveReq = requests.find(r => r.url === '/api/stage03m1/approve');
  const invoiceReq = requests.find(r => r.url === '/api/stage03m2/invoice');

  process.stdout.write(JSON.stringify({
    hasClientBtn: Boolean(clientBtn),
    isoBadgeAfterClient,
    isoToggleDisabledForClient,
    has03m1: Boolean(s03m1Btn),
    has03m2: Boolean(s03m2Btn),
    labelBefore03m1,
    busyTextDuringRun,
    busyDisabledDuringRun,
    labelBefore03m2,
    mainBtnProgressCalls,
    hasApproveReq: Boolean(approveReq),
    hasInvoiceReq: Boolean(invoiceReq),
    initialRowCount,
    toggleLabelBefore,
    expandedRowCount,
    fileReqUrl: fileReq ? fileReq.url : '',
    fileReqHeaders: fileReq ? fileReq.headers : {},
    blobDownloadsCount: env.createdUrls.length
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["hasClientBtn"] is True
    assert out["isoBadgeAfterClient"] == "CLIENT-ISOLATED"
    assert out["isoToggleDisabledForClient"] is True

    assert out["has03m1"] is True
    assert out["has03m2"] is True
    assert "Approve" in out["labelBefore03m1"]
    assert "Running" in out["busyTextDuringRun"]
    assert out["busyDisabledDuringRun"] is True
    assert "Invoice" in out["labelBefore03m2"]
    assert out["hasApproveReq"] is True
    assert out["hasInvoiceReq"] is True
    assert out["mainBtnProgressCalls"] == ["show:true", "hide", "show:true", "hide"]

    assert out["initialRowCount"] == 8
    assert "10" in out["toggleLabelBefore"] and "2 more" in out["toggleLabelBefore"]
    assert out["expandedRowCount"] == 10

    assert "tenant_id=acme-wl" in out["fileReqUrl"]
    assert out["fileReqHeaders"].get("X-Telegram-Init-Data") == "user=%7B%22id%22%3A42%7D&hash=abc123"
    assert out["fileReqHeaders"].get("X-Tenant-Id") == "acme-wl"
    assert out["blobDownloadsCount"] == 1


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    def _rel_lum(hex_color: str) -> float:
        h = hex_color.lstrip("#")
        channels = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
        linear = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    l1, l2 = _rel_lum(fg_hex), _rel_lum(bg_hex)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_tma_light_theme_conflict_controls_contrast_overrides() -> None:
    tma_css = (ASSETS_DIR / "flightdeck-tma.css").read_text(encoding="utf-8")
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")

    def _rule_body(css: str, selector_regex: str) -> str:
        match = re.search(selector_regex + r"\s*\{([^}]*)\}", css, re.DOTALL)
        assert match is not None, f"Missing CSS rule matching {selector_regex}"
        return match.group(1)

    # 1. TMA light-theme banner and status conflict row overrides
    light_banner = _rule_body(tma_css, r"html\.fd-tma-light\s+\.tma-conflict-banner")
    assert "background: #FEF2F2;" in light_banner
    assert "border-color: rgba(185, 28, 28, 0.45);" in light_banner

    light_banner_title = _rule_body(tma_css, r"html\.fd-tma-light\s+\.tma-conflict-banner-title")
    assert "color: #991B1B;" in light_banner_title

    light_kv_row = _rule_body(tma_css, r"html\.fd-tma-light\s+\.tma-kv-row-error")
    assert "background: #FEF2F2;" in light_kv_row
    assert "border-color: rgba(185, 28, 28, 0.45);" in light_kv_row

    light_kv_val = _rule_body(tma_css, r"html\.fd-tma-light\s+\.tma-kv-row-error\s+\.tma-kv-val")
    assert "color: #991B1B;" in light_kv_val

    # 2. TMA light-theme danger button overrides
    light_danger_btn = _rule_body(tma_css, r"html\.fd-tma-light\s+\.tma-btn-danger")
    assert "color: #FFFFFF;" in light_danger_btn

    light_danger_btn_states = _rule_body(
        tma_css,
        r"html\.fd-tma-light\s+\.tma-btn-danger:hover,\s*html\.fd-tma-light\s+\.tma-btn-danger:focus-visible",
    )
    assert "border-color: #7F1D1D;" in light_danger_btn_states

    # Dark-theme base rules remain intact
    dark_danger_btn = _rule_body(tma_css, r"(?<!html\.fd-tma-light )\.tma-btn-danger")
    assert "color: #0B0A10;" in dark_danger_btn
    dark_banner = _rule_body(tma_css, r"(?<!html\.fd-tma-light )\.tma-conflict-banner")
    assert "background: rgba(127, 29, 29, 0.24);" in dark_banner

    # 3. Conflict modal empty-state foreground pinned inside dark .fd-conflict-table-wrap
    conflict_empty = _rule_body(polish_css, r"\.fd-conflict-empty")
    assert "var(--fd-text-secondary" not in conflict_empty
    assert "color: #CBD5E1;" in conflict_empty
    wrapped_empty = _rule_body(polish_css, r"\.fd-conflict-table-wrap\s+\.fd-conflict-empty")
    assert "color: #CBD5E1;" in wrapped_empty
    tma_modal_empty = _rule_body(
        tma_css,
        r'body\[data-tma-app="true"\]\s+\.fd-modal-body\s+\.fd-conflict-table-wrap\s+\.fd-conflict-empty',
    )
    assert "color: #CBD5E1;" in tma_modal_empty

    # 4. Verify WCAG 2.2 AA (>= 4.5:1) contrast on all four TMA light-mode conflict surfaces
    assert _contrast_ratio("#991B1B", "#FEF2F2") >= 4.5  # .tma-conflict-banner-title & .tma-kv-row-error .tma-kv-val
    assert _contrast_ratio("#0F172A", "#FEF2F2") >= 4.5  # .tma-conflict-banner body copy
    assert _contrast_ratio("#FFFFFF", "#B91C1C") >= 4.5  # .tma-btn-danger on light --tma-danger
    assert _contrast_ratio("#CBD5E1", "#0B0A10") >= 4.5  # .fd-conflict-empty on .fd-conflict-table-wrap


def test_tma_draft_persistence_dirty_guards_and_stage00_409_conflict() -> None:
    """Verify TMA draft save/restore/clear, dirty guards + closing confirmation, base_updated_at, and Stage 00 409."""
    script = _SHARED_HARNESS + r"""
(async () => {
  const sharedStorage = {};

  function buildTmaEnv(opts) {
    const o = opts || {};
    const requests = [];
    const closingCalls = [];
    const env = makeEnv({ pathname: '/tma.html', search: o.search || '' });
    // Share localStorage across simulated WebView reloads
    env.win.localStorage = {
      getItem(k) { return Object.prototype.hasOwnProperty.call(sharedStorage, k) ? sharedStorage[k] : null; },
      setItem(k, v) { sharedStorage[k] = String(v); },
      removeItem(k) { delete sharedStorage[k]; },
      key(i) { return Object.keys(sharedStorage)[i] || null; },
      get length() { return Object.keys(sharedStorage).length; }
    };
    env.win.history = { replaceState() {} };
    env.sandbox.history = env.win.history;
    env.doc.createElementNS = (_ns, tag) => createElement(tag);

    const ids = [
      'tma-mode-pill', 'tma-mode-pill-text', 'tma-preview-banner',
      'tma-auth-banner', 'tma-auth-banner-title', 'tma-auth-banner-text',
      'tma-conflict-banner', 'tma-conflict-banner-text', 'tma-btn-review-conflict',
      'tma-view-home', 'tma-view-pipeline', 'tma-view-intake', 'tma-view-status',
      'tma-matters-list', 'tma-matters-count', 'tma-pipeline-matter-title',
      'tma-pipeline-entity-badge', 'tma-pipeline-iso-badge', 'tma-pipeline-matter-select',
      'tma-stage-stepper', 'tma-btn-prev-stage', 'tma-btn-next-stage',
      'tma-stage-action-title', 'tma-stage-action-notes', 'tma-btn-run-stage-action',
      'tma-deliverables-list', 'tma-site-photos-list', 'tma-photo-count-text',
      'tma-photo-count-badge', 'tma-stage02c-photo-warning',
      'tma-intake-form', 'tma-entity-grid', 'tma-intake-iso-badge', 'tma-btn-toggle-isolation',
      'tma-intake-title', 'tma-intake-scope', 'tma-btn-submit-intake',
      'tma-diag-api', 'tma-diag-auth', 'tma-diag-telegram', 'tma-diag-queue',
      'tma-diag-conflict-row', 'tma-diag-conflict', 'tma-btn-status-review-conflict',
      'tma-btn-sync-queue', 'tma-troubleshoot-card', 'tma-toast'
    ];
    ids.forEach((id) => {
      const el = createElement(id.includes('notes') || id.includes('scope') ? 'textarea' : (id.includes('title') ? 'input' : 'div'));
      el.id = id;
      if (id.includes('banner') || id === 'tma-toast') el.hidden = true;
      env.doc.body.appendChild(el);
    });
    env.doc.body.dataset.tmaApp = 'true';

    if (o.inTelegram !== false) {
      env.win.Telegram = {
        WebApp: {
          initData: 'user=%7B%22id%22%3A77%7D&hash=sig',
          platform: 'ios',
          ready() {},
          expand() {},
          onEvent() {},
          enableClosingConfirmation() { closingCalls.push('enable'); },
          disableClosingConfirmation() { closingCalls.push('disable'); },
          BackButton: { show() {}, hide() {}, onClick() {} },
          MainButton: { setText() {}, show() {}, hide() {}, onClick() {}, showProgress() {}, hideProgress() {} },
          HapticFeedback: { impactOccurred() {} }
        }
      };
    }

    env.win.fetch = (url, fetchOpts) => {
      const method = (fetchOpts && fetchOpts.method) || 'GET';
      const bodyObj = fetchOpts && typeof fetchOpts.body === 'string' ? JSON.parse(fetchOpts.body) : null;
      requests.push({ url: String(url), method, body: bodyObj });
      if (typeof o.fetchHandler === 'function') {
        const custom = o.fetchHandler(String(url), method, bodyObj);
        if (custom) return Promise.resolve(custom);
      }
      if (String(url).startsWith('/api/matters') && method === 'GET') {
        return Promise.resolve({
          ok: true, status: 200, headers: { get: () => 'application/json' },
          json: () => Promise.resolve([{ matter_id: 'MAT-20261231-101', entity: 'SpatialOps', selectedStage: '00', updated_at: '2026-12-31T10:00:00Z' }]),
          text: () => Promise.resolve(JSON.stringify([{ matter_id: 'MAT-20261231-101', entity: 'SpatialOps', selectedStage: '00', updated_at: '2026-12-31T10:00:00Z' }]))
        });
      }
      if (String(url).startsWith('/api/state') && method === 'GET') {
        const stateResp = o.stateResponse || {
          matter_id: 'MAT-20261231-101',
          entity: 'SpatialOps',
          selectedStage: '00',
          intake_summary: 'Initial brief',
          updated_at: '2026-12-31T10:00:00Z',
          gates: {}
        };
        return Promise.resolve({
          ok: true, status: 200, headers: { get: () => 'application/json' },
          json: () => Promise.resolve(stateResp),
          text: () => Promise.resolve(JSON.stringify(stateResp))
        });
      }
      if (String(url).startsWith('/api/stage02/files')) {
        return Promise.resolve({
          ok: true, status: 200, headers: { get: () => 'application/json' },
          json: () => Promise.resolve({ files: [] }),
          text: () => Promise.resolve(JSON.stringify({ files: [] }))
        });
      }
      return Promise.resolve({
        ok: true, status: 200, headers: { get: () => 'application/json' },
        json: () => Promise.resolve({ ok: true, matter_id: 'MAT-20261231-202', updated_at: '2026-12-31T12:00:00Z' }),
        text: () => Promise.resolve(JSON.stringify({ ok: true, matter_id: 'MAT-20261231-202', updated_at: '2026-12-31T12:00:00Z' }))
      });
    };

    env.sandbox.fetch = env.win.fetch;
    env.sandbox.localStorage = env.win.localStorage;
    if (env.win.Telegram) env.sandbox.Telegram = env.win.Telegram;
    vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), env.sandbox, { filename: 'flightdeck-core.js' });
    vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-tma-app.js', 'utf8'), env.sandbox, { filename: 'flightdeck-tma-app.js' });
    return { env, requests, closingCalls };
  }

  // 1. Verify window exports, draft save, dirty guard, and Telegram closing confirmation
  let failNextPost = false;
  const run1 = buildTmaEnv({
    inTelegram: true,
    fetchHandler(url, method) {
      if (url === '/api/matters' && method === 'POST' && failNextPost) {
        return {
          ok: false, status: 500, headers: { get: () => 'application/json' },
          json: () => Promise.resolve({ error: 'SERVER_ERROR', message: 'Temporary failure' }),
          text: () => Promise.resolve(JSON.stringify({ error: 'SERVER_ERROR', message: 'Temporary failure' }))
        };
      }
      return null;
    }
  });
  await new Promise((r) => setTimeout(r, 30));

  const exportsOk = (
    typeof run1.env.win.setMatterConflict === 'function' &&
    typeof run1.env.win.setMatterUpdatedAt === 'function' &&
    typeof run1.env.win.getMatterSyncMeta === 'function'
  );

  // Type intake fields -> saves draft, marks dirty, enables closing confirmation
  const titleEl1 = run1.env.doc.getElementById('tma-intake-title');
  const scopeEl1 = run1.env.doc.getElementById('tma-intake-scope');
  titleEl1.value = 'Bracket Rev C';
  titleEl1.dispatch('input');
  scopeEl1.value = 'CNC 6061 aluminum bracket';
  scopeEl1.dispatch('input');
  const dirtyAfterIntakeInput = run1.env.win.hasUnsavedChanges();

  // Failed intake submit must NOT clear inputs or draft
  failNextPost = true;
  run1.env.doc.getElementById('tma-intake-form').dispatch('submit');
  await new Promise((r) => setTimeout(r, 30));
  const intakeKeptOnError = titleEl1.value === 'Bracket Rev C' && Boolean(run1.env.win.loadDraft('tma_intake', 'form'));

  // Load matter detail -> syncs updated_at via setMatterUpdatedAt
  await run1.env.win.FlightDeckTmaApp.loadMatterDetail('MAT-20261231-101');
  const syncedUpdatedAt = run1.env.win.getMatterSyncMeta('MAT-20261231-101').updated_at;

  // Type Stage 00 notes -> saved per matter+stage, survives renderPipelineView re-render
  const notesEl1 = run1.env.doc.getElementById('tma-stage-action-notes');
  notesEl1.value = 'Stage 00 field measurement notes';
  notesEl1.dispatch('input');
  // Trigger pipeline re-render on same matter+stage (e.g., via activeMatter update)
  await run1.env.win.FlightDeckTmaApp.loadMatterDetail('MAT-20261231-101');
  const notesSurvivedRerender = notesEl1.value === 'Stage 00 field measurement notes';

  // 2. Simulate WebView reload -> intake draft and stage 00 note draft restore cleanly
  let statePostMode = '409';
  const run2 = buildTmaEnv({
    inTelegram: true,
    fetchHandler(url, method, body) {
      if (url === '/api/state' && method === 'POST' && statePostMode === '409') {
        const conflictBody = {
          code: 'STATE_CONFLICT',
          error: 'STATE_CONFLICT',
          message: 'Matter updated by another session',
          base_updated_at: body && body.base_updated_at,
          server_updated_at: '2026-12-31T10:30:00Z',
          server_state: {
            matter_id: 'MAT-20261231-101',
            entity: 'SpatialOps',
            selectedStage: '00',
            intake_summary: 'Desktop edited brief',
            updated_at: '2026-12-31T10:30:00Z',
            gates: { '00': 'OPEN' }
          }
        };
        return {
          ok: false, status: 409, headers: { get: () => 'application/json' },
          json: () => Promise.resolve(conflictBody),
          text: () => Promise.resolve(JSON.stringify(conflictBody))
        };
      }
      return null;
    }
  });
  await new Promise((r) => setTimeout(r, 30));

  const restoredTitle = run2.env.doc.getElementById('tma-intake-title').value;
  const restoredScope = run2.env.doc.getElementById('tma-intake-scope').value;
  const dirtyAfterReload = run2.env.win.hasUnsavedChanges();

  // Submit intake successfully -> clears inputs and intake draft
  run2.env.doc.getElementById('tma-intake-form').dispatch('submit');
  await new Promise((r) => setTimeout(r, 30));
  const intakeClearedOnSuccess = (
    run2.env.doc.getElementById('tma-intake-title').value === '' &&
    run2.env.doc.getElementById('tma-intake-scope').value === '' &&
    run2.env.win.loadDraft('tma_intake', 'form') === null
  );

  // Switch back to MAT-20261231-101 -> restores Stage 00 note draft
  await run2.env.win.FlightDeckTmaApp.loadMatterDetail('MAT-20261231-101');
  const notesEl2 = run2.env.doc.getElementById('tma-stage-action-notes');
  const restoredStageNotes = notesEl2.value;

  // Execute Stage 00 action -> sends base_updated_at and receives HTTP 409 STATE_CONFLICT
  run2.env.doc.getElementById('tma-btn-run-stage-action').click();
  await new Promise((r) => setTimeout(r, 40));

  const stage00ConflictPost = run2.requests.find((r) => r.url === '/api/state' && r.method === 'POST');
  const notesIntactAfter409 = notesEl2.value === 'Stage 00 field measurement notes';
  const draftIntactAfter409 = Boolean(run2.env.win.loadDraft('MAT-20261231-101', 'tma_stage_notes_00'));
  const conflictRecord = run2.env.win.getMatterConflict('MAT-20261231-101');
  const conflictBannerVisible = run2.env.doc.getElementById('tma-conflict-banner').hidden === false;
  const conflictModalOpen = Boolean(run2.env.doc.getElementById('fd-conflict-modal'));

  // Now allow Stage 00 POST to succeed -> clears notes, clears draft, disables closing confirmation
  statePostMode = 'ok';
  run2.env.doc.getElementById('tma-btn-run-stage-action').click();
  await new Promise((r) => setTimeout(r, 40));
  const notesClearedAfterOk = notesEl2.value === '';
  const draftClearedAfterOk = run2.env.win.loadDraft('MAT-20261231-101', 'tma_stage_notes_00') === null;
  const dirtyAfterAllCleared = run2.env.win.hasUnsavedChanges();

  // 3. Omit base_updated_at only when no updated_at exists, and guard closing confirmation in desktop preview mode
  const run3 = buildTmaEnv({
    inTelegram: false,
    stateResponse: { matter_id: 'MAT-20261231-303', entity: 'SpatialOps', selectedStage: '00', gates: {} }
  });
  await new Promise((r) => setTimeout(r, 30));
  await run3.env.win.FlightDeckTmaApp.loadMatterDetail('MAT-20261231-303');
  const notesEl3 = run3.env.doc.getElementById('tma-stage-action-notes');
  notesEl3.value = 'Preview mode note';
  notesEl3.dispatch('input');
  run3.env.doc.getElementById('tma-btn-run-stage-action').click();
  await new Promise((r) => setTimeout(r, 30));
  const noTsPost = run3.requests.find((r) => r.url === '/api/state' && r.method === 'POST');
  const omittedBaseUpdatedAt = Boolean(noTsPost && noTsPost.body && !Object.prototype.hasOwnProperty.call(noTsPost.body, 'base_updated_at'));

  process.stdout.write(JSON.stringify({
    exportsOk,
    dirtyAfterIntakeInput,
    run1ClosingCalls: run1.closingCalls,
    intakeKeptOnError,
    syncedUpdatedAt,
    notesSurvivedRerender,
    restoredTitle,
    restoredScope,
    dirtyAfterReload,
    intakeClearedOnSuccess,
    restoredStageNotes,
    sentBaseUpdatedAt: stage00ConflictPost && stage00ConflictPost.body ? stage00ConflictPost.body.base_updated_at : null,
    notesIntactAfter409,
    draftIntactAfter409,
    hasConflictRecord: Boolean(conflictRecord && conflictRecord.serverUpdatedAt === '2026-12-31T10:30:00Z'),
    conflictBannerVisible,
    conflictModalOpen,
    notesClearedAfterOk,
    draftClearedAfterOk,
    dirtyAfterAllCleared,
    run2ClosingCalls: run2.closingCalls,
    omittedBaseUpdatedAt,
    previewClosingCalls: run3.closingCalls
  }) + '\n');
})();
"""
    out = _run_node(script)
    assert out["exportsOk"] is True
    assert out["dirtyAfterIntakeInput"] is True
    assert "enable" in out["run1ClosingCalls"]
    assert out["intakeKeptOnError"] is True
    assert out["syncedUpdatedAt"] == "2026-12-31T10:00:00Z"
    assert out["notesSurvivedRerender"] is True
    assert out["restoredTitle"] == "Bracket Rev C"
    assert out["restoredScope"] == "CNC 6061 aluminum bracket"
    assert out["dirtyAfterReload"] is True
    assert out["intakeClearedOnSuccess"] is True
    assert out["restoredStageNotes"] == "Stage 00 field measurement notes"
    assert out["sentBaseUpdatedAt"] == "2026-12-31T10:00:00Z"
    assert out["notesIntactAfter409"] is True
    assert out["draftIntactAfter409"] is True
    assert out["hasConflictRecord"] is True
    assert out["conflictBannerVisible"] is True
    assert out["conflictModalOpen"] is True
    assert out["notesClearedAfterOk"] is True
    assert out["draftClearedAfterOk"] is True
    assert out["dirtyAfterAllCleared"] is False
    assert "disable" in out["run2ClosingCalls"]
    assert out["omittedBaseUpdatedAt"] is True
    assert out["previewClosingCalls"] == []

