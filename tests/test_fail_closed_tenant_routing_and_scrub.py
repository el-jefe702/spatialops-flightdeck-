"""Regression tests for fail-closed *.fieldit.app routing, 11-page bundle scrub, client hydration curtain, and SW precache."""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402


def _extract_server_blocks(nginx_text: str) -> list[str]:
    blocks: list[str] = []
    idx = 0
    while True:
        start = nginx_text.find("server {", idx)
        if start == -1:
            break
        depth = 0
        for pos in range(start, len(nginx_text)):
            ch = nginx_text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(nginx_text[start : pos + 1])
                    idx = pos + 1
                    break
        else:
            raise AssertionError("Unclosed server {} block in nginx.conf")
    return blocks


def _sample_tenant_config(display_name: str = "Apex Fiber Ops") -> dict[str, str]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "MANAGED FIBER & RACK OPERATIONS",
        "issuer_line": f"{display_name} · Field Operations",
        "logo_path": "",
        "primary": "#10B981",
        "background": "#0B132B",
        "accent": "#F59E0B",
        "panel": "#1C2541",
        "masthead_text": "#F8FAFC",
        "rule": "#10B981",
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    db.init_db()
    return data_dir


def test_nginx_wildcard_tenant_server_fails_closed_for_all_routes_icons_and_parent_assets() -> None:
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    servers = _extract_server_blocks(nginx)
    assert len(servers) >= 2

    parent_server, tenant_server = servers[0], servers[1]

    # Parent server retains parent root without regression
    assert "root /usr/share/nginx/html;" in parent_server
    assert "location = /tma {" in parent_server

    # Tenant server defaults root to tenant bundle (never parent root)
    tenant_top = re.sub(r"location\s+[^{]+\{[^}]*\}", "", tenant_server, flags=re.DOTALL)
    assert "root /usr/share/nginx/tenants/$tenant_slug;" in tenant_top
    assert "root /usr/share/nginx/html;" not in tenant_top

    loc_map = {
        " ".join(raw_loc.split()): body
        for raw_loc, body in re.findall(r"location\s+([^{]+?)\s*\{([^}]*)\}", tenant_server, flags=re.DOTALL)
    }

    # Explicit /tma and all HTML routes resolve strictly from tenant root or 404
    assert "= /tma" in loc_map
    assert "root /usr/share/nginx/tenants/$tenant_slug;" in loc_map["= /tma"]
    assert "try_files /tma.html =404;" in loc_map["= /tma"]

    for html_loc in ("= /", "= /index.html", r"~* \.(?:html)$", "/"):
        assert html_loc in loc_map
        assert "root /usr/share/nginx/tenants/$tenant_slug;" in loc_map[html_loc]
        assert "=404;" in loc_map[html_loc]

    # Tenant PWA icons resolve strictly from tenant bundle or 404
    for icon_path in ("/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"):
        key = f"= {icon_path}"
        assert key in loc_map, f"Missing tenant icon location {key}"
        assert "root /usr/share/nginx/tenants/$tenant_slug;" in loc_map[key]
        assert f"try_files {icon_path} =404;" in loc_map[key]

    # Shared /assets/ and /sw.js stay on /usr/share/nginx/html, while /assets/brand/spatialops-* returns 404
    assert "/assets/" in loc_map
    assert "root /usr/share/nginx/html;" in loc_map["/assets/"]
    assert "= /sw.js" in loc_map
    assert "root /usr/share/nginx/html;" in loc_map["= /sw.js"]

    # All /assets/brand/* requests (including unprefixed parent JPGs) return 404 on tenant hosts
    assert "^~ /assets/brand/" in loc_map, "Missing ^~ /assets/brand/ 404 location on tenant hosts"
    assert "return 404;" in loc_map["^~ /assets/brand/"]
    assert "include /etc/nginx/snippets/security-headers.conf;" in loc_map["^~ /assets/brand/"]

    # Tenant /healthz returns a neutral service label (zero parent brand / fieldit label)
    assert "= /healthz" in loc_map
    assert '"service":"tenant-portal"' in loc_map["= /healthz"]
    assert '\'{"status":"ok","service":"tenant-portal"}\'' in tenant_server
    assert "fieldit" not in loc_map["= /healthz"].lower()

    # Tenant /site and /site/ use root (not alias+try_files) and include HTML CSP headers
    assert "= /site" in loc_map
    assert "include /etc/nginx/snippets/security-headers-html.conf;" in loc_map["= /site"]
    assert "^~ /site/" in loc_map
    assert "root /usr/share/nginx/tenants/$tenant_slug;" in loc_map["^~ /site/"]
    assert "alias " not in loc_map["^~ /site/"]
    assert "include /etc/nginx/snippets/security-headers-html.conf;" in loc_map["^~ /site/"]
    assert "try_files $uri $uri/ $uri/index.html =404;" in loc_map["^~ /site/"]


@pytest.mark.parametrize(
    "brand_text",
    [
        "SpatialOps",
        "SpatialOps, LLC",
        "SLCreations",
        "Defiant Fungi",
        "DefiantFungi",
        "FlightDeck",
        "Flight Deck",
        "FieldIT",
    ],
)
def test_backend_parent_brand_regex_matches_all_forbidden_marks(brand_text: str) -> None:
    assert branding.contains_parent_brand(brand_text) is True


def test_backend_parent_brand_regex_allows_clean_tenant_names() -> None:
    for clean_name in ("Apex Fiber Ops", "Acme Field IT", "NorthStar Telecom"):
        assert branding.contains_parent_brand(clean_name) is False


def test_publish_tenant_brand_writes_all_11_scrubbed_html_pages_and_pwa_icons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    tenants_out = tmp_path / "tenants"
    db.upsert_tenant_brand("apex-ops", _sample_tenant_config("Apex Fiber Ops"))

    result = brand_publisher.publish_tenant_brand("apex-ops", output_dir=str(tenants_out))
    bundle_dir = tenants_out / "apex-ops"
    assert bundle_dir.is_symlink()
    assert result["subdomain_slug"] == "apex-ops"
    assert result["tenant_id"] == "apex-ops"

    # All 11 HTML pages exist, carry data-tenant-slug + data-tenant-id, and are scrubbed clean
    assert len(brand_publisher.TENANT_HTML_PAGES) == 11
    for rel_page in brand_publisher.TENANT_HTML_PAGES:
        page_path = bundle_dir / rel_page
        assert page_path.is_file(), f"Missing published tenant HTML page: {rel_page}"
        html_text = page_path.read_text(encoding="utf-8")
        assert 'data-tenant-slug="apex-ops"' in html_text, f"{rel_page} missing data-tenant-slug"
        assert 'data-tenant-id="apex-ops"' in html_text, f"{rel_page} missing data-tenant-id"
        # No SpatialOps/SLCreations/Defiant Fungi/server726 anywhere, and no FlightDeck/FieldIT in visible HTML
        brand_publisher._assert_clean_output(html_text, f"apex-ops/{rel_page}", html_mode=True)
        assert "/assets/brand/spatialops-" not in html_text.lower()
        assert "server726" not in html_text.lower(), f"Leaked server726 token in published {rel_page}"

    # Health-pill pages retain data-fd-health-label="true" with neutral Automation / n8n label
    health_pill_pages = (
        "pipeline.html",
        "stage_00_intake_router_canonical_json/code.html",
        "stage_01_build_solution_planner_01b/code.html",
        "stage_02_build_doc_executor_02b/code.html",
        "stage_02c_pre_compile_qa_colab_status/code.html",
        "stage_03_rev_invoicer_mode_1_mode_2/code.html",
        "stage_04_drive_catalog_architect/code.html",
        "stage_05_self_improvement_architect/code.html",
    )
    for rel_page in health_pill_pages:
        page_html = (bundle_dir / rel_page).read_text(encoding="utf-8")
        assert 'data-fd-health-label="true">Automation / n8n<' in page_html, (
            f"Published {rel_page} missing scrubbed data-fd-health-label health pill span"
        )

    stage00_html = (bundle_dir / "stage_00_intake_router_canonical_json" / "code.html").read_text(encoding="utf-8")
    assert "/webhook/intake" in stage00_html
    assert "portal-automation-worker" in stage00_html
    assert "server726" not in stage00_html.lower()

    # Tenant PWA icons exist and are valid PNGs with expected dimensions
    for icon_name, expected_size in brand_publisher.TENANT_PWA_ICON_SIZES.items():
        icon_path = bundle_dir / icon_name
        assert icon_path.is_file(), f"Missing published tenant PWA icon: {icon_name}"
        raw = icon_path.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack("!II", raw[16:24])
        assert (width, height) == (expected_size, expected_size)

    # Pure-stdlib PNG fallback also produces a valid PNG
    fallback_png = brand_publisher._encode_geometric_png(64, (11, 19, 43), (16, 185, 129), (245, 158, 11))
    assert fallback_png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack("!II", fallback_png[16:24]) == (64, 64)

    # Poisoned HTML containing FlightDeck or FieldIT fails closed before symlink swap
    poisoned_dash = tmp_path / "poisoned_dash"
    shutil.copytree(DASHBOARD_DIR, poisoned_dash)
    (poisoned_dash / "pipeline.html").write_text(
        "<!DOCTYPE html><html><body><h1>Leaked FlightDeck Banner</h1></body></html>",
        encoding="utf-8",
    )
    prev_target = bundle_dir.resolve()
    with pytest.raises(ValueError, match="forbidden parent brand mark"):
        brand_publisher.publish_tenant_brand(
            "apex-ops",
            output_dir=str(tenants_out),
            dashboard_dir=str(poisoned_dash),
        )
    # Previous live symlink must remain untouched on failed publish
    assert bundle_dir.resolve() == prev_target

    # Poisoned HTML containing server726 inside an inline <script> fails closed before symlink swap
    (poisoned_dash / "pipeline.html").write_text(
        "<!DOCTYPE html><html><body><script>const host = 'api.SERVER726.internal';</script></body></html>",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="server726"):
        brand_publisher.publish_tenant_brand(
            "apex-ops",
            output_dir=str(tenants_out),
            dashboard_dir=str(poisoned_dash),
        )
    assert bundle_dir.resolve() == prev_target


@pytest.mark.parametrize(
    "payload",
    [
        "<html><body><span>server726</span></body></html>",
        "<html><body><!-- internal SERVER726 node --></body></html>",
        "<html><body><script>const url = 'https://ops.Server726.local/hook';</script></body></html>",
    ],
)
def test_assert_clean_output_rejects_server726_in_html_and_non_html_modes(payload: str) -> None:
    with pytest.raises(ValueError, match="server726"):
        brand_publisher._assert_clean_output(payload, "acme/test.html", html_mode=True)
    with pytest.raises(ValueError, match="server726"):
        brand_publisher._assert_clean_output(payload, "acme/brand.json", html_mode=False)


def test_flightdeck_branding_js_expanded_regex_and_fail_closed_curtain() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    js_path = DASHBOARD_DIR / "assets" / "flightdeck-branding.js"
    harness = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(js_path))}, 'utf8');

function runScenario(mode) {{
  const elements = new Map();
  function makeEl(tag) {{
    const el = {{
      tagName: tag.toUpperCase(),
      id: '',
      className: '',
      textContent: '',
      children: [],
      dataset: {{}},
      attrs: {{}},
      style: {{ setProperty() {{}} }},
      parentNode: null,
      appendChild(child) {{
        child.parentNode = this;
        this.children.push(child);
        if (child.id) elements.set(child.id, child);
        return child;
      }},
      removeChild(child) {{
        const idx = this.children.indexOf(child);
        if (idx !== -1) this.children.splice(idx, 1);
        if (child.id) elements.delete(child.id);
        child.parentNode = null;
      }},
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k] || null; }},
      addEventListener() {{}},
      querySelector() {{ return null; }},
      querySelectorAll() {{ return []; }}
    }};
    return el;
  }}

  const head = makeEl('head');
  const body = makeEl('body');
  const docEl = makeEl('html');
  docEl.dataset.tenantSlug = 'acme';
  docEl.appendChild(head);
  docEl.appendChild(body);

  const document = {{
    readyState: 'complete',
    documentElement: docEl,
    head,
    body,
    title: 'Initial',
    createElement: makeEl,
    getElementById(id) {{ return elements.get(id) || null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}},
    createTreeWalker() {{ return {{ nextNode() {{ return null; }} }}; }}
  }};

  const fetchImpl = async (url) => {{
    if (mode === 'all-fail') {{
      throw new Error('network down');
    }}
    if (mode === 'brand-json-fallback' && url === '/brand.json') {{
      return {{
        ok: true,
        async json() {{
          return {{
            subdomain_slug: 'acme',
            white_label: true,
            display_name: 'Acme Fiber',
            primary: '#10B981',
            background: '#0B132B'
          }};
        }}
      }};
    }}
    return {{ ok: false, status: 503, async json() {{ return null; }} }};
  }};

  const sandbox = {{
    window: {{
      location: {{ hostname: 'acme.fieldit.app', search: '', reload() {{}} }},
      addEventListener() {{}}
    }},
    document,
    localStorage: {{ getItem() {{ return null; }}, setItem() {{}}, removeItem() {{}} }},
    URLSearchParams,
    NodeFilter: {{ SHOW_TEXT: 4 }},
    Event: function(t) {{ this.type = t; }},
    fetch: fetchImpl,
    console
  }};
  sandbox.window.document = document;
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  const FB = sandbox.window.FlightDeckBranding;
  return FB.hydrateActiveTenantIfPresent().then((res) => {{
    const curtain = document.getElementById('fd-wl-hydration-curtain');
    function collectText(node) {{
      if (!node) return '';
      return [node.textContent || ''].concat((node.children || []).map(collectText)).join(' ').trim();
    }}
    return {{
      result: res,
      hydrationState: docEl.dataset.wlHydrationState || '',
      hasCurtain: Boolean(curtain),
      curtainText: collectText(curtain),
      checks: {{
        SpatialOps: FB.containsParentBrand('SpatialOps'),
        SLCreations: FB.containsParentBrand('SLCreations'),
        DefiantFungi: FB.containsParentBrand('Defiant Fungi'),
        FlightDeck: FB.containsParentBrand('FlightDeck'),
        FlightSpaceDeck: FB.containsParentBrand('Flight Deck'),
        FieldIT: FB.containsParentBrand('FieldIT'),
        CleanName: FB.containsParentBrand('Acme Field IT')
      }}
    }};
  }});
}}

(async () => {{
  const failOut = await runScenario('all-fail');
  const fallbackOut = await runScenario('brand-json-fallback');
  process.stdout.write(JSON.stringify({{ failOut, fallbackOut }}) + '\\n');
}})();
"""
    proc = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True, check=True)
    data: dict[str, Any] = json.loads(proc.stdout)

    checks = data["failOut"]["checks"]
    assert checks["SpatialOps"] is True
    assert checks["SLCreations"] is True
    assert checks["DefiantFungi"] is True
    assert checks["FlightDeck"] is True
    assert checks["FlightSpaceDeck"] is True
    assert checks["FieldIT"] is True
    assert checks["CleanName"] is False

    # Fail-closed curtain remains active with neutral error text and zero parent brands
    assert data["failOut"]["result"] is None
    assert data["failOut"]["hydrationState"] == "error"
    assert data["failOut"]["hasCurtain"] is True
    assert "Workspace Unavailable" in data["failOut"]["curtainText"]
    assert not branding.contains_parent_brand(data["failOut"]["curtainText"])

    # Successful /brand.json fallback hydrates and removes the curtain
    assert data["fallbackOut"]["result"] is not None
    assert data["fallbackOut"]["hydrationState"] == "ready"
    assert data["fallbackOut"]["hasCurtain"] is False


def test_sw_js_excludes_spatialops_pngs_and_purges_v1_cache_on_activate() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    sw_path = DASHBOARD_DIR / "sw.js"
    sw_src = sw_path.read_text(encoding="utf-8")
    assert "/assets/brand/spatialops-compass-icon.png" not in sw_src
    assert "/assets/brand/spatialops-flightdeck-wordmark.png" not in sw_src

    script = f"""
const fs = require('fs');
const vm = require('vm');
const swCode = fs.readFileSync({json.dumps(str(sw_path))}, 'utf8');
const listeners = {{}};
const buckets = new Map([['flightdeck-static-v1', new Map([['/assets/brand/spatialops-compass-icon.png', {{}}]])]]);
const deleted = [];
const sandbox = {{
  URL,
  Request: function(u) {{ this.url = u; }},
  caches: {{
    async open(name) {{
      if (!buckets.has(name)) buckets.set(name, new Map());
      const store = buckets.get(name);
      return {{
        async addAll(urls) {{ urls.forEach((u) => store.set(u, {{ ok: true }})); }},
        async put(k, v) {{ store.set(k, v); }}
      }};
    }},
    async keys() {{ return Array.from(buckets.keys()); }},
    async delete(name) {{ deleted.push(name); return buckets.delete(name); }}
  }},
  fetch: async () => ({{ ok: true, status: 200, type: 'basic', clone() {{ return this; }} }}),
  self: {{
    location: {{ origin: 'https://acme.fieldit.app' }},
    addEventListener(evt, fn) {{ listeners[evt] = fn; }},
    async skipWaiting() {{}},
    clients: {{ async claim() {{}} }}
  }},
  console
}};
vm.createContext(sandbox);
vm.runInContext(swCode, sandbox);
(async () => {{
  let p1;
  listeners.install({{ waitUntil(p) {{ p1 = p; }} }});
  await p1;
  let p2;
  listeners.activate({{ waitUntil(p) {{ p2 = p; }} }});
  await p2;
  const activeNames = Array.from(buckets.keys());
  const cachedUrls = Array.from(buckets.get('flightdeck-static-v7').keys());
  process.stdout.write(JSON.stringify({{ deleted, activeNames, cachedUrls }}) + '\\n');
}})();
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout)
    assert "flightdeck-static-v1" in out["deleted"]
    assert out["activeNames"] == ["flightdeck-static-v7"]
    assert "/assets/brand/spatialops-compass-icon.png" not in out["cachedUrls"]
    assert "/assets/brand/spatialops-flightdeck-wordmark.png" not in out["cachedUrls"]


def test_offline_tenant_subdomain_hydrates_from_sw_cached_brand_json_and_unknown_stays_fail_closed() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    sw_path = DASHBOARD_DIR / "sw.js"
    branding_path = DASHBOARD_DIR / "assets" / "flightdeck-branding.js"
    script = f"""
const fs = require('fs');
const vm = require('vm');
const swCode = fs.readFileSync({json.dumps(str(sw_path))}, 'utf8');
const brandingCode = fs.readFileSync({json.dumps(str(branding_path))}, 'utf8');

async function runTenantOfflineScenario(slug, hasBrandJson) {{
  const origin = 'https://' + slug + '.fieldit.app';
  const cacheStorage = new Map();
  function makeCacheObj(name) {{
    if (!cacheStorage.has(name)) cacheStorage.set(name, new Map());
    const store = cacheStorage.get(name);
    return {{
      async addAll(urls) {{
        for (const u of urls) {{
          const resp = await swSandbox.fetch(new swSandbox.Request(u));
          store.set(u, resp);
        }}
      }},
      async put(req, resp) {{
        const key = typeof req === 'string' ? req : req.url;
        const u = key.startsWith('http') ? new URL(key) : new URL(key, origin);
        store.set(u.pathname + u.search, resp);
      }},
      async match(req, opts) {{
        const key = typeof req === 'string' ? req : req.url;
        const u = key.startsWith('http') ? new URL(key) : new URL(key, origin);
        if (store.has(u.pathname + u.search)) return store.get(u.pathname + u.search);
        if (opts && opts.ignoreSearch && store.has(u.pathname)) return store.get(u.pathname);
        return undefined;
      }}
    }};
  }}

  let online = true;
  const listeners = {{}};
  const swSandbox = {{
    URL, Promise, Array, Object, String, Set,
    Request: function(url, opts) {{
      this.url = url.startsWith('http') ? url : (origin + url);
      this.method = (opts && opts.method) || 'GET';
      this.mode = (opts && opts.mode) || 'cors';
    }},
    fetch: async (req) => {{
      const rawUrl = typeof req === 'string' ? req : req.url;
      const u = rawUrl.startsWith('http') ? new URL(rawUrl) : new URL(rawUrl, origin);
      if (!online) throw new Error('offline');
      if (u.pathname === '/brand.json') {{
        if (!hasBrandJson) {{
          return {{ ok: false, status: 404, type: 'basic', async json() {{ return null; }}, clone() {{ return this; }} }};
        }}
        const payload = {{
          subdomain_slug: slug,
          white_label: true,
          display_name: 'Acme Fiber',
          primary: '#10B981',
          background: '#0B132B'
        }};
        return {{ ok: true, status: 200, type: 'basic', async json() {{ return payload; }}, clone() {{ return this; }} }};
      }}
      return {{ ok: true, status: 200, type: 'basic', body: 'ok', clone() {{ return this; }} }};
    }},
    caches: {{
      async open(name) {{ return makeCacheObj(name); }},
      async keys() {{ return Array.from(cacheStorage.keys()); }},
      async delete(name) {{ return cacheStorage.delete(name); }}
    }},
    self: {{
      location: {{ origin }},
      addEventListener(evt, fn) {{ listeners[evt] = fn; }},
      async skipWaiting() {{}},
      clients: {{ async claim() {{}} }}
    }},
    console: {{ warn() {{}}, log() {{}}, error() {{}} }}
  }};
  vm.createContext(swSandbox);
  vm.runInContext(swCode, swSandbox);

  let p;
  listeners.install({{ waitUntil(x) {{ p = x; }} }});
  await p;
  listeners.activate({{ waitUntil(x) {{ p = x; }} }});
  await p;

  // Go offline before loading tenant page
  online = false;

  const lsMap = new Map();
  const elements = new Map();
  function makeEl(tag) {{
    return {{
      tagName: tag.toUpperCase(),
      id: '',
      className: '',
      textContent: '',
      children: [],
      dataset: {{}},
      attrs: {{}},
      style: {{ setProperty() {{}} }},
      parentNode: null,
      appendChild(child) {{
        child.parentNode = this;
        this.children.push(child);
        if (child.id) elements.set(child.id, child);
        return child;
      }},
      removeChild(child) {{
        const idx = this.children.indexOf(child);
        if (idx !== -1) this.children.splice(idx, 1);
        if (child.id) elements.delete(child.id);
        child.parentNode = null;
      }},
      setAttribute(k, v) {{ this.attrs[k] = String(v); }},
      getAttribute(k) {{ return this.attrs[k] || null; }},
      addEventListener() {{}},
      querySelector() {{ return null; }},
      querySelectorAll() {{ return []; }}
    }};
  }}
  const head = makeEl('head');
  const body = makeEl('body');
  const docEl = makeEl('html');
  docEl.dataset.tenantSlug = slug;
  docEl.appendChild(head);
  docEl.appendChild(body);
  const doc = {{
    readyState: 'complete',
    documentElement: docEl,
    head,
    body,
    title: 'Initial',
    createElement: makeEl,
    getElementById(id) {{ return elements.get(id) || null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}},
    createTreeWalker() {{ return {{ nextNode() {{ return null; }} }}; }}
  }};

  async function swBackedFetch(url) {{
    let rp = null;
    listeners.fetch({{
      request: {{ method: 'GET', url: origin + url, mode: 'cors' }},
      respondWith(x) {{ rp = x; }}
    }});
    if (rp) return await rp;
    throw new Error('offline');
  }}

  const pageSandbox = {{
    window: {{
      location: {{ hostname: slug + '.fieldit.app', search: '', reload() {{}} }},
      addEventListener() {{}}
    }},
    document: doc,
    localStorage: {{
      getItem(k) {{ return lsMap.has(k) ? lsMap.get(k) : null; }},
      setItem(k, v) {{ lsMap.set(String(k), String(v)); }},
      removeItem(k) {{ lsMap.delete(String(k)); }}
    }},
    URLSearchParams,
    NodeFilter: {{ SHOW_TEXT: 4 }},
    Event: function(t) {{ this.type = t; }},
    fetch: swBackedFetch,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }}
  }};
  pageSandbox.window.document = doc;
  pageSandbox.globalThis = pageSandbox;
  vm.createContext(pageSandbox);
  vm.runInContext(brandingCode, pageSandbox);

  const res = await pageSandbox.window.FlightDeckBranding.hydrateActiveTenantIfPresent();
  const curtain = doc.getElementById('fd-wl-hydration-curtain');
  function collectText(node) {{
    if (!node) return '';
    return [node.textContent || ''].concat((node.children || []).map(collectText)).join(' ').trim();
  }}
  return {{
    hydrated: Boolean(res),
    hydrationState: docEl.dataset.wlHydrationState || '',
    hasCurtain: Boolean(curtain),
    curtainText: collectText(curtain),
    localStorageKeys: Array.from(lsMap.keys())
  }};
}}

(async () => {{
  const known = await runTenantOfflineScenario('acme', true);
  const unknown = await runTenantOfflineScenario('unknown', false);
  process.stdout.write(JSON.stringify({{ known, unknown }}) + '\\n');
}})();
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout)
    assert out["known"]["hydrated"] is True
    assert out["known"]["hydrationState"] == "ready"
    assert out["known"]["hasCurtain"] is False
    assert out["known"]["localStorageKeys"] == []

    assert out["unknown"]["hydrated"] is False
    assert out["unknown"]["hydrationState"] == "error"
    assert out["unknown"]["hasCurtain"] is True
    assert "Workspace Unavailable" in out["unknown"]["curtainText"]
    assert not branding.contains_parent_brand(out["unknown"]["curtainText"])


def test_whitelabel_js_attribute_studio_modal_chips_and_copy_scrub() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")

    branding_js = DASHBOARD_DIR / "assets" / "flightdeck-branding.js"
    upload_js = DASHBOARD_DIR / "assets" / "flightdeck-upload.js"
    shell_js = DASHBOARD_DIR / "assets" / "flightdeck-shell.js"
    stage02_js = DASHBOARD_DIR / "assets" / "flightdeck-stage02.js"
    actions_js = DASHBOARD_DIR / "assets" / "flightdeck-actions.js"

    script = f"""
const fs = require('fs');
const vm = require('vm');
const brandingCode = fs.readFileSync({json.dumps(str(branding_js))}, 'utf8');
const uploadCode = fs.readFileSync({json.dumps(str(upload_js))}, 'utf8');

function makeNode(tag, attrs, text) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: (attrs && attrs.id) || '',
    textContent: text || '',
    value: (attrs && attrs.value) || '',
    dataset: Object.assign({{}}, (attrs && attrs.dataset) || {{}}),
    attrs: Object.assign({{}}, attrs || {{}}),
    children: [],
    options: [],
    style: {{ setProperty() {{}} }},
    parentNode: null,
    removed: false,
    appendChild(c) {{ c.parentNode = this; this.children.push(c); return c; }},
    removeChild(c) {{ const i = this.children.indexOf(c); if (i !== -1) this.children.splice(i, 1); }},
    remove() {{ this.removed = true; if (this.parentNode) this.parentNode.removeChild(this); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    addEventListener() {{}},
    dispatchEvent() {{}},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const out = [];
      function walk(n) {{
        for (const c of (n.children || [])) {{
          if (sel === 'button' && c.tagName === 'BUTTON') out.push(c);
          else if (sel.includes('[title]') && (c.getAttribute('title') || c.getAttribute('aria-label') || c.getAttribute('placeholder'))) out.push(c);
          walk(c);
        }}
      }}
      walk(this);
      return out;
    }}
  }};
  return el;
}}

function runBrandingTest(isStudio) {{
  const byId = new Map();
  const docEl = makeNode('html', {{ dataset: {{ tenantSlug: 'acme' }} }});
  const head = makeNode('head');
  const body = makeNode('body', {{ dataset: isStudio ? {{ brandingStudio: 'true' }} : {{}} }});
  const header = makeNode('header');
  const main = makeNode('main');
  const footer = makeNode('footer');

  const navLink = makeNode('a', {{ title: 'Return to FlightDeck Launchpad', 'aria-label': 'SpatialOps Home' }}, 'Home');
  const searchInput = makeNode('input', {{ placeholder: 'Search FieldIT matters' }});
  header.appendChild(navLink);
  main.appendChild(searchInput);

  const chipsWrap = makeNode('div', {{ id: 'fd-portfolio-entity-chips' }});
  const chipAll = makeNode('button', {{ dataset: {{ filterEntity: '' }} }}, 'All');
  const chipParent = makeNode('button', {{ dataset: {{ filterEntity: 'SpatialOps' }} }}, 'SpatialOps');
  const chipWl = makeNode('button', {{ dataset: {{ filterEntity: 'FieldIT-WhiteLabel' }} }}, 'FieldIT-WhiteLabel');
  chipsWrap.appendChild(chipAll);
  chipsWrap.appendChild(chipParent);
  chipsWrap.appendChild(chipWl);
  byId.set('fd-portfolio-entity-chips', chipsWrap);

  const modal = makeNode('div', {{ id: 'fd-new-matter-modal', title: 'SpatialOps Modal' }});
  const modalLbl = makeNode('span', {{ 'aria-label': 'FlightDeck Template' }}, 'SpatialOps');
  const modalSel = makeNode('select', {{ id: 'fd-new-matter-entity' }});
  const optParent = makeNode('option', {{ value: 'SpatialOps' }}, 'SpatialOps, LLC');
  const optWl = makeNode('option', {{ value: 'FieldIT-WhiteLabel' }}, 'FieldIT (White-Label)');
  modalSel.options = [optParent, optWl];
  modal.appendChild(modalLbl);
  modal.appendChild(modalSel);
  byId.set('fd-new-matter-modal', modal);
  byId.set('fd-new-matter-entity', modalSel);

  const document = {{
    readyState: 'complete',
    documentElement: docEl,
    head,
    body,
    title: 'Initial',
    createElement(tag) {{ return makeNode(tag); }},
    getElementById(id) {{ return byId.get(id) || null; }},
    querySelector(sel) {{
      if (sel === 'header') return header;
      if (sel === 'main') return main;
      if (sel === 'footer') return footer;
      return null;
    }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}},
    createTreeWalker(root) {{
      const nodes = [];
      function walk(n) {{
        if (n && n.textContent) nodes.push({{ nodeValue: n.textContent, parentElement: n, _host: n }});
        for (const c of (n && n.children) || []) walk(c);
      }}
      walk(root);
      let idx = 0;
      return {{
        nextNode() {{
          if (idx > 0 && nodes[idx - 1]) nodes[idx - 1]._host.textContent = nodes[idx - 1].nodeValue;
          if (idx >= nodes.length) return null;
          return nodes[idx++];
        }}
      }};
    }}
  }};

  const sandbox = {{
    window: {{
      location: {{ hostname: 'acme.fieldit.app', search: '' }},
      addEventListener() {{}}
    }},
    document,
    localStorage: {{ getItem() {{ return null; }}, setItem() {{}}, removeItem() {{}} }},
    URLSearchParams,
    NodeFilter: {{ SHOW_TEXT: 4 }},
    Event: function(t) {{ this.type = t; }},
    fetch: async (url) => (url === '/brand.json' ? {{
      ok: true,
      async json() {{
        return {{
          subdomain_slug: 'acme',
          white_label: true,
          display_name: 'Acme Fiber',
          primary: '#10B981',
          background: '#0B132B'
        }};
      }}
    }} : {{ ok: false, status: 404, async json() {{ return null; }} }}),
    console
  }};
  sandbox.window.document = document;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(brandingCode, sandbox);
  return sandbox.window.FlightDeckBranding.hydrateActiveTenantIfPresent().then(() => ({{
    navTitle: navLink.getAttribute('title'),
    navAria: navLink.getAttribute('aria-label'),
    inputPlaceholder: searchInput.getAttribute('placeholder'),
    chipParentRemoved: chipParent.removed,
    chipWlText: chipWl.textContent,
    modalTitle: modal.getAttribute('title'),
    modalLblAria: modalLbl.getAttribute('aria-label'),
    optParentRemoved: optParent.removed,
    optWlText: optWl.textContent
  }}));
}}

function runUploadTest() {{
  const sandbox = {{
    window: {{}},
    document: {{ getElementById() {{ return null; }}, addEventListener() {{}} }},
    console
  }};
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(uploadCode, sandbox);
  const U = sandbox.window.FlightDeckUpload;
  return {{
    hint404: U.formatStructuredApiError({{ status: 404, data: null }}, 'Upload'),
    hintInvalidBrand: U.formatStructuredApiError({{ status: 422, data: {{ error: 'invalid_brand' }} }}, 'Upload')
  }};
}}

(async () => {{
  const launchpad = await runBrandingTest(false);
  const studio = await runBrandingTest(true);
  const upload = runUploadTest();
  process.stdout.write(JSON.stringify({{ launchpad, studio, upload }}) + '\\n');
}})();
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout)

    # Launchpad attribute, chip (dataset.filterEntity), and modal scrubbing
    lp = out["launchpad"]
    assert lp["navTitle"] == "Return to Acme Fiber Launchpad"
    assert lp["navAria"] == "Acme Fiber Home"
    assert lp["inputPlaceholder"] == "Search Acme Fiber matters"
    assert lp["chipParentRemoved"] is True
    assert lp["chipWlText"] == "Acme Fiber"
    assert lp["modalTitle"] == "Acme Fiber Modal"
    assert lp["modalLblAria"] == "Acme Fiber Template"
    assert lp["optParentRemoved"] is True
    assert lp["optWlText"] == "Acme Fiber (White-Label)"

    # Branding Studio (branding.html) on tenant subdomain also scrubs attributes
    st = out["studio"]
    assert st["navTitle"] == "Return to Acme Fiber Launchpad"
    assert st["navAria"] == "Acme Fiber Home"
    assert st["inputPlaceholder"] == "Search Acme Fiber matters"

    # Upload error remediation hints contain zero parent brands
    for key in ("hint404", "hintInvalidBrand"):
        assert out["upload"][key]
        assert not branding.contains_parent_brand(out["upload"][key]), f"Parent brand leaked in {key}: {out['upload'][key]}"

    # Static source checks for remaining gated JS files
    upload_src = upload_js.read_text(encoding="utf-8")
    assert "FlightDeck API client (apiFetch)" not in upload_src
    shell_src = shell_js.read_text(encoding="utf-8")
    assert "Return to FlightDeck Launchpad (Alt+H)" not in shell_src
    assert "_fdEnt(" in shell_src
    stage02_src = stage02_js.read_text(encoding="utf-8")
    assert "isTenantSubdomainHost" in stage02_src
    actions_src = actions_js.read_text(encoding="utf-8")
    assert "_fdActionsIsTenantHost()" in actions_src
