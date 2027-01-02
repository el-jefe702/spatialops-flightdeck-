"""Regression tests for the shared slide-over Deliverable Lightbox and Print Pack Gallery."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
LIGHTBOX_JS = ASSETS_DIR / "flightdeck-lightbox.js"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
STAGE02_JS = ASSETS_DIR / "flightdeck-stage02.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"
POLISH_CSS = ASSETS_DIR / "flightdeck-polish.css"
SW_JS = DASHBOARD_DIR / "sw.js"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for frontend JS tests"
    res = subprocess.run(
        [NODE_BIN],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_lightbox_script_included_on_all_flightdeck_pages_and_sw() -> None:
    assert LIGHTBOX_JS.is_file(), "flightdeck-lightbox.js must exist"
    html_pages = [DASHBOARD_DIR / "pipeline.html", *sorted(DASHBOARD_DIR.glob("stage_*/code.html"))]
    assert len(html_pages) == 8
    for page in html_pages:
        html = page.read_text(encoding="utf-8")
        lb_pos = html.find("/assets/flightdeck-lightbox.js")
        shell_pos = html.find("/assets/flightdeck-shell.js")
        assert lb_pos != -1, f"{page.name} must include /assets/flightdeck-lightbox.js"
        assert shell_pos != -1 and lb_pos < shell_pos, (
            f"{page.name} must load flightdeck-lightbox.js before flightdeck-shell.js"
        )

    sw_src = SW_JS.read_text(encoding="utf-8")
    assert "'/assets/flightdeck-lightbox.js'" not in sw_src
    assert "pathname.startsWith('/assets/')" in sw_src


def test_shell_stage02_stage04_stage05_wiring_and_css_contracts() -> None:
    shell_src = SHELL_JS.read_text(encoding="utf-8")
    stage02_src = STAGE02_JS.read_text(encoding="utf-8")
    actions_src = ACTIONS_JS.read_text(encoding="utf-8")
    css = POLISH_CSS.read_text(encoding="utf-8")

    # Mounted once by shell and cache cleared on matter switch
    assert "window.mountDeliverableLightbox()" in shell_src
    assert "window.clearDeliverableLightboxCache(" in shell_src
    assert "openDeliverableLightbox(" in shell_src

    # Stage 02 Preview button & binary openFile trigger
    assert "fd-preview-file" in stage02_src
    assert "openDeliverableLightbox(" in stage02_src

    # Stage 04 Preview button & Stage 05 Preview Bundle button
    assert "fd-preview-trigger-btn" in actions_src
    assert "fd-preview-bundle-btn" in actions_src
    assert "Preview Bundle" in actions_src
    assert "bundleMode: true" in actions_src

    # Responsive mobile rule and reduced motion coverage in polish CSS
    assert ".fd-lightbox-drawer" in css
    assert ".fd-lightbox-backdrop" in css
    assert "@media (max-width: 767px)" in css


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_lightbox_rendering_keyboard_navigation_and_print_pack_compile_in_vm() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{
    const set = new Set(this._parts());
    names.forEach((n) => set.add(n));
    this.el.className = Array.from(set).join(' ');
  }}
  remove(...names) {{
    const drop = new Set(names);
    this.el.className = this._parts().filter((n) => !drop.has(n)).join(' ');
  }}
  toggle(name, force) {{
    const has = this._parts().includes(name);
    const next = force !== undefined ? Boolean(force) : !has;
    if (next) this.add(name); else this.remove(name);
    return next;
  }}
  contains(name) {{ return this._parts().includes(name); }}
}}

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = '';
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.href = '';
    this.src = '';
    this.title = '';
    this.alt = '';
    this.type = '';
    this.dataset = {{}};
    this.attributes = {{}};
    this.children = [];
    this.parentElement = null;
    this.listeners = {{}};
    this._textContent = '';
    this._innerHTML = '';
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{
    this._textContent = String(v == null ? '' : v);
    this.children = [];
  }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    const idMatches = this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi);
    for (const m of idMatches) {{
      const tag = m[1];
      const attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        const clsMatch = attrs.match(/\\bclass="([^"]+)"/);
        if (clsMatch) child.className = clsMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
        if (tag.toLowerCase() === 'select') {{
          const optMatches = this._innerHTML.matchAll(/<option value="([^"]+)">/gi);
          for (const om of optMatches) {{
            if (!child.value) child.value = om[1];
          }}
        }}
      }}
    }}
  }}
  appendChild(child) {{
    child.parentElement = this;
    this.children.push(child);
    return child;
  }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return this.attributes[k] || null; }}
  addEventListener(type, fn) {{
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }}
  dispatchEvent(evt) {{
    const fns = this.listeners[evt.type] || [];
    fns.forEach((fn) => fn(evt));
  }}
  click() {{ this.dispatchEvent({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }}); }}
  focus() {{ doc.activeElement = this; this._focused = true; }}
  contains(target) {{
    if (target === this) return true;
    for (const ch of this.children) {{
      if (ch === target || (ch.contains && ch.contains(target))) return true;
    }}
    return false;
  }}
  closest(sel) {{
    let cur = this;
    while (cur) {{
      if (sel === '[hidden]' && cur.hidden) return cur;
      cur = cur.parentElement;
    }}
    return null;
  }}
  querySelectorAll(sel) {{
    const out = [];
    const walk = (node) => {{
      for (const ch of node.children) {{
        if (sel === '.fd-lightbox-tpl-card' && ch.classList.contains('fd-lightbox-tpl-card')) out.push(ch);
        else if (sel.includes('button') && ['BUTTON', 'A', 'INPUT', 'SELECT', 'TEXTAREA'].includes(ch.tagName) && !ch.disabled) out.push(ch);
        walk(ch);
      }}
    }};
    walk(this);
    return out;
  }}
}}

const docListeners = {{}};
const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {{}} }},
  activeElement: null,
  createElement: (tag) => new FakeEl(tag),
  getElementById(id) {{
    let found = null;
    const walk = (node) => {{
      if (found) return;
      if (node.id === id) {{ found = node; return; }}
      for (const ch of node.children) walk(ch);
    }};
    walk(this.body);
    return found;
  }},
  addEventListener(type, fn) {{
    if (!docListeners[type]) docListeners[type] = [];
    docListeners[type].push(fn);
  }},
  dispatchKey(key, extra) {{
    const evt = Object.assign({{ type: 'keydown', key, shiftKey: false, target: doc.activeElement, preventDefault() {{ this.defaultPrevented = true; }} }}, extra || {{}});
    (docListeners.keydown || []).forEach((fn) => fn(evt));
    return evt;
  }}
}};

const apiCalls = [];
const authCalls = [];
let currentState = {{ matter_id: 'MAT-20261216-001', entity: 'SpatialOps', isolated: true, revision: 'v1.1', nickname: 'Test Rig' }};

const storageData = {{}};
const sandbox = {{
  console,
  document: doc,
  window: {{}},
  Date,
  URL,
  URLSearchParams,
  setTimeout,
  clearTimeout,
  encodeURIComponent,
  Blob: typeof Blob === 'function' ? Blob : function FakeBlob(parts, opts) {{ this.parts = parts; this.type = (opts && opts.type) || ''; }},
  URL: {{
    _seq: 0,
    created: [],
    revoked: [],
    createObjectURL(b) {{ const u = 'blob:http://localhost/lb-' + (++this._seq); this.created.push(u); return u; }},
    revokeObjectURL(u) {{ this.revoked.push(u); }}
  }},
  fetch: (url) => Promise.resolve({{
    ok: true,
    status: 200,
    headers: {{ get: (k) => (String(k).toLowerCase() === 'content-type' ? 'application/pdf' : '') }},
    blob: () => Promise.resolve({{ size: 64, type: 'application/pdf', _url: url }})
  }}),
  location: {{ origin: 'http://localhost', pathname: '/pipeline.html', search: '', hash: '', href: 'http://localhost/pipeline.html' }},
  navigator: {{}},
  localStorage: {{
    getItem: (k) => (Object.prototype.hasOwnProperty.call(storageData, k) ? storageData[k] : null),
    setItem: (k, v) => {{ storageData[k] = String(v); }},
    removeItem: (k) => {{ delete storageData[k]; }},
    key: (i) => Object.keys(storageData)[i] || null,
    get length() {{ return Object.keys(storageData).length; }}
  }},
  addEventListener: () => {{}}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(core_src)}, sandbox);
sandbox.loadState = () => currentState;
sandbox.activeMatterId = () => currentState.matter_id;
sandbox.withTenantUrl = (u) => u;
sandbox.fmtBytes = (b) => b + ' B';
sandbox.escapeHtml = (s) => String(s);
sandbox.showToast = () => {{}};
sandbox.authFetch = (url) => {{
  return Promise.resolve({{
    ok: true,
    status: 200,
    headers: {{ get: (k) => (String(k).toLowerCase() === 'content-type' ? 'application/pdf' : '') }},
    blob: () => Promise.resolve({{ size: 64, type: 'application/pdf', _url: url }}),
    json: () => Promise.resolve({{ name: '00_Intake.json', content: '{{"matter":"MAT-20261216-001"}}' }})
  }});
}};
sandbox.apiFetch = (url, opts) => {{
  apiCalls.push({{
    url,
    method: (opts && opts.method) || 'GET',
    body: opts && opts.body ? JSON.parse(opts.body) : null,
    skipOfflineQueue: Boolean(opts && opts.skipOfflineQueue)
  }});
  if (url.includes('/api/stage02/file?') && url.includes('&raw=1')) {{
    authCalls.push(url);
    return Promise.resolve({{
      ok: true,
      status: 200,
      data: {{ name: '00_Intake.json', content: '{{"matter":"MAT-20261216-001"}}' }}
    }});
  }}
  if (url === '/api/print-pack/templates') {{
    return Promise.resolve({{
      ok: true,
      status: 200,
      data: {{
        templates: [
          {{ key: 'datasheet', title: '2-Page Datasheet', description: 'Spec sheet' }},
          {{ key: 'cards', title: 'Business Cards', description: '10-up cards', supported_card_modes: ['business_card'] }}
        ]
      }}
    }});
  }}
  return Promise.resolve({{
    ok: true,
    status: 200,
    data: {{
      status: 'PASS',
      pdf_file: 'compiled_test.pdf',
      pdf_url: '/api/stage02/file?matter_id=MAT-20261216-001&name=compiled_test.pdf',
      pdf_bytes: 4096,
      pdf_sha256: 'abcdef1234567890',
      brand: (opts && opts.body && JSON.parse(opts.body).white_label) ? 'it_whitelabel' : 'SpatialOps',
      white_label: Boolean(opts && opts.body && JSON.parse(opts.body).white_label)
    }}
  }});
}};
vm.runInContext({json.dumps(lb_src)}, sandbox);

(async () => {{
  // 1. Idempotent mounting
  const d1 = sandbox.mountDeliverableLightbox();
  const d2 = sandbox.mountDeliverableLightbox();
  const singleMount = (d1 === d2) && doc.body.children.filter((c) => c.id === 'fd-lightbox-drawer').length === 1;

  // 2. Open with PDF, PNG, JSON, and blocked DB file in bundleMode
  const triggerBtn = new FakeEl('BUTTON');
  sandbox.openDeliverableLightbox({{
    matterId: 'MAT-20261216-001',
    bundleMode: true,
    triggerEl: triggerBtn,
    activeFileName: '02_Deliverable_Bundle_v1.1.pdf',
    files: [
      {{ name: 'flightdeck.db', bytes: 999, scope: 'root' }},
      {{ name: '02_Deliverable_Bundle_v1.1.pdf', bytes: 2048, scope: 'deliverable' }},
      {{ name: 'diagram.png', bytes: 1024, scope: 'deliverable' }},
      {{ name: '00_Intake.json', bytes: 512, scope: 'workspace' }}
    ]
  }});
  await new Promise((r) => setTimeout(r, 15));

  const stage = doc.getElementById('fd-lightbox-viewer-stage');
  const pdfTag = stage.children[0] ? stage.children[0].tagName : '';
  const pdfSrc = stage.children[0] ? stage.children[0].src : '';
  const matterBadge = doc.getElementById('fd-lightbox-matter-badge').textContent;
  const classBadge = doc.getElementById('fd-lightbox-class-badge').textContent;
  const entityBadge = doc.getElementById('fd-lightbox-entity-badge').textContent;
  const counter1 = doc.getElementById('fd-lightbox-counter').textContent;

  // 3. Step right via ArrowRight -> PNG img
  doc.dispatchKey('ArrowRight');
  const imgWrap = stage.children[0];
  const imgTag = imgWrap && imgWrap.children[0] ? imgWrap.children[0].tagName : '';

  // 4. Step right via ArrowRight -> JSON pre fetched via authFetch
  doc.dispatchKey('ArrowRight');
  await new Promise((r) => setTimeout(r, 15));
  const jsonTag = stage.children[0] ? stage.children[0].tagName : '';
  const jsonText = stage.children[0] ? stage.children[0].textContent : '';

  // 5. Switch to Print Pack Gallery tab & compile all 5 route categories
  doc.getElementById('fd-lightbox-tab-printpack').click();
  await new Promise((r) => setTimeout(r, 15));
  const tplCards = doc.getElementById('fd-lb-pp-templates').children;
  const compileBtn = doc.getElementById('fd-lb-pp-compile-btn');
  const ppEndpointsHit = [];

  for (const card of tplCards) {{
    if (['datasheet', 'whitelabel_brand_kit', 'letterhead', 'discovery_brief', 'quote_sow', 'handoff_signoff'].includes(card.dataset.tplKey)) {{
      card.click();
      if (card.dataset.tplKey === 'whitelabel_brand_kit') {{
        doc.getElementById('fd-lb-pp-brand').value = 'FieldIT-WhiteLabel';
        doc.getElementById('fd-lb-pp-whitelabel').checked = true;
      }}
      compileBtn.click();
      await new Promise((r) => setTimeout(r, 15));
      ppEndpointsHit.push(apiCalls[apiCalls.length - 1].url);
    }}
  }}
  const compileCalls = apiCalls.filter((c) => c.method === 'POST');
  const allCompileSkipOfflineQueue = compileCalls.length === 6 && compileCalls.every((c) => c.skipOfflineQueue === true);
  const ppStatusAfterLoad = doc.getElementById('fd-lb-pp-status').textContent;
  const compiledIframeCount = doc.getElementById('fd-lb-pp-preview-wrap').children.filter((c) => c.tagName === 'IFRAME').length;

  // 6. Cache clear on matter switch
  sandbox.clearDeliverableLightboxCache('MAT-20261217-002');
  const switchedBadge = doc.getElementById('fd-lightbox-matter-badge').textContent;

  // 6b. Shared Tab / Shift+Tab focus trap skips hidden panels and wraps cleanly
  const drawerEl = doc.getElementById('fd-lightbox-drawer');
  const visibleFocusables = sandbox.window.getFocusableElements(drawerEl);
  const firstFocusable = visibleFocusables[0];
  const lastFocusable = visibleFocusables[visibleFocusables.length - 1];
  lastFocusable.focus();
  const tabWrapEvt = doc.dispatchKey('Tab', {{ shiftKey: false }});
  const tabWrappedToFirst = Boolean(tabWrapEvt.defaultPrevented && doc.activeElement === firstFocusable);
  const shiftTabWrapEvt = doc.dispatchKey('Tab', {{ shiftKey: true }});
  const shiftTabWrappedToLast = Boolean(shiftTabWrapEvt.defaultPrevented && doc.activeElement === lastFocusable);
  triggerBtn.focus();
  const outsideTabEvt = doc.dispatchKey('Tab', {{ shiftKey: false }});
  const outsideTabPulledInside = Boolean(outsideTabEvt.defaultPrevented && doc.activeElement === firstFocusable);

  // 7. Escape closes and restores focus to triggerBtn
  doc.dispatchKey('Escape');
  const closedHidden = doc.getElementById('fd-lightbox-drawer').hidden;
  const focusRestored = doc.activeElement === triggerBtn;

  console.log(JSON.stringify({{
    singleMount,
    coreFocusHelpersExported: typeof sandbox.window.getFocusableElements === 'function' && typeof sandbox.window.trapTabFocus === 'function',
    tabWrappedToFirst,
    shiftTabWrappedToLast,
    outsideTabPulledInside,
    pdfTag,
    pdfSrc,
    matterBadge,
    classBadge,
    entityBadge,
    counter1,
    imgTag,
    jsonTag,
    jsonPretty: jsonText.includes('\\n  "matter": "MAT-20261216-001"'),
    authCallsCount: authCalls.length,
    tplCardCount: tplCards.length,
    ppEndpointsHit,
    allCompileSkipOfflineQueue,
    ppStatusAfterLoad,
    compiledIframeCount,
    switchedBadge,
    closedHidden,
    focusRestored
  }}));
}})();
"""
    res = _run_node(script)
    assert res["singleMount"] is True
    assert res["coreFocusHelpersExported"] is True
    assert res["tabWrappedToFirst"] is True
    assert res["shiftTabWrappedToLast"] is True
    assert res["outsideTabPulledInside"] is True
    assert res["pdfTag"] == "IFRAME"
    assert res["pdfSrc"].startswith("blob:http://localhost/lb-")
    assert res["matterBadge"] == "MAT-20261216-001"
    assert res["classBadge"] == "[CLIENT-ISOLATED]"
    assert res["entityBadge"] == "SpatialOps, LLC"
    assert res["counter1"] == "File 1 of 3"  # flightdeck.db filtered out in bundleMode
    assert res["imgTag"] == "IMG"
    assert res["jsonTag"] == "PRE"
    assert res["jsonPretty"] is True
    assert res["authCallsCount"] == 1
    assert res["tplCardCount"] == 9  # 2 print-pack + 3 lifecycle + 4 dynamic
    assert res["ppEndpointsHit"] == [
        "/api/print-pack/compile",
        "/api/stage01/discovery_brief",
        "/api/stage03m1/quote_sow",
        "/api/stage04/handoff_signoff",
        "/api/templates/compile",
        "/api/templates/letterhead/compile",
    ]
    assert res["allCompileSkipOfflineQueue"] is True
    assert res["compiledIframeCount"] == 1
    assert res["switchedBadge"] == "MAT-20261217-002"
    assert res["closedHidden"] is True
    assert res["focusRestored"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
@pytest.mark.parametrize(
    "case_name,doc_dataset,hostname",
    [
        ("tenant_slug", {"tenantSlug": "acme-ops"}, "localhost"),
        ("fieldit_subdomain", {}, "acme-ops.fieldit.app"),
    ],
)
def test_lightbox_white_label_pre_hydration_guards_in_vm(
    case_name: str,
    doc_dataset: dict[str, str],
    hostname: str,
) -> None:
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');
class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{ const s = new Set(this._parts()); names.forEach((n) => s.add(n)); this.el.className = Array.from(s).join(' '); }}
  remove(...names) {{ const d = new Set(names); this.el.className = this._parts().filter((n) => !d.has(n)).join(' '); }}
  toggle(name, force) {{ const next = force !== undefined ? Boolean(force) : !this._parts().includes(name); if (next) this.add(name); else this.remove(name); return next; }}
  contains(name) {{ return this._parts().includes(name); }}
}}
class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = ''; this.className = ''; this.hidden = false; this.disabled = false;
    this.checked = false; this.value = ''; this.href = ''; this.src = ''; this.title = '';
    this.dataset = {{}}; this.attributes = {{}}; this.children = []; this.parentElement = null;
    this.listeners = {{}}; this._textContent = ''; this._innerHTML = '';
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v == null ? '' : v); this.children = []; }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    for (const m of this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi)) {{
      const tag = m[1], attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
      }}
    }}
  }}
  appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  click() {{ (this.listeners.click || []).forEach((fn) => fn({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }})); }}
  focus() {{}}
  querySelectorAll() {{ return []; }}
}}
const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {json.dumps(doc_dataset)} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{
    let found = null;
    const walk = (n) => {{ if (found) return; if (n.id === id) {{ found = n; return; }} for (const c of n.children) walk(c); }};
    walk(this.body);
    return found;
  }},
  addEventListener() {{}}
}};
const sandbox = {{
  console,
  document: doc,
  window: {{}},
  location: {{ hostname: {json.dumps(hostname)} }},
  Date,
  encodeURIComponent,
  loadState: () => ({{ matter_id: 'MAT-20261226-001', entity: 'SpatialOps', isolated: true }}),
  activeMatterId: () => 'MAT-20261226-001',
  withTenantUrl: (u) => u,
  apiFetch: () => Promise.resolve({{ ok: true, status: 200, data: {{ templates: [] }} }})
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(lb_src)}, sandbox);

(async () => {{
  sandbox.openDeliverableLightbox({{ matterId: 'MAT-20261226-001', files: [] }});
  doc.getElementById('fd-lightbox-tab-printpack').click();
  await new Promise((r) => setTimeout(r, 15));
  const sel = doc.getElementById('fd-lb-pp-brand');
  const wl = doc.getElementById('fd-lb-pp-whitelabel');
  const optValues = sel.children.map((o) => o.value);
  const optLabels = sel.children.map((o) => o.textContent);
  console.log(JSON.stringify({{
    case_name: {json.dumps(case_name)},
    optValues,
    optLabels,
    selectedValue: sel.value,
    wlChecked: wl.checked,
    wlDisabled: wl.disabled
  }}));
}})();
"""
    res = _run_node(script)
    assert res["optValues"] == ["FieldIT-WhiteLabel"]
    assert res["selectedValue"] == "FieldIT-WhiteLabel"
    assert res["wlChecked"] is True
    assert res["wlDisabled"] is True
    for label in res["optLabels"]:
        low = label.lower()
        assert "spatialops" not in low
        assert "slcreations" not in low
        assert "defiant fungi" not in low


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_branding_studio_brand_kit_pdf_button_and_compile_in_vm() -> None:
    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    branding_ui_src = (ASSETS_DIR / "flightdeck-branding-ui.js").read_text(encoding="utf-8")

    assert 'id="btn-export-brand-kit-pdf"' in branding_html
    assert "Preview / Download Brand Kit PDF" in branding_html

    script = f"""
const vm = require('vm');

class FakeEl {{
  constructor(id, value) {{
    this.id = id || '';
    this.value = value || '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.textContent = '';
    this.style = {{ setProperty() {{}} }};
    this.dataset = {{}};
    this.listeners = {{}};
    this.children = [];
  }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  click() {{ (this.listeners.click || []).forEach((fn) => fn({{ type: 'click', target: this }})); }}
  appendChild(c) {{ this.children.push(c); return c; }}
  remove() {{}}
  setAttribute() {{}}
}}

const elements = {{
  'input-brand-name': new FakeEl('input-brand-name', 'Apex Field Systems'),
  'input-slug': new FakeEl('input-slug', 'apex-field'),
  'input-workspace-title': new FakeEl('input-workspace-title', 'OPERATIONS COMMAND'),
  'input-domain': new FakeEl('input-domain', 'ops.apexfield.example'),
  'input-tagline': new FakeEl('input-tagline', 'Deterministic Field Engineering'),
  'input-footer-label': new FakeEl('input-footer-label', 'Apex Field Systems'),
  'input-support-label': new FakeEl('input-support-label', 'noc@apexfield.example'),
  'hex-primary': new FakeEl('hex-primary', '#38BDF8'),
  'hex-secondary': new FakeEl('hex-secondary', '#818CF8'),
  'hex-canvas': new FakeEl('hex-canvas', '#0B0D14'),
  'hex-surface': new FakeEl('hex-surface', '#111827'),
  'select-font-display': new FakeEl('select-font-display', 'Space Grotesk'),
  'select-font-body': new FakeEl('select-font-body', 'Inter'),
  'btn-save-draft': new FakeEl('btn-save-draft'),
  'btn-save-kit': new FakeEl('btn-save-kit'),
  'btn-export-kit': new FakeEl('btn-export-kit'),
  'btn-export-brand-kit-pdf': new FakeEl('btn-export-brand-kit-pdf'),
  'btn-apply-launchpad': new FakeEl('btn-apply-launchpad'),
  'saved-tenants-select': new FakeEl('saved-tenants-select'),
  'brand-status-banner': new FakeEl('brand-status-banner'),
  'preview-slug-badge': new FakeEl('preview-slug-badge'),
  'pv-header-workspace': new FakeEl('pv-header-workspace'),
  'pv-header-brand': new FakeEl('pv-header-brand'),
  'pv-hero-title': new FakeEl('pv-hero-title'),
  'pv-hero-workspace': new FakeEl('pv-hero-workspace'),
  'pv-hero-tagline': new FakeEl('pv-hero-tagline'),
  'pv-footer-label': new FakeEl('pv-footer-label'),
  'pv-support-label': new FakeEl('pv-support-label'),
}};
elements['btn-export-brand-kit-pdf'].textContent = 'Preview / Download Brand Kit PDF';
elements['brand-status-banner'].hidden = true;

const apiCalls = [];
const openedUrls = [];
const doc = {{
  readyState: 'complete',
  body: new FakeEl('body'),
  getElementById: (id) => elements[id] || null,
  querySelectorAll: () => [],
  createElement: (tag) => new FakeEl(tag),
  addEventListener() {{}}
}};

const sandbox = {{
  console,
  document: doc,
  window: {{}},
  location: {{ search: '?matter_id=MAT-20261226-001', href: '' }},
  URLSearchParams,
  setTimeout,
  clearTimeout,
  encodeURIComponent,
  FlightDeckBranding: {{
    containsParentBrand: (s) => /spatialops|slcreations|defiant fungi/i.test(String(s || '')),
    mixHex: (hexA) => String(hexA || '#1E293B'),
    bestAccessibleFg: () => '#0B0A10',
    contrastRatio: () => 7.0,
    svgToDataUri: (svg) => (svg ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(String(svg)) : ''),
    getActiveTenantSlug: () => '',
    loadLocalDraft: () => null,
    saveLocalDraft: () => {{}},
    setActiveTenantSlug: () => {{}}
  }},
  withTenantUrl: (u) => u,
  open: (url, target, features) => {{
    openedUrls.push({{ url, target, features }});
    return {{ closed: false, location: {{ href: url }}, close() {{ this.closed = true; }} }};
  }},
  openAuthenticatedFileInTab: (url, opts) => {{
    openedUrls.push({{ authHandoffUrl: url, filename: opts && opts.filename, hasPopup: Boolean(opts && opts.popupWindow) }});
    return Promise.resolve({{ ok: true, status: 200, openedInTab: true }});
  }},
  apiFetch: (url, opts) => {{
    apiCalls.push({{
      url,
      method: (opts && opts.method) || 'GET',
      body: opts && opts.body ? JSON.parse(opts.body) : null,
      skipOfflineQueue: Boolean(opts && opts.skipOfflineQueue)
    }});
    if (url === '/api/templates/compile') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        data: {{
          status: 'PASS',
          matter_id: 'MAT-20261226-001',
          pdf_file: 'MAT-20261226-001_WhiteLabel_Brand_Kit_v1.1.pdf',
          pdf_url: '/api/stage02/file?tenant_id=internal&matter_id=MAT-20261226-001&name=MAT-20261226-001_WhiteLabel_Brand_Kit_v1.1.pdf',
          pdf_bytes: 12345,
          pdf_sha256: 'deadbeef0123456789abcdef'
        }}
      }});
    }}
    return Promise.resolve({{ ok: true, status: 200, data: {{ presets: [], tenants: [] }} }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(branding_ui_src)}, sandbox);

(async () => {{
  await new Promise((r) => setTimeout(r, 20));
  elements['btn-export-brand-kit-pdf'].click();
  await new Promise((r) => setTimeout(r, 20));
  const compileCall = apiCalls.find((c) => c.url === '/api/templates/compile');
  console.log(JSON.stringify({{
    compileCall,
    openedUrls,
    bannerHidden: elements['brand-status-banner'].hidden,
    bannerText: elements['brand-status-banner'].textContent,
    btnDisabledAfter: elements['btn-export-brand-kit-pdf'].disabled
  }}));
}})();
"""
    res = _run_node(script)
    assert res["compileCall"] is not None
    assert res["compileCall"]["method"] == "POST"
    assert res["compileCall"]["skipOfflineQueue"] is True
    assert res["compileCall"]["body"]["template"] == "whitelabel_brand_kit"
    assert res["compileCall"]["body"]["white_label"] is True
    assert len(res["openedUrls"]) == 2
    assert res["openedUrls"][0]["url"] == "about:blank"
    assert "MAT-20261226-001_WhiteLabel_Brand_Kit_v1.1.pdf" in res["openedUrls"][1]["authHandoffUrl"]
    assert res["openedUrls"][1]["hasPopup"] is True
    assert res["bannerHidden"] is False
    assert "MAT-20261226-001_WhiteLabel_Brand_Kit_v1.1.pdf" in res["bannerText"]
    assert res["btnDisabledAfter"] is False


def test_typst_parent_mark_and_masthead_wrap_guards() -> None:
    pp_helpers = (REPO_ROOT / "templates" / "print_pack_helpers.typ").read_text(encoding="utf-8")
    fn_start = pp_helpers.index("#let _contains_parent_mark(s)")
    fn_block = pp_helpers[fn_start : fn_start + 350]
    for token in ("spatialops", "slcreations", "defiant fungi", "flightdeck", "flight deck", "fieldit"):
        assert f'"{token}"' in fn_block, f"_contains_parent_mark must match {token!r}"

    brand_theme = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    mh_start = brand_theme.index("#let doc_masthead(")
    mh_end = brand_theme.index("#let doc_header(")
    masthead_block = brand_theme[mh_start:mh_end]
    assert "stack(" not in masthead_block, "doc_masthead must not use non-wrapping stack(dir: ltr)"
    assert "meta_pill(" in masthead_block
    assert "box(" in masthead_block


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_lightbox_content_inputs_json_validation_and_matter_reset_in_vm() -> None:
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{
    const set = new Set(this._parts());
    names.forEach((n) => set.add(n));
    this.el.className = Array.from(set).join(' ');
  }}
  remove(...names) {{
    const drop = new Set(names);
    this.el.className = this._parts().filter((n) => !drop.has(n)).join(' ');
  }}
  toggle(name, force) {{
    const has = this._parts().includes(name);
    const next = force !== undefined ? Boolean(force) : !has;
    if (next) this.add(name); else this.remove(name);
    return next;
  }}
  contains(name) {{ return this._parts().includes(name); }}
}}

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = '';
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.open = false;
    this.value = '';
    this.href = '';
    this.src = '';
    this.title = '';
    this.dataset = {{}};
    this.attributes = {{}};
    this.children = [];
    this.parentElement = null;
    this.listeners = {{}};
    this._textContent = '';
    this._innerHTML = '';
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v == null ? '' : v); this.children = []; }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    for (const m of this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi)) {{
      const tag = m[1], attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        const clsMatch = attrs.match(/\\bclass="([^"]+)"/);
        if (clsMatch) child.className = clsMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
        if (tag.toLowerCase() === 'select') {{
          const optMatch = this._innerHTML.slice(m.index).match(/<option value="([^"]+)">/i);
          if (optMatch) child.value = optMatch[1];
        }}
      }}
    }}
  }}
  appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return this.attributes[k] || null; }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  click() {{ (this.listeners.click || []).forEach((fn) => fn({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }})); }}
  focus() {{}}
  querySelectorAll(sel) {{
    const out = [];
    const walk = (node) => {{
      for (const ch of node.children) {{
        if (sel === '.fd-lightbox-tpl-card' && ch.classList.contains('fd-lightbox-tpl-card')) out.push(ch);
        walk(ch);
      }}
    }};
    walk(this);
    return out;
  }}
}}

const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {{}} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{
    let found = null;
    const walk = (n) => {{ if (found) return; if (n.id === id) {{ found = n; return; }} for (const c of n.children) walk(c); }};
    walk(this.body);
    return found;
  }},
  addEventListener() {{}}
}};

const compileCalls = [];
const toasts = [];
let currentState = {{ matter_id: 'MAT-20261227-001', entity: 'SpatialOps', isolated: true, revision: 'v1.1', nickname: 'Default Rig' }};

const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  document: doc,
  window: {{}},
  Date,
  encodeURIComponent,
  loadState: () => currentState,
  activeMatterId: () => currentState.matter_id,
  withTenantUrl: (u) => u,
  fmtBytes: (b) => b + ' B',
  escapeHtml: (s) => String(s),
  showToast: (msg, tone) => toasts.push({{ msg, tone }}),
  apiFetch: (url, opts) => {{
    if (url === '/api/print-pack/templates') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        data: {{
          templates: [
            {{ key: 'datasheet', title: '2-Page Datasheet', description: 'Spec sheet' }},
            {{ key: 'cards', title: 'Business Cards', description: '10-up cards' }}
          ]
        }}
      }});
    }}
    const parsedBody = opts && opts.body ? JSON.parse(opts.body) : null;
    compileCalls.push({{ url, body: parsedBody }});
    return Promise.resolve({{
      ok: true,
      status: 200,
      data: {{
        status: 'PASS',
        pdf_file: 'out.pdf',
        pdf_url: '/api/stage02/file?matter_id=' + currentState.matter_id + '&name=out.pdf',
        pdf_bytes: 2048,
        pdf_sha256: '1234567890abcdef'
      }}
    }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(lb_src)}, sandbox);

(async () => {{
  sandbox.openDeliverableLightbox({{ matterId: 'MAT-20261227-001', tab: 'print-pack', files: [] }});
  await new Promise((r) => setTimeout(r, 15));

  const cards = doc.getElementById('fd-lb-pp-templates').children;
  const findCard = (k) => cards.find((c) => c.dataset.tplKey === k);
  const compileBtn = doc.getElementById('fd-lb-pp-compile-btn');
  const statusEl = doc.getElementById('fd-lb-pp-status');

  // 1. Letterhead visibility & blank default omission
  findCard('letterhead').click();
  const lhVis = {{
    lhHidden: doc.getElementById('fd-lb-lh-fields').hidden,
    ppHidden: doc.getElementById('fd-lb-pp-content-fields').hidden,
    contactsHidden: doc.getElementById('fd-lb-pp-card-contacts').hidden,
    jsonHidden: doc.getElementById('fd-lb-pp-json-details').hidden
  }};
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const lhBlankReq = compileCalls[compileCalls.length - 1];

  // 2. Letterhead with recipient, subject, multi-paragraph body, and JSON override
  doc.getElementById('fd-lb-lh-recipient-name').value = '  Jordan Mercer  ';
  doc.getElementById('fd-lb-lh-recipient-org').value = 'Acme Industrial';
  doc.getElementById('fd-lb-lh-subject').value = 'Milestone Signoff';
  doc.getElementById('fd-lb-lh-body').value = 'First paragraph line.\\n\\nSecond paragraph.\\r\\n\\r\\nThird paragraph.';
  doc.getElementById('fd-lb-pp-json-override').value = '{{"closing": "Best regards,", "recipient": {{"title": "VP Ops"}}}}';
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const lhPopulatedReq = compileCalls[compileCalls.length - 1];

  // 3. Invalid JSON override rejected inline (letterhead) without POST
  const countBeforeInvalidLh = compileCalls.length;
  doc.getElementById('fd-lb-pp-json-override').value = '{{not valid json';
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const invalidLhRejected = compileCalls.length === countBeforeInvalidLh;
  const invalidLhStatus = statusEl.textContent;

  // 4. Print-pack datasheet visibility + custom title/subtitle + valid JSON override
  findCard('datasheet').click();
  const dsVis = {{
    lhHidden: doc.getElementById('fd-lb-lh-fields').hidden,
    ppHidden: doc.getElementById('fd-lb-pp-content-fields').hidden,
    contactsHidden: doc.getElementById('fd-lb-pp-card-contacts').hidden,
    jsonHidden: doc.getElementById('fd-lb-pp-json-details').hidden
  }};
  doc.getElementById('fd-lb-pp-title').value = 'Telemetry Kit v2';
  doc.getElementById('fd-lb-pp-subtitle').value = 'Ruggedized enclosure specs';
  doc.getElementById('fd-lb-pp-json-override').value = '{{"doc_code": "DS-2026-99"}}';
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const dsReq = compileCalls[compileCalls.length - 1];

  // 5. Non-object JSON override (array) rejected inline (print-pack) without POST
  const countBeforeArray = compileCalls.length;
  doc.getElementById('fd-lb-pp-json-override').value = '["not", "an", "object"]';
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const arrayOverrideRejected = compileCalls.length === countBeforeArray;
  const arrayOverrideStatus = statusEl.textContent;

  // 6. Print-pack cards visibility + contact fields (partial fill omits blank fields)
  doc.getElementById('fd-lb-pp-json-override').value = '';
  doc.getElementById('fd-lb-pp-title').value = '';
  doc.getElementById('fd-lb-pp-subtitle').value = '';
  findCard('cards').click();
  const cardsVis = {{
    contactsHidden: doc.getElementById('fd-lb-pp-card-contacts').hidden,
    cardModeHidden: doc.getElementById('fd-lb-pp-cardmode-wrap').hidden
  }};
  doc.getElementById('fd-lb-pp-person-name').value = 'Alex Rivera';
  doc.getElementById('fd-lb-pp-person-title').value = 'Lead Field Engineer';
  doc.getElementById('fd-lb-pp-email').value = 'alex@example.com';
  doc.getElementById('fd-lb-pp-phone').value = '   ';
  doc.getElementById('fd-lb-pp-json-details').open = true;
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const cardsReq = compileCalls[compileCalls.length - 1];

  // 7. Matter switch clears all user-entered inputs and collapses JSON details
  sandbox.clearDeliverableLightboxCache('MAT-20261227-002');
  const inputsAfterSwitch = {{
    lhRecipientName: doc.getElementById('fd-lb-lh-recipient-name').value,
    lhRecipientOrg: doc.getElementById('fd-lb-lh-recipient-org').value,
    lhSubject: doc.getElementById('fd-lb-lh-subject').value,
    lhBody: doc.getElementById('fd-lb-lh-body').value,
    ppTitle: doc.getElementById('fd-lb-pp-title').value,
    ppSubtitle: doc.getElementById('fd-lb-pp-subtitle').value,
    ppPersonName: doc.getElementById('fd-lb-pp-person-name').value,
    ppPersonTitle: doc.getElementById('fd-lb-pp-person-title').value,
    ppEmail: doc.getElementById('fd-lb-pp-email').value,
    ppPhone: doc.getElementById('fd-lb-pp-phone').value,
    ppJson: doc.getElementById('fd-lb-pp-json-override').value,
    jsonDetailsOpen: doc.getElementById('fd-lb-pp-json-details').open
  }};

  console.log(JSON.stringify({{
    lhVis,
    lhBlankReq,
    lhPopulatedReq,
    invalidLhRejected,
    invalidLhStatus,
    dsVis,
    dsReq,
    arrayOverrideRejected,
    arrayOverrideStatus,
    cardsVis,
    cardsReq,
    inputsAfterSwitch
  }}));
}})();
"""
    res = _run_node(script)

    # 1. Letterhead visibility and blank omission
    assert res["lhVis"] == {"lhHidden": False, "ppHidden": True, "contactsHidden": True, "jsonHidden": False}
    assert res["lhBlankReq"]["url"] == "/api/templates/letterhead/compile"
    assert "payload" not in res["lhBlankReq"]["body"]

    # 2. Letterhead populated payload
    lh_payload = res["lhPopulatedReq"]["body"]["payload"]
    assert lh_payload["recipient"] == {
        "name": "Jordan Mercer",
        "organization": "Acme Industrial",
        "title": "VP Ops",
    }
    assert lh_payload["subject"] == "Milestone Signoff"
    assert lh_payload["paragraphs"] == [
        "First paragraph line.",
        "Second paragraph.",
        "Third paragraph.",
    ]
    assert lh_payload["closing"] == "Best regards,"

    # 3. Malformed JSON rejected inline without request
    assert res["invalidLhRejected"] is True
    assert "Invalid JSON" in res["invalidLhStatus"]

    # 4. Datasheet visibility and payload
    assert res["dsVis"] == {"lhHidden": True, "ppHidden": False, "contactsHidden": True, "jsonHidden": False}
    assert res["dsReq"]["url"] == "/api/print-pack/compile"
    assert res["dsReq"]["body"]["payload"] == {
        "title": "Telemetry Kit v2",
        "matter_id": "MAT-20261227-001",
        "subtitle": "Ruggedized enclosure specs",
        "doc_code": "DS-2026-99",
    }

    # 5. Non-object JSON override rejected inline without request
    assert res["arrayOverrideRejected"] is True
    assert "must be a JSON object" in res["arrayOverrideStatus"]

    # 6. Cards visibility and contact fields (blank phone omitted)
    assert res["cardsVis"] == {"contactsHidden": False, "cardModeHidden": False}
    cards_payload = res["cardsReq"]["body"]["payload"]
    assert cards_payload["title"] == "Default Rig"
    assert cards_payload["person_name"] == "Alex Rivera"
    assert cards_payload["person_title"] == "Lead Field Engineer"
    assert cards_payload["email"] == "alex@example.com"
    assert "phone" not in cards_payload
    assert "subtitle" not in cards_payload

    # 7. Matter switch clears all inputs
    assert res["inputsAfterSwitch"] == {
        "lhRecipientName": "",
        "lhRecipientOrg": "",
        "lhSubject": "",
        "lhBody": "",
        "ppTitle": "",
        "ppSubtitle": "",
        "ppPersonName": "",
        "ppPersonTitle": "",
        "ppEmail": "",
        "ppPhone": "",
        "ppJson": "",
        "jsonDetailsOpen": False,
    }


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_lightbox_print_pack_catalog_failure_and_retry_recovery_in_vm() -> None:
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{ const s = new Set(this._parts()); names.forEach((n) => s.add(n)); this.el.className = Array.from(s).join(' '); }}
  remove(...names) {{ const d = new Set(names); this.el.className = this._parts().filter((n) => !d.has(n)).join(' '); }}
  toggle(name, force) {{ const next = force !== undefined ? Boolean(force) : !this._parts().includes(name); if (next) this.add(name); else this.remove(name); return next; }}
  contains(name) {{ return this._parts().includes(name); }}
}}

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = ''; this.className = ''; this.hidden = false; this.disabled = false;
    this.checked = false; this.open = false; this.value = ''; this.href = ''; this.src = ''; this.title = '';
    this.dataset = {{}}; this.attributes = {{}}; this.children = []; this.parentElement = null;
    this.listeners = {{}}; this._textContent = ''; this._innerHTML = '';
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v == null ? '' : v); this.children = []; }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    for (const m of this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi)) {{
      const tag = m[1], attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
      }}
    }}
  }}
  appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  click() {{ (this.listeners.click || []).forEach((fn) => fn({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }})); }}
  focus() {{}}
  querySelectorAll() {{ return []; }}
}}

const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {{}} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{
    let found = null;
    const walk = (n) => {{ if (found) return; if (n.id === id) {{ found = n; return; }} for (const c of n.children) walk(c); }};
    walk(this.body);
    return found;
  }},
  addEventListener() {{}}
}};

let catalogFetchCount = 0;
const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  document: doc,
  window: {{}},
  Date,
  encodeURIComponent,
  loadState: () => ({{ matter_id: 'MAT-20261227-001', entity: 'SpatialOps', isolated: true }}),
  activeMatterId: () => 'MAT-20261227-001',
  withTenantUrl: (u) => u,
  fmtBytes: (b) => b + ' B',
  escapeHtml: (s) => String(s),
  apiFetch: (url) => {{
    if (url === '/api/print-pack/templates') {{
      catalogFetchCount += 1;
      if (catalogFetchCount === 1) {{
        return Promise.resolve({{ ok: false, status: 503, data: {{ error: 'unavailable' }} }});
      }}
      if (catalogFetchCount === 2) {{
        return Promise.reject(new Error('network reset'));
      }}
      return Promise.resolve({{
        ok: true,
        status: 200,
        data: {{
          templates: [
            {{ key: 'datasheet', title: '2-Page Datasheet', description: 'Spec sheet' }},
            {{ key: 'cards', title: 'Business Cards', description: '10-up cards' }}
          ]
        }}
      }});
    }}
    return Promise.resolve({{ ok: true, status: 200, data: {{}} }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(lb_src)}, sandbox);

(async () => {{
  // Attempt 1: HTTP 503 failure -> Retry button visible, lifecycle/dynamic still rendered (7 cards)
  sandbox.openDeliverableLightbox({{ matterId: 'MAT-20261227-001', tab: 'print-pack', files: [] }});
  await new Promise((r) => setTimeout(r, 15));
  const retryBtn = doc.getElementById('fd-lb-pp-retry-btn');
  const statusEl = doc.getElementById('fd-lb-pp-status');
  const afterHttpError = {{
    fetchCount: catalogFetchCount,
    retryHidden: retryBtn.hidden,
    retryDisabled: retryBtn.disabled,
    cardCount: doc.getElementById('fd-lb-pp-templates').children.length,
    status: statusEl.textContent
  }};

  // Attempt 2: Network throw on Retry click -> still not cached, Retry remains visible
  retryBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const afterThrow = {{
    fetchCount: catalogFetchCount,
    retryHidden: retryBtn.hidden,
    cardCount: doc.getElementById('fd-lb-pp-templates').children.length,
    status: statusEl.textContent
  }};

  // Attempt 3: Retry click succeeds -> 9 cards (2 print-pack + 7 lifecycle/dynamic), Retry hidden
  retryBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const afterSuccess = {{
    fetchCount: catalogFetchCount,
    retryHidden: retryBtn.hidden,
    cardCount: doc.getElementById('fd-lb-pp-templates').children.length,
    status: statusEl.textContent
  }};

  // Attempt 4: Re-opening Print Pack tab uses cached catalog (no 4th fetch)
  doc.getElementById('fd-lightbox-tab-files').click();
  doc.getElementById('fd-lightbox-tab-printpack').click();
  await new Promise((r) => setTimeout(r, 15));
  const fetchCountAfterCacheHit = catalogFetchCount;

  console.log(JSON.stringify({{
    afterHttpError,
    afterThrow,
    afterSuccess,
    fetchCountAfterCacheHit
  }}));
}})();
"""
    res = _run_node(script)
    assert res["afterHttpError"]["fetchCount"] == 1
    assert res["afterHttpError"]["retryHidden"] is False
    assert res["afterHttpError"]["retryDisabled"] is False
    assert res["afterHttpError"]["cardCount"] == 7
    assert "unavailable" in res["afterHttpError"]["status"].lower()

    assert res["afterThrow"]["fetchCount"] == 2
    assert res["afterThrow"]["retryHidden"] is False
    assert res["afterThrow"]["cardCount"] == 7
    assert "unable to load" in res["afterThrow"]["status"].lower()

    assert res["afterSuccess"]["fetchCount"] == 3
    assert res["afterSuccess"]["retryHidden"] is True
    assert res["afterSuccess"]["cardCount"] == 9
    assert "2 print pack templates" in res["afterSuccess"]["status"]

    assert res["fetchCountAfterCacheHit"] == 3


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_lightbox_extended_text_preview_allowlist_and_binary_fallback_in_vm() -> None:
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{ const s = new Set(this._parts()); names.forEach((n) => s.add(n)); this.el.className = Array.from(s).join(' '); }}
  remove(...names) {{ const d = new Set(names); this.el.className = this._parts().filter((n) => !d.has(n)).join(' '); }}
  toggle(name, force) {{ const next = force !== undefined ? Boolean(force) : !this._parts().includes(name); if (next) this.add(name); else this.remove(name); return next; }}
  contains(name) {{ return this._parts().includes(name); }}
}}

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = ''; this.className = ''; this.hidden = false; this.disabled = false;
    this.checked = false; this.open = false; this.value = ''; this.href = ''; this.src = ''; this.title = '';
    this.dataset = {{}}; this.attributes = {{}}; this.children = []; this.parentElement = null;
    this.listeners = {{}}; this._textContent = ''; this._innerHTML = '';
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v == null ? '' : v); this.children = []; }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    for (const m of this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi)) {{
      const tag = m[1], attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        const clsMatch = attrs.match(/\\bclass="([^"]+)"/);
        if (clsMatch) child.className = clsMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
      }}
    }}
  }}
  appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return this.attributes[k] || null; }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  dispatchEvent(evt) {{ (this.listeners[evt.type] || []).forEach((fn) => fn(evt)); }}
  click() {{ this.dispatchEvent({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }}); }}
  focus() {{}}
  querySelectorAll() {{ return []; }}
}}

const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {{}} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{
    let found = null;
    const walk = (n) => {{ if (found) return; if (n.id === id) {{ found = n; return; }} for (const c of n.children) walk(c); }};
    walk(this.body);
    return found;
  }},
  addEventListener() {{}}
}};

const fileContents = {{
  'bracket.scad': 'module bracket(w=40) {{ cube([w, 20, 4]); }}',
  'datasheet.typ': '#set page(paper: "us-letter")\\n= Field Spec',
  'config.yaml': 'matter_id: MAT-20261230-001\\nmode: isolated',
  'manifest.yml': 'version: 2\\ndeterministic: true'
}};
const authCalls = [];

const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  document: doc,
  window: {{}},
  Date,
  encodeURIComponent,
  loadState: () => ({{ matter_id: 'MAT-20261230-001', entity: 'SpatialOps', isolated: true }}),
  activeMatterId: () => 'MAT-20261230-001',
  withTenantUrl: (u) => u,
  fmtBytes: (b) => b + ' B',
  escapeHtml: (s) => String(s),
  apiFetch: (url) => {{
    authCalls.push(url);
    const match = url.match(/name=([^&]+)/);
    const name = match ? decodeURIComponent(match[1]) : '';
    return Promise.resolve({{
      ok: true,
      status: 200,
      data: {{ name, content: fileContents[name] || '' }}
    }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(lb_src)}, sandbox);

(async () => {{
  const files = [
    {{ name: 'bracket.scad', bytes: 128, scope: 'deliverable' }},
    {{ name: 'datasheet.typ', bytes: 256, scope: 'deliverable' }},
    {{ name: 'config.yaml', bytes: 64, scope: 'workspace' }},
    {{ name: 'manifest.yml', bytes: 48, scope: 'workspace' }},
    {{ name: 'enclosure.stl', bytes: 8192, scope: 'deliverable' }},
    {{ name: 'assembly.step', bytes: 16384, scope: 'deliverable' }},
    {{ name: 'release.zip', bytes: 32768, scope: 'deliverable' }}
  ];
  sandbox.openDeliverableLightbox({{
    matterId: 'MAT-20261230-001',
    activeFileName: 'bracket.scad',
    files
  }});
  const stage = doc.getElementById('fd-lightbox-viewer-stage');
  const nextBtn = doc.getElementById('fd-lightbox-next-btn');
  const snapshots = [];

  for (let i = 0; i < files.length; i += 1) {{
    await new Promise((r) => setTimeout(r, 15));
    const child = stage.children[0] || null;
    snapshots.push({{
      name: files[i].name,
      tag: child ? child.tagName : '',
      className: child ? child.className : '',
      text: child ? child.textContent : '',
      html: child ? child.innerHTML : ''
    }});
    if (i < files.length - 1) {{
      nextBtn.click();
    }}
  }}

  console.log(JSON.stringify({{ authCalls, snapshots }}));
}})();
"""
    res = _run_node(script)
    assert len(res["authCalls"]) == 4
    assert all("&raw=1" in u for u in res["authCalls"])

    by_name = {s["name"]: s for s in res["snapshots"]}
    assert by_name["bracket.scad"]["tag"] == "PRE"
    assert by_name["bracket.scad"]["className"] == "fd-lightbox-code-view"
    assert "module bracket(w=40)" in by_name["bracket.scad"]["text"]

    assert by_name["datasheet.typ"]["tag"] == "PRE"
    assert '= Field Spec' in by_name["datasheet.typ"]["text"]

    assert by_name["config.yaml"]["tag"] == "PRE"
    assert "matter_id: MAT-20261230-001" in by_name["config.yaml"]["text"]

    assert by_name["manifest.yml"]["tag"] == "PRE"
    assert "deterministic: true" in by_name["manifest.yml"]["text"]

    for bin_name, ext in (("enclosure.stl", ".stl"), ("assembly.step", ".step"), ("release.zip", ".zip")):
        snap = by_name[bin_name]
        assert snap["tag"] == "DIV"
        assert snap["className"] == "fd-lightbox-empty"
        assert f"Binary deliverable ({ext})" in snap["html"]
        assert "Download File" in snap["html"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_lightbox_print_pack_invalidation_on_template_brand_and_whitelabel_change_in_vm() -> None:
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{ const s = new Set(this._parts()); names.forEach((n) => s.add(n)); this.el.className = Array.from(s).join(' '); }}
  remove(...names) {{ const d = new Set(names); this.el.className = this._parts().filter((n) => !d.has(n)).join(' '); }}
  toggle(name, force) {{ const next = force !== undefined ? Boolean(force) : !this._parts().includes(name); if (next) this.add(name); else this.remove(name); return next; }}
  contains(name) {{ return this._parts().includes(name); }}
}}

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = ''; this.className = ''; this.hidden = false; this.disabled = false;
    this.checked = false; this.open = false; this.value = ''; this.href = ''; this.src = ''; this.title = '';
    this.dataset = {{}}; this.attributes = {{}}; this.children = []; this.parentElement = null;
    this.listeners = {{}}; this._textContent = ''; this._innerHTML = '';
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v == null ? '' : v); this.children = []; }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    for (const m of this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi)) {{
      const tag = m[1], attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        const clsMatch = attrs.match(/\\bclass="([^"]+)"/);
        if (clsMatch) child.className = clsMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
      }}
    }}
  }}
  appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return this.attributes[k] || null; }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  dispatchEvent(evt) {{ (this.listeners[evt.type] || []).forEach((fn) => fn(evt)); }}
  click() {{ this.dispatchEvent({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }}); }}
  focus() {{}}
  querySelectorAll(sel) {{
    const out = [];
    const walk = (node) => {{
      for (const ch of node.children) {{
        if (sel === '.fd-lightbox-tpl-card' && ch.classList.contains('fd-lightbox-tpl-card')) out.push(ch);
        walk(ch);
      }}
    }};
    walk(this);
    return out;
  }}
}}

const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {{}} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{
    let found = null;
    const walk = (n) => {{ if (found) return; if (n.id === id) {{ found = n; return; }} for (const c of n.children) walk(c); }};
    walk(this.body);
    return found;
  }},
  addEventListener() {{}}
}};

let compileSeq = 0;
const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  document: doc,
  window: {{}},
  Date,
  encodeURIComponent,
  loadState: () => ({{ matter_id: 'MAT-20261230-001', entity: 'SpatialOps', isolated: true, revision: 'v1.1' }}),
  activeMatterId: () => 'MAT-20261230-001',
  withTenantUrl: (u) => u,
  fmtBytes: (b) => b + ' B',
  escapeHtml: (s) => String(s),
  showToast: () => {{}},
  apiFetch: (url, opts) => {{
    if (url === '/api/print-pack/templates') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        data: {{
          templates: [
            {{ key: 'datasheet', title: '2-Page Datasheet', description: 'Spec sheet' }}
          ]
        }}
      }});
    }}
    compileSeq += 1;
    const body = opts && opts.body ? JSON.parse(opts.body) : {{}};
    const pdfName = 'compiled_' + compileSeq + '.pdf';
    return Promise.resolve({{
      ok: true,
      status: 200,
      data: {{
        status: 'PASS',
        pdf_file: pdfName,
        pdf_url: '/api/stage02/file?matter_id=MAT-20261230-001&name=' + pdfName,
        pdf_bytes: 4096 + compileSeq,
        pdf_sha256: 'deadbeef000' + compileSeq,
        brand: body.brand_override || 'SpatialOps',
        white_label: Boolean(body.white_label)
      }}
    }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(lb_src)}, sandbox);

function collectText(node) {{
  let out = node.textContent || '';
  for (const ch of node.children || []) {{
    out += ' ' + collectText(ch);
  }}
  return out.trim();
}}

function snapshotState() {{
  const previewWrap = doc.getElementById('fd-lb-pp-preview-wrap');
  const openTab = doc.getElementById('fd-lightbox-open-tab');
  const download = doc.getElementById('fd-lightbox-download');
  const sizeEl = doc.getElementById('fd-lightbox-size');
  const entityBadge = doc.getElementById('fd-lightbox-entity-badge');
  return {{
    filename: doc.getElementById('fd-lightbox-filename').textContent,
    entityLabel: entityBadge.textContent,
    entityClass: entityBadge.className,
    sizeHidden: sizeEl.hidden,
    openTabHidden: openTab.hidden,
    openTabHref: openTab.href,
    downloadHidden: download.hidden,
    downloadHref: download.href,
    statusText: doc.getElementById('fd-lb-pp-status').textContent,
    iframeCount: previewWrap.children.filter((c) => c.tagName === 'IFRAME').length,
    previewText: collectText(previewWrap),
    hasRecompileBtn: Boolean(doc.getElementById('fd-lb-pp-recompile-btn'))
  }};
}}

(async () => {{
  sandbox.openDeliverableLightbox({{ matterId: 'MAT-20261230-001', tab: 'print-pack', files: [] }});
  await new Promise((r) => setTimeout(r, 15));

  const cards = doc.getElementById('fd-lb-pp-templates').children;
  const findCard = (k) => cards.find((c) => c.dataset.tplKey === k);
  const compileBtn = doc.getElementById('fd-lb-pp-compile-btn');
  const brandSel = doc.getElementById('fd-lb-pp-brand');
  const wlCheck = doc.getElementById('fd-lb-pp-whitelabel');

  // 1. Compile initial template (2-Page Datasheet, SpatialOps)
  findCard('datasheet').click();
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const afterFirstCompile = snapshotState();

  // 2. Select a different template card -> clears stale PDF, hides links, updates header title
  findCard('field_runsheet').click();
  const afterTemplateChange = snapshotState();

  // 3. Recompile new template -> restores PDF iframe and links
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const afterSecondCompile = snapshotState();

  // 4. Change Brand Profile dropdown -> clears stale PDF, hides links, updates brand badge
  brandSel.value = 'SLCreations';
  brandSel.dispatchEvent({{ type: 'change', target: brandSel }});
  const afterBrandChange = snapshotState();

  // 5. Recompile with SLCreations -> restores PDF iframe and links
  compileBtn.click();
  await new Promise((r) => setTimeout(r, 15));
  const afterThirdCompile = snapshotState();

  // 6. Toggle White-Label Mode -> clears stale PDF, hides links, updates badge to white-label
  wlCheck.checked = true;
  wlCheck.dispatchEvent({{ type: 'change', target: wlCheck }});
  const afterWhiteLabelToggle = snapshotState();

  // 7. Click inline recompile button inside invalidated state -> recompiles white-label PDF
  doc.getElementById('fd-lb-pp-recompile-btn').click();
  await new Promise((r) => setTimeout(r, 15));
  const afterRecompileBtn = snapshotState();

  console.log(JSON.stringify({{
    afterFirstCompile,
    afterTemplateChange,
    afterSecondCompile,
    afterBrandChange,
    afterThirdCompile,
    afterWhiteLabelToggle,
    afterRecompileBtn
  }}));
}})();
"""
    res = _run_node(script)

    # 1. After initial compile: iframe and links are active
    assert res["afterFirstCompile"]["iframeCount"] == 1
    assert res["afterFirstCompile"]["openTabHidden"] is False
    assert res["afterFirstCompile"]["downloadHidden"] is False
    assert res["afterFirstCompile"]["sizeHidden"] is False
    assert res["afterFirstCompile"]["entityLabel"] == "SpatialOps, LLC"

    # 2. After template switch: iframe cleared, links hidden, title updated, prompt rendered
    t_chg = res["afterTemplateChange"]
    assert t_chg["iframeCount"] == 0
    assert t_chg["openTabHidden"] is True
    assert t_chg["openTabHref"] == "#"
    assert t_chg["downloadHidden"] is True
    assert t_chg["downloadHref"] == "#"
    assert t_chg["sizeHidden"] is True
    assert t_chg["filename"] == "Field Dispatch & Cutover Runsheet"
    assert t_chg["entityLabel"] == "SpatialOps, LLC"
    assert "Configuration changed. Click Compile & Preview to render updated PDF." in t_chg["previewText"]
    assert t_chg["hasRecompileBtn"] is True

    # 3. After recompile: iframe and links restored
    assert res["afterSecondCompile"]["iframeCount"] == 1
    assert res["afterSecondCompile"]["openTabHidden"] is False
    assert res["afterSecondCompile"]["downloadHidden"] is False

    # 4. After brand change: iframe cleared, links hidden, brand badge updated
    b_chg = res["afterBrandChange"]
    assert b_chg["iframeCount"] == 0
    assert b_chg["openTabHidden"] is True
    assert b_chg["downloadHidden"] is True
    assert b_chg["sizeHidden"] is True
    assert b_chg["filename"] == "Field Dispatch & Cutover Runsheet"
    assert b_chg["entityLabel"] == "SLCreations, LLC"
    assert "Configuration changed. Click Compile & Preview to render updated PDF." in b_chg["previewText"]
    assert b_chg["hasRecompileBtn"] is True

    # 5. After recompile with SLCreations
    assert res["afterThirdCompile"]["iframeCount"] == 1
    assert res["afterThirdCompile"]["entityLabel"] == "SLCreations, LLC"
    assert res["afterThirdCompile"]["openTabHidden"] is False
    assert res["afterThirdCompile"]["downloadHidden"] is False

    # 6. After toggling White-Label Mode: iframe cleared, links hidden, badge switches to white-label
    wl_chg = res["afterWhiteLabelToggle"]
    assert wl_chg["iframeCount"] == 0
    assert wl_chg["openTabHidden"] is True
    assert wl_chg["downloadHidden"] is True
    assert wl_chg["sizeHidden"] is True
    assert wl_chg["filename"] == "Field Dispatch & Cutover Runsheet"
    assert wl_chg["entityLabel"] == "IT Field Services (White-Label)"
    assert "fd-lightbox-badge-wl" in wl_chg["entityClass"]
    assert "Configuration changed. Click Compile & Preview to render updated PDF." in wl_chg["previewText"]
    assert wl_chg["hasRecompileBtn"] is True

    # 7. Clicking inline recompile button restores PDF preview and links with white-label badge
    after_re = res["afterRecompileBtn"]
    assert after_re["iframeCount"] == 1
    assert after_re["openTabHidden"] is False
    assert after_re["downloadHidden"] is False
    assert after_re["entityLabel"] == "IT Field Services (White-Label)"
    assert "fd-lightbox-badge-wl" in after_re["entityClass"]


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_lightbox_print_pack_invalidation_all_17_controls_in_vm() -> None:
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{ const s = new Set(this._parts()); names.forEach((n) => s.add(n)); this.el.className = Array.from(s).join(' '); }}
  remove(...names) {{ const d = new Set(names); this.el.className = this._parts().filter((n) => !d.has(n)).join(' '); }}
  toggle(name, force) {{ const next = force !== undefined ? Boolean(force) : !this._parts().includes(name); if (next) this.add(name); else this.remove(name); return next; }}
  contains(name) {{ return this._parts().includes(name); }}
}}

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = ''; this.className = ''; this.hidden = false; this.disabled = false;
    this.checked = false; this.open = false; this.value = ''; this.href = ''; this.src = ''; this.title = '';
    this.dataset = {{}}; this.attributes = {{}}; this.children = []; this.parentElement = null;
    this.listeners = {{}}; this._textContent = ''; this._innerHTML = '';
    this.textSetCount = 0;
    this.classList = new FakeClassList(this);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v == null ? '' : v); this.children = []; this.textSetCount += 1; }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v == null ? '' : v);
    this.children = [];
    for (const m of this._innerHTML.matchAll(/<([a-z0-9-]+)([^>]*)>/gi)) {{
      const tag = m[1], attrs = m[2] || '';
      const idMatch = attrs.match(/\\bid="([^"]+)"/);
      if (idMatch) {{
        const child = new FakeEl(tag);
        child.id = idMatch[1];
        const clsMatch = attrs.match(/\\bclass="([^"]+)"/);
        if (clsMatch) child.className = clsMatch[1];
        if (/\\bhidden\\b/.test(attrs)) child.hidden = true;
        child.parentElement = this;
        this.children.push(child);
      }}
    }}
  }}
  appendChild(c) {{ c.parentElement = this; this.children.push(c); return c; }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return this.attributes[k] || null; }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  dispatchEvent(evt) {{ (this.listeners[evt.type] || []).forEach((fn) => fn(evt)); }}
  click() {{ this.dispatchEvent({{ type: 'click', currentTarget: this, target: this, preventDefault() {{}} }}); }}
  focus() {{}}
  querySelectorAll(sel) {{
    const out = [];
    const walk = (node) => {{
      for (const ch of node.children) {{
        if (sel === '.fd-lightbox-tpl-card' && ch.classList.contains('fd-lightbox-tpl-card')) out.push(ch);
        walk(ch);
      }}
    }};
    walk(this);
    return out;
  }}
}}

const doc = {{
  body: new FakeEl('BODY'),
  documentElement: {{ dataset: {{}} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{
    let found = null;
    const walk = (n) => {{ if (found) return; if (n.id === id) {{ found = n; return; }} for (const c of n.children) walk(c); }};
    walk(this.body);
    return found;
  }},
  addEventListener() {{}}
}};

let compileSeq = 0;
const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  document: doc,
  window: {{}},
  Date,
  encodeURIComponent,
  loadState: () => ({{ matter_id: 'MAT-20261230-001', entity: 'SpatialOps', isolated: true, revision: 'v1.1' }}),
  activeMatterId: () => 'MAT-20261230-001',
  withTenantUrl: (u) => u,
  fmtBytes: (b) => b + ' B',
  escapeHtml: (s) => String(s),
  showToast: () => {{}},
  apiFetch: (url, opts) => {{
    if (url === '/api/print-pack/templates') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        data: {{
          templates: [
            {{ key: 'cards', title: 'Business Cards', description: 'Imposed business cards' }},
            {{ key: 'datasheet', title: '2-Page Datasheet', description: 'Spec sheet' }}
          ]
        }}
      }});
    }}
    compileSeq += 1;
    const body = opts && opts.body ? JSON.parse(opts.body) : {{}};
    const pdfName = 'compiled_' + compileSeq + '.pdf';
    return Promise.resolve({{
      ok: true,
      status: 200,
      data: {{
        status: 'PASS',
        pdf_file: pdfName,
        pdf_url: '/api/stage02/file?matter_id=MAT-20261230-001&name=' + pdfName,
        pdf_bytes: 4096 + compileSeq,
        pdf_sha256: 'deadbeef000' + compileSeq,
        brand: body.brand_override || 'SpatialOps',
        white_label: Boolean(body.white_label)
      }}
    }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(lb_src)}, sandbox);

function collectText(node) {{
  let out = node.textContent || '';
  for (const ch of node.children || []) {{
    out += ' ' + collectText(ch);
  }}
  return out.trim();
}}

function snapshotState() {{
  const previewWrap = doc.getElementById('fd-lb-pp-preview-wrap');
  const openTab = doc.getElementById('fd-lightbox-open-tab');
  const download = doc.getElementById('fd-lightbox-download');
  const sizeEl = doc.getElementById('fd-lightbox-size');
  return {{
    sizeHidden: sizeEl.hidden,
    openTabHidden: openTab.hidden,
    openTabHref: openTab.href,
    downloadHidden: download.hidden,
    downloadHref: download.href,
    statusText: doc.getElementById('fd-lb-pp-status').textContent,
    iframeCount: previewWrap.children.filter((c) => c.tagName === 'IFRAME').length,
    previewText: collectText(previewWrap),
    previewTextSetCount: previewWrap.textSetCount,
    hasRecompileBtn: Boolean(doc.getElementById('fd-lb-pp-recompile-btn'))
  }};
}}

(async () => {{
  sandbox.openDeliverableLightbox({{ matterId: 'MAT-20261230-001', tab: 'print-pack', files: [] }});
  await new Promise((r) => setTimeout(r, 15));

  const cards = doc.getElementById('fd-lb-pp-templates').children;
  const findCard = (k) => cards.find((c) => c.dataset.tplKey === k);
  const compileBtn = doc.getElementById('fd-lb-pp-compile-btn');

  // 0. Editing a text input and select before any compile leaves initial placeholder intact
  findCard('cards').click();
  const titleEl = doc.getElementById('fd-lb-pp-title');
  titleEl.value = 'Draft Title Before Compile';
  titleEl.dispatchEvent({{ type: 'input', target: titleEl }});
  titleEl.dispatchEvent({{ type: 'change', target: titleEl }});
  const modeEl = doc.getElementById('fd-lb-pp-mode');
  modeEl.value = 'print';
  modeEl.dispatchEvent({{ type: 'change', target: modeEl }});
  const beforeCompileSnap = snapshotState();

  const results = {{}};

  async function compileAndVerify(label, triggerFn) {{
    compileBtn.click();
    await new Promise((r) => setTimeout(r, 15));
    const compiled = snapshotState();
    triggerFn();
    const invalidated = snapshotState();
    results[label] = {{ compiled, invalidated }};
  }}

  // 1-3. Existing 3 controls on cards template: template switch, brand select, white-label toggle
  await compileAndVerify('template_switch', () => {{
    findCard('datasheet').click();
  }});
  findCard('cards').click();

  await compileAndVerify('fd-lb-pp-brand:change', () => {{
    const el = doc.getElementById('fd-lb-pp-brand');
    el.value = 'SLCreations';
    el.dispatchEvent({{ type: 'change', target: el }});
  }});

  await compileAndVerify('fd-lb-pp-whitelabel:change', () => {{
    const el = doc.getElementById('fd-lb-pp-whitelabel');
    el.checked = !el.checked;
    el.dispatchEvent({{ type: 'change', target: el }});
  }});

  // 4-6. 3 select controls on cards template (change)
  const selectCases = [
    ['fd-lb-pp-mode', 'digital'],
    ['fd-lb-pp-size', 'a4'],
    ['fd-lb-pp-cardmode', 'imposed']
  ];
  for (const [id, nextVal] of selectCases) {{
    await compileAndVerify(id + ':change', () => {{
      const el = doc.getElementById(id);
      el.value = nextVal;
      el.dispatchEvent({{ type: 'change', target: el }});
    }});
  }}

  // 7-13. 6 Print Pack content inputs + JSON override on cards template (input and change)
  const cardsInputCases = [
    ['fd-lb-pp-title', 'Updated Card Title (input)', 'Updated Card Title (change)'],
    ['fd-lb-pp-subtitle', 'Updated Subtitle (input)', 'Updated Subtitle (change)'],
    ['fd-lb-pp-person-name', 'Jane Doe (input)', 'Jane Doe (change)'],
    ['fd-lb-pp-person-title', 'Principal Engineer (input)', 'Principal Engineer (change)'],
    ['fd-lb-pp-email', 'jane.input@example.com', 'jane.change@example.com'],
    ['fd-lb-pp-phone', '555-0101', '555-0102'],
    ['fd-lb-pp-json-override', '{{"tagline":"Custom Input"}}', '{{"tagline":"Custom Change"}}']
  ];
  for (const [id, inputVal, changeVal] of cardsInputCases) {{
    for (const [evtType, nextVal] of [['input', inputVal], ['change', changeVal]]) {{
      await compileAndVerify(id + ':' + evtType, () => {{
        const el = doc.getElementById(id);
        el.value = nextVal;
        el.dispatchEvent({{ type: evtType, target: el }});
      }});
    }}
  }}

  // Repeated keystrokes after invalidation must not rebuild #fd-lb-pp-preview-wrap
  const beforeRepeat = snapshotState();
  titleEl.value = 'Another keystroke';
  titleEl.dispatchEvent({{ type: 'input', target: titleEl }});
  titleEl.value = 'Yet another keystroke';
  titleEl.dispatchEvent({{ type: 'input', target: titleEl }});
  const afterRepeat = snapshotState();

  // 14-17. Switch to letterhead template and verify all 4 Letterhead inputs (+ JSON override)
  findCard('letterhead').click();
  const letterheadInputCases = [
    ['fd-lb-lh-recipient-name', 'John Smith (input)', 'John Smith (change)'],
    ['fd-lb-lh-recipient-org', 'Acme Corp (input)', 'Acme Corp (change)'],
    ['fd-lb-lh-subject', 'Project Notice (input)', 'Project Notice (change)'],
    ['fd-lb-lh-body', 'Paragraph one.\\n\\nParagraph two.', 'Paragraph three.\\n\\nParagraph four.'],
    ['fd-lb-pp-json-override', '{{"salutation":"Hello Input"}}', '{{"salutation":"Hello Change"}}']
  ];
  for (const [id, inputVal, changeVal] of letterheadInputCases) {{
    for (const [evtType, nextVal] of [['input', inputVal], ['change', changeVal]]) {{
      await compileAndVerify('letterhead:' + id + ':' + evtType, () => {{
        const el = doc.getElementById(id);
        el.value = nextVal;
        el.dispatchEvent({{ type: evtType, target: el }});
      }});
    }}
  }}

  console.log(JSON.stringify({{
    beforeCompileSnap,
    beforeRepeatCount: beforeRepeat.previewTextSetCount,
    afterRepeatCount: afterRepeat.previewTextSetCount,
    results
  }}));
}})();
"""
    res = _run_node(script)

    # Editing before first compile preserves initial placeholder and does not flash stale banner
    pre = res["beforeCompileSnap"]
    assert pre["iframeCount"] == 0
    assert pre["openTabHidden"] is True
    assert pre["downloadHidden"] is True
    assert "Select a template and brand profile above" in pre["previewText"]
    assert "Configuration changed" not in pre["previewText"]
    assert pre["hasRecompileBtn"] is False

    # Repeated keystrokes once invalidated do not rebuild #fd-lb-pp-preview-wrap
    assert res["afterRepeatCount"] == res["beforeRepeatCount"]

    # Every one of the 17 controls (across cards and letterhead, input and change) invalidates
    expected_keys = [
        "template_switch",
        "fd-lb-pp-brand:change",
        "fd-lb-pp-whitelabel:change",
        "fd-lb-pp-mode:change",
        "fd-lb-pp-size:change",
        "fd-lb-pp-cardmode:change",
        "fd-lb-pp-title:input",
        "fd-lb-pp-title:change",
        "fd-lb-pp-subtitle:input",
        "fd-lb-pp-subtitle:change",
        "fd-lb-pp-person-name:input",
        "fd-lb-pp-person-name:change",
        "fd-lb-pp-person-title:input",
        "fd-lb-pp-person-title:change",
        "fd-lb-pp-email:input",
        "fd-lb-pp-email:change",
        "fd-lb-pp-phone:input",
        "fd-lb-pp-phone:change",
        "fd-lb-pp-json-override:input",
        "fd-lb-pp-json-override:change",
        "letterhead:fd-lb-lh-recipient-name:input",
        "letterhead:fd-lb-lh-recipient-name:change",
        "letterhead:fd-lb-lh-recipient-org:input",
        "letterhead:fd-lb-lh-recipient-org:change",
        "letterhead:fd-lb-lh-subject:input",
        "letterhead:fd-lb-lh-subject:change",
        "letterhead:fd-lb-lh-body:input",
        "letterhead:fd-lb-lh-body:change",
        "letterhead:fd-lb-pp-json-override:input",
        "letterhead:fd-lb-pp-json-override:change",
    ]
    for key in expected_keys:
        entry = res["results"][key]
        assert entry["compiled"]["iframeCount"] == 1, f"{key}: expected compiled iframe"
        assert entry["compiled"]["openTabHidden"] is False, f"{key}: expected compiled openTab visible"
        assert entry["compiled"]["downloadHidden"] is False, f"{key}: expected compiled download visible"

        inv = entry["invalidated"]
        assert inv["iframeCount"] == 0, f"{key}: expected iframe cleared"
        assert inv["openTabHidden"] is True, f"{key}: expected openTab hidden"
        assert inv["openTabHref"] == "#", f"{key}: expected openTab href reset"
        assert inv["downloadHidden"] is True, f"{key}: expected download hidden"
        assert inv["downloadHref"] == "#", f"{key}: expected download href reset"
        assert inv["sizeHidden"] is True, f"{key}: expected size hidden"
        assert "Configuration changed. Click Compile & Preview to render updated PDF." in inv["previewText"], (
            f"{key}: expected configuration-changed banner"
        )
        assert inv["hasRecompileBtn"] is True, f"{key}: expected inline recompile button"
