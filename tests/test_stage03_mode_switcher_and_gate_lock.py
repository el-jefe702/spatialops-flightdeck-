"""Regression tests for Stage 03 query-param routing, single-focus mode switcher, and Mode 2 gate lock."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
STAGE03_HTML = DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html"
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


def test_stage03_html_uses_single_focus_switcher_and_live_prereqs() -> None:
    html = STAGE03_HTML.read_text(encoding="utf-8")

    # Single-focus mode switcher and tabpanels
    assert 'id="stage03-mode-switcher"' in html
    assert 'role="tablist"' in html
    assert 'id="stage03-tab-m1"' in html
    assert 'id="stage03-tab-m2"' in html
    assert 'id="stage03-tab-m2-lock-icon"' in html
    assert 'id="mode-1"' in html
    assert 'id="mode-2"' in html
    assert "lg:grid-cols-2" not in html

    # No hardcoded VERIFIED deliverable row
    assert "Final Deliverables Verified" not in html
    assert ">VERIFIED<" not in html

    # Live prerequisite checklist and disabled Mode 2 buttons
    assert 'id="stage03-m2-prereq-list"' in html
    assert 'id="stage03-prereq-03-m1"' in html
    assert 'id="stage03-prereq-02"' in html
    assert 'id="stage03-prereq-02c"' in html
    assert 'id="stage03-m2-next-stage-link"' in html
    assert 'id="fd-s03m2-preview-stage-btn"' in html
    assert 'id="fd-s03m2-advance-btn"' in html
    assert 'id="gmail-draft-preview"' in html
    assert "MANUAL SEND ONLY" in html
    assert 'id="active-quote-total"' in html
    assert 'id="m1-pilot-zero"' in html


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03_routes_and_mode_detection_query_precedence() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function evalDetect(search, hash) {{
  const sandbox = {{
    window: {{
      location: {{
        pathname: '/stage_03_rev_invoicer_mode_1_mode_2/code.html',
        search: search || '',
        hash: hash || '',
        href: 'http://localhost/stage_03_rev_invoicer_mode_1_mode_2/code.html' + (search || '') + (hash || '')
      }},
      localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }}
    }},
    document: {{ querySelectorAll: () => [], getElementById: () => null }},
    URLSearchParams,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }}
  }};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox);
  return {{
    routeM1: vm.runInContext("STAGE_ROUTES['03-m1']", sandbox),
    routeM2: vm.runInContext("STAGE_ROUTES['03-m2']", sandbox),
    viewKey: sandbox.detectCurrentViewKey(),
    mode: sandbox.detectStage03Mode()
  }};
}}

const res = {{
  query1: evalDetect('?mode=1', ''),
  query2: evalDetect('?mode=2', ''),
  queryOverridesHash: evalDetect('?mode=1', '#mode-2'),
  legacyHash2: evalDetect('', '#mode-2'),
  legacyHash1: evalDetect('', '#mode-1'),
  defaultNone: evalDetect('', '')
}};
process.stdout.write(JSON.stringify(res) + '\\n');
"""
    out = _run_node(script)
    assert out["query1"]["routeM1"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1"
    assert out["query1"]["routeM2"] == "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2"
    assert out["query1"]["viewKey"] == "03-m1"
    assert out["query2"]["viewKey"] == "03-m2"
    assert out["queryOverridesHash"]["viewKey"] == "03-m1"
    assert out["legacyHash2"]["viewKey"] == "03-m2"
    assert out["legacyHash1"]["viewKey"] == "03-m1"
    assert out["defaultNone"]["viewKey"] == "03-m1"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage03_mode2_prerequisite_gate_lock_and_unlock() -> None:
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
    click() {{ (this.listeners['click'] || []).forEach(fn => fn.call(this, {{ currentTarget: this, target: this, preventDefault() {{}} }})); }},
    querySelectorAll() {{ return []; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

async function runCase(gates, fetchOk) {{
  const storage = {{}};
  let fetchCalls = 0;
  const fetchImpl = async (url) => {{
    if (url === '/api/stage03m2/invoice') fetchCalls++;
    return fetchOk
      ? {{ ok: true, status: 200, text: async () => JSON.stringify({{ invoice_pdf: 'INV-TEST.pdf' }}) }}
      : {{ ok: false, status: 500, text: async () => JSON.stringify({{ error: 'compile_failed' }}) }};
  }};
  const body = createElement('body');
  const stageBtn = createElement('button', 'fd-s03m2-preview-stage-btn');
  stageBtn.textContent = 'Preview & Stage Invoice';
  const advBtn = createElement('button', 'fd-s03m2-advance-btn');
  advBtn.disabled = true;
  advBtn.textContent = 'Advance to Stage 04';
  body.appendChild(stageBtn);
  body.appendChild(advBtn);

  const byId = {{ 'fd-s03m2-preview-stage-btn': stageBtn, 'fd-s03m2-advance-btn': advBtn }};
  const win = {{
    location: {{
      pathname: '/stage_03_rev_invoicer_mode_1_mode_2/code.html',
      search: '?mode=2',
      hash: '',
      href: 'http://localhost/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2'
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
    createElement: (t) => createElement(t),
    getElementById: id => byId[id] || body.children.find(c => c.id === id) || null,
    querySelector: () => null,
    querySelectorAll: sel => sel === 'button, a' || sel === 'button' ? [stageBtn, advBtn] : [],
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
    mountStage03QuoteCalculator() {{}},
    mountStage03ModeSwitcher() {{}}
  }};
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), sandbox);
  sandbox.saveLocalOnly({{ selectedStage: '03-m2', gates }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), sandbox);

  const disabledBeforeClick = stageBtn.disabled;
  const prereq = sandbox.evaluateStage03Mode2Prerequisites(sandbox.loadState());
  stageBtn.click();
  await new Promise(r => setTimeout(r, 350));
  const advDisabledAfterStage = advBtn.disabled;
  if (!advBtn.disabled) {{
    advBtn.click();
    await new Promise(r => setTimeout(r, 250));
  }}
  const toast = doc.getElementById('flightdeck-toast');
  return {{
    prereqAllPassed: prereq.allPassed,
    mode2TabLocked: prereq.mode2TabLocked,
    nextIncomplete: prereq.nextIncomplete ? prereq.nextIncomplete.key : null,
    disabledBeforeClick,
    disabledAfterClick: stageBtn.disabled,
    advDisabledAfterStage,
    fetchCalls,
    finalHref: win.location.href,
    finalStage: sandbox.loadState().selectedStage,
    toastTone: toast ? toast.dataset.tone : '',
    toastText: toast ? toast.textContent : ''
  }};
}}

(async () => {{
  const seededDefault = await runCase({{ '03-m1': 'UNAPPROVED', '02': 'ACTIVE', '02c': 'PASS' }}, true);
  const missing02c = await runCase({{ '03-m1': 'APPROVED', '02': 'FILES_PRODUCED', '02c': 'PASS' }}, true);
  const allApprovedSuccess = await runCase({{ '03-m1': 'APPROVED', '02': 'APPROVED', '02c': 'APPROVED' }}, true);
  const allApprovedFail = await runCase({{ '03-m1': 'PILOT_ZERO', '02': 'FILES_PRODUCED', '02c': 'APPROVED' }}, false);
  process.stdout.write(JSON.stringify({{ seededDefault, missing02c, allApprovedSuccess, allApprovedFail }}) + '\\n');
}})();
"""
    out = _run_node(script)

    # Seeded default matter: locked, zero API calls, stays on 03-m2
    assert out["seededDefault"]["prereqAllPassed"] is False
    assert out["seededDefault"]["mode2TabLocked"] is True
    assert out["seededDefault"]["nextIncomplete"] == "03-m1"
    assert out["seededDefault"]["disabledBeforeClick"] is True
    assert out["seededDefault"]["disabledAfterClick"] is True
    assert out["seededDefault"]["fetchCalls"] == 0
    assert "stage_04_" not in out["seededDefault"]["finalHref"]
    assert out["seededDefault"]["toastTone"] == "error"

    # 03-m1 and 02 done, 02c still PASS (not APPROVED): still locked
    assert out["missing02c"]["prereqAllPassed"] is False
    assert out["missing02c"]["mode2TabLocked"] is True
    assert out["missing02c"]["nextIncomplete"] == "02c"
    assert out["missing02c"]["disabledBeforeClick"] is True
    assert out["missing02c"]["fetchCalls"] == 0

    # All approved + API ok: enabled, calls API, enables Advance to Stage 04, and advances
    assert out["allApprovedSuccess"]["prereqAllPassed"] is True
    assert out["allApprovedSuccess"]["mode2TabLocked"] is False
    assert out["allApprovedSuccess"]["disabledBeforeClick"] is False
    assert out["allApprovedSuccess"]["advDisabledAfterStage"] is False
    assert out["allApprovedSuccess"]["fetchCalls"] == 1
    assert out["allApprovedSuccess"]["finalStage"] == "04"
    assert "/stage_04_drive_catalog_architect/code.html" in out["allApprovedSuccess"]["finalHref"]

    # All approved + API 500: stays on 03-m2, keeps Advance disabled, shows error toast
    assert out["allApprovedFail"]["prereqAllPassed"] is True
    assert out["allApprovedFail"]["advDisabledAfterStage"] is True
    assert out["allApprovedFail"]["fetchCalls"] == 1
    assert out["allApprovedFail"]["finalStage"] == "03-m2"
    assert "stage_04_" not in out["allApprovedFail"]["finalHref"]
    assert out["allApprovedFail"]["toastTone"] == "error"
