"""Regression tests for shared themed modals, pending button guards,
FAILED HARD decoupling, and sessionStorage-persisted toasts."""
from __future__ import annotations

import json
import re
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


_HARNESS = f"""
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
    }},
    toggle(c, force) {{
      if (force === undefined) {{
        if (this.contains(c)) this.remove(c); else this.add(c);
      }} else if (force) {{
        this.add(c);
      }} else {{
        this.remove(c);
      }}
    }}
  }};
}}

function createEnv(pathname, fetchImpl) {{
  const localStore = {{}};
  const sessionStore = {{}};
  const docListeners = {{}};
  let activeElement = null;

  function createElement(tag) {{
    const el = {{
      tagName: String(tag).toUpperCase(),
      id: '',
      className: '',
      value: '',
      href: '',
      src: '',
      type: '',
      placeholder: '',
      rows: 0,
      readOnly: false,
      disabled: false,
      hidden: false,
      dataset: {{}},
      attributes: {{}},
      children: [],
      parentElement: null,
      listeners: {{}},
      setAttribute(k, v) {{ this.attributes[k] = String(v); }},
      getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
      removeAttribute(k) {{ delete this.attributes[k]; }},
      appendChild(child) {{
        child.parentElement = this;
        this.children.push(child);
        return child;
      }},
      removeChild(child) {{
        const idx = this.children.indexOf(child);
        if (idx >= 0) this.children.splice(idx, 1);
        child.parentElement = null;
        return child;
      }},
      insertAdjacentElement(pos, child) {{
        child.parentElement = this.parentElement;
        if (this.parentElement) this.parentElement.children.push(child);
        return child;
      }},
      contains(target) {{
        if (target === this) return true;
        return this.children.some(c => c.contains(target));
      }},
      addEventListener(evt, fn) {{
        if (!this.listeners[evt]) this.listeners[evt] = [];
        this.listeners[evt].push(fn);
      }},
      dispatch(evt, eventObj) {{
        const fns = (this.listeners[evt] || []).slice();
        fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}}, stopPropagation() {{}} }}, eventObj || {{}})));
      }},
      click() {{ this.dispatch('click'); }},
      focus() {{ activeElement = this; this.focusCount = (this.focusCount || 0) + 1; }},
      select() {{ this.selected = true; }},
      querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
      querySelectorAll(sel) {{ return queryAll(this, sel); }},
      closest(sel) {{
        let cur = this;
        while (cur) {{
          if (matchesSel(cur, sel)) return cur;
          cur = cur.parentElement;
        }}
        return null;
      }}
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

  function matchesSingle(el, sel) {{
    sel = sel.trim();
    if (!el || !sel) return false;
    if (sel.includes(':not([disabled])')) {{
      if (el.disabled) return false;
      sel = sel.replace(':not([disabled])', '');
    }}
    if (sel === '[href]') return Boolean(el.href);
    if (sel.startsWith('[tabindex]')) return el.getAttribute('tabindex') !== null && el.getAttribute('tabindex') !== '-1';
    if (sel.startsWith('#')) return el.id === sel.slice(1);
    if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
    if (sel.includes('[aria-label=')) {{
      const m = sel.match(/^([a-z]+)\\[aria-label="([^"]+)"\\]$/i);
      if (m) return el.tagName === m[1].toUpperCase() && el.attributes['aria-label'] === m[2];
    }}
    return el.tagName === sel.toUpperCase();
  }}

  function matchesSel(el, sel) {{
    return sel.split(',').some(part => matchesSingle(el, part));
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

  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);
  const byId = {{}};
  const doc = {{
    readyState: 'complete',
    body,
    get activeElement() {{ return activeElement; }},
    createElement,
    getElementById(id) {{
      if (byId[id]) return byId[id];
      return queryAll(body, '#' + id)[0] || null;
    }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener(evt, fn) {{
      if (!docListeners[evt]) docListeners[evt] = [];
      docListeners[evt].push(fn);
    }},
    removeEventListener(evt, fn) {{
      if (!docListeners[evt]) return;
      docListeners[evt] = docListeners[evt].filter(f => f !== fn);
    }},
    dispatchKey(key, extra) {{
      const fns = (docListeners.keydown || []).slice();
      fns.forEach(fn => fn(Object.assign({{ key, preventDefault() {{}}, stopPropagation() {{}} }}, extra || {{}})));
    }},
    registerId(el) {{ byId[el.id] = el; }}
  }};
  const win = {{
    location: {{ pathname: pathname || '/', hash: '', href: 'http://localhost' + (pathname || '/') }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(localStore, k) ? localStore[k] : null; }},
      setItem(k, v) {{ localStore[k] = String(v); }},
      removeItem(k) {{ delete localStore[k]; }}
    }},
    sessionStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(sessionStore, k) ? sessionStore[k] : null; }},
      setItem(k, v) {{ sessionStore[k] = String(v); }},
      removeItem(k) {{ delete sessionStore[k]; }}
    }},
    prompt() {{ throw new Error('window.prompt must not be called'); }},
    confirm() {{ throw new Error('window.confirm must not be called'); }},
    addEventListener() {{}}
  }};

  const timers = [];
  const sandbox = {{
    window: win,
    document: doc,
    navigator: {{}},
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl || (async () => ({{ ok: true, status: 200, text: async () => '{{}}', json: async () => ({{}}) }})),
    setTimeout(fn, ms) {{
      const id = timers.length + 1;
      timers.push({{ id, fn, ms, cleared: false }});
      return id;
    }},
    clearTimeout(id) {{
      const t = timers.find(x => x.id === id);
      if (t) t.cleared = true;
    }},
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
    URLSearchParams,
    refreshStepperVisuals() {{}},
    renderTriageStatusFromRemote() {{}},
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    mountStage00LiveIntake() {{}},
    mountStage01DiscoveryWorkbench() {{}},
    mountStage03QuoteCalculator() {{}}
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, main, body, createElement, localStore, sessionStore, timers }};
}}

function loadScript(sandbox, name) {{
  const code = fs.readFileSync(ASSETS + '/' + name, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: name }});
}}
"""


def test_zero_browser_prompt_or_confirm_calls_in_assets() -> None:
    pattern = re.compile(r"\b(?:window\.)?(?:prompt|confirm)\s*\(")
    offenders: list[str] = []
    for path in sorted(ASSETS_DIR.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        for idx, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                offenders.append(f"{path.name}:{idx}: {line.strip()}")
    assert not offenders, "Blocking browser dialogs found:\n" + "\n".join(offenders)


def test_reduced_motion_disables_spinner_animation() -> None:
    css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "@keyframes fd-spin" in css
    assert ".fd-spinner" in css
    match = re.search(r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}", css, re.S)
    assert match is not None
    assert ".fd-spinner" in match.group(1)
    assert "animation: none !important;" in match.group(1)


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_shared_modal_accessibility_escape_focus_trap_and_restore() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc, createElement } = createEnv('/');
  loadScript(sandbox, 'flightdeck-core.js');

  const trigger = createElement('button');
  trigger.textContent = 'Open';
  doc.body.appendChild(trigger);
  trigger.focus();

  const p1 = sandbox.openConfirmModal({
    id: 'test-modal',
    title: 'Delete Item',
    message: 'Are you sure?',
    confirmLabel: 'Delete',
    cancelLabel: 'Cancel',
    tone: 'error',
    triggerEl: trigger
  });

  const modal = doc.getElementById('test-modal');
  const attrs = {
    role: modal.getAttribute('role'),
    ariaModal: modal.getAttribute('aria-modal'),
    ariaLabelledby: modal.getAttribute('aria-labelledby'),
    hasBorderError: modal.querySelector('.fd-modal-panel').className.includes('border-error')
  };

  // Tab trap: focus last focusable, press Tab -> wraps to first
  const confirmBtn = modal.querySelector('.fd-modal-confirm');
  const closeBtn = modal.querySelector('.fd-modal-close');
  confirmBtn.focus();
  doc.dispatchKey('Tab', { shiftKey: false });
  const wrappedToFirst = doc.activeElement === closeBtn;

  // Escape closes and restores focus to trigger
  doc.dispatchKey('Escape');
  const res1 = await p1;
  const removedAfterEsc = doc.getElementById('test-modal') === null;
  const restoredFocus = doc.activeElement === trigger;

  process.stdout.write(JSON.stringify({ attrs, wrappedToFirst, res1, removedAfterEsc, restoredFocus }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["attrs"]["role"] == "dialog"
    assert out["attrs"]["ariaModal"] == "true"
    assert out["attrs"]["ariaLabelledby"] == "test-modal-title"
    assert out["attrs"]["hasBorderError"] is True
    assert out["wrappedToFirst"] is True
    assert out["res1"] is False
    assert out["removedAfterEsc"] is True
    assert out["restoredFocus"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_with_pending_button_guards_duplicates_and_restores_on_error() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc, createElement } = createEnv('/');
  loadScript(sandbox, 'flightdeck-core.js');

  const btn = createElement('button');
  btn.textContent = 'Run Action';
  doc.body.appendChild(btn);

  let runs = 0;
  let resolveTask;
  const p = sandbox.withPendingButton(btn, { pendingLabel: 'Working…', toastMessage: 'In flight…' }, () => {
    runs++;
    return new Promise((resolve) => { resolveTask = resolve; });
  });

  // Duplicate invocation while busy must be blocked
  await sandbox.withPendingButton(btn, { pendingLabel: 'Working…' }, () => { runs++; });

  const duringState = {
    disabled: btn.disabled,
    ariaBusy: btn.getAttribute('aria-busy'),
    hasSpinner: Boolean(btn.querySelector('.fd-spinner')),
    pendingClass: btn.classList.contains('fd-btn-pending'),
    toastPersist: doc.getElementById('flightdeck-toast').dataset.persist,
    runs
  };

  resolveTask('ok');
  await p;

  const afterSuccess = {
    disabled: btn.disabled,
    ariaBusy: btn.getAttribute('aria-busy'),
    pendingClass: btn.classList.contains('fd-btn-pending'),
    text: btn.textContent
  };

  // Error path must still restore button via finally
  let caught = false;
  try {
    await sandbox.withPendingButton(btn, { pendingLabel: 'Failing…' }, async () => {
      throw new Error('boom');
    });
  } catch (_) {
    caught = true;
  }

  const afterError = {
    caught,
    disabled: btn.disabled,
    ariaBusy: btn.getAttribute('aria-busy'),
    text: btn.textContent
  };

  process.stdout.write(JSON.stringify({ duringState, afterSuccess, afterError }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["duringState"]["disabled"] is True
    assert out["duringState"]["ariaBusy"] == "true"
    assert out["duringState"]["hasSpinner"] is True
    assert out["duringState"]["pendingClass"] is True
    assert out["duringState"]["toastPersist"] == "true"
    assert out["duringState"]["runs"] == 1
    assert out["afterSuccess"]["disabled"] is False
    assert out["afterSuccess"]["ariaBusy"] is None
    assert out["afterSuccess"]["pendingClass"] is False
    assert out["afterSuccess"]["text"] == "Run Action"
    assert out["afterError"]["caught"] is True
    assert out["afterError"]["disabled"] is False
    assert out["afterError"]["text"] == "Run Action"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_toast_persistent_default_timeout_dismiss_and_navigate_replay() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc, win, timers, sessionStore } = createEnv('/');
  loadScript(sandbox, 'flightdeck-core.js');

  // 1. Default non-persistent toast uses 4500ms timeout and has dismiss button
  sandbox.showToast('Default toast', 'ok');
  const toast = doc.getElementById('flightdeck-toast');
  const defaultDuration = timers[timers.length - 1].ms;
  const dismissBtn = toast.querySelector('.fd-toast-dismiss');
  dismissBtn.click();
  const hiddenAfterDismiss = toast.hidden;

  // 2. Persistent toast sets no auto-hide timer
  const timersBeforePersist = timers.length;
  sandbox.showToast('Compiling…', 'ok', { persist: true });
  const timersAfterPersist = timers.length;
  const persistFlag = toast.dataset.persist;

  // 3. navigateTo stores toast in sessionStorage and navigates immediately (no 180ms timer)
  const timersBeforeNav = timers.length;
  sandbox.navigateTo('/stage_04_drive_catalog_architect/code.html', 'Draft staged for Stage 04');
  const timersAfterNav = timers.length;
  const navHref = win.location.href;
  const storedRaw = sessionStore[sandbox.PENDING_TOAST_KEY || 'spatialops_flightdeck_pending_toast_v1'];

  // 4. replayPendingToast displays and clears sessionStorage
  toast.hidden = true;
  sandbox.replayPendingToast();
  const replayedVisible = !toast.hidden;
  const replayedText = toast.textContent;
  const clearedAfterReplay = sessionStore['spatialops_flightdeck_pending_toast_v1'] === undefined;

  process.stdout.write(JSON.stringify({
    defaultDuration,
    hiddenAfterDismiss,
    persistCreatedTimer: timersAfterPersist > timersBeforePersist,
    persistFlag,
    navCreatedTimer: timersAfterNav > timersBeforeNav,
    navHref,
    hasStoredToast: Boolean(storedRaw),
    replayedVisible,
    replayedText,
    clearedAfterReplay
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["defaultDuration"] == 4500
    assert out["hiddenAfterDismiss"] is True
    assert out["persistCreatedTimer"] is False
    assert out["persistFlag"] == "true"
    assert out["navCreatedTimer"] is False
    assert out["navHref"] == "/stage_04_drive_catalog_architect/code.html?matter_id=MAT-20261216-001"
    assert out["hasStoredToast"] is True
    assert out["replayedVisible"] is True
    assert out["replayedText"] == "Draft staged for Stage 04"
    assert out["clearedAfterReplay"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_fail_hard_modal_decoupled_from_revision_input() -> None:
    script = _HARNESS + """
(async () => {
  const fetchBodies = [];
  const fetchImpl = async (url, opts) => {
    if (url.startsWith('/api/stage02/files')) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ host_folder: '/tmp/m', files: [] }) };
    }
    if (url === '/api/matter/fail_hard') {
      fetchBodies.push(JSON.parse(opts.body));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'failed_hard',
          project_ended: true,
          selectedStage: '05',
          state: { matter_id: 'MAT-20261216-001', entity: 'SpatialOps', isolated: true, gates: { '02': 'FAILED_HARD' } }
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}', json: async () => ({}) };
  };

  const { sandbox, doc, main, createElement } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  const telemetry = createElement('section');
  telemetry.setAttribute('aria-label', 'Build Executor Telemetry');
  main.appendChild(telemetry);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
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
            ['button', 'fd-s02-copy-brief'],
            ['input', 'fd-s02-revise-input'],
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

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stage02.js');
  sandbox.mountStage02DeliverableWorkbench();

  const reviseInput = doc.getElementById('fd-s02-revise-input');
  reviseInput.value = 'Client wants wider branches';

  const failBtn = doc.getElementById('fd-s02-fail-hard-btn');
  failBtn.click();

  const modal = doc.getElementById('fd-fail-hard-modal');
  const modalInput = doc.getElementById('fd-fail-hard-modal-input');
  const initialModalValue = modalInput.value;

  modalInput.value = 'Structural load test failed';
  modal.querySelector('.fd-modal-confirm').click();
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();

  process.stdout.write(JSON.stringify({
    modalOpened: Boolean(modal),
    initialModalValue,
    reviseInputUntouched: reviseInput.value === 'Client wants wider branches',
    submittedReason: fetchBodies[0] ? fetchBodies[0].reason : ''
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["modalOpened"] is True
    assert out["initialModalValue"] == ""
    assert out["reviseInputUntouched"] is True
    assert out["submittedReason"] == "Structural load test failed"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_header_callsign_modal_has_explicit_manual_and_ollama_modes() -> None:
    script = _HARNESS + """
(async () => {
  const ollamaBodies = [];
  const fetchImpl = async (url, opts) => {
    if (url === '/api/matter/nickname') {
      ollamaBodies.push(JSON.parse(opts.body));
      return { ok: true, status: 200, json: async () => ({ nickname: 'PoE Telemetry Rig', source: 'ollama' }) };
    }
    return { ok: true, status: 200, text: async () => '{}', json: async () => ({}) };
  };

  const { sandbox, doc, body, createElement } = createEnv('/spatialops_flight_deck/code.html', fetchImpl);
  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'aside') {
      Object.defineProperty(el, 'innerHTML', {
        set() {
          const ids = [
            ['input', 'fd-portfolio-search'],
            ['span', 'fd-portfolio-count'],
            ['select', 'fd-portfolio-stage'],
            ['button', 'fd-portfolio-iso'],
            ['input', 'fd-portfolio-archived'],
            ['select', 'fd-portfolio-sort'],
            ['div', 'fd-portfolio-list'],
            ['span', 'fd-portfolio-page-info'],
            ['button', 'fd-portfolio-prev'],
            ['button', 'fd-portfolio-next'],
            ['button', 'fd-portfolio-close']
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
  sandbox.renderStage00Payloads = () => {};
  sandbox.refreshRailGateBadges = () => {};
  const header = createElement('header');
  const pillWrap = createElement('div');
  const pillBox = createElement('div');
  const midSpan = createElement('span');
  midSpan.id = 'active-matter-id';
  midSpan.textContent = 'MAT-20261216-001';
  pillBox.appendChild(midSpan);
  pillWrap.appendChild(pillBox);
  header.appendChild(pillWrap);
  body.appendChild(header);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  const nickBtn = doc.getElementById('active-matter-nickname');
  nickBtn.click();

  const modal = doc.getElementById('fd-callsign-modal');
  const manualTab = doc.getElementById('fd-callsign-mode-manual');
  const ollamaTab = doc.getElementById('fd-callsign-mode-ollama');
  const manualInput = doc.getElementById('fd-callsign-manual-input');
  const ollamaInput = doc.getElementById('fd-callsign-ollama-input');

  // Switch to Ollama mode and submit a short 2-word brief (would have been hijacked by old <=3 word rule!)
  ollamaTab.click();
  const ollamaVisible = !doc.getElementById('fd-callsign-ollama-panel').hidden;
  ollamaInput.value = 'ESP32 enclosure';
  modal.querySelector('.fd-modal-confirm').click();
  await new Promise(r => setImmediate(r));

  const savedAfterOllama = sandbox.loadState().nickname;

  // Re-open in Manual mode and save a >3 word custom callsign locally without calling Ollama
  const ollamaCallsBeforeManual = ollamaBodies.length;
  nickBtn.click();
  const modal2 = doc.getElementById('fd-callsign-modal');
  doc.getElementById('fd-callsign-manual-input').value = 'Custom Four Word Callsign';
  modal2.querySelector('.fd-modal-confirm').click();
  await Promise.resolve();

  process.stdout.write(JSON.stringify({
    hasExplicitTabs: Boolean(manualTab && ollamaTab),
    ollamaVisible,
    ollamaCalled: ollamaBodies.length === 1 && ollamaBodies[0].content === 'ESP32 enclosure',
    savedAfterOllama,
    manualDidNotCallOllama: ollamaBodies.length === ollamaCallsBeforeManual,
    savedAfterManual: sandbox.loadState().nickname
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["hasExplicitTabs"] is True
    assert out["ollamaVisible"] is True
    assert out["ollamaCalled"] is True
    assert out["savedAfterOllama"] == "PoE Telemetry Rig"
    assert out["manualDidNotCallOllama"] is True
    assert out["savedAfterManual"] == "Custom Four Word Callsign"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_copy_text_fallback_uses_themed_modal() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc } = createEnv('/');
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');

  sandbox.copyTextWithToast('Sample build brief text', 'Build Brief');
  const modal = doc.getElementById('fd-copy-fallback-modal');
  const ta = doc.getElementById('fd-copy-fallback-textarea');
  const result = {
    modalOpened: Boolean(modal),
    role: modal ? modal.getAttribute('role') : null,
    ariaModal: modal ? modal.getAttribute('aria-modal') : null,
    taValue: ta ? ta.value : '',
    taReadOnly: ta ? ta.readOnly : false,
    taSelected: ta ? Boolean(ta.selected) : false
  };
  modal.querySelector('.fd-modal-confirm').click();
  result.closedAfterConfirm = doc.getElementById('fd-copy-fallback-modal') === null;
  process.stdout.write(JSON.stringify(result) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["modalOpened"] is True
    assert out["role"] == "dialog"
    assert out["ariaModal"] == "true"
    assert out["taValue"] == "Sample build brief text"
    assert out["taReadOnly"] is True
    assert out["taSelected"] is True
    assert out["closedAfterConfirm"] is True

