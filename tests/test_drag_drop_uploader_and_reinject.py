"""Regression tests for shared drag-drop uploader, Stage 01/02 reinject modal, and Stage 00/01/02 fixes."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
UPLOAD_JS = ASSETS_DIR / "flightdeck-upload.js"
STAGE02_JS = ASSETS_DIR / "flightdeck-stage02.js"
STAGE00_HTML = DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html"
STAGE01_HTML = DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html"
STAGE02_HTML = DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html"
INDEX_HTML = DASHBOARD_DIR / "index.html"


def _run_node(script: str) -> dict:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")
    proc = subprocess.run(
        [node_bin, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_upload_module_syntax_and_backend_contract_parity() -> None:
    assert UPLOAD_JS.is_file(), "flightdeck-upload.js must exist"
    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run([node_bin, "--check", str(UPLOAD_JS)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr

    # Verify exact 21 allowed extensions and 10 MiB limit match backend/routes_stage02.py
    import sys
    for p in (str(REPO_ROOT), str(REPO_ROOT / "backend"), str(REPO_ROOT / "scripts")):
        if p not in sys.path:
            sys.path.insert(0, p)
    import routes_stage02  # type: ignore[import-not-found]

    res = _run_node(f"""
const fs = require('fs');
const vm = require('vm');
const ctx = {{ window: {{}}, console }};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(CORE_JS))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(UPLOAD_JS))}, 'utf8'), ctx);
console.log(JSON.stringify({{
  maxBytes: ctx.MAX_STAGE02_UPLOAD_BYTES,
  exts: ctx.ALLOWED_STAGE02_SAVE_EXTS,
  oversized: ctx.validateStage02UploadFile({{ name: 'big.scad', size: 10 * 1024 * 1024 + 1 }}),
  disallowed: ctx.validateStage02UploadFile({{ name: 'payload.exe', size: 128 }}),
  blockedDb: ctx.validateStage02UploadFile({{ name: 'flightdeck.db', size: 128 }}),
  validScad: ctx.validateStage02UploadFile({{ name: 'enclosure.scad', size: 2048 }}),
  validPng: ctx.validateStage02UploadFile({{ name: 'REF.PNG', size: 4096 }})
}}));
""")
    assert res["maxBytes"] == routes_stage02.MAX_STAGE02_UPLOAD_BYTES == 10 * 1024 * 1024
    assert set(res["exts"]) == set(routes_stage02.ALLOWED_SAVE_EXTS)
    assert len(res["exts"]) == 21
    assert res["oversized"]["ok"] is False
    assert res["oversized"]["code"] == "file_too_large"
    assert res["disallowed"]["ok"] is False
    assert res["disallowed"]["code"] == "disallowed_file_extension"
    assert res["blockedDb"]["ok"] is False
    assert res["validScad"]["ok"] is True
    assert res["validPng"]["ok"] is True


def test_dropzone_blocks_invalid_files_with_zero_http_requests_and_uploads_valid_files() -> None:
    res = _run_node(f"""
const fs = require('fs');
const vm = require('vm');

function makeEl(tag) {{
  const listeners = {{}};
  const el = {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    dataset: {{}},
    attrs: {{}},
    children: [],
    hidden: false,
    textContent: '',
    innerHTML: '',
    value: '',
    parentNode: null,
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      contains(c) {{ return this._set.has(c); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] || null; }},
    appendChild(child) {{ child.parentNode = this; this.children.push(child); return child; }},
    removeChild(child) {{ this.children = this.children.filter(c => c !== child); }},
    querySelector() {{ return null; }},
    addEventListener(evt, fn) {{ (listeners[evt] = listeners[evt] || []).push(fn); }},
    dispatch(evt, evObj) {{ (listeners[evt] || []).forEach(fn => fn.call(el, evObj || {{}})); }}
  }};
  return el;
}}

const httpCalls = [];
const acceptedNames = [];
const rejectedReasons = [];

const ctx = {{
  console,
  document: {{ createElement: makeEl }},
  window: null
}};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(CORE_JS))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(UPLOAD_JS))}, 'utf8'), ctx);

const dz = ctx.createFlightDeckDropzone({{
  id: 'test-dz',
  onFilesAccepted(files) {{
    files.forEach(f => {{
      acceptedNames.push(f.name);
      httpCalls.push(f.name);
    }});
  }},
  onFilesRejected(rejs) {{
    rejs.forEach(r => rejectedReasons.push(r.reason));
  }}
}});

// 1. Drop oversized and disallowed files -> zero HTTP calls
dz.zone.dispatch('drop', {{
  preventDefault() {{}},
  dataTransfer: {{
    types: ['Files'],
    files: [
      {{ name: 'huge.stl', size: 11 * 1024 * 1024 }},
      {{ name: 'script.sh', size: 100 }}
    ]
  }}
}});
const callsAfterInvalid = httpCalls.length;
const invalidStatusCount = dz.statusList.children.length;

// 2. Drop a valid .scad file -> triggers callback
dz.zone.dispatch('drop', {{
  preventDefault() {{}},
  dataTransfer: {{
    types: ['Files'],
    files: [{{ name: 'bracket.scad', size: 1024 }}]
  }}
}});

console.log(JSON.stringify({{
  callsAfterInvalid,
  invalidStatusCount,
  rejectedReasons,
  acceptedNames,
  totalCalls: httpCalls.length
}}));
""")
    assert res["callsAfterInvalid"] == 0
    assert res["invalidStatusCount"] == 2
    assert len(res["rejectedReasons"]) == 2
    assert res["acceptedNames"] == ["bracket.scad"]
    assert res["totalCalls"] == 1


def test_reinject_modal_posts_authenticated_payload_and_surfaces_structured_errors() -> None:
    res = _run_node(f"""
const fs = require('fs');
const vm = require('vm');

function makeEl(tag) {{
  const listeners = {{}};
  const byId = new Map();
  const el = {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    dataset: {{}},
    attrs: {{}},
    children: [],
    hidden: false,
    disabled: false,
    textContent: '',
    value: '',
    parentNode: null,
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      contains(c) {{ return this._set.has(c); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] || null; }},
    appendChild(child) {{
      child.parentNode = this;
      this.children.push(child);
      if (child.id) byId.set(child.id, child);
      return child;
    }},
    removeChild(child) {{ this.children = this.children.filter(c => c !== child); }},
    focus() {{}},
    addEventListener(evt, fn) {{ (listeners[evt] = listeners[evt] || []).push(fn); }},
    dispatch(evt, evObj) {{ (listeners[evt] || []).forEach(fn => fn.call(el, evObj || {{}})); }},
    _setInner(html) {{ this._html = html; }},
    querySelector(sel) {{
      if (sel.startsWith('#')) {{
        const id = sel.slice(1);
        if (!byId.has(id)) {{
          const child = makeEl(id.includes('textarea') || id.includes('payload') ? 'textarea' : 'div');
          child.id = id;
          if (id === 'fd-reinject-stage') child.value = '02';
          if (id === 'fd-reinject-revision') child.value = 'v1.2';
          byId.set(id, child);
        }}
        return byId.get(id);
      }}
      return null;
    }}
  }};
  Object.defineProperty(el, 'innerHTML', {{
    get() {{ return el._html || ''; }},
    set(v) {{ el._html = String(v); }}
  }});
  return el;
}}

const apiCalls = [];
const toasts = [];
const savedLocal = [];
const body = makeEl('body');
let nextResponse = null;

const ctx = {{
  console,
  Promise,
  document: {{
    body,
    activeElement: null,
    createElement: makeEl,
    getElementById: () => null,
    addEventListener() {{}},
    removeEventListener() {{}}
  }},
  window: null
}};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(CORE_JS))}, 'utf8'), ctx);
ctx.loadState = () => ({{ matter_id: 'MAT-20261226-042', revision: 'v1.1', entity: 'SLCreations', isolated: true, intake_summary: 'Laser cut sign' }});
ctx.activeMatterId = () => 'MAT-20261226-042';
ctx.saveLocalOnly = (patch) => savedLocal.push(patch);
ctx.showToast = (msg, tone) => toasts.push({{ msg, tone }});
ctx.apiFetch = (url, opts) => {{
  apiCalls.push({{ url, method: opts.method, body: JSON.parse(opts.body) }});
  return Promise.resolve(nextResponse);
}};
vm.runInContext(fs.readFileSync({json.dumps(str(UPLOAD_JS))}, 'utf8'), ctx);

(async () => {{
  // 1. Trigger 409 QUOTE_BRAKE_ENGAGED
  nextResponse = {{
    ok: false,
    status: 409,
    data: {{
      error: 'QUOTE_BRAKE_ENGAGED',
      message: '03-M1 Commercial Quote Gate must be APPROVED before transitioning to Stage 02.'
    }},
    errorMessage: '03-M1 Commercial Quote Gate must be APPROVED before transitioning to Stage 02.'
  }};
  const modal = ctx.openReinjectModal({{ defaultStage: '02' }});
  const submitBtn = modal.dialog.querySelector('#fd-reinject-submit');
  const errorBox = modal.dialog.querySelector('#fd-reinject-error');
  submitBtn.dispatch('click');
  await new Promise(r => setImmediate(r));
  const err409Text = errorBox.textContent;
  const err409Visible = !errorBox.hidden;

  // 2. Trigger 200 OK success
  nextResponse = {{
    ok: true,
    status: 200,
    data: {{
      ok: true,
      matter_id: 'MAT-20261226-042',
      selectedStage: '02',
      state: {{ matter_id: 'MAT-20261226-042', selectedStage: '02', revision: 'v1.2' }}
    }}
  }};
  submitBtn.dispatch('click');
  await new Promise(r => setImmediate(r));

  console.log(JSON.stringify({{
    apiCalls,
    err409Text,
    err409Visible,
    savedLocal,
    toasts
  }}));
}})();
""")
    assert len(res["apiCalls"]) == 2
    assert res["apiCalls"][0]["url"] == "/api/matters/MAT-20261226-042/reinject"
    assert res["apiCalls"][0]["method"] == "POST"
    assert res["apiCalls"][0]["body"]["matter_id"] == "MAT-20261226-042"
    assert res["apiCalls"][0]["body"]["entity"] == "SLCreations"
    assert res["err409Visible"] is True
    assert "QUOTE_BRAKE_ENGAGED" in res["err409Text"]
    assert "03-M1" in res["err409Text"]
    assert len(res["savedLocal"]) == 1
    assert res["savedLocal"][0]["selectedStage"] == "02"


def test_stage00_stage01_stage02_and_index_static_invariants() -> None:
    s00 = STAGE00_HTML.read_text(encoding="utf-8")
    s01 = STAGE01_HTML.read_text(encoding="utf-8")
    s02 = STAGE02_HTML.read_text(encoding="utf-8")
    s02_js = STAGE02_JS.read_text(encoding="utf-8")
    idx = INDEX_HTML.read_text(encoding="utf-8")

    # All 4 pages load flightdeck-upload.js
    for page_name, src in [
        ("stage_00", s00),
        ("stage_01", s01),
        ("stage_02", s02),
        ("index.html", idx),
    ]:
        assert '/assets/flightdeck-upload.js' in src, f"{page_name} must load flightdeck-upload.js"

    # Stage 00: source switcher reads activeMatterId() and loadState() instead of hardcoding MAT-20261216-001
    assert "activeMatterId" in s00
    assert "loadState" in s00
    assert "fd-stage00-dropzone-host" in s00
    assert "matter_id: 'MAT-20261216-001'" not in s00

    # Stage 01: no whisper-726 mock transcript, has Re-inject button
    assert "[whisper-726] Listening" not in s01
    assert "WHISPER-726 READY" not in s01
    assert 'id="fd-s01-reinject-btn"' in s01
    assert "openReinjectModal" in s01

    # Stage 02: dropzone host above file list, reinject button, multiline textarea, apiFetch for revise
    assert 'id="fd-s02-dropzone-host"' in s02_js
    assert 'id="fd-s02-reinject-btn"' in s02_js
    assert '<textarea id="fd-s02-revise-input"' in s02_js
    assert '<input id="fd-s02-revise-input"' not in s02_js
    assert "apiFetch('/api/stage02/revise'" in s02_js
    assert "authFetch('/api/stage02/revise'" not in s02_js
    assert s02_js.index("fd-s02-dropzone-host") < s02_js.index("fd-s02-file-list")

    # Launchpad index.html: dropzone mounted inside #import-matters-modal
    assert 'id="import-dropzone-host"' in idx
    assert "fd-import-matters-dropzone" in idx


def test_dropzone_uses_single_native_button_with_phrasing_children_and_wcag_styles() -> None:
    res = _run_node(f"""
const fs = require('fs');
const vm = require('vm');

function makeEl(tag) {{
  const listeners = {{}};
  let clickCount = 0;
  const el = {{
    tagName: tag.toUpperCase(),
    type: '',
    id: '',
    className: '',
    dataset: {{}},
    attrs: {{}},
    children: [],
    hidden: false,
    textContent: '',
    innerHTML: '',
    value: '',
    parentNode: null,
    listeners,
    click() {{ clickCount += 1; }},
    getClickCount() {{ return clickCount; }},
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      contains(c) {{ return this._set.has(c); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    appendChild(child) {{ child.parentNode = this; this.children.push(child); return child; }},
    removeChild(child) {{ this.children = this.children.filter(c => c !== child); }},
    querySelector() {{ return null; }},
    addEventListener(evt, fn) {{ (listeners[evt] = listeners[evt] || []).push(fn); }},
    dispatch(evt, evObj) {{ (listeners[evt] || []).forEach(fn => fn.call(el, evObj || {{}})); }}
  }};
  return el;
}}

const ctx = {{
  console,
  document: {{ createElement: makeEl }},
  window: null
}};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(CORE_JS))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(UPLOAD_JS))}, 'utf8'), ctx);

const fullDz = ctx.createFlightDeckDropzone({{
  id: 'fd-s02-dropzone',
  title: 'Drop CAD, SVG, PDF, or JSON files here (max 10 MiB)',
  ariaLabel: 'Conflicting legacy aria-label that must be ignored'
}});

const compactDz = ctx.createFlightDeckDropzone({{
  id: 'fd-stage00-json-dropzone',
  compact: true,
  titleHtml: 'Drop an intake <span class="fd-dropzone-accent">.json</span> payload here or <span class="fd-dropzone-browse-link">browse</span>',
  ariaLabel: 'Conflicting compact aria-label that must be ignored'
}});

fullDz.zone.dispatch('click');
compactDz.zone.dispatch('click');

console.log(JSON.stringify({{
  full: {{
    tagName: fullDz.zone.tagName,
    type: fullDz.zone.type,
    attrs: fullDz.zone.attrs,
    innerHTML: fullDz.zone.innerHTML,
    listenerEvents: Object.keys(fullDz.zone.listeners).sort(),
    inputClicks: fullDz.fileInput.getClickCount()
  }},
  compact: {{
    tagName: compactDz.zone.tagName,
    type: compactDz.zone.type,
    attrs: compactDz.zone.attrs,
    innerHTML: compactDz.zone.innerHTML,
    listenerEvents: Object.keys(compactDz.zone.listeners).sort(),
    inputClicks: compactDz.fileInput.getClickCount()
  }}
}}));
""")
    for mode in ("full", "compact"):
        item = res[mode]
        assert item["tagName"] == "BUTTON", f"{mode} dropzone must be a native <button>"
        assert item["type"] == "button", f"{mode} dropzone must have type='button'"
        assert "role" not in item["attrs"], f"{mode} dropzone must not set role='button'"
        assert "tabindex" not in item["attrs"], f"{mode} dropzone must not set tabindex"
        assert "aria-label" not in item["attrs"], f"{mode} dropzone must not set aria-label"
        assert "keydown" not in item["listenerEvents"], f"{mode} dropzone must not bind custom keydown listener"
        for evt in ("click", "dragenter", "dragover", "dragleave", "drop"):
            assert evt in item["listenerEvents"], f"{mode} dropzone missing {evt} listener"
        assert item["inputClicks"] == 1
        html_lower = item["innerHTML"].lower()
        assert not re.search(r"<(button|div|p)\b", html_lower), (
            f"{mode} dropzone must not nest <button>, <div>, or <p> inside <button>"
        )

    assert '<span class="fd-dropzone-browse-link">Browse files</span>' in res["full"]["innerHTML"]

    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert ".fd-dropzone:focus-visible" in polish_css
    assert "min-height: 44px;" in polish_css
    assert "min-width: 44px;" in polish_css
    assert "width: 100%;" in polish_css
    assert ".fd-dropzone-browse-btn" not in polish_css

