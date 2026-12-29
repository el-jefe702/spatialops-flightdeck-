"""Unit tests for 4xx FIFO halt, accurate flushOfflineQueue counts, 409 IndexedDB
conflict persistence & drawer UI, IndexedDB tx.oncomplete/onabort durability,
and QuotaExceededError handling."""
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

function makeStorage(opts) {
  const map = new Map();
  const o = opts || {};
  return {
    _map: map,
    _throwQuota: Boolean(o.throwQuota),
    get length() { return map.size; },
    key(i) { return Array.from(map.keys())[i] || null; },
    getItem(k) { return map.has(k) ? map.get(k) : null; },
    setItem(k, v) {
      if (this._throwQuota) {
        const err = new Error('QuotaExceededError: storage full');
        err.name = 'QuotaExceededError';
        err.code = 22;
        throw err;
      }
      map.set(String(k), String(v));
    },
    removeItem(k) { map.delete(String(k)); },
    clear() { map.clear(); }
  };
}

function makeSpecIndexedDB(ctrl) {
  const dbs = new Map();
  const c = ctrl || {};
  return {
    _dbs: dbs,
    _ctrl: c,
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
          transaction: (_storeName, mode) => {
            const tx = {
              mode,
              error: null,
              oncomplete: null,
              onabort: null,
              onerror: null,
              objectStore: () => ({
                add(val) {
                  const r = { result: null, error: null, onsuccess: null, onerror: null };
                  Promise.resolve().then(() => {
                    const id = storeMap.nextId++;
                    storeMap.rows.set(id, Object.assign({}, val, { id }));
                    r.result = id;
                    if (r.onsuccess) r.onsuccess({ target: r });
                    const finish = () => {
                      if (c.abortNextTx) {
                        const err = c.abortNextTx;
                        c.abortNextTx = null;
                        storeMap.rows.delete(id);
                        tx.error = err;
                        if (tx.onabort) tx.onabort({ target: tx });
                      } else if (c.errorNextTx) {
                        const err = c.errorNextTx;
                        c.errorNextTx = null;
                        tx.error = err;
                        if (tx.onerror) tx.onerror({ target: tx });
                      } else if (tx.oncomplete) {
                        tx.oncomplete({ target: tx });
                      }
                    };
                    if (c.holdTxComplete) {
                      c.releaseTx = finish;
                    } else {
                      Promise.resolve().then(finish);
                    }
                  });
                  return r;
                },
                put(val) {
                  const r = { result: null, error: null, onsuccess: null, onerror: null };
                  Promise.resolve().then(() => {
                    const id = val && val.id != null ? val.id : storeMap.nextId++;
                    const prev = storeMap.rows.get(id);
                    storeMap.rows.set(id, Object.assign({}, val, { id }));
                    r.result = id;
                    if (r.onsuccess) r.onsuccess({ target: r });
                    const finish = () => {
                      if (c.abortNextTx) {
                        const err = c.abortNextTx;
                        c.abortNextTx = null;
                        if (prev) storeMap.rows.set(id, prev);
                        else storeMap.rows.delete(id);
                        tx.error = err;
                        if (tx.onabort) tx.onabort({ target: tx });
                      } else if (tx.oncomplete) {
                        tx.oncomplete({ target: tx });
                      }
                    };
                    if (c.holdTxComplete) {
                      c.releaseTx = finish;
                    } else {
                      Promise.resolve().then(finish);
                    }
                  });
                  return r;
                },
                getAll() {
                  const r = { result: null, error: null, onsuccess: null, onerror: null };
                  Promise.resolve().then(() => {
                    r.result = Array.from(storeMap.rows.values()).map((row) => Object.assign({}, row));
                    if (r.onsuccess) r.onsuccess({ target: r });
                  });
                  return r;
                },
                delete(id) {
                  const r = { error: null, onsuccess: null, onerror: null };
                  Promise.resolve().then(() => {
                    const prev = storeMap.rows.get(id);
                    storeMap.rows.delete(id);
                    if (r.onsuccess) r.onsuccess({ target: r });
                    const finish = () => {
                      if (c.abortNextTx) {
                        const err = c.abortNextTx;
                        c.abortNextTx = null;
                        if (prev) storeMap.rows.set(id, prev);
                        tx.error = err;
                        if (tx.onabort) tx.onabort({ target: tx });
                      } else if (tx.oncomplete) {
                        tx.oncomplete({ target: tx });
                      }
                    };
                    if (c.holdTxComplete) {
                      c.releaseTx = finish;
                    } else {
                      Promise.resolve().then(finish);
                    }
                  });
                  return r;
                },
                clear() {
                  const r = { onsuccess: null, onerror: null };
                  Promise.resolve().then(() => {
                    storeMap.rows.clear();
                    if (r.onsuccess) r.onsuccess({ target: r });
                    Promise.resolve().then(() => { if (tx.oncomplete) tx.oncomplete({ target: tx }); });
                  });
                  return r;
                }
              })
            };
            return tx;
          }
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
    classList: { add() {}, remove() {}, contains() { return false; } },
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
    removeEventListener(type, fn) { if (listeners[type]) listeners[type] = listeners[type].filter((f) => f !== fn); },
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
  if (sel.startsWith('.')) return String(el.className || '').split(/\s+/).includes(sel.slice(1));
  return el.tagName === sel.toUpperCase();
}

function makeEnv(opts) {
  const o = opts || {};
  const ls = makeStorage();
  const ss = makeStorage();
  const idbCtrl = o.idbCtrl || {};
  const idb = makeSpecIndexedDB(idbCtrl);
  const winListeners = {};
  const docListeners = {};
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

  const header = doc.createElement('header');
  header.appendChild(doc.createElement('div'));
  header.appendChild(doc.createElement('div'));
  doc.body.appendChild(header);

  const win = {
    location: { hostname: 'localhost', pathname: '/', search: o.search || '', href: 'http://localhost/', hash: '' },
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: { onLine: o.onLine !== false },
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    removeEventListener(t, fn) { if (winListeners[t]) winListeners[t] = winListeners[t].filter((f) => f !== fn); },
    dispatchEvent(evt) { (winListeners[evt && evt.type] || []).slice().forEach((fn) => fn(evt)); }
  };

  const sandbox = {
    window: win,
    document: doc,
    navigator: win.navigator,
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    location: win.location,
    console: { warn() {}, log() {}, error() {}, info() {} },
    setTimeout, clearTimeout, URLSearchParams, CustomEvent: undefined,
    fetch: o.fetch || (async () => ({ ok: true, status: 200, text: async () => '{}' })),
    Promise, Date, Math, JSON, Object, Array, Number, String, Boolean, RegExp, Error, encodeURIComponent, decodeURIComponent
  };
  win.window = win;
  win.document = doc;
  win.fetch = sandbox.fetch;
  vm.createContext(sandbox);
  const ASSETS = __ASSETS_DIR__;
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox, { filename: 'flightdeck-core.js' });
  if (o.loadShell) {
    vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-shell.js', 'utf8'), sandbox, { filename: 'flightdeck-shell.js' });
  }
  return { sandbox, win, doc, ls, idb, idbCtrl };
}
"""


def _run_node(body: str) -> dict[str, Any]:
    assert NODE_BIN is not None, "node is required"
    script = (
        _HARNESS.replace("__ASSETS_DIR__", json.dumps(str(ASSETS_DIR)))
        + "\n(async () => {\n"
        + body
        + "\n})().catch((e) => { console.error(e); process.exit(1); });\n"
    )
    proc = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_4xx_fifo_halt_accurate_counts_and_persistent_toast() -> None:
    out = _run_node(
        r"""
  const calls = [];
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    loadShell: true,
    fetch: async (url, opts) => {
      calls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
      if (url === '/api/state' && opts && opts.body && opts.body.includes('patch_1_422')) {
        return { ok: false, status: 422, text: async () => JSON.stringify({ error: 'VALIDATION_ERROR', message: 'Invalid field value' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, updated_at: '2026-12-28T15:00:00Z' }) };
    }
  });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-101', entity: 'SpatialOps' });
  env.sandbox.mountHeaderSyncPill(null);
  env.sandbox.mountSyncStatusBadge();

  // Queue two patches for the SAME matter: patch 1 -> 422, patch 2 -> would be 200
  env.sandbox.enqueueOutboxMutation('MAT-20261228-101', { nickname: 'patch_1_422' }, 'evt_1');
  env.sandbox.enqueueOutboxMutation('MAT-20261228-101', { nickname: 'patch_2_ok' }, 'evt_2');

  const flushRes = await env.sandbox.flushOutbox('MAT-20261228-101');
  const callsAfterFirst = calls.length;
  const outboxAfterFirst = env.sandbox.getOutboxForMatter('MAT-20261228-101');
  const toastEl = env.doc.getElementById('flightdeck-toast');
  const statusAfterFirst = env.sandbox.getSyncStatus('MAT-20261228-101');
  const badgeAfterFirst = env.sandbox.getSyncBadgeState();
  const pillLabel = env.doc.getElementById('fd-sync-status-label').textContent;
  const badgeLabel = env.doc.getElementById('fd-sync-status-badge').children[1].textContent;

  // Second automatic flush must NOT skip past the failed head to run patch 2
  const secondFlushRes = await env.sandbox.flushOutbox('MAT-20261228-101');
  const callsAfterSecond = calls.length;

  // Test flushOfflineQueue on a single HTTP 400 outbox patch
  const calls400 = [];
  const env2 = makeEnv({
    dataset: { tenantId: 'beta', tenantSlug: 'beta' },
    onLine: true,
    fetch: async (url, opts) => {
      calls400.push(url);
      return { ok: false, status: 400, text: async () => JSON.stringify({ error: 'BAD_REQUEST', message: 'Bad payload' }) };
    }
  });
  env2.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-102', entity: 'SpatialOps' });
  env2.sandbox.enqueueOutboxMutation('MAT-20261228-102', { nickname: 'bad_400' }, 'evt_400');
  const offlineFlush400 = await env2.sandbox.flushOfflineQueue();

  process.stdout.write(JSON.stringify({
    flushRes,
    callsAfterFirst,
    outboxStatuses: outboxAfterFirst.map((e) => ({ status: e.status || 'pending', errorStatus: e.errorStatus || null })),
    toastText: toastEl ? toastEl.textContent : '',
    toastPersist: toastEl ? toastEl.dataset.persist : '',
    statusAfterFirst,
    badgeAfterFirst,
    pillLabel,
    badgeLabel,
    secondFlushRes,
    callsAfterSecond,
    offlineFlush400,
    calls400Count: calls400.length
  }) + '\n');
"""
    )

    assert out["callsAfterFirst"] == 1
    assert out["flushRes"]["status"] == "failed"
    assert out["flushRes"]["flushed"] == 0
    assert out["flushRes"]["remaining"] == 1
    assert out["outboxStatuses"] == [
        {"status": "failed", "errorStatus": 422},
        {"status": "pending", "errorStatus": None},
    ]
    assert "422" in out["toastText"]
    assert out["toastPersist"] == "true"
    assert out["statusAfterFirst"]["state"] == "failed"
    assert out["statusAfterFirst"]["failedCount"] == 1
    assert out["statusAfterFirst"]["pendingCount"] == 1
    assert out["badgeAfterFirst"]["status"] == "failed"
    assert out["pillLabel"] == "Sync Failed (1)"
    assert out["badgeLabel"] == "SYNC FAILED · 1"

    assert out["secondFlushRes"]["status"] == "failed"
    assert out["callsAfterSecond"] == 1

    assert out["calls400Count"] == 1
    assert out["offlineFlush400"]["flushed"] == 0
    assert out["offlineFlush400"]["failed"] == 1
    assert out["offlineFlush400"]["hadError"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_409_idb_persistence_drawer_review_retry_all_skip_and_conflict_isolation() -> None:
    out = _run_node(
        r"""
  const calls = [];
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    loadShell: true,
    fetch: async (url, opts) => {
      calls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
      if (url === '/api/stage02/file') {
        return {
          ok: false,
          status: 409,
          text: async () => JSON.stringify({
            error: 'STATE_CONFLICT',
            message: 'Stale base_updated_at on file save',
            base_updated_at: '2026-12-28T01:00:00Z',
            server_updated_at: '2026-12-28T02:00:00Z',
            server_state: { matter_id: 'MAT-20261228-200', intake_summary: 'Server summary', updated_at: '2026-12-28T02:00:00Z' }
          })
        };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, updated_at: '2026-12-28T03:00:00Z' }) };
    }
  });
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-200', entity: 'SpatialOps' });
  env.sandbox.mountHeaderSyncPill(null);
  env.sandbox.mountSyncStatusBadge();

  // Queue POST /api/stage02/file offline
  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/stage02/file', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ matter_id: 'MAT-20261228-200', intake_summary: 'Local summary', base_updated_at: '2026-12-28T01:00:00Z' })
  });
  // Also queue an unrelated outbox item for a different matter
  env.sandbox.enqueueOutboxMutation('MAT-20261228-201', { nickname: 'other_matter' }, 'other_evt');
  env.win.navigator.onLine = true;

  // Replay hits 409 on /api/stage02/file
  const replayRes = await env.sandbox.replayOfflineQueue('acme');
  const idbRows = await env.sandbox.readOfflineMutations('acme');
  const unified = await env.sandbox.listUnifiedOfflineQueue('acme');
  const status = env.sandbox.getSyncStatus('MAT-20261228-200');
  const badge = env.sandbox.getSyncBadgeState();
  const pillLabel = env.doc.getElementById('fd-sync-status-label').textContent;
  const badgeLabel = env.doc.getElementById('fd-sync-status-badge').children[1].textContent;

  // Open drawer -> conflicted row has CONFLICT badge and Review Conflict button
  env.sandbox.openOfflineQueueDrawer();
  await new Promise((r) => setTimeout(r, 20));
  const drawer = env.doc.getElementById('fd-offline-queue-drawer');
  const conflictRow = drawer.querySelectorAll('.fd-queue-item').find((r) => r.dataset.queueStatus === 'conflict');
  const conflictBadgeText = conflictRow ? conflictRow.querySelector('.fd-queue-status-badge').textContent : '';
  const hasReviewBtn = Boolean(conflictRow && conflictRow.querySelector('.fd-queue-review-conflict-btn'));
  const hasRetryOnConflict = Boolean(conflictRow && conflictRow.querySelector('.fd-queue-retry-btn'));

  // Retry All must skip conflicted entry (no second POST /api/stage02/file)
  const callsBeforeRetryAll = calls.filter((c) => c.url === '/api/stage02/file').length;
  await env.sandbox.retryAllOfflineQueueItems('acme');
  const callsAfterRetryAll = calls.filter((c) => c.url === '/api/stage02/file').length;

  // Discarding unrelated item for MAT-20261228-201 must NOT clear MAT-20261228-200 conflict
  const otherItem = unified.find((u) => u.matter_id === 'MAT-20261228-201');
  await env.sandbox.discardOfflineQueueItem(otherItem.store, otherItem.id, otherItem.matter_id, 'acme');
  const conflictStillPresent = Boolean(env.sandbox.getMatterConflict('MAT-20261228-200'));

  // Clicking Review Conflict opens openConflictResolutionModal
  conflictRow.querySelector('.fd-queue-review-conflict-btn').click();
  await new Promise((r) => setTimeout(r, 20));
  const conflictModalOpened = Boolean(env.doc.getElementById('fd-conflict-modal'));

  // Tenant isolation: another tenant sees empty queue
  const otherTenantItems = await env.sandbox.listUnifiedOfflineQueue('other-tenant');

  process.stdout.write(JSON.stringify({
    replayRes,
    idbRow: idbRows[0] ? { status: idbRows[0].status, errorStatus: idbRows[0].errorStatus, errorMessage: idbRows[0].errorMessage } : null,
    unifiedConflict: unified.find((u) => u.status === 'conflict') || null,
    statusState: status.state,
    badgeStatus: badge.status,
    pillLabel,
    badgeLabel,
    conflictBadgeText,
    hasReviewBtn,
    hasRetryOnConflict,
    callsBeforeRetryAll,
    callsAfterRetryAll,
    conflictStillPresent,
    conflictModalOpened,
    otherTenantCount: otherTenantItems.length
  }) + '\n');
"""
    )

    assert out["replayRes"]["conflicts"] == 1
    assert out["idbRow"]["status"] == "conflict"
    assert out["idbRow"]["errorStatus"] == 409
    assert "Stale base_updated_at" in out["idbRow"]["errorMessage"]
    assert out["unifiedConflict"]["status"] == "conflict"
    assert out["statusState"] == "conflict"
    assert out["badgeStatus"] == "conflict"
    assert "Conflict" in out["pillLabel"]
    assert "CONFLICT" in out["badgeLabel"]
    assert out["conflictBadgeText"] == "CONFLICT"
    assert out["hasReviewBtn"] is True
    assert out["hasRetryOnConflict"] is False
    assert out["callsBeforeRetryAll"] == 1
    assert out["callsAfterRetryAll"] == 1
    assert out["conflictStillPresent"] is True
    assert out["conflictModalOpened"] is True
    assert out["otherTenantCount"] == 0


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_idb_tx_oncomplete_onabort_and_quota_exceeded_handling() -> None:
    out = _run_node(
        r"""
  const idbCtrl = { holdTxComplete: true, releaseTx: null, abortNextTx: null };
  let fetchCalled = 0;
  const env = makeEnv({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: false,
    idbCtrl,
    fetch: async () => { fetchCalled += 1; throw new Error('network down'); }
  });

  // 1. enqueueOfflineMutation must wait for tx.oncomplete (NOT resolve on req.onsuccess)
  let enqSettled = false;
  const enqPromise = env.sandbox.enqueueOfflineMutation({ url: '/api/state', method: 'POST', body: '{}' }, 'acme')
    .then((v) => { enqSettled = true; return v; });
  await new Promise((r) => setTimeout(r, 15));
  const settledBeforeTxComplete = enqSettled;
  idbCtrl.releaseTx();
  const saved = await enqPromise;
  const settledAfterTxComplete = enqSettled;

  // 2. updateOfflineMutation rejects when tx.onabort fires with QuotaExceededError
  idbCtrl.holdTxComplete = false;
  const quotaErr = new Error('Storage quota exceeded');
  quotaErr.name = 'QuotaExceededError';
  idbCtrl.abortNextTx = quotaErr;
  let updateRejectedName = '';
  try {
    await env.sandbox.updateOfflineMutation(Object.assign({}, saved, { status: 'failed' }), 'acme');
  } catch (e) {
    updateRejectedName = e && e.name ? e.name : String(e);
  }

  // 3. deleteOfflineMutation rejects when tx.onabort fires
  const abortErr = new Error('Transaction aborted');
  abortErr.name = 'AbortError';
  idbCtrl.abortNextTx = abortErr;
  let deleteRejectedName = '';
  try {
    await env.sandbox.deleteOfflineMutation(saved.id, 'acme');
  } catch (e) {
    deleteRejectedName = e && e.name ? e.name : String(e);
  }

  // 4. tryQueueOffline via apiFetch detects QuotaExceededError on IDB tx abort,
  // shows persistent storage toast, and does NOT fall back to offline authFetch
  idbCtrl.abortNextTx = quotaErr;
  const apiRes = await env.sandbox.apiFetch('/api/stage02/save', { method: 'POST', body: '{"matter_id":"MAT-20261228-300"}' });
  const queueToast = env.doc.getElementById('flightdeck-toast');
  const queueToastText = queueToast ? queueToast.textContent : '';
  const queueToastPersist = queueToast ? queueToast.dataset.persist : '';

  // 5. saveDraft detects QuotaExceededError in localStorage.setItem
  env.ls._throwQuota = true;
  const saveDraftOk = env.sandbox.saveDraft('MAT-20261228-300', 'stage02', { notes: 'big' });
  const saveDraftToastText = env.doc.getElementById('flightdeck-toast').textContent;

  // 6. writeLocalDraft detects QuotaExceededError in localStorage.setItem
  const writeDraftRes = env.sandbox.writeLocalDraft('MAT-20261228-300', '02', 'notes', 'big');
  const writeDraftToastText = env.doc.getElementById('flightdeck-toast').textContent;

  process.stdout.write(JSON.stringify({
    settledBeforeTxComplete,
    settledAfterTxComplete,
    updateRejectedName,
    deleteRejectedName,
    fetchCalled,
    apiRes,
    queueToastText,
    queueToastPersist,
    saveDraftOk,
    saveDraftToastText,
    writeDraftQuotaExceeded: Boolean(writeDraftRes && writeDraftRes.quotaExceeded),
    writeDraftErrMsg: (writeDraftRes && writeDraftRes.errorMessage) || '',
    writeDraftToastText
  }) + '\n');
"""
    )

    assert out["settledBeforeTxComplete"] is False
    assert out["settledAfterTxComplete"] is True
    assert out["updateRejectedName"] == "QuotaExceededError"
    assert out["deleteRejectedName"] == "AbortError"
    assert out["fetchCalled"] == 0
    assert out["apiRes"]["ok"] is False
    assert out["apiRes"]["queued"] is False
    assert out["apiRes"]["quotaExceeded"] is True
    assert "storage full" in out["apiRes"]["errorMessage"].lower()
    assert "storage full" in out["queueToastText"].lower()
    assert out["queueToastPersist"] == "true"
    assert out["saveDraftOk"] is False
    assert "storage full" in out["saveDraftToastText"].lower()
    assert out["writeDraftQuotaExceeded"] is True
    assert "storage full" in out["writeDraftErrMsg"].lower()
    assert "storage full" in out["writeDraftToastText"].lower()
