"""Regression tests for strict cleared-gate allowlist, empty-workspace Pipeline Rail state,
and Stage 01 / Stage 03 / Stage 05 inline empty placeholders."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
STAGE01_HTML = DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html"
STAGE03_HTML = DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html"
STAGE05_HTML = DASHBOARD_DIR / "stage_05_self_improvement_architect" / "code.html"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for JS verification"
    proc = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


_NODE_DOM_HARNESS = f"""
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

function matchSimpleSelector(el, sel) {{
  sel = sel.trim();
  if (!sel) return false;
  if (sel.includes(' ')) {{
    const parts = sel.split(/\\s+/).filter(Boolean);
    const last = parts[parts.length - 1];
    if (!matchSimpleSelector(el, last)) return false;
    let cur = el.parentElement;
    for (let i = parts.length - 2; i >= 0; i--) {{
      let matched = false;
      while (cur) {{
        if (matchSimpleSelector(cur, parts[i])) {{ matched = true; cur = cur.parentElement; break; }}
        cur = cur.parentElement;
      }}
      if (!matched) return false;
    }}
    return true;
  }}
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) {{
    const m = sel.match(/^\\.([a-zA-Z0-9_-]+)(?:\\[([a-zA-Z0-9_-]+)="([^"]*)"\\])?$/);
    if (m) {{
      if (!el.classList || !el.classList.contains(m[1])) return false;
      if (m[2]) {{
        const attrVal = m[2].startsWith('data-')
          ? el.dataset[m[2].slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())]
          : el.getAttribute(m[2]);
        return attrVal === m[3];
      }}
      return true;
    }}
    return el.classList && el.classList.contains(sel.slice(1));
  }}
  if (sel.startsWith('[') && sel.endsWith(']')) {{
    const inner = sel.slice(1, -1);
    const eqIdx = inner.indexOf('=');
    if (eqIdx > 0) {{
      const k = inner.slice(0, eqIdx);
      const v = inner.slice(eqIdx + 1).replace(/^"|"$/g, '');
      return el.getAttribute(k) === v;
    }}
    return Object.prototype.hasOwnProperty.call(el.attributes, inner);
  }}
  if (sel.includes('.')) {{
    const [tag, ...classes] = sel.split('.');
    if (tag && el.tagName !== tag.toUpperCase()) return false;
    return classes.every(c => el.classList && el.classList.contains(c));
  }}
  return el.tagName === sel.toUpperCase();
}}

function matchSelector(el, sel) {{
  return sel.split(',').some(part => matchSimpleSelector(el, part));
}}

function walkAll(root, sel, acc) {{
  for (const c of (root.children || [])) {{
    if (matchSelector(c, sel)) acc.push(c);
    walkAll(c, sel, acc);
  }}
  return acc;
}}

function createElement(tag) {{
  let _innerHTML = '';
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    _textContent: '',
    get textContent() {{
      if (this.children.length > 0 && !this._textContent) {{
        return this.children.map(c => c.textContent).join('');
      }}
      return this._textContent;
    }},
    set textContent(v) {{
      this._textContent = String(v == null ? '' : v);
      this.children = [];
    }},
    get innerHTML() {{ return _innerHTML; }},
    set innerHTML(v) {{
      _innerHTML = String(v || '');
      this.children = [];
      if (_innerHTML.includes('font-label') && _innerHTML.includes('font-mono')) {{
        const wrap = createElement('div');
        wrap.appendChild(createElement('span'));
        wrap.appendChild(createElement('span'));
        const pill = createElement('span');
        this.appendChild(wrap);
        this.appendChild(pill);
      }}
    }},
    value: '',
    href: '',
    disabled: false,
    hidden: false,
    style: {{}},
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{
      this.attributes[k] = String(v);
      if (k.startsWith('data-')) {{
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(v);
      }}
    }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }},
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
    remove() {{
      if (this.parentElement) {{
        this.parentElement.children = this.parentElement.children.filter(c => c !== this);
        this.parentElement = null;
      }}
    }},
    closest(sel) {{
      let cur = this;
      while (cur) {{
        if (matchSelector(cur, sel)) return cur;
        cur = cur.parentElement;
      }}
      return null;
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    querySelector(sel) {{
      if (sel === ':scope > span:last-child') {{
        const spans = this.children.filter(c => c.tagName === 'SPAN');
        return spans.length ? spans[spans.length - 1] : null;
      }}
      if (sel === 'span:first-child') {{
        const spans = this.children.filter(c => c.tagName === 'SPAN');
        return spans.length ? spans[0] : null;
      }}
      if (sel === 'span:last-child') {{
        const spans = this.children.filter(c => c.tagName === 'SPAN');
        return spans.length ? spans[spans.length - 1] : null;
      }}
      const all = walkAll(this, sel, []);
      return all.length ? all[0] : null;
    }},
    querySelectorAll(sel) {{
      if (sel === ':scope > div > span') {{
        const out = [];
        this.children.filter(c => c.tagName === 'DIV').forEach(d => {{
          d.children.filter(c => c.tagName === 'SPAN').forEach(s => out.push(s));
        }});
        return out;
      }}
      return walkAll(this, sel, []);
    }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

function createEnv(pathname) {{
  const storage = {{}};
  const byId = {{}};
  const body = createElement('body');
  const main = createElement('main');
  main.id = 'main-content';
  body.appendChild(main);
  byId['main-content'] = main;

  function register(tag, id, parent) {{
    const el = createElement(tag);
    if (id) {{
      el.id = id;
      byId[id] = el;
    }}
    (parent || main).appendChild(el);
    return el;
  }}

  const doc = {{
    readyState: 'complete',
    body,
    createElement,
    getElementById(id) {{
      if (byId[id] && (byId[id] === main || byId[id].parentElement !== null)) return byId[id];
      const found = body.querySelector('#' + id);
      if (found) return found;
      return null;
    }},
    querySelector(sel) {{ return body.querySelector(sel); }},
    querySelectorAll(sel) {{ return body.querySelectorAll(sel); }},
    addEventListener() {{}},
    register
  }};

  const win = {{
    location: {{ pathname, search: '', hash: '', href: 'http://localhost' + pathname }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    sessionStorage: {{ getItem() {{ return null; }}, setItem() {{}}, removeItem() {{}} }},
    history: {{ replaceState() {{}}, pushState() {{}} }},
    matchMedia() {{ return {{ matches: false, addEventListener() {{}}, addListener() {{}} }}; }},
    addEventListener() {{}},
    setTimeout,
    clearTimeout
  }};

  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: async () => ({{ ok: true, status: 200, text: async () => '{{}}', json: async () => ({{}}) }}),
    setTimeout,
    clearTimeout,
    setInterval() {{ return 0; }},
    clearInterval() {{}},
    Promise, JSON, Object, Array, Number, String, Boolean, Math, Date, RegExp, Error, Set, Map,
    URL, URLSearchParams, encodeURIComponent, decodeURIComponent, isNaN, parseInt, parseFloat,
    navigator: {{ onLine: true, serviceWorker: null }}
  }};
  win.window = win;
  win.document = doc;
  const ctx = vm.createContext(sandbox);
  for (const name of ['flightdeck-core.js', 'flightdeck-shell.js', 'flightdeck-stages.js']) {{
    vm.runInContext(fs.readFileSync(ASSETS + '/' + name, 'utf8'), ctx, {{ filename: name }});
  }}
  return {{ ctx, doc, win, main, register }};
}}
"""


def test_stage01_stage03_stage05_html_have_no_hardcoded_demo_rows_or_quotes() -> None:
    s01 = STAGE01_HTML.read_text(encoding="utf-8")
    for forbidden in ("FACT-015", "FACT-016", "FACT-001", "FACT-008"):
        assert forbidden not in s01, f"Stage 01 HTML must not contain static demo {forbidden}"
    assert 'class="fact-row' not in s01, "Stage 01 HTML must not contain static .fact-row items"
    assert 'id="s01-fact-ledger-list"' in s01
    assert 'id="s01-fact-ledger-empty"' in s01

    s03 = STAGE03_HTML.read_text(encoding="utf-8")
    for forbidden in ("$4,800.00", "$3,600.00", "$2,400.00", "$1,420.00", "-$1,200.00"):
        assert forbidden not in s03, f"Stage 03 HTML must not contain static quote total {forbidden}"
    assert 'id="fd-s03-sticky-bar"' in s03, "Mobile sticky bar must be preserved"
    for btn_id in ("fd-s03-hold-btn", "fd-s03-approve-btn", "fd-s03-sticky-hold-btn", "fd-s03-sticky-approve-btn"):
        match = re.search(rf'<button[^>]*id="{btn_id}"[^>]*>', s03)
        assert match is not None, f"Stage 03 button #{btn_id} missing"
        tag = match.group(0)
        assert "disabled" in tag and 'aria-disabled="true"' in tag, (
            f"Stage 03 button #{btn_id} must be disabled by default until a matter is active"
        )

    s05 = STAGE05_HTML.read_text(encoding="utf-8")
    for forbidden in ("TRIAGE-P1-001", "TRIAGE-P2-001", "TRIAGE-P2-002", "TRIAGE-P3-001"):
        assert forbidden not in s05, f"Stage 05 HTML must not contain static demo {forbidden}"
    assert 'class="triage-item' not in s05, "Stage 05 HTML must not contain static .triage-item rows"
    assert 'id="stage05-triage-queue-list"' in s05
    assert 'id="stage05-triage-empty"' in s05
    assert 'id="stage05-release-manifest"' in s05


def test_pipeline_rail_empty_workspace_and_strict_cleared_gate_allowlist() -> None:
    script = _NODE_DOM_HARNESS + """
const env = createEnv('/pipeline.html');
const { ctx, register, main } = env;

const fill = register('div', 'fd-rail-progress-fill');
const bar = register('div', 'fd-rail-progress-bar');
const pctEl = register('span', 'fd-rail-progress-pct');
const preworkPill = register('span', 'prework-lock-pill');
const pilotPill = register('span', 'pilot-zero-pill');
const freezePill = register('span', 'freeze-ship-pill');

const cardM1 = register('article', 'card-03m1');
cardM1.className = 'stage-card';
cardM1.dataset.stage = '03-m1';
const grid = register('div', '', cardM1);
grid.className = 'grid grid-cols-2';
for (let i = 0; i < 4; i++) register('span', '', grid);

// 1. Empty workspace
const emptyState = {
  matter_id: '',
  entity: 'SpatialOps',
  isolated: true,
  selectedStage: '03-m1',
  gates: { '00': 'CLEARED', '01': 'PENDING', '03-m1': 'UNAPPROVED', '02': 'PENDING', '02c': 'PENDING', '03-m2': 'DRAFT_READY', '04': 'DRAFT_V1_1', '05': 'TRIAGE_OPEN' }
};
ctx.refreshRailGateBadges(emptyState);
ctx.refreshRailQuotePills(emptyState);

const emptyRes = {
  width: fill.style.width,
  ariaNow: bar.getAttribute('aria-valuenow'),
  pctText: pctEl.textContent,
  pilotPill: pilotPill.textContent,
  freezePill: freezePill.textContent,
  quoteSpans: grid.children.map(s => s.textContent),
  m1Rows: ctx.buildInspectorChecklistRows('03-m1', emptyState, null),
  m1Json: ctx.buildInspectorStageJson('03-m1', emptyState, null),
  allEmptyBadges: ['00', '01', '01b', '03-m1', '02', '02b', '02c', '03-m2', '04', '05'].flatMap(
    k => ctx.buildInspectorChecklistRows(k, emptyState, null).map(r => r.badge)
  )
};

// 2. Blocked active matter (blocked at 03-m1, downstream PENDING / DRAFT_READY / DRAFT_V1_1 / TRIAGE_OPEN)
const blockedState = {
  matter_id: 'MAT-20261216-001',
  entity: 'SpatialOps',
  isolated: true,
  selectedStage: '03-m1',
  gates: {
    '00': 'LOCKED',
    '01': 'PREWORK_LOCKED',
    '03-m1': 'UNAPPROVED',
    '02': 'PENDING',
    '02c': 'PENDING',
    '03-m2': 'DRAFT_READY',
    '04': 'DRAFT_V1_1',
    '05': 'TRIAGE_OPEN'
  }
};
ctx.refreshRailGateBadges(blockedState);
const blockedPct = pctEl.textContent;

// 3. Active matter with zero explicitly cleared gates
const zeroClearedState = {
  matter_id: 'MAT-20261216-002',
  entity: 'SpatialOps',
  isolated: true,
  selectedStage: '00',
  gates: {
    '00': 'PENDING',
    '01': 'PENDING',
    '03-m1': 'UNAPPROVED',
    '02': 'PENDING',
    '02c': 'PENDING',
    '03-m2': 'DRAFT_READY',
    '04': 'DRAFT_V1_1',
    '05': 'TRIAGE_OPEN'
  }
};
ctx.refreshRailGateBadges(zeroClearedState);
const zeroClearedPct = pctEl.textContent;

// 4. Fully cleared matter across allowlisted verdicts
const fullClearedState = {
  matter_id: 'MAT-20261216-003',
  entity: 'SpatialOps',
  isolated: true,
  selectedStage: '05',
  gates: {
    '00': 'LOCKED',
    '01': 'SPECS_LOCKED',
    '03-m1': 'APPROVED',
    '02': 'VERIFIED',
    '02c': 'PASS',
    '03-m2': 'APPROVED',
    '04': 'COMMITTED',
    '05': 'SHIPPED'
  }
};
ctx.refreshRailGateBadges(fullClearedState);
const fullClearedPct = pctEl.textContent;

console.log(JSON.stringify({ emptyRes, blockedPct, zeroClearedPct, fullClearedPct }));
"""
    data = _run_node(script)
    empty = data["emptyRes"]
    assert empty["width"] == "0%"
    assert empty["ariaNow"] == "0"
    assert empty["pctText"] == "0%"
    assert empty["pilotPill"] == "NO QUOTE ACTIVE"
    assert empty["freezePill"] == "NO MATTER"
    assert empty["quoteSpans"] == ["Full: —", "Partner -25%: —", "F&F -50%: —", "Floor: —"]
    assert all(b in ("NO MATTER", "—") for b in empty["allEmptyBadges"])
    assert not any(b in ("PASS", "VERIFIED", "$3,600.00") for b in empty["allEmptyBadges"])
    assert empty["m1Json"]["gate_verdict"] == "NO_MATTER"
    assert empty["m1Json"]["quote_usd"] == 0
    assert empty["m1Json"]["full_value_usd"] == 0

    assert data["blockedPct"] == "25%"
    assert data["zeroClearedPct"] == "0%"
    assert data["fullClearedPct"] == "100%"


def test_stage01_stage03_stage05_runtime_empty_and_active_hydration() -> None:
    # Stage 01
    s01_script = _NODE_DOM_HARNESS + """
const env = createEnv('/stage_01_build_solution_planner_01b/code.html');
const { ctx, register } = env;
const list = register('div', 's01-fact-ledger-list');
const lockedCount = register('span', 's01-metric-locked-count');
const openCount = register('span', 's01-metric-open-count');
const filterOpen = register('button', 's01-filter-open');
const filterLocked = register('button', 's01-filter-locked');

ctx.hydrateStage01Telemetry({ matter_id: '', gates: { '01': 'PENDING' } });
const emptySnap = {
  factRows: list.querySelectorAll('.fact-row').length,
  hasEmpty: Boolean(list.querySelector('#s01-fact-ledger-empty')),
  lockedText: lockedCount.textContent,
  openText: openCount.textContent,
  filterOpen: filterOpen.textContent,
  filterLocked: filterLocked.textContent
};

ctx.hydrateStage01Telemetry({
  matter_id: 'MAT-20261228-001',
  gates: { '01': 'SPECS_LOCKED' },
  discovery_json: JSON.stringify({
    questions: [
      { id: 'FACT-001', question: 'Confirm enclosure dimensions', answer: '120x80x40mm' },
      { id: 'FACT-002', question: 'Confirm finish color', answer: '' }
    ]
  })
});
const activeSnap = {
  factRows: list.querySelectorAll('.fact-row').length,
  hasEmpty: Boolean(list.querySelector('#s01-fact-ledger-empty')),
  lockedText: lockedCount.textContent,
  openText: openCount.textContent,
  statuses: list.querySelectorAll('.fact-row').map(r => r.dataset.status)
};
console.log(JSON.stringify({ emptySnap, activeSnap }));
"""
    s01 = _run_node(s01_script)
    assert s01["emptySnap"]["factRows"] == 0
    assert s01["emptySnap"]["hasEmpty"] is True
    assert s01["emptySnap"]["lockedText"] == "0 Locked"
    assert s01["emptySnap"]["openText"] == "0 Open"
    assert s01["activeSnap"]["factRows"] == 2
    assert s01["activeSnap"]["hasEmpty"] is False
    assert s01["activeSnap"]["statuses"] == ["LOCKED", "OPEN"]

    # Stage 03
    s03_script = _NODE_DOM_HARNESS + """
const env = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html');
const { ctx, register } = env;
const subtotal = register('span', 'fd-sum-subtotal');
const netTotal = register('span', 'active-quote-total');
const stickyTotal = register('span', 'fd-s03-sticky-total');
const holdBtn = register('button', 'fd-s03-hold-btn');
const approveBtn = register('button', 'fd-s03-approve-btn');
const stickyHoldBtn = register('button', 'fd-s03-sticky-hold-btn');
const stickyApproveBtn = register('button', 'fd-s03-sticky-approve-btn');
const tierBtn = register('button', 'tier-full');
tierBtn.className = 'tier-btn';
tierBtn.dataset.tier = 'FULL';
register('span', '', tierBtn).textContent = 'Full Value';
const tierVal = register('span', '', tierBtn);

ctx.refreshStage03PricingUI({ matter_id: '', entity: 'SpatialOps', gates: { '03-m1': 'UNAPPROVED' } });
const emptyS03 = {
  subtotal: subtotal.textContent,
  netTotal: netTotal.textContent,
  stickyTotal: stickyTotal.textContent,
  tierVal: tierVal.textContent,
  disabled: [holdBtn.disabled, approveBtn.disabled, stickyHoldBtn.disabled, stickyApproveBtn.disabled],
  ariaDisabled: [
    holdBtn.getAttribute('aria-disabled'),
    approveBtn.getAttribute('aria-disabled'),
    stickyHoldBtn.getAttribute('aria-disabled'),
    stickyApproveBtn.getAttribute('aria-disabled')
  ]
};

ctx.refreshStage03PricingUI({
  matter_id: 'MAT-20261228-001',
  entity: 'SpatialOps',
  pricing_tier: 'PARTNER_25',
  full_value_usd: 4800,
  gates: { '03-m1': 'UNAPPROVED' }
});
const activeS03 = {
  subtotal: subtotal.textContent,
  netTotal: netTotal.textContent,
  stickyTotal: stickyTotal.textContent,
  tierVal: tierVal.textContent,
  disabled: [holdBtn.disabled, approveBtn.disabled, stickyHoldBtn.disabled, stickyApproveBtn.disabled]
};
console.log(JSON.stringify({ emptyS03, activeS03 }));
"""
    s03 = _run_node(s03_script)
    assert s03["emptyS03"]["subtotal"] == "$0.00"
    assert s03["emptyS03"]["netTotal"] == "$0.00"
    assert s03["emptyS03"]["stickyTotal"] == "$0.00"
    assert s03["emptyS03"]["tierVal"] == "—"
    assert s03["emptyS03"]["disabled"] == [True, True, True, True]
    assert s03["emptyS03"]["ariaDisabled"] == ["true", "true", "true", "true"]
    assert s03["activeS03"]["subtotal"] == "$4,800.00"
    assert s03["activeS03"]["netTotal"] == "$3,600.00"
    assert s03["activeS03"]["disabled"] == [False, False, False, False]

    # Stage 05
    s05_script = _NODE_DOM_HARNESS + """
const env = createEnv('/stage_05_self_improvement_architect/code.html');
const { ctx, win, register } = env;
const p1 = register('span', 'stage05-p1-count');
const p2 = register('span', 'stage05-p2-count');
const p3 = register('span', 'stage05-p3-count');
const queue = register('div', 'stage05-triage-queue-list');
const manifest = register('pre', 'stage05-release-manifest');
manifest.textContent = '{}';

ctx.hydrateDynamicMatterDOM({ matter_id: '', entity: 'SpatialOps', isolated: true, gates: { '05': 'TRIAGE_OPEN' } });
const emptyS05 = {
  p1: p1.textContent,
  p2: p2.textContent,
  p3: p3.textContent,
  triageRows: queue.querySelectorAll('.triage-item').length,
  hasEmpty: Boolean(queue.querySelector('#stage05-triage-empty'))
};

win.__fdLastRemoteTriageByMatter = {
  'MAT-20261228-001': [
    { id: 'MAT-20261228-001-TRIAGE-P1-001', priority: 'P1', title: 'Live P1 check', detail: 'Check webhook', status: 'OPEN' }
  ]
};
ctx.hydrateDynamicMatterDOM({ matter_id: 'MAT-20261228-001', entity: 'SpatialOps', isolated: true, gates: { '05': 'TRIAGE_OPEN' } });
const activeS05 = {
  triageRows: queue.querySelectorAll('.triage-item').length,
  hasEmpty: Boolean(queue.querySelector('#stage05-triage-empty'))
};
console.log(JSON.stringify({ emptyS05, activeS05 }));
"""
    s05 = _run_node(s05_script)
    assert s05["emptyS05"] == {
        "p1": "0 OPEN",
        "p2": "0 QUEUED",
        "p3": "0 LOGGED",
        "triageRows": 0,
        "hasEmpty": True,
    }
    assert s05["activeS05"] == {"triageRows": 1, "hasEmpty": False}
