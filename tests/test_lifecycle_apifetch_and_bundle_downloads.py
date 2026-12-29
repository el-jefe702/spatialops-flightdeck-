"""Targeted regression tests for unifying lifecycle transport on apiFetch and authenticated blob bundle downloads."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
STAGES_JS = ASSETS_DIR / "flightdeck-stages.js"
STAGE02_JS = ASSETS_DIR / "flightdeck-stage02.js"
LIGHTBOX_JS = ASSETS_DIR / "flightdeck-lightbox.js"
TMA_JS = ASSETS_DIR / "flightdeck-tma-app.js"
INDEX_HTML = DASHBOARD_DIR / "index.html"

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


def test_no_inline_auth_fetch_or_raw_api_fetch_in_launchpad_and_lifecycle_modules() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "function authFetch(" not in html, "index.html must not shadow window.authFetch"
    assert not re.search(r"(?<![A-Za-z0-9_])fetch\(\s*['\"]/api/", html), (
        "index.html must route all /api/* calls through apiFetch"
    )
    assert "apiFetch('/api/matters/import'" in html
    assert "apiFetch('/api/matters/demo/seed'" in html
    assert "apiFetch('/api/matters/demo/clear'" in html
    assert "apiFetch('/api/tenant/brand')" in html
    assert "apiFetch('/api/health')" in html
    # Preserve index.html test markers
    assert "<script>\n    (function () {" in html
    assert '// Compact "More" overflow menu' in html

    for path in (ACTIONS_JS, STAGES_JS, SHELL_JS, STAGE02_JS):
        src = path.read_text(encoding="utf-8")
        assert "authFetch(" not in src, f"{path.name} still contains lifecycle authFetch(...) calls"

    tma_src = TMA_JS.read_text(encoding="utf-8")
    assert "rawHeaders['Authorization'] = 'Bearer ' + rawToken" in tma_src
    assert "rawOpts.credentials = 'same-origin'" in tma_src


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_apifetch_sends_zero_trust_headers_and_handles_402_consistently() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');
const calls = [];
const billingCalls = [];
let authBannerCount = 0;
const storage = new Map();
const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  URL,
  URLSearchParams,
  Date,
  Math,
  JSON,
  Promise,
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
  location: {{ hostname: 'acme.fieldit.app', pathname: '/', search: '', hash: '', origin: 'https://acme.fieldit.app' }},
  navigator: {{ onLine: true }},
  document: {{
    readyState: 'complete',
    body: {{ dataset: {{}} }},
    getElementById: () => null,
    querySelector: () => null,
    addEventListener: () => {{}}
  }},
  Telegram: {{ WebApp: {{ initData: 'tg-init-payload' }} }},
  fetch: (url, opts) => {{
    calls.push({{ url, opts }});
    if (url.split('?')[0] === '/api/matters/import') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        headers: {{ get: () => 'application/json' }},
        text: () => Promise.resolve(JSON.stringify({{ imported_count: 2, total_rows: 2, error_count: 0 }}))
      }});
    }}
    return Promise.resolve({{
      ok: false,
      status: 402,
      headers: {{ get: () => 'application/json' }},
      text: () => Promise.resolve('{{}}')
    }});
  }}
}};
sandbox.window = sandbox;
sandbox.openBillingRecoveryModal = (res) => {{ billingCalls.push(res); }};
vm.createContext(sandbox);
vm.runInContext({json.dumps(core_src)}, sandbox);
sandbox.setAuthToken('zt-bearer-123');
sandbox.setActiveTenantId('acme-tenant');
const origShowAuth = sandbox.showAuthNotification;
sandbox.showAuthNotification = function () {{ authBannerCount += 1; return origShowAuth.apply(this, arguments); }};

(async () => {{
  const importRes = await sandbox.apiFetch('/api/matters/import', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ format: 'json', rows: [{{ entity: 'FieldIT' }}] }})
  }});
  const paywallRes = await sandbox.apiFetch('/api/matters', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ entity: 'FieldIT' }})
  }});
  process.stdout.write(JSON.stringify({{
    importOk: importRes.ok,
    importUrl: calls[0].url,
    importHeaders: calls[0].opts.headers,
    importCreds: calls[0].opts.credentials,
    paywallStatus: paywallRes.status,
    paywallMsg: paywallRes.errorMessage,
    paywallHandled: Boolean(paywallRes._billingModalHandled),
    billingModalCount: billingCalls.length,
    authBannerCount
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["importOk"] is True
    assert out["importUrl"] == "/api/matters/import?tenant_id=acme-tenant"
    assert out["importHeaders"]["Authorization"] == "Bearer zt-bearer-123"
    assert out["importHeaders"]["X-Tenant-Id"] == "acme-tenant"
    assert out["importHeaders"]["X-Telegram-Init-Data"] == "tg-init-payload"
    assert out["importCreds"] == "same-origin"
    assert out["paywallStatus"] == 402
    assert "402" in out["paywallMsg"] or "subscription" in out["paywallMsg"].lower()
    assert out["paywallHandled"] is True
    assert out["billingModalCount"] == 1
    assert out["authBannerCount"] == 0


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_replay_offline_queue_uses_apifetch_and_refreshes_oidc_token_on_401() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');
const store = [];
let nextId = 1;
function makeFakeIDB() {{
  function makeReq(val) {{
    const req = {{ result: val, onsuccess: null, onerror: null }};
    setImmediate(() => {{ if (req.onsuccess) req.onsuccess({{ target: req }}); }});
    return req;
  }}
  const db = {{
    objectStoreNames: {{ contains: () => true }},
    createObjectStore: () => ({{ createIndex: () => {{}} }}),
    transaction: () => {{
      const tx = {{ oncomplete: null, onerror: null, onabort: null }};
      tx.objectStore = () => ({{
        index: () => ({{
          getAll: (tid) => makeReq(store.filter((it) => it.tenantId === tid).map((it) => Object.assign({{}}, it)))
        }}),
        getAll: () => makeReq(store.map((it) => Object.assign({{}}, it))),
        add: (obj) => {{
          const rec = Object.assign({{}}, obj, {{ id: nextId++ }});
          store.push(rec);
          return makeReq(rec.id);
        }},
        put: (obj) => {{
          const idx = store.findIndex((it) => it.id === obj.id);
          if (idx >= 0) store[idx] = Object.assign({{}}, obj);
          else store.push(Object.assign({{}}, obj));
          return makeReq(obj.id);
        }},
        delete: (id) => {{
          const idx = store.findIndex((it) => it.id === id);
          if (idx >= 0) store.splice(idx, 1);
          return makeReq(undefined);
        }}
      }});
      setImmediate(() => {{ if (tx.oncomplete) tx.oncomplete(); }});
      return tx;
    }}
  }};
  return {{
    open: () => {{
      const req = {{ result: db, onupgradeneeded: null, onsuccess: null, onerror: null }};
      setImmediate(() => {{ if (req.onsuccess) req.onsuccess({{ target: req }}); }});
      return req;
    }}
  }};
}}

const fetchLog = [];
const storage = new Map();
const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  URL,
  URLSearchParams,
  Date,
  Math,
  JSON,
  Promise,
  indexedDB: makeFakeIDB(),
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
  location: {{ hostname: 'acme.fieldit.app', pathname: '/', search: '', hash: '', origin: 'https://acme.fieldit.app' }},
  navigator: {{ onLine: true }},
  document: {{
    readyState: 'complete',
    body: {{ dataset: {{}} }},
    getElementById: () => null,
    querySelector: () => null,
    addEventListener: () => {{}}
  }},
  fetch: (url, opts) => {{
    const auth = (opts && opts.headers && (opts.headers.Authorization || opts.headers.authorization)) || '';
    fetchLog.push({{ url, auth, tenant: opts && opts.headers && opts.headers['X-Tenant-Id'] }});
    if (url === 'https://idp.example.com/token') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({{ access_token: 'fresh-oidc-token', refresh_token: 'rt-2', expires_in: 3600 }}))
      }});
    }}
    if (auth === 'Bearer expired-oidc-token') {{
      return Promise.resolve({{
        ok: false,
        status: 401,
        headers: {{ get: () => 'application/json' }},
        text: () => Promise.resolve(JSON.stringify({{ error: 'token_expired' }}))
      }});
    }}
    return Promise.resolve({{
      ok: true,
      status: 200,
      headers: {{ get: () => 'application/json' }},
      text: () => Promise.resolve(JSON.stringify({{ status: 'ok' }}))
    }});
  }}
}};
sandbox.window = sandbox;
sandbox.__FLIGHTDECK_OIDC_CONFIG__ = {{
  enabled: true,
  issuer: 'https://idp.example.com',
  client_id: 'fd-web',
  authorize_url: 'https://idp.example.com/authorize',
  token_url: 'https://idp.example.com/token',
  redirect_uri: 'https://acme.fieldit.app/'
}};
vm.createContext(sandbox);
vm.runInContext({json.dumps(core_src)}, sandbox);
sandbox.setActiveTenantId('acme-tenant');
sandbox.sessionStorage.setItem('spatialops_flightdeck_oidc_session_v1', JSON.stringify({{
  access_token: 'expired-oidc-token',
  refresh_token: 'rt-1',
  expires_at: Date.now() + 300000
}}));
store.push({{
  id: nextId++,
  tenantId: 'acme-tenant',
  url: '/api/state',
  method: 'POST',
  headers: {{ 'Content-Type': 'application/json', 'Authorization': 'Bearer stale-old-header', 'Idempotency-Key': 'idem-123' }},
  body: JSON.stringify({{ matter_id: 'MAT-20261216-001', nickname: 'Refreshed' }}),
  status: 'pending'
}});

(async () => {{
  const res = await sandbox.replayOfflineQueue('acme-tenant');
  process.stdout.write(JSON.stringify({{
    replayed: res.replayed,
    pausedAuth: res.pausedAuth,
    remaining: res.remaining,
    storeLen: store.length,
    fetchLog
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert out["replayed"] == 1
    assert out["pausedAuth"] is False
    assert out["remaining"] == 0
    assert out["storeLen"] == 0
    api_calls = [c for c in out["fetchLog"] if c["url"].split("?", 1)[0] == "/api/state"]
    assert len(api_calls) == 2
    assert api_calls[0]["url"] == "/api/state?tenant_id=acme-tenant"
    assert api_calls[1]["url"] == "/api/state?tenant_id=acme-tenant"
    assert api_calls[0]["auth"] == "Bearer expired-oidc-token"
    assert api_calls[1]["auth"] == "Bearer fresh-oidc-token"
    assert api_calls[1]["tenant"] == "acme-tenant"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_header_new_matter_modal_keeps_open_on_errors_and_triggers_402_recovery() -> None:
    actions_src = ACTIONS_JS.read_text(encoding="utf-8")
    script = f"""
const vm = require('vm');
const els = new Map();
function makeEl(tag) {{
  const listeners = {{}};
  const el = {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    value: '',
    checked: true,
    hidden: false,
    disabled: false,
    dataset: {{}},
    style: {{}},
    children: [],
    _attrs: {{}},
    setAttribute(k, v) {{ this._attrs[k] = String(v); }},
    getAttribute(k) {{ return this._attrs[k] || null; }},
    removeAttribute(k) {{ delete this._attrs[k]; }},
    appendChild(c) {{ this.children.push(c); if (c && c.id) els.set(c.id, c); return c; }},
    insertAdjacentElement(pos, c) {{ if (c && c.id) els.set(c.id, c); }},
    addEventListener(ev, fn) {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
    click() {{ (listeners.click || []).forEach((fn) => fn({{ preventDefault() {{}} }})); }},
    querySelectorAll: () => [],
    querySelector: () => null,
    focus: () => {{}}
  }};
  Object.defineProperty(el, 'innerHTML', {{
    get() {{ return this._html || ''; }},
    set(v) {{
      this._html = String(v);
      const idMatches = this._html.matchAll(/id="([^"]+)"/g);
      for (const m of idMatches) {{
        if (!els.has(m[1])) {{
          const child = makeEl('div');
          child.id = m[1];
          if (m[1] === 'fd-new-matter-entity') child.value = 'FieldIT';
          if (m[1] === 'fd-new-matter-error') child.hidden = true;
          els.set(m[1], child);
        }}
      }}
    }}
  }});
  return el;
}}

const header = makeEl('header');
const pillBox = makeEl('div');
pillBox.id = 'fd-matter-pill-box';
pillBox.parentElement = header;
els.set('fd-matter-pill-box', pillBox);
const activeMidSpan = makeEl('span');
activeMidSpan.id = 'active-matter-id';
activeMidSpan.textContent = 'MAT-20261216-001';
activeMidSpan.closest = () => pillBox;
els.set('active-matter-id', activeMidSpan);
const body = makeEl('body');

let dialogOpen = false;
let billingRecoveryCalls = 0;
let switchedMatter = null;
const toasts = [];
let nextResponse = null;

const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  JSON,
  Promise,
  localStorage: {{ getItem: () => null, setItem: () => {{}} }},
  location: {{ pathname: '/stage_00.html', search: '', hash: '' }},
  document: {{
    readyState: 'loading',
    body,
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => els.get(id) || null,
    querySelector: (sel) => sel === 'header' ? header : (sel === '#fd-matter-pill-box' ? pillBox : null),
    querySelectorAll: () => [],
    addEventListener: () => {{}}
  }},
  loadState: () => ({{ matter_id: 'MAT-20261216-001', entity: 'FieldIT', nickname: 'Alpha', isolated: false }}),
  activeMatterId: () => 'MAT-20261216-001',
  normalizeBrandOption: () => ({{ entity: 'FieldIT' }}),
  withTenantUrl: (u) => u,
  createAccessibleDialog: () => ({{
    open() {{ dialogOpen = true; }},
    close() {{ dialogOpen = false; }}
  }}),
  initAccessibleMenu: () => ({{ setOpen() {{}} }}),
  openConfirmModal: () => Promise.resolve(false),
  showToast: (msg, tone) => {{ toasts.push({{ msg, tone }}); }},
  STAGE_ROUTES: {{ '00': '/stage_00/code.html', landing: '/' }},
  buildMatterUrl: (base, mid) => base + '?matter_id=' + mid,
  buildMatterStatePatch: (m) => m,
  resetMatterState: (m) => {{ switchedMatter = m; }},
  navigateTo: () => {{}},
  openBillingRecoveryModal: () => {{ billingRecoveryCalls += 1; }},
  apiFetch: () => Promise.resolve(nextResponse)
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(actions_src)}, sandbox);
sandbox.wireMatterSwitcher();

(async () => {{
  els.get('fd-new-matter-btn').click();
  const statuses = [400, 402, 403, 409, 500];
  const results = [];
  for (const st of statuses) {{
    nextResponse = {{
      ok: false,
      status: st,
      data: {{ error: 'err_' + st, message: 'Server rejected with ' + st }},
      errorMessage: 'Server rejected with ' + st
    }};
    els.get('fd-modal-create').click();
    await new Promise((r) => setTimeout(r, 10));
    const errEl = els.get('fd-new-matter-error');
    results.push({{
      status: st,
      dialogOpen,
      errHidden: errEl.hidden,
      errText: errEl.textContent,
      btnDisabled: els.get('fd-modal-create').disabled
    }});
  }}
  nextResponse = {{
    ok: true,
    status: 200,
    data: {{ matter_id: 'MAT-20261216-999', entity: 'FieldIT' }},
    errorMessage: ''
  }};
  els.get('fd-modal-create').click();
  await new Promise((r) => setTimeout(r, 10));
  process.stdout.write(JSON.stringify({{
    results,
    billingRecoveryCalls,
    closedOnSuccess: !dialogOpen,
    switchedId: switchedMatter && switchedMatter.matter_id
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    for item in out["results"]:
        assert item["dialogOpen"] is True, f"Modal closed on HTTP {item['status']}"
        assert item["errHidden"] is False
        assert f"Server rejected with {item['status']}" in item["errText"]
        assert item["btnDisabled"] is False
    assert out["billingRecoveryCalls"] == 1
    assert out["closedOnSuccess"] is True
    assert out["switchedId"] == "MAT-20261216-999"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_stage05_tenant_link_hydration_and_authenticated_blob_bundle_download() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    shell_src = SHELL_JS.read_text(encoding="utf-8")
    lightbox_src = LIGHTBOX_JS.read_text(encoding="utf-8")
    assert "withTenantUrl('/api/stage05/bundle?matter_id=' + encodeURIComponent(mid))" in core_src
    assert "withTenantUrl('/api/stage05/bundle?matter_id=' + encodeURIComponent(remote.matter_id))" in shell_src
    assert "bindBundleDownloadButton(lbZipLink)" in lightbox_src

    script = f"""
const vm = require('vm');
const createdUrls = [];
const revokedUrls = [];
const clickedAnchors = [];
const toasts = [];
const fetchCalls = [];
let nextFetchBehavior = '200';
const storage = new Map();

function makeEl(tag) {{
  const listeners = {{}};
  return {{
    tagName: tag.toUpperCase(),
    href: '',
    download: '',
    style: {{}},
    dataset: {{}},
    _attrs: {{}},
    parentNode: null,
    setAttribute(k, v) {{ this._attrs[k] = String(v); }},
    getAttribute(k) {{ return k === 'href' ? this.href : (this._attrs[k] || null); }},
    removeAttribute(k) {{ delete this._attrs[k]; }},
    appendChild(c) {{ if (c) c.parentNode = this; return c; }},
    insertBefore(c) {{ if (c) c.parentNode = this; return c; }},
    addEventListener(ev, fn) {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
    click() {{
      if (tag === 'a' && this.download) {{
        clickedAnchors.push({{ href: this.href, download: this.download }});
      }}
      let prevented = false;
      (listeners.click || []).forEach((fn) => fn({{ preventDefault() {{ prevented = true; }} }}));
      return prevented;
    }}
  }};
}}

const bundleBtn = makeEl('a');
const body = {{
  dataset: {{}},
  appendChild(el) {{ el.parentNode = this; return el; }},
  removeChild(el) {{ el.parentNode = null; return el; }}
}};

const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  Blob: class FakeBlob {{ constructor(parts) {{ this.parts = parts; }} }},
  URL: Object.assign(URL, {{
    createObjectURL: () => {{ const u = 'blob:fake-' + (createdUrls.length + 1); createdUrls.push(u); return u; }},
    revokeObjectURL: (u) => {{ revokedUrls.push(u); }}
  }}),
  URLSearchParams,
  Date,
  Math,
  JSON,
  Promise,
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
  location: {{ hostname: 'acme.fieldit.app', pathname: '/stage_05_self_improvement_architect/code.html', search: '', hash: '', origin: 'https://acme.fieldit.app' }},
  navigator: {{ onLine: true }},
  document: {{
    readyState: 'complete',
    body,
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => id === 'fd-download-bundle-btn' ? bundleBtn : null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}}
  }},
  showToast: (msg, tone) => {{ toasts.push({{ msg, tone }}); }},
  renderStage00Payloads: () => {{}},
  refreshStepperVisuals: () => {{}},
  refreshRailQuotePills: () => {{}},
  refreshStage03PricingUI: () => {{}},
  refreshRailGateBadges: () => {{}},
  fetch: (url, opts) => {{
    fetchCalls.push({{ url, headers: opts && opts.headers, credentials: opts && opts.credentials }});
    if (nextFetchBehavior === '200') {{
      return Promise.resolve({{
        ok: true,
        status: 200,
        headers: {{ get: (k) => k.toLowerCase() === 'content-disposition' ? 'attachment; filename="MAT-20261216-001_v1.1.zip"' : 'application/zip' }},
        blob: () => Promise.resolve(new sandbox.Blob(['PK']))
      }});
    }}
    if (nextFetchBehavior === '401') {{
      return Promise.resolve({{
        ok: false,
        status: 401,
        headers: {{ get: () => 'application/json' }},
        text: () => Promise.resolve(JSON.stringify({{ error: 'unauthorized', message: 'Bearer token required' }}))
      }});
    }}
    return Promise.resolve({{
      ok: false,
      status: 409,
      headers: {{ get: () => 'application/json' }},
      text: () => Promise.resolve(JSON.stringify({{ error: 'release_not_frozen', message: 'Freeze Stage 04 before downloading bundle' }}))
    }});
  }}
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext({json.dumps(core_src)}, sandbox);
sandbox.showToast = (msg, tone) => {{ toasts.push({{ msg, tone }}); }};
sandbox.setAuthToken('bundle-bearer-77');
sandbox.setActiveTenantId('acme-tenant');

(async () => {{
  sandbox.hydrateDynamicMatterDOM({{ matter_id: 'MAT-20261216-001', entity: 'FieldIT', revision: 'v1.1' }});
  const hydratedHref = bundleBtn.href;

  // 1. HTTP 200 blob download via button click (prevents default navigation & revokes object URL)
  nextFetchBehavior = '200';
  const prevented = bundleBtn.click();
  await new Promise((r) => setTimeout(r, 20));

  // 2. HTTP 401 shows in-app error notice without downloading
  nextFetchBehavior = '401';
  const res401 = await sandbox.downloadAuthenticatedBundle(hydratedHref);

  // 3. HTTP 409 shows in-app error notice without downloading
  nextFetchBehavior = '409';
  const res409 = await sandbox.downloadAuthenticatedBundle(hydratedHref);

  process.stdout.write(JSON.stringify({{
    hydratedHref,
    prevented,
    fetchCalls,
    clickedAnchors,
    createdUrls,
    revokedUrls,
    res401: {{ ok: res401.ok, status: res401.status, msg: res401.errorMessage }},
    res409: {{ ok: res409.ok, status: res409.status, msg: res409.errorMessage }},
    toasts
  }}) + '\\n');
}})();
"""
    out = _run_node(script)
    assert "tenant_id=acme-tenant" in out["hydratedHref"]
    assert out["prevented"] is True
    assert out["fetchCalls"][0]["headers"]["Authorization"] == "Bearer bundle-bearer-77"
    assert out["fetchCalls"][0]["headers"]["X-Tenant-Id"] == "acme-tenant"
    assert out["fetchCalls"][0]["credentials"] == "same-origin"
    assert len(out["clickedAnchors"]) == 1
    assert out["clickedAnchors"][0]["download"] == "MAT-20261216-001_v1.1.zip"
    assert out["createdUrls"] == ["blob:fake-1"]
    assert out["revokedUrls"] == ["blob:fake-1"]
    assert out["res401"]["ok"] is False and out["res401"]["status"] == 401
    assert out["res409"]["ok"] is False and out["res409"]["status"] == 409
    assert "Freeze Stage 04" in out["res409"]["msg"]
    assert any("Freeze Stage 04" in t["msg"] and t["tone"] == "error" for t in out["toasts"])
