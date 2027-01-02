"""Regression tests for the app-shell Service Worker precache and Nginx ETag revalidation."""
from __future__ import annotations

import gzip
import mimetypes
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
SW_PATH = DASHBOARD_DIR / "sw.js"
INDEX_PATH = DASHBOARD_DIR / "index.html"
CORE_JS_PATH = DASHBOARD_DIR / "assets" / "flightdeck-core.js"
NGINX_PATH = REPO_ROOT / "nginx.conf"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

ALL_8_HTML_ROUTES: tuple[str, ...] = (
    "/",
    "/stage_00_intake_router_canonical_json/code.html",
    "/stage_01_build_solution_planner_01b/code.html",
    "/stage_02_build_doc_executor_02b/code.html",
    "/stage_02c_pre_compile_qa_colab_status/code.html",
    "/stage_03_rev_invoicer_mode_1_mode_2/code.html",
    "/stage_04_drive_catalog_architect/code.html",
    "/stage_05_self_improvement_architect/code.html",
)

EXPECTED_CORE_SHELL_PRECACHE: tuple[str, ...] = (
    "/",
    "/assets/flightdeck-core.js?v=3",
    "/assets/flightdeck-shell.js?v=3",
    "/assets/flightdeck-actions.js?v=3",
    "/assets/flightdeck-upload.js?v=3",
    "/brand.css",
    "/assets/vendor/tailwind.min.css",
    "/assets/fonts/fonts.css?v=2",
    "/assets/flightdeck-polish.css",
    "/site.webmanifest",
    "/favicon.svg",
    "/assets/fonts/font_fd19e771c0.woff2",
)

FORBIDDEN_PRECACHE_URLS: tuple[str, ...] = (
    "/index.html",
    "/favicon.ico",
    "/apple-touch-icon.png",
    "/icon-192.png",
    "/icon-512.png",
    "/tma.html",
    "/assets/flightdeck-tma.js",
    "/assets/flightdeck-tma-app.js",
    "/assets/vendor/telegram-web-app.js",
    "/assets/flightdeck-tma.css",
    "/assets/brand/spatialops-compass-icon.png",
    "/assets/brand/spatialops-flightdeck-wordmark.png",
    "/assets/flightdeck-lightbox.js",
    "/assets/flightdeck-stages.js",
    "/assets/flightdeck-stage02.js",
    "/assets/flightdeck-branding.js",
    "/assets/flightdeck-branding-ui.js",
    "/assets/flightdeck-branding.css",
    "/pipeline.html",
    "/branding.html",
)

MAX_PRECACHE_URLS = 12
MAX_PRECACHE_RAW_BYTES = 980_000
MAX_PRECACHE_GZ1_BYTES = 290_000


def _extract_precache_urls(sw_source: str, array_name: str = "PRECACHE_URLS") -> list[str]:
    match = re.search(rf"const\s+{re.escape(array_name)}\s*=\s*\[(.*?)\];", sw_source, re.DOTALL)
    assert match is not None, f"{array_name} array not found in sw.js"
    return re.findall(r"['\"]([^'\"]+)['\"]", match.group(1))


def _extract_location_block(nginx_source: str, pattern: str) -> str:
    match = re.search(pattern, nginx_source, re.DOTALL)
    assert match is not None, f"Nginx location block not found for pattern: {pattern}"
    return match.group(1)


def test_sw_js_syntax_and_precache_coverage() -> None:
    assert SW_PATH.is_file(), "Root-scoped Service Worker sw.js must exist"
    sw_src = SW_PATH.read_text(encoding="utf-8")

    node_bin = shutil.which("node")
    if node_bin:
        res = subprocess.run([node_bin, "--check", str(SW_PATH)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"sw.js syntax check failed: {res.stderr or res.stdout}"

    version_match = re.search(r"const\s+CACHE_VERSION\s*=\s*['\"]([^'\"]+)['\"]", sw_src)
    assert version_match is not None
    assert version_match.group(1) not in ("v1", "v2"), (
        "CACHE_VERSION must be bumped past v2 to purge legacy precache"
    )
    assert "CACHE_NAME" in sw_src
    assert "caches.delete" in sw_src
    assert "self.addEventListener('install'" in sw_src
    assert "self.addEventListener('activate'" in sw_src
    assert "self.addEventListener('fetch'" in sw_src

    precache_urls = _extract_precache_urls(sw_src)
    precache_set = set(precache_urls)

    # Strict 12-URL core shell precache with no duplicates
    assert len(precache_urls) == len(precache_set), "PRECACHE_URLS must not contain duplicate entries"
    assert len(precache_urls) == MAX_PRECACHE_URLS, (
        f"PRECACHE_URLS must contain exactly {MAX_PRECACHE_URLS} core shell URLs, found {len(precache_urls)}"
    )
    assert precache_set == set(EXPECTED_CORE_SHELL_PRECACHE), (
        f"PRECACHE_URLS mismatch: extra={precache_set - set(EXPECTED_CORE_SHELL_PRECACHE)}, "
        f"missing={set(EXPECTED_CORE_SHELL_PRECACHE) - precache_set}"
    )

    # Excluded duplicate /index.html, unreferenced wordmark, TMA bundle, and secondary routes/modules
    precache_paths = {urllib.parse.urlsplit(u).path for u in precache_urls}
    for forbidden in FORBIDDEN_PRECACHE_URLS:
        assert forbidden not in precache_set and forbidden not in precache_paths, (
            f"Excluded asset must not be in PRECACHE_URLS: {forbidden}"
        )

    # All 17 local WOFF2 font files remain on disk, but only the preloaded icon font is precached
    disk_woff2 = sorted(
        f"/assets/fonts/{p.name}"
        for p in (DASHBOARD_DIR / "assets" / "fonts").glob("*.woff2")
    )
    assert len(disk_woff2) == 17, f"Expected 17 .woff2 font files on disk, found {len(disk_woff2)}"
    precached_woff2 = [u for u in precache_urls if u.endswith(".woff2")]
    assert precached_woff2 == ["/assets/fonts/font_fd19e771c0.woff2"]

    # Every precached URL must resolve to a real file under stitch_spatialops_flightdeck_dashboard/
    raw_total = 0
    gz1_total = 0
    for url in precache_urls:
        path_only = urllib.parse.urlsplit(url).path
        rel = "index.html" if path_only == "/" else path_only.lstrip("/")
        target = (DASHBOARD_DIR / rel).resolve()
        assert str(target).startswith(str(DASHBOARD_DIR.resolve()))
        assert target.is_file(), f"Precache entry {url!r} does not exist at {target}"
        data = target.read_bytes()
        raw_total += len(data)
        gz1_total += len(gzip.compress(data, compresslevel=1))

    # Strict install-payload byte budget regression check
    assert raw_total <= MAX_PRECACHE_RAW_BYTES, (
        f"PRECACHE_URLS raw payload {raw_total} bytes exceeds budget {MAX_PRECACHE_RAW_BYTES}"
    )
    assert gz1_total <= MAX_PRECACHE_GZ1_BYTES, (
        f"PRECACHE_URLS gzip-1 payload {gz1_total} bytes exceeds budget {MAX_PRECACHE_GZ1_BYTES}"
    )

    # Default offline navigation fallback resolves to precached root shell '/'
    assert "return cache.match('/');" in sw_src
    # Verify /api/ and /healthz bypass
    assert "url.pathname.startsWith('/api/')" in sw_src
    assert "url.pathname === '/healthz'" in sw_src


def test_html_versioned_asset_references_match_sw_precache_urls() -> None:
    """Every HTML reference to a precached asset must match its exact ?v=* entry in sw.js."""
    sw_src = SW_PATH.read_text(encoding="utf-8")
    all_precache = _extract_precache_urls(sw_src, "PRECACHE_URLS") + _extract_precache_urls(
        sw_src, "TMA_PRECACHE_URLS"
    )
    precache_by_path: dict[str, str] = {}
    for entry in all_precache:
        path_only = urllib.parse.urlsplit(entry).path
        assert path_only not in precache_by_path, (
            f"Duplicate precache pathname {path_only!r} in sw.js"
        )
        precache_by_path[path_only] = entry

    html_pages = [
        *sorted(DASHBOARD_DIR.glob("*.html")),
        *sorted(DASHBOARD_DIR.glob("stage_*/code.html")),
    ]
    assert len(html_pages) == 11, f"Expected 11 dashboard HTML pages, found {len(html_pages)}"

    mismatches: list[str] = []
    matched_versioned_refs = 0
    for page in html_pages:
        rel_page = page.relative_to(DASHBOARD_DIR).as_posix()
        refs = re.findall(r'(?:href|src)=["\'](/[^"\'#]+)["\']', page.read_text(encoding="utf-8"))
        for ref in refs:
            path_only = urllib.parse.urlsplit(ref).path
            if path_only == "/" or path_only.endswith(".html"):
                # HTML navigation links (e.g. '/?desktop=1') carry route query params and
                # are resolved by pathname (ignoreSearch: true) in sw.js, not ?v=* asset queries.
                continue
            expected = precache_by_path.get(path_only)
            if expected is None:
                continue
            if ref != expected:
                mismatches.append(f"{rel_page}: html={ref!r} != sw={expected!r}")
            elif "?" in ref:
                matched_versioned_refs += 1

    assert mismatches == [], (
        "HTML asset query strings drifted from sw.js precache entries:\n" + "\n".join(mismatches)
    )
    assert matched_versioned_refs >= 54, (
        f"Expected at least 54 matched versioned precache references across 11 HTML pages, got {matched_versioned_refs}"
    )


class _LocalAssetHTMLParser(HTMLParser):
    """Collect local <script src> and <link rel="stylesheet" href> URLs from an HTML document."""

    def __init__(self) -> None:
        super().__init__()
        self.asset_urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "script":
            src = attr_map.get("src", "").strip()
            if src.startswith("/") and not src.startswith("//"):
                self.asset_urls.append(src)
        elif tag.lower() == "link":
            rel_tokens = attr_map.get("rel", "").lower().split()
            href = attr_map.get("href", "").strip()
            if "stylesheet" in rel_tokens and href.startswith("/") and not href.startswith("//"):
                self.asset_urls.append(href)


def _extract_local_html_scripts_and_stylesheets(html_path: Path) -> list[str]:
    parser = _LocalAssetHTMLParser()
    parser.feed(html_path.read_text(encoding="utf-8"))
    return parser.asset_urls


def _find_missing_html_precache_assets(
    html_pages: tuple[Path, ...],
    all_precache_urls: list[str],
) -> list[str]:
    precache_set = set(all_precache_urls)
    missing: list[str] = []
    for page in html_pages:
        rel_page = page.relative_to(DASHBOARD_DIR).as_posix()
        for url in _extract_local_html_scripts_and_stylesheets(page):
            if url not in precache_set:
                missing.append(f"{rel_page}: {url}")
    return missing


def test_launchpad_and_tma_html_assets_are_in_sw_all_precache_urls() -> None:
    """Every local <script src> and <link rel='stylesheet' href> in index.html and tma.html must be in ALL_PRECACHE_URLS."""
    sw_src = SW_PATH.read_text(encoding="utf-8")
    all_precache_urls = _extract_precache_urls(sw_src, "PRECACHE_URLS") + _extract_precache_urls(
        sw_src, "TMA_PRECACHE_URLS"
    )
    pages = (INDEX_PATH, DASHBOARD_DIR / "tma.html")
    missing = _find_missing_html_precache_assets(pages, all_precache_urls)
    assert missing == [], (
        "Local scripts/stylesheets in Launchpad or TMA HTML are missing from sw.js ALL_PRECACHE_URLS:\n"
        + "\n".join(missing)
    )

    # Confirm the parity check catches omissions if either Launchpad script or a stylesheet is dropped
    for omitted in (
        "/assets/flightdeck-actions.js?v=3",
        "/assets/flightdeck-upload.js?v=3",
        "/assets/flightdeck-tma.css",
    ):
        reduced = [u for u in all_precache_urls if u != omitted]
        detected = _find_missing_html_precache_assets(pages, reduced)
        assert any(omitted in item for item in detected), (
            f"Parity check failed to report omitted asset {omitted!r}"
        )


def test_sw_registered_in_index_html_and_flightdeck_core_js() -> None:
    index_src = INDEX_PATH.read_text(encoding="utf-8")
    core_src = CORE_JS_PATH.read_text(encoding="utf-8")

    for name, src in (("index.html", index_src), ("flightdeck-core.js", core_src)):
        assert "navigator.serviceWorker.register('/sw.js'" in src, f"{name} must register /sw.js"
        assert "scope: '/'" in src, f"{name} must register /sw.js with root scope '/'"

    node_bin = shutil.which("node")
    if node_bin:
        res = subprocess.run([node_bin, "--check", str(CORE_JS_PATH)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"flightdeck-core.js syntax check failed: {res.stderr or res.stdout}"


def _read_expanded_nginx_conf() -> str:
    nginx_raw = NGINX_PATH.read_text(encoding="utf-8")
    sec_snippet = (REPO_ROOT / "nginx-security-headers.conf").read_text(encoding="utf-8")
    html_sec_snippet = (REPO_ROOT / "nginx-security-headers-html.conf").read_text(encoding="utf-8")
    return nginx_raw.replace(
        "include /etc/nginx/snippets/security-headers.conf;", sec_snippet
    ).replace(
        "include /etc/nginx/snippets/security-headers-html.conf;", html_sec_snippet
    )


def test_nginx_html_etag_revalidation_sw_location_and_api_no_store() -> None:
    nginx = _read_expanded_nginx_conf()
    required_sec_headers = (
        "X-Content-Type-Options",
        "Referrer-Policy",
        "X-Frame-Options",
        "Content-Security-Policy",
    )
    required_html_sec_headers = (
        "X-Content-Type-Options",
        "Referrer-Policy",
        "Content-Security-Policy",
    )

    # 1. location = / uses Cache-Control "no-cache" without no-store or expires -1 and HTML security headers
    root_block = _extract_location_block(nginx, r"location\s+=\s+/\s*\{([^}]*)\}")
    assert 'add_header Cache-Control "no-cache";' in root_block
    assert "no-store" not in root_block
    assert "expires -1" not in root_block
    for hdr in required_html_sec_headers:
        assert hdr in root_block
    assert "X-Frame-Options" not in root_block

    # 2. location ~* \.(?:html)$ uses Cache-Control "no-cache" without no-store or expires -1 and HTML security headers
    html_block = _extract_location_block(nginx, r"location\s+~\*\s+\\\.\(\?:html\)\$\s*\{([^}]*)\}")
    assert 'add_header Cache-Control "no-cache";' in html_block
    assert "no-store" not in html_block
    assert "expires -1" not in html_block
    for hdr in required_html_sec_headers:
        assert hdr in html_block
    assert "X-Frame-Options" not in html_block

    # 3. Explicit location = /sw.js with Cache-Control "no-cache" and all 4 security headers
    sw_block = _extract_location_block(nginx, r"location\s+=\s+/sw\.js\s*\{([^}]*)\}")
    assert 'add_header Cache-Control "no-cache";' in sw_block
    assert "no-store" not in sw_block
    assert "try_files /sw.js =404;" in sw_block
    for hdr in required_sec_headers:
        assert hdr in sw_block

    # 4. location /api/ strictly preserves Cache-Control "no-store"
    api_block = _extract_location_block(nginx, r"location\s+/api/\s*\{([^}]*)\}")
    assert 'add_header Cache-Control "no-store";' in api_block


def _extract_csp_for_location(nginx: str, pattern: str) -> str:
    block = _extract_location_block(nginx, pattern)
    match = re.search(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', block)
    assert match is not None, f"CSP not found in block for {pattern}"
    return match.group(1)


def test_playwright_offline_cockpit_reload_and_all_8_stage_navigations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end Playwright test verifying SW registration, offline reload, and all 8 routes offline."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    import db
    from backend import app as flightdeck_app

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    db.init_db()

    nginx = _read_expanded_nginx_conf()
    html_csp = _extract_csp_for_location(nginx, r"location\s+=\s+/\s*\{([^}]*)\}")
    sw_csp = _extract_csp_for_location(nginx, r"location\s+=\s+/sw\.js\s*\{([^}]*)\}")

    class _NginxParityHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def send_json(self, code: int, payload: Any) -> None:
            raw = (
                __import__("json").dumps(payload, indent=2).encode("utf-8")
            )
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return

            if parsed.path == "/healthz":
                body = b'{"status":"ok","service":"spatialops-flightdeck"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            rel = parsed.path.lstrip("/")
            if not rel:
                rel = "index.html"
            candidate = (DASHBOARD_DIR / rel).resolve()
            if candidate.is_dir():
                candidate = candidate / "code.html"
            if not str(candidate).startswith(str(DASHBOARD_DIR.resolve())) or not candidate.is_file():
                self.send_response(404)
                self.end_headers()
                return

            ctype, _ = mimetypes.guess_type(str(candidate))
            if candidate.suffix.lower() == ".woff2":
                ctype = "font/woff2"
            elif candidate.suffix.lower() == ".webmanifest":
                ctype = "application/manifest+json"
            body = candidate.read_bytes()

            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            if parsed.path == "/sw.js":
                self.send_header("Content-Security-Policy", sw_csp)
                self.send_header("Cache-Control", "no-cache")
            elif candidate.suffix.lower() == ".html":
                self.send_header("Content-Security-Policy", html_csp)
                self.send_header("Cache-Control", "no-cache")
            elif parsed.path.startswith("/assets/fonts/") and parsed.path.endswith(".woff2"):
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            else:
                self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _NginxParityHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with playwright_sync.sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {"headless": True, "args": ["--no-sandbox"]}
            chrome_bin = Path("/usr/bin/google-chrome")
            if chrome_bin.exists():
                launch_kwargs["executable_path"] = str(chrome_bin)
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()

            page_errors: list[str] = []
            csp_violations: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: csp_violations.append(msg.text)
                if "content security policy" in msg.text.lower()
                else None,
            )

            # 1. Load consolidated cockpit (/) online and verify headers + SW registration & activation
            resp = page.goto(f"{base_url}/", wait_until="networkidle")
            assert resp is not None and resp.status == 200
            html_cc = resp.headers.get("cache-control", "")
            assert "no-cache" in html_cc and "no-store" not in html_cc

            sw_info = page.evaluate(
                """async () => {
                    const reg = await navigator.serviceWorker.ready;
                    if (reg.active && reg.active.state !== 'activated') {
                        await new Promise((resolve) => {
                            reg.active.addEventListener('statechange', () => {
                                if (reg.active.state === 'activated') resolve();
                            });
                        });
                    }
                    const cacheKeys = await caches.keys();
                    const cache = await caches.open(cacheKeys[0]);
                    const cachedReqs = await cache.keys();
                    return {
                        scope: reg.scope,
                        activeState: reg.active ? reg.active.state : null,
                        scriptURL: reg.active ? reg.active.scriptURL : null,
                        cacheKeys,
                        cachedCount: cachedReqs.length,
                    };
                }"""
            )
            assert sw_info["scope"] == f"{base_url}/"
            assert sw_info["activeState"] == "activated"
            assert sw_info["scriptURL"] == f"{base_url}/sw.js"
            assert "flightdeck-static-v7" in sw_info["cacheKeys"]
            assert 12 <= sw_info["cachedCount"] < 35

            # Visit a secondary stage route online to verify on-demand runtime caching
            stage00_resp = page.goto(
                f"{base_url}/stage_00_intake_router_canonical_json/code.html",
                wait_until="networkidle",
            )
            assert stage00_resp is not None and stage00_resp.status == 200
            page.goto(f"{base_url}/", wait_until="networkidle")

            # Verify /api/health returns Cache-Control: no-store online and is NOT in SW cache
            api_info = page.evaluate(
                """async () => {
                    const r = await fetch('/api/health');
                    const cc = r.headers.get('cache-control') || '';
                    const cached = await caches.match('/api/health');
                    return { status: r.status, cacheControl: cc, cached: Boolean(cached) };
                }"""
            )
            assert api_info["status"] == 200
            assert "no-store" in api_info["cacheControl"]
            assert api_info["cached"] is False

            # 2. Switch browser context to offline mode
            context.set_offline(True)

            # 3. Reload cockpit (/) and /index.html while offline -> must succeed with zero network errors
            reload_resp = page.reload(wait_until="domcontentloaded")
            assert reload_resp is not None and reload_resp.status == 200
            assert "flightdeck" in page.title().lower()
            idx_resp = page.goto(f"{base_url}/index.html", wait_until="domcontentloaded")
            assert idx_resp is not None and idx_resp.status == 200
            assert "flightdeck" in page.title().lower()

            # 4. Verify /api/health fails offline (not served stale from SW cache)
            api_offline_failed = page.evaluate(
                """async () => {
                    try {
                        await fetch('/api/health');
                        return false;
                    } catch (_e) {
                        return true;
                    }
                }"""
            )
            assert api_offline_failed is True

            # 5. Navigate offline across all 8 HTML routes:
            # Visited routes ('/' and stage_00) serve cached 200 HTML; unvisited routes return honest 503 offline screen
            visited_routes = {"/", "/stage_00_intake_router_canonical_json/code.html"}
            for route in ALL_8_HTML_ROUTES:
                nav_resp = page.goto(f"{base_url}{route}", wait_until="domcontentloaded")
                assert nav_resp is not None, f"Offline navigation returned None for {route}"
                if route in visited_routes:
                    assert nav_resp.status == 200, f"Offline navigation failed for {route}: HTTP {nav_resp.status}"
                    body_len = page.evaluate("document.body ? document.body.innerText.trim().length : 0")
                    assert body_len > 50, f"Offline page {route} rendered empty body"
                else:
                    assert nav_resp.status == 503, f"Unvisited route {route} should return 503 offline, got {nav_resp.status}"
                    body_text = page.evaluate("document.body ? document.body.innerText : ''")
                    assert "Page Unavailable Offline" in body_text
                    assert "Retry" in body_text
                    assert page.locator('a[href="/"]').count() >= 1

            assert page_errors == [], f"Unexpected page errors: {page_errors}"
            assert csp_violations == [], f"Unexpected CSP violations: {csp_violations}"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
