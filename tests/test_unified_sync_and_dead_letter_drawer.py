"""Unit tests for unified sync status, non-destructive 401/403 pause & resume,
4xx dead-letter retention, and the offline queue recovery drawer across desktop & TMA."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
NODE_BIN = shutil.which("node")

_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');

function makeStorage() {
  const map = new Map();
  return {
    _map: map,
    get length() { return map.size; },
    key(i) { return Array.from(map.keys())[i] || null; },
    getItem(k) { return map.has(k) ? map.get(k) : null; },
    setItem(k, v) { map.set(String(k), String(v)); },
    removeItem(k) { map.delete(String(k)); },
    clear() { map.clear(); }
  };
}

function makeFakeIndexedDB() {
  const dbs = new Map();
  return {
    _dbs: dbs,
    open(name) {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      Promise.resolve().then(() => {
        let storeMap = dbs.get(name);
        const isNew = !storeMap;
        if (!storeMap) {
          storeMap = { nextId: 1, rows: new Map() };
          dbs.set(name, storeMap);
        }
        const db = {
          objectStoreNames: { contains: (n) => n === 'mutations' && !isNew },
          createObjectStore: () => ({}),
          close: () => {},
          transaction: () => ({
            objectStore: () => ({
              add(val) {
                const r = { result: null, onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  const id = storeMap.nextId++;
                  storeMap.rows.set(id, Object.assign({}, val, { id }));
                  r.result = id;
                  if (r.onsuccess) r.onsuccess({ target: r });
                });
                return r;
              },
              put(val) {
                const r = { result: null, onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  const id = val && val.id != null ? val.id : storeMap.nextId++;
                  storeMap.rows.set(id, Object.assign({}, val, { id }));
                  r.result = id;
                  if (r.onsuccess) r.onsuccess({ target: r });
                });
                return r;
              },
              getAll() {
                const r = { result: null, onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  r.result = Array.from(storeMap.rows.values());
                  if (r.onsuccess) r.onsuccess({ target: r });
                });
                return r;
              },
              delete(id) {
                const r = { onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  storeMap.rows.delete(id);
                  if (r.onsuccess) r.onsuccess({ target: r });
                });
                return r;
              },
              clear() {
                const r = { onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  storeMap.rows.clear();
                  if (r.onsuccess) r.onsuccess({ target: r });
                });
                return r;
              }
            })
          })
        };
        req.result = db;
        if (isNew && req.onupgradeneeded) req.onupgradeneeded({ target: req });
        if (req.onsuccess) req.onsuccess({ target: req });
      });
      return req;
    },
    deleteDatabase(name) {
      const r = { onsuccess: null, onerror: null, onblocked: null };
      Promise.resolve().then(() => { dbs.delete(name); if (r.onsuccess) r.onsuccess({ target: r }); });
      return r;
    }
  };
}

function makeEl(tag, doc) {
  const listeners = {};
  const attrs = {};
  let _text = '';
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    id: '',
    className: '',
    get textContent() { return _text; },
    set textContent(v) { _text = String(v == null ? '' : v); el.children.length = 0; },
    hidden: false,
    disabled: false,
    title: '',
    type: '',
    style: {},
    dataset: {},
    children: [],
    parentElement: null,
    get firstChild() { return el.children[0] || null; },
    get nextSibling() {
      if (!el.parentElement) return null;
      const idx = el.parentElement.children.indexOf(el);
      return idx >= 0 ? (el.parentElement.children[idx + 1] || null) : null;
    },
    classList: {
      add() {}, remove() {}, contains() { return false; }
    },
    setAttribute(k, v) { attrs[k] = String(v); if (k === 'id') el.id = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
    appendChild(child) {
      if (!child) return child;
      child.parentElement = el;
      el.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      if (!child) return child;
      child.parentElement = el;
      const idx = ref ? el.children.indexOf(ref) : -1;
      if (idx >= 0) el.children.splice(idx, 0, child);
      else el.children.push(child);
      return child;
    },
    removeChild(child) {
      const idx = el.children.indexOf(child);
      if (idx >= 0) el.children.splice(idx, 1);
      if (child) child.parentElement = null;
      return child;
    },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener(type, fn) {
      if (!listeners[type]) return;
      listeners[type] = listeners[type].filter((f) => f !== fn);
    },
    click() {
      (listeners.click || []).slice().forEach((fn) => fn({ target: el, currentTarget: el, preventDefault() {}, stopPropagation() {} }));
    },
    focus() { if (doc) doc.activeElement = el; },
    contains(other) {
      if (other === el) return true;
      return el.children.some((c) => c && typeof c.contains === 'function' && c.contains(other));
    },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      function walk(node) {
        for (const c of (node.children || [])) {
          if (matches(c, sel)) out.push(c);
          walk(c);
        }
      }
      walk(el);
      return out;
    }
  };
  return el;
}

function matches(el, sel) {
  if (!el || !sel) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) {
    const cls = sel.slice(1);
    return String(el.className || '').split(/\s+/).includes(cls);
  }
  if (sel === 'header' || sel === 'button') return el.tagName === sel.toUpperCase();
  return false;
}

function makeEnv(opts) {
  const o = opts || {};
  const ls = makeStorage();
  const ss = makeStorage();
  const idb = makeFakeIndexedDB();
  const winListeners = {};
  const docListeners = {};
  const dispatched = [];
  const toasts = [];
  const doc = {
    readyState: 'complete',
    activeElement: null,
    documentElement: { dataset: o.dataset || {} },
    body: null,
    createElement(tag) { return makeEl(tag, doc); },
    getElementById(id) { return doc.body.querySelector('#' + id); },
    querySelector(sel) { return doc.body.querySelector(sel); },
    querySelectorAll(sel) { return doc.body.querySelectorAll(sel); },
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener(t, fn) { if (docListeners[t]) docListeners[t] = docListeners[t].filter((f) => f !== fn); },
    contains(n) { return doc.body.contains(n); }
  };
  doc.body = makeEl('body', doc);
  doc.body.dataset = o.dataset || {};

  if (o.withHeader !== false) {
    const header = doc.createElement('header');
    header.appendChild(doc.createElement('div'));
    header.appendChild(doc.createElement('div'));
    doc.body.appendChild(header);
  }

  const win = {
    location: { hostname: 'localhost', pathname: '/', search: o.search || '', href: 'http://localhost/', hash: '' },
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: { onLine: o.onLine !== false },
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener(t, fn) { if (winListeners[t]) winListeners[t] = winListeners[t].filter((f) => f !== fn); },
    dispatchEvent(evt) {
      dispatched.push(evt);
      const list = winListeners[evt && evt.type] || [];
      list.slice().forEach((fn) => fn(evt));
    }
  };

  const sandbox = {
    window: win,
    document: doc,
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: win.navigator,
    console: { warn() {}, log() {}, error() {} },
    fetch: o.fetch || (async () => ({ ok: true, status: 200, text: async () => '{}' })),
    CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
    Event: function(type) { this.type = type; },
    URLSearchParams,
    setTimeout,
    clearTimeout,
    Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent, decodeURIComponent
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox, { filename: 'flightdeck-core.js' });
  if (o.loadShell) {
    vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-shell.js', 'utf8'), sandbox, { filename: 'flightdeck-shell.js' });
  }
  sandbox.showToast = (msg, tone, extra) => { toasts.push({ msg, tone, extra }); };
  return { sandbox, win, doc, ls, ss, idb, dispatched, toasts };
}
"""


def _run_node(body: str) -> dict[str, Any]:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    script = f"const ASSETS = {json.dumps(str(ASSETS_DIR))};\n{_HARNESS}\n(async () => {{\n{body}\n}})();\n"
    res = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_unified_sync_status_and_manual_retry_across_both_stores() -> None:
    out = _run_node(
        r"""
  const calls = [];
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    loadShell: true,
    fetch: async (url, opts) => {
      calls.push({ url, method: (opts && opts.method) || 'GET' });
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, updated_at: '2026-12-28T10:00:00Z' }) };
    }
  });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001', entity: 'SpatialOps' });
  env.sandbox.mountHeaderSyncPill(null);
  env.sandbox.mountSyncStatusBadge();

  // Go offline and enqueue 1 IndexedDB mutation + 1 localStorage outbox mutation
  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/stage02/save', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ matter_id: 'MAT-20261228-001', field: 'roof' })
  });
  await new Promise((r) => setTimeout(r, 15));

  const statusAfterIdbOnly = env.sandbox.getSyncStatus('MAT-20261228-001');
  const badgeAfterIdbOnly = env.sandbox.getSyncBadgeState();
  const pillLabelIdbOnly = env.doc.getElementById('fd-sync-status-label').textContent;
  const badgeLabelIdbOnly = env.doc.getElementById('fd-sync-status-badge').children[1].textContent;

  env.sandbox.enqueueOutboxMutation('MAT-20261228-001', { selectedStage: '02' }, 'stage_02');
  // Also enqueue an IDB mutation on another tenant to confirm tenant isolation
  await env.sandbox.enqueueOfflineMutation({ url: '/api/stage02/save', method: 'POST', body: '{}' }, 'other-tenant');

  env.win.navigator.onLine = true;
  env.sandbox.emitSyncStatusChange();
  const combinedStatus = env.sandbox.getSyncStatus('MAT-20261228-001');
  const combinedBadge = env.sandbox.getSyncBadgeState();

  // Clicking Retry on header sync pill flushes BOTH outbox and IndexedDB
  env.doc.getElementById('fd-sync-retry-btn').click();
  await new Promise((r) => setTimeout(r, 30));

  const afterRetryStatus = env.sandbox.getSyncStatus('MAT-20261228-001');
  const afterRetryBadge = env.sandbox.getSyncBadgeState();
  const afterRetryPillLabel = env.doc.getElementById('fd-sync-status-label').textContent;
  const afterRetryBadgeLabel = env.doc.getElementById('fd-sync-status-badge').children[1].textContent;
  const otherTenantRemaining = await env.sandbox.getPendingMutationCount('other-tenant');

  process.stdout.write(JSON.stringify({
    statusAfterIdbOnly,
    badgeAfterIdbOnly,
    pillLabelIdbOnly,
    badgeLabelIdbOnly,
    combinedStatus,
    combinedBadge,
    calls,
    afterRetryStatus,
    afterRetryBadge,
    afterRetryPillLabel,
    afterRetryBadgeLabel,
    otherTenantRemaining
  }) + '\n');
"""
    )

    assert out["statusAfterIdbOnly"]["pendingCount"] == 1
    assert out["badgeAfterIdbOnly"]["pendingCount"] == 1
    assert "1 pending" in out["pillLabelIdbOnly"]
    assert "1 QUEUED" in out["badgeLabelIdbOnly"]

    assert out["combinedStatus"]["pendingCount"] == 2
    assert out["combinedBadge"]["pendingCount"] == 2

    called_urls = [c["url"] for c in out["calls"]]
    assert "/api/state" in called_urls
    assert "/api/stage02/save" in called_urls

    assert out["afterRetryStatus"]["state"] == "synced"
    assert out["afterRetryStatus"]["pendingCount"] == 0
    assert out["afterRetryBadge"]["status"] == "online"
    assert out["afterRetryPillLabel"] == "Synced"
    assert out["afterRetryBadgeLabel"] == "ONLINE"
    assert out["otherTenantRemaining"] == 1


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_non_destructive_401_403_pause_and_auto_resume_on_reauth() -> None:
    out = _run_node(
        r"""
  let mode = '403';
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    loadShell: true,
    fetch: async (url) => {
      if (url === '/api/auth/whoami') {
        return { ok: true, status: 200, text: async () => JSON.stringify({ authenticated: true, tenant_id: 'acme', user_id: 'op-1' }) };
      }
      if (mode === '403') {
        return { ok: false, status: 403, text: async () => JSON.stringify({ error: 'FORBIDDEN', message: 'Forbidden role' }) };
      }
      if (mode === '401') {
        return { ok: false, status: 401, text: async () => JSON.stringify({ error: 'TELEGRAM_INIT_DATA_EXPIRED', message: 'Expired' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, updated_at: '2026-12-28T11:00:00Z' }) };
    }
  });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-002', entity: 'FieldIT' });
  env.sandbox.mountHeaderSyncPill(null);
  env.sandbox.mountSyncStatusBadge();

  env.sandbox.enqueueOutboxMutation('MAT-20261228-002', { selectedStage: '03' }, 'stage_03');
  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/stage02/save', { method: 'POST', body: JSON.stringify({ matter_id: 'MAT-20261228-002' }) });
  env.win.navigator.onLine = true;

  // Hit HTTP 403 -> pauses without deleting either store
  const res403 = await env.sandbox.flushOfflineQueue();
  const status403 = env.sandbox.getSyncStatus('MAT-20261228-002');
  const badge403 = env.sandbox.getSyncBadgeState();
  const pill403 = env.doc.getElementById('fd-sync-status-label').textContent;
  const badgeLabel403 = env.doc.getElementById('fd-sync-status-badge').children[1].textContent;
  const authEvents403 = env.dispatched.filter((e) => e && e.type === 'flightdeck:auth-required').length;
  const itemsAfter403 = await env.sandbox.listUnifiedOfflineQueue('acme');

  // Re-authenticate -> automatically clears auth_paused and flushes both queues
  mode = 'ok';
  await env.sandbox.fetchWhoAmI();
  await new Promise((r) => setTimeout(r, 30));

  const statusAfterResume = env.sandbox.getSyncStatus('MAT-20261228-002');
  const itemsAfterResume = await env.sandbox.listUnifiedOfflineQueue('acme');

  process.stdout.write(JSON.stringify({
    res403, status403, badge403, pill403, badgeLabel403, authEvents403,
    itemsAfter403Count: itemsAfter403.length,
    statusAfterResume,
    itemsAfterResumeCount: itemsAfterResume.length
  }) + '\n');
"""
    )

    assert out["res403"]["pausedAuth"] is True
    assert out["res403"]["remaining"] == 2
    assert out["status403"]["state"] == "auth_paused"
    assert out["badge403"]["status"] == "auth_paused"
    assert "Auth Paused (2)" == out["pill403"]
    assert "AUTH PAUSED · 2" == out["badgeLabel403"]
    assert out["authEvents403"] == 1
    assert out["itemsAfter403Count"] == 2

    assert out["statusAfterResume"]["state"] == "synced"
    assert out["statusAfterResume"]["pendingCount"] == 0
    assert out["itemsAfterResumeCount"] == 0


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_4xx_dead_letter_retention_skip_on_auto_replay_and_drawer_actions() -> None:
    out = _run_node(
        r"""
  let badShouldFail = true;
  const succeededUrls = [];
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    loadShell: true,
    fetch: async (url, opts) => {
      if (url === '/api/bad-write' && badShouldFail) {
        return { ok: false, status: 422, text: async () => JSON.stringify({ error: 'VALIDATION_ERROR', message: 'Missing required roof pitch' }) };
      }
      if (url === '/api/state' && opts && opts.body && opts.body.includes('bad_outbox') && badShouldFail) {
        return { ok: false, status: 400, text: async () => JSON.stringify({ error: 'BAD_REQUEST', message: 'Invalid stage payload' }) };
      }
      succeededUrls.push(url);
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, updated_at: '2026-12-28T12:00:00Z' }) };
    }
  });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-003', entity: 'SpatialOps' });
  env.sandbox.mountHeaderSyncPill(null);
  env.sandbox.mountSyncStatusBadge();

  // Enqueue 1 bad outbox + 1 valid outbox (on separate matter so same-matter FIFO halt does not block it) + 1 bad IDB + 1 valid IDB (on separate matter)
  env.sandbox.enqueueOutboxMutation('MAT-20261228-003', { nickname: 'bad_outbox' }, 'bad_evt');
  env.sandbox.enqueueOutboxMutation('MAT-20261228-003B', { nickname: 'good_outbox' }, 'good_evt');
  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/bad-write', { method: 'POST', body: JSON.stringify({ matter_id: 'MAT-20261228-003' }) });
  await env.sandbox.apiFetch('/api/good-write', { method: 'POST', body: JSON.stringify({ matter_id: 'MAT-20261228-003B' }) });
  env.win.navigator.onLine = true;

  // Replay: valid writes succeed, 4xx items are retained as failed (not deleted, not blocking valid writes)
  const flushRes = await env.sandbox.flushOfflineQueue();
  const statusFailed = env.sandbox.getSyncStatus('MAT-20261228-003');
  const badgeFailed = env.sandbox.getSyncBadgeState();
  const pillFailedText = env.doc.getElementById('fd-sync-status-label').textContent;
  const badgeFailedText = env.doc.getElementById('fd-sync-status-badge').children[1].textContent;
  const failedItems = await env.sandbox.listUnifiedOfflineQueue('acme');

  // Second automatic replay skips failed items (no extra fetch calls)
  const callsBeforeAuto = succeededUrls.length;
  await env.sandbox.flushOfflineQueue();
  const callsAfterAuto = succeededUrls.length;

  // Open drawer from header sync pill Queue button
  env.doc.getElementById('fd-sync-queue-btn').click();
  await new Promise((r) => setTimeout(r, 20));
  const drawerEl = env.doc.getElementById('fd-offline-queue-drawer');
  const drawerRows = drawerEl ? drawerEl.querySelectorAll('.fd-queue-item') : [];
  const drawerErrors = drawerEl ? drawerEl.querySelectorAll('.fd-queue-item-error').map((n) => n.textContent) : [];

  // Discard first failed item via Discard button in drawer
  drawerRows[0].querySelector('.fd-queue-discard-btn').click();
  await new Promise((r) => setTimeout(r, 20));
  const afterDiscardItems = await env.sandbox.listUnifiedOfflineQueue('acme');

  // Fix server condition and click Retry button on remaining failed item
  badShouldFail = false;
  const remainingRow = env.doc.getElementById('fd-offline-queue-drawer').querySelector('.fd-queue-item');
  remainingRow.querySelector('.fd-queue-retry-btn').click();
  await new Promise((r) => setTimeout(r, 30));

  const finalItems = await env.sandbox.listUnifiedOfflineQueue('acme');
  const finalStatus = env.sandbox.getSyncStatus('MAT-20261228-003');
  const finalBadge = env.sandbox.getSyncBadgeState();

  process.stdout.write(JSON.stringify({
    flushRes,
    succeededUrls,
    statusFailed,
    badgeFailed,
    pillFailedText,
    badgeFailedText,
    failedItems,
    autoReplaySkippedFailed: callsBeforeAuto === callsAfterAuto,
    drawerOpened: Boolean(drawerEl),
    drawerRowCount: drawerRows.length,
    drawerErrors,
    afterDiscardCount: afterDiscardItems.length,
    finalCount: finalItems.length,
    finalStatus,
    finalBadge
  }) + '\n');
"""
    )

    assert "/api/good-write" in out["succeededUrls"]
    assert "/api/state" in out["succeededUrls"]
    assert out["statusFailed"]["state"] == "failed"
    assert out["statusFailed"]["failedCount"] == 2
    assert out["statusFailed"]["pendingCount"] == 0
    assert out["badgeFailed"]["status"] == "failed"
    assert out["pillFailedText"] == "Sync Failed (2)"
    assert out["badgeFailedText"] == "SYNC FAILED · 2"

    assert len(out["failedItems"]) == 2
    assert {it["errorStatus"] for it in out["failedItems"]} == {400, 422}
    assert all(it["status"] == "failed" and it["failedAt"] for it in out["failedItems"])
    assert out["autoReplaySkippedFailed"] is True

    assert out["drawerOpened"] is True
    assert out["drawerRowCount"] == 2
    assert any("HTTP 422" in e and "Missing required roof pitch" in e for e in out["drawerErrors"])
    assert any("HTTP 400" in e and "Invalid stage payload" in e for e in out["drawerErrors"])

    assert out["afterDiscardCount"] == 1
    assert out["finalCount"] == 0
    assert out["finalStatus"]["state"] == "synced"
    assert out["finalBadge"]["status"] == "online"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_badge_and_tma_sync_card_open_recovery_drawer() -> None:
    out = _run_node(
        r"""
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    loadShell: true,
    fetch: async (url) => {
      if (url === '/api/fail-400') return { ok: false, status: 400, text: async () => '{"message":"Bad input"}' };
      if (url.startsWith('/api/matters')) return { ok: true, status: 200, text: async () => '{"items":[]}' };
      if (url.startsWith('/api/health')) return { ok: true, status: 200, text: async () => '{"status":"healthy"}' };
      if (url.startsWith('/api/auth/whoami')) return { ok: true, status: 200, text: async () => '{"auth_method":"local","user_id":"u1"}' };
      return { ok: true, status: 200, text: async () => '{}' };
    }
  });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-004', entity: 'SpatialOps' });
  env.sandbox.mountSyncStatusBadge();

  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/fail-400', { method: 'POST', body: '{}' });
  env.win.navigator.onLine = true;
  await env.sandbox.replayOfflineQueue('acme');

  // Clicking sync status badge while failed opens the recovery drawer
  env.doc.getElementById('fd-sync-status-badge').click();
  await new Promise((r) => setTimeout(r, 20));
  const openedFromBadge = Boolean(env.doc.getElementById('fd-offline-queue-drawer'));

  // Close drawer, mount minimal TMA sync card, load flightdeck-tma-app.js, and verify Inspect Queue opens drawer
  env.doc.getElementById('fd-offline-queue-drawer').querySelector('.fd-modal-cancel').click();
  const cardRow = env.doc.createElement('div');
  const syncBtn = env.doc.createElement('button');
  syncBtn.id = 'tma-btn-sync-queue';
  cardRow.appendChild(syncBtn);
  const diagQueue = env.doc.createElement('span');
  diagQueue.id = 'tma-diag-queue';
  env.doc.body.appendChild(diagQueue);
  env.doc.body.appendChild(cardRow);

  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-tma-app.js', 'utf8'), env.sandbox, { filename: 'flightdeck-tma-app.js' });
  await env.win.FlightDeckTmaApp.runDiagnostics();
  await new Promise((r) => setTimeout(r, 20));

  const inspectBtn = env.doc.getElementById('tma-btn-inspect-queue');
  inspectBtn.click();
  await new Promise((r) => setTimeout(r, 20));
  const openedFromTma = Boolean(env.doc.getElementById('fd-offline-queue-drawer'));
  const tmaDiagText = diagQueue.textContent;

  process.stdout.write(JSON.stringify({
    openedFromBadge,
    hasTmaInspectBtn: Boolean(inspectBtn),
    openedFromTma,
    tmaDiagText
  }) + '\n');
"""
    )

    assert out["openedFromBadge"] is True
    assert out["hasTmaInspectBtn"] is True
    assert out["openedFromTma"] is True
    assert "failed" in out["tmaDiagText"].lower()
