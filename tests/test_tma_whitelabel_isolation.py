"""Regression tests for TMA white-label detection, entity filter, work-order labels, and input value scrubbing."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
for _p in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import branding  # noqa: E402


def _run_tma_vm_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    branding_js = ASSETS_DIR / "flightdeck-branding.js"
    tma_app_js = ASSETS_DIR / "flightdeck-tma-app.js"
    script = f"""
const fs = require('fs');
const vm = require('vm');

const brandingCode = fs.readFileSync({json.dumps(str(branding_js))}, 'utf8');
const tmaAppCode = fs.readFileSync({json.dumps(str(tma_app_js))}, 'utf8');
const cfg = {json.dumps(scenario)};

const byId = new Map();
const allElements = [];

function makeClassList(el) {{
  return {{
    toggle(cls, force) {{
      const set = new Set(String(el.className || '').split(/\\s+/).filter(Boolean));
      if (force === undefined) {{
        if (set.has(cls)) set.delete(cls);
        else set.add(cls);
      }} else if (force) {{
        set.add(cls);
      }} else {{
        set.delete(cls);
      }}
      el.className = Array.from(set).join(' ');
    }},
    add(cls) {{ this.toggle(cls, true); }},
    remove(cls) {{ this.toggle(cls, false); }}
  }};
}}

function matchesSimpleSelector(el, sel) {{
  const s = sel.trim();
  if (!s) return false;
  if (s.startsWith('#')) return el.id === s.slice(1);
  if (s === 'input') return el.tagName === 'INPUT';
  if (s === 'textarea') return el.tagName === 'TEXTAREA';
  if (s === 'header') return el.tagName === 'HEADER';
  if (s === 'main') return el.tagName === 'MAIN';
  if (s === 'footer') return el.tagName === 'FOOTER';
  const attrMatch = s.match(/^\\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\\]$/);
  if (attrMatch) {{
    const attrName = attrMatch[1];
    const expected = attrMatch[2];
    const val = el.getAttribute(attrName);
    if (expected === undefined) return val !== null;
    return val === expected;
  }}
  if (s === '.tma-tab[data-view]') {{
    return String(el.className || '').split(/\\s+/).includes('tma-tab') && Boolean(el.dataset.view);
  }}
  return false;
}}

function collectDescendants(root) {{
  const out = [];
  function walk(node) {{
    for (const child of node.children || []) {{
      out.push(child);
      walk(child);
    }}
  }}
  walk(root);
  return out;
}}

function makeEl(tag, id) {{
  const listeners = new Map();
  let _textContent = '';
  const el = {{
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    type: '',
    className: '',
    get textContent() {{ return _textContent; }},
    set textContent(v) {{
      _textContent = String(v);
      this.children = [];
    }},
    value: '',
    href: '',
    hidden: false,
    disabled: false,
    children: [],
    dataset: {{}},
    attrs: {{}},
    style: {{ setProperty() {{}} }},
    parentNode: null,
    get parentElement() {{ return this.parentNode; }},
    appendChild(child) {{
      child.parentNode = this;
      this.children.push(child);
      if (child.id) byId.set(child.id, child);
      return child;
    }},
    removeChild(child) {{
      const idx = this.children.indexOf(child);
      if (idx !== -1) this.children.splice(idx, 1);
      if (child.id) byId.delete(child.id);
      child.parentNode = null;
    }},
    setAttribute(k, v) {{
      this.attrs[k] = String(v);
      if (k === 'id') {{
        this.id = String(v);
        byId.set(this.id, this);
      }}
    }},
    getAttribute(k) {{
      return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
    }},
    addEventListener(type, fn) {{
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    }},
    dispatchEvent(evt) {{
      const list = listeners.get(evt.type) || [];
      for (const fn of list) fn(evt);
    }},
    click() {{
      this.dispatchEvent({{ type: 'click', target: this, preventDefault() {{}} }});
    }},
    querySelector(selector) {{
      const matches = this.querySelectorAll(selector);
      return matches.length ? matches[0] : null;
    }},
    querySelectorAll(selector) {{
      const parts = selector.split(',').map((p) => p.trim()).filter(Boolean);
      return collectDescendants(this).filter((node) => parts.some((p) => matchesSimpleSelector(node, p)));
    }}
  }};
  el.classList = makeClassList(el);
  if (el.id) byId.set(el.id, el);
  allElements.push(el);
  return el;
}}

const docEl = makeEl('html');
if (cfg.tenantSlug) docEl.dataset.tenantSlug = cfg.tenantSlug;
if (cfg.tenantName) docEl.dataset.tenantName = cfg.tenantName;
const head = makeEl('head');
const body = makeEl('body');
docEl.appendChild(head);
docEl.appendChild(body);

const header = makeEl('header');
const headerMatter = makeEl('span', 'tma-header-matter');
headerMatter.setAttribute('data-brand-slot', 'topbar-subtitle');
headerMatter.textContent = cfg.initialHeaderMatter || 'MOBILE COMMAND';
header.appendChild(headerMatter);
body.appendChild(header);

const main = makeEl('main');
body.appendChild(main);

const homeView = makeEl('section', 'tma-view-home');
const pipelineView = makeEl('section', 'tma-view-pipeline');
const intakeView = makeEl('section', 'tma-view-intake');
const statusView = makeEl('section', 'tma-view-status');
main.appendChild(homeView);
main.appendChild(pipelineView);
main.appendChild(intakeView);
main.appendChild(statusView);

const newMatterBtn = makeEl('button', 'tma-btn-new-matter');
const fielditWoBtn = makeEl('button', 'tma-btn-fieldit-wo');
const openDesktop = makeEl('a', 'tma-btn-open-desktop');
const openBranding = makeEl('a', 'tma-btn-open-branding');
const openStageWin = makeEl('a', 'tma-btn-open-stage-window');
homeView.appendChild(newMatterBtn);
homeView.appendChild(fielditWoBtn);
homeView.appendChild(openDesktop);
homeView.appendChild(openBranding);
homeView.appendChild(openStageWin);

const intakeForm = makeEl('form', 'tma-intake-form');
const entityGrid = makeEl('div', 'tma-entity-grid');
const isoBadge = makeEl('span', 'tma-intake-iso-badge');
const isoToggle = makeEl('button', 'tma-btn-toggle-isolation');
const titleInput = makeEl('input', 'tma-intake-title');
titleInput.type = 'text';
if (cfg.prefilledLeakedTitle) titleInput.value = cfg.prefilledLeakedTitle;
const leakedInput = makeEl('input', 'tma-leaked-input');
leakedInput.type = 'text';
if (cfg.prefilledLeakedInput) leakedInput.value = cfg.prefilledLeakedInput;
const scopeInput = makeEl('textarea', 'tma-intake-scope');
if (cfg.prefilledLeakedScope) scopeInput.value = cfg.prefilledLeakedScope;
const fileInput = makeEl('input', 'tma-photo-input');
fileInput.type = 'file';
fileInput.value = 'C:\\\\fakepath\\\\FieldIT-photo.jpg';
const submitBtn = makeEl('button', 'tma-btn-submit-intake');
const toast = makeEl('div', 'tma-toast');

intakeForm.appendChild(entityGrid);
intakeForm.appendChild(isoBadge);
intakeForm.appendChild(isoToggle);
intakeForm.appendChild(titleInput);
intakeForm.appendChild(leakedInput);
intakeForm.appendChild(scopeInput);
intakeForm.appendChild(fileInput);
intakeForm.appendChild(submitBtn);
intakeView.appendChild(intakeForm);
main.appendChild(toast);

const headerHistory = [];
let headerText = headerMatter.textContent;
Object.defineProperty(headerMatter, 'textContent', {{
  get() {{ return headerText; }},
  set(v) {{
    headerText = String(v);
    headerHistory.push(headerText);
  }}
}});

const windowListeners = new Map();
const dispatchedEvents = [];
const submittedPayloads = [];

let resolveBrandFetch;
const brandFetchDeferred = new Promise((resolve) => {{
  resolveBrandFetch = resolve;
}});

const fetchImpl = (url, opts) => {{
  if (String(url).includes('/api/tenants/') && String(url).endsWith('/brand')) {{
    if (cfg.deferBrandFetch) {{
      return brandFetchDeferred;
    }}
    if (cfg.brandResponse) {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        json: () => Promise.resolve(cfg.brandResponse)
      }});
    }}
    return Promise.resolve({{ ok: false, status: 404, json: () => Promise.resolve(null) }});
  }}
  if (url === '/brand.json') {{
    return Promise.resolve({{ ok: false, status: 404, json: () => Promise.resolve(null) }});
  }}
  if (url === '/api/matters' && opts && opts.method === 'POST') {{
    const bodyObj = JSON.parse(opts.body);
    submittedPayloads.push(bodyObj);
    return Promise.resolve({{
      ok: true,
      status: 201,
      json: () => Promise.resolve({{ matter_id: 'MAT-20261231-001', matter: bodyObj }})
    }});
  }}
  if (String(url).startsWith('/api/matters')) {{
    return Promise.resolve({{
      ok: true,
      status: 200,
      json: () => Promise.resolve({{ matters: [] }})
    }});
  }}
  return Promise.resolve({{
    ok: true,
    status: 200,
    json: () => Promise.resolve({{ ok: true }})
  }});
}};

const documentObj = {{
  readyState: 'complete',
  documentElement: docEl,
  head,
  body,
  title: 'Initial',
  createElement: (tag) => makeEl(tag),
  getElementById: (id) => byId.get(id) || null,
  querySelector: (sel) => docEl.querySelector(sel),
  querySelectorAll: (sel) => docEl.querySelectorAll(sel),
  addEventListener() {{}},
  createTreeWalker() {{ return {{ nextNode() {{ return null; }} }}; }}
}};

const windowObj = {{
  location: {{
    hostname: cfg.hostname || 'acme.fieldit.app',
    host: cfg.hostname || 'acme.fieldit.app',
    pathname: '/tma.html',
    search: cfg.search || '',
    reload() {{}}
  }},
  history: {{ replaceState() {{}} }},
  document: documentObj,
  addEventListener(type, fn) {{
    if (!windowListeners.has(type)) windowListeners.set(type, []);
    windowListeners.get(type).push(fn);
  }},
  dispatchEvent(evt) {{
    dispatchedEvents.push({{ type: evt.type, detail: evt.detail || null }});
    const list = windowListeners.get(evt.type) || [];
    for (const fn of list) fn(evt);
    return true;
  }}
}};

function CustomEventPolyfill(type, init) {{
  this.type = type;
  this.detail = init && init.detail !== undefined ? init.detail : null;
}}
function EventPolyfill(type) {{
  this.type = type;
}}

const sandbox = {{
  window: windowObj,
  document: documentObj,
  localStorage: {{ getItem() {{ return null; }}, setItem() {{}}, removeItem() {{}} }},
  URLSearchParams,
  NodeFilter: {{ SHOW_TEXT: 4 }},
  CustomEvent: CustomEventPolyfill,
  Event: EventPolyfill,
  fetch: fetchImpl,
  setTimeout,
  clearTimeout,
  console
}};
sandbox.globalThis = sandbox;
sandbox.window.globalThis = sandbox;

vm.createContext(sandbox);
vm.runInContext(brandingCode, sandbox);
vm.runInContext(tmaAppCode, sandbox);

function readEntityButtons() {{
  return entityGrid.children.map((btn) => ({{
    entity: btn.dataset.entity,
    label: btn.children[0] ? btn.children[0].textContent : '',
    sub: btn.children[1] ? btn.children[1].textContent : '',
    active: String(btn.className || '').includes('is-active')
  }}));
}}

function snapshot() {{
  return {{
    headerMatter: headerMatter.textContent,
    headerHistory: headerHistory.slice(),
    intakeEntity: sandbox.window.FlightDeckTmaApp.state.intakeEntity,
    intakeIsolated: sandbox.window.FlightDeckTmaApp.state.intakeIsolated,
    isoToggleText: isoToggle.textContent,
    isoToggleDisabled: isoToggle.disabled,
    entities: readEntityButtons(),
    titleValue: titleInput.value,
    leakedInputValue: leakedInput.value,
    scopeValue: scopeInput.value,
    fileValue: fileInput.value,
    tenantNameDataset: docEl.dataset.tenantName || '',
    whiteLabelTenantDataset: docEl.dataset.whiteLabelTenant || '',
    hydrationState: docEl.dataset.wlHydrationState || ''
  }};
}}

(async () => {{
  const preHydration = snapshot();

  let afterNewMatterPre = null;
  if (cfg.clickNewMatterPreHydration) {{
    newMatterBtn.click();
    afterNewMatterPre = snapshot();
  }}

  let afterWoClickPre = null;
  if (cfg.clickWoPreHydration) {{
    titleInput.value = '';
    fielditWoBtn.click();
    afterWoClickPre = snapshot();
  }}

  if (cfg.deferBrandFetch) {{
    if (cfg.brandResponse) {{
      resolveBrandFetch({{
        ok: true,
        status: 200,
        json: () => Promise.resolve(cfg.brandResponse)
      }});
    }} else {{
      resolveBrandFetch({{ ok: false, status: 503, json: () => Promise.resolve(null) }});
    }}
  }}
  await new Promise((r) => setTimeout(r, 30));

  const postHydration = snapshot();

  let afterWoClickPost = null;
  if (cfg.clickWoAndSubmit) {{
    titleInput.value = '';
    scopeInput.value = '';
    fielditWoBtn.click();
    afterWoClickPost = snapshot();

    // Submit 1: with prefilled title
    intakeForm.dispatchEvent({{ type: 'submit', preventDefault() {{}} }});
    await new Promise((r) => setTimeout(r, 20));

    // Submit 2: click WO again, clear title, provide scope brief
    fielditWoBtn.click();
    titleInput.value = '';
    scopeInput.value = 'Replace rack PDU and verify fiber patch';
    intakeForm.dispatchEvent({{ type: 'submit', preventDefault() {{}} }});
    await new Promise((r) => setTimeout(r, 20));
  }}

  process.stdout.write(JSON.stringify({{
    preHydration,
    afterNewMatterPre,
    afterWoClickPre,
    postHydration,
    afterWoClickPost,
    dispatchedEvents,
    submittedPayloads
  }}) + '\\n');
}})();
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def test_tma_whitelabel_pre_and_post_hydration_work_order_flow() -> None:
    out = _run_tma_vm_scenario(
        {
            "hostname": "acme.fieldit.app",
            "tenantSlug": "acme",
            "tenantName": "Acme Field Services",
            "initialHeaderMatter": "MOBILE COMMAND",
            "deferBrandFetch": True,
            "clickNewMatterPreHydration": True,
            "clickWoAndSubmit": True,
            "brandResponse": {
                "slug": "acme",
                "white_label": True,
                "identity": {
                    "brand_name": "Acme Field Services",
                    "workspace_title": "FIELD OPERATIONS",
                    "tagline": "Managed Fiber Operations",
                },
                "tokens": {
                    "bg_canvas": "#0B132B",
                    "accent_primary": "#10B981",
                },
            },
        }
    )

    pre = out["preHydration"]
    assert "FlightDeck Mobile Command" not in pre["headerHistory"]
    assert not branding.contains_parent_brand(pre["headerMatter"])
    assert pre["intakeEntity"] == "FieldIT-WhiteLabel"
    assert pre["isoToggleText"] == "Isolation Locked (White-Label)"
    assert pre["isoToggleDisabled"] is True

    entity_values = [e["entity"] for e in pre["entities"]]
    assert "FieldIT-WhiteLabel" in entity_values
    assert "Client" in entity_values
    for forbidden in ("SpatialOps", "SLCreations", "Defiant Fungi"):
        assert forbidden not in entity_values

    wl_btn_pre = next(e for e in pre["entities"] if e["entity"] == "FieldIT-WhiteLabel")
    assert wl_btn_pre["label"] == "Acme Field Services (White-Label)"
    assert wl_btn_pre["active"] is True
    assert not branding.contains_parent_brand(wl_btn_pre["label"])

    # Clicking #tma-btn-new-matter on white-label keeps FieldIT-WhiteLabel
    after_new = out["afterNewMatterPre"]
    assert after_new["intakeEntity"] == "FieldIT-WhiteLabel"
    assert "FlightDeck Mobile Command" not in after_new["headerHistory"]

    # Brand hydration dispatches flightdeck:brand-hydrated and removes fail-closed curtain
    assert any(ev["type"] == "flightdeck:brand-hydrated" for ev in out["dispatchedEvents"])
    post = out["postHydration"]
    assert post["hydrationState"] == "ready"
    assert "FlightDeck Mobile Command" not in post["headerHistory"]
    assert not branding.contains_parent_brand(post["headerMatter"])

    # Clicking #tma-btn-fieldit-wo prefills tenant-branded title and preserves FieldIT-WhiteLabel
    after_wo = out["afterWoClickPost"]
    assert after_wo["intakeEntity"] == "FieldIT-WhiteLabel"
    assert after_wo["intakeIsolated"] is True
    assert after_wo["titleValue"] == "Acme Field Services Work Order (00b)"
    assert not branding.contains_parent_brand(after_wo["titleValue"])

    # Both prefilled-title and cleared-title+scope submissions send clean FieldIT-WhiteLabel payloads
    payloads = out["submittedPayloads"]
    assert len(payloads) == 2
    for payload in payloads:
        assert payload["entity"] == "FieldIT-WhiteLabel"
        assert payload["isolated"] is True
        assert payload["nickname"] == "Acme Field Services Work Order (00b)"
        assert not branding.contains_parent_brand(payload["nickname"])


def test_tma_whitelabel_neutral_fallback_before_hydration_and_input_scrubbing() -> None:
    out = _run_tma_vm_scenario(
        {
            "hostname": "acme.fieldit.app",
            "tenantSlug": "acme",
            "tenantName": "",
            "initialHeaderMatter": "MOBILE COMMAND",
            "prefilledLeakedInput": "FieldIT Work Order (00b)",
            "prefilledLeakedScope": "SpatialOps FlightDeck site survey",
            "deferBrandFetch": True,
            "clickWoPreHydration": True,
            "brandResponse": {
                "slug": "acme",
                "white_label": True,
                "identity": {
                    "brand_name": "Acme Field Services",
                    "workspace_title": "FIELD OPERATIONS",
                    "tagline": "Managed Fiber Operations",
                },
                "tokens": {
                    "bg_canvas": "#0B132B",
                    "accent_primary": "#10B981",
                },
            },
        }
    )

    # Pre-hydration without data-tenant-name uses neutral labels (zero parent brand)
    pre_wo = out["afterWoClickPre"]
    assert pre_wo["intakeEntity"] == "FieldIT-WhiteLabel"
    assert pre_wo["titleValue"] == "Work Order (00b)"
    wl_btn_pre = next(e for e in pre_wo["entities"] if e["entity"] == "FieldIT-WhiteLabel")
    assert wl_btn_pre["label"] == "White-Label"

    # Post-hydration updates entity label via flightdeck:brand-hydrated and scrubs input/textarea values
    post = out["postHydration"]
    assert post["tenantNameDataset"] == "Acme Field Services"
    wl_btn_post = next(e for e in post["entities"] if e["entity"] == "FieldIT-WhiteLabel")
    assert wl_btn_post["label"] == "Acme Field Services (White-Label)"
    assert post["leakedInputValue"] == "Acme Field Services Work Order (00b)"
    assert not branding.contains_parent_brand(post["leakedInputValue"])
    assert not branding.contains_parent_brand(post["scopeValue"])
    assert "Acme Field Services" in post["scopeValue"]
    # File input value must never be mutated by scrubContainerForBrand
    assert post["fileValue"] == "C:\\fakepath\\FieldIT-photo.jpg"


def test_tma_parent_host_preserves_all_entities_and_default_labels() -> None:
    out = _run_tma_vm_scenario(
        {
            "hostname": "localhost",
            "tenantSlug": "",
            "tenantName": "",
            "initialHeaderMatter": "MOBILE COMMAND",
            "deferBrandFetch": False,
            "clickNewMatterPreHydration": True,
            "clickWoAndSubmit": True,
            "brandResponse": None,
        }
    )

    pre = out["preHydration"]
    assert pre["headerMatter"] == "FlightDeck Mobile Command"
    entity_values = [e["entity"] for e in pre["entities"]]
    assert entity_values == [
        "SpatialOps",
        "SLCreations",
        "Defiant Fungi",
        "Client",
        "FieldIT-WhiteLabel",
    ]

    after_new = out["afterNewMatterPre"]
    assert after_new["intakeEntity"] == "SpatialOps"

    after_wo = out["afterWoClickPost"]
    assert after_wo["intakeEntity"] == "FieldIT-WhiteLabel"
    assert after_wo["titleValue"] == "FieldIT Work Order (00b)"
    assert after_wo["isoToggleText"] == "Isolation Locked (Client / FieldIT)"

    payloads = out["submittedPayloads"]
    assert len(payloads) == 2
    assert payloads[0]["nickname"] == "FieldIT Work Order (00b)"
    assert payloads[1]["nickname"] == "FieldIT Work Order (00b)"
