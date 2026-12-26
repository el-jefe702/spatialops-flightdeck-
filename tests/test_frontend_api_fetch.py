"""Regression tests for shared apiFetch, error toast tone, abort-on-error guards,
QUOTE_BRAKE_ENGAGED rollback, Stage 02 error reporting, and inline Retry panels."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for frontend JS unit tests"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


_DOM_HARNESS_PREFIX = f"""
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
    textContent: '',
    value: '',
    href: '',
    src: '',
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
    insertAdjacentElement(pos, child) {{
      child.parentElement = this.parentElement;
      if (this.parentElement) this.parentElement.children.push(child);
      return child;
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
  if (sel === 'button, a') return el.tagName === 'BUTTON' || el.tagName === 'A';
  if (sel.includes('[aria-label=')) {{
    const m = sel.match(/^([a-z]+)\\[aria-label="([^"]+)"\\]$/i);
    if (m) return el.tagName === m[1].toUpperCase() && el.attributes['aria-label'] === m[2];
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

function createEnv(pathname, fetchImpl) {{
  const storage = {{}};
  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);
  const byId = {{}};
  const doc = {{
    readyState: 'complete',
    body,
    createElement,
    getElementById(id) {{
      if (byId[id]) return byId[id];
      return queryAll(body, '#' + id)[0] || null;
    }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener() {{}},
    registerId(el) {{ byId[el.id] = el; }}
  }};
  const win = {{
    location: {{ pathname: pathname || '/', hash: '', href: 'http://localhost' + (pathname || '/') }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    prompt: () => null,
    confirm: () => true,
    addEventListener() {{}}
  }};
  const sandbox = {{
    window: win,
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
    URL: {{ createObjectURL: () => 'blob:mock', revokeObjectURL() {{}} }},
    Blob: function(parts) {{ this.parts = parts; }},
    refreshStepperVisualsCalls: [],
    refreshStepperVisuals(state) {{ sandbox.refreshStepperVisualsCalls.push(state); }},
    renderTriageStatusFromRemote() {{}},
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    mountStage00LiveIntake() {{}},
    mountStage01DiscoveryWorkbench() {{}},
    mountStage03QuoteCalculator() {{}}
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, main, body, storage }};
}}

function loadScript(sandbox, name) {{
  const code = fs.readFileSync(ASSETS + '/' + name, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: name }});
}}
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_api_fetch_and_show_toast_error_tone() -> None:
    script = _DOM_HARNESS_PREFIX + """
(async () => {
  const responses = [
    async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ hello: 'world' }) }),
    async () => ({ ok: true, status: 204, text: async () => '' }),
    async () => ({ ok: false, status: 409, text: async () => JSON.stringify({ error: 'QUOTE_BRAKE_ENGAGED', message: 'Gate locked' }) }),
    async () => ({ ok: false, status: 500, text: async () => '<html>500 Internal Server Error</html>' }),
    async () => { throw new Error('ECONNREFUSED'); }
  ];
  let idx = 0;
  const { sandbox, doc } = createEnv('/', () => responses[idx++]());
  loadScript(sandbox, 'flightdeck-core.js');

  const r1 = await sandbox.apiFetch('/api/ok');
  const r2 = await sandbox.apiFetch('/api/empty');
  const r3 = await sandbox.apiFetch('/api/conflict');
  const r4 = await sandbox.apiFetch('/api/html500');
  const r5 = await sandbox.apiFetch('/api/netfail');

  sandbox.showToast('Saved ok', 'ok');
  const okToast = { cls: doc.getElementById('flightdeck-toast').className, role: doc.getElementById('flightdeck-toast').getAttribute('role') };
  sandbox.showToast('Held', 'hold');
  const holdToast = { cls: doc.getElementById('flightdeck-toast').className, role: doc.getElementById('flightdeck-toast').getAttribute('role') };
  sandbox.showToast('Boom', 'error');
  const errToast = {
    cls: doc.getElementById('flightdeck-toast').className,
    role: doc.getElementById('flightdeck-toast').getAttribute('role'),
    live: doc.getElementById('flightdeck-toast').getAttribute('aria-live'),
    text: doc.getElementById('flightdeck-toast').textContent
  };

  process.stdout.write(JSON.stringify({ r1, r2, r3, r4, r5, okToast, holdToast, errToast }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["r1"] == {"ok": True, "status": 200, "data": {"hello": "world"}, "errorMessage": ""}
    assert out["r2"] == {"ok": True, "status": 204, "data": None, "errorMessage": ""}
    assert out["r3"]["ok"] is False and out["r3"]["status"] == 409 and out["r3"]["errorMessage"] == "Gate locked"
    assert out["r4"]["ok"] is False and out["r4"]["status"] == 500 and "HTTP 500" in out["r4"]["errorMessage"]
    assert out["r5"]["ok"] is False and out["r5"]["status"] == 0 and "ECONNREFUSED" in out["r5"]["errorMessage"]

    assert "border-error" in out["errToast"]["cls"]
    assert "bg-surface-container" in out["errToast"]["cls"]
    assert "text-error" in out["errToast"]["cls"]
    assert out["errToast"]["role"] == "alert"
    assert out["errToast"]["live"] == "assertive"
    assert out["errToast"]["cls"] != out["okToast"]["cls"]
    assert out["errToast"]["cls"] != out["holdToast"]["cls"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_sync_remote_state_reverts_on_409_quote_brake() -> None:
    script = _DOM_HARNESS_PREFIX + """
(async () => {
  const { sandbox, doc } = createEnv('/', async () => ({
    ok: false,
    status: 409,
    text: async () => JSON.stringify({
      error: 'QUOTE_BRAKE_ENGAGED',
      message: '03-M1 Commercial Quote Gate must be APPROVED before transitioning to Stage 02.'
    })
  }));
  loadScript(sandbox, 'flightdeck-core.js');

  sandbox.saveLocalOnly({ selectedStage: '03-m1', gates: { '03-m1': 'UNAPPROVED' } });
  const syncRet = sandbox.saveState({ selectedStage: '02' }, 'Attempted stage 02');
  // Flush microtasks so apiFetch resolves
  await new Promise(r => setTimeout(r, 20));
  const afterState = sandbox.loadState();
  const toast = doc.getElementById('flightdeck-toast');

  process.stdout.write(JSON.stringify({
    syncSelectedStage: syncRet.selectedStage,
    revertedStage: afterState.selectedStage,
    stepperCalls: sandbox.refreshStepperVisualsCalls.map(s => s.selectedStage),
    toastText: toast ? toast.textContent : '',
    toastTone: toast ? toast.dataset.tone : ''
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["syncSelectedStage"] == "02"
    assert out["revertedStage"] == "03-m1"
    assert out["stepperCalls"][-1] == "03-m1"
    assert "03-M1 Commercial Quote Gate must be APPROVED" in out["toastText"]
    assert out["toastTone"] == "error"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03m2_and_stage04_abort_on_backend_and_network_failure() -> None:
    script = _DOM_HARNESS_PREFIX + """
(async () => {
  async function runStage(pathname, btnLabel, mode) {
    const fetchImpl = mode === '500'
      ? async () => ({ ok: false, status: 500, text: async () => JSON.stringify({ error: 'invoice_compile_failed' }) })
      : async () => { throw new Error('network down'); };
    const { sandbox, doc, win, main } = createEnv(pathname, fetchImpl);
    const btn = createElement('button');
    btn.textContent = btnLabel;
    main.appendChild(btn);
    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ selectedStage: '03-m2', gates: {} });
    loadScript(sandbox, 'flightdeck-actions.js');

    const startHref = win.location.href;
    btn.click();
    await new Promise(r => setTimeout(r, 20));
    const toast = doc.getElementById('flightdeck-toast');
    return {
      stayedOnPage: win.location.href === startHref,
      state: sandbox.loadState(),
      btnDisabled: btn.disabled,
      toastText: toast ? toast.textContent : '',
      toastTone: toast ? toast.dataset.tone : ''
    };
  }

  const s03_500 = await runStage('/stage_03_rev_invoicer_mode_1_mode_2/code.html', 'Preview & Stage Invoice', '500');
  const s03_net = await runStage('/stage_03_rev_invoicer_mode_1_mode_2/code.html', 'Preview & Stage Invoice', 'net');
  const s04_500 = await runStage('/stage_04_drive_catalog_architect/code.html', 'Commit Catalog & Advance to 05', '500');
  const s04_net = await runStage('/stage_04_drive_catalog_architect/code.html', 'Commit Catalog & Advance to 05', 'net');

  process.stdout.write(JSON.stringify({ s03_500, s03_net, s04_500, s04_net }) + '\\n');
})();
"""
    out = _run_node(script)
    for key in ("s03_500", "s03_net", "s04_500", "s04_net"):
        res = out[key]
        assert res["stayedOnPage"] is True, f"{key} should not navigate on failure"
        assert res["state"]["gates"] == {}, f"{key} should not mutate gates on failure"
        assert res["state"]["selectedStage"] == "03-m2", f"{key} should not advance selectedStage"
        assert res["btnDisabled"] is False, f"{key} must re-enable button"
        assert res["toastTone"] == "error", f"{key} must show error toast"
        assert res["toastText"], f"{key} must show non-empty error message"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_disallowed_extension_and_files_retry() -> None:
    script = _DOM_HARNESS_PREFIX + """
(async () => {
  let filesCalls = 0;
  const fetchImpl = async (url) => {
    if (url.startsWith('/api/stage02/files')) {
      filesCalls++;
      if (filesCalls === 1) {
        return { ok: false, status: 503, text: async () => JSON.stringify({ error: 'storage_offline' }) };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          host_folder: '/tmp/matter',
          files: [{ name: 'MAT-20261216-001_Spec_v1.1.md', bytes: 120, editable: true, scope: 'spec' }]
        })
      };
    }
    if (url.startsWith('/api/stage02/file?')) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ content: '# Spec' }) };
    }
    if (url === '/api/stage02/save') {
      return {
        ok: false,
        status: 400,
        text: async () => JSON.stringify({
          error: 'disallowed_file_extension',
          extension: '.exe',
          allowed_extensions: ['.csv', '.md', '.scad']
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, win, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  const telemetry = createElement('section');
  telemetry.setAttribute('aria-label', 'Build Executor Telemetry');
  main.appendChild(telemetry);

  // Build workbench elements expected by mountStage02DeliverableWorkbench via mocked section.innerHTML parser
  const realCreate = doc.createElement;
  const createdIds = {};
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        configurable: true,
        set(v) {
          el.children = [];
          if (String(v).includes('fd-open-file')) {
            const btn = realCreate('button');
            btn.className = 'fd-open-file';
            el.appendChild(btn);
          }
        }
      });
    }
    if (tag === 'section') {
      Object.defineProperty(el, 'innerHTML', {
        set() {
          const ids = [
            ['div', 'fd-s02-file-list'],
            ['textarea', 'fd-stage02-editor'],
            ['span', 'fd-s02-editor-name'],
            ['button', 'fd-s02-save-btn'],
            ['a', 'fd-s02-editor-download'],
            ['div', 'fd-stage02-svg-wrap'],
            ['img', 'fd-stage02-svg-preview'],
            ['span', 'fd-s02-host-path'],
            ['button', 'fd-s02-gen-all'],
            ['button', 'fd-s02-new-file'],
            ['input', 'fd-s02-upload-input'],
            ['button', 'fd-s02-copy-brief']
          ];
          ids.forEach(([t, id]) => {
            const c = realCreate(t);
            c.id = id;
            el.appendChild(c);
            doc.registerId(c);
            createdIds[id] = c;
          });
        }
      });
    }
    return el;
  };
  sandbox.escapeHtml = (s) => String(s || '');
  sandbox.FileReader = function() {
    this.readAsDataURL = () => {
      this.result = 'data:application/octet-stream;base64,QQ==';
      if (this.onload) this.onload();
    };
  };

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stage02.js');
  sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 25));

  const fileListEl = doc.getElementById('fd-s02-file-list');
  const retryBtn = doc.getElementById('fd-s02-files-retry');
  const errBoxText = fileListEl.children[0] ? fileListEl.children[0].children[0].textContent : '';
  const hasRetry = Boolean(retryBtn && retryBtn.textContent === 'Retry');

  // Click Retry -> should fetch again and succeed
  retryBtn.click();
  await new Promise(r => setTimeout(r, 25));
  const afterRetryCalls = filesCalls;

  // Test Save 400 disallowed_file_extension
  const saveBtn = doc.getElementById('fd-s02-save-btn');
  saveBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const saveToast = doc.getElementById('flightdeck-toast').textContent;
  const saveTone = doc.getElementById('flightdeck-toast').dataset.tone;
  const saveReenabled = !saveBtn.disabled;

  // Test New File 400 disallowed_file_extension (via themed #fd-new-file-modal)
  const newBtn = doc.getElementById('fd-s02-new-file');
  newBtn.click();
  const newFileInput = doc.getElementById('fd-new-file-modal-input');
  newFileInput.value = 'malware.exe';
  const newFileModal = doc.getElementById('fd-new-file-modal');
  newFileModal.querySelector('.fd-modal-confirm').click();
  await new Promise(r => setTimeout(r, 20));
  const newToast = doc.getElementById('flightdeck-toast').textContent;
  const newReenabled = !newBtn.disabled;

  // Test Upload 400 disallowed_file_extension
  const uploadInput = doc.getElementById('fd-s02-upload-input');
  uploadInput.files = [{ name: 'payload.exe' }];
  uploadInput.dispatch('change');
  await new Promise(r => setTimeout(r, 20));
  const uploadToast = doc.getElementById('flightdeck-toast').textContent;

  process.stdout.write(JSON.stringify({
    errBoxText,
    hasRetry,
    afterRetryCalls,
    saveToast,
    saveTone,
    saveReenabled,
    newToast,
    newReenabled,
    uploadToast
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert "storage_offline" in out["errBoxText"]
    assert out["hasRetry"] is True
    assert out["afterRetryCalls"] == 2
    for toast_text in (out["saveToast"], out["newToast"], out["uploadToast"]):
        assert "disallowed_file_extension" in toast_text
        assert ".exe" in toast_text
        assert ".csv, .md, .scad" in toast_text
    assert out["saveTone"] == "error"
    assert out["saveReenabled"] is True
    assert out["newReenabled"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage05_rsi_status_inline_retry_and_run_error() -> None:
    script = _DOM_HARNESS_PREFIX + """
(async () => {
  let statusCalls = 0;
  const fetchImpl = async (url) => {
    if (url === '/api/rsi/status') {
      statusCalls++;
      if (statusCalls === 1) {
        return { ok: false, status: 502, text: async () => 'Bad Gateway' };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          generation: 2,
          current_score: 98,
          baseline_score: 90,
          history: [],
          last_evaluation: { breakdown: { reliability: 20 }, findings: [], inner_quality: { flares: [] } }
        })
      };
    }
    if (url === '/api/rsi/run') {
      throw new Error('connection reset');
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc } = createEnv('/stage_05_self_improvement_architect/code.html', fetchImpl);
  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'section') {
      Object.defineProperty(el, 'innerHTML', {
        set() {
          const ids = [
            ['span', 'rsi-gen-pill'],
            ['span', 'rsi-score-pill'],
            ['button', 'rsi-run-btn'],
            ['div', 'rsi-breakdown-grid'],
            ['pre', 'rsi-ledger-log'],
            ['pre', 'rsi-audit-report'],
            ['pre', 'rsi-actions-report'],
            ['button', 'rsi-audit-download'],
            ['button', 'rsi-actions-download']
          ];
          ids.forEach(([t, id]) => {
            const c = realCreate(t);
            c.id = id;
            if (id === 'rsi-ledger-log') {
              c.className = 'border border-outline-variant';
              c.textContent = 'Loading /api/rsi/status...';
            }
            el.appendChild(c);
            doc.registerId(c);
          });
        }
      });
    }
    return el;
  };

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  sandbox.mountStage05RSIPanel();
  await new Promise(r => setTimeout(r, 25));

  const logEl = doc.getElementById('rsi-ledger-log');
  const retryBtn = doc.getElementById('rsi-status-retry');
  const errText = logEl.children[0] ? logEl.children[0].children[0].textContent : '';
  const hasRetry = Boolean(retryBtn && retryBtn.textContent === 'Retry');
  const hasErrorBorder = logEl.classList.contains('border-error');

  retryBtn.click();
  await new Promise(r => setTimeout(r, 25));
  const recoveredScore = doc.getElementById('rsi-score-pill').textContent;
  const recoveredBorderCleared = !logEl.classList.contains('border-error');

  // Test runBtn failure path re-enables button & shows error toast
  const runBtn = doc.getElementById('rsi-run-btn');
  runBtn.click();
  await new Promise(r => setTimeout(r, 20));
  const runReenabled = !runBtn.disabled;
  const runToast = doc.getElementById('flightdeck-toast').textContent;
  const runTone = doc.getElementById('flightdeck-toast').dataset.tone;

  process.stdout.write(JSON.stringify({
    errText,
    hasRetry,
    hasErrorBorder,
    statusCalls,
    recoveredScore,
    recoveredBorderCleared,
    runReenabled,
    runToast,
    runTone
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert "HTTP 502" in out["errText"]
    assert out["hasRetry"] is True
    assert out["hasErrorBorder"] is True
    assert out["statusCalls"] == 2
    assert "98 / 100" in out["recoveredScore"]
    assert out["recoveredBorderCleared"] is True
    assert out["runReenabled"] is True
    assert "connection reset" in out["runToast"]
    assert out["runTone"] == "error"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03m1_approve_button_calls_dedicated_endpoint_before_advancing() -> None:
    script = _DOM_HARNESS_PREFIX + """
(async () => {
  async function waitUntil(predicate, timeoutMs = 2000, stepMs = 15) {
    const deadline = Date.now() + timeoutMs;
    while (!predicate() && Date.now() < deadline) {
      await new Promise(r => setTimeout(r, stepMs));
    }
  }

  async function runCase(mode) {
    const calls = [];
    const fetchImpl = async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      calls.push({ url, body });
      if (url === '/api/stage03m1/approve') {
        if (mode === 'fail_approve') {
          return { ok: false, status: 500, text: async () => JSON.stringify({ error: 'approval_failed' }) };
        }
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            status: 'APPROVED',
            state: {
              matter_id: body.matter_id,
              pricing_tier: body.pricing_tier,
              full_value_usd: body.full_value_usd,
              overhead_floor_usd: body.overhead_floor_usd,
              quote_usd: body.quote_usd,
              gates: { '03-m1': 'APPROVED' }
            }
          })
        };
      }
      if (url === '/api/state') {
        return { ok: true, status: 200, text: async () => JSON.stringify({ selectedStage: body.selectedStage }) };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    };

    const { sandbox, doc, win, main } = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', fetchImpl);
    const btn = createElement('button');
    btn.textContent = 'Approve Quote & Unlock 02';
    main.appendChild(btn);
    loadScript(sandbox, 'flightdeck-core.js');
    sandbox.saveLocalOnly({ selectedStage: '03-m1', gates: { '03-m1': 'UNAPPROVED' } });
    loadScript(sandbox, 'flightdeck-actions.js');

    calls.length = 0;
    const startHref = win.location.href;
    btn.click();
    if (mode === 'ok') {
      await waitUntil(() => win.location.href !== startHref && !btn.disabled, 2000, 15);
    } else {
      await waitUntil(() => !btn.disabled && Boolean(doc.getElementById('flightdeck-toast')), 2000, 15);
    }
    const toast = doc.getElementById('flightdeck-toast');
    return {
      calls,
      navigatedTo: win.location.href,
      stayedOnPage: win.location.href === startHref,
      state: sandbox.loadState(),
      btnDisabled: btn.disabled,
      toastTone: toast ? toast.dataset.tone : '',
      toastText: toast ? toast.textContent : ''
    };
  }

  const okRes = await runCase('ok');
  const failRes = await runCase('fail_approve');
  process.stdout.write(JSON.stringify({ okRes, failRes }) + '\\n');
})();
"""
    out = _run_node(script)
    ok_res = out["okRes"]
    assert [c["url"] for c in ok_res["calls"]] == ["/api/stage03m1/approve", "/api/state"]
    assert "gates" not in ok_res["calls"][1]["body"]
    assert ok_res["calls"][1]["body"]["selectedStage"] == "02"
    assert ok_res["state"]["gates"]["03-m1"] == "APPROVED"
    assert ok_res["state"]["selectedStage"] == "02"
    assert "stage_02_build_doc_executor_02b" in ok_res["navigatedTo"]
    assert ok_res["btnDisabled"] is False

    fail_res = out["failRes"]
    assert [c["url"] for c in fail_res["calls"]] == ["/api/stage03m1/approve"]
    assert fail_res["stayedOnPage"] is True
    assert fail_res["state"]["selectedStage"] == "03-m1"
    assert fail_res["state"]["gates"]["03-m1"] == "UNAPPROVED"
    assert fail_res["btnDisabled"] is False
    assert fail_res["toastTone"] == "error"

