"""Node VM verification tests for in-flight read deduplication, rail inspector caching,
Stage 01 boot coordination, and mutation/matter/tenant cache invalidation."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
PIPELINE_HTML = DASHBOARD_DIR / "pipeline.html"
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


_VM_HARNESS = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};
const PIPELINE_HTML = {json.dumps(str(PIPELINE_HTML))};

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
    href: '',
    src: '',
    title: '',
    type: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    style: {{ setProperty() {{}} }},
    children: [],
    options: [],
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
    remove() {{
      if (this.parentElement) {{
        const idx = this.parentElement.children.indexOf(this);
        if (idx >= 0) this.parentElement.children.splice(idx, 1);
      }}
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
    set(v) {{
      _innerHTML = String(v);
      this.children = [];
      const re = /<([a-z0-9]+)([^>]*)>/gi;
      let m;
      while ((m = re.exec(_innerHTML)) !== null) {{
        const tagName = m[1];
        const attrsStr = m[2] || '';
        const idMatch = attrsStr.match(/\\bid="([^"]+)"/);
        if (idMatch) {{
          const child = createElement(tagName);
          child.id = idMatch[1];
          const clsMatch = attrsStr.match(/\\bclass="([^"]+)"/);
          if (clsMatch) child.className = clsMatch[1];
          this.appendChild(child);
        }}
      }}
    }}
  }});
  return el;
}}

function matchesSimpleSel(el, sel) {{
  if (!el) return false;
  sel = sel.trim();
  if (!sel) return false;
  // Support tag[attr="val"], .cls[attr], tag.cls, #id, .cls, [attr]
  let rest = sel;
  const attrChecks = [];
  rest = rest.replace(/\\[([^\\]=]+)(?:="([^"]*)")?\\]/g, (_, k, v) => {{
    attrChecks.push([k.trim(), v]);
    return '';
  }});
  const parts = rest.match(/([#.]?[^#.]+)/g) || [];
  for (const p of parts) {{
    if (p.startsWith('#')) {{
      if (el.id !== p.slice(1)) return false;
    }} else if (p.startsWith('.')) {{
      if (!el.classList.contains(p.slice(1))) return false;
    }} else if (p) {{
      if (el.tagName !== p.toUpperCase()) return false;
    }}
  }}
  for (const [k, v] of attrChecks) {{
    let actual;
    if (k.startsWith('data-')) {{
      const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      actual = el.dataset && el.dataset[camel] !== undefined ? String(el.dataset[camel]) : el.getAttribute(k);
    }} else {{
      actual = el.getAttribute(k);
    }}
    if (v === undefined) {{
      if (actual === null || actual === undefined) return false;
    }} else {{
      if (actual !== v) return false;
    }}
  }}
  return true;
}}

function matchesSel(el, sel) {{
  if (sel.includes(',')) {{
    return sel.split(',').some(s => matchesSel(el, s.trim()));
  }}
  const tokens = [];
  let curTok = '';
  let inBracket = 0;
  for (let i = 0; i < sel.length; i++) {{
    const ch = sel[i];
    if (ch === '[') inBracket++;
    else if (ch === ']') inBracket = Math.max(0, inBracket - 1);
    if (/\\s/.test(ch) && inBracket === 0) {{
      if (curTok) {{ tokens.push(curTok); curTok = ''; }}
    }} else {{
      curTok += ch;
    }}
  }}
  if (curTok) tokens.push(curTok);
  if (tokens.length === 1) return matchesSimpleSel(el, tokens[0]);
  if (!matchesSimpleSel(el, tokens[tokens.length - 1])) return false;
  let cur = el.parentElement;
  let ti = tokens.length - 2;
  while (cur && ti >= 0) {{
    if (matchesSimpleSel(cur, tokens[ti])) ti--;
    cur = cur.parentElement;
  }}
  return ti < 0;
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

function createEnv(pathname, fetchImpl, options) {{
  const opts = options || {{}};
  const storage = Object.assign({{}}, opts.storage || {{}});
  const body = createElement('body');
  const header = createElement('header');
  const leftGroup = createElement('div');
  const rightGroup = createElement('div');
  const matterPillWrap = createElement('div');
  const matterPill = createElement('span');
  matterPill.id = 'active-matter-id';
  matterPill.textContent = 'MAT-20261216-001';
  matterPillWrap.appendChild(matterPill);
  leftGroup.appendChild(matterPillWrap);
  header.appendChild(leftGroup);
  header.appendChild(rightGroup);
  body.appendChild(header);

  const main = createElement('main');
  body.appendChild(main);

  const byId = {{}};
  const doc = {{
    readyState: 'complete',
    activeElement: null,
    documentElement: {{ dataset: {{}} }},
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
  const winListeners = {{}};
  const nav = {{ onLine: opts.onLine !== undefined ? opts.onLine : true }};
  const searchStr = opts.search !== undefined ? opts.search : '?matter_id=MAT-20261216-001';
  const win = {{
    navigator: nav,
    location: {{
      pathname: pathname || '/pipeline.html',
      search: searchStr,
      hash: '',
      href: 'http://localhost' + (pathname || '/pipeline.html') + searchStr
    }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    history: {{ replaceState() {{}} }},
    matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
    addEventListener(evt, fn) {{
      if (!winListeners[evt]) winListeners[evt] = [];
      winListeners[evt].push(fn);
    }},
    dispatchEvent(evt, eventObj) {{
      const fns = winListeners[evt] || [];
      fns.forEach(fn => fn(eventObj || {{}}));
    }},
    setInterval: () => 1,
    clearInterval: () => {{}},
    prompt: () => null,
    confirm: () => true
  }};
  const sandbox = {{
    window: win,
    navigator: nav,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {{}},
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
    decodeURIComponent,
    URLSearchParams
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, main, body, header, storage }};
}}

function loadScript(sandbox, name) {{
  const code = fs.readFileSync(ASSETS + '/' + name, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: name }});
}}

function extractPipelineInlineScript() {{
  const html = fs.readFileSync(PIPELINE_HTML, 'utf8');
  const m = html.match(/<script>([\\s\\S]*?function selectStage[\\s\\S]*?)<\\/script>/);
  if (!m) throw new Error('Could not find inline selectStage script in pipeline.html');
  return m[1];
}}

function setupPipelineDOM(doc, main) {{
  const rail = createElement('section');
  rail.id = 'pipeline-rail';
  main.appendChild(rail);

  const stages = ['00', '01', '01b', '03-m1', '02', '02b', '02c', '03-m2', '04', '05'];
  const triggers = {{}};
  stages.forEach((stg) => {{
    const card = createElement('article');
    card.className = 'stage-card';
    card.dataset.stage = stg;
    const h = createElement('header');
    const trigger = createElement('button');
    trigger.className = 'stage-select-trigger';
    trigger.dataset.stage = stg;
    trigger.textContent = 'Stage ' + stg;
    h.appendChild(trigger);
    card.appendChild(h);
    rail.appendChild(card);
    triggers[stg] = trigger;
  }});

  const aside = createElement('aside');
  aside.setAttribute('aria-label', 'Stage Inspector Drawer');
  const ids = [
    ['span', 'drawer-stage-code'],
    ['h2', 'drawer-stage-title'],
    ['span', 'drawer-status-pill'],
    ['div', 'drawer-warning-banner'],
    ['span', 'drawer-warning-text'],
    ['pre', 'drawer-json-content'],
    ['div', 'panel-checklist'],
    ['div', 'panel-artifacts'],
    ['div', 'panel-logs']
  ];
  ids.forEach(([tag, id]) => {{
    const el = createElement(tag);
    el.id = id;
    aside.appendChild(el);
    doc.registerId(el);
  }});
  const approveBtn = createElement('button');
  approveBtn.setAttribute('data-component-id', 'button-primary');
  const approveSpan = createElement('span');
  approveSpan.textContent = 'Approve Gate';
  approveBtn.appendChild(approveSpan);
  aside.appendChild(approveBtn);

  const holdBtn = createElement('button');
  holdBtn.setAttribute('data-component-id', 'button-secondary');
  holdBtn.textContent = 'Hold / Risk Flag';
  aside.appendChild(holdBtn);

  main.appendChild(aside);
  return {{ triggers, approveBtn, holdBtn }};
}}

function setupStage01DOM(doc, main) {{
  const ledger = createElement('section');
  ledger.setAttribute('aria-label', 'Locked and Open Fact Ledger');
  main.appendChild(ledger);

  const realCreate = doc.createElement;
  doc.createElement = function(tag) {{
    const el = realCreate(tag);
    if (tag === 'div') {{
      const origDesc = Object.getOwnPropertyDescriptor(el, 'innerHTML');
      Object.defineProperty(el, 'innerHTML', {{
        configurable: true,
        get() {{ return origDesc.get.call(this); }},
        set(v) {{
          origDesc.set.call(this, v);
          if (String(v).includes('fd-s01-gen-btn')) {{
            [
              ['button', 'fd-s01-gen-btn'],
              ['button', 'fd-s01-copy-voice-btn'],
              ['div', 'fd-s01-draft-banner'],
              ['span', 'fd-s01-draft-msg'],
              ['button', 'fd-s01-draft-restore'],
              ['button', 'fd-s01-draft-discard'],
              ['div', 'fd-discovery-list'],
              ['textarea', 'fd-voice-prompt-box'],
              ['button', 'fd-s01-save-answers-btn'],
              ['button', 'fd-s01-lock-facts-btn']
            ].forEach(([t, id]) => {{
              const child = realCreate(t);
              child.id = id;
              el.appendChild(child);
              doc.registerId(child);
            }});
          }}
        }}
      }});
    }}
    return el;
  }};
}}
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_pipeline_boot_and_five_stage_clicks_emit_single_read_per_endpoint() -> None:
    script = _VM_HARNESS + """
(async () => {
  const requests = [];
  const fetchImpl = async (url, opts) => {
    const method = (opts && opts.method ? String(opts.method) : 'GET').toUpperCase();
    requests.push({ method, url });
    await new Promise(r => setTimeout(r, 5));
    if (method === 'GET' && url.startsWith('/api/state')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          matter_id: 'MAT-20261216-001',
          entity: 'SpatialOps',
          isolated: true,
          selectedStage: '03-m1',
          updated_at: '2026-12-26T10:00:00Z',
          gates: { '00': 'CLEARED', '01': 'SPECS_LOCKED', '03-m1': 'UNAPPROVED' }
        })
      };
    }
    if (method === 'GET' && url.startsWith('/api/stage02/files')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          files: [{ name: 'MAT-20261216-001_Spec_v1.1.md', bytes: 256, scope: 'spec' }]
        })
      };
    }
    if (method === 'GET' && url.startsWith('/api/events')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          events: [{ ts: '2026-12-26T10:00:00Z', actor: 'operator', msg: 'Stage 00 locked' }]
        })
      };
    }
    if (method === 'POST' && url === '/api/state') {
      const body = opts && opts.body ? JSON.parse(opts.body) : {};
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          matter_id: body.matter_id || 'MAT-20261216-001',
          selectedStage: body.selectedStage || '03-m1',
          updated_at: '2026-12-26T10:01:00Z'
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, main } = createEnv('/pipeline.html', fetchImpl);
  const { triggers } = setupPipelineDOM(doc, main);

  // Run pipeline.html inline script (defines window.selectStage & trigger click listeners)
  vm.runInContext(extractPipelineInlineScript(), sandbox, { filename: 'pipeline.html' });

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  await new Promise(r => setTimeout(r, 40));

  // Click 5 stage cards for the same matter
  const clickSequence = ['00', '01', '03-m1', '02', '04'];
  for (const stg of clickSequence) {
    triggers[stg].click();
    await new Promise(r => setTimeout(r, 15));
  }
  await new Promise(r => setTimeout(r, 40));

  const getState = requests.filter(r => r.method === 'GET' && r.url.startsWith('/api/state'));
  const getFiles = requests.filter(r => r.method === 'GET' && r.url.startsWith('/api/stage02/files'));
  const getEvents = requests.filter(r => r.method === 'GET' && r.url.startsWith('/api/events'));

  process.stdout.write(JSON.stringify({
    getStateCount: getState.length,
    getFilesCount: getFiles.length,
    getEventsCount: getEvents.length,
    drawerStageCode: doc.getElementById('drawer-stage-code').textContent,
    allRequests: requests
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["getStateCount"] == 1, f"Expected 1 GET /api/state, got {out}"
    assert out["getFilesCount"] == 1, f"Expected 1 GET /api/stage02/files, got {out}"
    assert out["getEventsCount"] == 1, f"Expected 1 GET /api/events, got {out}"
    assert out["drawerStageCode"] == "04"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_clean_boot_emits_single_get_state() -> None:
    script = _VM_HARNESS + """
(async () => {
  const requests = [];
  const fetchImpl = async (url, opts) => {
    const method = (opts && opts.method ? String(opts.method) : 'GET').toUpperCase();
    requests.push({ method, url });
    await new Promise(r => setTimeout(r, 5));
    if (method === 'GET' && url.startsWith('/api/state')) {
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          matter_id: 'MAT-20261216-001',
          entity: 'SpatialOps',
          isolated: true,
          selectedStage: '01',
          updated_at: '2026-12-26T10:00:00Z',
          discovery_json: JSON.stringify({
            questions: [{ id: 'q1', prompt: 'What is the target load?', answer: '50 kg' }],
            voice_prompt: 'Ask about load',
            notes: ''
          }),
          gates: { '00': 'CLEARED', '01': 'PENDING' }
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl);
  setupStage01DOM(doc, main);

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  await new Promise(r => setTimeout(r, 40));

  const getState = requests.filter(r => r.method === 'GET' && r.url.startsWith('/api/state'));
  const local = sandbox.loadState();

  process.stdout.write(JSON.stringify({
    getStateCount: getState.length,
    hydratedDiscovery: Boolean(local.discovery_json && local.discovery_json.includes('target load')),
    allRequests: requests
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["getStateCount"] == 1, f"Expected 1 GET /api/state on Stage 01 clean boot, got {out}"
    assert out["hydratedDiscovery"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_pending_outbox_boot_shares_single_post_flush_get_state() -> None:
    script = _VM_HARNESS + """
(async () => {
  async function runBoot(serverUpdatedAt) {
    const seq = [];
    const fetchImpl = async (url, opts) => {
      const method = (opts && opts.method ? String(opts.method) : 'GET').toUpperCase();
      if (url.startsWith('/api/state')) {
        seq.push(method + ' /api/state');
      }
      await new Promise(r => setTimeout(r, 5));
      if (method === 'GET' && url.startsWith('/api/state')) {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: 'MAT-20261216-001',
            entity: 'SpatialOps',
            isolated: true,
            selectedStage: '01',
            intake_summary: 'Synced summary',
            updated_at: serverUpdatedAt,
            discovery_json: JSON.stringify({ questions: [{ id: 'q1', prompt: 'Q1', answer: 'A1' }] }),
            gates: { '00': 'CLEARED', '01': 'PENDING' }
          })
        };
      }
      if (method === 'POST' && url === '/api/state') {
        const body = opts && opts.body ? JSON.parse(opts.body) : {};
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({
            matter_id: body.matter_id || 'MAT-20261216-001',
            intake_summary: body.intake_summary || 'Synced summary',
            updated_at: '2026-12-26T10:05:00Z'
          })
        };
      }
      return { ok: true, status: 200, text: async () => '{}' };
    };

    const seedStorage = {
      spatialops_flightdeck_outbox_v1: JSON.stringify({
        'MAT-20261216-001': [{
          id: 'ob_seed_1',
          matter_id: 'MAT-20261216-001',
          patch: { intake_summary: 'Pending offline edit' },
          queued_at: Date.now() - 1000,
          attempts: 0
        }]
      }),
      spatialops_flightdeck_sync_meta_v1: JSON.stringify({
        'MAT-20261216-001': {
          lastSyncedAt: '2026-12-26T10:00:00Z',
          updated_at: '2026-12-26T10:00:00Z'
        }
      })
    };

    const { sandbox, doc, main } = createEnv('/stage_01_build_solution_planner_01b/code.html', fetchImpl, {
      storage: seedStorage
    });
    setupStage01DOM(doc, main);

    loadScript(sandbox, 'flightdeck-core.js');
    loadScript(sandbox, 'flightdeck-shell.js');
    loadScript(sandbox, 'flightdeck-stages.js');
    loadScript(sandbox, 'flightdeck-actions.js');

    await new Promise(r => setTimeout(r, 60));

    return {
      seq,
      pendingAfter: sandbox.getPendingOutboxCount('MAT-20261216-001')
    };
  }

  const noConflict = await runBoot('2026-12-26T10:00:00Z');
  const withConflict = await runBoot('2026-12-26T12:00:00Z');
  process.stdout.write(JSON.stringify({ noConflict, withConflict }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["noConflict"]["seq"] == ["GET /api/state", "POST /api/state", "GET /api/state"], (
        f"Expected exactly 1 pre-check GET, 1 POST, and 1 shared post-flush GET, got {out['noConflict']}"
    )
    assert out["noConflict"]["pendingAfter"] == 0
    assert out["withConflict"]["seq"] == ["GET /api/state"], (
        f"Expected conflict pre-check to halt flush without duplicate GETs, got {out['withConflict']}"
    )
    assert out["withConflict"]["pendingAfter"] == 1


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_cache_invalidation_on_mutations_outbox_switch_matter_tenant_and_errors() -> None:
    script = _VM_HARNESS + """
(async () => {
  let filesVersion = 0;
  let eventsVersion = 0;
  let failNextFiles = false;
  let rejectNextState = false;
  const requests = [];

  const fetchImpl = async (url, opts) => {
    const method = (opts && opts.method ? String(opts.method) : 'GET').toUpperCase();
    requests.push({ method, url });
    await new Promise(r => setTimeout(r, 5));
    if (method === 'GET' && url.startsWith('/api/state')) {
      if (rejectNextState) {
        rejectNextState = false;
        throw new Error('simulated network blip');
      }
      const m = url.match(/matter_id=([^&]+)/);
      const mid = m ? decodeURIComponent(m[1]) : 'MAT-20261216-001';
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          matter_id: mid,
          entity: 'SpatialOps',
          isolated: true,
          selectedStage: '05',
          updated_at: '2026-12-26T10:00:00Z',
          gates: {}
        })
      };
    }
    if (method === 'GET' && url.startsWith('/api/stage02/files')) {
      if (failNextFiles) {
        failNextFiles = false;
        return { ok: false, status: 500, text: async () => JSON.stringify({ error: 'disk_busy' }) };
      }
      filesVersion++;
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          files: [{ name: 'Spec_v' + filesVersion + '.md', bytes: 100, scope: 'spec' }]
        })
      };
    }
    if (method === 'GET' && url.startsWith('/api/events')) {
      eventsVersion++;
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          events: [{ ts: '2026-12-26T10:00:0' + eventsVersion + 'Z', actor: 'operator', msg: 'Event ' + eventsVersion }]
        })
      };
    }
    if (method === 'POST') {
      const body = opts && opts.body ? JSON.parse(opts.body) : {};
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          ok: true,
          matter_id: body.matter_id || 'MAT-20261216-001',
          updated_at: '2026-12-26T10:10:00Z'
        })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  };

  const { sandbox, doc, main, win } = createEnv('/pipeline.html', fetchImpl);
  const { approveBtn } = setupPipelineDOM(doc, main);
  vm.runInContext(extractPipelineInlineScript(), sandbox, { filename: 'pipeline.html' });

  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-stages.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  await new Promise(r => setTimeout(r, 40));
  const countFiles = () => requests.filter(r => r.method === 'GET' && r.url.startsWith('/api/stage02/files')).length;
  const countEvents = () => requests.filter(r => r.method === 'GET' && r.url.startsWith('/api/events')).length;

  const afterBoot = { files: countFiles(), events: countEvents() };

  // 1. saveState() invalidates cache -> next hydrateRailInspector fetches fresh data
  sandbox.saveState({ intake_summary: 'Updated scope' });
  await new Promise(r => setTimeout(r, 25));
  win.__fdHydrateRailInspector('05');
  await new Promise(r => setTimeout(r, 25));
  const afterSaveState = { files: countFiles(), events: countEvents() };

  // 2. Approving a gate on stage 05 (nextStage === 'rail') invalidates & force-refreshes immediately
  approveBtn.click();
  await new Promise(r => setTimeout(r, 30));
  const afterApproveGate = { files: countFiles(), events: countEvents() };

  // 3. Completing flushOutbox() invalidates cache -> next read fetches fresh data
  sandbox.enqueueOutboxMutation('MAT-20261216-001', { nickname: 'Alpha' }, 'Renamed');
  await sandbox.flushOutbox('MAT-20261216-001');
  win.__fdHydrateRailInspector('05');
  await new Promise(r => setTimeout(r, 25));
  const afterFlushOutbox = { files: countFiles(), events: countEvents() };

  // 4. Any non-GET apiFetch() write invalidates target matter cache
  await sandbox.apiFetch('/api/stage02/save', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ matter_id: 'MAT-20261216-001', filename: 'a.md', content: 'hi' })
  });
  win.__fdHydrateRailInspector('05');
  await new Promise(r => setTimeout(r, 25));
  const afterPostWrite = { files: countFiles(), events: countEvents() };

  // 5. switchMatter() invalidates cache and loads new matter fresh
  win.__fdSwitchMatter({ matter_id: 'MAT-20261216-002', selectedStage: '05', entity: 'SpatialOps', isolated: true });
  win.__fdHydrateRailInspector('05');
  await new Promise(r => setTimeout(r, 25));
  const afterSwitchMatter = { files: countFiles(), events: countEvents() };

  // 6. setActiveTenantId() clears cache so tenant switch never leaks cached data
  sandbox.setActiveTenantId('tenant-beta');
  win.__fdHydrateRailInspector('05');
  await new Promise(r => setTimeout(r, 25));
  const afterTenantSwitch = { files: countFiles(), events: countEvents() };

  // 7. Failed / rejected promises are cleared immediately and never cached
  sandbox.invalidateMatterReadCache('MAT-20261216-002');
  failNextFiles = true;
  const errFilesRes = await sandbox.apiFetch('/api/stage02/files?matter_id=MAT-20261216-002');
  const okFilesRetry = await sandbox.apiFetch('/api/stage02/files?matter_id=MAT-20261216-002');

  rejectNextState = true;
  const errStateRes = await sandbox.apiFetch('/api/state?matter_id=MAT-20261216-002');
  const okStateRetry = await sandbox.apiFetch('/api/state?matter_id=MAT-20261216-002');

  process.stdout.write(JSON.stringify({
    afterBoot,
    afterSaveState,
    afterApproveGate,
    afterFlushOutbox,
    afterPostWrite,
    afterSwitchMatter,
    afterTenantSwitch,
    errFilesOk: errFilesRes.ok,
    okFilesRetryOk: okFilesRetry.ok,
    errStateOk: errStateRes.ok,
    okStateRetryOk: okStateRetry.ok
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["afterBoot"] == {"files": 1, "events": 1}
    assert out["afterSaveState"] == {"files": 2, "events": 2}
    assert out["afterApproveGate"] == {"files": 3, "events": 3}
    assert out["afterFlushOutbox"] == {"files": 4, "events": 4}
    assert out["afterPostWrite"] == {"files": 5, "events": 5}
    assert out["afterSwitchMatter"] == {"files": 6, "events": 6}
    assert out["afterTenantSwitch"] == {"files": 7, "events": 7}
    assert out["errFilesOk"] is False
    assert out["okFilesRetryOk"] is True
    assert out["errStateOk"] is False
    assert out["okStateRetryOk"] is True
