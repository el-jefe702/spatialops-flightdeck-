"""Regression tests for Stage 02 parity hold toggle, 02c handoff guard, and 02c HOLD sync."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
STAGE02_HTML = DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html"
NODE_BIN = shutil.which("node")

for p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import db  # noqa: E402
import doc_helpers  # noqa: E402
import routes_stage01  # noqa: E402
import stage_guards  # noqa: E402


def _run_node(script: str) -> dict[str, Any]:
    assert NODE_BIN is not None, "node runtime is required for frontend JS unit tests"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


class _FakeHandler:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code = 0
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def test_stage02_html_has_parity_guard_toggle_and_guarded_send_button() -> None:
    html = STAGE02_HTML.read_text(encoding="utf-8")

    assert 'id="stage02-parity-guard-card"' in html
    assert 'id="stage02-parity-guard-icon"' in html
    assert 'id="stage02-parity-guard-badge"' in html
    assert 'id="stage02-parity-guard-copy"' in html
    assert 'id="stage02-parity-hold-toggle"' in html
    assert 'id="stage02-parity-hold-label"' in html
    assert 'id="stage02-send-02c-btn"' in html
    assert 'id="stage02-send-02c-lock-icon"' in html
    assert 'id="stage02-send-02c-hint"' in html
    assert 'aria-describedby="stage02-send-02c-hint"' in html
    assert 'data-tma-primary-action="Send to 02c Pre-Compile QA"' in html
    assert "Blocked while parity hold is active" in html
    # Footer handoff must no longer be an unguarded anchor link
    assert '<a href="/stage_02c_pre_compile_qa_colab_status/code.html" data-component-id="button-primary"' not in html


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_parity_hold_toggle_blocks_handoff_and_recovers_cleanly() -> None:
    script = f"""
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

function createElement(tag, id) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    href: '',
    title: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{ child.parentElement = this; this.children.push(child); return child; }},
    addEventListener(evt, fn) {{ (this.listeners[evt] = this.listeners[evt] || []).push(fn); }},
    click(evtObj) {{
      const ev = Object.assign({{ currentTarget: this, target: this, defaultPrevented: false, preventDefault() {{ this.defaultPrevented = true; }} }}, evtObj || {{}});
      (this.listeners['click'] || []).forEach(fn => fn.call(this, ev));
      return ev;
    }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

async function run() {{
  const storage = {{}};
  const statePosts = [];
  const fetchImpl = async (url, opts) => {{
    if (url === '/api/state' && opts && opts.method === 'POST') {{
      statePosts.push(JSON.parse(opts.body));
    }}
    return {{ ok: true, status: 200, text: async () => JSON.stringify({{ ok: true }}) }};
  }};

  const body = createElement('body');
  const card = createElement('div', 'stage02-parity-guard-card');
  const icon = createElement('span', 'stage02-parity-guard-icon');
  icon.hidden = true;
  const badge = createElement('span', 'stage02-parity-guard-badge');
  badge.textContent = '100.0% MATCH';
  const copy = createElement('p', 'stage02-parity-guard-copy');
  copy.textContent = 'Every line item matches.';
  const toggleBtn = createElement('button', 'stage02-parity-hold-toggle');
  const toggleLabel = createElement('span', 'stage02-parity-hold-label');
  toggleLabel.textContent = 'Flag Parity Drift / Hold';
  toggleBtn.appendChild(toggleLabel);
  const sendBtn = createElement('button', 'stage02-send-02c-btn');
  sendBtn.textContent = 'Send to 02c Pre-Compile QA';
  const lockIcon = createElement('span', 'stage02-send-02c-lock-icon');
  lockIcon.hidden = true;
  const hint = createElement('span', 'stage02-send-02c-hint');
  hint.hidden = true;

  const byId = {{
    'stage02-parity-guard-card': card,
    'stage02-parity-guard-icon': icon,
    'stage02-parity-guard-badge': badge,
    'stage02-parity-guard-copy': copy,
    'stage02-parity-hold-toggle': toggleBtn,
    'stage02-parity-hold-label': toggleLabel,
    'stage02-send-02c-btn': sendBtn,
    'stage02-send-02c-lock-icon': lockIcon,
    'stage02-send-02c-hint': hint
  }};

  const win = {{
    location: {{
      pathname: '/stage_02_build_doc_executor_02b/code.html',
      search: '',
      hash: '',
      href: 'http://localhost/stage_02_build_doc_executor_02b/code.html'
    }},
    localStorage: {{
      getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: k => {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }};

  const doc = {{
    readyState: 'complete',
    body,
    createElement: t => createElement(t),
    getElementById: id => byId[id] || body.children.find(c => c.id === id) || null,
    querySelector: () => null,
    querySelectorAll: sel => (sel === 'button, a' || sel === 'button') ? [toggleBtn, sendBtn] : [],
    addEventListener() {{}}
  }};

  const sandbox = {{
    window: win,
    document: doc,
    URLSearchParams,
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
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    mountStage02DeliverableWorkbench() {{}}
  }};

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox);
  sandbox.saveLocalOnly({{ matter_id: 'MAT-20261216-001', selectedStage: '02', gates: {{ '03-m1': 'APPROVED', '02': 'FILES_PRODUCED' }} }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), sandbox);

  const initial = {{
    badge: badge.textContent,
    toggleLabel: toggleLabel.textContent,
    sendDisabled: sendBtn.disabled,
    hintHidden: hint.hidden
  }};

  // 1. Flag Parity Drift / Hold
  toggleBtn.click();
  const heldDisabledInFlight = toggleBtn.disabled;
  await new Promise(r => setTimeout(r, 20));
  const heldState = sandbox.loadState();
  const afterHold = {{
    gate02: heldState.gates['02'],
    badge: badge.textContent,
    toggleLabel: toggleLabel.textContent,
    ariaPressed: toggleBtn.getAttribute('aria-pressed'),
    sendDisabled: sendBtn.disabled,
    sendAriaDisabled: sendBtn.getAttribute('aria-disabled'),
    lockIconHidden: lockIcon.hidden,
    hintHidden: hint.hidden,
    toggleDisabledInFlight: heldDisabledInFlight,
    toggleDisabledAfter: toggleBtn.disabled
  }};

  // 2. Programmatic click on Send to 02c while held must block navigation and show hold toast
  const blockedClick = sendBtn.click();
  await new Promise(r => setTimeout(r, 260));
  const toastEl = body.children.find(c => c.id === 'flightdeck-toast');
  const afterBlockedSend = {{
    defaultPrevented: blockedClick.defaultPrevented,
    selectedStage: sandbox.loadState().selectedStage,
    href: win.location.href,
    toastText: toastEl ? toastEl.textContent : ''
  }};

  // 3. Clear Parity Hold
  toggleBtn.click();
  const clearDisabledInFlight = toggleBtn.disabled;
  await new Promise(r => setTimeout(r, 20));
  const clearedState = sandbox.loadState();
  const afterClear = {{
    gate02: clearedState.gates['02'],
    badge: badge.textContent,
    toggleLabel: toggleLabel.textContent,
    ariaPressed: toggleBtn.getAttribute('aria-pressed'),
    sendDisabled: sendBtn.disabled,
    sendAriaDisabled: sendBtn.getAttribute('aria-disabled'),
    lockIconHidden: lockIcon.hidden,
    hintHidden: hint.hidden,
    toggleDisabledInFlight: clearDisabledInFlight,
    toggleDisabledAfter: toggleBtn.disabled
  }};

  // 4. Send to 02c after clearing persists selectedStage = '02c' and navigates
  sendBtn.click();
  await new Promise(r => setTimeout(r, 260));
  const afterAllowedSend = {{
    selectedStage: sandbox.loadState().selectedStage,
    href: win.location.href,
    postedGates: statePosts.map(p => p.gates || null),
    postedStages: statePosts.map(p => p.selectedStage || null)
  }};

  process.stdout.write(JSON.stringify({{ initial, afterHold, afterBlockedSend, afterClear, afterAllowedSend }}) + '\\n');
}}

run().catch(err => {{ console.error(err); process.exit(1); }});
"""
    out = _run_node(script)

    assert out["initial"] == {
        "badge": "100.0% MATCH",
        "toggleLabel": "Flag Parity Drift / Hold",
        "sendDisabled": False,
        "hintHidden": True,
    }
    assert out["afterHold"] == {
        "gate02": "PARITY_HOLD",
        "badge": "PARITY HOLD",
        "toggleLabel": "Clear Parity Hold",
        "ariaPressed": "true",
        "sendDisabled": True,
        "sendAriaDisabled": "true",
        "lockIconHidden": False,
        "hintHidden": False,
        "toggleDisabledInFlight": True,
        "toggleDisabledAfter": False,
    }
    assert out["afterBlockedSend"]["defaultPrevented"] is True
    assert out["afterBlockedSend"]["selectedStage"] == "02"
    assert "stage_02_build_doc_executor_02b" in out["afterBlockedSend"]["href"]
    assert "parity hold" in out["afterBlockedSend"]["toastText"].lower()

    assert out["afterClear"] == {
        "gate02": "FILES_PRODUCED",
        "badge": "100.0% MATCH",
        "toggleLabel": "Flag Parity Drift / Hold",
        "ariaPressed": "false",
        "sendDisabled": False,
        "sendAriaDisabled": "false",
        "lockIconHidden": True,
        "hintHidden": True,
        "toggleDisabledInFlight": True,
        "toggleDisabledAfter": False,
    }
    assert out["afterAllowedSend"]["selectedStage"] == "02c"
    assert "stage_02c_pre_compile_qa_colab_status" in out["afterAllowedSend"]["href"]
    assert {"02": "PARITY_HOLD"} in out["afterAllowedSend"]["postedGates"]
    assert {"02": "FILES_PRODUCED"} in out["afterAllowedSend"]["postedGates"]
    assert "02c" in out["afterAllowedSend"]["postedStages"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_reload_renders_persisted_parity_hold_state() -> None:
    script = f"""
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

function createElement(tag, id) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    title: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{ this.children.push(child); return child; }},
    addEventListener(evt, fn) {{ (this.listeners[evt] = this.listeners[evt] || []).push(fn); }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

const storage = {{}};
const body = createElement('body');
const card = createElement('div', 'stage02-parity-guard-card');
const icon = createElement('span', 'stage02-parity-guard-icon');
icon.hidden = true;
const badge = createElement('span', 'stage02-parity-guard-badge');
badge.textContent = '100.0% MATCH';
const copy = createElement('p', 'stage02-parity-guard-copy');
copy.textContent = 'Default copy';
const toggleBtn = createElement('button', 'stage02-parity-hold-toggle');
const toggleLabel = createElement('span', 'stage02-parity-hold-label');
toggleLabel.textContent = 'Flag Parity Drift / Hold';
const sendBtn = createElement('button', 'stage02-send-02c-btn');
const lockIcon = createElement('span', 'stage02-send-02c-lock-icon');
lockIcon.hidden = true;
const hint = createElement('span', 'stage02-send-02c-hint');
hint.hidden = true;

const byId = {{
  'stage02-parity-guard-card': card,
  'stage02-parity-guard-icon': icon,
  'stage02-parity-guard-badge': badge,
  'stage02-parity-guard-copy': copy,
  'stage02-parity-hold-toggle': toggleBtn,
  'stage02-parity-hold-label': toggleLabel,
  'stage02-send-02c-btn': sendBtn,
  'stage02-send-02c-lock-icon': lockIcon,
  'stage02-send-02c-hint': hint
}};

const sandbox = {{
  window: {{
    location: {{
      pathname: '/stage_02_build_doc_executor_02b/code.html',
      search: '',
      hash: '',
      href: 'http://localhost/stage_02_build_doc_executor_02b/code.html'
    }},
    localStorage: {{
      getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: k => {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }},
  document: {{
    readyState: 'complete',
    body,
    createElement: t => createElement(t),
    getElementById: id => byId[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {{}}
  }},
  URLSearchParams,
  console: {{ warn() {{}}, log() {{}}, error() {{}} }},
  fetch: async () => ({{ ok: true, status: 200, text: async () => '{{}}' }}),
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
  mountPipelineStepper() {{}},
  wireHeaderShell() {{}},
  wireMainFlightDeck() {{}},
  mountStage02DeliverableWorkbench() {{}}
}};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox);
// Simulate persisted state before page reload
sandbox.saveLocalOnly({{ selectedStage: '02', gates: {{ '03-m1': 'APPROVED', '02': 'PARITY_HOLD' }} }});
vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), sandbox);

process.stdout.write(JSON.stringify({{
  badge: badge.textContent,
  toggleLabel: toggleLabel.textContent,
  ariaPressed: toggleBtn.getAttribute('aria-pressed'),
  sendDisabled: sendBtn.disabled,
  sendAriaDisabled: sendBtn.getAttribute('aria-disabled'),
  lockIconHidden: lockIcon.hidden,
  hintHidden: hint.hidden,
  cardStatus: card.dataset.parityStatus
}}) + '\\n');
"""
    out = _run_node(script)
    assert out == {
        "badge": "PARITY HOLD",
        "toggleLabel": "Clear Parity Hold",
        "ariaPressed": "true",
        "sendDisabled": True,
        "sendAriaDisabled": "true",
        "lockIconHidden": False,
        "hintHidden": False,
        "cardStatus": "PARITY_HOLD",
    }


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02c_return_to_02_persists_hold_and_locks_stage03_mode2() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function createElement(tag, id) {{
  return {{
    tagName: String(tag).toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{ this.children.push(child); return child; }},
    addEventListener(evt, fn) {{ (this.listeners[evt] = this.listeners[evt] || []).push(fn); }},
    click() {{ (this.listeners['click'] || []).forEach(fn => fn.call(this, {{ currentTarget: this, target: this, preventDefault() {{}} }})); }},
    querySelectorAll() {{ return []; }}
  }};
}}

async function run() {{
  const storage = {{}};
  const statePosts = [];
  const body = createElement('body');
  const returnBtn = createElement('button');
  returnBtn.textContent = 'Hold Build / Return to 02';
  body.appendChild(returnBtn);

  const win = {{
    location: {{
      pathname: '/stage_02c_pre_compile_qa_colab_status/code.html',
      search: '',
      hash: '',
      href: 'http://localhost/stage_02c_pre_compile_qa_colab_status/code.html'
    }},
    localStorage: {{
      getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: k => {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }};

  const sandbox = {{
    window: win,
    document: {{
      readyState: 'complete',
      body,
      createElement: t => createElement(t),
      getElementById: id => body.children.find(c => c.id === id) || null,
      querySelector: () => null,
      querySelectorAll: sel => (sel === 'button, a' || sel === 'button') ? [returnBtn] : [],
      addEventListener() {{}}
    }},
    URLSearchParams,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: async (url, opts) => {{
      if (url === '/api/state' && opts && opts.method === 'POST') {{
        statePosts.push(JSON.parse(opts.body));
      }}
      return {{ ok: true, status: 200, text: async () => '{{}}' }};
    }},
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
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    wireStage02cCompiler() {{}}
  }};

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox);
  sandbox.saveLocalOnly({{
    matter_id: 'MAT-20261216-001',
    selectedStage: '02c',
    gates: {{ '03-m1': 'APPROVED', '02': 'FILES_PRODUCED', '02c': 'APPROVED' }}
  }});
  const beforePrereq = sandbox.evaluateStage03Mode2Prerequisites(sandbox.loadState());
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), sandbox);

  returnBtn.click();
  await new Promise(r => setTimeout(r, 260));

  const nextState = sandbox.loadState();
  const afterPrereq = sandbox.evaluateStage03Mode2Prerequisites(nextState);
  const item02c = afterPrereq.items.find(i => i.key === '02c');

  process.stdout.write(JSON.stringify({{
    beforeAllPassed: beforePrereq.allPassed,
    selectedStage: nextState.selectedStage,
    gate02c: nextState.gates['02c'],
    href: win.location.href,
    afterAllPassed: afterPrereq.allPassed,
    mode2TabLocked: afterPrereq.mode2TabLocked,
    item02cPassed: item02c.passed,
    item02cVerdict: item02c.verdict,
    posted: statePosts
  }}) + '\\n');
}}

run().catch(err => {{ console.error(err); process.exit(1); }});
"""
    out = _run_node(script)

    assert out["beforeAllPassed"] is True
    assert out["selectedStage"] == "02"
    assert out["gate02c"] == "HOLD"
    assert "stage_02_build_doc_executor_02b" in out["href"]
    assert out["afterAllPassed"] is False
    assert out["mode2TabLocked"] is True
    assert out["item02cPassed"] is False
    assert out["item02cVerdict"] == "HOLD"
    assert any(
        p.get("selectedStage") == "02" and (p.get("gates") or {}).get("02c") == "HOLD"
        for p in out["posted"]
    )


def test_backend_state_roundtrip_preserves_predecessor_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()

    mid = "MAT-20261227-001"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Parity Hold Test")
    db.update_state(
        "internal",
        {"matter_id": mid, "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "APPROVED"}},
        allow_quote_approval=True,
    )

    # 1. Flag parity hold via POST /api/state
    h_hold = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h_hold, "/api/state", {"matter_id": mid, "gates": {"02": "PARITY_HOLD"}}
    )
    assert h_hold.status_code == 200
    assert h_hold.payload["gates"]["02"] == "PARITY_HOLD"

    # PREDECESSOR_CHECKS['02'] must still block Stage 02c compile while on PARITY_HOLD
    ok_compile, code_compile, err_compile = stage_guards.check_route_preconditions(
        "POST /api/stage02c/compile", db.get_state("internal", mid), matter_id=mid
    )
    assert not ok_compile
    assert code_compile == 409
    assert err_compile["blocking_gate"]["stage"] == "02"
    assert err_compile["blocking_gate"]["verdict"] == "PARITY_HOLD"

    # 2. Client POST /api/state rejects clearing PARITY_HOLD -> FILES_PRODUCED when no Stage 02 output exists
    h_clear_no_output = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h_clear_no_output, "/api/state", {"matter_id": mid, "gates": {"02": "FILES_PRODUCED"}}
    )
    assert h_clear_no_output.status_code == 409
    assert h_clear_no_output.payload["error"] == "STAGE_PRECONDITION_FAILED"
    assert db.get_state("internal", mid)["gates"]["02"] == "PARITY_HOLD"

    # 3. Once prior Stage 02 output exists and 03-m1 is approved, POST /api/state clears PARITY_HOLD -> FILES_PRODUCED
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.typ", "#let ok = true\n", tenant_id="internal")
    h_clear_ok = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h_clear_ok, "/api/state", {"matter_id": mid, "gates": {"02": "FILES_PRODUCED"}}
    )
    assert h_clear_ok.status_code == 200
    assert h_clear_ok.payload["gates"]["02"] == "FILES_PRODUCED"
    assert db.get_state("internal", mid)["gates"]["02"] == "FILES_PRODUCED"

    ok_after_clear, _, _ = stage_guards.check_route_preconditions(
        "POST /api/stage02c/compile", db.get_state("internal", mid), matter_id=mid
    )
    assert ok_after_clear

    # 4. Return from Stage 02c sets gates['02c'] = 'HOLD' and selectedStage = '02'
    h_ret = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h_ret, "/api/state", {"matter_id": mid, "selectedStage": "02", "gates": {"02c": "HOLD"}}
    )
    assert h_ret.status_code == 200
    assert h_ret.payload["selectedStage"] == "02"
    assert h_ret.payload["gates"]["02c"] == "HOLD"

    # 5. Client POST /api/state still cannot forge advancing verdicts on protected downstream gates
    h_forge = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h_forge, "/api/state", {"matter_id": mid, "gates": {"02c": "PASS"}}
    )
    assert h_forge.status_code == 409
    assert h_forge.payload["error"] == "STAGE_PRECONDITION_FAILED"
    assert db.get_state("internal", mid)["gates"]["02c"] == "HOLD"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_parity_hold_toggle_awaits_confirmation_and_reverts_on_409_and_500() -> None:
    script = f"""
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

function createElement(tag, id) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    href: '',
    title: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{ child.parentElement = this; this.children.push(child); return child; }},
    addEventListener(evt, fn) {{ (this.listeners[evt] = this.listeners[evt] || []).push(fn); }},
    click(evtObj) {{
      const ev = Object.assign({{ currentTarget: this, target: this, defaultPrevented: false, preventDefault() {{ this.defaultPrevented = true; }} }}, evtObj || {{}});
      (this.listeners['click'] || []).forEach(fn => fn.call(this, ev));
      return ev;
    }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

async function run() {{
  const storage = {{}};
  let pendingResolve = null;
  const fetchImpl = (url, opts) => {{
    if (url === '/api/state' && opts && opts.method === 'POST') {{
      return new Promise(resolve => {{ pendingResolve = resolve; }});
    }}
    return Promise.resolve({{ ok: true, status: 200, text: async () => JSON.stringify({{ ok: true }}) }});
  }};

  const body = createElement('body');
  const card = createElement('div', 'stage02-parity-guard-card');
  const icon = createElement('span', 'stage02-parity-guard-icon');
  const badge = createElement('span', 'stage02-parity-guard-badge');
  const copy = createElement('p', 'stage02-parity-guard-copy');
  copy.textContent = 'Every line item matches.';
  const toggleBtn = createElement('button', 'stage02-parity-hold-toggle');
  const toggleLabel = createElement('span', 'stage02-parity-hold-label');
  toggleBtn.appendChild(toggleLabel);
  const sendBtn = createElement('button', 'stage02-send-02c-btn');
  const lockIcon = createElement('span', 'stage02-send-02c-lock-icon');
  const hint = createElement('span', 'stage02-send-02c-hint');

  const byId = {{
    'stage02-parity-guard-card': card,
    'stage02-parity-guard-icon': icon,
    'stage02-parity-guard-badge': badge,
    'stage02-parity-guard-copy': copy,
    'stage02-parity-hold-toggle': toggleBtn,
    'stage02-parity-hold-label': toggleLabel,
    'stage02-send-02c-btn': sendBtn,
    'stage02-send-02c-lock-icon': lockIcon,
    'stage02-send-02c-hint': hint
  }};

  const win = {{
    location: {{
      pathname: '/stage_02_build_doc_executor_02b/code.html',
      search: '',
      hash: '',
      href: 'http://localhost/stage_02_build_doc_executor_02b/code.html'
    }},
    localStorage: {{
      getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: k => {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }};

  const doc = {{
    readyState: 'complete',
    body,
    createElement: t => createElement(t),
    getElementById: id => byId[id] || body.children.find(c => c.id === id) || null,
    querySelector: () => null,
    querySelectorAll: sel => (sel === 'button, a' || sel === 'button') ? [toggleBtn, sendBtn] : [],
    addEventListener() {{}}
  }};

  const toasts = [];
  const sandbox = {{
    window: win,
    document: doc,
    URLSearchParams,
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
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    mountStage02DeliverableWorkbench() {{}}
  }};

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox);
  const origShowToast = sandbox.showToast;
  sandbox.showToast = function (msg, tone, opts) {{
    toasts.push({{ msg: String(msg || ''), tone: String(tone || '') }});
    return origShowToast(msg, tone, opts);
  }};
  sandbox.saveLocalOnly({{ matter_id: 'MAT-20261216-009', selectedStage: '02', gates: {{ '03-m1': 'APPROVED', '02': 'PARITY_HOLD' }} }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), sandbox);

  // 1. Click to clear parity hold -> in-flight: button disabled, NO green toast yet
  toggleBtn.click();
  await new Promise(r => setTimeout(r, 10));
  const inFlight = {{
    disabled: toggleBtn.disabled,
    toastCount: toasts.length
  }};

  // Resolve with HTTP 409
  const res409 = pendingResolve;
  pendingResolve = null;
  res409({{
    ok: false,
    status: 409,
    text: async () => JSON.stringify({{ error: 'STAGE_PRECONDITION_FAILED', message: 'Prior Stage 02 output required' }})
  }});
  await new Promise(r => setTimeout(r, 30));
  const after409 = {{
    disabled: toggleBtn.disabled,
    gate02: sandbox.loadState().gates['02'],
    badge: badge.textContent,
    toggleLabel: toggleLabel.textContent,
    sendDisabled: sendBtn.disabled,
    lastToast: toasts[toasts.length - 1]
  }};

  // 2. Click again and resolve with HTTP 500
  toggleBtn.click();
  await new Promise(r => setTimeout(r, 10));
  const res500 = pendingResolve;
  pendingResolve = null;
  res500({{
    ok: false,
    status: 500,
    text: async () => JSON.stringify({{ error: 'db_write_failed', message: 'Database unavailable' }})
  }});
  await new Promise(r => setTimeout(r, 30));
  const after500 = {{
    disabled: toggleBtn.disabled,
    gate02: sandbox.loadState().gates['02'],
    badge: badge.textContent,
    sendDisabled: sendBtn.disabled,
    lastToast: toasts[toasts.length - 1]
  }};

  // 3. Click again and resolve with HTTP 200 -> green toast only after onSuccess
  toggleBtn.click();
  await new Promise(r => setTimeout(r, 10));
  const before200Count = toasts.length;
  while (pendingResolve) {{
    const res200 = pendingResolve;
    pendingResolve = null;
    res200({{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{ matter_id: 'MAT-20261216-009', gates: {{ '03-m1': 'APPROVED', '02': 'FILES_PRODUCED' }} }})
    }});
    await new Promise(r => setTimeout(r, 20));
  }}
  const after200 = {{
    disabled: toggleBtn.disabled,
    gate02: sandbox.loadState().gates['02'],
    badge: badge.textContent,
    sendDisabled: sendBtn.disabled,
    toastsAdded: toasts.length - before200Count,
    lastToast: toasts[toasts.length - 1]
  }};

  process.stdout.write(JSON.stringify({{ inFlight, after409, after500, after200 }}) + '\\n');
}}

run().catch(err => {{ console.error(err); process.exit(1); }});
"""
    out = _run_node(script)

    assert out["inFlight"] == {"disabled": True, "toastCount": 0}
    assert out["after409"]["disabled"] is False
    assert out["after409"]["gate02"] == "PARITY_HOLD"
    assert out["after409"]["badge"] == "PARITY HOLD"
    assert out["after409"]["toggleLabel"] == "Clear Parity Hold"
    assert out["after409"]["sendDisabled"] is True
    assert out["after409"]["lastToast"]["tone"] == "error"
    assert "Prior Stage 02 output required" in out["after409"]["lastToast"]["msg"]

    assert out["after500"]["disabled"] is False
    assert out["after500"]["gate02"] == "PARITY_HOLD"
    assert out["after500"]["badge"] == "PARITY HOLD"
    assert out["after500"]["sendDisabled"] is True
    assert out["after500"]["lastToast"]["tone"] == "error"
    assert "Database unavailable" in out["after500"]["lastToast"]["msg"]

    assert out["after200"]["disabled"] is False
    assert out["after200"]["gate02"] == "FILES_PRODUCED"
    assert out["after200"]["badge"] == "100.0% MATCH"
    assert out["after200"]["sendDisabled"] is False
    assert out["after200"]["toastsAdded"] == 1
    assert out["after200"]["lastToast"]["tone"] == "ok"
    assert "parity hold cleared" in out["after200"]["lastToast"]["msg"].lower()
