"""Regression tests for per-matter outbox queue, coalescing, FIFO replay,
hydration protection, beforeunload guard, header sync pill, and base_updated_at conflicts."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
NODE_BIN = shutil.which("node")

for _p in (str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db  # noqa: E402
import routes_stage01  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str, tenant_id: str = "internal") -> None:
        self.path = path
        self.headers = {"X-Tenant-Id": tenant_id}
        self.status_code: int | None = None
        self.json_body: Dict[str, Any] = {}

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        self.status_code = code
        self.json_body = payload


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(db, "LEGACY_STATE_PATH", str(data_dir / "pipeline_state.json"))
    db.reset_init_state()
    db.init_db()
    return db_path


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for frontend JS unit tests"
    res = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# Backend: POST /api/state base_updated_at optimistic concurrency
# ---------------------------------------------------------------------------


def test_post_state_detects_stale_base_updated_at_conflict_and_returns_snapshot(isolated_db: Path) -> None:
    mid = "MAT-20261226-001"
    created = db.create_matter("internal", mid, entity="SpatialOps", isolated=True, selected_stage="00", intake_summary="Initial scope")
    assert created["updated_at"]

    # Another session updates the matter to a newer timestamp
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE matters SET intake_summary = ?, updated_at = ? WHERE matter_id = ?",
            ("Server newer scope", "2099-01-01T00:00:10Z", mid),
        )

    # Stale client replays with older base_updated_at -> HTTP 409 STATE_CONFLICT
    h_conflict = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_conflict,
        "/api/state",
        {
            "matter_id": mid,
            "intake_summary": "Offline local scope",
            "base_updated_at": "2099-01-01T00:00:01Z",
        },
    )
    assert h_conflict.status_code == 409
    assert h_conflict.json_body["error"] == "STATE_CONFLICT"
    assert h_conflict.json_body["server_updated_at"] == "2099-01-01T00:00:10Z"
    assert h_conflict.json_body["base_updated_at"] == "2099-01-01T00:00:01Z"
    assert h_conflict.json_body["server_state"]["intake_summary"] == "Server newer scope"

    # DB row must remain untouched after conflict
    after_conflict = db.get_state("internal", mid)
    assert after_conflict["intake_summary"] == "Server newer scope"

    # Matching base_updated_at succeeds (HTTP 200)
    h_match = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_match,
        "/api/state",
        {
            "matter_id": mid,
            "intake_summary": "Merged scope",
            "base_updated_at": "2099-01-01T00:00:10Z",
        },
    )
    assert h_match.status_code == 200
    assert h_match.json_body["intake_summary"] == "Merged scope"

    # Omitting base_updated_at (manual force retry) succeeds
    h_force = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h_force,
        "/api/state",
        {
            "matter_id": mid,
            "intake_summary": "Force-retried scope",
        },
    )
    assert h_force.status_code == 200
    assert h_force.json_body["intake_summary"] == "Force-retried scope"


def test_post_state_quote_brake_still_enforced_when_base_updated_at_omitted_or_stale(isolated_db: Path) -> None:
    mid = "MAT-20261226-002"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=True, selected_stage="03-m1")

    h = _DummyHandler("/api/state")
    routes_stage01.handle_post_stage01(
        h,
        "/api/state",
        {
            "matter_id": mid,
            "selectedStage": "02",
            "base_updated_at": "2020-01-01T00:00:00Z",
            "force": True,
        },
    )
    assert h.status_code == 409
    assert h.json_body["error"] == "QUOTE_BRAKE_ENGAGED"


# ---------------------------------------------------------------------------
# Frontend: Outbox persistence, coalescing, FIFO replay, listeners, pill, guards
# ---------------------------------------------------------------------------


_JS_HARNESS = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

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
    disabled: false,
    hidden: false,
    dataset: {{}},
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
    insertBefore(child, ref) {{
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    }},
    insertAdjacentElement(pos, child) {{
      child.parentElement = this.parentElement;
      if (this.parentElement) this.parentElement.children.push(child);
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
  let _innerHTML = '';
  Object.defineProperty(el, 'innerHTML', {{
    configurable: true,
    get() {{ return _innerHTML; }},
    set(v) {{ _innerHTML = String(v); this.children = []; }}
  }});
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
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

function createEnv(pathname, fetchImpl, initialOnline) {{
  const storage = {{}};
  const body = createElement('body');
  const header = createElement('header');
  const leftGroup = createElement('div');
  const rightGroup = createElement('div');
  header.appendChild(leftGroup);
  header.appendChild(rightGroup);
  body.appendChild(header);

  const winListeners = {{}};
  const nav = {{ onLine: initialOnline !== undefined ? initialOnline : true }};
  const win = {{
    navigator: nav,
    location: {{ pathname: pathname || '/spatialops_flight_deck/code.html', hash: '', href: 'http://localhost' + (pathname || '/') }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
    addEventListener(evt, fn) {{
      if (!winListeners[evt]) winListeners[evt] = [];
      winListeners[evt].push(fn);
    }},
    dispatchEvent(evt, eventObj) {{
      const fns = winListeners[evt] || [];
      let ret;
      fns.forEach(fn => {{ ret = fn(eventObj || {{}}); }});
      return ret;
    }}
  }};
  const doc = {{
    readyState: 'complete',
    activeElement: null,
    body,
    createElement,
    getElementById(id) {{ return queryAll(body, '#' + id)[0] || null; }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
    navigator: nav,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    setTimeout,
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
    refreshStepperVisuals() {{}},
    renderTriageStatusFromRemote() {{}},
    renderStage00Payloads() {{}},
    refreshRailGateBadges() {{}}
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, nav, storage, winListeners, header }};
}}

function loadScript(sandbox, name) {{
  const code = fs.readFileSync(ASSETS + '/' + name, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: name }});
}}
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_outbox_coalescing_fifo_and_per_matter_isolation() -> None:
    script = _JS_HARNESS + """
(async () => {
  const sent = [];
  const { sandbox, nav, storage } = createEnv('/stage_00_intake_router_canonical_json/code.html', async (url, opts) => {
    if (url === '/api/state' && opts && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      sent.push(body);
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: body.matter_id, updated_at: '2026-12-26T10:00:0' + sent.length + 'Z' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  }, false);

  loadScript(sandbox, 'flightdeck-core.js');

  // Matter A edits while offline: repeated intake_summary edits should coalesce
  sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', selectedStage: '00' });
  sandbox.saveState({ intake_summary: 'Draft 1' });
  sandbox.saveState({ intake_summary: 'Draft 2' });
  sandbox.saveState({ intake_summary: 'Draft 3 final' });
  // Distinct stage transition and event log must preserve FIFO order
  sandbox.saveState({ selectedStage: '01' });
  sandbox.saveState({ gates: { '00': 'LOCKED' } }, 'Stage 00 locked');
  sandbox.saveState({ selectedStage: '03-m1' });

  // Switch to Matter B while offline
  sandbox.resetMatterState({ matter_id: 'MAT-20261226-002', selectedStage: '00' });
  sandbox.saveState({ intake_summary: 'Matter B scope' });

  const outboxBefore = sandbox.readOutboxMap();

  // Come back online and flush only Matter B first
  nav.onLine = true;
  await sandbox.flushOutbox('MAT-20261226-002');
  const sentAfterB = sent.slice();
  const remainingA = sandbox.getPendingOutboxCount('MAT-20261226-001');

  // Now flush Matter A
  await sandbox.flushOutbox('MAT-20261226-001');
  const remainingAAfter = sandbox.getPendingOutboxCount('MAT-20261226-001');

  process.stdout.write(JSON.stringify({
    matterAQueueLen: outboxBefore['MAT-20261226-001'].length,
    matterBQueueLen: outboxBefore['MAT-20261226-002'].length,
    sentAfterB,
    remainingA,
    remainingAAfter,
    allSent: sent
  }) + '\\n');
})();
"""
    out = _run_node(script)
    # 3 intake_summary edits coalesced into 1 + 3 distinct transitions/events = 4 entries
    assert out["matterAQueueLen"] == 4
    assert out["matterBQueueLen"] == 1
    # Flushing Matter B must NEVER replay Matter A's mutations
    assert len(out["sentAfterB"]) == 1
    assert out["sentAfterB"][0]["matter_id"] == "MAT-20261226-002"
    assert out["sentAfterB"][0]["intake_summary"] == "Matter B scope"
    assert out["remainingA"] == 4
    # Flushing Matter A replays in strict FIFO order
    assert out["remainingAAfter"] == 0
    a_sent = [x for x in out["allSent"] if x["matter_id"] == "MAT-20261226-001"]
    assert len(a_sent) == 4
    assert a_sent[0]["intake_summary"] == "Draft 3 final"
    assert a_sent[1]["selectedStage"] == "01"
    assert a_sent[2]["event"] == "Stage 00 locked"
    assert a_sent[2]["gates"] == {"00": "LOCKED"}
    assert a_sent[3]["selectedStage"] == "03-m1"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_outbox_keeps_5xx_and_network_failures_and_triggers_beforeunload_and_online_flush() -> None:
    script = _JS_HARNESS + """
(async () => {
  let mode = '500';
  let postCount = 0;
  const { sandbox, win, nav, winListeners } = createEnv('/stage_00_intake_router_canonical_json/code.html', async (url, opts) => {
    if (url === '/api/state' && opts && opts.method === 'POST') {
      postCount++;
      if (mode === '500') {
        return { ok: false, status: 503, text: async () => JSON.stringify({ error: 'db_busy' }) };
      }
      if (mode === 'net') {
        throw new Error('offline');
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261226-001', updated_at: '2026-12-26T10:05:00Z' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  }, true);

  loadScript(sandbox, 'flightdeck-core.js');
  sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', selectedStage: '00' });

  // beforeunload should NOT warn when outbox is empty
  let preventedEmpty = false;
  const evEmpty = { preventDefault() { preventedEmpty = true; }, returnValue: undefined };
  win.dispatchEvent('beforeunload', evEmpty);

  // Trigger HTTP 503 -> entry stays in outbox
  sandbox.saveState({ intake_summary: 'Pending 503 draft' });
  await new Promise(r => setTimeout(r, 20));
  const countAfter503 = sandbox.getPendingOutboxCount('MAT-20261226-001');

  // beforeunload SHOULD warn when outbox has unsynced entries
  let preventedPending = false;
  const evPending = { preventDefault() { preventedPending = true; }, returnValue: undefined };
  win.dispatchEvent('beforeunload', evPending);

  // Go offline, then back online with server healthy -> online listener flushes outbox
  nav.onLine = false;
  win.dispatchEvent('offline');
  mode = 'ok';
  nav.onLine = true;
  win.dispatchEvent('online');
  await new Promise(r => setTimeout(r, 25));
  const countAfterOnline = sandbox.getPendingOutboxCount('MAT-20261226-001');

  process.stdout.write(JSON.stringify({
    hasOnlineListener: Boolean(winListeners.online && winListeners.online.length),
    hasOfflineListener: Boolean(winListeners.offline && winListeners.offline.length),
    hasBeforeUnloadListener: Boolean(winListeners.beforeunload && winListeners.beforeunload.length),
    preventedEmpty,
    returnValEmpty: evEmpty.returnValue,
    countAfter503,
    preventedPending,
    returnValPending: evPending.returnValue,
    countAfterOnline,
    postCount
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["hasOnlineListener"] is True
    assert out["hasOfflineListener"] is True
    assert out["hasBeforeUnloadListener"] is True
    assert out["preventedEmpty"] is False
    assert out.get("returnValEmpty") is None
    assert out["countAfter503"] == 1
    assert out["preventedPending"] is True
    assert out["returnValPending"] == ""
    assert out["countAfterOnline"] == 0
    assert out["postCount"] >= 2


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_wire_header_shell_flushes_before_hydrate_and_protects_pending_fields() -> None:
    script = _JS_HARNESS + """
(async () => {
  const callOrder = [];
  let postShouldFail = false;

  const { sandbox, doc, nav } = createEnv('/stage_00_intake_router_canonical_json/code.html', async (url, opts) => {
    if (url === '/api/state' && opts && opts.method === 'POST') {
      callOrder.push('POST');
      if (postShouldFail) {
        return { ok: false, status: 503, text: async () => JSON.stringify({ error: 'unavailable' }) };
      }
      const b = JSON.parse(opts.body);
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: b.matter_id, intake_summary: b.intake_summary, updated_at: '2026-12-26T11:00:00Z' }) };
    }
    if (url.startsWith('/api/state?')) {
      callOrder.push('GET');
      return {
        ok: true,
        status: 200,
        json: async () => ({
          matter_id: 'MAT-20261226-001',
          nickname: 'Remote Nick',
          intake_summary: 'STALE SERVER SCOPE',
          entity: 'SpatialOps',
          isolated: true,
          selectedStage: '00',
          updated_at: '2026-12-26T10:00:00Z',
          gates: { '00': 'CLEARED' }
        })
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  }, false);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');

  // Queue an offline edit
  sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', nickname: 'Old Nick', intake_summary: '' });
  sandbox.saveState({ intake_summary: 'OFFLINE SENTINEL DRAFT' });

  // Case 1: Reconnect where POST fails with 503 -> GET must NOT clobber intake_summary, but updates nickname
  nav.onLine = true;
  postShouldFail = true;
  sandbox.wireHeaderShell();
  await new Promise(r => setTimeout(r, 30));
  const stateWhilePending = sandbox.loadState();
  const orderAfterFail = callOrder.slice();

  // Case 2: Backend recovers -> manual retry in header sync pill flushes outbox
  postShouldFail = false;
  const pill = doc.getElementById('fd-sync-status-pill');
  const pillAriaLive = pill ? pill.getAttribute('aria-live') : null;
  const retryBtn = doc.getElementById('fd-sync-retry-btn');
  const retryHiddenBefore = retryBtn ? retryBtn.hidden : true;
  retryBtn.click();
  await new Promise(r => setTimeout(r, 30));
  const labelAfterRetry = doc.getElementById('fd-sync-status-label').textContent;
  const pendingAfterRetry = sandbox.getPendingOutboxCount('MAT-20261226-001');

  process.stdout.write(JSON.stringify({
    orderAfterFail,
    scopeWhilePending: stateWhilePending.intake_summary,
    nicknameUpdated: stateWhilePending.nickname,
    pillAriaLive,
    retryHiddenBefore,
    labelAfterRetry,
    pendingAfterRetry
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["orderAfterFail"] == ["POST", "GET"]
    assert out["scopeWhilePending"] == "OFFLINE SENTINEL DRAFT"
    assert out["nicknameUpdated"] == "Remote Nick"
    assert out["pillAriaLive"] == "polite"
    assert out["retryHiddenBefore"] is False
    assert out["labelAfterRetry"] == "Synced"
    assert out["pendingAfterRetry"] == 0


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_state_conflict_pauses_replay_and_supports_reload_and_force_retry() -> None:
    script = _JS_HARNESS + """
(async () => {
  const posts = [];
  const { sandbox, doc } = createEnv('/stage_00_intake_router_canonical_json/code.html', async (url, opts) => {
    if (url === '/api/state' && opts && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      posts.push(body);
      if (body.base_updated_at === '2026-12-26T09:00:00Z') {
        return {
          ok: false,
          status: 409,
          text: async () => JSON.stringify({
            error: 'STATE_CONFLICT',
            message: 'Newer server revision exists',
            server_updated_at: '2026-12-26T09:30:00Z',
            server_state: {
              matter_id: 'MAT-20261226-001',
              nickname: 'Server Callsign',
              intake_summary: 'Authoritative Server Scope',
              entity: 'SpatialOps',
              isolated: true,
              selectedStage: '00',
              updated_at: '2026-12-26T09:30:00Z',
              gates: {}
            }
          })
        };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: body.matter_id, updated_at: '2026-12-26T09:45:00Z' }) };
    }
    return { ok: true, status: 200, json: async () => null };
  }, true);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');

  sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', intake_summary: 'Old' });
  sandbox.setMatterUpdatedAt('MAT-20261226-001', '2026-12-26T09:00:00Z');
  sandbox.mountHeaderSyncPill(null);

  sandbox.saveState({ intake_summary: 'Conflicting Local Draft' });
  await new Promise(r => setTimeout(r, 25));

  const pillState = doc.getElementById('fd-sync-status-pill').dataset.syncState;
  const pillLabel = doc.getElementById('fd-sync-status-label').textContent;
  const reloadHidden = doc.getElementById('fd-sync-reload-btn').hidden;
  const retryHidden = doc.getElementById('fd-sync-retry-btn').hidden;

  // Automatic flush while conflicted must pause without sending another POST
  const postCountBeforeAuto = posts.length;
  await sandbox.flushOutbox('MAT-20261226-001');
  const postCountAfterAuto = posts.length;

  // Clicking Retry force-replays WITHOUT base_updated_at and resolves conflict
  doc.getElementById('fd-sync-retry-btn').click();
  await new Promise(r => setTimeout(r, 25));
  const afterForceState = doc.getElementById('fd-sync-status-pill').dataset.syncState;
  const forcePayload = posts[posts.length - 1];

  // Trigger conflict again and test Reload button
  sandbox.setMatterUpdatedAt('MAT-20261226-001', '2026-12-26T09:00:00Z');
  sandbox.saveState({ intake_summary: 'Second Conflict Draft' });
  await new Promise(r => setTimeout(r, 25));
  doc.getElementById('fd-sync-reload-btn').click();
  await new Promise(r => setTimeout(r, 20));
  const afterReloadLocal = sandbox.loadState();
  const afterReloadPending = sandbox.getPendingOutboxCount('MAT-20261226-001');

  process.stdout.write(JSON.stringify({
    pillState,
    pillLabel,
    reloadHidden,
    retryHidden,
    pausedAutoReplay: postCountBeforeAuto === postCountAfterAuto,
    afterForceState,
    forceHadBaseUpdatedAt: 'base_updated_at' in forcePayload,
    afterReloadScope: afterReloadLocal.intake_summary,
    afterReloadPending
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["pillState"] == "conflict"
    assert "Conflict" in out["pillLabel"]
    assert out["reloadHidden"] is False
    assert out["retryHidden"] is False
    assert out["pausedAutoReplay"] is True
    assert out["afterForceState"] == "synced"
    assert out["forceHadBaseUpdatedAt"] is False
    assert out["afterReloadScope"] == "Authoritative Server Scope"
    assert out["afterReloadPending"] == 0
