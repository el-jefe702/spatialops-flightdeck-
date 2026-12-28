"""Unit tests for HTTP 401 offline draft/queue preservation, stale-header stripping,
same-user automatic resume, and identity-mismatch / sign-out / switchTenant wipe paths."""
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

_COMMON_HARNESS = r"""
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
          objectStoreNames: { contains: (n) => n === 'pending_mutations' && !isNew },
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
              getAll() {
                const r = { result: null, onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  r.result = Array.from(storeMap.rows.values());
                  if (r.onsuccess) r.onsuccess({ target: r });
                });
                return r;
              },
              count() {
                const r = { result: 0, onsuccess: null, onerror: null };
                Promise.resolve().then(() => {
                  r.result = storeMap.rows.size;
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
      Promise.resolve().then(() => {
        dbs.delete(name);
        if (r.onsuccess) r.onsuccess({ target: r });
      });
      return r;
    }
  };
}

function makeSandbox(opts) {
  const o = opts || {};
  const ls = makeStorage();
  const ss = makeStorage();
  const idb = makeFakeIndexedDB();
  const dispatched = [];
  const toasts = [];
  const authNotices = [];
  const swMessages = [];
  const win = {
    location: { hostname: o.hostname || 'localhost', pathname: '/', href: 'http://localhost/', hash: '' },
    localStorage: ls,
    sessionStorage: ss,
    indexedDB: idb,
    navigator: {
      onLine: o.onLine !== false,
      serviceWorker: {
        controller: { postMessage(msg) { swMessages.push(msg); } }
      }
    },
    Telegram: o.telegramInitData !== undefined ? { WebApp: { initData: o.telegramInitData } } : undefined,
    addEventListener() {},
    dispatchEvent(evt) { dispatched.push(evt); }
  };
  const doc = {
    readyState: 'complete',
    body: { dataset: o.dataset || {}, children: [] },
    getElementById() { return null; },
    querySelector() { return null; },
    addEventListener() {}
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
    setTimeout,
    clearTimeout,
    Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, encodeURIComponent, decodeURIComponent
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(CORE_JS, 'utf8'), sandbox, { filename: 'flightdeck-core.js' });
  sandbox.showToast = (msg, tone, extra) => { toasts.push({ msg, tone, extra }); };
  const origAuthNotice = sandbox.showAuthNotification;
  sandbox.showAuthNotification = (status, msg, data) => {
    const rendered = origAuthNotice(status, msg, data);
    authNotices.push({ status, msg, rendered, data });
    return rendered;
  };
  return { sandbox, win, ls, ss, idb, dispatched, toasts, authNotices, swMessages };
}
"""


def _run_node(body: str) -> dict[str, Any]:
    assert NODE_BIN is not None, "node runtime is required for JS unit tests"
    core_js_path = json.dumps(str(ASSETS_DIR / "flightdeck-core.js"))
    script = f"const CORE_JS = {core_js_path};\n{_COMMON_HARNESS}\n(async () => {{\n{body}\n}})();\n"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_http_401_pauses_sync_preserves_drafts_outbox_idb_and_strips_stale_headers() -> None:
    out = _run_node(
        r"""
  let mode = 'boot';
  const fetchCalls = [];
  const env = makeSandbox({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    telegramInitData: 'auth_date=1000&user=old_tma&hash=oldhash',
    fetch: async (url, opts) => {
      const hdrs = Object.assign({}, (opts && opts.headers) || {});
      fetchCalls.push({ url, method: (opts && opts.method) || 'GET', headers: hdrs });
      if (url === '/api/auth/whoami') {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            authenticated: true,
            tenant_id: 'acme',
            user_id: 'op-alice',
            email: 'alice@acme.test'
          })
        };
      }
      if (mode === '401_tma') {
        return {
          ok: false,
          status: 401,
          text: async () => JSON.stringify({
            error: 'TELEGRAM_INIT_DATA_EXPIRED',
            message: 'Telegram Mini App session expired. Reopen FlightDeck from Telegram.'
          })
        };
      }
      if (mode === '401_generic') {
        return {
          ok: false,
          status: 401,
          text: async () => JSON.stringify({
            error: 'UNAUTHORIZED',
            message: 'Session expired'
          })
        };
      }
      if (mode === '403') {
        return {
          ok: false,
          status: 403,
          text: async () => JSON.stringify({
            error: 'FORBIDDEN_TENANT_SCOPE',
            message: 'Forbidden'
          })
        };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ ok: true, updated_at: '2026-12-27T12:00:00Z' })
      };
    }
  });

  // 1. Initial authenticated session
  env.sandbox.setAuthToken('old-bearer-token');
  await env.sandbox.fetchWhoAmI();
  const ownerAfterBoot = env.sandbox.getStoredAuthOwner('acme');

  // 2. Seed local draft, state, outbox entries, and offline IndexedDB mutations with stale auth headers
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261227-001', entity: 'FieldIT', selectedStage: '01' });
  env.ls.setItem('spatialops_flightdeck_draft_v1:MAT-20261227-001:01', 'field inspection note');
  env.sandbox.enqueueOutboxMutation('MAT-20261227-001', { selectedStage: '02' }, 'stage_change');

  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/stage01/note', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': 'Bearer stale-idb-token',
      'X-Telegram-Init-Data': 'stale-init-data'
    },
    body: JSON.stringify({ matter_id: 'MAT-20261227-001', note: 'offline 1' })
  });
  await env.sandbox.apiFetch('/api/stage01/photo', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': 'Bearer stale-idb-token',
      'X-Telegram-Init-Data': 'stale-init-data'
    },
    body: JSON.stringify({ matter_id: 'MAT-20261227-001', photo: 'offline 2' })
  });
  const queuedCountBefore401 = await env.sandbox.getPendingMutationCount('acme');

  // 3. Reconnect with expired Telegram session (HTTP 401 TELEGRAM_INIT_DATA_EXPIRED)
  env.win.navigator.onLine = true;
  mode = '401_tma';

  const flush401Res = await env.sandbox.flushOutbox('MAT-20261227-001', { bypassBackoff: true });
  const outboxAfter401 = env.sandbox.getPendingOutboxCount('MAT-20261227-001');
  const draftAfter401 = env.ls.getItem('spatialops_flightdeck_draft_v1:MAT-20261227-001:01');
  const tokenAfter401 = env.sandbox.getAuthToken();
  const sessionAfter401 = env.sandbox.getAuthSession();
  const ownerAfter401 = env.sandbox.getStoredAuthOwner('acme');

  // 4. Replay IndexedDB queue against HTTP 401 -> halts on first 401, keeps full remaining count, emits auth-required once
  const replay401Res = await env.sandbox.replayOfflineQueue('acme');
  const idbCountAfter401 = await env.sandbox.getPendingMutationCount('acme');
  const authRequiredEvents = env.dispatched.filter(e => e && e.type === 'flightdeck:auth-required');

  // 5. Same user re-authenticates with fresh token + fresh Telegram initData -> auto-resumes both queues with fresh headers
  mode = 'ok';
  env.win.Telegram.WebApp.initData = 'auth_date=2000&user=fresh_tma&hash=freshhash';
  env.sandbox.setAuthToken('fresh-bearer-token');
  const callsBeforeReauth = fetchCalls.length;
  const reauthWhoAmI = await env.sandbox.fetchWhoAmI();

  const outboxAfterReauth = env.sandbox.getPendingOutboxCount('MAT-20261227-001');
  const idbCountAfterReauth = await env.sandbox.getPendingMutationCount('acme');
  const draftAfterReauth = env.ls.getItem('spatialops_flightdeck_draft_v1:MAT-20261227-001:01');
  const reauthCalls = fetchCalls.slice(callsBeforeReauth);

  // 6. Verify HTTP 403 still drops blocked items (distinct from 401 pause)
  env.win.navigator.onLine = false;
  await env.sandbox.apiFetch('/api/forbidden-action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ matter_id: 'MAT-20261227-001' })
  });
  env.sandbox.enqueueOutboxMutation('MAT-20261227-001', { selectedStage: '03' }, 'forbidden_stage');
  env.win.navigator.onLine = true;
  mode = '403';
  const replay403Res = await env.sandbox.replayOfflineQueue('acme');
  const flush403Res = await env.sandbox.flushOutbox('MAT-20261227-001', { bypassBackoff: true });

  process.stdout.write(JSON.stringify({
    ownerAfterBoot,
    queuedCountBefore401,
    flush401Res,
    outboxAfter401,
    draftAfter401,
    tokenAfter401,
    sessionAfter401,
    ownerAfter401,
    replay401Res,
    idbCountAfter401,
    authRequiredCount: authRequiredEvents.length,
    authNotices: env.authNotices,
    reauthOk: Boolean(reauthWhoAmI && reauthWhoAmI.ok),
    outboxAfterReauth,
    idbCountAfterReauth,
    draftAfterReauth,
    reauthCalls,
    replay403Res,
    flush403Res
  }) + '\n');
"""
    )

    assert out["ownerAfterBoot"] == {"tenant_id": "acme", "user_id": "op-alice"}
    assert out["queuedCountBefore401"] == 2

    # 401 pauses flushOutbox and clears only credentials
    assert out["flush401Res"]["status"] == "auth_required"
    assert out["outboxAfter401"] == 1
    assert out["draftAfter401"] == "field inspection note"
    assert out["tokenAfter401"] == ""
    assert out["sessionAfter401"] is None
    assert out["ownerAfter401"] == {"tenant_id": "acme", "user_id": "op-alice"}

    # Auth banner explicitly states unsynced local changes are preserved
    notices_401 = [n for n in out["authNotices"] if n["status"] == 401]
    assert len(notices_401) >= 1
    assert "preserved" in notices_401[0]["rendered"].lower()

    # 401 pauses replayOfflineQueue on the first item, preserving full remaining count
    assert out["replay401Res"]["pausedAuth"] is True
    assert out["replay401Res"]["droppedAuth"] == 0
    assert out["replay401Res"]["remaining"] == 2
    assert out["idbCountAfter401"] == 2
    assert out["authRequiredCount"] == 1

    # Same-user re-authentication automatically flushes outbox and replays IndexedDB with fresh credentials
    assert out["reauthOk"] is True
    assert out["outboxAfterReauth"] == 0
    assert out["idbCountAfterReauth"] == 0
    assert out["draftAfterReauth"] == "field inspection note"

    replayed_idb_calls = [
        c for c in out["reauthCalls"] if c["url"] in ("/api/stage01/note", "/api/stage01/photo")
    ]
    assert len(replayed_idb_calls) == 2
    for call in replayed_idb_calls:
        assert call["headers"].get("Authorization") == "Bearer fresh-bearer-token"
        assert call["headers"].get("X-Telegram-Init-Data") == "auth_date=2000&user=fresh_tma&hash=freshhash"
        assert "stale-idb-token" not in json.dumps(call["headers"])
        assert "stale-init-data" not in json.dumps(call["headers"])

    # HTTP 403 pauses replay non-destructively (auth_paused) and preserves queued items
    assert out["replay403Res"]["pausedAuth"] is True
    assert out["replay403Res"]["droppedAuth"] == 0
    assert out["replay403Res"]["remaining"] == 1
    assert out["flush403Res"]["status"] == "auth_required"
    assert out["flush403Res"]["remaining"] == 1


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_identity_mismatch_switch_tenant_and_explicit_signout_wipe_tenant_state() -> None:
    out = _run_node(
        r"""
  let whoamiIdentity = { tenant_id: 'acme', user_id: 'op-alice' };
  const env = makeSandbox({
    dataset: { tenantId: 'acme', tenantSlug: 'acme' },
    onLine: true,
    fetch: async (url) => {
      if (url === '/api/auth/whoami') {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify(Object.assign({ authenticated: true }, whoamiIdentity))
        };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    }
  });

  async function seedLocalWork(tid, mid) {
    env.sandbox.setActiveTenantId(tid);
    env.sandbox.saveLocalOnly({ matter_id: mid, entity: 'FieldIT' });
    env.ls.setItem('spatialops_flightdeck_draft_v1:' + mid + ':00', 'sensitive draft');
    env.sandbox.enqueueOutboxMutation(mid, { selectedStage: '01' }, 'edit');
    env.win.navigator.onLine = false;
    await env.sandbox.apiFetch('/api/stage01/note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ matter_id: mid })
    });
    env.win.navigator.onLine = true;
  }

  // Case A: Same tenant, DIFFERENT user re-authenticates -> wipes prior user's drafts, outbox, and IDB
  env.sandbox.setAuthToken('alice-token');
  await env.sandbox.fetchWhoAmI();
  await seedLocalWork('acme', 'MAT-20261227-101');
  env.sandbox.clearAuthCredentials();

  whoamiIdentity = { tenant_id: 'acme', user_id: 'op-bob' };
  env.sandbox.setAuthToken('bob-token');
  await env.sandbox.fetchWhoAmI();
  const caseA = {
    draft: env.ls.getItem('spatialops_flightdeck_draft_v1:MAT-20261227-101:00'),
    outbox: env.sandbox.getPendingOutboxCount('MAT-20261227-101'),
    idb: await env.sandbox.getPendingMutationCount('acme'),
    owner: env.sandbox.getStoredAuthOwner('acme')
  };

  // Case B: DIFFERENT tenant re-authenticates -> wipes previous tenant's drafts, outbox, and IDB
  await seedLocalWork('acme', 'MAT-20261227-102');
  env.sandbox.clearAuthCredentials();
  whoamiIdentity = { tenant_id: 'northwind', user_id: 'op-carol' };
  env.sandbox.setAuthToken('carol-token');
  await env.sandbox.fetchWhoAmI();
  const caseB = {
    draft: env.ls.getItem('spatialops_flightdeck_draft_v1:MAT-20261227-102:00'),
    acmeOutbox: env.sandbox.readOutboxMap('acme'),
    acmeIdb: await env.sandbox.getPendingMutationCount('acme'),
    activeTenant: env.sandbox.getActiveTenantId(),
    owner: env.sandbox.getStoredAuthOwner('northwind')
  };

  // Case C: Explicit switchTenant wipes previous tenant state
  await seedLocalWork('northwind', 'MAT-20261227-103');
  await env.sandbox.switchTenant('contoso');
  const caseC = {
    draft: env.ls.getItem('spatialops_flightdeck_draft_v1:MAT-20261227-103:00'),
    northwindOutbox: env.sandbox.readOutboxMap('northwind'),
    northwindIdb: await env.sandbox.getPendingMutationCount('northwind'),
    activeTenant: env.sandbox.getActiveTenantId()
  };

  // Case D: Explicit clearAuthSession() wipes tenant state + credentials
  await seedLocalWork('contoso', 'MAT-20261227-104');
  env.sandbox.clearAuthSession();
  await new Promise(r => setTimeout(r, 20));
  const caseD = {
    token: env.sandbox.getAuthToken(),
    session: env.sandbox.getAuthSession(),
    draft: env.ls.getItem('spatialops_flightdeck_draft_v1:MAT-20261227-104:00'),
    contosoOutbox: env.sandbox.readOutboxMap('contoso'),
    contosoIdb: await env.sandbox.getPendingMutationCount('contoso')
  };

  process.stdout.write(JSON.stringify({ caseA, caseB, caseC, caseD }) + '\n');
"""
    )

    assert out["caseA"]["draft"] is None
    assert out["caseA"]["outbox"] == 0
    assert out["caseA"]["idb"] == 0
    assert out["caseA"]["owner"] == {"tenant_id": "acme", "user_id": "op-bob"}

    assert out["caseB"]["draft"] is None
    assert out["caseB"]["acmeOutbox"] == {}
    assert out["caseB"]["acmeIdb"] == 0
    assert out["caseB"]["activeTenant"] == "northwind"
    assert out["caseB"]["owner"] == {"tenant_id": "northwind", "user_id": "op-carol"}

    assert out["caseC"]["draft"] is None
    assert out["caseC"]["northwindOutbox"] == {}
    assert out["caseC"]["northwindIdb"] == 0
    assert out["caseC"]["activeTenant"] == "contoso"

    assert out["caseD"]["token"] == ""
    assert out["caseD"]["session"] is None
    assert out["caseD"]["draft"] is None
    assert out["caseD"]["contosoOutbox"] == {}
    assert out["caseD"]["contosoIdb"] == 0
