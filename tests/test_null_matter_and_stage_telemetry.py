"""Regression tests for null-matter guards, 404 recovery, and live Stage 00-05 telemetry hydration."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
NODE_BIN = shutil.which("node")

STAGE_HTML_FILES = [
    DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html",
    DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html",
    DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html",
    DASHBOARD_DIR / "stage_02c_pre_compile_qa_colab_status" / "code.html",
    DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html",
    DASHBOARD_DIR / "stage_04_drive_catalog_architect" / "code.html",
    DASHBOARD_DIR / "stage_05_self_improvement_architect" / "code.html",
]

FORBIDDEN_DEMO_STRINGS = [
    "MAT-20261216-001",
    "4 QUEUED",
    "14 Locked",
    "73.5 / 100",
    "PARITY: 100.0%",
    "02c COLAB QA: PASS",
    "COMPILE: 1.42s",
    "5 / 5 CLEARED",
    "3 Files Purged",
    "14.2 MB RECOVERED",
]


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required"
    proc = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


_NODE_HARNESS = f"""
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
      if (force) this.add(c); else this.remove(c);
    }}
  }};
}}

function matchSelector(el, sel) {{
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
  if (sel.startsWith('[') && sel.endsWith(']')) {{
    const attr = sel.slice(1, -1);
    return Object.prototype.hasOwnProperty.call(el.attributes, attr);
  }}
  return el.tagName === sel.toUpperCase();
}}

function walkAll(root, sel, acc) {{
  for (const c of (root.children || [])) {{
    if (matchSelector(c, sel)) acc.push(c);
    walkAll(c, sel, acc);
  }}
  return acc;
}}

function createElement(tag) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    innerHTML: '',
    value: '',
    href: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }},
    removeAttribute(k) {{ delete this.attributes[k]; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    prepend(child) {{
      child.parentElement = this;
      this.children.unshift(child);
      return child;
    }},
    insertBefore(child, ref) {{
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    }},
    remove() {{
      if (this.parentElement) {{
        this.parentElement.children = this.parentElement.children.filter(c => c !== this);
        this.parentElement = null;
      }}
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      fns.forEach(fn => fn.call(this, Object.assign({{
        currentTarget: this,
        target: this,
        preventDefault() {{}},
        stopPropagation() {{}}
      }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{}},
    querySelector(sel) {{
      const all = walkAll(this, sel, []);
      return all.length ? all[0] : null;
    }},
    querySelectorAll(sel) {{
      return walkAll(this, sel, []);
    }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

function createEnv(pathname, search, fetchResponder) {{
  const calls = [];
  const storage = {{}};
  const byId = {{}};
  const body = createElement('body');
  const header = createElement('header');
  body.appendChild(header);
  const main = createElement('main');
  main.id = 'main-content';
  body.appendChild(main);
  byId['main-content'] = main;

  function register(tag, id, text) {{
    const el = createElement(tag);
    el.id = id;
    if (text !== undefined) el.textContent = text;
    byId[id] = el;
    main.appendChild(el);
    return el;
  }}

  const doc = {{
    readyState: 'complete',
    body,
    createElement(tag) {{
      return createElement(tag);
    }},
    getElementById(id) {{
      if (byId[id]) return byId[id];
      return body.querySelector('#' + id);
    }},
    querySelector(sel) {{
      if (sel === 'main') return main;
      return body.querySelector(sel);
    }},
    querySelectorAll(sel) {{
      return body.querySelectorAll(sel);
    }},
    addEventListener() {{}},
    register
  }};

  const loc = {{
    pathname: pathname || '/stage_02c_pre_compile_qa_colab_status/code.html',
    search: search || '',
    hash: '',
    href: 'http://localhost' + (pathname || '/stage_02c_pre_compile_qa_colab_status/code.html') + (search || '')
  }};

  const unrefSetTimeout = (fn, ms, ...args) => {{
    const handle = setTimeout(fn, ms, ...args);
    if (handle && typeof handle.unref === 'function') handle.unref();
    return handle;
  }};

  const win = {{
    location: loc,
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    sessionStorage: {{
      getItem() {{ return null; }},
      setItem() {{}},
      removeItem() {{}}
    }},
    history: {{ replaceState() {{}} }},
    matchMedia() {{ return {{ matches: false, addEventListener() {{}}, addListener() {{}} }}; }},
    addEventListener() {{}},
    setTimeout: unrefSetTimeout,
    clearTimeout
  }};

  const fetchImpl = async (url, opts) => {{
    calls.push({{ url: String(url), method: (opts && opts.method) || 'GET', body: opts && opts.body ? opts.body : null }});
    if (fetchResponder) return fetchResponder(String(url), opts || {{}});
    return {{ ok: true, status: 200, text: async () => '{{}}', json: async () => ({{}}) }};
  }};

  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    setTimeout: unrefSetTimeout,
    clearTimeout,
    setInterval() {{ return 0; }},
    clearInterval() {{}},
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
    URLSearchParams,
    URL,
    mountPipelineStepper() {{}},
    wireMatterSwitcher() {{}},
    wireMainFlightDeck() {{}},
    mountStage02DeliverableWorkbench() {{}},
    mountStage01DiscoveryWorkbench() {{}},
    hydrateStage01Discovery() {{}},
    hydrateStage03Commercial() {{}},
    hydrateStage05Rsi() {{}},
    hydrateStage00Intake() {{}},
    hydrateStage00LiveIntake() {{}},
    hydrateStage03LiveCommercial() {{}},
    refreshStepperVisuals() {{}}
  }};
  vm.createContext(sandbox);
  const load = (name) => vm.runInContext(fs.readFileSync(ASSETS + '/' + name, 'utf8'), sandbox, {{ filename: name }});
  return {{ sandbox, doc, win, main, calls, load, register }};
}}
"""


def test_stage_html_templates_have_no_phantom_defaults_or_demo_telemetry() -> None:
    for html_path in STAGE_HTML_FILES:
        content = html_path.read_text(encoding="utf-8")
        rel = html_path.relative_to(REPO_ROOT)
        for forbidden in FORBIDDEN_DEMO_STRINGS:
            assert forbidden not in content, f"{rel} still contains hardcoded demo string {forbidden!r}"

    # Stage 01 voice-note toast in flightdeck-actions.js must use live res.facts_locked, not hardcoded FACT-015/016
    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    assert "FACT-015, FACT-016" not in actions_js
    assert "res.facts_locked" in actions_js

    # Shell and upload JS must not fall back to MAT-20261216-001
    for js_name in ("flightdeck-shell.js", "flightdeck-upload.js"):
        js_text = (ASSETS_DIR / js_name).read_text(encoding="utf-8")
        assert "MAT-20261216-001" not in js_text, f"{js_name} still contains phantom MAT-20261216-001 fallback"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_null_matter_state_guards_remote_fetches_and_shows_no_matter_status() -> None:
    script = _NODE_HARNESS + """
(async () => {
  const env = createEnv('/stage_02c_pre_compile_qa_colab_status/code.html', '');
  env.load('flightdeck-core.js');
  env.load('flightdeck-shell.js');
  env.sandbox.wireHeaderShell();
  await new Promise(r => setTimeout(r, 30));

  const def = env.sandbox.defaultState();
  const mid = env.sandbox.activeMatterId();
  const syncStatus = env.sandbox.getSyncStatus();
  const syncRes = await env.sandbox.syncRemoteState({ selectedStage: '02c' }, 'noop');

  const banner = env.doc.getElementById('fd-matter-status-banner');
  const newBtn = env.doc.getElementById('fd-banner-new-matter-btn');
  const portfolioLink = env.doc.getElementById('fd-banner-open-portfolio-btn');

  const matterScopedCalls = env.calls.filter(c =>
    c.url.includes('/api/state') || c.url.includes('/api/stage02/files') || c.url.includes('/api/events')
  );

  const pill = env.doc.getElementById('fd-sync-status-pill');
  const pillText = pill ? (pill.textContent || (pill.children || []).map(c => c.textContent || '').join(' ')) : '';

  process.stdout.write(JSON.stringify({
    defaultMatterId: def.matter_id,
    defaultWebhookQueue: def.webhookQueueCount,
    activeMid: mid,
    syncStatus,
    pillText,
    syncRes,
    matterScopedCalls,
    hasBanner: Boolean(banner),
    bannerState: banner ? (banner.dataset.bannerMode || '') : '',
    hasNewBtn: Boolean(newBtn),
    hasPortfolioLink: Boolean(portfolioLink)
  }) + '\\n');
  process.exit(0);
})();
"""
    out = _run_node(script)
    assert out["defaultMatterId"] == ""
    assert out["defaultWebhookQueue"] == 0
    assert out["activeMid"] == ""
    assert out["syncStatus"]["state"] == "no_matter"
    assert "No Matter" in out["pillText"]
    assert out["syncRes"]["ok"] is False
    assert out["matterScopedCalls"] == []
    assert out["hasBanner"] is True
    assert out["bannerState"] == "empty"
    assert out["hasNewBtn"] is True
    assert out["hasPortfolioLink"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_matter_not_found_404_sets_amber_status_and_recovery_banner() -> None:
    script = _NODE_HARNESS + """
(async () => {
  const env = createEnv('/stage_02c_pre_compile_qa_colab_status/code.html', '?matter_id=MAT-20261226-999', async (url) => {
    if (url.startsWith('/api/state')) {
      return {
        ok: false,
        status: 404,
        text: async () => JSON.stringify({ error: 'matter_not_found', matter_id: 'MAT-20261226-999' }),
        json: async () => ({ error: 'matter_not_found', matter_id: 'MAT-20261226-999' })
      };
    }
    return { ok: true, status: 200, text: async () => '{}', json: async () => ({}) };
  });
  env.load('flightdeck-core.js');
  env.load('flightdeck-shell.js');
  env.sandbox.wireHeaderShell();
  await new Promise(r => setTimeout(r, 40));

  const syncStatus = env.sandbox.getSyncStatus();
  const banner = env.doc.getElementById('fd-matter-status-banner');

  const pill = env.doc.getElementById('fd-sync-status-pill');
  const pillText = pill ? (pill.textContent || (pill.children || []).map(c => c.textContent || '').join(' ')) : '';

  process.stdout.write(JSON.stringify({
    isNotFound: env.sandbox.isMatterNotFound('MAT-20261226-999'),
    syncStatus,
    pillText,
    bannerState: banner ? (banner.dataset.bannerMode || '') : '',
    hasBanner: Boolean(banner),
    calls: env.calls
  }) + '\\n');
  process.exit(0);
})();
"""
    out = _run_node(script)
    assert out["isNotFound"] is True, f"Expected notFound=True, got out={out!r}"
    assert out["syncStatus"]["state"] == "not_found"
    assert "Not Found" in out["pillText"]
    assert out["hasBanner"] is True
    assert out["bannerState"] == "not_found"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage_telemetry_hydration_updates_stage01_02_02c_04_from_live_data() -> None:
    script = _NODE_HARNESS + """
(async () => {
  // Stage 02c telemetry hydration
  const env02c = createEnv('/stage_02c_pre_compile_qa_colab_status/code.html', '?matter_id=MAT-20261226-001');
  env02c.register('span', 's02c-compile-summary', 'NOT RUN YET');
  env02c.register('span', 's02c-parity-status', 'Pending');
  env02c.register('span', 's02c-parity-sub', 'NO QUOTE LOCKED');
  env02c.register('span', 's02c-isolation-status', 'Awaiting Matter');
  env02c.register('span', 's02c-isolation-badge', 'SHARED RAG: BLOCKED');
  env02c.register('span', 's02c-checks-summary', '0 / 5 CHECKED');

  const checkKeys = ['placeholder', 'images', 'drive_paths', 'quote_parity', 'watermark'];
  const badges = {};
  checkKeys.forEach((k) => {
    const row = env02c.doc.createElement('div');
    row.setAttribute('data-qa-check', k);
    row.dataset.qaCheck = k;
    const sub = env02c.doc.createElement('span');
    sub.setAttribute('data-qa-check-sub', '');
    const badge = env02c.doc.createElement('span');
    badge.setAttribute('data-qa-check-badge', '');
    badge.textContent = 'NOT RUN';
    row.appendChild(sub);
    row.appendChild(badge);
    env02c.main.appendChild(row);
    badges[k] = badge;
  });

  env02c.load('flightdeck-core.js');
  env02c.load('flightdeck-stages.js');
  const s02cState = {
    matter_id: 'MAT-20261226-001',
    isolated: true,
    pricing_tier: 'Partner',
    full_value_usd: 4800,
    gates: { '03-m1': 'APPROVED', '02c': 'PASS' }
  };
  env02c.sandbox.hydrateStage02cTelemetry(s02cState, { status: 'PASS', duration_sec: 0.94, warning_count: 0 });

  // Stage 02 telemetry hydration
  const env02 = createEnv('/stage_02_build_doc_executor_02b/code.html', '?matter_id=MAT-20261226-001');
  env02.register('span', 's02-parity-pill', 'PARITY: PENDING');
  const qaPill = env02.register('a', 's02-qa-pill');
  const qaPillText = env02.doc.createElement('span');
  qaPillText.id = 's02-qa-pill-text';
  qaPill.appendChild(qaPillText);
  env02.register('span', 's02-metric-qa-status', 'Pending');
  env02.register('span', 's02-metric-qa-sub', 'COLAB QA: NOT RUN');
  env02.load('flightdeck-core.js');
  env02.load('flightdeck-stages.js');
  env02.sandbox.hydrateStage02Telemetry(s02cState);

  // Stage 04 telemetry hydration
  const env04 = createEnv('/stage_04_drive_catalog_architect/code.html', '?matter_id=MAT-20261226-001');
  env04.register('span', 'metric-route-path', '—');
  env04.register('button', 'catalog-version-toggle');
  env04.register('span', 'catalog-version-label', 'CATALOG: DRAFT v1.1');
  env04.load('flightdeck-core.js');
  env04.load('flightdeck-stages.js');
  env04.sandbox.hydrateStage04Telemetry({
    matter_id: 'MAT-20261226-001',
    revision: 'v1.2',
    gates: { '04': 'MASTER_V1_1' }
  });

  process.stdout.write(JSON.stringify({
    s02cCompileSummary: env02c.doc.getElementById('s02c-compile-summary').textContent,
    s02cChecksSummary: env02c.doc.getElementById('s02c-checks-summary').textContent,
    s02cParityStatus: env02c.doc.getElementById('s02c-parity-status').textContent,
    s02cBadgePlaceholder: badges.placeholder.textContent,
    s02cBadgeWatermark: badges.watermark.textContent,
    s02ParityPill: env02.doc.getElementById('s02-parity-pill').textContent,
    s02QaPillText: env02.doc.getElementById('s02-qa-pill-text').textContent,
    s02QaStatus: env02.doc.getElementById('s02-metric-qa-status').textContent,
    s04RoutePath: env04.doc.getElementById('metric-route-path').textContent,
    s04CatalogLabel: env04.doc.getElementById('catalog-version-label').textContent
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["s02cCompileSummary"] == "COMPILE: 0.94s · 0 ERR"
    assert out["s02cChecksSummary"] == "5 / 5 CLEARED"
    assert out["s02cParityStatus"] == "Locked"
    assert out["s02cBadgePlaceholder"] == "PASS"
    assert out["s02cBadgeWatermark"] == "PASS"
    assert out["s02ParityPill"] == "PARITY: LOCKED"
    assert out["s02QaPillText"] == "02c COLAB QA: PASS"
    assert out["s02QaStatus"] == "Typst 0.15.1 Verified"
    assert out["s04RoutePath"] == "MAT-20261226-001/"
    assert out["s04CatalogLabel"] == "CATALOG: MASTER v1.2"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01_and_stage04_toggles_persist_and_rollback_on_error() -> None:
    script = _NODE_HARNESS + """
(async () => {
  // 1. Stage 01 #planner-lock-switch rolls back on 500
  const env01 = createEnv('/stage_01_build_solution_planner_01b/code.html', '?matter_id=MAT-20261226-001', async () => ({
    ok: false,
    status: 500,
    text: async () => JSON.stringify({ error: 'db_write_failed' })
  }));
  const lockBtn = env01.register('button', 'planner-lock-switch');
  lockBtn.setAttribute('aria-checked', 'false');
  const lockLbl = env01.register('span', 'planner-lock-label', 'UNLOCKED');
  env01.load('flightdeck-core.js');
  env01.sandbox.wireHeaderShell = () => {};
  env01.sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', gates: { '01': 'IN_PROGRESS' } });
  env01.load('flightdeck-actions.js');

  lockBtn.click();
  await new Promise(r => setTimeout(r, 30));
  const s01AfterFail = {
    checked: lockBtn.getAttribute('aria-checked'),
    label: lockLbl.textContent,
    gate01: env01.sandbox.loadState().gates['01'],
    apiCalls: env01.calls.filter(c => c.url === '/api/state').length
  };

  // 2. Stage 04 #catalog-version-toggle rolls back on 500
  const env04 = createEnv('/stage_04_drive_catalog_architect/code.html', '?matter_id=MAT-20261226-001', async (url) => {
    if (url === '/api/state') {
      return { ok: false, status: 500, text: async () => JSON.stringify({ error: 'catalog_save_failed' }) };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify({ files: [] }) };
  });
  const catBtn = env04.register('button', 'catalog-version-toggle');
  catBtn.dataset.mode = 'DRAFT';
  const catLbl = env04.register('span', 'catalog-version-label', 'CATALOG: DRAFT v1.1');
  env04.load('flightdeck-core.js');
  env04.sandbox.wireHeaderShell = () => {};
  env04.sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', gates: { '04': 'DRAFT_V1_1' } });
  env04.load('flightdeck-actions.js');

  catBtn.click();
  await new Promise(r => setTimeout(r, 30));
  const s04AfterFail = {
    mode: catBtn.dataset.mode,
    label: catLbl.textContent,
    gate04: env04.sandbox.loadState().gates['04'],
    apiCalls: env04.calls.filter(c => c.url === '/api/state').length
  };

  // 3. Stage 04 #catalog-version-toggle persists MASTER_V1_1 and DRAFT_V1_1 on HTTP 200
  const env04Ok = createEnv('/stage_04_drive_catalog_architect/code.html', '?matter_id=MAT-20261226-001', async (url, opts) => {
    if (url === '/api/state') {
      const body = JSON.parse(opts.body || '{}');
      return { ok: true, status: 200, text: async () => JSON.stringify({ matter_id: 'MAT-20261226-001', gates: body.gates || {} }) };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify({ files: [] }) };
  });
  const catBtnOk = env04Ok.register('button', 'catalog-version-toggle');
  catBtnOk.dataset.mode = 'DRAFT';
  const catLblOk = env04Ok.register('span', 'catalog-version-label', 'CATALOG: DRAFT v1.1');
  env04Ok.load('flightdeck-core.js');
  env04Ok.sandbox.wireHeaderShell = () => {};
  env04Ok.sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', gates: { '04': 'DRAFT_V1_1' } });
  env04Ok.load('flightdeck-actions.js');

  catBtnOk.click();
  await new Promise(r => setTimeout(r, 30));
  const s04AfterMaster = {
    mode: catBtnOk.dataset.mode,
    label: catLblOk.textContent,
    gate04: env04Ok.sandbox.loadState().gates['04'],
    disabled: catBtnOk.disabled
  };

  catBtnOk.click();
  await new Promise(r => setTimeout(r, 30));
  const s04AfterDraft = {
    mode: catBtnOk.dataset.mode,
    label: catLblOk.textContent,
    gate04: env04Ok.sandbox.loadState().gates['04'],
    disabled: catBtnOk.disabled,
    apiCalls: env04Ok.calls.filter(c => c.url === '/api/state').length
  };

  process.stdout.write(JSON.stringify({ s01AfterFail, s04AfterFail, s04AfterMaster, s04AfterDraft }) + '\\n');
  process.exit(0);
})();
"""
    out = _run_node(script)
    assert out["s01AfterFail"]["apiCalls"] == 1
    assert out["s01AfterFail"]["checked"] == "false"
    assert out["s01AfterFail"]["label"] == "UNLOCKED"
    assert out["s01AfterFail"]["gate01"] == "IN_PROGRESS"

    assert out["s04AfterFail"]["apiCalls"] == 1
    assert out["s04AfterFail"]["mode"] == "DRAFT"
    assert out["s04AfterFail"]["label"] == "CATALOG: DRAFT v1.1"
    assert out["s04AfterFail"]["gate04"] == "DRAFT_V1_1"

    assert out["s04AfterMaster"] == {
        "mode": "MASTER",
        "label": "CATALOG: MASTER v1.1",
        "gate04": "MASTER_V1_1",
        "disabled": False,
    }
    assert out["s04AfterDraft"] == {
        "mode": "DRAFT",
        "label": "CATALOG: DRAFT v1.1",
        "gate04": "DRAFT_V1_1",
        "disabled": False,
        "apiCalls": 2,
    }


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage01b_million_o_meter_hydration_and_scoring_action() -> None:
    script = _NODE_HARNESS + """
(async () => {
  const env = createEnv('/stage_01_build_solution_planner_01b/code.html', '?matter_id=MAT-20261226-001', async (url, opts) => {
    if (url === '/api/stage01b/score') {
      const b = JSON.parse(opts.body || '{}');
      const score = Math.round((b.margin * 0.4 + b.repeatability * 0.35 + b.speed * 0.25) * 10) / 10;
      const verdict = score >= 70 ? 'PILOT_PASS' : 'HOLD_REVIEW';
      const factors = { margin: b.margin, repeatability: b.repeatability, speed: b.speed };
      const st = {
        matter_id: b.matter_id,
        updated_at: '2026-12-30T10:05:00Z',
        viability_score: score,
        viability_factors: factors,
        gates: { '01b': verdict }
      };
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ score, verdict, factors, state: st })
      };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  });

  const metricScore = env.register('span', 's01-metric-mom-score', '— / 100');
  const metricVerdict = env.register('span', 's01-metric-mom-verdict', 'NOT RUN');
  const badge = env.register('span', 's01-mom-badge', 'NOT RUN · PENDING');
  const weighted = env.register('span', 's01-mom-weighted', '— / 100');
  const marginIn = env.register('input', 's01-mom-margin');
  const repeatIn = env.register('input', 's01-mom-repeatability');
  const speedIn = env.register('input', 's01-mom-speed');
  const runBtn = env.register('button', 's01-mom-run-btn', 'Run Viability Score');

  env.load('flightdeck-core.js');
  env.load('flightdeck-stages.js');
  env.sandbox.wireHeaderShell = () => {};
  env.sandbox.saveLocalOnly({
    matter_id: 'MAT-20261226-001',
    viability_score: null,
    viability_factors: null,
    gates: { '01b': 'PILOT_PASS' }
  });

  // 1. Unscored matter stays clean (no 0.0 / HOLD_REVIEW)
  env.sandbox.hydrateStage01Telemetry(env.sandbox.loadState());
  const unscored = {
    metricScore: metricScore.textContent,
    metricVerdict: metricVerdict.textContent,
    badge: badge.textContent,
    weighted: weighted.textContent,
    margin: marginIn.value,
    repeat: repeatIn.value,
    speed: speedIn.value,
    disabled: runBtn.disabled
  };

  // 2. Scored matter hydrates all tiles + unfocused inputs, preserves focused input
  marginIn.value = '99';
  env.doc.activeElement = marginIn;
  env.sandbox.hydrateStage01Telemetry({
    matter_id: 'MAT-20261226-001',
    viability_score: 79.3,
    viability_factors: { margin: 82, repeatability: 78, speed: 75 },
    gates: { '01b': 'PILOT_PASS' }
  });
  const scoredFocused = {
    metricScore: metricScore.textContent,
    metricVerdict: metricVerdict.textContent,
    badge: badge.textContent,
    badgeClass: badge.className,
    weighted: weighted.textContent,
    margin: marginIn.value,
    repeat: repeatIn.value,
    speed: speedIn.value
  };

  // Unfocus and re-hydrate to verify margin populates
  env.doc.activeElement = null;
  env.sandbox.hydrateStage01Telemetry({
    matter_id: 'MAT-20261226-001',
    viability_score: 79.3,
    viability_factors: { margin: 82, repeatability: 78, speed: 75 },
    gates: { '01b': 'PILOT_PASS' }
  });
  const marginAfterBlur = marginIn.value;

  // 3. Frozen matter disables button
  env.sandbox.hydrateStage01Telemetry({
    matter_id: 'MAT-20261226-001',
    frozenRelease: true,
    viability_score: null,
    viability_factors: null,
    gates: {}
  });
  const frozenDisabled = runBtn.disabled;
  runBtn.disabled = false;

  // 4. Wiring Run Viability Score button submits POST /api/stage01b/score, syncs updated_at, and hydrates result
  env.sandbox.saveLocalOnly({ matter_id: 'MAT-20261226-001', frozenRelease: false, gates: {} });
  env.sandbox.setMatterUpdatedAt('MAT-20261226-001', '2026-12-30T10:00:00Z');
  env.load('flightdeck-actions.js');
  marginIn.value = '60';
  repeatIn.value = '50';
  speedIn.value = '40';
  runBtn.click();
  await new Promise(r => setTimeout(r, 30));

  const scoreCalls = env.calls.filter(c => c.url === '/api/stage01b/score');
  const afterSubmit = {
    callCount: scoreCalls.length,
    reqBody: scoreCalls.length ? JSON.parse(scoreCalls[0].body) : null,
    metricScore: metricScore.textContent,
    metricVerdict: metricVerdict.textContent,
    badge: badge.textContent,
    badgeClass: badge.className,
    weighted: weighted.textContent,
    persistedScore: env.sandbox.loadState().viability_score,
    persistedFactors: env.sandbox.loadState().viability_factors,
    syncedUpdatedAt: env.sandbox.getMatterSyncMeta('MAT-20261226-001').updated_at
  };

  // 5. Remote snapshot normalization preserves viability_score (including 0 and null) and viability_factors
  const normZero = env.sandbox._normalizeServerSnapshotForHydration({
    matter_id: 'MAT-20261226-001',
    viability_score: 0,
    viability_factors: { margin: 0, repeatability: 0, speed: 0 },
    gates: { '01b': 'HOLD_REVIEW' }
  });
  const normNull = env.sandbox._normalizeServerSnapshotForHydration({
    matter_id: 'MAT-20261226-001',
    viability_score: null,
    viability_factors: null,
    gates: {}
  });

  process.stdout.write(JSON.stringify({
    unscored,
    scoredFocused,
    marginAfterBlur,
    frozenDisabled,
    afterSubmit,
    normZero: { score: normZero.viability_score, factors: normZero.viability_factors },
    normNull: { score: normNull.viability_score, factors: normNull.viability_factors }
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["unscored"] == {
        "metricScore": "— / 100",
        "metricVerdict": "NOT RUN",
        "badge": "NOT RUN · PENDING",
        "weighted": "— / 100",
        "margin": "",
        "repeat": "",
        "speed": "",
        "disabled": False,
    }
    assert "bg-tertiary-container" in out["scoredFocused"].pop("badgeClass")
    assert out["scoredFocused"] == {
        "metricScore": "79.3 / 100",
        "metricVerdict": "PILOT PASS",
        "badge": "79.3 / 100 · PILOT PASS",
        "weighted": "79.3 / 100",
        "margin": "99",
        "repeat": "78",
        "speed": "75",
    }
    assert out["marginAfterBlur"] == "82"
    assert out["frozenDisabled"] is True
    hold_badge_cls = out["afterSubmit"].pop("badgeClass")
    assert "bg-secondary-container" in hold_badge_cls
    assert "text-on-secondary-container" in hold_badge_cls
    assert "border-secondary" in hold_badge_cls
    assert out["afterSubmit"] == {
        "callCount": 1,
        "reqBody": {"matter_id": "MAT-20261226-001", "margin": 60, "repeatability": 50, "speed": 40},
        "metricScore": "51.5 / 100",
        "metricVerdict": "HOLD REVIEW",
        "badge": "51.5 / 100 · HOLD REVIEW",
        "weighted": "51.5 / 100",
        "persistedScore": 51.5,
        "persistedFactors": {"margin": 60, "repeatability": 50, "speed": 40},
        "syncedUpdatedAt": "2026-12-30T10:05:00Z",
    }
    assert out["normZero"] == {"score": 0, "factors": {"margin": 0, "repeatability": 0, "speed": 0}}
    assert out["normNull"] == {"score": None, "factors": None}
