"""Targeted tests for Branding Studio template control consolidation, bidirectional
enablement sync, Templates-tab dirty-state tracking, and backward-compatible legacy fallbacks."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from backend.whitelabel import engine

DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for frontend JS unit tests"
    res = subprocess.run(
        [NODE_BIN, "-"],
        input=script,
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
      const want = force === undefined ? !has : Boolean(force);
      if (want) this.add(c); else this.remove(c);
      return want;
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
    value: '',
    href: '',
    src: '',
    type: '',
    checked: false,
    indeterminate: false,
    disabled: false,
    hidden: false,
    selected: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    style: {{ setProperty() {{}}, getPropertyValue() {{ return ''; }} }},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    removeAttribute(k) {{ delete this.attributes[k]; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    remove() {{
      if (this.parentElement) {{
        const idx = this.parentElement.children.indexOf(this);
        if (idx >= 0) this.parentElement.children.splice(idx, 1);
      }}
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      const ev = Object.assign({{ currentTarget: this, target: this, defaultPrevented: false, preventDefault() {{ this.defaultPrevented = true; }}, stopPropagation() {{}} }}, eventObj || {{}});
      fns.forEach(fn => fn.call(this, ev));
      return ev;
    }},
    click() {{ return this.dispatch('click'); }},
    querySelectorAll(sel) {{
      const out = [];
      function walk(node) {{
        (node.children || []).forEach(child => {{
          if (sel === '[data-schema-path]' && child.dataset && child.dataset.schemaPath) out.push(child);
          else if (sel === 'input.fd-template-switch' && child.tagName === 'INPUT' && child.classList.contains('fd-template-switch')) out.push(child);
          walk(child);
        }});
      }}
      walk(this);
      return out;
    }},
    querySelector(sel) {{
      const m = sel.match(/^\\[data-error-for="([^"]+)"\\]$/);
      if (m) {{
        let found = null;
        function walk(node) {{
          (node.children || []).forEach(child => {{
            if (!found && child.dataset && child.dataset.errorFor === m[1]) found = child;
            if (!found) walk(child);
          }});
        }}
        walk(this);
        return found;
      }}
      return null;
    }}
  }};
  el.classList = makeClassList(el);
  let _text = '';
  Object.defineProperty(el, 'textContent', {{
    configurable: true,
    get() {{ return _text; }},
    set(v) {{ _text = String(v == null ? '' : v); this.children = []; }}
  }});
  return el;
}}

function createStudioEnv(opts) {{
  const options = opts || {{}};
  const byId = {{}};
  const allTabs = [];
  function add(tag, id, init) {{
    const el = createElement(tag, id);
    if (init) Object.assign(el, init);
    byId[id] = el;
    return el;
  }}

  add('select', 'saved-tenants-select', {{ value: '' }});
  add('span', 'brand-unsaved-badge', {{ hidden: true }});
  add('div', 'brand-status-banner', {{ hidden: true }});
  add('input', 'input-brand-name', {{ value: 'Apex Field Systems' }});
  add('input', 'input-slug', {{ value: 'apex-field' }});
  add('input', 'input-workspace-title', {{ value: 'OPERATIONS COMMAND' }});
  add('input', 'input-domain', {{ value: 'ops.apexfield.example' }});
  add('input', 'input-tagline', {{ value: 'Deterministic Field Engineering' }});
  add('input', 'input-footer-label', {{ value: 'Apex Field Systems · Private Workspace' }});
  add('input', 'input-support-label', {{ value: 'noc@apexfield.example' }});
  add('input', 'input-site-base-url', {{ value: '' }});
  add('select', 'select-doc-template', {{ value: 'whitelabel_brand_kit' }});
  add('input', 'input-doc-footer-note', {{ value: '' }});
  add('input', 'input-site-cta', {{ value: '' }});
  add('span', 'step4-templates-enabled-count', {{ textContent: '0 / 11 enabled' }});
  add('button', 'btn-open-templates-tab', {{ textContent: 'Templates & PDF Preview →' }});

  const tabSchemas = add('button', 'tab-schemas', {{ className: 'fd-brand-tab' }});
  tabSchemas.dataset.tab = 'schemas';
  tabSchemas.dataset.step = '4';
  allTabs.push(tabSchemas);
  const tabTemplates = add('button', 'tab-templates', {{ className: 'fd-brand-tab' }});
  tabTemplates.dataset.tab = 'templates';
  allTabs.push(tabTemplates);
  add('div', 'panel-schemas', {{ hidden: false }});
  add('div', 'panel-templates', {{ hidden: true }});

  add('span', 'templates-enabled-count', {{ textContent: '0 / 3 enabled' }});
  add('input', 'toggle-enable-all-templates', {{ type: 'checkbox', checked: false }});
  add('div', 'template-switches-list');
  add('input', 'input-default-issuer-line', {{ value: '' }});
  add('select', 'select-default-classification', {{ value: 'CLIENT-ISOLATED' }});
  add('input', 'input-default-signatory-name', {{ value: '' }});
  add('input', 'input-default-signatory-title', {{ value: '' }});
  add('input', 'input-default-payment-terms', {{ value: '' }});
  add('span', 'template-unsaved-indicator', {{ hidden: true }});
  add('button', 'btn-save-template-defaults', {{ textContent: 'Save Template Defaults' }});

  add('select', 'template-select', {{ value: '' }});
  add('input', 'template-enabled-toggle', {{ type: 'checkbox', checked: false }});
  add('span', 'template-schema-badge', {{ textContent: 'Draft-07 Schema' }});
  add('p', 'template-description');
  add('div', 'template-validation-summary', {{ hidden: true }});
  add('div', 'template-schema-form');
  add('button', 'btn-save-per-template-defaults', {{ textContent: 'Save Schema Defaults' }});
  add('button', 'btn-preview-template-pdf', {{ textContent: 'Preview PDF' }});
  add('button', 'btn-reset-template-defaults', {{ textContent: 'Reset Defaults' }});

  const windowListeners = {{}};
  const storage = {{}};
  const confirmCalls = [];
  const apiCalls = [];

  const documentObj = {{
    readyState: 'complete',
    body: createElement('body'),
    documentElement: createElement('html'),
    head: createElement('head'),
    createElement(tag) {{ return createElement(tag); }},
    getElementById(id) {{ return byId[id] || null; }},
    querySelector() {{ return null; }},
    querySelectorAll(sel) {{
      if (sel === '.fd-brand-tab[data-tab]') return allTabs;
      if (sel === '.fd-brand-tab[data-step]') return [tabSchemas];
      return [];
    }},
    addEventListener() {{}}
  }};
  documentObj.body.dataset.brandingStudio = 'true';

  const windowObj = {{
    location: {{ pathname: '/branding.html', search: options.search || '', hostname: 'localhost', href: 'http://localhost/branding.html' }},
    addEventListener(evt, fn) {{
      if (!windowListeners[evt]) windowListeners[evt] = [];
      windowListeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const ev = Object.assign({{ defaultPrevented: false, returnValue: undefined, preventDefault() {{ this.defaultPrevented = true; }} }}, eventObj || {{}});
      (windowListeners[evt] || []).forEach(fn => fn(ev));
      return ev;
    }},
    URLSearchParams,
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
    document: documentObj,
    openConfirmModal(cfg) {{
      confirmCalls.push(cfg);
      return Promise.resolve(Boolean(options.confirmResult));
    }}
  }};

  const sandbox = {{
    window: windowObj,
    document: documentObj,
    localStorage: windowObj.localStorage,
    sessionStorage: windowObj.sessionStorage,
    URLSearchParams,
    console,
    setTimeout,
    clearTimeout,
    openConfirmModal: windowObj.openConfirmModal,
    apiFetch(url, fetchOpts) {{
      apiCalls.push({{ url, opts: fetchOpts || {{}} }});
      if (typeof options.apiHandler === 'function') {{
        return Promise.resolve(options.apiHandler(url, fetchOpts || {{}}));
      }}
      return Promise.resolve({{ ok: true, status: 200, data: {{}} }});
    }}
  }};
  windowObj.apiFetch = sandbox.apiFetch;
  sandbox.globalThis = windowObj;

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-branding.js', 'utf8'), sandbox, {{ filename: 'flightdeck-branding.js' }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-branding-ui.js', 'utf8'), sandbox, {{ filename: 'flightdeck-branding-ui.js' }});

  return {{ byId, windowObj, confirmCalls, apiCalls }};
}}
"""


def test_step4_html_cleanup_and_templates_unsaved_indicator() -> None:
    html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")

    # Removed redundant Step 4 inputs & schema grid
    for removed_id in (
        'id="document-schemas-grid"',
        'id="schemas-selected-count"',
        'id="input-doc-issuer"',
        'id="input-website-url"',
    ):
        assert removed_id not in html, f"Removed redundant element still present: {removed_id}"

    # Retained Step 4 fields + new active-template summary & Templates tab button
    for required_id in (
        'id="input-site-base-url"',
        'id="select-doc-template"',
        'id="input-doc-footer-note"',
        'id="input-site-cta"',
        'id="step4-templates-summary"',
        'id="step4-templates-enabled-count"',
        'id="btn-open-templates-tab"',
        'id="template-unsaved-indicator"',
        'id="btn-save-template-defaults"',
        'id="templates-enabled-count"',
        'id="toggle-enable-all-templates"',
        'id="template-switches-list"',
        'id="template-enabled-toggle"',
    ):
        assert required_id in html, f"Missing required element in branding.html: {required_id}"

    assert "Unsaved template changes" in html
    assert "Canonical source for active templates and document letterhead defaults." in html

    # Zero parent-brand marks in branding.html
    for forbidden in ("FlightDeck", "FieldIT", "SpatialOps", "SLCreations", "Defiant Fungi"):
        assert forbidden not in html, f"Parent brand mark leaked into branding.html: {forbidden}"


def test_js_bidirectional_sync_and_step4_templates_button() -> None:
    result = _run_node(
        _HARNESS
        + """
const catalog = [
  { name: 'discovery_brief', title: 'Discovery Brief', stage: '01', filename: 'discovery_brief.typ' },
  { name: 'field_runsheet', title: 'Field Runsheet', stage: 'general', filename: 'field_runsheet.typ' },
  { name: 'handoff_signoff', title: 'Handoff Sign-Off', stage: '04', filename: 'handoff_signoff.typ' }
];
const schemaPayload = {
  type: 'object',
  properties: {
    site_name: { type: 'string', title: 'Site Name', default: 'HQ' }
  }
};

const env = createStudioEnv({
  apiHandler(url, opts) {
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: catalog } };
    if (url.startsWith('/api/templates/defaults')) return { ok: true, status: 200, data: { defaults: {} } };
    if (url.includes('/schema')) return { ok: true, status: 200, data: schemaPayload };
    if (url.startsWith('/api/tenant/template-defaults') && (!opts.method || opts.method === 'GET')) {
      return {
        ok: true,
        status: 200,
        data: {
          enabled_templates: ['discovery_brief'],
          shared_defaults: { issuer_line: 'Apex Field Systems', default_classification: 'CLIENT-ISOLATED' }
        }
      };
    }
    if (url.startsWith('/api/tenant/template-defaults') && opts.method === 'PUT') {
      const body = JSON.parse(opts.body);
      return { ok: true, status: 200, data: body };
    }
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(() => {
  const out = {};
  // Step 4 button opens Templates & PDF Preview tab
  env.byId['btn-open-templates-tab'].click();
  out.tabTemplatesActive = env.byId['tab-templates'].classList.contains('is-active');
  out.panelTemplatesVisible = !env.byId['panel-templates'].hidden;
  out.panelSchemasHidden = env.byId['panel-schemas'].hidden;

  // Initial sync after load: discovery_brief is selected and enabled
  out.initialCount = env.byId['templates-enabled-count'].textContent;
  out.initialStep4Count = env.byId['step4-templates-enabled-count'].textContent;
  out.initialPerToggle = env.byId['template-enabled-toggle'].checked;

  // 1. Toggle switch in #template-switches-list off -> updates #template-enabled-toggle & counters
  const switches1 = env.byId['template-switches-list'].querySelectorAll('input.fd-template-switch');
  const discSwitch = switches1.find(cb => cb.dataset.templateName === 'discovery_brief');
  discSwitch.checked = false;
  discSwitch.dispatch('change');
  out.afterSwitchOffPerToggle = env.byId['template-enabled-toggle'].checked;
  out.afterSwitchOffCount = env.byId['templates-enabled-count'].textContent;
  out.afterSwitchOffStep4Count = env.byId['step4-templates-enabled-count'].textContent;

  // 2. Toggle #template-enabled-toggle on -> updates matching switch row & counters
  env.byId['template-enabled-toggle'].checked = true;
  env.byId['template-enabled-toggle'].dispatch('change');
  const switches2 = env.byId['template-switches-list'].querySelectorAll('input.fd-template-switch');
  const discSwitch2 = switches2.find(cb => cb.dataset.templateName === 'discovery_brief');
  out.afterPerToggleOnSwitchChecked = discSwitch2.checked;
  out.afterPerToggleOnRowEnabled = discSwitch2.parentElement.parentElement.classList.contains('is-enabled');
  out.afterPerToggleOnCount = env.byId['templates-enabled-count'].textContent;
  out.afterPerToggleOnStep4Count = env.byId['step4-templates-enabled-count'].textContent;

  // 3. Toggle #toggle-enable-all-templates on -> all 3 enabled & #template-enabled-toggle true
  env.byId['toggle-enable-all-templates'].checked = true;
  env.byId['toggle-enable-all-templates'].dispatch('change');
  out.afterEnableAllCount = env.byId['templates-enabled-count'].textContent;
  out.afterEnableAllPerToggle = env.byId['template-enabled-toggle'].checked;

  // 4. Toggle #toggle-enable-all-templates off -> 0 enabled & #template-enabled-toggle false
  env.byId['toggle-enable-all-templates'].checked = false;
  env.byId['toggle-enable-all-templates'].dispatch('change');
  out.afterDisableAllCount = env.byId['templates-enabled-count'].textContent;
  out.afterDisableAllPerToggle = env.byId['template-enabled-toggle'].checked;

  console.log(JSON.stringify(out));
}, 50);
"""
    )
    assert result["tabTemplatesActive"] is True
    assert result["panelTemplatesVisible"] is True
    assert result["panelSchemasHidden"] is True
    assert result["initialCount"] == "1 / 3 enabled"
    assert result["initialStep4Count"] == "1 / 3 enabled"
    assert result["initialPerToggle"] is True
    assert result["afterSwitchOffPerToggle"] is False
    assert result["afterSwitchOffCount"] == "0 / 3 enabled"
    assert result["afterSwitchOffStep4Count"] == "0 / 3 enabled"
    assert result["afterPerToggleOnSwitchChecked"] is True
    assert result["afterPerToggleOnRowEnabled"] is True
    assert result["afterPerToggleOnCount"] == "1 / 3 enabled"
    assert result["afterPerToggleOnStep4Count"] == "1 / 3 enabled"
    assert result["afterEnableAllCount"] == "3 / 3 enabled"
    assert result["afterEnableAllPerToggle"] is True
    assert result["afterDisableAllCount"] == "0 / 3 enabled"
    assert result["afterDisableAllPerToggle"] is False


def test_js_templates_dirty_state_guards_and_save_clearing() -> None:
    result = _run_node(
        _HARNESS
        + """
const catalog = [
  { name: 'discovery_brief', title: 'Discovery Brief', stage: '01', filename: 'discovery_brief.typ' },
  { name: 'field_runsheet', title: 'Field Runsheet', stage: 'general', filename: 'field_runsheet.typ' }
];
const schemaPayload = {
  type: 'object',
  properties: {
    site_name: { type: 'string', title: 'Site Name', default: 'HQ' }
  }
};

const env = createStudioEnv({
  confirmResult: false,
  apiHandler(url, opts) {
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: catalog } };
    if (url.startsWith('/api/templates/defaults')) return { ok: true, status: 200, data: { defaults: {} } };
    if (url.includes('/schema')) return { ok: true, status: 200, data: schemaPayload };
    if (url.startsWith('/api/tenant/template-defaults') && (!opts.method || opts.method === 'GET')) {
      return {
        ok: true,
        status: 200,
        data: {
          enabled_templates: ['discovery_brief'],
          shared_defaults: { issuer_line: 'Apex Field Systems', default_classification: 'CLIENT-ISOLATED' }
        }
      };
    }
    if (url.startsWith('/api/tenant/template-defaults') && opts.method === 'PUT') {
      return { ok: true, status: 200, data: JSON.parse(opts.body) };
    }
    if (url.includes('/defaults') && opts.method === 'PUT') {
      return { ok: true, status: 200, data: JSON.parse(opts.body) };
    }
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(async () => {
  const results = {};
  results.cleanBeforeEdit = env.byId['brand-unsaved-badge'].hidden && env.byId['template-unsaved-indicator'].hidden;

  async function saveAndCheckClean() {
    env.byId['btn-save-template-defaults'].click();
    await new Promise(r => setTimeout(r, 15));
    return env.byId['brand-unsaved-badge'].hidden && env.byId['template-unsaved-indicator'].hidden;
  }

  async function savePerTemplateAndCheckClean() {
    env.byId['btn-save-per-template-defaults'].click();
    await new Promise(r => setTimeout(r, 15));
    return env.byId['brand-unsaved-badge'].hidden && env.byId['template-unsaved-indicator'].hidden;
  }

  function checkDirty() {
    return !env.byId['brand-unsaved-badge'].hidden && !env.byId['template-unsaved-indicator'].hidden;
  }

  // Test every required Templates-tab control sets dirty
  env.byId['input-default-issuer-line'].value = 'Apex Ops · North';
  env.byId['input-default-issuer-line'].dispatch('input');
  results.issuerDirty = checkDirty();

  // Tenant switch confirmation modal & beforeunload trigger when dirty
  env.byId['saved-tenants-select'].value = 'other-tenant';
  env.byId['saved-tenants-select'].dispatch('change');
  await new Promise(r => setTimeout(r, 10));
  results.tenantSwitchPrompted = env.confirmCalls.length === 1;
  const unloadEv = env.windowObj.dispatch('beforeunload');
  results.beforeUnloadPrevented = unloadEv.defaultPrevented === true;

  // Save Template Defaults clears dirty state
  results.clearedAfterSave = await saveAndCheckClean();

  // Remaining controls each trigger dirty state
  env.byId['select-default-classification'].value = 'CONFIDENTIAL';
  env.byId['select-default-classification'].dispatch('change');
  results.classificationDirty = checkDirty();
  await saveAndCheckClean();

  env.byId['input-default-signatory-name'].value = 'Jordan Vance';
  env.byId['input-default-signatory-name'].dispatch('input');
  results.sigNameDirty = checkDirty();
  await saveAndCheckClean();

  env.byId['input-default-signatory-title'].value = 'Principal Architect';
  env.byId['input-default-signatory-title'].dispatch('input');
  results.sigTitleDirty = checkDirty();
  await saveAndCheckClean();

  env.byId['input-default-payment-terms'].value = 'Net 30';
  env.byId['input-default-payment-terms'].dispatch('input');
  results.paymentTermsDirty = checkDirty();
  await saveAndCheckClean();

  env.byId['toggle-enable-all-templates'].checked = true;
  env.byId['toggle-enable-all-templates'].dispatch('change');
  results.enableAllDirty = checkDirty();
  await saveAndCheckClean();

  const sw = env.byId['template-switches-list'].querySelectorAll('input.fd-template-switch')[0];
  sw.checked = false;
  sw.dispatch('change');
  results.switchDirty = checkDirty();
  await saveAndCheckClean();

  env.byId['template-enabled-toggle'].checked = true;
  env.byId['template-enabled-toggle'].dispatch('change');
  results.perToggleDirty = checkDirty();
  await saveAndCheckClean();

  const schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];
  schemaInput.value = 'Regional Hub';
  schemaInput.dispatch('input');
  results.schemaFormDirty = checkDirty();
  results.schemaFormClearedAfterPerSave = await savePerTemplateAndCheckClean();

  env.byId['btn-reset-template-defaults'].click();
  results.resetBtnDirty = checkDirty();
  results.resetBtnClearedAfterPerSave = await savePerTemplateAndCheckClean();

  // Saving template defaults must NOT clear unrelated wizard dirty state
  env.byId['input-brand-name'].value = 'Apex Modified';
  env.byId['input-brand-name'].dispatch('input');
  env.byId['input-default-issuer-line'].value = 'Apex Modified Ops';
  env.byId['input-default-issuer-line'].dispatch('input');
  env.byId['btn-save-template-defaults'].click();
  await new Promise(r => setTimeout(r, 15));
  results.tplIndicatorHiddenAfterSave = env.byId['template-unsaved-indicator'].hidden;
  results.wizardBadgeStillVisible = !env.byId['brand-unsaved-badge'].hidden;

  console.log(JSON.stringify(results));
}, 50);
"""
    )
    for key, val in result.items():
        assert val is True, f"Expected {key} to be True, got {val!r}"


def test_js_legacy_tenant_fallback_reads() -> None:
    result = _run_node(
        _HARNESS
        + """
const legacyKit = {
  slug: 'legacy-co',
  identity: {
    brand_name: 'Legacy Field Co',
    workspace_title: 'OPS',
    tagline: 'Legacy Tagline',
    domain: 'legacy.example',
    footer_label: 'Legacy Field Co',
    support_label: 'ops@legacy.example'
  },
  schemas: {
    website_url: 'https://legacy.example',
    doc_issuer: 'Legacy Field Co · Letterhead',
    doc_template: 'field_runsheet',
    doc_footer_note: 'Legacy Confidential',
    site_cta: 'Request Dispatch'
  },
  document_schemas: ['discovery_brief', 'field_runsheet'],
  site: { enabled: true, title: 'Legacy Site', base_url: '' }
};

const env = createStudioEnv({
  search: '?tenant=legacy-co',
  apiHandler(url, opts) {
    if (url === '/api/tenants/legacy-co/brand') return { ok: true, status: 200, data: legacyKit };
    if (url.startsWith('/api/tenant/template-defaults')) {
      return { ok: true, status: 200, data: { enabled_templates: ['discovery_brief'], shared_defaults: { issuer_line: '' } } };
    }
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: [{ name: 'discovery_brief', title: 'Discovery Brief' }] } };
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(() => {
  console.log(JSON.stringify({
    siteBaseUrl: env.byId['input-site-base-url'].value,
    issuerLine: env.byId['input-default-issuer-line'].value,
    docTemplate: env.byId['select-doc-template'].value,
    docFooterNote: env.byId['input-doc-footer-note'].value,
    siteCta: env.byId['input-site-cta'].value
  }));
}, 60);
"""
    )
    assert result["siteBaseUrl"] == "https://legacy.example"
    assert result["issuerLine"] == "Legacy Field Co · Letterhead"
    assert result["docTemplate"] == "field_runsheet"
    assert result["docFooterNote"] == "Legacy Confidential"
    assert result["siteCta"] == "Request Dispatch"


def test_engine_backward_compatible_legacy_schema_fallbacks() -> None:
    legacy_payload = {
        "identity": {
            "brand_name": "Meridian Field Partners",
            "tagline": "Precision Infrastructure",
            "footer_label": "",
        },
        "schemas": {
            "website_url": "https://meridian.example",
            "doc_issuer": "Meridian Field Partners · Letterhead",
            "doc_template": "field_runsheet",
            "doc_footer_note": "Client Confidential",
            "site_cta": "Book Assessment",
        },
        "document_schemas": ["discovery_brief", "field_runsheet"],
    }
    kit = engine.build_brand_kit_payload("meridian-field", legacy_payload)
    assert kit["base_url"] == "https://meridian.example"
    assert kit["website"]["base_url"] == "https://meridian.example"
    assert kit["site"]["base_url"] == "https://meridian.example"
    assert kit["schemas"]["doc_issuer"] == "Meridian Field Partners · Letterhead"
    assert kit["document_schemas"] == ["discovery_brief", "field_runsheet"]

    brand_cfg = engine._kit_to_brand_config("meridian-field", kit)
    assert brand_cfg["issuer_line"] == "Meridian Field Partners · Private Workspace"

    # Legacy kit dict with empty identity.footer_label falls back to schemas.doc_issuer
    legacy_only_kit = {
        "identity": {"brand_name": "Meridian Field Partners", "footer_label": ""},
        "schemas": {"doc_issuer": "Meridian Field Partners · Letterhead"},
        "tokens": {},
    }
    legacy_brand_cfg = engine._kit_to_brand_config("meridian-field", legacy_only_kit)
    assert legacy_brand_cfg["issuer_line"] == "Meridian Field Partners · Letterhead"

    # Legacy DB row with studio_kit_json containing schemas.website_url and empty base_url
    row = {
        "slug": "meridian-field",
        "display_name": "Meridian Field Partners",
        "base_url": "",
        "studio_kit_json": json.dumps(
            {
                "slug": "meridian-field",
                "identity": {"brand_name": "Meridian Field Partners"},
                "schemas": {"website_url": "https://legacy-row.example"},
                "site": {"enabled": True, "title": "Meridian", "base_url": ""},
            }
        ),
    }
    hydrated = engine._row_to_studio_kit("meridian-field", row)
    assert hydrated["base_url"] == "https://legacy-row.example"
    assert hydrated["website"]["base_url"] == "https://legacy-row.example"
    assert hydrated["site"]["base_url"] == "https://legacy-row.example"

    # Parent-brand guardrail remains strictly enforced on legacy schema fields
    with pytest.raises(ValueError):
        engine.build_brand_kit_payload(
            "meridian-field",
            {
                "identity": {"brand_name": "Meridian Field Partners"},
                "schemas": {"doc_issuer": "SpatialOps Parent Leak"},
            },
        )


def test_js_per_template_save_clears_dirty_state_and_navigation_guards() -> None:
    result = _run_node(
        _HARNESS
        + """
const catalog = [
  { name: 'discovery_brief', title: 'Discovery Brief', stage: '01', filename: 'discovery_brief.typ' },
  { name: 'field_runsheet', title: 'Field Runsheet', stage: 'general', filename: 'field_runsheet.typ' }
];
const schemaPayload = {
  type: 'object',
  properties: {
    site_name: { type: 'string', title: 'Site Name', default: 'HQ' }
  }
};

const env = createStudioEnv({
  confirmResult: false,
  apiHandler(url, opts) {
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: catalog } };
    if (url.startsWith('/api/templates/defaults')) return { ok: true, status: 200, data: { defaults: {} } };
    if (url.includes('/schema')) return { ok: true, status: 200, data: schemaPayload };
    if (url.startsWith('/api/tenant/template-defaults') && (!opts.method || opts.method === 'GET')) {
      return {
        ok: true,
        status: 200,
        data: {
          enabled_templates: ['discovery_brief'],
          shared_defaults: { issuer_line: 'Apex Field Systems', default_classification: 'CLIENT-ISOLATED' }
        }
      };
    }
    if (url === '/api/templates/discovery_brief/defaults' && opts.method === 'PUT') {
      return { ok: true, status: 200, data: JSON.parse(opts.body) };
    }
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(async () => {
  const out = {};
  const schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];
  schemaInput.value = 'Regional Hub';
  schemaInput.dispatch('input');

  out.dirtyBeforeSave = !env.byId['template-unsaved-indicator'].hidden && !env.byId['brand-unsaved-badge'].hidden;
  const unloadDirty = env.windowObj.dispatch('beforeunload');
  out.beforeUnloadPreventedWhenDirty = unloadDirty.defaultPrevented === true;

  env.byId['btn-save-per-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));

  out.tplIndicatorHiddenAfterSave = env.byId['template-unsaved-indicator'].hidden === true;
  out.brandBadgeHiddenAfterSave = env.byId['brand-unsaved-badge'].hidden === true;

  const unloadClean = env.windowObj.dispatch('beforeunload');
  out.beforeUnloadAllowedAfterSave = unloadClean.defaultPrevented === false;

  const confirmsBefore = env.confirmCalls.length;
  env.byId['saved-tenants-select'].value = 'other-tenant';
  env.byId['saved-tenants-select'].dispatch('change');
  await new Promise(r => setTimeout(r, 15));
  out.noDiscardModalAfterSave = env.confirmCalls.length === confirmsBefore;

  console.log(JSON.stringify(out));
}, 50);
"""
    )
    for key, val in result.items():
        assert val is True, f"Expected {key} to be True, got {val!r}"


def test_js_split_dirty_flags_preserve_other_unsaved_sections() -> None:
    result = _run_node(
        _HARNESS
        + """
const catalog = [
  { name: 'discovery_brief', title: 'Discovery Brief', stage: '01', filename: 'discovery_brief.typ' },
  { name: 'field_runsheet', title: 'Field Runsheet', stage: 'general', filename: 'field_runsheet.typ' }
];
const schemaPayload = {
  type: 'object',
  properties: {
    site_name: { type: 'string', title: 'Site Name', default: 'HQ' }
  }
};

const env = createStudioEnv({
  confirmResult: false,
  apiHandler(url, opts) {
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: catalog } };
    if (url.startsWith('/api/templates/defaults')) return { ok: true, status: 200, data: { defaults: {} } };
    if (url.includes('/schema')) return { ok: true, status: 200, data: schemaPayload };
    if (url.startsWith('/api/tenant/template-defaults') && (!opts.method || opts.method === 'GET')) {
      return {
        ok: true,
        status: 200,
        data: {
          enabled_templates: ['discovery_brief'],
          shared_defaults: { issuer_line: 'Apex Field Systems', default_classification: 'CLIENT-ISOLATED' }
        }
      };
    }
    if (url.startsWith('/api/tenant/template-defaults') && opts.method === 'PUT') {
      return { ok: true, status: 200, data: JSON.parse(opts.body) };
    }
    if (url.includes('/defaults') && opts.method === 'PUT') {
      return { ok: true, status: 200, data: JSON.parse(opts.body) };
    }
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(async () => {
  const out = {};
  const schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];

  // 1. Both shared and per-template dirty: saving per-template keeps both indicators active
  env.byId['input-default-issuer-line'].value = 'Apex Ops West';
  env.byId['input-default-issuer-line'].dispatch('input');
  schemaInput.value = 'West Hub';
  schemaInput.dispatch('input');

  env.byId['btn-save-per-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.perSaveKeepsTplIndicatorWhenSharedDirty = !env.byId['template-unsaved-indicator'].hidden;
  out.perSaveKeepsBrandBadgeWhenSharedDirty = !env.byId['brand-unsaved-badge'].hidden;

  // Saving shared defaults now clears both indicators
  env.byId['btn-save-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.bothCleanAfterSharedSave = env.byId['template-unsaved-indicator'].hidden && env.byId['brand-unsaved-badge'].hidden;

  // 2. Both shared and per-template dirty: saving shared keeps both indicators active
  env.byId['input-default-issuer-line'].value = 'Apex Ops East';
  env.byId['input-default-issuer-line'].dispatch('input');
  schemaInput.value = 'East Hub';
  schemaInput.dispatch('input');

  env.byId['btn-save-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.sharedSaveKeepsTplIndicatorWhenPerDirty = !env.byId['template-unsaved-indicator'].hidden;
  out.sharedSaveKeepsBrandBadgeWhenPerDirty = !env.byId['brand-unsaved-badge'].hidden;

  // Saving per-template defaults now clears both indicators
  env.byId['btn-save-per-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.bothCleanAfterPerSave = env.byId['template-unsaved-indicator'].hidden && env.byId['brand-unsaved-badge'].hidden;

  // 3. Wizard dirty + per-template dirty: saving per-template hides template indicator but keeps brand badge
  env.byId['input-brand-name'].value = 'Apex Field Modified';
  env.byId['input-brand-name'].dispatch('input');
  schemaInput.value = 'South Hub';
  schemaInput.dispatch('input');

  env.byId['btn-save-per-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.perSaveHidesTplIndicatorWhenOnlyWizardDirty = env.byId['template-unsaved-indicator'].hidden === true;
  out.perSaveKeepsBrandBadgeWhenWizardDirty = !env.byId['brand-unsaved-badge'].hidden;

  console.log(JSON.stringify(out));
}, 50);
"""
    )
    for key, val in result.items():
        assert val is True, f"Expected {key} to be True, got {val!r}"


def test_js_per_template_save_failure_preserves_dirty_state() -> None:
    result = _run_node(
        _HARNESS
        + """
const catalog = [
  { name: 'discovery_brief', title: 'Discovery Brief', stage: '01', filename: 'discovery_brief.typ' }
];
const schemaPayload = {
  type: 'object',
  properties: {
    site_code: { type: 'string', title: 'Site Code', maxLength: 5, default: 'HQ01' }
  }
};

let putCalls = 0;
const env = createStudioEnv({
  confirmResult: false,
  apiHandler(url, opts) {
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: catalog } };
    if (url.startsWith('/api/templates/defaults')) return { ok: true, status: 200, data: { defaults: {} } };
    if (url.includes('/schema')) return { ok: true, status: 200, data: schemaPayload };
    if (url.startsWith('/api/tenant/template-defaults') && (!opts.method || opts.method === 'GET')) {
      return { ok: true, status: 200, data: { enabled_templates: ['discovery_brief'], shared_defaults: {} } };
    }
    if (url === '/api/templates/discovery_brief/defaults' && opts.method === 'PUT') {
      putCalls += 1;
      return { ok: false, status: 500, data: { detail: 'Database unavailable' } };
    }
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(async () => {
  const out = {};
  const schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];

  // 1. Validation failure preserves perTemplateDirty without issuing PUT
  schemaInput.value = 'TOOLONG123';
  schemaInput.dispatch('input');
  env.byId['btn-save-per-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.noPutOnValidationFailure = putCalls === 0;
  out.dirtyPreservedOnValidationFailure = !env.byId['template-unsaved-indicator'].hidden && !env.byId['brand-unsaved-badge'].hidden;

  // 2. Failed PUT /api/templates/<name>/defaults preserves perTemplateDirty and beforeunload guard
  schemaInput.value = 'HQ02';
  schemaInput.dispatch('input');
  env.byId['btn-save-per-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.putAttempted = putCalls === 1;
  out.dirtyPreservedOnApiError = !env.byId['template-unsaved-indicator'].hidden && !env.byId['brand-unsaved-badge'].hidden;
  const unloadEv = env.windowObj.dispatch('beforeunload');
  out.beforeUnloadPreservedOnApiError = unloadEv.defaultPrevented === true;

  console.log(JSON.stringify(out));
}, 50);
"""
    )
    for key, val in result.items():
        assert val is True, f"Expected {key} to be True, got {val!r}"


def test_js_template_switch_clears_per_template_dirty_only() -> None:
    result = _run_node(
        _HARNESS
        + """
const catalog = [
  { name: 'discovery_brief', title: 'Discovery Brief', stage: '01', filename: 'discovery_brief.typ' },
  { name: 'field_runsheet', title: 'Field Runsheet', stage: 'general', filename: 'field_runsheet.typ' }
];
const schemaPayload = {
  type: 'object',
  properties: {
    site_name: { type: 'string', title: 'Site Name', default: 'HQ' }
  }
};

const env = createStudioEnv({
  confirmResult: false,
  apiHandler(url, opts) {
    if (url === '/api/templates') return { ok: true, status: 200, data: { templates: catalog } };
    if (url.startsWith('/api/templates/defaults')) return { ok: true, status: 200, data: { defaults: {} } };
    if (url.includes('/schema')) return { ok: true, status: 200, data: schemaPayload };
    if (url.startsWith('/api/tenant/template-defaults') && (!opts.method || opts.method === 'GET')) {
      return { ok: true, status: 200, data: { enabled_templates: ['discovery_brief'], shared_defaults: {} } };
    }
    if (url.startsWith('/api/tenant/template-defaults') && opts.method === 'PUT') {
      return { ok: true, status: 200, data: JSON.parse(opts.body) };
    }
    return { ok: true, status: 200, data: {} };
  }
});

setTimeout(async () => {
  const out = {};

  // 1. Only perTemplateDirty -> switching template clears unsaved indicators
  let schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];
  schemaInput.value = 'Unsaved Site';
  schemaInput.dispatch('input');
  out.dirtyBeforeSwitch = !env.byId['template-unsaved-indicator'].hidden && !env.byId['brand-unsaved-badge'].hidden;

  env.byId['template-select'].value = 'field_runsheet';
  env.byId['template-select'].dispatch('change');
  await new Promise(r => setTimeout(r, 20));
  out.cleanAfterSwitch = env.byId['template-unsaved-indicator'].hidden && env.byId['brand-unsaved-badge'].hidden;

  // 2. sharedTemplatesDirty + perTemplateDirty -> switching clears perTemplateDirty but preserves sharedTemplatesDirty
  env.byId['input-default-issuer-line'].value = 'Shared Unsaved Issuer';
  env.byId['input-default-issuer-line'].dispatch('input');
  schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];
  schemaInput.value = 'Another Unsaved Site';
  schemaInput.dispatch('input');

  env.byId['template-select'].value = 'discovery_brief';
  env.byId['template-select'].dispatch('change');
  await new Promise(r => setTimeout(r, 20));
  out.sharedDirtyPreservedOnSwitch = !env.byId['template-unsaved-indicator'].hidden && !env.byId['brand-unsaved-badge'].hidden;

  // Saving shared defaults now clears everything (confirming perTemplateDirty was cleared by the switch)
  env.byId['btn-save-template-defaults'].click();
  await new Promise(r => setTimeout(r, 20));
  out.cleanAfterSavingSharedFollowingSwitch = env.byId['template-unsaved-indicator'].hidden && env.byId['brand-unsaved-badge'].hidden;

  // 3. wizardDirty + perTemplateDirty -> switching clears template indicator while preserving brand badge
  env.byId['input-brand-name'].value = 'Wizard Unsaved Name';
  env.byId['input-brand-name'].dispatch('input');
  schemaInput = env.byId['template-schema-form'].querySelectorAll('[data-schema-path]')[0];
  schemaInput.value = 'Yet Another Site';
  schemaInput.dispatch('input');

  env.byId['template-select'].value = 'field_runsheet';
  env.byId['template-select'].dispatch('change');
  await new Promise(r => setTimeout(r, 20));
  out.tplIndicatorClearedOnSwitchWithWizardDirty = env.byId['template-unsaved-indicator'].hidden === true;
  out.wizardDirtyPreservedOnSwitch = !env.byId['brand-unsaved-badge'].hidden;

  console.log(JSON.stringify(out));
}, 50);
"""
    )
    for key, val in result.items():
        assert val is True, f"Expected {key} to be True, got {val!r}"

