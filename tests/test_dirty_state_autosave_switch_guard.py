"""Tests for shared dirty-state registry, debounced draft autosave, and switch guards."""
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
    assert NODE_BIN is not None, "node runtime is required for frontend JS tests"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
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
    toggle(c, force) {{
      const has = this.contains(c);
      const want = force === undefined ? !has : Boolean(force);
      if (want) this.add(c); else this.remove(c);
      return want;
    }},
    contains(c) {{
      return (el.className || '').split(/\\s+/).includes(c);
    }}
  }};
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.includes(',')) return sel.split(',').some(s => matchesSel(el, s.trim()));
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) {{
    const parts = sel.slice(1).split('[');
    if (!el.classList.contains(parts[0])) return false;
    if (parts[1]) {{
      const m = parts[1].match(/^data-([a-z0-9-]+)="([^"]+)"\\]$/i);
      if (m) return el.dataset[m[1]] === m[2];
    }}
    return true;
  }}
  if (sel.includes('[aria-label=')) {{
    const m = sel.match(/^([a-z]+)\\[aria-label="([^"]+)"\\]$/i);
    if (m) return el.tagName === m[1].toUpperCase() && el.attributes['aria-label'] === m[2];
  }}
  return el.tagName === sel.toUpperCase();
}}

function queryAll(root, sel, out = []) {{
  for (const child of root.children || []) {{
    if (matchesSel(child, sel)) out.push(child);
    queryAll(child, sel, out);
  }}
  return out;
}}

function createEnv(pathname, fetchImpl) {{
  const store = new Map();
  const byId = new Map();
  const winListeners = {{}};
  const docListeners = {{}};
  let focusedEl = null;

  function registerTree(node) {{
    if (node.id) byId.set(node.id, node);
    (node.children || []).forEach(registerTree);
  }}

  function createElement(tag) {{
    const el = {{
      tagName: String(tag).toUpperCase(),
      id: '',
      className: '',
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
      onclick: null,
      setAttribute(k, v) {{ this.attributes[k] = String(v); }},
      getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
      removeAttribute(k) {{ delete this.attributes[k]; }},
      appendChild(child) {{
        child.parentElement = this;
        this.children.push(child);
        registerTree(child);
        return child;
      }},
      removeChild(child) {{
        const idx = this.children.indexOf(child);
        if (idx >= 0) this.children.splice(idx, 1);
        child.parentElement = null;
        return child;
      }},
      insertBefore(child, ref) {{
        child.parentElement = this;
        const idx = ref ? this.children.indexOf(ref) : -1;
        if (idx >= 0) this.children.splice(idx, 0, child);
        else this.children.push(child);
        registerTree(child);
        return child;
      }},
      insertAdjacentElement(pos, child) {{
        if (!this.parentElement) return child;
        const parent = this.parentElement;
        const idx = parent.children.indexOf(this);
        child.parentElement = parent;
        if (pos === 'afterend' && idx >= 0) parent.children.splice(idx + 1, 0, child);
        else parent.children.push(child);
        registerTree(child);
        return child;
      }},
      addEventListener(evt, fn) {{
        if (!this.listeners[evt]) this.listeners[evt] = [];
        this.listeners[evt].push(fn);
      }},
      dispatch(evt, eventObj) {{
        const e = Object.assign({{ currentTarget: this, target: this, preventDefault() {{ this.defaultPrevented = true; }}, stopPropagation() {{}} }}, eventObj || {{}});
        if (evt === 'click' && typeof this.onclick === 'function') this.onclick.call(this, e);
        (this.listeners[evt] || []).forEach(fn => fn.call(this, e));
        if (evt === 'input' || evt === 'focusout') {{
          let cur = this.parentElement;
          while (cur) {{
            (cur.listeners[evt] || []).forEach(fn => fn.call(cur, e));
            cur = cur.parentElement;
          }}
        }} else if (this.parentElement && evt === 'click') {{
          (this.parentElement.listeners[evt] || []).forEach(fn => fn.call(this.parentElement, e));
        }}
      }},
      click() {{ this.dispatch('click'); }},
      focus() {{ focusedEl = this; }},
      scrollIntoView() {{}},
      contains(other) {{
        let cur = other;
        while (cur) {{
          if (cur === this) return true;
          cur = cur.parentElement;
        }}
        return false;
      }},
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
    let _tc = '';
    Object.defineProperty(el, 'textContent', {{
      configurable: true,
      get() {{ return _tc; }},
      set(v) {{ _tc = String(v == null ? '' : v); this.children = []; }}
    }});
    let _ih = '';
    Object.defineProperty(el, 'innerHTML', {{
      configurable: true,
      get() {{ return _ih; }},
      set(v) {{ _ih = String(v); this.children = []; }}
    }});
    return el;
  }}

  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);

  const doc = {{
    readyState: 'loading',
    body,
    get activeElement() {{ return focusedEl; }},
    createElement,
    getElementById(id) {{ return byId.get(id) || queryAll(body, '#' + id)[0] || null; }},
    registerId(el) {{ if (el.id) byId.set(el.id, el); }},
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
    dispatchDocEvent(evt, eventObj) {{
      (docListeners[evt] || []).forEach(fn => fn(eventObj));
    }}
  }};

  const win = {{
    location: {{ pathname, hash: '', href: pathname }},
    localStorage: {{
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k)
    }},
    addEventListener(evt, fn) {{
      if (!winListeners[evt]) winListeners[evt] = [];
      winListeners[evt].push(fn);
    }},
    dispatchWinEvent(evt, eventObj) {{
      (winListeners[evt] || []).forEach(fn => fn(eventObj));
    }},
    matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
    confirm: () => true,
    prompt: () => ''
  }};

  const sandbox = {{
    window: win,
    document: doc,
    fetch: fetchImpl,
    console,
    setTimeout,
    clearTimeout,
    Promise,
    Date,
    JSON,
    Map,
    Set,
    URLSearchParams,
    encodeURIComponent,
    refreshStepperVisuals() {{}},
    refreshRailGateBadges() {{}},
    renderStage00Payloads() {{}},
    hydrateDynamicMatterDOM() {{}}
  }};
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  return {{ sandbox, win, doc, main, body, store, winListeners }};
}}

function loadScript(sandbox, filename) {{
  const code = fs.readFileSync(ASSETS + '/' + filename, 'utf8');
  vm.runInContext(code, sandbox, {{ filename }});
}}
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_dirty_registry_single_beforeunload_and_matter_scoped_drafts() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, win, store, winListeners } = createEnv('/stage_02_build_doc_executor_02b/code.html', async () => ({ ok: true, status: 200, text: async () => '{}' }));
  loadScript(sandbox, 'flightdeck-core.js');

  sandbox.saveLocalOnly({ matter_id: 'MAT-20261225-001' });

  let saveCalls = 0;
  const badgeA = { textContent: '', dataset: {}, className: '', setAttribute() {} };
  const edA = win.fdDirtyRegistry.register({
    id: 'test:a',
    stage: '02',
    target: 'spec.md',
    localDebounceMs: 20,
    remoteDebounceMs: 60,
    getBadgeEl: () => badgeA,
    saveNow: async () => { saveCalls++; edA.markClean(); return true; }
  });
  const edB = win.fdDirtyRegistry.register({
    id: 'test:b',
    stage: '01',
    target: 'voice',
    localDebounceMs: 20,
    remoteDebounceMs: 5000,
    saveNow: async () => true
  });

  edA.markDirty('draft alpha');
  edB.markDirty('voice beta');

  const beforeUnloadCount = (winListeners.beforeunload || []).length;
  const evtDirty = { defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, returnValue: undefined };
  win.dispatchWinEvent('beforeunload', evtDirty);

  await new Promise(r => setTimeout(r, 35));
  const draftKeyA = sandbox.fdDraftKey('MAT-20261225-001', '02', 'spec.md');
  const draftAfterLocal = sandbox.readLocalDraft('MAT-20261225-001', '02', 'spec.md');
  const draftOtherMatter = sandbox.readLocalDraft('MAT-20261225-999', '02', 'spec.md');

  // Wait for edA remote autosave to complete
  await new Promise(r => setTimeout(r, 50));
  const draftAfterSave = sandbox.readLocalDraft('MAT-20261225-001', '02', 'spec.md');
  const badgeAfterSave = badgeA.textContent;

  // Discard edB and check beforeunload no longer blocks
  edB.discard();
  const evtClean = { defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, returnValue: undefined };
  win.dispatchWinEvent('beforeunload', evtClean);

  process.stdout.write(JSON.stringify({
    beforeUnloadCount,
    dirtyPrevented: evtDirty.defaultPrevented,
    dirtyReturnValue: evtDirty.returnValue,
    draftKeyHasMatter: draftKeyA.includes('MAT-20261225-001'),
    draftValue: draftAfterLocal ? draftAfterLocal.value : null,
    draftOtherMatter,
    saveCalls,
    draftAfterSave,
    badgeAfterSave,
    cleanPrevented: evtClean.defaultPrevented
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["beforeUnloadCount"] == 1
    assert out["dirtyPrevented"] is True
    assert out["dirtyReturnValue"] == ""
    assert out["draftKeyHasMatter"] is True
    assert out["draftValue"] == "draft alpha"
    assert out["draftOtherMatter"] is None
    assert out["saveCalls"] == 1
    assert out["draftAfterSave"] is None
    assert out["badgeAfterSave"] == "Saved"
    assert out["cleanPrevented"] is False


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage00_scope_autosave_empty_clear_and_draft_recovery() -> None:
    script = _HARNESS + """
(async () => {
  const posted = [];
  const fetchImpl = async (url, opts) => {
    if (url === '/api/state' && opts && opts.method === 'POST') {
      posted.push(JSON.parse(opts.body));
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261225-010' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, main } = createEnv('/stage_00_intake_router_canonical_json/code.html', fetchImpl);
  const panel = doc.createElement('section');
  panel.id = 'intake-panel-canonical';
  const pre = doc.createElement('pre');
  pre.id = 'intake-canonical-json';
  panel.appendChild(pre);
  main.appendChild(panel);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        set() {
          const ids = [
            ['span', 'fd-stage00-scope-status'],
            ['span', 'fd-stage00-nick-badge'],
            ['textarea', 'fd-stage00-scope'],
            ['button', 'fd-stage00-nick-btn']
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
  loadScript(sandbox, 'flightdeck-shell.js');

  sandbox.saveLocalOnly({ matter_id: 'MAT-20261225-010', intake_summary: 'Initial scope' });
  sandbox.mountStage00LiveIntake();

  const ta = doc.getElementById('fd-stage00-scope');
  const badge = doc.getElementById('fd-stage00-scope-status');

  // Clear the scope completely and blur -> MUST persist empty string to /api/state
  ta.value = '';
  ta.dispatch('input');
  const statusOnInput = badge.textContent;
  ta.dispatch('blur');
  await new Promise(r => setTimeout(r, 30));
  const statusAfterClearBlur = badge.textContent;

  // Simulate newer unsynced local draft on reload hydration
  sandbox.writeLocalDraft('MAT-20261225-010', '00', 'scope', 'Recovered offline scope draft');
  win.__fdHydrateStage00Scope({
    matter_id: 'MAT-20261225-010',
    intake_summary: 'Older server scope',
    updated_at: new Date(Date.now() - 60000).toISOString()
  });
  const restoredVal = ta.value;
  const box = doc.getElementById('fd-stage00-intake-box');
  const discardBtn = box.querySelector('.fd-draft-discard-btn');
  const hasBanner = Boolean(discardBtn);
  discardBtn.click();
  const afterDiscardVal = ta.value;
  const draftAfterDiscard = sandbox.readLocalDraft('MAT-20261225-010', '00', 'scope');

  process.stdout.write(JSON.stringify({
    posted,
    statusOnInput,
    statusAfterClearBlur,
    restoredVal,
    hasBanner,
    afterDiscardVal,
    draftAfterDiscard
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["statusOnInput"] == "Unsaved"
    assert out["statusAfterClearBlur"] == "Saved"
    assert len(out["posted"]) == 1
    assert out["posted"][0]["intake_summary"] == ""
    assert out["restoredVal"] == "Recovered offline scope draft"
    assert out["hasBanner"] is True
    assert out["afterDiscardVal"] == "Older server scope"
    assert out["draftAfterDiscard"] is None


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_discovery_and_voice_autosave_without_locking_gates() -> None:
    script = _HARNESS + """
(async () => {
  const postedStates = [];
  const fetchImpl = async (url, opts) => {
    if (url.startsWith('/api/state?')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          matter_id: 'MAT-20261225-020',
          updated_at: new Date(Date.now() - 60000).toISOString(),
          discovery_json: JSON.stringify({
            questions: [{ id: 'SPEC-01', question: 'Material?', answer: 'Walnut' }],
            voice_prompt: 'Ask about tolerances',
            notes: 'Server voice note'
          }),
          gates: { '01': 'OPEN' }
        })
      };
    }
    if (url === '/api/state' && opts && opts.method === 'POST') {
      postedStates.push(JSON.parse(opts.body));
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261225-020' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl);

  const ledger = doc.createElement('section');
  ledger.setAttribute('aria-label', 'Locked and Open Fact Ledger');
  const hdr = doc.createElement('header');
  const factRow = doc.createElement('div');
  factRow.className = 'fact-row';
  factRow.dataset.status = 'OPEN';
  ledger.appendChild(hdr);
  ledger.appendChild(factRow);
  main.appendChild(ledger);

  const voiceWrap = doc.createElement('div');
  const transcriptBox = doc.createElement('div');
  transcriptBox.id = 'voice-transcript-box';
  voiceWrap.appendChild(transcriptBox);
  main.appendChild(voiceWrap);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        set(html) {
          if (html.includes('fd-discovery-list')) {
            const ids = [
              ['div', 'fd-discovery-list'],
              ['textarea', 'fd-voice-prompt-box'],
              ['span', 'fd-s01-disc-status'],
              ['button', 'fd-s01-gen-btn'],
              ['button', 'fd-s01-copy-voice-btn'],
              ['button', 'fd-s01-lock-btn']
            ];
            ids.forEach(([t, id]) => {
              const c = id === 'fd-discovery-list' ? doc.createElement(t) : realCreate(t);
              c.id = id;
              el.appendChild(c);
              doc.registerId(c);
            });
          } else if (html.includes('fd-disc-answer')) {
            const inp = realCreate('input');
            inp.className = 'fd-disc-answer';
            inp.dataset.qid = 'SPEC-01';
            inp.dataset.question = 'Material?';
            const m = html.match(/value="([^"]*)"/);
            inp.value = m ? m[1] : '';
            el.appendChild(inp);
          } else if (html.includes('fd-voice-textarea')) {
            const badge = realCreate('span');
            badge.id = 'fd-s01-voice-status';
            const ta = realCreate('textarea');
            ta.id = 'fd-voice-textarea';
            el.appendChild(badge);
            el.appendChild(ta);
            doc.registerId(badge);
            doc.registerId(ta);
          }
        }
      });
    }
    return el;
  };

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  sandbox.saveLocalOnly({ matter_id: 'MAT-20261225-020' });
  // Pre-seed unsynced voice draft before mount to verify reload recovery
  sandbox.writeLocalDraft('MAT-20261225-020', '01', 'voice', 'Recovered voice call notes');

  sandbox.wireStageFooters();
  await new Promise(r => setTimeout(r, 30));

  // Verify voice draft restored
  const voiceTa = doc.getElementById('fd-voice-textarea');
  const restoredVoice = voiceTa.value;

  // Edit discovery answer and flush save
  const discInput = doc.querySelector('.fd-disc-answer');
  discInput.value = '6061-T6 Aluminum';
  discInput.dispatch('input');
  await win.__fdStage01DiscTracker.flushSave();

  // Edit voice textarea and flush save
  voiceTa.value = 'Updated client call notes ±0.10mm';
  voiceTa.dispatch('input');
  await win.__fdStage01VoiceTracker.flushSave();

  process.stdout.write(JSON.stringify({
    restoredVoice,
    postedStates,
    factRowStatus: factRow.dataset.status,
    discBadge: doc.getElementById('fd-s01-disc-status').textContent,
    voiceBadge: doc.getElementById('fd-s01-voice-status').textContent,
    discDraftAfterSave: sandbox.readLocalDraft('MAT-20261225-020', '01', 'discovery'),
    voiceDraftAfterSave: sandbox.readLocalDraft('MAT-20261225-020', '01', 'voice')
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["restoredVoice"] == "Recovered voice call notes"
    assert out["factRowStatus"] == "OPEN"
    assert out["discBadge"] == "Saved"
    assert out["voiceBadge"] == "Saved"
    assert out["discDraftAfterSave"] is None
    assert out["voiceDraftAfterSave"] is None
    assert len(out["postedStates"]) == 2
    # Neither autosave may flip gate 01
    for payload in out["postedStates"]:
        assert "gates" not in payload
        assert "discovery_json" in payload
    assert out["postedStates"][0]["discovery_json"]["questions"][0]["answer"] == "6061-T6 Aluminum"
    assert out["postedStates"][1]["discovery_json"]["notes"] == "Updated client call notes ±0.10mm"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage02_autosave_extension_guard_and_file_switch_modal() -> None:
    script = _HARNESS + """
(async () => {
  const savedCalls = [];
  const files = [
    { name: 'spec.md', bytes: 20, scope: 'workspace', editable: true, updated_at: new Date(Date.now() - 60000).toISOString() },
    { name: 'bom.csv', bytes: 18, scope: 'workspace', editable: true, updated_at: new Date(Date.now() - 60000).toISOString() },
    { name: 'script.py', bytes: 15, scope: 'workspace', editable: true, updated_at: new Date(Date.now() - 60000).toISOString() }
  ];
  const fileContents = {
    'spec.md': '# Original Spec',
    'bom.csv': 'item,qty\\nscrew,4',
    'script.py': 'print(1)'
  };

  const fetchImpl = async (url, opts) => {
    if (url.startsWith('/api/stage02/files')) {
      return { ok: true, status: 200, text: async () => JSON.stringify({ host_folder: 'C:\\\\data', files }) };
    }
    if (url.startsWith('/api/stage02/file?')) {
      const m = url.match(/name=([^&]+)/);
      const name = decodeURIComponent(m[1]);
      return { ok: true, status: 200, json: async () => ({ name, content: fileContents[name] || '' }) };
    }
    if (url === '/api/stage02/save') {
      const body = JSON.parse(opts.body);
      savedCalls.push(body);
      fileContents[body.name] = body.content;
      return { ok: true, status: 200, text: async () => JSON.stringify({ saved: body.name, bytes: body.content.length, files }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, main } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  const telemetry = doc.createElement('section');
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
            ['div', 'fd-stage02-draft-host'],
            ['textarea', 'fd-stage02-editor'],
            ['span', 'fd-s02-editor-name'],
            ['span', 'fd-s02-save-status'],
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
          const map = {};
          ids.forEach(([t, id]) => {
            const c = realCreate(t);
            c.id = id;
            map[id] = c;
            doc.registerId(c);
          });
          map['fd-stage02-draft-host'].appendChild(map['fd-stage02-editor']);
          Object.keys(map).forEach(k => {
            if (k !== 'fd-stage02-editor') el.appendChild(map[k]);
          });
        }
      });
    }
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        set(html) {
          if (html.includes('fd-open-file')) {
            const btn = realCreate('button');
            btn.className = 'fd-open-file';
            el.appendChild(btn);
          }
        }
      });
    }
    return el;
  };

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stage02.js');

  sandbox.saveLocalOnly({ matter_id: 'MAT-20261225-030' });
  sandbox.mountStage02DeliverableWorkbench();
  await new Promise(r => setTimeout(r, 30));

  const editor = doc.getElementById('fd-stage02-editor');
  const badge = doc.getElementById('fd-s02-save-status');
  const openBtns = doc.getElementById('fd-s02-file-list').querySelectorAll('.fd-open-file');

  // Edit spec.md
  editor.value = '# Modified Spec Content';
  editor.dispatch('input');
  const statusDirty = badge.textContent;

  // Click bom.csv while dirty -> modal MUST open and editor value MUST NOT be overwritten
  openBtns[1].click();
  const modalBackdrop = doc.getElementById('fd-unsaved-modal-backdrop');
  const modalOpenOnClick = Boolean(modalBackdrop && !modalBackdrop.hidden);
  const editorPreserved = editor.value === '# Modified Spec Content';

  // Click Cancel -> stays on spec.md
  doc.getElementById('fd-unsaved-cancel-btn').click();
  const modalClosedAfterCancel = modalBackdrop.hidden;
  const stillOnSpecAfterCancel = editor.value === '# Modified Spec Content';

  // Click bom.csv again -> click Save and Switch -> saves spec.md then loads bom.csv
  openBtns[1].click();
  doc.getElementById('fd-unsaved-save-btn').click();
  await new Promise(r => setTimeout(r, 35));
  const afterSaveAndSwitchEditor = editor.value;
  const savedFileNames = savedCalls.map(c => c.name);

  // Switch to script.py (disallowed for /api/stage02/save) and verify autosave skips remote POST
  openBtns[2].click();
  await new Promise(r => setTimeout(r, 25));
  editor.value = 'print(2)';
  editor.dispatch('input');
  const pyAutosaveResult = await win.fdDirtyRegistry.flushAllDirty('MAT-20261225-030');

  process.stdout.write(JSON.stringify({
    statusDirty,
    modalOpenOnClick,
    editorPreserved,
    modalClosedAfterCancel,
    stillOnSpecAfterCancel,
    afterSaveAndSwitchEditor,
    savedFileNames,
    pyAutosaveResult,
    totalSavesAfterPy: savedCalls.length
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["statusDirty"] == "Unsaved"
    assert out["modalOpenOnClick"] is True
    assert out["editorPreserved"] is True
    assert out["modalClosedAfterCancel"] is True
    assert out["stillOnSpecAfterCancel"] is True
    assert out["afterSaveAndSwitchEditor"] == "item,qty\nscrew,4"
    assert out["savedFileNames"] == ["spec.md"]
    assert out["pyAutosaveResult"] is False
    assert out["totalSavesAfterPy"] == 1


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_switch_matter_prompts_when_dirty_and_isolates_drafts_by_matter_id() -> None:
    script = _HARNESS + """
(async () => {
  const fetchImpl = async (url) => {
    if (url.startsWith('/api/matters')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          total_count: 2,
          filtered_count: 2,
          matters: [
            { matter_id: 'MAT-20261225-040', nickname: 'Matter A', entity: 'SpatialOps', isolated: true, selectedStage: '02' },
            { matter_id: 'MAT-20261225-041', nickname: 'Matter B', entity: 'SLCreations', isolated: true, selectedStage: '00' }
          ]
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, body } = createEnv('/stage_02_build_doc_executor_02b/code.html', fetchImpl);
  const header = doc.createElement('header');
  const matterRow = doc.createElement('div');
  const pillBox = doc.createElement('div');
  const matterSpan = doc.createElement('span');
  matterSpan.id = 'active-matter-id';
  matterSpan.textContent = 'MAT-20261225-040';
  pillBox.appendChild(matterSpan);
  matterRow.appendChild(pillBox);
  header.appendChild(matterRow);
  body.appendChild(header);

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

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  sandbox.saveLocalOnly({ matter_id: 'MAT-20261225-040' });
  sandbox.wireMatterSwitcher();

  // Register a dirty editor on Matter A
  const tracker = win.fdDirtyRegistry.register({
    id: 'stage02:editor',
    stage: '02',
    target: 'spec.md',
    localDebounceMs: 10,
    remoteDebounceMs: 10000,
    saveNow: async () => { tracker.markClean(); return true; }
  });
  tracker.markDirty('Secret Matter A draft');
  await new Promise(r => setTimeout(r, 25));

  // Open portfolio drawer and click Matter B
  win.openMatterPortfolioDrawer({});
  await new Promise(r => setTimeout(r, 25));
  const rows = doc.getElementById('fd-portfolio-list').querySelectorAll('.fd-portfolio-row');
  rows[1].click();

  const modalBackdrop = doc.getElementById('fd-unsaved-modal-backdrop');
  const modalPrompted = Boolean(modalBackdrop && !modalBackdrop.hidden);
  const stillOnMatterA = sandbox.activeMatterId() === 'MAT-20261225-040';

  // Discard and Switch -> switches to Matter B and clears Matter A draft
  doc.getElementById('fd-unsaved-discard-btn').click();
  const switchedToMatterB = sandbox.activeMatterId() === 'MAT-20261225-041';
  const matterADraftAfterDiscard = sandbox.readLocalDraft('MAT-20261225-040', '02', 'spec.md');
  const matterBDraft = sandbox.readLocalDraft('MAT-20261225-041', '02', 'spec.md');

  process.stdout.write(JSON.stringify({
    modalPrompted,
    stillOnMatterA,
    switchedToMatterB,
    matterADraftAfterDiscard,
    matterBDraft
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["modalPrompted"] is True
    assert out["stillOnMatterA"] is True
    assert out["switchedToMatterB"] is True
    assert out["matterADraftAfterDiscard"] is None
    assert out["matterBDraft"] is None


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_discovery_typing_debounces_through_disctracker_and_preserves_voice_notes() -> None:
    script = _HARNESS + """
(async () => {
  const existingVoiceNote = 'Client requested anodized 6061-T6 with ±0.05mm bore tolerance';
  const postedStates = [];
  let postCountDuringTyping = 0;
  let inTypingPhase = false;
  let inInputHandler = false;
  let syncLocalStorageWritesDuringInput = 0;
  let stepperRefreshesDuringTyping = 0;
  let lifecycleRefreshesDuringTyping = 0;

  const fetchImpl = async (url, opts) => {
    if (url.startsWith('/api/state?')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          matter_id: 'MAT-20261225-050',
          updated_at: new Date(Date.now() - 60000).toISOString(),
          discovery_json: JSON.stringify({
            questions: [{ id: 'SPEC-01', question: 'Material?', answer: '' }],
            voice_prompt: 'Ask about tolerances',
            notes: existingVoiceNote
          }),
          gates: { '01': 'OPEN' }
        })
      };
    }
    if (url === '/api/state' && opts && opts.method === 'POST') {
      if (inTypingPhase) postCountDuringTyping++;
      postedStates.push(JSON.parse(opts.body));
      // Simulate 50ms network RTT
      await new Promise(r => setTimeout(r, 50));
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261225-050' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl);

  const origSetItem = win.localStorage.setItem;
  win.localStorage.setItem = (k, v) => {
    if (inInputHandler) syncLocalStorageWritesDuringInput++;
    return origSetItem(k, v);
  };

  sandbox.refreshStepperVisuals = () => {
    if (inTypingPhase) stepperRefreshesDuringTyping++;
  };
  win.__fdRefreshLifecycleBar = () => {
    if (inTypingPhase) lifecycleRefreshesDuringTyping++;
  };

  const ledger = doc.createElement('section');
  ledger.setAttribute('aria-label', 'Locked and Open Fact Ledger');
  const hdr = doc.createElement('header');
  ledger.appendChild(hdr);
  main.appendChild(ledger);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        set(html) {
          if (html.includes('fd-discovery-list')) {
            const ids = [
              ['div', 'fd-discovery-list'],
              ['textarea', 'fd-voice-prompt-box'],
              ['span', 'fd-s01-disc-status'],
              ['button', 'fd-s01-gen-btn'],
              ['button', 'fd-s01-copy-voice-btn'],
              ['button', 'fd-s01-lock-btn']
            ];
            ids.forEach(([t, id]) => {
              const c = id === 'fd-discovery-list' ? doc.createElement(t) : realCreate(t);
              c.id = id;
              el.appendChild(c);
              doc.registerId(c);
            });
          } else if (html.includes('fd-disc-answer')) {
            const inp = realCreate('input');
            inp.className = 'fd-disc-answer';
            inp.dataset.qid = 'SPEC-01';
            inp.dataset.question = 'Material?';
            const m = html.match(/value="([^"]*)"/);
            inp.value = m ? m[1] : '';
            el.appendChild(inp);
          }
        }
      });
    }
    return el;
  };

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');

  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261225-050',
    discovery_json: JSON.stringify({
      questions: [{ id: 'SPEC-01', question: 'Material?', answer: '' }],
      voice_prompt: 'Ask about tolerances',
      notes: existingVoiceNote
    })
  });

  sandbox.mountStage01DiscoveryWorkbench();
  await new Promise(r => setTimeout(r, 30));

  const discInput = doc.querySelector('.fd-disc-answer');
  const typedText = '6061-T6 Aluminum Bar';

  inTypingPhase = true;
  for (let i = 1; i <= 20; i++) {
    discInput.value = typedText.slice(0, i);
    inInputHandler = true;
    discInput.dispatch('input');
    inInputHandler = false;
    if (i < 20) {
      await new Promise(r => setTimeout(r, 60));
    }
  }
  const postsRightAfterTyping = postedStates.length;
  inTypingPhase = false;

  // Wait 1750ms for 1500ms remote debounce + 50ms RTT to settle
  await new Promise(r => setTimeout(r, 1750));

  const parsedPayloads = postedStates.map(p => {
    const dj = typeof p.discovery_json === 'string' ? JSON.parse(p.discovery_json) : p.discovery_json;
    return dj;
  });

  process.stdout.write(JSON.stringify({
    postCountDuringTyping,
    postsRightAfterTyping,
    totalPostsAfterSettle: postedStates.length,
    syncLocalStorageWritesDuringInput,
    stepperRefreshesDuringTyping,
    lifecycleRefreshesDuringTyping,
    notesInPayloads: parsedPayloads.map(d => d.notes),
    finalAnswer: parsedPayloads[0] && parsedPayloads[0].questions[0] ? parsedPayloads[0].questions[0].answer : null,
    existingVoiceNote
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["postCountDuringTyping"] == 0
    assert out["postsRightAfterTyping"] == 0
    assert out["totalPostsAfterSettle"] == 1
    assert out["syncLocalStorageWritesDuringInput"] == 0
    assert out["stepperRefreshesDuringTyping"] == 0
    assert out["lifecycleRefreshesDuringTyping"] == 0
    assert out["finalAnswer"] == "6061-T6 Aluminum Bar"
    assert out["notesInPayloads"] == [out["existingVoiceNote"]]
    assert "" not in out["notesInPayloads"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_discovery_focusout_flushes_immediately_and_cancels_timer() -> None:
    script = _HARNESS + """
(async () => {
  const existingVoiceNote = 'Preserve voice notes on focusout flush';
  const postedStates = [];
  const fetchImpl = async (url, opts) => {
    if (url.startsWith('/api/state?')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          matter_id: 'MAT-20261225-051',
          updated_at: new Date(Date.now() - 60000).toISOString(),
          discovery_json: JSON.stringify({
            questions: [{ id: 'SPEC-01', question: 'Material?', answer: '' }],
            voice_prompt: 'Ask about finish',
            notes: existingVoiceNote
          }),
          gates: { '01': 'OPEN' }
        })
      };
    }
    if (url === '/api/state' && opts && opts.method === 'POST') {
      postedStates.push(JSON.parse(opts.body));
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261225-051' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl);

  const ledger = doc.createElement('section');
  ledger.setAttribute('aria-label', 'Locked and Open Fact Ledger');
  ledger.appendChild(doc.createElement('header'));
  main.appendChild(ledger);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        set(html) {
          if (html.includes('fd-discovery-list')) {
            const ids = [
              ['div', 'fd-discovery-list'],
              ['textarea', 'fd-voice-prompt-box'],
              ['span', 'fd-s01-disc-status'],
              ['button', 'fd-s01-gen-btn'],
              ['button', 'fd-s01-copy-voice-btn'],
              ['button', 'fd-s01-lock-btn']
            ];
            ids.forEach(([t, id]) => {
              const c = id === 'fd-discovery-list' ? doc.createElement(t) : realCreate(t);
              c.id = id;
              el.appendChild(c);
              doc.registerId(c);
            });
          } else if (html.includes('fd-disc-answer')) {
            const inp = realCreate('input');
            inp.className = 'fd-disc-answer';
            inp.dataset.qid = 'SPEC-01';
            inp.dataset.question = 'Material?';
            const m = html.match(/value="([^"]*)"/);
            inp.value = m ? m[1] : '';
            el.appendChild(inp);
          }
        }
      });
    }
    return el;
  };

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-stages.js');

  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261225-051',
    discovery_json: JSON.stringify({
      questions: [{ id: 'SPEC-01', question: 'Material?', answer: '' }],
      voice_prompt: 'Ask about finish',
      notes: existingVoiceNote
    })
  });

  sandbox.mountStage01DiscoveryWorkbench();
  await new Promise(r => setTimeout(r, 30));

  const discInput = doc.querySelector('.fd-disc-answer');
  discInput.value = 'Bead-blasted 304 SS';
  discInput.dispatch('input');
  const postsBeforeFocusout = postedStates.length;

  // Dispatch focusout immediately without waiting 1500ms
  discInput.dispatch('focusout');
  await new Promise(r => setTimeout(r, 40));
  const postsImmediatelyAfterFocusout = postedStates.length;

  // Wait past the 1500ms remote debounce window to ensure no duplicate trailing write fires
  await new Promise(r => setTimeout(r, 1750));
  const postsAfterDebounceWindow = postedStates.length;

  const firstPayload = postedStates[0]
    ? (typeof postedStates[0].discovery_json === 'string' ? JSON.parse(postedStates[0].discovery_json) : postedStates[0].discovery_json)
    : null;

  process.stdout.write(JSON.stringify({
    postsBeforeFocusout,
    postsImmediatelyAfterFocusout,
    postsAfterDebounceWindow,
    flushedAnswer: firstPayload && firstPayload.questions[0] ? firstPayload.questions[0].answer : null,
    flushedNotes: firstPayload ? firstPayload.notes : null,
    existingVoiceNote
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["postsBeforeFocusout"] == 0
    assert out["postsImmediatelyAfterFocusout"] == 1
    assert out["postsAfterDebounceWindow"] == 1
    assert out["flushedAnswer"] == "Bead-blasted 304 SS"
    assert out["flushedNotes"] == out["existingVoiceNote"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_discovery_focusout_fallback_without_disctracker() -> None:
    script = _HARNESS + """
(async () => {
  const existingVoiceNote = 'Voice note preserved in fallback focusout save';
  const postedStates = [];
  const fetchImpl = async (url, opts) => {
    if (url.startsWith('/api/state?')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          matter_id: 'MAT-20261225-052',
          updated_at: new Date(Date.now() - 60000).toISOString(),
          discovery_json: JSON.stringify({
            questions: [{ id: 'SPEC-01', question: 'Material?', answer: '' }],
            voice_prompt: 'Ask about tolerance',
            notes: existingVoiceNote
          }),
          gates: { '01': 'OPEN' }
        })
      };
    }
    if (url === '/api/state' && opts && opts.method === 'POST') {
      postedStates.push(JSON.parse(opts.body));
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261225-052' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, win, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl);

  const ledger = doc.createElement('section');
  ledger.setAttribute('aria-label', 'Locked and Open Fact Ledger');
  ledger.appendChild(doc.createElement('header'));
  main.appendChild(ledger);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {
    const el = realCreate(tag);
    if (tag === 'div') {
      Object.defineProperty(el, 'innerHTML', {
        set(html) {
          if (html.includes('fd-discovery-list')) {
            const ids = [
              ['div', 'fd-discovery-list'],
              ['textarea', 'fd-voice-prompt-box'],
              ['span', 'fd-s01-disc-status'],
              ['button', 'fd-s01-gen-btn'],
              ['button', 'fd-s01-copy-voice-btn'],
              ['button', 'fd-s01-lock-btn']
            ];
            ids.forEach(([t, id]) => {
              const c = id === 'fd-discovery-list' ? doc.createElement(t) : realCreate(t);
              c.id = id;
              el.appendChild(c);
              doc.registerId(c);
            });
          } else if (html.includes('fd-disc-answer')) {
            const inp = realCreate('input');
            inp.className = 'fd-disc-answer';
            inp.dataset.qid = 'SPEC-01';
            inp.dataset.question = 'Material?';
            const m = html.match(/value="([^"]*)"/);
            inp.value = m ? m[1] : '';
            el.appendChild(inp);
          }
        }
      });
    }
    return el;
  };

  loadScript(sandbox, 'flightdeck-core.js');
  // Simulate fdDirtyRegistry unavailable
  win.fdDirtyRegistry = null;
  loadScript(sandbox, 'flightdeck-stages.js');

  sandbox.saveLocalOnly({
    matter_id: 'MAT-20261225-052',
    discovery_json: JSON.stringify({
      questions: [{ id: 'SPEC-01', question: 'Material?', answer: '' }],
      voice_prompt: 'Ask about tolerance',
      notes: existingVoiceNote
    })
  });

  sandbox.mountStage01DiscoveryWorkbench();
  await new Promise(r => setTimeout(r, 30));

  const discInput = doc.querySelector('.fd-disc-answer');
  discInput.value = 'Ti-6Al-4V';
  discInput.dispatch('input');
  await new Promise(r => setTimeout(r, 20));
  const postsAfterInput = postedStates.length;

  discInput.dispatch('focusout');
  await new Promise(r => setTimeout(r, 40));
  const postsAfterFocusout = postedStates.length;

  const payload = postedStates[0]
    ? (typeof postedStates[0].discovery_json === 'string' ? JSON.parse(postedStates[0].discovery_json) : postedStates[0].discovery_json)
    : null;

  process.stdout.write(JSON.stringify({
    discTrackerIsNull: win.__fdStage01DiscTracker === null,
    postsAfterInput,
    postsAfterFocusout,
    savedAnswer: payload && payload.questions[0] ? payload.questions[0].answer : null,
    savedNotes: payload ? payload.notes : null,
    existingVoiceNote
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["discTrackerIsNull"] is True
    assert out["postsAfterInput"] == 0
    assert out["postsAfterFocusout"] == 1
    assert out["savedAnswer"] == "Ti-6Al-4V"
    assert out["savedNotes"] == out["existingVoiceNote"]
