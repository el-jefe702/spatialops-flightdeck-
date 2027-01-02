"""Regression tests for Branding Studio draft restore, blank tenant reset,
asset status sync, fail-closed Launchpad redirect guard, zero-egress Generate Draft
disabling, busy button states, and debounced monotonic generative status reloads."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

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

function createStyle() {{
  const props = {{}};
  return {{
    backgroundImage: '',
    backgroundColor: '',
    color: '',
    borderColor: '',
    fontFamily: '',
    setProperty(k, v) {{ props[k] = String(v); }},
    getPropertyValue(k) {{ return props[k] || ''; }}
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
    disabled: false,
    hidden: false,
    selected: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    style: createStyle(),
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
      fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}}, stopPropagation() {{}} }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }}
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
  const storage = Object.assign({{}}, options.initialStorage || {{}});
  const byId = {{}};
  function add(tag, id, init) {{
    const el = createElement(tag, id);
    if (init) Object.assign(el, init);
    byId[id] = el;
    return el;
  }}

  add('select', 'saved-tenants-select', {{ value: '' }});
  add('a', 'btn-return-launchpad', {{ href: '/' }});
  add('a', 'btn-open-tma', {{ href: '/tma.html' }});
  add('button', 'btn-save-draft', {{ textContent: 'Save Draft' }});
  add('button', 'btn-export-kit', {{ textContent: 'Export Manifest JSON' }});
  add('button', 'btn-export-brand-kit-pdf', {{ textContent: 'Preview / Download Brand Kit PDF' }});
  add('button', 'btn-save-kit', {{ textContent: 'Save Brand Kit' }});
  add('button', 'btn-apply-launchpad', {{ textContent: 'Apply & Open Launchpad →' }});
  add('div', 'brand-status-banner', {{ hidden: true }});

  add('a', 'subdomain-live-link', {{ href: '', hidden: true, textContent: '' }});
  add('input', 'input-brand-name', {{ value: 'Apex Field Systems' }});
  add('input', 'input-slug', {{ value: '' }});
  add('input', 'input-workspace-title', {{ value: 'OPERATIONS COMMAND' }});
  add('input', 'input-domain', {{ value: 'ops.apexfield.example' }});
  add('input', 'input-tagline', {{ value: 'Deterministic Field Engineering · Isolated Partner Dispatch' }});
  add('input', 'input-footer-label', {{ value: 'Apex Field Systems · Private White-Label Workspace' }});
  add('input', 'input-support-label', {{ value: 'noc@apexfield.example' }});

  add('div', 'emblem-style-chips');
  add('div', 'backdrop-style-chips');
  add('span', 'asset-status-mark', {{ textContent: 'Using generated geometric SVG emblem' }});
  add('span', 'asset-status-logo', {{ textContent: 'Using generated SVG wordmark' }});
  add('span', 'asset-status-hero_graphic', {{ textContent: 'Using generated schematic SVG backdrop' }});
  add('input', 'upload-mark', {{ value: '' }});
  add('input', 'upload-logo', {{ value: '' }});
  add('input', 'upload-hero_graphic', {{ value: '' }});
  add('button', 'btn-reset-mark', {{ textContent: 'Reset' }});
  add('button', 'btn-reset-logo', {{ textContent: 'Reset' }});
  add('button', 'btn-reset-hero_graphic', {{ textContent: 'Reset' }});

  add('span', 'gen-consent-pill', {{ textContent: 'ZERO-EGRESS BLOCKED' }});
  add('p', 'gen-policy-notice');
  add('input', 'toggle-gen-consent', {{ type: 'checkbox', checked: false }});
  add('select', 'gen-asset-slot', {{ value: 'mark' }});
  add('input', 'gen-prompt-input', {{ value: '' }});
  add('button', 'btn-gen-draft', {{ textContent: 'Generate Draft' }});
  add('div', 'gen-draft-review', {{ hidden: true }});
  add('img', 'gen-draft-preview-img');
  add('span', 'gen-provenance-badge');
  add('span', 'gen-provenance-hash');
  add('span', 'gen-provenance-meta');
  add('button', 'btn-gen-approve', {{ textContent: 'Approve & Freeze' }});
  add('button', 'btn-gen-reject', {{ textContent: 'Reject Draft' }});
  add('div', 'gen-frozen-note', {{ hidden: true }});

  add('div', 'preset-cards-grid');
  add('input', 'color-primary', {{ value: '#38BDF8' }});
  add('input', 'hex-primary', {{ value: '#38BDF8' }});
  add('input', 'color-secondary', {{ value: '#818CF8' }});
  add('input', 'hex-secondary', {{ value: '#818CF8' }});
  add('input', 'color-canvas', {{ value: '#0B0D14' }});
  add('input', 'hex-canvas', {{ value: '#0B0D14' }});
  add('input', 'color-surface', {{ value: '#111827' }});
  add('input', 'hex-surface', {{ value: '#111827' }});
  add('select', 'select-font-display', {{ value: 'Space Grotesk' }});
  add('select', 'select-font-body', {{ value: 'Inter' }});
  add('span', 'wcag-summary-pill');
  add('div', 'wcag-checks-grid');

  add('span', 'preview-slug-badge', {{ textContent: 'new-tenant' }});
  add('span', 'preview-mode-label', {{ textContent: 'Local SVG Mode' }});
  add('div', 'live-preview-frame');
  add('img', 'pv-favicon-img');
  add('span', 'pv-header-workspace', {{ textContent: 'OPERATIONS COMMAND' }});
  add('span', 'pv-header-brand', {{ textContent: 'APEX FIELD SYSTEMS' }});
  add('div', 'pv-hero-banner');
  add('img', 'pv-emblem-img');
  add('h3', 'pv-hero-title', {{ textContent: 'Apex Field Systems' }});
  add('span', 'pv-hero-workspace', {{ textContent: 'OPERATIONS COMMAND' }});
  add('p', 'pv-hero-tagline');
  add('img', 'pv-card-motif-img');
  add('span', 'pv-footer-label');
  add('span', 'pv-support-label');
  add('img', 'pv-wordmark-img');

  const body = createElement('body');
  body.dataset.brandingStudio = 'true';
  const documentElement = createElement('html');

  const locationObj = {{
    pathname: '/branding.html',
    search: options.search || '',
    hostname: 'localhost',
    href: 'http://localhost/branding.html' + (options.search || '')
  }};

  const localStorageObj = {{
    getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
    setItem(k, v) {{ storage[k] = String(v); }},
    removeItem(k) {{ delete storage[k]; }}
  }};

  const timers = [];
  let nextTimerId = 1;
  const fakeSetTimeout = (fn, ms) => {{
    const id = nextTimerId++;
    timers.push({{ id, fn, ms, cleared: false }});
    return id;
  }};
  const fakeClearTimeout = (id) => {{
    const t = timers.find(x => x.id === id);
    if (t) t.cleared = true;
  }};

  const documentObj = {{
    readyState: 'complete',
    body,
    documentElement,
    head: createElement('head'),
    createElement(tag) {{ return createElement(tag); }},
    getElementById(id) {{ return byId[id] || null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}}
  }};

  const sandbox = {{
    console: {{ log() {{}}, warn() {{}}, error() {{}} }},
    URLSearchParams,
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    localStorage: localStorageObj,
    document: documentObj,
    location: locationObj,
    apiFetch: options.apiFetch || (async () => ({{ ok: true, status: 200, data: {{}} }})),
    fetch: async () => ({{ ok: false, status: 404, json: async () => null }}),
    AbortController: options.AbortController !== undefined ? options.AbortController : AbortController,
    Promise,
    Date,
    Object,
    Array,
    String,
    Boolean,
    Number,
    JSON,
    RegExp,
    Error,
    encodeURIComponent,
    decodeURIComponent
  }};
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  const ctx = vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-branding.js', 'utf8'), ctx, {{ filename: 'flightdeck-branding.js' }});
  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-branding-ui.js', 'utf8'), ctx, {{ filename: 'flightdeck-branding-ui.js' }});

  async function flushMicrotasks(rounds = 8) {{
    for (let i = 0; i < rounds; i++) {{
      await new Promise(resolve => setImmediate(resolve));
    }}
  }}

  async function flushTimers() {{
    const pending = timers.splice(0, timers.length);
    for (const t of pending) {{
      if (!t.cleared) t.fn();
    }}
    await flushMicrotasks();
  }}

  return {{ sandbox, byId, storage, locationObj, flushMicrotasks, flushTimers, timers }};
}}
"""


def test_draft_save_and_reload_restores_fields_and_status_banner() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const apiFetch = async (url) => {
    if (url === '/api/branding/presets') {
      return { ok: true, status: 200, data: { presets: [], emblem_styles: ['compass-grid', 'hex-frame'], backdrop_styles: ['coordinate-grid', 'blueprint-datum'] } };
    }
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [] } };
    if (url === '/api/tenants/preview') {
      return { ok: true, status: 200, data: { brand_kit: { slug: 'aurora-ops', identity: { brand_name: 'Aurora Ops', workspace_title: 'GRID OPS', tagline: 'Autonomous Field Telemetry', footer_label: 'Aurora Ops · Isolated', support_label: 'noc@aurora.example' }, tokens: { accent_primary: '#10B981' }, visuals: { asset_urls: {} }, generated_svgs: {} } } };
    }
    if (url.includes('/generative/status')) {
      return { ok: true, status: 200, data: { cloud_egress_consent: false, model: 'gemini-2.5-flash-image', drafts: {} } };
    }
    return { ok: false, status: 404, data: null };
  };

  // Session 1: edit fields and click Save Draft
  const env1 = createStudioEnv({ apiFetch });
  await env1.flushMicrotasks();
  env1.byId['input-slug'].value = 'aurora-ops';
  env1.byId['input-brand-name'].value = 'Aurora Ops';
  env1.byId['input-workspace-title'].value = 'GRID OPS';
  env1.byId['input-domain'].value = 'grid.aurora.example';
  env1.byId['input-tagline'].value = 'Autonomous Field Telemetry';
  env1.byId['input-footer-label'].value = 'Aurora Ops · Isolated';
  env1.byId['input-support-label'].value = 'noc@aurora.example';
  env1.byId['hex-primary'].value = '#10B981';
  env1.byId['hex-secondary'].value = '#2DD4BF';
  env1.byId['hex-canvas'].value = '#090E11';
  env1.byId['hex-surface'].value = '#101B21';
  env1.byId['select-font-display'].value = 'Barlow';
  env1.byId['select-font-body'].value = 'Lora';
  // Click emblem/backdrop chips to change visuals
  env1.byId['emblem-style-chips'].children[1].click();
  env1.byId['backdrop-style-chips'].children[1].click();

  env1.byId['btn-save-draft'].click();
  const savedStorage = Object.assign({}, env1.storage);

  // Inject consent: true into saved tenant-scoped draft to verify zero-egress guardrail ignores it
  const draftKey = 'flightdeck_brand_draft_v1:aurora-ops';
  const draftObj = JSON.parse(savedStorage[draftKey]);
  draftObj.generative = { consent: true };
  savedStorage[draftKey] = JSON.stringify(draftObj);

  // Session 2: reload with active tenant slug so tenant-scoped draft restores
  const env2 = createStudioEnv({ apiFetch, search: '?tenant=aurora-ops', initialStorage: savedStorage });
  await env2.flushMicrotasks();

  console.log(JSON.stringify({
    slug: env2.byId['input-slug'].value,
    brandName: env2.byId['input-brand-name'].value,
    workspaceTitle: env2.byId['input-workspace-title'].value,
    domain: env2.byId['input-domain'].value,
    tagline: env2.byId['input-tagline'].value,
    footerLabel: env2.byId['input-footer-label'].value,
    supportLabel: env2.byId['input-support-label'].value,
    primary: env2.byId['hex-primary'].value,
    secondary: env2.byId['hex-secondary'].value,
    canvas: env2.byId['hex-canvas'].value,
    surface: env2.byId['hex-surface'].value,
    fontDisplay: env2.byId['select-font-display'].value,
    fontBody: env2.byId['select-font-body'].value,
    activeEmblem: env2.byId['emblem-style-chips'].children.find(c => c.classList.contains('is-active')).textContent,
    activeBackdrop: env2.byId['backdrop-style-chips'].children.find(c => c.classList.contains('is-active')).textContent,
    bannerHidden: env2.byId['brand-status-banner'].hidden,
    bannerText: env2.byId['brand-status-banner'].textContent,
    consentChecked: env2.byId['toggle-gen-consent'].checked,
    genBtnDisabled: env2.byId['btn-gen-draft'].disabled
  }));
})();
"""
    )
    assert out["slug"] == "aurora-ops"
    assert out["brandName"] == "Aurora Ops"
    assert out["workspaceTitle"] == "GRID OPS"
    assert out["domain"] == "grid.aurora.example"
    assert out["tagline"] == "Autonomous Field Telemetry"
    assert out["footerLabel"] == "Aurora Ops · Isolated"
    assert out["supportLabel"] == "noc@aurora.example"
    assert out["primary"] == "#10B981"
    assert out["secondary"] == "#2DD4BF"
    assert out["canvas"] == "#090E11"
    assert out["surface"] == "#101B21"
    assert out["fontDisplay"] == "Barlow"
    assert out["fontBody"] == "Lora"
    assert out["activeEmblem"] == "hex-frame"
    assert out["activeBackdrop"] == "blueprint-datum"
    assert out["bannerHidden"] is False
    assert "draft" in out["bannerText"].lower()
    assert out["consentChecked"] is False
    assert out["genBtnDisabled"] is True


def test_parent_brand_draft_rejected_and_tenant_fallback_matches_slug() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const apiFetch = async (url) => {
    if (url === '/api/branding/presets') return { ok: true, status: 200, data: { presets: [] } };
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [] } };
    if (url.endsWith('/brand')) return { ok: false, status: 404, data: { error: 'tenant_not_found' } };
    if (url.includes('/generative/status')) return { ok: true, status: 200, data: { cloud_egress_consent: false, drafts: {} } };
    return { ok: true, status: 200, data: {} };
  };

  // 1. Tainted draft with parent brand name must be rejected
  const tainted = createStudioEnv({
    apiFetch,
    search: '?tenant=clean-slug',
    initialStorage: {
      'flightdeck_brand_draft_v1:clean-slug': JSON.stringify({
        slug: 'clean-slug',
        identity: { brand_name: 'SpatialOps Partner' }
      })
    }
  });
  await tainted.flushMicrotasks();

  // 2. ?tenant=northwind-it fails server fetch -> falls back to matching local draft
  const matched = createStudioEnv({
    apiFetch,
    search: '?tenant=northwind-it',
    initialStorage: {
      'flightdeck_brand_draft_v1:northwind-it': JSON.stringify({
        slug: 'northwind-it',
        identity: { brand_name: 'Northwind Offline Draft' }
      })
    }
  });
  await matched.flushMicrotasks();

  // 3. ?tenant=other-co fails server fetch -> does NOT hydrate mismatched draft
  const mismatched = createStudioEnv({
    apiFetch,
    search: '?tenant=other-co',
    initialStorage: {
      'flightdeck_brand_draft_v1:northwind-it': JSON.stringify({
        slug: 'northwind-it',
        identity: { brand_name: 'Northwind Offline Draft' }
      })
    }
  });
  await mismatched.flushMicrotasks();

  console.log(JSON.stringify({
    taintedBrand: tainted.byId['input-brand-name'].value,
    matchedBrand: matched.byId['input-brand-name'].value,
    matchedSlug: matched.byId['input-slug'].value,
    matchedBanner: matched.byId['brand-status-banner'].textContent,
    mismatchedBrand: mismatched.byId['input-brand-name'].value
  }));
})();
"""
    )
    assert out["taintedBrand"] == "Apex Field Systems"
    assert out["matchedBrand"] == "Northwind Offline Draft"
    assert out["matchedSlug"] == "northwind-it"
    assert "draft" in out["matchedBanner"].lower()
    assert out["mismatchedBrand"] == "Apex Field Systems"


def test_load_tenant_syncs_asset_labels_and_blank_select_resets_studio() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const savedKit = {
    slug: 'meridian-ops',
    identity: {
      brand_name: 'Meridian Operations',
      workspace_title: 'DISPATCH HUB',
      tagline: 'Isolated Grid Dispatch',
      domain: 'ops.meridian.example',
      footer_label: 'Meridian Ops',
      support_label: 'noc@meridian.example'
    },
    theme: {
      preset_id: 'emerald-avionics',
      primary: '#34D399',
      secondary: '#2DD4BF',
      canvas: '#090E11',
      surface: '#101B21',
      font_display: 'Barlow',
      font_body: 'Inter'
    },
    visuals: {
      emblem_style: 'hex-frame',
      backdrop_style: 'blueprint-datum',
      asset_urls: {
        mark: '/api/tenants/meridian-ops/assets/mark',
        logo: '/api/tenants/meridian-ops/assets/logo',
        hero_graphic: '/api/tenants/meridian-ops/assets/hero_graphic'
      }
    },
    tokens: { accent_primary: '#34D399' },
    generated_svgs: {}
  };

  const apiFetch = async (url) => {
    if (url === '/api/branding/presets') return { ok: true, status: 200, data: { presets: [] } };
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [{ slug: 'meridian-ops', brand_name: 'Meridian Operations' }] } };
    if (url === '/api/tenants/meridian-ops/brand') return { ok: true, status: 200, data: savedKit };
    if (url === '/api/tenants/meridian-ops/generative/status') {
      return { ok: true, status: 200, data: { cloud_egress_consent: true, model: 'gemini-2.5-flash-image', drafts: { mark: { status: 'staged', sha256: 'abcdef1234567890' } } } };
    }
    if (url === '/api/tenants/apex-field/generative/status') {
      return { ok: true, status: 200, data: { cloud_egress_consent: false, model: 'gemini-2.5-flash-image', drafts: {} } };
    }
    return { ok: true, status: 200, data: {} };
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();

  // Select saved tenant
  env.byId['saved-tenants-select'].value = 'meridian-ops';
  env.byId['saved-tenants-select'].dispatch('change');
  await env.flushMicrotasks();

  const loaded = {
    slug: env.byId['input-slug'].value,
    brand: env.byId['input-brand-name'].value,
    previewBadge: env.byId['preview-slug-badge'].textContent,
    markStatus: env.byId['asset-status-mark'].textContent,
    logoStatus: env.byId['asset-status-logo'].textContent,
    heroStatus: env.byId['asset-status-hero_graphic'].textContent,
    consent: env.byId['toggle-gen-consent'].checked,
    reviewHidden: env.byId['gen-draft-review'].hidden
  };

  // Select blank "New White-Label Tenant…" option
  env.byId['saved-tenants-select'].value = '';
  env.byId['saved-tenants-select'].dispatch('change');
  await env.flushMicrotasks();

  const reset = {
    slug: env.byId['input-slug'].value,
    brand: env.byId['input-brand-name'].value,
    previewBadge: env.byId['preview-slug-badge'].textContent,
    subdomainLinkHidden: env.byId['subdomain-live-link'].hidden,
    markStatus: env.byId['asset-status-mark'].textContent,
    logoStatus: env.byId['asset-status-logo'].textContent,
    heroStatus: env.byId['asset-status-hero_graphic'].textContent,
    consent: env.byId['toggle-gen-consent'].checked,
    genBtnDisabled: env.byId['btn-gen-draft'].disabled,
    reviewHidden: env.byId['gen-draft-review'].hidden
  };

  console.log(JSON.stringify({ loaded, reset }));
})();
"""
    )
    loaded = out["loaded"]
    assert loaded["slug"] == "meridian-ops"
    assert loaded["brand"] == "Meridian Operations"
    assert loaded["previewBadge"] == "meridian-ops"
    assert "Custom asset active" in loaded["markStatus"]
    assert "Custom asset active" in loaded["logoStatus"]
    assert "Custom asset active" in loaded["heroStatus"]
    assert loaded["consent"] is True
    assert loaded["reviewHidden"] is False

    reset = out["reset"]
    assert reset["slug"] == ""
    assert reset["brand"] == "Apex Field Systems"
    assert reset["previewBadge"] == "new-tenant"
    assert reset["subdomainLinkHidden"] is True
    assert reset["markStatus"] == "Using generated geometric SVG emblem"
    assert reset["logoStatus"] == "Using generated SVG wordmark"
    assert reset["heroStatus"] == "Using generated schematic SVG backdrop"
    assert reset["consent"] is False
    assert reset["genBtnDisabled"] is True
    assert reset["reviewHidden"] is True


def test_apply_launchpad_fail_closed_on_missing_slug_422_and_network_error() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  let mode = '422';
  const apiFetch = async (url, opts) => {
    if (url === '/api/branding/presets') return { ok: true, status: 200, data: { presets: [] } };
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [] } };
    if (url.includes('/generative/status')) return { ok: true, status: 200, data: { cloud_egress_consent: false, drafts: {} } };
    if (url.endsWith('/brand') && opts && opts.method === 'POST') {
      if (mode === '422') return { ok: false, status: 422, data: { message: 'Validation failed: invalid slug' } };
      if (mode === 'network') throw new Error('Network down');
      if (mode === 'ok') return { ok: true, status: 200, data: { brand_kit: { slug: 'verified-co', identity: { brand_name: 'Verified Co' }, tokens: {}, visuals: { asset_urls: {} }, generated_svgs: {} } } };
    }
    return { ok: true, status: 200, data: {} };
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();
  const initialHref = env.locationObj.href;

  const getStoredActiveTenant = () => {
    const k = Object.keys(env.storage).find(key => key.startsWith('flightdeck_active_tenant_v1'));
    return k ? (env.storage[k] || '') : '';
  };

  // 1. Missing slug
  env.byId['input-slug'].value = '';
  env.byId['btn-apply-launchpad'].click();
  await env.flushMicrotasks();
  const missingSlug = {
    hrefUnchanged: env.locationObj.href === initialHref,
    activeTenant: getStoredActiveTenant(),
    bannerHidden: env.byId['brand-status-banner'].hidden,
    bannerText: env.byId['brand-status-banner'].textContent
  };

  // 2. HTTP 422
  env.byId['input-slug'].value = 'bad-co';
  mode = '422';
  env.byId['btn-apply-launchpad'].click();
  await env.flushMicrotasks();
  const err422 = {
    hrefUnchanged: env.locationObj.href === initialHref,
    activeTenant: getStoredActiveTenant(),
    bannerHidden: env.byId['brand-status-banner'].hidden,
    bannerText: env.byId['brand-status-banner'].textContent
  };

  // 3. Network error
  mode = 'network';
  env.byId['btn-apply-launchpad'].click();
  await env.flushMicrotasks();
  const errNet = {
    hrefUnchanged: env.locationObj.href === initialHref,
    activeTenant: getStoredActiveTenant(),
    bannerHidden: env.byId['brand-status-banner'].hidden,
    bannerText: env.byId['brand-status-banner'].textContent
  };

  // 4. Success redirects and sets active tenant
  env.byId['input-slug'].value = 'verified-co';
  mode = 'ok';
  env.byId['btn-apply-launchpad'].click();
  await env.flushMicrotasks();
  const success = {
    href: env.locationObj.href,
    activeTenant: getStoredActiveTenant()
  };

  console.log(JSON.stringify({ missingSlug, err422, errNet, success }));
})();
"""
    )
    assert out["missingSlug"]["hrefUnchanged"] is True
    assert out["missingSlug"]["activeTenant"] == ""
    assert out["missingSlug"]["bannerHidden"] is False
    assert "slug" in out["missingSlug"]["bannerText"].lower()

    assert out["err422"]["hrefUnchanged"] is True
    assert out["err422"]["activeTenant"] == ""
    assert out["err422"]["bannerHidden"] is False
    assert "Validation failed" in out["err422"]["bannerText"]

    assert out["errNet"]["hrefUnchanged"] is True
    assert out["errNet"]["activeTenant"] == ""
    assert out["errNet"]["bannerHidden"] is False
    assert "draft" in out["errNet"]["bannerText"].lower()

    assert out["success"]["href"] == "/?tenant=verified-co"
    assert out["success"]["activeTenant"] == "verified-co"


def test_zero_egress_disable_and_busy_states_for_mutating_actions() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const deferreds = {};
  function defer(key) {
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    deferreds[key] = resolve;
    return promise;
  }

  const apiFetch = (url, opts) => {
    if (url === '/api/branding/presets') return Promise.resolve({ ok: true, status: 200, data: { presets: [] } });
    if (url === '/api/tenants') return Promise.resolve({ ok: true, status: 200, data: { tenants: [] } });
    if (url.includes('/generative/status')) return Promise.resolve({ ok: true, status: 200, data: { cloud_egress_consent: false, drafts: {} } });
    if (url.endsWith('/brand') && opts && opts.method === 'POST') return defer('save');
    if (url.endsWith('/generative/consent')) return Promise.resolve({ ok: true, status: 200, data: { consent: { cloud_egress_consent: true } } });
    if (url.endsWith('/generative/draft')) return defer('gen');
    if (url.endsWith('/generative/approve')) return defer('approve');
    if (url.endsWith('/generative/reject')) return defer('reject');
    return Promise.resolve({ ok: true, status: 200, data: {} });
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();

  // Zero-egress initially disables #btn-gen-draft
  const initialGen = {
    disabled: env.byId['btn-gen-draft'].disabled,
    ariaDisabled: env.byId['btn-gen-draft'].getAttribute('aria-disabled')
  };

  // Busy state during saveBrandKit()
  env.byId['input-slug'].value = 'apex-field';
  env.byId['btn-save-kit'].click();
  const duringSave = {
    saveDisabled: env.byId['btn-save-kit'].disabled,
    saveBusy: env.byId['btn-save-kit'].getAttribute('aria-busy'),
    saveText: env.byId['btn-save-kit'].textContent,
    applyDisabled: env.byId['btn-apply-launchpad'].disabled,
    applyBusy: env.byId['btn-apply-launchpad'].getAttribute('aria-busy')
  };
  deferreds.save({ ok: false, status: 500, data: { message: 'Server error' } });
  await env.flushMicrotasks();
  const afterSave = {
    saveDisabled: env.byId['btn-save-kit'].disabled,
    saveBusy: env.byId['btn-save-kit'].getAttribute('aria-busy'),
    saveText: env.byId['btn-save-kit'].textContent,
    applyDisabled: env.byId['btn-apply-launchpad'].disabled
  };

  // Toggle consent on -> enables #btn-gen-draft
  env.byId['toggle-gen-consent'].checked = true;
  env.byId['toggle-gen-consent'].dispatch('change');
  await env.flushMicrotasks();
  const afterConsent = {
    disabled: env.byId['btn-gen-draft'].disabled,
    ariaDisabled: env.byId['btn-gen-draft'].getAttribute('aria-disabled')
  };

  // Busy state during generateStagedDraft()
  env.byId['gen-prompt-input'].value = 'geometric avionics emblem';
  env.byId['btn-gen-draft'].click();
  const duringGen = {
    disabled: env.byId['btn-gen-draft'].disabled,
    busy: env.byId['btn-gen-draft'].getAttribute('aria-busy'),
    text: env.byId['btn-gen-draft'].textContent
  };
  deferreds.gen({ ok: true, status: 200, data: { draft: { status: 'staged', sha256: '1234567890abcdef' } } });
  await env.flushMicrotasks();
  const afterGen = {
    disabled: env.byId['btn-gen-draft'].disabled,
    busy: env.byId['btn-gen-draft'].getAttribute('aria-busy'),
    text: env.byId['btn-gen-draft'].textContent
  };

  // Busy state during approveAndFreezeDraft()
  env.byId['btn-gen-approve'].click();
  const duringApprove = {
    approveDisabled: env.byId['btn-gen-approve'].disabled,
    approveBusy: env.byId['btn-gen-approve'].getAttribute('aria-busy'),
    approveText: env.byId['btn-gen-approve'].textContent,
    rejectDisabled: env.byId['btn-gen-reject'].disabled
  };
  deferreds.approve({ ok: true, status: 200, data: { provenance: { status: 'approved', sha256: '1234567890abcdef' } } });
  await env.flushMicrotasks();
  const afterApprove = {
    approveDisabled: env.byId['btn-gen-approve'].disabled,
    approveBusy: env.byId['btn-gen-approve'].getAttribute('aria-busy'),
    approveText: env.byId['btn-gen-approve'].textContent,
    rejectDisabled: env.byId['btn-gen-reject'].disabled
  };

  // Busy state during rejectStagedDraft()
  env.byId['btn-gen-reject'].click();
  const duringReject = {
    rejectDisabled: env.byId['btn-gen-reject'].disabled,
    rejectBusy: env.byId['btn-gen-reject'].getAttribute('aria-busy'),
    rejectText: env.byId['btn-gen-reject'].textContent,
    approveDisabled: env.byId['btn-gen-approve'].disabled
  };
  deferreds.reject({ ok: true, status: 200, data: { rejected: true } });
  await env.flushMicrotasks();
  const afterReject = {
    rejectDisabled: env.byId['btn-gen-reject'].disabled,
    rejectBusy: env.byId['btn-gen-reject'].getAttribute('aria-busy'),
    rejectText: env.byId['btn-gen-reject'].textContent,
    approveDisabled: env.byId['btn-gen-approve'].disabled
  };

  console.log(JSON.stringify({
    initialGen, duringSave, afterSave, afterConsent,
    duringGen, afterGen, duringApprove, afterApprove, duringReject, afterReject
  }));
})();
"""
    )
    assert out["initialGen"] == {"disabled": True, "ariaDisabled": "true"}
    assert out["duringSave"]["saveDisabled"] is True
    assert out["duringSave"]["saveBusy"] == "true"
    assert out["duringSave"]["saveText"] == "Saving…"
    assert out["duringSave"]["applyDisabled"] is True
    assert out["duringSave"]["applyBusy"] == "true"
    assert out["afterSave"] == {
        "saveDisabled": False,
        "saveBusy": None,
        "saveText": "Save Brand Kit",
        "applyDisabled": False,
    }
    assert out["afterConsent"] == {"disabled": False, "ariaDisabled": "false"}
    assert out["duringGen"] == {"disabled": True, "busy": "true", "text": "Generating…"}
    assert out["afterGen"] == {"disabled": False, "busy": None, "text": "Generate Draft"}
    assert out["duringApprove"] == {
        "approveDisabled": True,
        "approveBusy": "true",
        "approveText": "Approving…",
        "rejectDisabled": True,
    }
    assert out["afterApprove"] == {
        "approveDisabled": False,
        "approveBusy": None,
        "approveText": "Approve & Freeze",
        "rejectDisabled": False,
    }
    assert out["duringReject"] == {
        "rejectDisabled": True,
        "rejectBusy": "true",
        "rejectText": "Rejecting…",
        "approveDisabled": True,
    }
    assert out["afterReject"] == {
        "rejectDisabled": False,
        "rejectBusy": None,
        "rejectText": "Reject Draft",
        "approveDisabled": False,
    }


def test_slug_edit_debounces_generative_status_and_discards_stale_responses() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const statusResolvers = {};
  const statusCalls = [];

  const apiFetch = (url) => {
    if (url === '/api/branding/presets') return Promise.resolve({ ok: true, status: 200, data: { presets: [] } });
    if (url === '/api/tenants') return Promise.resolve({ ok: true, status: 200, data: { tenants: [] } });
    if (url.includes('/generative/status')) {
      statusCalls.push(url);
      if (url.includes('slug-a') || url.includes('slug-b')) {
        return new Promise(resolve => { statusResolvers[url] = resolve; });
      }
      return Promise.resolve({ ok: true, status: 200, data: { cloud_egress_consent: false, drafts: {} } });
    }
    return Promise.resolve({ ok: true, status: 200, data: {} });
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();

  // Edit slug to slug-a and flush debounce timer -> fires request A
  env.byId['input-slug'].value = 'slug-a';
  env.byId['input-slug'].dispatch('input');
  await env.flushTimers();

  // Before request A resolves, edit slug to slug-b and flush debounce timer -> fires request B
  env.byId['input-slug'].value = 'slug-b';
  env.byId['input-slug'].dispatch('input');
  await env.flushTimers();

  // Request B resolves first with consent = false
  statusResolvers['/api/tenants/slug-b/generative/status']({
    ok: true,
    status: 200,
    data: { cloud_egress_consent: false, model: 'model-b', drafts: {} }
  });
  await env.flushMicrotasks();

  // Stale Request A resolves later with consent = true -> must be discarded!
  statusResolvers['/api/tenants/slug-a/generative/status']({
    ok: true,
    status: 200,
    data: { cloud_egress_consent: true, model: 'model-a', drafts: {} }
  });
  await env.flushMicrotasks();

  const afterStaleA = {
    consentChecked: env.byId['toggle-gen-consent'].checked,
    genBtnDisabled: env.byId['btn-gen-draft'].disabled,
    consentPill: env.byId['gen-consent-pill'].textContent
  };

  // Clearing slug disables #btn-gen-draft immediately
  env.byId['input-slug'].value = '';
  env.byId['input-slug'].dispatch('input');
  const afterClear = {
    genBtnDisabled: env.byId['btn-gen-draft'].disabled,
    ariaDisabled: env.byId['btn-gen-draft'].getAttribute('aria-disabled')
  };

  console.log(JSON.stringify({ statusCalls, afterStaleA, afterClear }));
})();
"""
    )
    assert "/api/tenants/slug-a/generative/status" in out["statusCalls"]
    assert "/api/tenants/slug-b/generative/status" in out["statusCalls"]
    assert out["afterStaleA"]["consentChecked"] is False
    assert out["afterStaleA"]["genBtnDisabled"] is True
    assert out["afterStaleA"]["consentPill"] == "ZERO-EGRESS BLOCKED"
    assert out["afterClear"] == {"genBtnDisabled": True, "ariaDisabled": "true"}


def test_approve_and_freeze_syncs_custom_assets_clears_reset_flag_and_saves_draft() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  let savedPayload = null;
  const savedKit = {
    slug: 'meridian-ops',
    identity: {
      brand_name: 'Meridian Operations',
      workspace_title: 'DISPATCH HUB',
      tagline: 'Isolated Grid Dispatch',
      domain: 'ops.meridian.example',
      footer_label: 'Meridian Ops',
      support_label: 'noc@meridian.example'
    },
    theme: {
      preset_id: 'emerald-avionics',
      primary: '#34D399',
      secondary: '#2DD4BF',
      canvas: '#090E11',
      surface: '#101B21',
      font_display: 'Barlow',
      font_body: 'Inter'
    },
    visuals: {
      emblem_style: 'hex-frame',
      backdrop_style: 'blueprint-datum',
      asset_urls: {
        mark: '/api/tenants/meridian-ops/assets/mark?old=1'
      },
      custom_assets: {
        mark: { filename: 'old-mark.png', url: '/api/tenants/meridian-ops/assets/mark?old=1', sha256: 'oldhash1111111111' }
      }
    },
    tokens: { accent_primary: '#34D399' },
    generated_svgs: {}
  };

  const approvedAsset = {
    slot: 'mark',
    filename: 'mark.png',
    bytes: 4096,
    sha256: 'abcdef1234567890fedcba0987654321',
    url: '/api/tenants/meridian-ops/assets/mark'
  };

  const apiFetch = async (url, opts) => {
    if (url === '/api/branding/presets') return { ok: true, status: 200, data: { presets: [] } };
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [{ slug: 'meridian-ops', brand_name: 'Meridian Operations' }] } };
    if (url === '/api/tenants/meridian-ops/brand' && (!opts || opts.method !== 'POST')) {
      return { ok: true, status: 200, data: savedKit };
    }
    if (url === '/api/tenants/meridian-ops/brand' && opts && opts.method === 'POST') {
      savedPayload = JSON.parse(opts.body);
      return { ok: true, status: 200, data: { brand_kit: savedKit } };
    }
    if (url === '/api/tenants/meridian-ops/generative/status') {
      return { ok: true, status: 200, data: { cloud_egress_consent: true, model: 'gemini-2.5-flash-image', drafts: { mark: { status: 'staged', sha256: 'abcdef1234567890' } } } };
    }
    if (url === '/api/tenants/meridian-ops/generative/approve') {
      return {
        ok: true,
        status: 200,
        data: {
          ok: true,
          asset: approvedAsset,
          provenance: { status: 'approved', sha256: approvedAsset.sha256 },
          publish_status: 'published',
          publish: { status: 'published', published: true, subdomain_slug: 'meridian-ops' }
        }
      };
    }
    return { ok: true, status: 200, data: {} };
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();

  // Load tenant with an existing custom mark asset
  env.byId['saved-tenants-select'].value = 'meridian-ops';
  env.byId['saved-tenants-select'].dispatch('change');
  await env.flushMicrotasks();

  // Clear the mark slot (sets state.clearedSlots.mark = true and removes custom asset)
  env.byId['btn-reset-mark'].click();
  await env.flushTimers();
  const emblemAfterReset = env.byId['pv-emblem-img'].src;

  // Approve generative draft for mark -> must clear clearedSlots, update customAssetUrls & custom_assets, render preview, schedule draft save
  env.timers.splice(0, env.timers.length);
  env.byId['btn-gen-approve'].click();
  await env.flushMicrotasks();

  const emblemAfterApprove = env.byId['pv-emblem-img'].src;
  const scheduledTimersCount = env.timers.filter(t => !t.cleared).length;
  await env.flushTimers();

  const draftKey = 'flightdeck_brand_draft_v1:meridian-ops';
  const storedDraft = env.storage[draftKey] ? JSON.parse(env.storage[draftKey]) : null;

  // Trigger saveBrandKit to verify buildKitPayload serializes the newly approved custom_assets[slot]
  env.byId['btn-save-kit'].click();
  await env.flushMicrotasks();

  console.log(JSON.stringify({
    emblemAfterReset,
    emblemAfterApprove,
    scheduledTimersCount,
    draftHasCustomAsset: Boolean(storedDraft && storedDraft.visuals && storedDraft.visuals.custom_assets && storedDraft.visuals.custom_assets.mark && storedDraft.visuals.custom_assets.mark.sha256 === approvedAsset.sha256),
    savedCustomAssetSha: savedPayload && savedPayload.visuals && savedPayload.visuals.custom_assets && savedPayload.visuals.custom_assets.mark ? savedPayload.visuals.custom_assets.mark.sha256 : null
  }));
})();
"""
    )
    assert out["emblemAfterReset"].startswith("data:image/svg+xml")
    assert out["emblemAfterApprove"].startswith("/api/tenants/meridian-ops/assets/mark?t=")
    assert out["scheduledTimersCount"] >= 1
    assert out["draftHasCustomAsset"] is True
    assert out["savedCustomAssetSha"] == "abcdef1234567890fedcba0987654321"


def test_color_primary_120_inputs_cause_zero_preset_grid_rebuilds() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const presets = [
    { id: 'obsidian-cyan', name: 'Obsidian Cyan', canvas: '#0B0D14', surface: '#111827', primary: '#38BDF8', secondary: '#818CF8', emblem_style: 'compass-grid', backdrop_style: 'coordinate-grid' },
    { id: 'emerald-avionics', name: 'Emerald Avionics', canvas: '#090E11', surface: '#101B21', primary: '#34D399', secondary: '#2DD4BF', emblem_style: 'hex-frame', backdrop_style: 'blueprint-datum' },
    { id: 'amber-telemetry', name: 'Amber Telemetry', canvas: '#120E0A', surface: '#1E1710', primary: '#F59E0B', secondary: '#FB923C', emblem_style: 'radar-ring', backdrop_style: 'topographic' },
    { id: 'crimson-ops', name: 'Crimson Ops', canvas: '#120A0D', surface: '#1F1117', primary: '#F43F5E', secondary: '#FB7185', emblem_style: 'shield-crest', backdrop_style: 'orbital-grid' },
    { id: 'slate-cobalt', name: 'Slate Cobalt', canvas: '#0A0F1A', surface: '#141E30', primary: '#60A5FA', secondary: '#A78BFA', emblem_style: 'delta-wing', backdrop_style: 'isometric' }
  ];

  const apiFetch = async (url) => {
    if (url === '/api/branding/presets') {
      return { ok: true, status: 200, data: { presets, emblem_styles: ['compass-grid'], backdrop_styles: ['coordinate-grid'] } };
    }
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [] } };
    if (url.includes('/generative/status')) return { ok: true, status: 200, data: { cloud_egress_consent: false, drafts: {} } };
    return { ok: true, status: 200, data: {} };
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();

  const grid = env.byId['preset-cards-grid'];
  // Select the first preset so state.theme.preset_id is initially non-empty
  grid.children[0].click();
  await env.flushMicrotasks();

  const initialButtons = grid.children.slice();
  const initiallyActive = initialButtons.map(b => b.classList.contains('is-active'));

  // Wrap grid.appendChild and document.createElement to count any DOM rebuilds during 120 color inputs
  let gridAppendCalls = 0;
  let createdElements = 0;
  const origAppend = grid.appendChild.bind(grid);
  grid.appendChild = (child) => {
    gridAppendCalls += 1;
    return origAppend(child);
  };
  const origCreate = env.sandbox.document.createElement.bind(env.sandbox.document);
  env.sandbox.document.createElement = (tag) => {
    createdElements += 1;
    return origCreate(tag);
  };

  const picker = env.byId['color-primary'];
  for (let i = 0; i < 120; i += 1) {
    const hex = '#' + (0x100000 + i * 1024).toString(16).slice(-6).toUpperCase();
    picker.value = hex;
    picker.dispatch('input');
  }

  const afterButtons = grid.children.slice();
  const sameReferences = initialButtons.length === afterButtons.length && initialButtons.every((b, idx) => b === afterButtons[idx]);
  const activeAfter = afterButtons.map(b => b.classList.contains('is-active'));

  console.log(JSON.stringify({
    presetCount: initialButtons.length,
    initiallyActive,
    activeAfter,
    gridAppendCalls,
    createdElements,
    sameReferences
  }));
})();
"""
    )
    assert out["presetCount"] == 5
    assert out["initiallyActive"] == [True, False, False, False, False]
    assert out["activeAfter"] == [False, False, False, False, False]
    assert out["gridAppendCalls"] == 0
    assert out["createdElements"] == 0
    assert out["sameReferences"] is True


def test_overlapping_fetch_preview_aborts_prior_drops_stale_and_suppresses_abort_offline_warning() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  const previewRequests = [];

  const apiFetch = (url, opts) => {
    if (url === '/api/branding/presets') return Promise.resolve({ ok: true, status: 200, data: { presets: [] } });
    if (url === '/api/tenants') return Promise.resolve({ ok: true, status: 200, data: { tenants: [] } });
    if (url.includes('/generative/status')) return Promise.resolve({ ok: true, status: 200, data: { cloud_egress_consent: false, drafts: {} } });
    if (url === '/api/tenants/preview') {
      let resolve;
      const promise = new Promise(r => { resolve = r; });
      previewRequests.push({
        body: JSON.parse(opts.body),
        signal: opts.signal,
        resolve
      });
      return promise;
    }
    return Promise.resolve({ ok: true, status: 200, data: {} });
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();

  // Clear initial boot preview requests
  previewRequests.splice(0, previewRequests.length);

  // Trigger preview #1 (#112233)
  env.byId['color-primary'].value = '#112233';
  env.byId['color-primary'].dispatch('input');
  await env.flushTimers();

  // Before preview #1 settles, trigger preview #2 (#44CC88)
  env.byId['color-primary'].value = '#44CC88';
  env.byId['color-primary'].dispatch('input');
  await env.flushTimers();

  const req1 = previewRequests[0];
  const req2 = previewRequests[1];
  const req1Aborted = Boolean(req1 && req1.signal && req1.signal.aborted);
  const req2Aborted = Boolean(req2 && req2.signal && req2.signal.aborted);

  // Resolve newer preview #2 first -> Live API Mode with #44CC88
  req2.resolve({
    ok: true,
    status: 200,
    data: {
      brand_kit: {
        slug: 'apex-field',
        identity: { brand_name: 'Newer Preview Brand', workspace_title: 'OPS' },
        tokens: { accent_primary: '#44CC88' },
        visuals: { asset_urls: {} },
        generated_svgs: {}
      }
    }
  });
  await env.flushMicrotasks();

  // Now resolve older preview #1 late with a stale brand_kit -> must be dropped
  req1.resolve({
    ok: true,
    status: 200,
    data: {
      brand_kit: {
        slug: 'apex-field',
        identity: { brand_name: 'Stale Older Brand', workspace_title: 'OPS' },
        tokens: { accent_primary: '#112233' },
        visuals: { asset_urls: {} },
        generated_svgs: {}
      }
    }
  });
  await env.flushMicrotasks();

  const afterStaleResolve = {
    heroTitle: env.byId['pv-hero-title'].textContent,
    primaryVar: env.byId['live-preview-frame'].style.getPropertyValue('--pv-primary'),
    previewMode: env.byId['preview-mode-label'].textContent,
    bannerHidden: env.byId['brand-status-banner'].hidden
  };

  // Trigger preview #3 and preview #4, and simulate apiFetch returning { ok: false, status: 0 } on aborted #3
  env.byId['color-primary'].value = '#AA1122';
  env.byId['color-primary'].dispatch('input');
  await env.flushTimers();

  env.byId['color-primary'].value = '#22BBFF';
  env.byId['color-primary'].dispatch('input');
  await env.flushTimers();

  const req3 = previewRequests[2];
  const req4 = previewRequests[3];

  // Resolve #4 as live success first
  req4.resolve({
    ok: true,
    status: 200,
    data: {
      brand_kit: {
        slug: 'apex-field',
        identity: { brand_name: 'Latest Live Brand', workspace_title: 'OPS' },
        tokens: { accent_primary: '#22BBFF' },
        visuals: { asset_urls: {} },
        generated_svgs: {}
      }
    }
  });
  await env.flushMicrotasks();

  // Resolve aborted #3 with status: 0 (matching apiFetch AbortError handling) -> must NOT show offline banner or flip preview mode
  req3.resolve({ ok: false, status: 0, data: null });
  await env.flushMicrotasks();

  const afterAbortStatusZero = {
    req3Aborted: Boolean(req3 && req3.signal && req3.signal.aborted),
    heroTitle: env.byId['pv-hero-title'].textContent,
    previewMode: env.byId['preview-mode-label'].textContent,
    bannerHidden: env.byId['brand-status-banner'].hidden,
    bannerText: env.byId['brand-status-banner'].textContent
  };

  console.log(JSON.stringify({
    requestCount: previewRequests.length,
    req1Aborted,
    req2Aborted,
    afterStaleResolve,
    afterAbortStatusZero
  }));
})();
"""
    )
    assert out["requestCount"] == 4
    assert out["req1Aborted"] is True
    assert out["req2Aborted"] is False
    assert out["afterStaleResolve"] == {
        "heroTitle": "Newer Preview Brand",
        "primaryVar": "#44CC88",
        "previewMode": "Live API Mode",
        "bannerHidden": True,
    }
    assert out["afterAbortStatusZero"]["req3Aborted"] is True
    assert out["afterAbortStatusZero"]["heroTitle"] == "Latest Live Brand"
    assert out["afterAbortStatusZero"]["previewMode"] == "Live API Mode"
    assert out["afterAbortStatusZero"]["bannerHidden"] is True


def test_initial_boot_clears_sample_slug_and_skips_cross_tenant_template_defaults() -> None:
    html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "branding.html").read_text(encoding="utf-8")
    assert 'id="input-slug" type="text" maxlength="48" value="" placeholder="e.g., apex-field"' in html
    assert 'id="subdomain-live-link" href="" hidden' in html
    assert '>new-tenant</span>' in html

    out = _run_node(
        _HARNESS
        + """
(async () => {
  const requests = [];
  const apiFetch = async (url, opts) => {
    requests.push({
      url: String(url),
      headers: (opts && opts.headers) ? Object.assign({}, opts.headers) : {}
    });
    if (url === '/api/branding/presets') return { ok: true, status: 200, data: { presets: [] } };
    if (url === '/api/tenants') return { ok: true, status: 200, data: { tenants: [] } };
    if (url === '/api/tenants/preview') {
      return {
        ok: true,
        status: 200,
        data: {
          brand_kit: {
            slug: 'partner-preview',
            identity: { brand_name: 'Apex Field Systems', workspace_title: 'OPERATIONS COMMAND' },
            tokens: {},
            visuals: { asset_urls: {} },
            generated_svgs: {}
          }
        }
      };
    }
    return { ok: true, status: 200, data: { enabled_templates: [], shared_defaults: {} } };
  };

  const env = createStudioEnv({ apiFetch });
  await env.flushMicrotasks();
  await env.flushTimers();
  await env.flushMicrotasks();

  console.log(JSON.stringify({
    slug: env.byId['input-slug'].value,
    previewBadge: env.byId['preview-slug-badge'].textContent,
    subdomainLinkHidden: env.byId['subdomain-live-link'].hidden,
    subdomainLinkHref: env.byId['subdomain-live-link'].href,
    requests
  }));
})();
"""
    )
    assert out["slug"] == ""
    assert out["previewBadge"] == "new-tenant"
    assert out["subdomainLinkHidden"] is True
    assert out["subdomainLinkHref"] == ""

    urls = [req["url"] for req in out["requests"]]
    assert not any("apex-field" in u for u in urls), f"Unexpected apex-field request on boot: {urls}"
    for req in out["requests"]:
        if req["url"].startswith("/api/tenant/template-defaults"):
            assert "tenant_id=" not in req["url"], f"Unexpected tenant_id query param on boot: {req}"
            assert not req["headers"].get("X-Tenant-Id"), f"Unexpected X-Tenant-Id header on boot: {req}"


def test_playwright_branding_initial_boot_zero_403_and_hidden_auth_banner(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import mimetypes
    import threading
    from http.server import ThreadingHTTPServer

    playwright_sync = pytest.importorskip("playwright.sync_api")

    from backend import app as flightdeck_app
    from backend import db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tmp_path / "tenants"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(tmp_path / "tenant_assets"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.reset_init_state()
    db.init_db()

    dashboard_dir = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"

    class _StaticAndApiHandler(flightdeck_app.FlightDeckAPIHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/"):
                super().do_GET()
                return
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            fpath = (dashboard_dir / rel).resolve()
            if not fpath.is_file() or not str(fpath).startswith(str(dashboard_dir.resolve())):
                self.send_response(404)
                self.end_headers()
                return
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticAndApiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            api_responses: list[tuple[str, int]] = []
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "response",
                lambda resp: api_responses.append((resp.url, resp.status))
                if "/api/" in resp.url
                else None,
            )

            page.goto(f"http://127.0.0.1:{port}/branding.html", wait_until="load")
            page.wait_for_timeout(800)

            assert not page_errors, f"Unexpected page errors: {page_errors}"
            assert not any("tenant_id=apex-field" in u for u, _ in api_responses), (
                f"Unexpected apex-field template-defaults request: {api_responses}"
            )
            forbidden = [(u, s) for u, s in api_responses if s == 403]
            assert not forbidden, f"Unexpected HTTP 403 responses on /branding.html boot: {forbidden}"

            assert page.locator("#fd-auth-banner-slot").is_hidden()
            assert page.locator("#subdomain-live-link").is_hidden()
            assert page.locator("#input-slug").input_value() == ""
            assert page.locator("#input-slug").get_attribute("placeholder") == "e.g., apex-field"
            assert page.locator("#preview-slug-badge").inner_text().strip() == "new-tenant"
            browser.close()
    finally:
        server.shutdown()
        db.reset_init_state()


def test_unsaved_and_server_isolated_controls_sync_and_unlock_after_save() -> None:
    out = _run_node(
        _HARNESS
        + """
(async () => {
  let savedSlugs = new Set();
  const postCalls = [];
  const statusCalls = [];

  const apiFetch = (url, opts) => {
    const method = (opts && opts.method) || 'GET';
    if (method === 'POST') {
      postCalls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
    }
    if (url === '/api/branding/presets') return Promise.resolve({ ok: true, status: 200, data: { presets: [] } });
    if (url === '/api/tenants') return Promise.resolve({ ok: true, status: 200, data: { tenants: [] } });
    if (url === '/api/tenants/new-unsaved/generative/status') {
      statusCalls.push(url);
      if (savedSlugs.has('new-unsaved')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          data: { persisted: true, isolated: false, isolation_mode: 'STANDARD', cloud_egress_consent: false, drafts: {} }
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        data: { persisted: false, isolated: false, isolation_mode: 'UNSAVED', cloud_egress_consent: false, drafts: {} }
      });
    }
    if (url === '/api/tenants/server-iso/generative/status') {
      statusCalls.push(url);
      return Promise.resolve({
        ok: true,
        status: 200,
        data: { persisted: true, isolated: true, isolation_mode: 'CLIENT-ISOLATED', cloud_egress_consent: false, drafts: {} }
      });
    }
    if (url === '/api/tenants/new-unsaved/brand' && method === 'POST') {
      savedSlugs.add('new-unsaved');
      return Promise.resolve({
        ok: true,
        status: 200,
        data: {
          brand_kit: {
            slug: 'new-unsaved',
            isolated: false,
            isolation_mode: 'STANDARD',
            identity: { brand_name: 'New Unsaved Co', workspace_title: 'OPS', tagline: 'Field Ops' },
            theme: { primary: '#38BDF8', secondary: '#818CF8', canvas: '#0B0D14', surface: '#111827' },
            visuals: { emblem_style: 'compass-grid', backdrop_style: 'coordinate-grid', custom_assets: {} },
            generated_svgs: {}
          }
        }
      });
    }
    if (url === '/api/tenants/new-unsaved/onboarding/assist' && method === 'POST') {
      return Promise.resolve({
        ok: true,
        status: 200,
        data: { reply: 'Local Ollama suggestion ready.', provider: 'ollama', model: 'qwen2.5:3b-instruct', proposed_diff: [] }
      });
    }
    return Promise.resolve({ ok: true, status: 200, data: {} });
  };

  const env = createStudioEnv({ apiFetch });
  // Attach assistant and preview isolation badge elements to the harness DOM
  const extraIds = [
    ['span', 'assistant-isolation-badge', { textContent: '' }],
    ['div', 'assistant-isolated-notice', { hidden: true, textContent: '' }],
    ['input', 'toggle-assist-gemini', { type: 'checkbox', checked: false }],
    ['input', 'input-assist-url', { value: '' }],
    ['button', 'btn-assist-scrape', { textContent: 'Scrape' }],
    ['textarea', 'input-assist-prompt', { value: '' }],
    ['button', 'btn-assist-send', { textContent: 'Send →' }],
    ['div', 'assistant-messages', {}],
    ['span', 'assistant-status-text', { textContent: '' }],
    ['span', 'pv-status-badge', { textContent: '[STANDARD]' }]
  ];
  extraIds.forEach(([tag, id, init]) => {
    const el = createElement(tag, id);
    Object.assign(el, init);
    env.byId[id] = el;
  });

  await env.flushMicrotasks();

  // 1. Type an unsaved slug -> status returns persisted: false, isolation_mode: UNSAVED
  env.byId['input-slug'].value = 'new-unsaved';
  env.byId['input-slug'].dispatch('input');
  await env.flushTimers();
  await env.flushMicrotasks();

  const unsavedState = {
    consentDisabled: env.byId['toggle-gen-consent'].disabled,
    draftDisabled: env.byId['btn-gen-draft'].disabled,
    geminiDisabled: env.byId['toggle-assist-gemini'].disabled,
    urlDisabled: env.byId['input-assist-url'].disabled,
    scrapeDisabled: env.byId['btn-assist-scrape'].disabled,
    consentPill: env.byId['gen-consent-pill'].textContent,
    policyNotice: env.byId['gen-policy-notice'].textContent,
    assistNoticeHidden: env.byId['assistant-isolated-notice'].hidden,
    assistNoticeText: env.byId['assistant-isolated-notice'].textContent
  };

  // Attempt enabling consent while unsaved -> must NOT POST to /generative/consent
  const postCountBeforeConsent = postCalls.length;
  env.byId['toggle-gen-consent'].checked = true;
  env.byId['toggle-gen-consent'].dispatch('change');
  await env.flushMicrotasks();
  const consentPostsBlocked = postCalls.length === postCountBeforeConsent;

  // 2. Save Step 1 (saveBrandKit) -> calls loadGenerativeStatus and unlocks controls for STANDARD tenant
  const statusCountBeforeSave = statusCalls.length;
  env.byId['btn-save-kit'].click();
  await env.flushMicrotasks();
  await env.flushMicrotasks();

  const afterSaveState = {
    statusReloaded: statusCalls.length > statusCountBeforeSave,
    consentDisabled: env.byId['toggle-gen-consent'].disabled,
    geminiDisabled: env.byId['toggle-assist-gemini'].disabled,
    urlDisabled: env.byId['input-assist-url'].disabled,
    scrapeDisabled: env.byId['btn-assist-scrape'].disabled,
    assistNoticeHidden: env.byId['assistant-isolated-notice'].hidden,
    consentPill: env.byId['gen-consent-pill'].textContent
  };

  // 3. Switch to server-isolated tenant (local select still STANDARD) -> server isolated: true disables cloud controls
  env.byId['input-slug'].value = 'server-iso';
  env.byId['input-slug'].dispatch('input');
  await env.flushTimers();
  await env.flushMicrotasks();

  const serverIsoState = {
    consentDisabled: env.byId['toggle-gen-consent'].disabled,
    draftDisabled: env.byId['btn-gen-draft'].disabled,
    geminiDisabled: env.byId['toggle-assist-gemini'].disabled,
    urlDisabled: env.byId['input-assist-url'].disabled,
    scrapeDisabled: env.byId['btn-assist-scrape'].disabled,
    assistNoticeHidden: env.byId['assistant-isolated-notice'].hidden,
    assistNoticeText: env.byId['assistant-isolated-notice'].textContent,
    pvBadge: env.byId['pv-status-badge'].textContent
  };

  const postCountBeforeIsoConsent = postCalls.length;
  env.byId['toggle-gen-consent'].checked = true;
  env.byId['toggle-gen-consent'].dispatch('change');
  await env.flushMicrotasks();
  const isoConsentPostsBlocked = postCalls.length === postCountBeforeIsoConsent;

  console.log(JSON.stringify({
    unsavedState,
    consentPostsBlocked,
    afterSaveState,
    serverIsoState,
    isoConsentPostsBlocked
  }));
})();
"""
    )

    unsaved = out["unsavedState"]
    assert unsaved["consentDisabled"] is True
    assert unsaved["draftDisabled"] is True
    assert unsaved["geminiDisabled"] is True
    assert unsaved["urlDisabled"] is True
    assert unsaved["scrapeDisabled"] is True
    assert unsaved["consentPill"] == "SAVE TENANT FIRST"
    assert "Save Step 1" in unsaved["policyNotice"]
    assert unsaved["assistNoticeHidden"] is False
    assert "Save Step 1" in unsaved["assistNoticeText"]
    assert "Ollama" in unsaved["assistNoticeText"]
    assert out["consentPostsBlocked"] is True

    after_save = out["afterSaveState"]
    assert after_save["statusReloaded"] is True
    assert after_save["consentDisabled"] is False
    assert after_save["geminiDisabled"] is False
    assert after_save["urlDisabled"] is False
    assert after_save["scrapeDisabled"] is False
    assert after_save["assistNoticeHidden"] is True
    assert after_save["consentPill"] == "ZERO-EGRESS BLOCKED"

    server_iso = out["serverIsoState"]
    assert server_iso["consentDisabled"] is True
    assert server_iso["draftDisabled"] is True
    assert server_iso["geminiDisabled"] is True
    assert server_iso["urlDisabled"] is True
    assert server_iso["scrapeDisabled"] is True
    assert server_iso["assistNoticeHidden"] is False
    assert "CLIENT-ISOLATED" in server_iso["assistNoticeText"]
    assert server_iso["pvBadge"] == "[CLIENT-ISOLATED]"
    assert out["isoConsentPostsBlocked"] is True

