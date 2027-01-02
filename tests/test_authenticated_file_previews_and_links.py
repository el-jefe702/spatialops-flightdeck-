"""Frontend unit tests for authenticated deliverable previews, file links, OIDC 401 retry, error fallbacks, and Blob URL revocation."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
LIGHTBOX_JS = ASSETS_DIR / "flightdeck-lightbox.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"
STAGE02_JS = ASSETS_DIR / "flightdeck-stage02.js"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
BRANDING_UI_JS = ASSETS_DIR / "flightdeck-branding-ui.js"

NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required"
    proc = subprocess.run(
        [NODE_BIN],
        input=script,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Node exited {proc.returncode}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"Expected JSON output from node, got empty stdout. STDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


def test_no_raw_stage02_file_src_or_lightbox_authfetch_assignments() -> None:
    """Static guard: zero raw /api/stage02/file iframe/img src assignments and zero authFetch in Lightbox."""
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    assert "authFetch" not in lb_src, "flightdeck-lightbox.js must use apiFetch instead of authFetch"
    assert "iframe.src = bustedUrl" not in lb_src
    assert "img.src = bustedUrl" not in lb_src
    assert "iframe.src = _cacheBustUrl(" not in lb_src

    actions_src = ACTIONS_JS.read_text(encoding="utf-8")
    assert "iframeEl.src = buildPdfCacheBustedUrl(" not in actions_src
    assert "loadAuthenticatedPreview(" in actions_src
    assert "bindAuthenticatedFileLink(" in actions_src

    stage02_src = STAGE02_JS.read_text(encoding="utf-8")
    assert not re.search(r"svgImg\.src\s*=\s*withTenantUrl\(['\"]/api/stage02/file", stage02_src)
    assert "loadAuthenticatedPreview(" in stage02_src
    assert "revokeAuthenticatedPreviewUrl(" in stage02_src
    assert "bindAuthenticatedFileLink(" in stage02_src

    shell_src = SHELL_JS.read_text(encoding="utf-8")
    assert "bindAuthenticatedFileLink(" in shell_src

    branding_src = BRANDING_UI_JS.read_text(encoding="utf-8")
    assert "window.open('about:blank', '_blank')" in branding_src
    assert "openAuthenticatedFileInTab(" in branding_src


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_core_file_helpers_inject_headers_retry_oidc_401_and_handle_errors() -> None:
    """Verify Authorization, X-Tenant-Id, X-Telegram-Init-Data, OIDC 401 silent refresh, and 401/403/409 toast + fallback."""
    core_src = CORE_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');
const storage = new Map();
const fetchCalls = [];
const toasts = [];
const createdUrls = [];
const revokedUrls = [];
let blobSeq = 0;
let oidcRefreshCount = 0;
let oidcLoginCount = 0;
let fileFetchCount = 0;
let mode = 'api-key';

class FakeEl {{
  constructor(tag) {{
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.hidden = false;
    this.src = '';
    this.href = '';
    this.download = '';
    this.textContent = '';
    this.className = '';
    this.dataset = {{}};
    this.attributes = {{}};
    this.style = {{}};
    this.children = [];
    this.listeners = {{}};
    this.clicked = 0;
  }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }}
  hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attributes, k); }}
  appendChild(c) {{ c.parentNode = this; this.children.push(c); return c; }}
  removeChild(c) {{ this.children = this.children.filter((x) => x !== c); }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  click() {{
    this.clicked += 1;
    const evt = {{ type: 'click', defaultPrevented: false, preventDefault() {{ this.defaultPrevented = true; }} }};
    (this.listeners.click || []).forEach((fn) => fn(evt));
    return evt;
  }}
}}

const body = new FakeEl('BODY');
const openedTabs = [];
const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  Date,
  Math,
  JSON,
  Promise,
  URLSearchParams,
  Blob: function FakeBlob(parts, opts) {{ this.parts = parts; this.type = (opts && opts.type) || ''; }},
  URL: {{
    createObjectURL(blob) {{
      const u = 'blob:https://acme.fieldit.app/file-' + (++blobSeq);
      createdUrls.push({{ url: u, type: blob && blob.type }});
      return u;
    }},
    revokeObjectURL(u) {{ revokedUrls.push(u); }}
  }},
  localStorage: {{
    getItem: (k) => storage.has(k) ? storage.get(k) : null,
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k)
  }},
  sessionStorage: {{
    getItem: (k) => storage.has('ss:' + k) ? storage.get('ss:' + k) : null,
    setItem: (k, v) => storage.set('ss:' + k, String(v)),
    removeItem: (k) => storage.delete('ss:' + k)
  }},
  location: {{ hostname: 'acme.fieldit.app', pathname: '/', search: '', hash: '', origin: 'https://acme.fieldit.app', href: 'https://acme.fieldit.app/' }},
  navigator: {{ onLine: true }},
  document: {{
    readyState: 'complete',
    body,
    createElement: (t) => new FakeEl(t),
    getElementById: () => null,
    querySelector: () => null,
    addEventListener: () => {{}}
  }},
  Telegram: {{ WebApp: {{ initData: 'tg-auth-init-1' }} }},
  open: (url, target) => {{
    const tab = {{ url, target, closed: false, opener: 'parent', location: {{ href: url }}, close() {{ this.closed = true; }} }};
    openedTabs.push(tab);
    return tab;
  }},
  fetch: (url, opts) => {{
    fetchCalls.push({{ url, headers: opts && opts.headers ? Object.assign({{}}, opts.headers) : {{}}, credentials: opts && opts.credentials }});
    if (mode === 'oidc-refresh') {{
      fileFetchCount += 1;
      if (fileFetchCount === 1) {{
        return Promise.resolve({{
          ok: false,
          status: 401,
          headers: {{ get: () => 'application/json' }},
          text: () => Promise.resolve(JSON.stringify({{ error: 'TOKEN_EXPIRED' }}))
        }});
      }}
      return Promise.resolve({{
        ok: true,
        status: 200,
        headers: {{ get: (k) => String(k).toLowerCase() === 'content-type' ? 'application/pdf' : 'attachment; filename="retried.pdf"' }},
        blob: () => Promise.resolve({{ size: 42, type: 'application/pdf' }})
      }});
    }}
    if (mode === 'err-403') {{
      return Promise.resolve({{
        ok: false,
        status: 403,
        headers: {{ get: () => 'application/json' }},
        text: () => Promise.resolve(JSON.stringify({{ error: 'FORBIDDEN', message: 'Tenant access denied' }}))
      }});
    }}
    if (mode === 'err-409') {{
      return Promise.resolve({{
        ok: false,
        status: 409,
        headers: {{ get: () => 'application/json' }},
        text: () => Promise.resolve(JSON.stringify({{ error: 'MATTER_FROZEN', message: 'Matter is frozen' }}))
      }});
    }}
    return Promise.resolve({{
      ok: true,
      status: 200,
      headers: {{ get: (k) => String(k).toLowerCase() === 'content-type' ? 'image/svg+xml' : 'inline; filename="diagram.svg"' }},
      blob: () => Promise.resolve({{ size: 128, type: 'image/svg+xml' }})
    }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(core_src)}, sandbox);
sandbox.showToast = (msg, kind) => {{ toasts.push({{ msg, kind }}); }};
sandbox.setAuthToken('api-key-xyz');
sandbox.setActiveTenantId('acme-tenant');

(async () => {{
  // 1. Preview load with API key + Telegram initData + X-Tenant-Id
  const img = new FakeEl('IMG');
  const firstRes = await sandbox.loadAuthenticatedPreview(img, '/api/stage02/file?matter_id=MAT-1&name=a.svg');
  const firstBlobUrl = img.src;
  const firstCall = fetchCalls[fetchCalls.length - 1];

  // 2. Loading second preview on same target revokes first Blob URL
  await sandbox.loadAuthenticatedPreview(img, '/api/stage02/file?matter_id=MAT-1&name=b.svg');
  const secondBlobUrl = img.src;
  const revokedAfterSwitch = revokedUrls.slice();

  // 3. Explicit revokeAuthenticatedPreviewUrl revokes active Blob URL
  sandbox.revokeAuthenticatedPreviewUrl(img);
  const revokedAfterClear = revokedUrls.slice();

  // 4. Click-bound download link intercepts navigation and revokes Blob URL after download
  const dlLink = new FakeEl('A');
  sandbox.bindAuthenticatedFileLink(dlLink, {{ mode: 'download', url: '/api/stage02/file?matter_id=MAT-1&name=diagram.svg&download=1', filename: 'diagram.svg' }});
  const clickEvt = dlLink.click();
  await new Promise((r) => setTimeout(r, 0));

  // 5. OIDC 401 triggers exactly one silent refresh + retry
  sandbox.Telegram = null;
  sandbox.clearAuthCredentials();
  sandbox.getOidcConfig = () => ({{ enabled: true, issuer: 'https://idp.example', client_id: 'fd' }});
  sandbox.getValidOidcAccessToken = (cfg, forceRefresh) => {{
    if (forceRefresh) {{
      oidcRefreshCount += 1;
      return Promise.resolve('fresh-oidc-token');
    }}
    return Promise.resolve('stale-oidc-token');
  }};
  sandbox.startOidcLogin = () => {{ oidcLoginCount += 1; }};
  mode = 'oidc-refresh';
  const iframe = new FakeEl('IFRAME');
  const oidcRes = await sandbox.loadAuthenticatedPreview(iframe, '/api/stage02/file?matter_id=MAT-1&name=report.pdf');
  const oidcFirstHeader = fetchCalls[fetchCalls.length - 2].headers['Authorization'];
  const oidcRetryHeader = fetchCalls[fetchCalls.length - 1].headers['Authorization'];

  // 6. HTTP 403 renders inline fallback and emits error toast
  sandbox.getOidcConfig = () => null;
  mode = 'err-403';
  const fallbackEl = new FakeEl('DIV');
  const err403Res = await sandbox.loadAuthenticatedPreview(iframe, '/api/stage02/file?matter_id=MAT-1&name=secret.pdf', {{
    fallbackEl,
    fallbackMessage: 'Unable to load PDF preview'
  }});

  // 7. HTTP 409 renders inline fallback in container and emits error toast
  mode = 'err-409';
  const container = new FakeEl('DIV');
  const err409Res = await sandbox.loadAuthenticatedPreview(iframe, '/api/stage02/file?matter_id=MAT-1&name=frozen.pdf', {{
    trackKey: container,
    fallbackContainer: container,
    fallbackMessage: 'Unable to load PDF preview'
  }});

  process.stdout.write(JSON.stringify({{
    firstOk: firstRes.ok,
    firstBlobUrl,
    secondBlobUrl,
    firstCallUrl: firstCall.url,
    firstCallHeaders: firstCall.headers,
    firstCallCreds: firstCall.credentials,
    revokedAfterSwitch,
    revokedAfterClear,
    clickPrevented: clickEvt.defaultPrevented,
    oidcOk: oidcRes.ok,
    oidcRefreshCount,
    oidcLoginCount,
    oidcFirstHeader,
    oidcRetryHeader,
    err403Status: err403Res.status,
    err403FallbackHidden: fallbackEl.hidden,
    err403FallbackText: fallbackEl.textContent,
    err403IframeHidden: iframe.hidden,
    err409Status: err409Res.status,
    err409ContainerText: container.children[0] ? container.children[0].textContent : '',
    toasts
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["firstOk"] is True
    assert out["firstBlobUrl"].startswith("blob:")
    assert out["secondBlobUrl"].startswith("blob:")
    assert out["firstBlobUrl"] != out["secondBlobUrl"]
    assert "tenant_id=acme-tenant" in out["firstCallUrl"]
    assert out["firstCallHeaders"]["Authorization"] == "Bearer api-key-xyz"
    assert out["firstCallHeaders"]["X-Tenant-Id"] == "acme-tenant"
    assert out["firstCallHeaders"]["X-Telegram-Init-Data"] == "tg-auth-init-1"
    assert out["firstCallCreds"] == "same-origin"
    assert out["firstBlobUrl"] in out["revokedAfterSwitch"]
    assert out["secondBlobUrl"] in out["revokedAfterClear"]
    assert out["clickPrevented"] is True

    assert out["oidcOk"] is True
    assert out["oidcRefreshCount"] == 1
    assert out["oidcLoginCount"] == 0
    assert out["oidcFirstHeader"] == "Bearer stale-oidc-token"
    assert out["oidcRetryHeader"] == "Bearer fresh-oidc-token"

    assert out["err403Status"] == 403
    assert out["err403FallbackHidden"] is False
    assert out["err403IframeHidden"] is True
    assert "Tenant access denied" in out["err403FallbackText"]

    assert out["err409Status"] == 409
    assert "Matter is frozen" in out["err409ContainerText"]
    assert any(t["kind"] == "error" and "Tenant access denied" in t["msg"] for t in out["toasts"])
    assert any(t["kind"] == "error" and "Matter is frozen" in t["msg"] for t in out["toasts"])


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_migrated_call_sites_lightbox_stage02_shell_and_brand_kit_popup_fallback() -> None:
    """Verify Lightbox close revokes Blob URLs, Stage 02 SVG preview/clear revokes Blob URLs, Shell Rail link binds auth, and Brand Kit PDF handles popup + blocked fallback."""
    core_src = CORE_JS.read_text(encoding="utf-8")
    lb_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    shell_src = SHELL_JS.read_text(encoding="utf-8")

    script = f"""
const vm = require('vm');
const created = [];
const revoked = [];
const fetched = [];
let seq = 0;

class FakeClassList {{
  constructor(el) {{ this.el = el; }}
  _parts() {{ return (this.el.className || '').split(/\\s+/).filter(Boolean); }}
  add(...names) {{ this.el.className = Array.from(new Set([...this._parts(), ...names])).join(' '); }}
  remove(...names) {{ const s = new Set(names); this.el.className = this._parts().filter((n) => !s.has(n)).join(' '); }}
  toggle(n, f) {{ const next = f !== undefined ? Boolean(f) : !this._parts().includes(n); if (next) this.add(n); else this.remove(n); return next; }}
  contains(n) {{ return this._parts().includes(n); }}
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
    this.dataset = {{}};
    this.attributes = {{}};
    this.style = {{}};
    this.children = [];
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
      const child = new FakeEl(m[1]);
      const attrs = m[2] || '';
      const idM = attrs.match(/\\bid="([^"]+)"/);
      if (idM) child.id = idM[1];
      const clsM = attrs.match(/\\bclass="([^"]+)"/);
      if (clsM) child.className = clsM[1];
      this.appendChild(child);
    }}
  }}
  appendChild(c) {{ c.parentNode = this; this.children.push(c); return c; }}
  removeChild(c) {{ this.children = this.children.filter((x) => x !== c); }}
  remove() {{ if (this.parentNode) this.parentNode.removeChild(this); }}
  setAttribute(k, v) {{ this.attributes[k] = String(v); }}
  getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }}
  hasAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attributes, k); }}
  removeAttribute(k) {{ delete this.attributes[k]; if (k === 'src') this.src = ''; }}
  addEventListener(t, fn) {{ (this.listeners[t] = this.listeners[t] || []).push(fn); }}
  querySelector(sel) {{
    const isId = sel.startsWith('#');
    const isCls = sel.startsWith('.');
    const target = isId || isCls ? sel.slice(1) : sel.toUpperCase();
    const walk = (node) => {{
      for (const c of node.children) {{
        if ((isId && c.id === target) || (isCls && c.classList.contains(target)) || (!isId && !isCls && c.tagName === target)) return c;
        const found = walk(c);
        if (found) return found;
      }}
      return null;
    }};
    return walk(this);
  }}
  querySelectorAll() {{ return []; }}
  focus() {{}}
  click() {{
    const evt = {{ type: 'click', currentTarget: this, target: this, defaultPrevented: false, preventDefault() {{ this.defaultPrevented = true; }} }};
    (this.listeners.click || []).forEach((fn) => fn(evt));
    return evt;
  }}
}}

const body = new FakeEl('BODY');
const panelArtifacts = new FakeEl('DIV');
panelArtifacts.id = 'panel-artifacts';
body.appendChild(panelArtifacts);

const doc = {{
  readyState: 'complete',
  body,
  documentElement: {{ dataset: {{}} }},
  createElement: (t) => new FakeEl(t),
  getElementById(id) {{ return body.querySelector('#' + id); }},
  querySelector(sel) {{ return body.querySelector(sel); }},
  querySelectorAll() {{ return []; }},
  addEventListener() {{}}
}};

let blockPopup = false;
const openedPopups = [];
const storage = new Map();
const sandbox = {{
  console: {{ warn: () => {{}}, log: () => {{}}, error: () => {{}} }},
  document: doc,
  Date,
  Math,
  JSON,
  Promise,
  URLSearchParams,
  encodeURIComponent,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  Blob: function FakeBlob(parts, opts) {{ this.parts = parts; this.type = (opts && opts.type) || ''; }},
  URL: {{
    createObjectURL(blob) {{
      const u = 'blob:http://localhost/m-' + (++seq);
      created.push(u);
      return u;
    }},
    revokeObjectURL(u) {{ revoked.push(u); }}
  }},
  localStorage: {{
    getItem: (k) => storage.has(k) ? storage.get(k) : null,
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k)
  }},
  sessionStorage: {{
    getItem: (k) => storage.has('ss:' + k) ? storage.get('ss:' + k) : null,
    setItem: (k, v) => storage.set('ss:' + k, String(v)),
    removeItem: (k) => storage.delete('ss:' + k)
  }},
  location: {{ hostname: 'localhost', pathname: '/pipeline.html', search: '?matter_id=MAT-20261230-001', hash: '', origin: 'http://localhost', href: 'http://localhost/pipeline.html' }},
  navigator: {{ onLine: true }},
  open(url, target) {{
    if (blockPopup) return null;
    const tab = {{ url, target, closed: false, opener: 'orig', location: {{ href: url }}, close() {{ this.closed = true; }} }};
    openedPopups.push(tab);
    return tab;
  }},
  fetch(url, opts) {{
    fetched.push({{ url, auth: opts && opts.headers ? opts.headers['Authorization'] : '' }});
    if (url.includes('/api/stage02/file?')) {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        headers: {{ get: (k) => String(k).toLowerCase() === 'content-type' ? 'application/pdf' : '' }},
        blob: () => Promise.resolve({{ size: 55, type: 'application/pdf' }})
      }});
    }}
    return Promise.resolve({{
      ok: true,
      status: 200,
      headers: {{ get: () => 'application/json' }},
      text: () => Promise.resolve(JSON.stringify({{ ok: true }}))
    }});
  }},
  addEventListener() {{}}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(core_src)}, sandbox);
sandbox.setAuthToken('tok-migrated');
sandbox.setActiveTenantId('internal');
vm.runInContext({json.dumps(lb_src)}, sandbox);
vm.runInContext({json.dumps(shell_src)}, sandbox);

(async () => {{
  // A. Lightbox PDF load -> switch to PNG -> close revokes both Blob URLs
  sandbox.openDeliverableLightbox({{
    matterId: 'MAT-20261230-001',
    activeFileName: 'spec.pdf',
    files: [
      {{ name: 'spec.pdf', bytes: 1000, scope: 'deliverable' }},
      {{ name: 'wireframe.svg', bytes: 500, scope: 'deliverable' }}
    ]
  }});
  await new Promise((r) => setTimeout(r, 0));
  const pdfBlob = doc.getElementById('fd-lightbox-viewer-stage').children[0].src;
  doc.getElementById('fd-lightbox-next-btn').click();
  await new Promise((r) => setTimeout(r, 0));
  const svgBlob = doc.getElementById('fd-lightbox-viewer-stage').children[0].children[0].src;
  sandbox.closeDeliverableLightbox();

  // B. Shell Rail Inspector artifact link intercepts click & uses Authorization header
  sandbox.renderInspectorArtifacts([{{ name: 'handoff.pdf', bytes: 1200, scope: 'deliverable' }}], 'MAT-20261230-001', '');
  const railLink = panelArtifacts.querySelector('a');
  const railEvt = railLink.click();
  await new Promise((r) => setTimeout(r, 0));

  // C. openAuthenticatedFileInTab with blocked popup falls back to download
  blockPopup = true;
  const blockedRes = await sandbox.openAuthenticatedFileInTab('/api/stage02/file?matter_id=MAT-20261230-001&name=brand-kit.pdf', {{ filename: 'brand-kit.pdf' }});

  process.stdout.write(JSON.stringify({{
    pdfBlob,
    svgBlob,
    revoked,
    railPrevented: railEvt.defaultPrevented,
    railPopupNavigated: openedPopups[0] ? openedPopups[0].location.href : '',
    blockedFallback: Boolean(blockedRes.fallbackDownload),
    allFileFetchesHadAuth: fetched.filter((f) => f.url.includes('/api/stage02/file')).every((f) => f.auth === 'Bearer tok-migrated'),
    fileFetchCount: fetched.filter((f) => f.url.includes('/api/stage02/file')).length
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["pdfBlob"].startswith("blob:")
    assert out["svgBlob"].startswith("blob:")
    assert out["pdfBlob"] in out["revoked"]
    assert out["svgBlob"] in out["revoked"]
    assert out["railPrevented"] is True
    assert out["railPopupNavigated"].startswith("blob:")
    assert out["blockedFallback"] is True
    assert out["fileFetchCount"] >= 4
    assert out["allFileFetchesHadAuth"] is True
