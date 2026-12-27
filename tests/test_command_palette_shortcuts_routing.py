"""Verification tests for Cmd+K command palette, input-safe shortcuts, Launchpad hint, and ?matter_id= routing."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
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
    toggle(c, force) {{
      const has = this.contains(c);
      const next = force === undefined ? !has : Boolean(force);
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
    type: '',
    title: '',
    placeholder: '',
    disabled: false,
    hidden: false,
    isContentEditable: false,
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
    scrollIntoView() {{}},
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
      const re = /<([a-z0-9-]+)([^>]*)>/gi;
      let m;
      while ((m = re.exec(_innerHTML)) !== null) {{
        const idMatch = m[2].match(/\\bid="([^"]+)"/i);
        if (idMatch) {{
          const child = createElement(m[1]);
          child.id = idMatch[1];
          this.appendChild(child);
        }}
      }}
    }}
  }});
  return el;
}}

function matchesSel(el, sel) {{
  if (!el || !sel) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  const attrMatch = sel.match(/^([a-z]*)\\[([a-z-]+)(?:="([^"]+)")?\\]$/i);
  if (attrMatch) {{
    const [, tag, attr, val] = attrMatch;
    if (tag && el.tagName !== tag.toUpperCase()) return false;
    if (attr.startsWith('data-')) {{
      const camel = attr.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      if (val === undefined) return el.dataset[camel] !== undefined;
      return String(el.dataset[camel]) === val;
    }}
    if (val === undefined) return el.attributes[attr] !== undefined;
    return el.attributes[attr] === val;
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

function createEnv(opts) {{
  const o = opts || {{}};
  const storage = Object.assign({{}}, o.storage || {{}});
  const body = createElement('body');
  const header = createElement('header');
  const matterBox = createElement('div');
  const matterSpan = createElement('span');
  matterSpan.id = 'active-matter-id';
  matterSpan.textContent = 'MAT-20261216-001';
  matterBox.appendChild(matterSpan);
  header.appendChild(matterBox);
  body.appendChild(header);

  const docListeners = {{}};
  const doc = {{
    readyState: 'complete',
    activeElement: body,
    body,
    createElement,
    getElementById(id) {{ return queryAll(body, '#' + id)[0] || null; }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener(evt, fn) {{
      if (!docListeners[evt]) docListeners[evt] = [];
      docListeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = docListeners[evt] || [];
      let prevented = false;
      const ev = Object.assign({{
        target: body,
        preventDefault() {{ prevented = true; }},
        stopPropagation() {{}}
      }}, eventObj || {{}});
      fns.forEach(fn => fn(ev));
      return prevented;
    }}
  }};

  const replacedUrls = [];
  const win = {{
    __FLIGHTDECK_TENANT_ID__: o.tenantId || '',
    location: {{
      pathname: o.pathname || '/spatialops_flight_deck/code.html',
      search: o.search || '',
      hash: o.hash || '',
      href: 'http://localhost' + (o.pathname || '/spatialops_flight_deck/code.html') + (o.search || '') + (o.hash || '')
    }},
    history: {{
      replaceState(_s, _t, url) {{
        replacedUrls.push(url);
        const qIdx = url.indexOf('?');
        const hIdx = url.indexOf('#');
        win.location.search = qIdx >= 0 ? url.slice(qIdx, hIdx >= 0 ? hIdx : undefined) : '';
        win.location.hash = hIdx >= 0 ? url.slice(hIdx) : '';
      }}
    }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    matchMedia() {{ return {{ matches: false, addEventListener() {{}} }}; }},
    prompt: () => null,
    confirm: () => true,
    addEventListener() {{}}
  }};

  const fetchImpl = o.fetchImpl || (async () => ({{ ok: true, status: 200, json: async () => ({{ matters: [] }}), text: async () => '{{}}' }}));
  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    URLSearchParams,
    setTimeout(fn) {{ fn(); return 1; }},
    clearTimeout() {{}},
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
    renderStage00Payloads() {{}},
    mountStage00LiveIntake() {{}},
    mountStage01DiscoveryWorkbench() {{}},
    mountStage02DeliverableWorkbench() {{}},
    mountStage03QuoteCalculator() {{}},
    mountStage05RSIPanel() {{}}
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, storage, replacedUrls }};
}}

function loadScript(sandbox, name) {{
  const code = fs.readFileSync(ASSETS + '/' + name, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: name }});
}}
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_build_matter_url_and_url_precedence_over_local_storage() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, win } = createEnv({
    tenantId: 'spatialops',
    pathname: '/stage_02_build_doc_executor_02b/code.html',
    search: '?matter_id=MAT-URL-777',
    storage: {
      'flightdeck_state_v2:spatialops': JSON.stringify({
        matter_id: 'MAT-LOCAL-111',
        nickname: 'Local Matter',
        entity: 'SLCreations'
      })
    }
  });
  loadScript(sandbox, 'flightdeck-core.js');

  const activeFromUrl = sandbox.activeMatterId();
  const stateFromUrl = sandbox.loadState();

  const STAGE_ROUTES = vm.runInContext('STAGE_ROUTES', sandbox);
  // Hash preservation across all sub-stage hash routes
  const url01b = sandbox.buildMatterUrl(STAGE_ROUTES['01b'], 'MAT-URL-777');
  const url02b = sandbox.buildMatterUrl(STAGE_ROUTES['02b'], 'MAT-URL-777');
  const url03m1 = sandbox.buildMatterUrl(STAGE_ROUTES['03-m1'], 'MAT-URL-777');
  const url03m2 = sandbox.buildMatterUrl(STAGE_ROUTES['03-m2'], 'MAT-URL-777');
  const urlReplace = sandbox.buildMatterUrl('/stage_01_build_solution_planner_01b/code.html?matter_id=OLD&foo=1#01b', 'MAT-NEW-888');

  // Fallback to localStorage when ?matter_id= is absent
  win.location.search = '';
  const activeFromLocal = sandbox.activeMatterId();
  const stateFromLocal = sandbox.loadState();

  // navigateTo preserves ?matter_id= before hash
  sandbox.navigateTo(STAGE_ROUTES['03-m2']);
  const navigatedHref = win.location.href;

  process.stdout.write(JSON.stringify({
    activeFromUrl,
    stateFromUrlMid: stateFromUrl.matter_id,
    stateFromUrlEntity: stateFromUrl.entity,
    url01b,
    url02b,
    url03m1,
    url03m2,
    urlReplace,
    activeFromLocal,
    stateFromLocalNick: stateFromLocal.nickname,
    navigatedHref
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["activeFromUrl"] == "MAT-URL-777"
    assert out["stateFromUrlMid"] == "MAT-URL-777"
    # Stale entity from another tab's localStorage should not leak when URL specifies a different matter
    assert out["stateFromUrlEntity"] == "SpatialOps"
    assert out["url01b"] == "/stage_01_build_solution_planner_01b/code.html?matter_id=MAT-URL-777#01b"
    assert out["url02b"] == "/stage_02_build_doc_executor_02b/code.html?matter_id=MAT-URL-777#dossier-panel-02b"
    assert out["url03m1"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1&matter_id=MAT-URL-777"
    assert out["url03m2"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2&matter_id=MAT-URL-777"
    assert out["urlReplace"] == "/stage_01_build_solution_planner_01b/code.html?matter_id=MAT-NEW-888&foo=1#01b"
    assert out["activeFromLocal"] == "MAT-LOCAL-111"
    assert out["stateFromLocalNick"] == "Local Matter"
    assert out["navigatedHref"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2&matter_id=MAT-LOCAL-111"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_editable_input_shortcut_suppression_and_cmdk_override() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc, win } = createEnv({
    pathname: '/spatialops_flight_deck/code.html',
    search: '?matter_id=MAT-TAB-002'
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  const startHref = win.location.href;
  const inputEl = doc.createElement('input');
  const textareaEl = doc.createElement('textarea');
  const selectEl = doc.createElement('select');
  const editableDiv = doc.createElement('div');
  editableDiv.isContentEditable = true;

  // Alt+1 inside editable elements must NOT navigate
  doc.dispatch('keydown', { key: '1', altKey: true, target: inputEl });
  doc.dispatch('keydown', { key: '2', altKey: true, target: textareaEl });
  doc.dispatch('keydown', { key: '3', altKey: true, target: selectEl });
  doc.dispatch('keydown', { key: 'r', altKey: true, target: editableDiv });
  const stayedAfterEditable = win.location.href === startHref;

  // Cmd+K inside INPUT MUST still open the command palette
  const backdrop = doc.getElementById('fd-cmdk-backdrop');
  const initiallyHidden = backdrop.hidden;
  doc.dispatch('keydown', { key: 'k', metaKey: true, target: inputEl });
  const openedFromInput = !backdrop.hidden;

  // Escape closes it
  doc.dispatch('keydown', { key: 'Escape', target: doc.getElementById('fd-cmdk-input') });
  const closedOnEscape = backdrop.hidden;

  // Ctrl+K also opens it
  doc.dispatch('keydown', { key: 'K', ctrlKey: true, target: textareaEl });
  const openedWithCtrlK = !backdrop.hidden;
  doc.dispatch('keydown', { key: 'Escape' });

  // Alt+2 outside editable element navigates and preserves ?matter_id=
  doc.dispatch('keydown', { key: '2', altKey: true, target: doc.body });
  const alt2Href = win.location.href;

  process.stdout.write(JSON.stringify({
    stayedAfterEditable,
    initiallyHidden,
    openedFromInput,
    closedOnEscape,
    openedWithCtrlK,
    alt2Href
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["stayedAfterEditable"] is True
    assert out["initiallyHidden"] is True
    assert out["openedFromInput"] is True
    assert out["closedOnEscape"] is True
    assert out["openedWithCtrlK"] is True
    assert out["alt2Href"] == "/stage_02_build_doc_executor_02b/code.html?matter_id=MAT-TAB-002"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_command_palette_filters_all_stage_routes_matters_and_offline_fallback() -> None:
    script = _HARNESS + """
(async () => {
  const mockMatters = [
    { matter_id: 'MAT-20261220-010', nickname: 'Orion Telemetry Pod', entity: 'SpatialOps', selectedStage: '02b', isolated: true },
    { matter_id: 'MAT-20261221-011', nickname: 'Cedar CNC Bracket', entity: 'SLCreations', selectedStage: '01b', isolated: false }
  ];
  let failMatters = false;
  const { sandbox, doc, win } = createEnv({
    pathname: '/spatialops_flight_deck/code.html',
    search: '?matter_id=MAT-ACTIVE-001',
    fetchImpl: async (url) => {
      if (String(url).startsWith('/api/matters')) {
        if (failMatters) throw new Error('offline');
        return { ok: true, status: 200, json: async () => ({ matters: mockMatters }), text: async () => JSON.stringify({ matters: mockMatters }) };
      }
      return { ok: true, status: 200, json: async () => ({ matter_id: 'MAT-ACTIVE-001' }), text: async () => '{}' };
    }
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  // Open command palette via Cmd+K
  doc.dispatch('keydown', { key: 'k', metaKey: true });
  await new Promise(r => setImmediate(r));

  const list = doc.getElementById('fd-cmdk-list');
  const input = doc.getElementById('fd-cmdk-input');
  const allItems = list.querySelectorAll('.fd-cmdk-item');
  const renderedRouteKeys = allItems.filter(el => el.dataset.routeKey).map(el => el.dataset.routeKey);
  const renderedActionIds = allItems.filter(el => el.dataset.cmdkKind === 'action').map(el => el.dataset.cmdkId);
  const expectedRouteKeys = Object.keys(vm.runInContext('STAGE_ROUTES', sandbox));

  // Filter to sub-stage 02b and press Enter
  input.value = '02b';
  input.dispatch('input');
  const after02bFilter = list.querySelectorAll('.fd-cmdk-item').map(el => el.dataset.cmdkId);
  doc.dispatch('keydown', { key: 'Enter' });
  const nav02bHref = win.location.href;

  // Re-open, filter by matter nickname "Orion", navigate with ArrowDown/ArrowUp, and press Enter to switchMatter
  doc.dispatch('keydown', { key: 'k', ctrlKey: true });
  await new Promise(r => setImmediate(r));
  input.value = 'Orion';
  input.dispatch('input');
  const orionItems = list.querySelectorAll('.fd-cmdk-item').map(el => el.dataset.cmdkId);
  doc.dispatch('keydown', { key: 'ArrowDown' });
  doc.dispatch('keydown', { key: 'ArrowUp' });
  doc.dispatch('keydown', { key: 'Enter' });
  const switchedMatterHref = win.location.href;

  // Test offline /api/matters fallback keeps stages usable
  failMatters = true;
  doc.dispatch('keydown', { key: 'k', metaKey: true });
  await new Promise(r => setImmediate(r));
  const offlineNoticeVisible = !doc.getElementById('fd-cmdk-notice').hidden;
  input.value = '03-m2';
  input.dispatch('input');
  const offline03m2 = list.querySelectorAll('.fd-cmdk-item').map(el => el.dataset.routeKey);
  doc.dispatch('keydown', { key: 'Enter' });
  const offlineNavHref = win.location.href;

  process.stdout.write(JSON.stringify({
    expectedRouteKeys,
    renderedRouteKeys,
    renderedActionIds,
    after02bFilter,
    nav02bHref,
    orionItems,
    switchedMatterHref,
    offlineNoticeVisible,
    offline03m2,
    offlineNavHref
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert set(out["expectedRouteKeys"]).issubset(set(out["renderedRouteKeys"]))
    for required_substage in ("01b", "02b", "02c", "03-m1", "03-m2"):
        assert required_substage in out["renderedRouteKeys"]
    assert "action:new-matter" in out["renderedActionIds"]
    assert "action:launchpad" in out["renderedActionIds"]
    assert "action:rail" in out["renderedActionIds"]
    assert "stage:02b" in out["after02bFilter"]
    assert out["nav02bHref"] == "/stage_02_build_doc_executor_02b/code.html?matter_id=MAT-ACTIVE-001#dossier-panel-02b"
    assert out["orionItems"] == ["matter:MAT-20261220-010"]
    assert out["switchedMatterHref"] == "/stage_02_build_doc_executor_02b/code.html?matter_id=MAT-20261220-010#dossier-panel-02b"
    assert out["offlineNoticeVisible"] is True
    assert "03-m2" in out["offline03m2"]
    assert out["offlineNavHref"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2&matter_id=MAT-ACTIVE-001"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stepper_links_preserve_matter_id_and_hash_fragments() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc } = createEnv({
    pathname: '/spatialops_flight_deck/code.html',
    search: '?matter_id=MAT-STEPPER-42'
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  const stepper = doc.getElementById('fd-pipeline-stepper');
  const links = {};
  stepper.querySelectorAll('a[data-step-key]').forEach(a => {
    links[a.dataset.stepKey] = a.href;
  });

  process.stdout.write(JSON.stringify({ links }) + '\\n');
})();
"""
    out = _run_node(script)
    links = out["links"]
    assert links["landing"] == "/?matter_id=MAT-STEPPER-42"
    assert links["rail"] == "/pipeline.html?matter_id=MAT-STEPPER-42"
    assert links["00"] == "/stage_00_intake_router_canonical_json/code.html?matter_id=MAT-STEPPER-42"
    assert links["03-m1"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1&matter_id=MAT-STEPPER-42"
    assert links["03-m2"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2&matter_id=MAT-STEPPER-42"


def test_launchpad_hint_and_url_routing_in_index_html() -> None:
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    assert "Ctrl/Cmd+Enter</kbd>" in index_html
    assert "Cmd/Ctrl+K</kbd>" in index_html
    assert "[ENTER] Launch" not in index_html
    assert '<script src="/assets/flightdeck-core.js?v=3"></script>' in index_html
    assert '<script src="/assets/flightdeck-actions.js?v=3"></script>' in index_html
    assert "STAGE_ROUTES['0' + k]" in index_html
    assert "STAGE_ROUTES[k]" not in index_html
    assert "function buildMatterUrl(" in core_js
    assert "function getUrlMatterId(" in core_js
    assert "buildMatterUrl(STAGE_ROUTES['00'], created.matter_id)" in index_html


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_launchpad_wires_command_palette_without_shell_chrome_and_skips_duplicate_alt_shortcuts() -> None:
    script = _HARNESS + """
(async () => {
  const { sandbox, doc, win } = createEnv({
    pathname: '/',
    search: '?matter_id=MAT-LAUNCHPAD-900'
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  const stepperMounted = Boolean(doc.getElementById('fd-pipeline-stepper'));
  const headerActionsMounted = Boolean(doc.getElementById('fd-header-actions-btn'));
  const backdrop = doc.getElementById('fd-cmdk-backdrop');
  const paletteMounted = Boolean(backdrop);
  const initiallyHidden = backdrop ? backdrop.hidden : false;

  // Cmd+K opens palette on Launchpad
  doc.dispatch('keydown', { key: 'k', metaKey: true, target: doc.body });
  const openedWithCmdK = backdrop ? !backdrop.hidden : false;

  // Escape closes it
  doc.dispatch('keydown', { key: 'Escape', target: doc.getElementById('fd-cmdk-input') });
  const closedOnEscape = backdrop ? backdrop.hidden : false;

  // Ctrl+K inside editable input still opens palette on Launchpad
  const inputEl = doc.createElement('input');
  doc.dispatch('keydown', { key: 'k', ctrlKey: true, target: inputEl });
  const openedFromInput = backdrop ? !backdrop.hidden : false;
  doc.dispatch('keydown', { key: 'Escape' });

  // flightdeck-actions.js Alt+* shortcuts must be skipped on Launchpad so Launchpad keeps selectedMatter precedence
  const startHref = win.location.href;
  doc.dispatch('keydown', { key: '1', altKey: true, target: doc.body });
  doc.dispatch('keydown', { key: 'r', altKey: true, target: doc.body });
  const actionsSkippedAlt = win.location.href === startHref;

  process.stdout.write(JSON.stringify({
    stepperMounted,
    headerActionsMounted,
    paletteMounted,
    initiallyHidden,
    openedWithCmdK,
    closedOnEscape,
    openedFromInput,
    actionsSkippedAlt
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["stepperMounted"] is False
    assert out["headerActionsMounted"] is False
    assert out["paletteMounted"] is True
    assert out["initiallyHidden"] is True
    assert out["openedWithCmdK"] is True
    assert out["closedOnEscape"] is True
    assert out["openedFromInput"] is True
    assert out["actionsSkippedAlt"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_launchpad_alt_stage_shortcuts_resolve_zero_padded_routes_with_selected_matter() -> None:
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    marker = "document.addEventListener('keydown', function (e) {"
    end_idx = index_html.index("      // Compact \"More\" overflow menu")
    start_idx = index_html.rindex(marker, 0, end_idx)
    handler_snippet = index_html[start_idx:end_idx]

    script = _HARNESS + f"""
(async () => {{
  const {{ sandbox, doc, win }} = createEnv({{
    pathname: '/',
    search: '?matter_id=MAT-URL-FALLBACK',
    storage: {{
      'flightdeck_state_v2': JSON.stringify({{ matter_id: 'MAT-LOCAL-FALLBACK' }})
    }}
  }});
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');
  loadScript(sandbox, 'flightdeck-actions.js');

  let briefFocused = false;
  sandbox.briefInput = {{ focus() {{ briefFocused = true; }} }};
  sandbox.selectedMatter = {{ matter_id: 'MAT-SELECTED-777' }};
  vm.runInContext({json.dumps(handler_snippet)}, sandbox, {{ filename: 'launchpad-keydown.js' }});

  const results = {{}};
  for (const key of ['0', '1', '2', '3', '4', '5', 'r']) {{
    win.location.href = 'http://localhost/?matter_id=MAT-URL-FALLBACK';
    doc.dispatch('keydown', {{ key, altKey: true, target: doc.body }});
    results[key] = win.location.href;
  }}

  // Unmapped Alt+9 must not reload or overwrite href
  win.location.href = 'http://localhost/?matter_id=MAT-URL-FALLBACK';
  doc.dispatch('keydown', {{ key: '9', altKey: true, target: doc.body }});
  const unmappedStayed = win.location.href === 'http://localhost/?matter_id=MAT-URL-FALLBACK';

  // Editable targets must suppress Alt+0..5
  const inputEl = doc.createElement('input');
  const textareaEl = doc.createElement('textarea');
  const selectEl = doc.createElement('select');
  const editableDiv = doc.createElement('div');
  editableDiv.isContentEditable = true;
  win.location.href = 'http://localhost/?matter_id=MAT-URL-FALLBACK';
  doc.dispatch('keydown', {{ key: '0', altKey: true, target: inputEl }});
  doc.dispatch('keydown', {{ key: '1', altKey: true, target: textareaEl }});
  doc.dispatch('keydown', {{ key: '2', altKey: true, target: selectEl }});
  doc.dispatch('keydown', {{ key: '5', altKey: true, target: editableDiv }});
  const editableSuppressed = win.location.href === 'http://localhost/?matter_id=MAT-URL-FALLBACK';

  // Alt+N focuses briefInput
  doc.dispatch('keydown', {{ key: 'n', altKey: true, target: doc.body }});

  process.stdout.write(JSON.stringify({{
    results,
    unmappedStayed,
    editableSuppressed,
    briefFocused
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["results"]["0"] == "/stage_00_intake_router_canonical_json/code.html?matter_id=MAT-SELECTED-777"
    assert out["results"]["1"] == "/stage_01_build_solution_planner_01b/code.html?matter_id=MAT-SELECTED-777"
    assert out["results"]["2"] == "/stage_02_build_doc_executor_02b/code.html?matter_id=MAT-SELECTED-777"
    assert out["results"]["3"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1&matter_id=MAT-SELECTED-777"
    assert out["results"]["4"] == "/stage_04_drive_catalog_architect/code.html?matter_id=MAT-SELECTED-777"
    assert out["results"]["5"] == "/stage_05_self_improvement_architect/code.html?matter_id=MAT-SELECTED-777"
    assert out["results"]["r"] == "/pipeline.html?matter_id=MAT-SELECTED-777"
    assert out["unmappedStayed"] is True
    assert out["editableSuppressed"] is True
    assert out["briefFocused"] is True

