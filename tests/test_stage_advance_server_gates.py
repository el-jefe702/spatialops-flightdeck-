"""Targeted UI regression tests verifying all five stage advance controls route
through dedicated backend stage endpoints and server-confirmed state updates
without emitting client-side `gates` verdicts to POST /api/state."""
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

_HARNESS = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function makeClassList(el) {{
  const set = new Set();
  return {{
    add: (...cls) => cls.forEach(c => set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    toggle: (c, force) => {{
      const next = force === undefined ? !set.has(c) : Boolean(force);
      if (next) set.add(c); else set.delete(c);
      return next;
    }},
    contains: c => set.has(c)
  }};
}}

function createElement(tag, id) {{
  const attrs = {{}};
  const listeners = {{}};
  const el = {{
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    innerHTML: '',
    value: '',
    href: '',
    hidden: false,
    disabled: false,
    dataset: {{}},
    style: {{ setProperty() {{}} }},
    children: [],
    parentElement: null,
    setAttribute(k, v) {{
      attrs[k] = String(v);
      if (k === 'id') el.id = String(v);
      if (k.startsWith('data-')) {{
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        el.dataset[camel] = String(v);
      }}
    }},
    getAttribute(k) {{
      if (k === 'id') return el.id || null;
      return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null;
    }},
    hasAttribute(k) {{
      return Object.prototype.hasOwnProperty.call(attrs, k);
    }},
    removeAttribute(k) {{
      delete attrs[k];
    }},
    appendChild(child) {{
      child.parentElement = el;
      el.children.push(child);
      return child;
    }},
    insertBefore(child, ref) {{
      child.parentElement = el;
      const idx = el.children.indexOf(ref);
      if (idx >= 0) el.children.splice(idx, 0, child);
      else el.children.push(child);
      return child;
    }},
    removeChild(child) {{
      el.children = el.children.filter(c => c !== child);
      child.parentElement = null;
      return child;
    }},
    remove() {{
      if (el.parentElement) el.parentElement.removeChild(el);
    }},
    insertAdjacentElement(_pos, child) {{
      if (el.parentElement) el.parentElement.appendChild(child);
      else el.appendChild(child);
      return child;
    }},
    addEventListener(evt, fn) {{
      (listeners[evt] = listeners[evt] || []).push(fn);
    }},
    dispatchEvent(evt) {{
      (listeners[evt.type] || []).forEach(fn => fn.call(el, evt));
    }},
    click() {{
      (listeners.click || []).forEach(fn => fn.call(el, {{
        type: 'click',
        currentTarget: el,
        target: el,
        preventDefault() {{}}
      }}));
    }},
    querySelector(sel) {{
      return el.querySelectorAll(sel)[0] || null;
    }},
    querySelectorAll(sel) {{
      const out = [];
      const parts = String(sel).split(',').map(s => s.trim()).filter(Boolean);
      function matches(node, s) {{
        if (s.startsWith('#')) return node.id === s.slice(1);
        if (s.startsWith('.')) return String(node.className || '').split(/\\s+/).includes(s.slice(1));
        if (s.includes('[data-stage]')) return node.dataset && node.dataset.stage !== undefined;
        if (s.includes('[data-component-id="button-primary"]')) return node.getAttribute('data-component-id') === 'button-primary';
        if (s.includes('[data-component-id="button-secondary"]')) return node.getAttribute('data-component-id') === 'button-secondary';
        if (s.includes('[aria-label="Stage Inspector Drawer"]')) return node.getAttribute('aria-label') === 'Stage Inspector Drawer';
        if (s.includes('[aria-label="Colab Compiler Output"]')) return node.getAttribute('aria-label') === 'Colab Compiler Output';
        if (s.includes('[aria-label="Freeze and Ship Gate"]')) return node.getAttribute('aria-label') === 'Freeze and Ship Gate';
        if (s.startsWith('a[')) return node.tagName === 'A';
        return node.tagName === s.toUpperCase();
      }}
      function walk(node) {{
        for (const c of node.children || []) {{
          if (parts.some(p => matches(c, p))) out.push(c);
          walk(c);
        }}
      }}
      walk(el);
      return out;
    }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

async function waitUntil(predicate, timeoutMs = 1500, stepMs = 10) {{
  const deadline = Date.now() + timeoutMs;
  while (!predicate() && Date.now() < deadline) {{
    await new Promise(r => setTimeout(r, stepMs));
  }}
}}

function createEnv(pathname, fetchImpl, options = {{}}) {{
  const storage = {{}};
  const sessStorage = {{}};
  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);
  const search = options.search || '';
  const win = {{
    location: {{
      pathname,
      search,
      hash: '',
      href: 'http://localhost' + pathname + search,
      origin: 'http://localhost'
    }},
    localStorage: {{
      getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: k => {{ delete storage[k]; }}
    }},
    sessionStorage: {{
      getItem: k => Object.prototype.hasOwnProperty.call(sessStorage, k) ? sessStorage[k] : null,
      setItem: (k, v) => {{ sessStorage[k] = String(v); }},
      removeItem: k => {{ delete sessStorage[k]; }}
    }},
    navigator: {{ onLine: true }},
    addEventListener() {{}},
    dispatchEvent() {{}}
  }};
  const doc = {{
    readyState: 'complete',
    body,
    documentElement: createElement('html'),
    createElement: (t) => createElement(t),
    getElementById(id) {{
      const hit = body.querySelector('#' + id);
      return hit || null;
    }},
    querySelector: sel => body.querySelector(sel),
    querySelectorAll: sel => body.querySelectorAll(sel),
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
    document: doc,
    navigator: win.navigator,
    URLSearchParams,
    CustomEvent: function (type, init) {{ this.type = type; this.detail = init && init.detail; }},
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
    Set,
    Map,
    encodeURIComponent,
    decodeURIComponent,
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    refreshStepperVisuals() {{}}
  }};
  vm.createContext(sandbox);
  return {{ sandbox, win, doc, body, main }};
}}

function loadScript(sandbox, filename) {{
  vm.runInContext(fs.readFileSync(ASSETS + '/' + filename, 'utf8'), sandbox, {{ filename }});
}}
"""


def _run_node(script: str) -> Any:
    assert NODE_BIN is not None, "node binary required"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
    assert lines, f"Expected JSON output from node, got empty stdout (stderr={res.stderr})"
    return json.loads(lines[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_awaits_lock_specs_and_sends_no_gates_to_state() -> None:
    script = _HARNESS + """
(async () => {
  async function runCase(mode) {
    const calls = [];
    let releaseLockSpecs = null;
    const fetchImpl = async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, method: (opts && opts.method) || 'GET', body });
      if (url === '/api/stage01/lock_specs') {
        if (mode === 'delayed_ok') {
          await new Promise(r => { releaseLockSpecs = r; });
        }
        if (mode === '409_lock') {
          return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'STAGE_BLOCKED', message: 'Stage 00 must be locked first' }) };
        }
        if (mode === 'network_lock') {
          throw new Error('offline');
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            status: 'locked',
            state: {
              matter_id: body.matter_id,
              updated_at: '2026-12-28T12:00:00Z',
              gates: { '00': 'LOCKED', '01': 'SPECS_LOCKED' }
            }
          })
        };
      }
      if (url === '/api/state') {
        if (mode === '409_state') {
          return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'STAGE_GUARD', message: 'Cannot advance to 03-m1 yet' }) };
        }
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, selectedStage: body.selectedStage, updated_at: '2026-12-28T12:00:01Z' }) };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl);
    const btn = createElement('button');
    btn.textContent = 'Lock Pre-Work & Advance to 03-M1';
    main.appendChild(btn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001', selectedStage: '01', gates: { '00': 'LOCKED', '01': 'OPEN' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    calls.length = 0;
    const startHref = win.location.href;
    btn.click();

    let navigatedBeforeLockResolved = false;
    let stateCallsBeforeLockResolved = 0;
    if (mode === 'delayed_ok') {
      await waitUntil(() => typeof releaseLockSpecs === 'function', 1000, 10);
      await new Promise(r => setTimeout(r, 25));
      navigatedBeforeLockResolved = win.location.href !== startHref;
      stateCallsBeforeLockResolved = calls.filter(c => c.url === '/api/state').length;
      releaseLockSpecs();
      await waitUntil(() => win.location.href !== startHref, 1500, 10);
    } else {
      await waitUntil(() => Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 25));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      calls,
      navigatedBeforeLockResolved,
      stateCallsBeforeLockResolved,
      finalHref: win.location.href,
      stayedOnPage: win.location.href === startHref,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  const ok = await runCase('delayed_ok');
  const err409Lock = await runCase('409_lock');
  const errNetLock = await runCase('network_lock');
  const err409State = await runCase('409_state');
  process.stdout.write(JSON.stringify({ ok, err409Lock, errNetLock, err409State }) + '\\n');
})();
"""
    out = _run_node(script)

    ok = out["ok"]
    assert ok["navigatedBeforeLockResolved"] is False
    assert ok["stateCallsBeforeLockResolved"] == 0
    assert [c["url"] for c in ok["calls"]] == ["/api/stage01/lock_specs", "/api/state"]
    state_body = ok["calls"][1]["body"]
    assert "gates" not in state_body
    assert state_body["selectedStage"] == "03-m1"
    assert ok["state"]["gates"]["01"] == "SPECS_LOCKED"
    assert ok["state"]["selectedStage"] == "03-m1"
    assert "stage_03_rev_invoicer_mode_1_mode_2" in ok["finalHref"]

    for key in ("err409Lock", "errNetLock"):
        res = out[key]
        assert [c["url"] for c in res["calls"]] == ["/api/stage01/lock_specs"]
        assert res["stayedOnPage"] is True
        assert res["state"]["selectedStage"] == "01"
        assert res["toastTone"] == "error"
    assert "Stage 00 must be locked first" in out["err409Lock"]["toastText"]

    err_state = out["err409State"]
    assert [c["url"] for c in err_state["calls"]] == ["/api/stage01/lock_specs", "/api/state"]
    assert "gates" not in err_state["calls"][1]["body"]
    assert err_state["stayedOnPage"] is True
    assert err_state["state"]["selectedStage"] == "01"
    assert err_state["toastTone"] == "error"
    assert "Cannot advance to 03-m1 yet" in err_state["toastText"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02c_03m2_and_04_advance_handlers_emit_no_gates_and_await_server() -> None:
    script = _HARNESS + """
(async () => {
  async function runStage02c(stateStatus) {
    const calls = [];
    const fetchImpl = async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, method: (opts && opts.method) || 'GET', body });
      if (url === '/api/stage02c/compile') {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            status: 'PASS',
            pdf_file: 'MAT-20261228-001_Deliverable.pdf',
            pdf_bytes: 1024,
            stdout: 'ok',
            state: {
              matter_id: body.matter_id,
              updated_at: '2026-12-28T12:10:00Z',
              gates: { '02c': 'PASS' }
            }
          })
        };
      }
      if (url === '/api/state') {
        if (stateStatus === 409) {
          return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'GATE_BLOCKED', message: '02c blocked by server' }) };
        }
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, selectedStage: body.selectedStage, updated_at: '2026-12-28T12:10:01Z' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [] }) };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_02c_pre_compile_qa_colab_status/code.html', fetchImpl);
    const outSec = createElement('section');
    outSec.setAttribute('aria-label', 'Colab Compiler Output');
    outSec.appendChild(createElement('header'));
    main.appendChild(outSec);
    const releaseBtn = createElement('button');
    releaseBtn.textContent = 'Approve 02c QA & Release to 03-M2';
    main.appendChild(releaseBtn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001', selectedStage: '02c', gates: { '02': 'FILES_PRODUCED', '02c': 'PENDING' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    calls.length = 0;
    const startHref = win.location.href;
    releaseBtn.click();
    if (stateStatus === 200) {
      await waitUntil(() => win.location.href !== startHref, 1500, 10);
    } else {
      await waitUntil(() => calls.some(c => c.url === '/api/state') && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 25));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      stateCalls: calls.filter(c => c.url === '/api/state'),
      stayedOnPage: win.location.href === startHref,
      finalHref: win.location.href,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  async function runStage03m2(stateStatus) {
    const calls = [];
    const fetchImpl = async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, method: (opts && opts.method) || 'GET', body });
      if (url === '/api/state') {
        if (stateStatus === 409) {
          return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'GATE_BLOCKED', message: '03-m2 blocked by server' }) };
        }
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, selectedStage: body.selectedStage, updated_at: '2026-12-28T12:20:01Z' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [] }) };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', fetchImpl, { search: '?mode=2' });
    const advBtn = createElement('button', 'fd-s03m2-advance-btn');
    advBtn.textContent = 'Advance to Stage 04';
    main.appendChild(advBtn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({
      matter_id: 'MAT-20261228-001',
      selectedStage: '03-m2',
      gates: { '03-m1': 'APPROVED', '02': 'FILES_PRODUCED', '02c': 'APPROVED', '03-m2': 'DRAFT_STAGED' }
    });
    loadScript(sandbox, 'flightdeck-actions.js');

    calls.length = 0;
    const startHref = win.location.href;
    advBtn.click();
    if (stateStatus === 200) {
      await waitUntil(() => win.location.href !== startHref, 1500, 10);
    } else {
      await waitUntil(() => calls.some(c => c.url === '/api/state') && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 25));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      stateCalls: calls.filter(c => c.url === '/api/state'),
      stayedOnPage: win.location.href === startHref,
      finalHref: win.location.href,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  async function runStage04(stateStatus) {
    const calls = [];
    const fetchImpl = async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, method: (opts && opts.method) || 'GET', body });
      if (url === '/api/stage04/commit') {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            status: 'COMMITTED',
            manifest: { purged_count: 0, qdrant_firewall: 'BLOCKED' },
            state: {
              matter_id: body.matter_id,
              updated_at: '2026-12-28T12:30:00Z',
              gates: { '04': 'COMMITTED_V1_1' }
            }
          })
        };
      }
      if (url === '/api/state') {
        if (stateStatus === 409) {
          return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'GATE_BLOCKED', message: '04 blocked by server' }) };
        }
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, selectedStage: body.selectedStage, updated_at: '2026-12-28T12:30:01Z' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [] }) };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_04_drive_catalog_architect/code.html', fetchImpl);
    const commitBtn = createElement('button');
    commitBtn.textContent = 'Commit Catalog & Advance to 05';
    main.appendChild(commitBtn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001', selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED', '04': 'DRAFT_V1_1' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    calls.length = 0;
    const startHref = win.location.href;
    commitBtn.click();
    if (stateStatus === 200) {
      await waitUntil(() => win.location.href !== startHref, 1500, 10);
    } else {
      await waitUntil(() => calls.some(c => c.url === '/api/state') && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 25));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      stateCalls: calls.filter(c => c.url === '/api/state'),
      stayedOnPage: win.location.href === startHref,
      finalHref: win.location.href,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  const res = {
    s02cOk: await runStage02c(200),
    s02c409: await runStage02c(409),
    s03m2Ok: await runStage03m2(200),
    s03m2409: await runStage03m2(409),
    s04Ok: await runStage04(200),
    s04409: await runStage04(409)
  };
  process.stdout.write(JSON.stringify(res) + '\\n');
})();
"""
    out = _run_node(script)

    # Stage 02c
    assert len(out["s02cOk"]["stateCalls"]) == 1
    assert "gates" not in out["s02cOk"]["stateCalls"][0]["body"]
    assert out["s02cOk"]["stateCalls"][0]["body"]["selectedStage"] == "03-m2"
    assert out["s02cOk"]["state"]["gates"]["02c"] == "PASS"
    assert "stage_03_rev_invoicer_mode_1_mode_2" in out["s02cOk"]["finalHref"]
    assert out["s02c409"]["stayedOnPage"] is True
    assert "02c blocked by server" in out["s02c409"]["toastText"]

    # Stage 03-M2
    assert len(out["s03m2Ok"]["stateCalls"]) == 1
    assert "gates" not in out["s03m2Ok"]["stateCalls"][0]["body"]
    assert out["s03m2Ok"]["stateCalls"][0]["body"]["selectedStage"] == "04"
    assert "stage_04_drive_catalog_architect" in out["s03m2Ok"]["finalHref"]
    assert out["s03m2409"]["stayedOnPage"] is True
    assert "03-m2 blocked by server" in out["s03m2409"]["toastText"]

    # Stage 04
    assert len(out["s04Ok"]["stateCalls"]) == 1
    assert "gates" not in out["s04Ok"]["stateCalls"][0]["body"]
    assert out["s04Ok"]["stateCalls"][0]["body"]["selectedStage"] == "05"
    assert out["s04Ok"]["state"]["gates"]["04"] == "COMMITTED_V1_1"
    assert "stage_05_self_improvement_architect" in out["s04Ok"]["finalHref"]
    assert out["s04409"]["stayedOnPage"] is True
    assert "04 blocked by server" in out["s04409"]["toastText"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_pipeline_rail_03m1_routes_via_approve_endpoint_and_handles_409() -> None:
    script = _HARNESS + """
(async () => {
  async function runRail03m1(mode) {
    const calls = [];
    const fetchImpl = async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      const method = (opts && opts.method) || 'GET';
      calls.push({ url, method, body });
      if (url === '/api/stage03m1/approve') {
        if (mode === '409') {
          return { ok: false, status: 409, text: async () => JSON.stringify({ error: 'QUOTE_BRAKE_ENGAGED', message: 'Quote below overhead floor' }) };
        }
        if (mode === 'network') {
          throw new Error('offline');
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            status: 'APPROVED',
            state: {
              matter_id: body.matter_id,
              updated_at: '2026-12-28T12:40:00Z',
              gates: { '03-m1': 'APPROVED' }
            }
          })
        };
      }
      if (method === 'POST' && url === '/api/state') {
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, selectedStage: body.selectedStage, updated_at: '2026-12-28T12:40:01Z' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [], events: [] }) };
    };

    const { sandbox, win, doc, main } = createEnv('/pipeline.html', fetchImpl);
    const aside = createElement('aside');
    aside.setAttribute('aria-label', 'Stage Inspector Drawer');
    const statusPill = createElement('span', 'drawer-status-pill');
    statusPill.textContent = 'GATE UNAPPROVED';
    const approveBtn = createElement('button');
    approveBtn.setAttribute('data-component-id', 'button-primary');
    const approveSpan = createElement('span');
    approveSpan.textContent = 'Approve Gate';
    approveBtn.appendChild(approveSpan);
    aside.appendChild(statusPill);
    aside.appendChild(approveBtn);
    main.appendChild(aside);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001', selectedStage: '03-m1', gates: { '01': 'SPECS_LOCKED', '03-m1': 'UNAPPROVED' } });
    loadScript(sandbox, 'flightdeck-shell.js');
    sandbox.wireMainFlightDeck();

    await new Promise(r => setTimeout(r, 20));
    calls.length = 0;
    const startHref = win.location.href;
    approveBtn.click();

    if (mode === 'ok') {
      await waitUntil(() => win.location.href !== startHref, 1500, 10);
    } else {
      await waitUntil(() => Boolean(doc.getElementById('flightdeck-toast')) && !approveBtn.disabled, 1500, 10);
      await new Promise(r => setTimeout(r, 20));
    }
    const toast = doc.getElementById('flightdeck-toast');
    const postCalls = calls.filter(c => c.method === 'POST');
    return {
      postCalls,
      stayedOnRail: win.location.href === startHref,
      finalHref: win.location.href,
      statusPillText: statusPill.textContent,
      approveBtnDisabled: approveBtn.disabled,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  const ok = await runRail03m1('ok');
  const err409 = await runRail03m1('409');
  const errNet = await runRail03m1('network');
  process.stdout.write(JSON.stringify({ ok, err409, errNet }) + '\\n');
})();
"""
    out = _run_node(script)

    ok = out["ok"]
    assert [c["url"] for c in ok["postCalls"]] == ["/api/stage03m1/approve", "/api/state"]
    assert "gates" not in ok["postCalls"][1]["body"]
    assert ok["postCalls"][1]["body"]["selectedStage"] == "02"
    assert ok["statusPillText"] == "GATE APPROVED"
    assert "stage_02_build_doc_executor_02b" in ok["finalHref"]
    assert ok["state"]["gates"]["03-m1"] == "APPROVED"

    for key in ("err409", "errNet"):
        res = out[key]
        assert [c["url"] for c in res["postCalls"]] == ["/api/stage03m1/approve"]
        assert res["stayedOnRail"] is True
        assert res["statusPillText"] != "GATE APPROVED"
        assert res["approveBtnDisabled"] is False
        assert res["toastTone"] == "error"
    assert "Quote below overhead floor" in out["err409"]["toastText"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_pipeline_rail_workspace_stages_open_workspace_or_advance_when_cleared() -> None:
    script = _HARNESS + """
(async () => {
  const cases = [
    { stage: '01', uncleared: 'OPEN', cleared: 'SPECS_LOCKED', selfRoute: 'stage_01_build_solution_planner_01b', nextStage: '03-m1', nextRoute: 'stage_03_rev_invoicer_mode_1_mode_2' },
    { stage: '02', uncleared: 'ACTIVE', cleared: 'FILES_PRODUCED', selfRoute: 'stage_02_build_doc_executor_02b', nextStage: '02c', nextRoute: 'stage_02c_pre_compile_qa_colab_status' },
    { stage: '02c', uncleared: 'PENDING', cleared: 'PASS', selfRoute: 'stage_02c_pre_compile_qa_colab_status', nextStage: '03-m2', nextRoute: 'stage_03_rev_invoicer_mode_1_mode_2' },
    { stage: '03-m2', uncleared: 'PENDING', cleared: 'DRAFT_STAGED', selfRoute: 'stage_03_rev_invoicer_mode_1_mode_2', nextStage: '04', nextRoute: 'stage_04_drive_catalog_architect' },
    { stage: '04', uncleared: 'DRAFT_V1_1', cleared: 'COMMITTED_V1_1', selfRoute: 'stage_04_drive_catalog_architect', nextStage: '05', nextRoute: 'stage_05_self_improvement_architect' }
  ];

  async function runOne(stage, gateVerdict) {
    const postCalls = [];
    const fetchImpl = async (url, opts) => {
      const method = (opts && opts.method) || 'GET';
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      if (method === 'POST') postCalls.push({ url, body });
      if (method === 'POST' && url === '/api/state') {
        return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, selectedStage: body.selectedStage, updated_at: '2026-12-28T12:50:01Z' }) };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [], events: [] }) };
    };

    const { sandbox, win, main } = createEnv('/pipeline.html', fetchImpl);
    const aside = createElement('aside');
    aside.setAttribute('aria-label', 'Stage Inspector Drawer');
    const approveBtn = createElement('button');
    approveBtn.setAttribute('data-component-id', 'button-primary');
    const approveSpan = createElement('span');
    approveBtn.appendChild(approveSpan);
    aside.appendChild(approveBtn);
    main.appendChild(aside);

    loadScript(sandbox, 'flightdeck-core.js');
    const gates = {};
    gates[stage] = gateVerdict;
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001', selectedStage: stage, gates });
    loadScript(sandbox, 'flightdeck-shell.js');
    sandbox.wireMainFlightDeck();

    await new Promise(r => setTimeout(r, 15));
    postCalls.length = 0;
    const startHref = win.location.href;
    approveBtn.click();
    await waitUntil(() => win.location.href !== startHref, 1500, 10);
    return { postCalls, finalHref: win.location.href, label: approveSpan.textContent };
  }

  const results = [];
  for (const c of cases) {
    results.push({
      stage: c.stage,
      selfRoute: c.selfRoute,
      nextStage: c.nextStage,
      nextRoute: c.nextRoute,
      uncleared: await runOne(c.stage, c.uncleared),
      cleared: await runOne(c.stage, c.cleared)
    });
  }
  process.stdout.write(JSON.stringify(results) + '\\n');
})();
"""
    results = _run_node(script)
    assert len(results) == 5
    for item in results:
        # Uncleared server gate -> opens the stage workspace with zero POST /api/state calls
        u = item["uncleared"]
        assert u["postCalls"] == [], f"Stage {item['stage']} uncleared should not POST /api/state"
        assert item["selfRoute"] in u["finalHref"]

        # Cleared server gate -> advances selectedStage without sending gates
        c = item["cleared"]
        assert len(c["postCalls"]) == 1
        assert c["postCalls"][0]["url"] == "/api/state"
        assert "gates" not in c["postCalls"][0]["body"]
        assert c["postCalls"][0]["body"]["selectedStage"] == item["nextStage"]
        assert item["nextRoute"] in c["finalHref"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage05_freeze_and_ship_awaits_server_handles_409_and_omits_selected_stage_when_frozen() -> None:
    script = _HARNESS + """
(async () => {
  async function runCase(mode) {
    const calls = [];
    let releaseState = null;
    const fetchImpl = async (url, opts) => {
      const method = (opts && opts.method) || 'GET';
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, method, body });
      if (method === 'POST' && url === '/api/state') {
        await new Promise(r => { releaseState = r; });
        if (mode === '409_precondition') {
          return {
            ok: false,
            status: 409,
            text: async () => JSON.stringify({
              error: 'STAGE_PRECONDITION_FAILED',
              message: 'Stage 04 must be committed before shipping Stage 05'
            })
          };
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: body.matter_id,
            selectedStage: '05',
            frozenRelease: true,
            gates: { '04': 'COMMITTED_V1_1', '05': 'SHIPPED_V1_1' },
            updated_at: '2026-12-31T06:00:00Z'
          })
        };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [], items: [] }) };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_05_self_improvement_architect/code.html', fetchImpl);
    const stepperFrozenCalls = [];
    const lifecycleFrozenCalls = [];
    sandbox.refreshStepperVisuals = (st) => { stepperFrozenCalls.push(Boolean(st && st.frozenRelease)); };
    win.__fdRefreshLifecycleBar = (st) => { lifecycleFrozenCalls.push(Boolean(st && st.frozenRelease)); };

    const section = createElement('section');
    section.setAttribute('aria-label', 'Freeze and Ship Gate');
    const freezeToggle = createElement('button', 'freeze-toggle');
    freezeToggle.setAttribute('aria-checked', 'false');
    freezeToggle.addEventListener('click', () => {
      const next = freezeToggle.getAttribute('aria-checked') !== 'true';
      freezeToggle.setAttribute('aria-checked', String(next));
    });
    const footer = createElement('footer');
    const shipBtn = createElement('button', 'stage05-ship-btn');
    shipBtn.textContent = 'Freeze v1.1 & Ship';
    footer.appendChild(shipBtn);
    section.appendChild(freezeToggle);
    section.appendChild(footer);
    main.appendChild(section);

    loadScript(sandbox, 'flightdeck-core.js');
    const initialFrozen = mode === '200_already_frozen';
    sandbox.saveLocalOnly({
      matter_id: 'MAT-20261231-005',
      selectedStage: '05',
      frozenRelease: initialFrozen,
      gates: initialFrozen ? { '04': 'COMMITTED_V1_1', '05': 'SHIPPED_V1_1' } : { '04': 'DRAFT_V1_1' }
    });
    loadScript(sandbox, 'flightdeck-actions.js');

    calls.length = 0;
    stepperFrozenCalls.length = 0;
    lifecycleFrozenCalls.length = 0;

    shipBtn.click();
    await waitUntil(() => typeof releaseState === 'function', 1500, 10);
    const inFlightBanner = doc.getElementById('stage05-ship-confirmation');
    const inFlight = {
      shipBtnDisabled: shipBtn.disabled,
      shipBtnAriaBusy: shipBtn.getAttribute('aria-busy'),
      freezeToggleDisabled: freezeToggle.disabled,
      freezeToggleChecked: freezeToggle.getAttribute('aria-checked'),
      bannerVisible: Boolean(inFlightBanner && !inFlightBanner.hidden),
      stepperFrozenCalls: stepperFrozenCalls.slice(),
      lifecycleFrozenCalls: lifecycleFrozenCalls.slice()
    };

    releaseState();
    await waitUntil(() => !shipBtn.disabled && !freezeToggle.disabled && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
    await new Promise(r => setTimeout(r, 20));

    const banner = doc.getElementById('stage05-ship-confirmation');
    const toast = doc.getElementById('flightdeck-toast');
    const postCalls = calls.filter(c => c.method === 'POST' && c.url === '/api/state');
    return {
      postCalls,
      inFlight,
      after: {
        shipBtnDisabled: shipBtn.disabled,
        freezeToggleDisabled: freezeToggle.disabled,
        freezeToggleChecked: freezeToggle.getAttribute('aria-checked'),
        bannerVisible: Boolean(banner && !banner.hidden),
        stepperFrozenCalls: stepperFrozenCalls.slice(),
        lifecycleFrozenCalls: lifecycleFrozenCalls.slice(),
        toastTone: toast ? toast.dataset.tone : '',
        toastText: toast ? toast.textContent : '',
        state: sandbox.loadState()
      }
    };
  }

  const res = {
    err409: await runCase('409_precondition'),
    okUnfrozen: await runCase('200_unfrozen'),
    okFrozen: await runCase('200_already_frozen')
  };
  process.stdout.write(JSON.stringify(res) + '\\n');
})();
"""
    out = _run_node(script)

    # 409 STAGE_PRECONDITION_FAILED on unfrozen matter
    err409 = out["err409"]
    assert len(err409["postCalls"]) == 1
    body409 = err409["postCalls"][0]["body"]
    assert body409["frozenRelease"] is True
    assert body409["selectedStage"] == "05"
    assert body409["gates"] == {"05": "SHIPPED_V1_1"}
    assert err409["inFlight"]["shipBtnDisabled"] is True
    assert err409["inFlight"]["shipBtnAriaBusy"] == "true"
    assert err409["inFlight"]["freezeToggleDisabled"] is True
    assert err409["inFlight"]["bannerVisible"] is False
    assert err409["inFlight"]["stepperFrozenCalls"] == []
    assert err409["inFlight"]["lifecycleFrozenCalls"] == []
    assert err409["after"]["shipBtnDisabled"] is False
    assert err409["after"]["freezeToggleDisabled"] is False
    assert err409["after"]["freezeToggleChecked"] == "false"
    assert err409["after"]["bannerVisible"] is False
    assert True not in err409["after"]["stepperFrozenCalls"]
    assert err409["after"]["lifecycleFrozenCalls"] == []
    assert err409["after"]["toastTone"] == "error"
    assert "Stage 04 must be committed" in err409["after"]["toastText"]
    assert err409["after"]["state"]["frozenRelease"] is False

    # 200 on unfrozen matter
    ok_unfrozen = out["okUnfrozen"]
    assert len(ok_unfrozen["postCalls"]) == 1
    assert ok_unfrozen["postCalls"][0]["body"]["selectedStage"] == "05"
    assert ok_unfrozen["postCalls"][0]["body"]["frozenRelease"] is True
    assert ok_unfrozen["postCalls"][0]["body"]["gates"] == {"05": "SHIPPED_V1_1"}
    assert ok_unfrozen["inFlight"]["shipBtnDisabled"] is True
    assert ok_unfrozen["inFlight"]["freezeToggleDisabled"] is True
    assert ok_unfrozen["inFlight"]["bannerVisible"] is False
    assert ok_unfrozen["after"]["shipBtnDisabled"] is False
    assert ok_unfrozen["after"]["freezeToggleDisabled"] is False
    assert ok_unfrozen["after"]["freezeToggleChecked"] == "true"
    assert ok_unfrozen["after"]["bannerVisible"] is True
    assert True in ok_unfrozen["after"]["stepperFrozenCalls"]
    assert True in ok_unfrozen["after"]["lifecycleFrozenCalls"]
    assert ok_unfrozen["after"]["toastTone"] == "ok"
    assert ok_unfrozen["after"]["state"]["frozenRelease"] is True
    assert ok_unfrozen["after"]["state"]["gates"]["05"] == "SHIPPED_V1_1"

    # 200 on already-frozen matter omits selectedStage
    ok_frozen = out["okFrozen"]
    assert len(ok_frozen["postCalls"]) == 1
    body_frozen = ok_frozen["postCalls"][0]["body"]
    assert "selectedStage" not in body_frozen
    assert body_frozen["frozenRelease"] is True
    assert body_frozen["gates"] == {"05": "SHIPPED_V1_1"}
    assert ok_frozen["inFlight"]["shipBtnDisabled"] is True
    assert ok_frozen["inFlight"]["freezeToggleDisabled"] is True
    assert ok_frozen["after"]["shipBtnDisabled"] is False
    assert ok_frozen["after"]["freezeToggleDisabled"] is False
    assert ok_frozen["after"]["freezeToggleChecked"] == "true"
    assert ok_frozen["after"]["bannerVisible"] is True
    assert ok_frozen["after"]["toastTone"] == "ok"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage00_stage02_and_stage02c_transition_buttons_await_server_gates_and_lock_busy_state() -> None:
    script = _HARNESS + """
(async () => {
  async function runStage00(mode) {
    const postCalls = [];
    let releaseState = null;
    const fetchImpl = async (url, opts) => {
      const method = (opts && opts.method) || 'GET';
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      if (method === 'POST' && url === '/api/state') {
        postCalls.push(body);
        await new Promise(r => { releaseState = r; });
        if (mode === '409') {
          return {
            ok: false,
            status: 409,
            text: async () => JSON.stringify({ error: 'MATTER_FROZEN', message: 'Matter is frozen and cannot lock Stage 00' })
          };
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: body.matter_id,
            selectedStage: '01',
            gates: { '00': 'LOCKED' },
            intake_summary: body.intake_summary,
            server_applied_marker: 'stage00_ok',
            updated_at: '2026-12-31T06:01:00Z'
          })
        };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_00_intake_router_canonical_json/code.html', fetchImpl);
    let markCleanCount = 0;
    win.__fdStage00ScopeTracker = { markClean() { markCleanCount += 1; } };
    const scopeTa = createElement('textarea', 'fd-stage00-scope');
    scopeTa.value = '  Canonical scope summary  ';
    const btn = createElement('button', 'stage00-lock-btn');
    btn.textContent = 'Lock Constants & Route to 01';
    main.appendChild(scopeTa);
    main.appendChild(btn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261231-001', selectedStage: '00', gates: { '00': 'OPEN' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    postCalls.length = 0;
    const startHref = win.location.href;
    btn.click();
    await waitUntil(() => typeof releaseState === 'function', 1500, 10);
    const inFlight = {
      disabled: btn.disabled,
      ariaBusy: btn.getAttribute('aria-busy'),
      stayedOnPage: win.location.href === startHref,
      markCleanCount
    };

    releaseState();
    if (mode === '200') {
      await waitUntil(() => win.location.href !== startHref && !btn.disabled, 1500, 10);
    } else {
      await waitUntil(() => !btn.disabled && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 20));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      postCalls,
      inFlight,
      disabledAfter: btn.disabled,
      stayedOnPage: win.location.href === startHref,
      finalHref: win.location.href,
      markCleanCount,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  async function runStage02(mode) {
    const postCalls = [];
    let releaseState = null;
    const fetchImpl = async (url, opts) => {
      const method = (opts && opts.method) || 'GET';
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      if (method === 'POST' && url === '/api/state') {
        postCalls.push(body);
        await new Promise(r => { releaseState = r; });
        if (mode === '409') {
          return {
            ok: false,
            status: 409,
            text: async () => JSON.stringify({ error: 'STAGE_PRECONDITION_FAILED', message: 'Stage 02 output missing before 02c QA' })
          };
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: body.matter_id,
            selectedStage: '02c',
            gates: { '03-m1': 'APPROVED', '02': 'FILES_PRODUCED' },
            server_applied_marker: 'stage02_ok',
            updated_at: '2026-12-31T06:02:00Z'
          })
        };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
    const btn = createElement('button', 'stage02-send-02c-btn');
    btn.textContent = 'Send to 02c Pre-Compile QA';
    main.appendChild(btn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261231-002', selectedStage: '02', gates: { '03-m1': 'APPROVED', '02': 'FILES_PRODUCED' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    postCalls.length = 0;
    const startHref = win.location.href;
    btn.click();
    await waitUntil(() => typeof releaseState === 'function', 1500, 10);
    const inFlight = {
      disabled: btn.disabled,
      ariaBusy: btn.getAttribute('aria-busy'),
      stayedOnPage: win.location.href === startHref
    };

    releaseState();
    if (mode === '200') {
      await waitUntil(() => win.location.href !== startHref && !btn.disabled, 1500, 10);
    } else {
      await waitUntil(() => !btn.disabled && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 20));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      postCalls,
      inFlight,
      disabledAfter: btn.disabled,
      stayedOnPage: win.location.href === startHref,
      finalHref: win.location.href,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  async function runStage02cHold(mode) {
    const postCalls = [];
    let releaseState = null;
    const fetchImpl = async (url, opts) => {
      const method = (opts && opts.method) || 'GET';
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      if (method === 'POST' && url === '/api/state') {
        postCalls.push(body);
        await new Promise(r => { releaseState = r; });
        if (mode === '409') {
          return {
            ok: false,
            status: 409,
            text: async () => JSON.stringify({ error: 'MATTER_FROZEN', message: 'Frozen matter cannot hold Stage 02c' })
          };
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: body.matter_id,
            selectedStage: '02',
            gates: { '02': 'FILES_PRODUCED', '02c': 'HOLD' },
            server_applied_marker: 'stage02c_hold_ok',
            updated_at: '2026-12-31T06:03:00Z'
          })
        };
      }
      return { ok: true, status: 200, text: async () => JSON.stringify({ files: [] }) };
    };

    const { sandbox, win, doc, main } = createEnv('/stage_02c_pre_compile_qa_colab_status/code.html', fetchImpl);
    const btn = createElement('button', 'stage02c-hold-btn');
    btn.textContent = 'Hold Build / Return to 02';
    main.appendChild(btn);

    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ matter_id: 'MAT-20261231-003', selectedStage: '02c', gates: { '02': 'FILES_PRODUCED', '02c': 'PASS' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    postCalls.length = 0;
    const startHref = win.location.href;
    btn.click();
    await waitUntil(() => typeof releaseState === 'function', 1500, 10);
    const inFlight = {
      disabled: btn.disabled,
      ariaBusy: btn.getAttribute('aria-busy'),
      stayedOnPage: win.location.href === startHref
    };

    releaseState();
    if (mode === '200') {
      await waitUntil(() => win.location.href !== startHref && !btn.disabled, 1500, 10);
    } else {
      await waitUntil(() => !btn.disabled && Boolean(doc.getElementById('flightdeck-toast')), 1500, 10);
      await new Promise(r => setTimeout(r, 20));
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      postCalls,
      inFlight,
      disabledAfter: btn.disabled,
      stayedOnPage: win.location.href === startHref,
      finalHref: win.location.href,
      state: sandbox.loadState(),
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  const res = {
    s00Err: await runStage00('409'),
    s00Ok: await runStage00('200'),
    s02Err: await runStage02('409'),
    s02Ok: await runStage02('200'),
    s02cErr: await runStage02cHold('409'),
    s02cOk: await runStage02cHold('200')
  };
  process.stdout.write(JSON.stringify(res) + '\\n');
})();
"""
    out = _run_node(script)

    # Stage 00: Lock Constants & Route to 01
    s00_err = out["s00Err"]
    assert len(s00_err["postCalls"]) == 1
    assert s00_err["postCalls"][0]["selectedStage"] == "01"
    assert s00_err["postCalls"][0]["gates"] == {"00": "LOCKED"}
    assert s00_err["postCalls"][0]["intake_summary"] == "Canonical scope summary"
    assert s00_err["inFlight"] == {"disabled": True, "ariaBusy": "true", "stayedOnPage": True, "markCleanCount": 0}
    assert s00_err["disabledAfter"] is False
    assert s00_err["stayedOnPage"] is True
    assert s00_err["markCleanCount"] == 0
    assert s00_err["state"]["selectedStage"] == "00"
    assert s00_err["state"]["gates"]["00"] == "OPEN"
    assert s00_err["toastTone"] == "error"
    assert "cannot lock Stage 00" in s00_err["toastText"]

    s00_ok = out["s00Ok"]
    assert s00_ok["inFlight"] == {"disabled": True, "ariaBusy": "true", "stayedOnPage": True, "markCleanCount": 0}
    assert s00_ok["disabledAfter"] is False
    assert s00_ok["markCleanCount"] == 1
    assert s00_ok["state"]["selectedStage"] == "01"
    assert s00_ok["state"]["gates"]["00"] == "LOCKED"
    assert s00_ok["state"]["server_applied_marker"] == "stage00_ok"
    assert "stage_01_build_solution_planner_01b" in s00_ok["finalHref"]

    # Stage 02: Send to 02c Pre-Compile QA
    s02_err = out["s02Err"]
    assert len(s02_err["postCalls"]) == 1
    assert s02_err["postCalls"][0]["selectedStage"] == "02c"
    assert "gates" not in s02_err["postCalls"][0]
    assert s02_err["inFlight"] == {"disabled": True, "ariaBusy": "true", "stayedOnPage": True}
    assert s02_err["disabledAfter"] is False
    assert s02_err["stayedOnPage"] is True
    assert s02_err["state"]["selectedStage"] == "02"
    assert s02_err["toastTone"] == "error"
    assert "Stage 02 output missing" in s02_err["toastText"]

    s02_ok = out["s02Ok"]
    assert s02_ok["inFlight"] == {"disabled": True, "ariaBusy": "true", "stayedOnPage": True}
    assert s02_ok["disabledAfter"] is False
    assert s02_ok["state"]["selectedStage"] == "02c"
    assert s02_ok["state"]["server_applied_marker"] == "stage02_ok"
    assert "stage_02c_pre_compile_qa_colab_status" in s02_ok["finalHref"]

    # Stage 02c: Hold Build / Return to 02
    s02c_err = out["s02cErr"]
    assert len(s02c_err["postCalls"]) == 1
    assert s02c_err["postCalls"][0]["selectedStage"] == "02"
    assert s02c_err["postCalls"][0]["gates"] == {"02c": "HOLD"}
    assert s02c_err["inFlight"] == {"disabled": True, "ariaBusy": "true", "stayedOnPage": True}
    assert s02c_err["disabledAfter"] is False
    assert s02c_err["stayedOnPage"] is True
    assert s02c_err["state"]["selectedStage"] == "02c"
    assert s02c_err["state"]["gates"]["02c"] == "PASS"
    assert s02c_err["toastTone"] == "error"
    assert "cannot hold Stage 02c" in s02c_err["toastText"]

    s02c_ok = out["s02cOk"]
    assert s02c_ok["inFlight"] == {"disabled": True, "ariaBusy": "true", "stayedOnPage": True}
    assert s02c_ok["disabledAfter"] is False
    assert s02c_ok["state"]["selectedStage"] == "02"
    assert s02c_ok["state"]["gates"]["02c"] == "HOLD"
    assert s02c_ok["state"]["server_applied_marker"] == "stage02c_hold_ok"
    assert "stage_02_build_doc_executor_02b" in s02c_ok["finalHref"]
