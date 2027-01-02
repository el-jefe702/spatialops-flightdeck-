"""Regression tests for Stage 02 and Stage 03 apiFetch error recovery,
rollback, Retry toast actions, FileReader/upload failure handling,
HTTP 402 / non-JSON 502 fail_hard handling, monotonic quote sequencing,
and offline queued quote preservation."""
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


_HARNESS = (
    "const fs = require('fs');\n"
    "const vm = require('vm');\n"
    f"const ASSETS = {json.dumps(str(ASSETS_DIR))};\n"
    r"""
function makeClassList(el) {
  return {
    add(...cls) {
      const set = new Set((el.className || '').split(/\s+/).filter(Boolean));
      cls.forEach(c => set.add(c));
      el.className = Array.from(set).join(' ');
    },
    remove(...cls) {
      const set = new Set((el.className || '').split(/\s+/).filter(Boolean));
      cls.forEach(c => set.delete(c));
      el.className = Array.from(set).join(' ');
    },
    toggle(c, force) {
      const has = this.contains(c);
      const want = force === undefined ? !has : Boolean(force);
      if (want) this.add(c); else this.remove(c);
      return want;
    },
    contains(c) {
      return (el.className || '').split(/\s+/).includes(c);
    }
  };
}

function matchesSel(el, sel) {
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel.includes('[aria-label=')) {
    const m = sel.match(/^([a-z]+)\[aria-label="([^"]+)"\]$/i);
    if (m) return el.tagName === m[1].toUpperCase() && el.attributes['aria-label'] === m[2];
  }
  return el.tagName === sel.toUpperCase();
}

function queryAll(root, sel) {
  const out = [];
  (function walk(node) {
    if (!node || !node.children) return;
    for (const child of node.children) {
      if (matchesSel(child, sel)) out.push(child);
      walk(child);
    }
  })(root);
  return out;
}

function createElement(tag) {
  const el = {
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    value: '',
    href: '#',
    src: '',
    type: '',
    checked: false,
    disabled: false,
    readOnly: false,
    hidden: false,
    style: {},
    dataset: {},
    attributes: {},
    children: [],
    parentElement: null,
    parentNode: null,
    listeners: {},
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] !== undefined ? this.attributes[k] : null; },
    removeAttribute(k) { delete this.attributes[k]; if (k === 'src') this.src = ''; },
    appendChild(child) {
      child.parentElement = this;
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      this.children = this.children.filter(c => c !== child);
      child.parentElement = null;
      child.parentNode = null;
      return child;
    },
    remove() {
      if (this.parentElement && Array.isArray(this.parentElement.children)) {
        this.parentElement.removeChild(this);
      }
    },
    insertAdjacentElement(pos, child) {
      child.parentElement = this.parentElement;
      child.parentNode = this.parentElement;
      if (this.parentElement) this.parentElement.children.push(child);
      return child;
    },
    addEventListener(evt, fn) {
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    },
    removeEventListener(evt, fn) {
      if (!this.listeners[evt]) return;
      this.listeners[evt] = this.listeners[evt].filter(f => f !== fn);
    },
    dispatch(evt, eventObj) {
      const fns = (this.listeners[evt] || []).slice();
      fns.forEach(fn => fn.call(this, Object.assign({
        currentTarget: this,
        target: this,
        preventDefault() {},
        stopPropagation() {}
      }, eventObj || {})));
    },
    click() { this.dispatch('click'); },
    focus() {},
    select() {},
    querySelector(sel) { return queryAll(this, sel)[0] || null; },
    querySelectorAll(sel) { return queryAll(this, sel); },
    closest() { return null; }
  };
  el.classList = makeClassList(el);
  let _textContent = '';
  Object.defineProperty(el, 'textContent', {
    configurable: true,
    get() { return _textContent; },
    set(v) { _textContent = String(v == null ? '' : v); this.children = []; }
  });
  let _innerHTML = '';
  Object.defineProperty(el, 'innerHTML', {
    configurable: true,
    get() { return _innerHTML; },
    set(v) { _innerHTML = String(v); this.children = []; }
  });
  return el;
}

function createEnv(pathname, fetchImpl) {
  const storage = new Map();
  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);
  const byId = new Map();

  const doc = {
    body,
    documentElement: createElement('html'),
    activeElement: null,
    createElement(tag) { return createElement(tag); },
    registerId(el) { if (el && el.id) byId.set(el.id, el); },
    getElementById(id) {
      if (byId.has(id)) return byId.get(id);
      return queryAll(body, '#' + id)[0] || null;
    },
    querySelector(sel) { return queryAll(body, sel)[0] || null; },
    querySelectorAll(sel) { return queryAll(body, sel); },
    addEventListener() {},
    removeEventListener() {}
  };

  const navHistory = [];
  const win = {
    location: {
      pathname,
      search: '',
      hash: '',
      origin: 'http://localhost:8080',
      href: 'http://localhost:8080' + pathname,
      assign(u) { navHistory.push(u); }
    },
    navigator: { onLine: true, userAgent: 'node-test' },
    document: doc,
    localStorage: {
      getItem(k) { return storage.has(k) ? storage.get(k) : null; },
      setItem(k, v) { storage.set(k, String(v)); },
      removeItem(k) { storage.delete(k); },
      key(i) { return Array.from(storage.keys())[i] || null; },
      get length() { return storage.size; }
    },
    sessionStorage: {
      getItem() { return null; },
      setItem() {},
      removeItem() {}
    },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {},
    setTimeout(fn, ms) { return setTimeout(fn, ms); },
    clearTimeout(id) { clearTimeout(id); }
  };
  win.window = win;

  const sandbox = {
    window: win,
    document: doc,
    navigator: win.navigator,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    location: win.location,
    fetch: fetchImpl,
    console: { log() {}, warn() {}, error() {} },
    URL,
    URLSearchParams,
    Date,
    Math,
    JSON,
    Promise,
    Error,
    Array,
    Object,
    String,
    Number,
    Boolean,
    RegExp,
    Map,
    Set,
    setTimeout,
    clearTimeout,
    escapeHtml: s => String(s || '')
  };
  vm.createContext(sandbox);
  return { sandbox, doc, win, body, main, navHistory, createElement };
}

function loadScript(sandbox, filename) {
  const code = fs.readFileSync(ASSETS + '/' + filename, 'utf8');
  vm.runInContext(code, sandbox, { filename });
}

function attachStage02Dom(doc, main) {
  const telemetry = createElement('section');
  telemetry.setAttribute('aria-label', 'Build Executor Telemetry');
  main.appendChild(telemetry);
  const realCreate = doc.createElement;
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
            ['div', 'fd-stage02-draft-host'],
            ['span', 'fd-s02-editor-name'],
            ['button', 'fd-s02-save-btn'],
            ['a', 'fd-s02-editor-download'],
            ['div', 'fd-stage02-svg-wrap'],
            ['img', 'fd-stage02-svg-preview'],
            ['span', 'fd-s02-host-path'],
            ['div', 'fd-s02-dropzone-host'],
            ['button', 'fd-s02-gen-all'],
            ['button', 'fd-s02-new-file'],
            ['input', 'fd-s02-upload-input'],
            ['button', 'fd-s02-copy-brief'],
            ['textarea', 'fd-s02-revise-input'],
            ['button', 'fd-s02-revise-btn'],
            ['button', 'fd-s02-fail-hard-btn']
          ];
          ids.forEach(([t, id]) => {
            const c = realCreate(t);
            c.id = id;
            el.appendChild(c);
            doc.registerId(c);
          });
        }
      });
    }
    return el;
  };
}
"""
)


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_open_file_rolls_back_and_retries_on_error() -> None:
    script = _HARNESS + r"""
(async () => {
  let notesAttempts = 0;
  const fetchImpl = async (url) => {
    if (url.startsWith('/api/stage02/files')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          matter_id: 'MAT-20261228-001',
          files: [
            { name: 'Spec_v1.1.md', bytes: 1024, editable: true, scope: 'spec' },
            { name: 'notes.md', bytes: 512, editable: true, scope: 'notes' }
          ]
        })
      };
    }
    if (url.includes('name=Spec_v1.1.md')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ content: '# Original Spec Content' })
      };
    }
    if (url.includes('name=notes.md')) {
      notesAttempts += 1;
      if (notesAttempts === 1) {
        return {
          ok: false,
          status: 500,
          text: async () => JSON.stringify({ error: 'Disk read failed' })
        };
      }
      if (notesAttempts === 2) {
        throw new Error('ECONNRESET');
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ content: '# Recovered Notes Content' })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  attachStage02Dom(doc, main);
  loadScript(sandbox, 'flightdeck-core.js');
  sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-001' });
  loadScript(sandbox, 'flightdeck-stage02.js');
  sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 25));

  const editor = doc.getElementById('fd-stage02-editor');
  const editorName = doc.getElementById('fd-s02-editor-name');
  const saveBtn = doc.getElementById('fd-s02-save-btn');
  const dlLink = doc.getElementById('fd-s02-editor-download');
  const fileList = doc.getElementById('fd-s02-file-list');

  const initialName = editorName.textContent;
  const initialContent = editor.value;
  const initialSaveDisabled = saveBtn.disabled;
  const initialDlHref = dlLink.href;

  // Attempt 1: click notes.md -> HTTP 500 -> should rollback to Spec_v1.1.md
  const rows = fileList.querySelectorAll('.fd-s02-file-row');
  rows[1].querySelector('.fd-open-file').click();
  await new Promise(r => setTimeout(r, 25));

  const after500Name = editorName.textContent;
  const after500Content = editor.value;
  const after500SaveDisabled = saveBtn.disabled;
  const after500DlHref = dlLink.href;
  const toast1 = doc.getElementById('flightdeck-toast');
  const toast1Tone = toast1 ? toast1.dataset.tone : '';
  const toast1Text = toast1 ? toast1.textContent : '';
  const retryBtn1 = toast1 ? toast1.querySelector('.fd-toast-action') : null;
  const hasRetry1 = Boolean(retryBtn1 && retryBtn1.textContent === 'Retry');

  // Attempt 2: click Retry -> network error -> still rolls back to Spec_v1.1.md
  retryBtn1.click();
  await new Promise(r => setTimeout(r, 25));
  const afterNetName = editorName.textContent;
  const afterNetContent = editor.value;
  const afterNetSaveDisabled = saveBtn.disabled;
  const retryBtn2 = doc.getElementById('flightdeck-toast').querySelector('.fd-toast-action');

  // Attempt 3: click Retry -> succeeds -> opens notes.md
  retryBtn2.click();
  await new Promise(r => setTimeout(r, 25));
  const afterRetryName = editorName.textContent;
  const afterRetryContent = editor.value;
  const afterRetrySaveDisabled = saveBtn.disabled;

  process.stdout.write(JSON.stringify({
    initialName,
    initialContent,
    initialSaveDisabled,
    after500Name,
    after500Content,
    after500SaveDisabled,
    dlHrefRestored: after500DlHref === initialDlHref,
    toast1Tone,
    toast1Text,
    hasRetry1,
    afterNetName,
    afterNetContent,
    afterNetSaveDisabled,
    afterRetryName,
    afterRetryContent,
    afterRetrySaveDisabled,
    notesAttempts
  }) + '\n');
})();
"""
    out = _run_node(script)
    assert out["initialName"].startswith("Spec_v1.1.md")
    assert out["initialContent"] == "# Original Spec Content"
    assert out["initialSaveDisabled"] is False

    assert out["after500Name"] == out["initialName"]
    assert out["after500Content"] == "# Original Spec Content"
    assert out["after500SaveDisabled"] is False
    assert out["dlHrefRestored"] is True
    assert out["toast1Tone"] == "error"
    assert "notes.md" in out["toast1Text"]
    assert out["hasRetry1"] is True

    assert out["afterNetName"] == out["initialName"]
    assert out["afterNetContent"] == "# Original Spec Content"
    assert out["afterNetSaveDisabled"] is False

    assert out["afterRetryName"].startswith("notes.md")
    assert out["afterRetryContent"] == "# Recovered Notes Content"
    assert out["afterRetrySaveDisabled"] is False
    assert out["notesAttempts"] == 3


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_upload_handles_filereader_error_abort_and_rejected_promise() -> None:
    script = _HARNESS + r"""
(async () => {
  const fetchImpl = async (url) => {
    if (url.startsWith('/api/stage02/files')) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261228-002', files: [] }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  attachStage02Dom(doc, main);

  let capturedDropzoneOpts = null;
  sandbox.createFlightDeckDropzone = function(opts) {
    capturedDropzoneOpts = opts;
    return { handleFileList() {} };
  };

  sandbox.FileReader = function() {
    this.readAsDataURL = (file) => {
      if (file.name === 'broken.scad') {
        this.error = new Error('Permission denied');
        if (this.onerror) this.onerror();
        return;
      }
      if (file.name === 'aborted.svg') {
        if (this.onabort) this.onabort();
        return;
      }
      this.result = 'data:application/pdf;base64,JVBERg==';
      if (this.onload) this.onload();
    };
  };

  loadScript(sandbox, 'flightdeck-core.js');
  sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-002' });

  const toasts = [];
  const realShowToast = sandbox.showToast;
  sandbox.showToast = function(msg, tone, opts) {
    toasts.push({ msg, tone });
    return realShowToast(msg, tone, opts);
  };

  const realApiFetch = sandbox.apiFetch;
  sandbox.apiFetch = function(url, opts) {
    if (url === '/api/stage02/save') {
      return Promise.reject(new Error('Upload socket closed'));
    }
    return realApiFetch(url, opts);
  };

  loadScript(sandbox, 'flightdeck-stage02.js');
  sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 20));

  const items = [];
  const statusHelpers = {
    addStatusItem(text, status) {
      const item = { text, status };
      items.push(item);
      return item;
    },
    updateStatusItem(item, text, status) {
      item.text = text;
      item.status = status;
    }
  };

  capturedDropzoneOpts.onFilesAccepted([
    { name: 'broken.scad', size: 100 },
    { name: 'aborted.svg', size: 200 },
    { name: 'rejected.pdf', size: 300 }
  ], statusHelpers);
  await new Promise(r => setTimeout(r, 25));

  process.stdout.write(JSON.stringify({ items, toasts }) + '\n');
})();
"""
    out = _run_node(script)
    assert len(out["items"]) == 3
    for item in out["items"]:
        assert item["status"] == "error"
    assert "broken.scad" in out["items"][0]["text"] and "Permission denied" in out["items"][0]["text"]
    assert "aborted.svg" in out["items"][1]["text"] and "aborted" in out["items"][1]["text"].lower()
    assert "rejected.pdf" in out["items"][2]["text"] and "Upload socket closed" in out["items"][2]["text"]
    error_toasts = [t for t in out["toasts"] if t["tone"] == "error"]
    assert len(error_toasts) == 3


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_fail_hard_handles_402_billing_modal_and_html_502() -> None:
    script = _HARNESS + r"""
(async () => {
  let failHardMode = '402';
  const fetchImpl = async (url) => {
    if (url.startsWith('/api/stage02/files')) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261228-003', files: [] }) };
    }
    if (url === '/api/matter/fail_hard') {
      if (failHardMode === '402') {
        return {
          ok: false,
          status: 402,
          text: async () => JSON.stringify({ error: 'payment_required', message: 'Subscription past due' })
        };
      }
      if (failHardMode === '502') {
        return {
          ok: false,
          status: 502,
          text: async () => '<html><body>502 Bad Gateway</body></html>'
        };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          status: 'failed_hard',
          project_ended: true,
          selectedStage: '05',
          state: { matter_id: 'MAT-20261228-003', selectedStage: '05', frozenRelease: true }
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, win, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  attachStage02Dom(doc, main);
  loadScript(sandbox, 'flightdeck-core.js');
  sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-003' });

  const billingCalls = [];
  win.openBillingRecoveryModal = function(res) {
    billingCalls.push({ status: res.status, error: res.data && res.data.error });
  };
  const navCalls = [];
  sandbox.navigateTo = function(route, msg, tone) {
    navCalls.push({ route, msg, tone });
  };

  loadScript(sandbox, 'flightdeck-stage02.js');
  sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 20));

  async function triggerFailHard(reason) {
    doc.getElementById('fd-s02-fail-hard-btn').click();
    const modal = doc.getElementById('fd-fail-hard-modal');
    doc.getElementById('fd-fail-hard-modal-input').value = reason;
    modal.querySelector('.fd-modal-confirm').click();
    await new Promise(r => setTimeout(r, 25));
  }

  // 1. HTTP 402 -> billing recovery modal opens, duplicate error toast suppressed
  failHardMode = '402';
  await triggerFailHard('Billing blocked test');
  const toastAfter402 = doc.getElementById('flightdeck-toast');
  const toneAfter402 = toastAfter402 ? toastAfter402.dataset.tone : '';
  const navCountAfter402 = navCalls.length;

  // Wait >500ms so billing suppression window expires before testing 502
  await new Promise(r => setTimeout(r, 520));

  // 2. HTML 502 -> clean error toast (no JSON SyntaxError), no navigation
  failHardMode = '502';
  await triggerFailHard('Gateway failure test');
  const toastAfter502 = doc.getElementById('flightdeck-toast');
  const toneAfter502 = toastAfter502 ? toastAfter502.dataset.tone : '';
  const textAfter502 = toastAfter502 ? toastAfter502.textContent : '';
  const navCountAfter502 = navCalls.length;

  // 3. HTTP 200 -> transitions to Stage 05
  failHardMode = '200';
  await triggerFailHard('Real structural failure');

  process.stdout.write(JSON.stringify({
    billingCalls,
    toneAfter402,
    navCountAfter402,
    toneAfter502,
    textAfter502,
    navCountAfter502,
    navCalls
  }) + '\n');
})();
"""
    out = _run_node(script)
    assert len(out["billingCalls"]) == 1
    assert out["billingCalls"][0]["status"] == 402
    assert out["toneAfter402"] != "error"
    assert out["navCountAfter402"] == 0

    assert out["toneAfter502"] == "error"
    assert "Failed to log FAILED_HARD" in out["textAfter502"]
    assert "SyntaxError" not in out["textAfter502"]
    assert "Unexpected token" not in out["textAfter502"]
    assert out["navCountAfter502"] == 0

    assert len(out["navCalls"]) == 1
    assert "stage_05" in out["navCalls"][0]["route"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
@pytest.mark.parametrize("status_code", [403, 409, 422, 500])
def test_stage03_commit_quote_rolls_back_on_server_rejection_and_retries(status_code: int) -> None:
    script = (
        _HARNESS
        + f"const REJECT_STATUS = {status_code};\n"
        + r"""
(async () => {
  let attempts = 0;
  const fetchImpl = async (url, opts) => {
    if (url === '/api/stage03m1/quote') {
      attempts += 1;
      const body = JSON.parse(opts.body);
      if (attempts === 1) {
        return {
          ok: false,
          status: REJECT_STATUS,
          text: async () => JSON.stringify({ error: 'quote_rejected_' + REJECT_STATUS })
        };
      }
      const subtotal = body.line_items.reduce((acc, it) => acc + it.line_total, 0);
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          state: {
            matter_id: body.matter_id,
            entity: 'SpatialOps',
            pricing_tier: body.pricing_tier,
            quote_line_items: body.line_items,
            full_value_usd: subtotal,
            quote_usd: subtotal
          }
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, body, createElement } = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', fetchImpl);
  const tbody = createElement('tbody');
  tbody.id = 'fd-line-items-tbody';
  const addBtn = createElement('button');
  addBtn.id = 'fd-add-line-item-btn';
  body.appendChild(tbody);
  body.appendChild(addBtn);
  doc.registerId(tbody);
  doc.registerId(addBtn);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');

  const refreshCalls = [];
  const origRefresh = sandbox.refreshStage03PricingUI;
  sandbox.refreshStage03PricingUI = function(st) {
    refreshCalls.push({ items: (st.quote_line_items || []).length, quote_usd: st.quote_usd });
    return origRefresh(st);
  };

  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261228-004',
    entity: 'SpatialOps',
    pricing_tier: 'FULL',
    full_value_usd: 300,
    quote_usd: 300,
    quote_line_items: [
      { title: 'CAD Enclosure', category: 'Engineering', quantity: 2, unit_label: 'hrs', unit_rate: 150, taxable: true, line_total: 300 }
    ]
  });
  sandbox.mountStage03QuoteCalculator();

  // Add a custom line item (+$100 -> optimistic 2 items / $400), server rejects
  addBtn.click();
  await new Promise(r => setTimeout(r, 25));

  const stateAfterReject = sandbox.loadState();
  const rowsAfterReject = tbody.querySelectorAll('.fd-line-item-row').length;
  const toast = doc.getElementById('flightdeck-toast');
  const toastTone = toast ? toast.dataset.tone : '';
  const toastText = toast ? toast.textContent : '';
  const retryBtn = toast ? toast.querySelector('.fd-toast-action') : null;
  const hasRetry = Boolean(retryBtn && retryBtn.textContent === 'Retry');

  // Click Retry -> succeeds with 2 items / $400
  retryBtn.click();
  await new Promise(r => setTimeout(r, 25));

  const stateAfterRetry = sandbox.loadState();
  const rowsAfterRetry = tbody.querySelectorAll('.fd-line-item-row').length;

  process.stdout.write(JSON.stringify({
    attempts,
    itemsAfterReject: (stateAfterReject.quote_line_items || []).length,
    quoteUsdAfterReject: stateAfterReject.quote_usd,
    rowsAfterReject,
    toastTone,
    toastText,
    hasRetry,
    itemsAfterRetry: (stateAfterRetry.quote_line_items || []).length,
    quoteUsdAfterRetry: stateAfterRetry.quote_usd,
    rowsAfterRetry,
    refreshCount: refreshCalls.length
  }) + '\n');
})();
"""
    )
    out = _run_node(script)
    assert out["attempts"] == 2
    assert out["itemsAfterReject"] == 1
    assert out["quoteUsdAfterReject"] == 300
    assert out["rowsAfterReject"] == 1
    assert out["toastTone"] == "error"
    assert f"quote_rejected_{status_code}" in out["toastText"]
    assert out["hasRetry"] is True
    assert out["itemsAfterRetry"] == 2
    assert out["quoteUsdAfterRetry"] == 400
    assert out["rowsAfterRetry"] == 2
    assert out["refreshCount"] >= 3


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03_commit_quote_monotonic_sequence_ignores_stale_responses() -> None:
    script = _HARNESS + r"""
(async () => {
  const pending = [];
  const fetchImpl = (url, opts) => {
    if (url === '/api/stage03m1/quote') {
      const body = JSON.parse(opts.body);
      return new Promise((resolve) => {
        pending.push({ body, resolve });
      });
    }
    return Promise.resolve({ ok: true, status: 200, text: async () => '{}' });
  };

  const { sandbox, doc, body, createElement } = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', fetchImpl);
  const tbody = createElement('tbody');
  tbody.id = 'fd-line-items-tbody';
  const addBtn = createElement('button');
  addBtn.id = 'fd-add-line-item-btn';
  body.appendChild(tbody);
  body.appendChild(addBtn);
  doc.registerId(tbody);
  doc.registerId(addBtn);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261228-005',
    entity: 'SpatialOps',
    pricing_tier: 'FULL',
    full_value_usd: 300,
    quote_usd: 300,
    quote_line_items: [
      { title: 'Base Item', category: 'Engineering', quantity: 1, unit_label: 'hrs', unit_rate: 300, taxable: true, line_total: 300 }
    ]
  });
  sandbox.mountStage03QuoteCalculator();

  // Trigger edit #1 (2 items, $400) and edit #2 (3 items, $500) before #1 resolves
  addBtn.click();
  addBtn.click();
  await new Promise(r => setTimeout(r, 10));

  // Resolve newer request #2 FIRST
  pending[1].resolve({
    ok: true,
    status: 200,
    text: async () => JSON.stringify({
      state: {
        matter_id: 'MAT-20261228-005',
        entity: 'SpatialOps',
        pricing_tier: 'FULL',
        quote_line_items: pending[1].body.line_items,
        full_value_usd: 500,
        quote_usd: 500
      }
    })
  });
  await new Promise(r => setTimeout(r, 15));

  // Now resolve STALE request #1 with an error -> must be ignored (no rollback!)
  pending[0].resolve({
    ok: false,
    status: 500,
    text: async () => JSON.stringify({ error: 'stale_failure' })
  });
  await new Promise(r => setTimeout(r, 15));

  const finalState = sandbox.loadState();
  const toast = doc.getElementById('flightdeck-toast');

  process.stdout.write(JSON.stringify({
    requestCount: pending.length,
    finalItemCount: (finalState.quote_line_items || []).length,
    finalQuoteUsd: finalState.quote_usd,
    toastShown: Boolean(toast && toast.textContent)
  }) + '\n');
})();
"""
    out = _run_node(script)
    assert out["requestCount"] == 2
    assert out["finalItemCount"] == 3
    assert out["finalQuoteUsd"] == 500
    assert out["toastShown"] is False


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03_commit_quote_offline_queued_preserves_local_edits() -> None:
    script = _HARNESS + r"""
(async () => {
  const fetchImpl = async () => ({ ok: true, status: 200, text: async () => '{}' });
  const { sandbox, doc, body, createElement } = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', fetchImpl);
  const tbody = createElement('tbody');
  tbody.id = 'fd-line-items-tbody';
  const addBtn = createElement('button');
  addBtn.id = 'fd-add-line-item-btn';
  body.appendChild(tbody);
  body.appendChild(addBtn);
  doc.registerId(tbody);
  doc.registerId(addBtn);

  loadScript(sandbox, 'flightdeck-core.js');
  sandbox.apiFetch = async (url) => {
    if (url === '/api/stage03m1/quote') {
      return {
        ok: false,
        status: 0,
        queued: true,
        data: null,
        errorMessage: 'Offline · queued for sync (browser offline)'
      };
    }
    return { ok: true, status: 200, data: {}, errorMessage: '' };
  };
  loadScript(sandbox, 'flightdeck-stages.js');
  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261228-006',
    entity: 'SpatialOps',
    pricing_tier: 'FULL',
    full_value_usd: 300,
    quote_usd: 300,
    quote_line_items: [
      { title: 'Base Item', category: 'Engineering', quantity: 1, unit_label: 'hrs', unit_rate: 300, taxable: true, line_total: 300 }
    ]
  });
  sandbox.mountStage03QuoteCalculator();

  addBtn.click();
  await new Promise(r => setTimeout(r, 25));

  const state = sandbox.loadState();
  const toast = doc.getElementById('flightdeck-toast');

  process.stdout.write(JSON.stringify({
    itemCount: (state.quote_line_items || []).length,
    quoteUsd: state.quote_usd,
    rowCount: tbody.querySelectorAll('.fd-line-item-row').length,
    toastTone: toast ? toast.dataset.tone : '',
    toastText: toast ? toast.textContent : ''
  }) + '\n');
})();
"""
    out = _run_node(script)
    assert out["itemCount"] == 2
    assert out["quoteUsd"] == 400
    assert out["rowCount"] == 2
    assert out["toastTone"] == "hold"
    assert "Offline" in out["toastText"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03_reset_defaults_rolls_back_on_error_and_preserves_offline_queue() -> None:
    script = _HARNESS + r"""
(async () => {
  let resetMode = '409';
  const fetchImpl = async (url, opts) => {
    if (url === '/api/stage03m1/quote') {
      if (resetMode === '409') {
        return {
          ok: false,
          status: 409,
          text: async () => JSON.stringify({ error: 'quote_locked' })
        };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          state: {
            matter_id: 'MAT-20261228-007',
            entity: 'SpatialOps',
            pricing_tier: 'FULL',
            quote_line_items: [
              { title: 'Default Engineering', category: 'Engineering', quantity: 1, unit_label: 'hrs', unit_rate: 150, taxable: true, line_total: 150 }
            ],
            full_value_usd: 150,
            quote_usd: 150
          }
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, body, createElement } = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', fetchImpl);
  const tbody = createElement('tbody');
  tbody.id = 'fd-line-items-tbody';
  const resetBtn = createElement('button');
  resetBtn.id = 'fd-reset-defaults-btn';
  body.appendChild(tbody);
  body.appendChild(resetBtn);
  doc.registerId(tbody);
  doc.registerId(resetBtn);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261228-007',
    entity: 'SpatialOps',
    pricing_tier: 'FULL',
    full_value_usd: 250,
    quote_usd: 250,
    quote_line_items: [
      { title: 'Custom Scope Item', category: 'Services', quantity: 1, unit_label: 'hrs', unit_rate: 250, taxable: true, line_total: 250 }
    ]
  });
  sandbox.mountStage03QuoteCalculator();

  // 1. Confirm reset -> 409 -> preserves Custom Scope Item, shows error toast with Retry
  resetBtn.click();
  doc.getElementById('fd-reset-defaults-modal').querySelector('.fd-modal-confirm').click();
  await new Promise(r => setTimeout(r, 25));

  const titleAfter409 = (sandbox.loadState().quote_line_items || [])[0].title;
  const disabledAfter409 = resetBtn.disabled;
  const toast1 = doc.getElementById('flightdeck-toast');
  const toneAfter409 = toast1 ? toast1.dataset.tone : '';
  const retryBtn = toast1 ? toast1.querySelector('.fd-toast-action') : null;
  const hasRetry = Boolean(retryBtn && retryBtn.textContent === 'Retry');

  // 2. Click Retry -> 200 -> updates to Default Engineering
  resetMode = '200';
  retryBtn.click();
  await new Promise(r => setTimeout(r, 25));

  const titleAfterRetry = (sandbox.loadState().quote_line_items || [])[0].title;
  const toneAfterRetry = doc.getElementById('flightdeck-toast').dataset.tone;

  // 3. Offline queued reset -> keeps entity defaults and shows 'hold' toast
  sandbox.apiFetch = async () => ({
    ok: false,
    status: 0,
    queued: true,
    data: null,
    errorMessage: 'Offline · queued for sync'
  });
  resetBtn.click();
  doc.getElementById('fd-reset-defaults-modal').querySelector('.fd-modal-confirm').click();
  await new Promise(r => setTimeout(r, 25));

  const toneAfterOffline = doc.getElementById('flightdeck-toast').dataset.tone;
  const rowsAfterOffline = tbody.querySelectorAll('.fd-line-item-row').length;

  process.stdout.write(JSON.stringify({
    titleAfter409,
    disabledAfter409,
    toneAfter409,
    hasRetry,
    titleAfterRetry,
    toneAfterRetry,
    toneAfterOffline,
    rowsAfterOffline
  }) + '\n');
})();
"""
    out = _run_node(script)
    assert out["titleAfter409"] == "Custom Scope Item"
    assert out["disabledAfter409"] is False
    assert out["toneAfter409"] == "error"
    assert out["hasRetry"] is True
    assert out["titleAfterRetry"] == "Default Engineering"
    assert out["toneAfterRetry"] == "ok"
    assert out["toneAfterOffline"] == "hold"
    assert out["rowsAfterOffline"] >= 1


def test_stage02_workbench_markup_copy_and_stacked_revision_bar() -> None:
    stage02_js = (ASSETS_DIR / "flightdeck-stage02.js").read_text(encoding="utf-8")

    # Plain Build Brief copy (no internal Antigravity IDE wording)
    assert "Antigravity IDE" not in stage02_js
    assert "<span>Copy Build Brief</span>" in stage02_js
    assert "copyTextWithToast(briefText, 'Build Brief')" in stage02_js

    # Stacked two-row #fd-s02-revision-bar with full-width 3-row textarea
    assert 'id="fd-s02-revision-bar" class="p-md rounded bg-surface-container border border-secondary/60 flex flex-col gap-sm"' in stage02_js
    assert '<textarea id="fd-s02-revise-input" rows="3"' in stage02_js
    assert 'id="fd-s02-revise-input" rows="3" placeholder="Paste multiline client revision notes (require reference photo before round 2+)..." class="fd-btn-disabled-aware w-full' in stage02_js

    # #fd-s02-save-status starts hidden on initial mount
    assert '<span id="fd-s02-save-status" hidden class="fd-save-badge fd-save-badge--saved"' in stage02_js


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_empty_matter_guards_disable_controls_and_hide_save_badge() -> None:
    script = _HARNESS + r"""
(async () => {
  const fetchCalls = [];
  let resolveSpecFetch = null;
  const fetchImpl = (url, opts) => {
    fetchCalls.push(url);
    if (url.startsWith('/api/stage02/files')) {
      return Promise.resolve({
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          matter_id: 'MAT-20261228-099',
          files: [
            { name: 'Spec_v1.1.md', bytes: 512, editable: true, scope: 'spec' }
          ]
        })
      });
    }
    if (url.includes('name=Spec_v1.1.md')) {
      return new Promise((resolve) => {
        resolveSpecFetch = () => resolve({
          ok: true,
          status: 200,
          text: async () => JSON.stringify({ content: '# Loaded Spec' })
        });
      });
    }
    return Promise.resolve({ ok: true, status: 200, text: async () => '{}' });
  };

  function attachFullStage02Dom(doc, main) {
    const telemetry = createElement('section');
    telemetry.setAttribute('aria-label', 'Build Executor Telemetry');
    main.appendChild(telemetry);
    const realCreate = doc.createElement;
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
              ['div', 'fd-stage02-draft-host'],
              ['span', 'fd-s02-editor-name'],
              ['span', 'fd-s02-save-status'],
              ['button', 'fd-s02-save-btn'],
              ['a', 'fd-s02-editor-download'],
              ['div', 'fd-stage02-svg-wrap'],
              ['img', 'fd-stage02-svg-preview'],
              ['span', 'fd-s02-host-path'],
              ['div', 'fd-s02-dropzone-host'],
              ['button', 'fd-s02-gen-all'],
              ['button', 'fd-s02-reinject-btn'],
              ['button', 'fd-s02-new-file'],
              ['input', 'fd-s02-upload-input'],
              ['button', 'fd-s02-copy-brief'],
              ['textarea', 'fd-s02-revise-input'],
              ['button', 'fd-s02-revise-btn'],
              ['button', 'fd-s02-fail-hard-btn']
            ];
            ids.forEach(([t, id]) => {
              const c = realCreate(t);
              c.id = id;
              if (id === 'fd-s02-save-status') c.hidden = true;
              if (id === 'fd-s02-save-btn') c.disabled = true;
              if (id === 'fd-s02-fail-hard-btn') {
                c.title = 'Flag this matter as FAILED_HARD and log a post-mortem lesson';
                c.setAttribute('title', c.title);
              }
              el.appendChild(c);
              doc.registerId(c);
            });
            ['spec', 'bom', 'cad'].forEach((kind) => {
              const b = realCreate('button');
              b.className = 'fd-s02-gen-btn';
              b.dataset.genKind = kind;
              el.appendChild(b);
            });
            const lbl = realCreate('label');
            lbl.className = 'fd-file-upload-label cursor-pointer';
            el.appendChild(lbl);
          }
        });
      }
      return el;
    };
  }

  // Phase 1: Mount with NO active matter
  const { sandbox, doc, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  attachFullStage02Dom(doc, main);
  loadScript(sandbox, 'flightdeck-core.js');

  const modalCalls = [];
  sandbox.openPromptModal = () => { modalCalls.push('prompt'); return Promise.resolve(null); };
  const copyCalls = [];
  sandbox.copyTextWithToast = (txt, label) => { copyCalls.push(label); };
  let reinjectOnSuccess = null;
  const reinjectCalls = [];
  sandbox.openReinjectModal = (opts) => {
    reinjectCalls.push(opts);
    reinjectOnSuccess = opts && opts.onSuccess;
  };
  const jobCalls = [];
  sandbox.runAsyncStageJob = (opts) => { jobCalls.push(opts); };
  let capturedDropzone = null;
  sandbox.createFlightDeckDropzone = (opts) => {
    capturedDropzone = opts;
    return { handleFileList() {} };
  };

  loadScript(sandbox, 'flightdeck-stage02.js');
  sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 15));

  const gatedIds = [
    'fd-s02-gen-all',
    'fd-s02-upload-input',
    'fd-s02-reinject-btn',
    'fd-s02-new-file',
    'fd-s02-copy-brief',
    'fd-s02-revise-input',
    'fd-s02-revise-btn',
    'fd-s02-fail-hard-btn',
    'fd-stage02-editor'
  ];
  const emptyDisabled = {};
  const emptyTitles = {};
  gatedIds.forEach((id) => {
    const el = doc.getElementById(id);
    emptyDisabled[id] = Boolean(el && el.disabled);
    emptyTitles[id] = el ? (el.getAttribute('title') || el.title || '') : '';
  });
  const genBtns = doc.querySelectorAll('.fd-s02-gen-btn');
  const emptyGenBtnsDisabled = genBtns.length === 3 && genBtns.every(b => b.disabled);
  const uploadLabel = doc.querySelector('.fd-file-upload-label');
  const emptyUploadLabelDimmed = Boolean(uploadLabel && uploadLabel.classList.contains('opacity-40'));
  const emptySaveStatusHidden = doc.getElementById('fd-s02-save-status').hidden;
  const emptyEditorName = doc.getElementById('fd-s02-editor-name').textContent;

  // Attempt to invoke every gated action while no matter is active
  doc.getElementById('fd-s02-revise-input').value = 'Make it wider';
  doc.getElementById('fd-s02-gen-all').click();
  genBtns[0].click();
  doc.getElementById('fd-s02-new-file').click();
  doc.getElementById('fd-s02-reinject-btn').click();
  doc.getElementById('fd-s02-copy-brief').click();
  doc.getElementById('fd-s02-revise-btn').click();
  doc.getElementById('fd-s02-fail-hard-btn').click();
  if (capturedDropzone && capturedDropzone.onFilesAccepted) {
    capturedDropzone.onFilesAccepted([{ name: 'demo.scad', size: 10 }], null);
  }
  await new Promise(r => setTimeout(r, 15));

  const sideEffectsWhenEmpty = {
    fetchCount: fetchCalls.length,
    modalCount: modalCalls.length,
    copyCount: copyCalls.length,
    reinjectCount: reinjectCalls.length,
    jobCount: jobCalls.length
  };

  // Phase 2: Mount with an active matter (file list resolves, openFile still in flight)
  const env2 = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  attachFullStage02Dom(env2.doc, env2.main);
  loadScript(env2.sandbox, 'flightdeck-core.js');
  env2.sandbox.saveLocalOnly({ matter_id: 'MAT-20261228-099' });
  let env2ReinjectOnSuccess = null;
  env2.sandbox.openReinjectModal = (opts) => { env2ReinjectOnSuccess = opts && opts.onSuccess; };
  loadScript(env2.sandbox, 'flightdeck-stage02.js');
  env2.sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 15));

  // Before openFile completes: controls enabled, fail-hard title restored, save-status still hidden
  const activeBeforeOpenDisabled = gatedIds.some(id => env2.doc.getElementById(id).disabled);
  const activeFailHardTitle = env2.doc.getElementById('fd-s02-fail-hard-btn').getAttribute('title') || '';
  const saveStatusHiddenBeforeOpen = env2.doc.getElementById('fd-s02-save-status').hidden;

  // Complete openFile() -> save-status becomes visible and save button enables
  resolveSpecFetch();
  await new Promise(r => setTimeout(r, 15));
  const saveStatusHiddenAfterOpen = env2.doc.getElementById('fd-s02-save-status').hidden;
  const saveBtnDisabledAfterOpen = env2.doc.getElementById('fd-s02-save-btn').disabled;

  // Phase 3: Switch from active matter back to empty matter via refreshFiles()
  env2.doc.getElementById('fd-s02-reinject-btn').click();
  env2.sandbox.saveLocalOnly({ matter_id: '' });
  env2ReinjectOnSuccess();
  await new Promise(r => setTimeout(r, 15));

  const afterClearSaveStatusHidden = env2.doc.getElementById('fd-s02-save-status').hidden;
  const afterClearSaveBtnDisabled = env2.doc.getElementById('fd-s02-save-btn').disabled;
  const afterClearEditorName = env2.doc.getElementById('fd-s02-editor-name').textContent;
  const afterClearFailHardDisabled = env2.doc.getElementById('fd-s02-fail-hard-btn').disabled;

  process.stdout.write(JSON.stringify({
    emptyDisabled,
    emptyTitles,
    emptyGenBtnsDisabled,
    emptyUploadLabelDimmed,
    emptySaveStatusHidden,
    emptyEditorName,
    sideEffectsWhenEmpty,
    activeBeforeOpenDisabled,
    activeFailHardTitle,
    saveStatusHiddenBeforeOpen,
    saveStatusHiddenAfterOpen,
    saveBtnDisabledAfterOpen,
    afterClearSaveStatusHidden,
    afterClearSaveBtnDisabled,
    afterClearEditorName,
    afterClearFailHardDisabled
  }) + '\n');
})();
"""
    out = _run_node(script)
    for control_id, is_disabled in out["emptyDisabled"].items():
        assert is_disabled is True, f"{control_id} must be disabled when no matter is active"
        assert "active matter" in out["emptyTitles"][control_id].lower(), (
            f"{control_id} must have active-matter tooltip when disabled"
        )
    assert out["emptyGenBtnsDisabled"] is True
    assert out["emptyUploadLabelDimmed"] is True
    assert out["emptySaveStatusHidden"] is True
    assert out["emptyEditorName"] == "Select or create a matter to edit deliverables"
    assert out["sideEffectsWhenEmpty"] == {
        "fetchCount": 0,
        "modalCount": 0,
        "copyCount": 0,
        "reinjectCount": 0,
        "jobCount": 0,
    }

    assert out["activeBeforeOpenDisabled"] is False
    assert "FAILED_HARD" in out["activeFailHardTitle"]
    assert out["saveStatusHiddenBeforeOpen"] is True
    assert out["saveStatusHiddenAfterOpen"] is False
    assert out["saveBtnDisabledAfterOpen"] is False

    assert out["afterClearSaveStatusHidden"] is True
    assert out["afterClearSaveBtnDisabled"] is True
    assert out["afterClearEditorName"] == "Select or create a matter to edit deliverables"
    assert out["afterClearFailHardDisabled"] is True

