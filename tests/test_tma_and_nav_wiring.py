"""End-to-end tests for Telegram Mini App (tma.html), Telegram initData auth, and window-to-window navigation."""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))


def _sign_telegram_init_data(bot_token: str, fields: dict[str, str]) -> str:
    data_check_string = "\n".join(
        f"{k}={fields[k]}" for k in sorted(fields.keys()) if k != "hash"
    )
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    digest = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    params = dict(fields)
    params["hash"] = digest
    return urllib.parse.urlencode(params)


def _start_test_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[ThreadingHTTPServer, str]:
    import db
    from backend import app as flightdeck_app

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()

    class _StaticAndApiHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return

            if parsed.path in ("/", "/index.html"):
                rel = "index.html"
            elif parsed.path in ("/tma", "/tma/", "/tma.html"):
                rel = "tma.html"
            else:
                rel = parsed.path.lstrip("/")

            candidate = (DASHBOARD_DIR / rel).resolve()
            if candidate.is_dir():
                candidate = candidate / "code.html"
            if not str(candidate).startswith(str(DASHBOARD_DIR.resolve())) or not candidate.is_file():
                self.send_response(404)
                self.end_headers()
                return

            ctype, _ = mimetypes.guess_type(str(candidate))
            body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticAndApiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_tma_routes_serve_valid_html_and_expected_buttons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    server, base_url = _start_test_server(monkeypatch, tmp_path)
    try:
        for route in ("/tma", "/tma.html"):
            with urllib.request.urlopen(f"{base_url}{route}", timeout=5) as resp:
                assert resp.status == 200
                html = resp.read().decode("utf-8")
            assert "<!DOCTYPE html>" in html
            assert "https://telegram.org/js/telegram-web-app.js" in html
            assert "/assets/flightdeck-tma-app.js" in html
            assert "/assets/flightdeck-tma.css" in html
            for expected_id in (
                'id="tma-btn-new-matter"',
                'id="tma-btn-fieldit-wo"',
                'id="tma-btn-health"',
                'id="tma-btn-open-desktop"',
                'id="tma-stage-stepper"',
                'id="tma-btn-prev-stage"',
                'id="tma-btn-next-stage"',
                'id="tma-btn-reinject"',
                'id="tma-btn-submit-intake"',
                'id="tma-btn-run-diag"',
            ):
                assert expected_id in html, f"{route} missing {expected_id}"
    finally:
        server.shutdown()
        server.server_close()


def test_telegram_init_data_authenticates_health_and_matters_http(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bot_token = "987654:TEST-TMA-BOT-TOKEN-XYZ"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535,424242")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")

    server, base_url = _start_test_server(monkeypatch, tmp_path)
    now = int(time.time())
    valid_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "ElJefe", "username": "eljefe"}),
            "auth_date": str(now),
        },
    )
    expired_init = _sign_telegram_init_data(
        bot_token,
        {
            "user": json.dumps({"id": 7935209535}),
            "auth_date": str(now - 7200),
        },
    )
    invalid_init = valid_init[:-1] + ("0" if valid_init[-1] != "0" else "1")

    try:
        # Valid initData -> /api/health & /api/matters succeed
        for api_path in ("/api/health", "/api/matters"):
            req = urllib.request.Request(
                f"{base_url}{api_path}",
                headers={"X-Telegram-Init-Data": valid_init},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                body = json.loads(resp.read().decode("utf-8"))
                assert isinstance(body, (dict, list))

        # Invalid & expired initData -> rejected with 401 on /api/matters
        for bad_hdr in (invalid_init, expired_init):
            req = urllib.request.Request(
                f"{base_url}/api/matters",
                headers={"X-Telegram-Init-Data": bad_hdr},
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req, timeout=5)
            assert exc_info.value.code == 401
    finally:
        server.shutdown()
        server.server_close()


def test_all_html_pages_internal_links_and_tma_compatibility() -> None:
    html_pages = [
        DASHBOARD_DIR / "index.html",
        DASHBOARD_DIR / "branding.html",
        DASHBOARD_DIR / "tma.html",
        *sorted(DASHBOARD_DIR.glob("stage_*/code.html")),
    ]
    assert len(html_pages) == 10

    for page in html_pages:
        rel = page.relative_to(REPO_ROOT)
        src = page.read_text(encoding="utf-8")
        assert "viewport-fit=cover" in src, f"{rel} missing viewport-fit=cover"
        if page.name == "tma.html":
            assert "telegram-web-app.js" in src, f"{rel} missing Telegram WebApp SDK"
        else:
            assert "telegram-web-app.js" not in src, (
                f"{rel} must not load synchronous telegram-web-app.js"
            )
        assert "/assets/flightdeck-tma.js" in src, f"{rel} missing flightdeck-tma.js bridge"

        # Every local href/src attribute must resolve to an existing file or valid route
        refs = re.findall(r'(?:href|src)=["\'](/[^"\'#?]*)', src)
        for ref in refs:
            if ref in ("/", "/tma") or ref.startswith("/api/"):
                continue
            target = (DASHBOARD_DIR / ref.lstrip("/")).resolve()
            if target.is_dir():
                target = target / "code.html"
            assert target.is_file(), f"{rel} references missing asset/page {ref!r}"

    # Verify zero unauthenticated direct fetch('/api/...') in new/updated JS modules
    direct_fetch_re = re.compile(r"(?<![A-Za-z0-9_])fetch\(\s*['\"]/api/")
    for fname in ("flightdeck-tma-app.js", "flightdeck-branding-ui.js"):
        js_src = (ASSETS_DIR / fname).read_text(encoding="utf-8")
        assert not direct_fetch_re.findall(js_src), f"{fname} contains unauthenticated direct fetch('/api/...')"


def test_playwright_full_window_flow_and_mobile_tma(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")

    bot_token = "987654:PLAYWRIGHT-TMA-TOKEN"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535")

    server, base_url = _start_test_server(monkeypatch, tmp_path)
    seed_mid = "MAT-20261226-001"
    now = int(time.time())
    signed_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "Operator", "username": "spatialops"}),
            "auth_date": str(now),
        },
    )

    try:
        # Seed a canonical matter
        req = urllib.request.Request(
            f"{base_url}/api/matters",
            data=json.dumps({
                "matter_id": seed_mid,
                "nickname": "ESP32 Telemetry Rig",
                "entity": "SpatialOps",
                "isolated": True,
                "selectedStage": "00",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Tenant-Id": "internal"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 201

        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # 1. Desktop full window-to-window flow preserving ?matter=
                ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                page = ctx.new_page()
                page_errors: list[str] = []
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                # Intercept external telegram.org SDK to return vendored local copy in offline sandbox
                vendored_sdk = (ASSETS_DIR / "vendor" / "telegram-web-app.js").read_text(encoding="utf-8")
                page.route(
                    "https://telegram.org/js/telegram-web-app.js",
                    lambda route: route.fulfill(status=200, content_type="application/javascript", body=vendored_sdk),
                )

                flow_urls = [
                    f"/?matter={seed_mid}",
                    f"/stage_00_intake_router_canonical_json/code.html?matter={seed_mid}",
                    f"/stage_01_build_solution_planner_01b/code.html?matter={seed_mid}",
                    f"/stage_02_build_doc_executor_02b/code.html?matter={seed_mid}",
                    f"/stage_02c_pre_compile_qa_colab_status/code.html?matter={seed_mid}",
                    f"/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1&matter={seed_mid}",
                    f"/stage_04_drive_catalog_architect/code.html?matter={seed_mid}",
                    f"/stage_05_self_improvement_architect/code.html?matter={seed_mid}",
                    f"/branding.html?matter={seed_mid}",
                    f"/tma.html?matter={seed_mid}",
                ]
                for rel_url in flow_urls:
                    resp = page.goto(f"{base_url}{rel_url}", wait_until="domcontentloaded")
                    assert resp is not None and resp.status == 200
                    page.wait_for_timeout(150)
                    if "/stage_" in rel_url:
                        prev_href = page.locator("#fd-stage-prev-link").get_attribute("href") or ""
                        next_href = page.locator("#fd-stage-next-link").get_attribute("href") or ""
                        hub_href = page.locator("#fd-stage-hub-link").get_attribute("href") or ""
                        assert seed_mid in prev_href, f"{rel_url} prev link lost matter ID: {prev_href}"
                        assert seed_mid in next_href, f"{rel_url} next link lost matter ID: {next_href}"
                        assert seed_mid in hub_href, f"{rel_url} hub link lost matter ID: {hub_href}"

                assert not page_errors, f"Desktop flow page errors: {page_errors}"
                ctx.close()

                # 2. Mobile 390x844 TMA verification with mocked window.Telegram.WebApp
                mob_ctx = browser.new_context(viewport={"width": 390, "height": 844})
                mob_page = mob_ctx.new_page()
                mob_errors: list[str] = []
                mob_page.on("pageerror", lambda e: mob_errors.append(str(e)))
                mob_page.route(
                    "https://telegram.org/js/telegram-web-app.js",
                    lambda route: route.fulfill(status=200, content_type="application/javascript", body="/* mocked */"),
                )
                mob_page.add_init_script(f"""
                    window.__tmaCalls = [];
                    window.Telegram = {{
                      WebApp: {{
                        initData: {json.dumps(signed_init)},
                        initDataUnsafe: {{ user: {{ id: 7935209535, first_name: 'Operator', username: 'spatialops' }} }},
                        platform: 'ios',
                        colorScheme: 'dark',
                        viewportHeight: 844,
                        viewportStableHeight: 844,
                        themeParams: {{
                          bg_color: '#0B0A10',
                          secondary_bg_color: '#111624',
                          text_color: '#F8FAFC',
                          hint_color: '#94A3B8',
                          button_color: '#00F2FF',
                          button_text_color: '#0B0A10'
                        }},
                        ready: () => window.__tmaCalls.push('ready'),
                        expand: () => window.__tmaCalls.push('expand'),
                        setHeaderColor: () => {{}},
                        setBackgroundColor: () => {{}},
                        setBottomBarColor: () => {{}},
                        onEvent: () => {{}},
                        HapticFeedback: {{ impactOccurred: (s) => window.__tmaCalls.push('haptic:' + s) }},
                        BackButton: {{ show: () => {{}}, hide: () => {{}}, onClick: () => {{}}, offClick: () => {{}} }},
                        MainButton: {{ setText: () => {{}}, show: () => {{}}, hide: () => {{}}, onClick: () => {{}} }}
                      }}
                    }};
                """)

                mob_page.goto(f"{base_url}/tma.html?matter={seed_mid}", wait_until="networkidle")
                calls = mob_page.evaluate("window.__tmaCalls")
                assert "ready" in calls and "expand" in calls
                assert mob_page.locator("#tma-mode-pill-text").text_content() == "TELEGRAM TMA"
                assert mob_page.locator("#tma-btn-new-matter").is_visible()
                assert mob_page.locator("#tma-btn-fieldit-wo").is_visible()
                assert mob_page.locator("#tma-btn-health").is_visible()
                assert mob_page.locator("#tma-btn-open-desktop").is_visible()

                # Navigate to Pipeline view & click Next Stage
                mob_page.locator(".tma-tab[data-view='pipeline']").click()
                mob_page.wait_for_timeout(150)
                assert mob_page.locator("#tma-stage-stepper button").count() == 8
                mob_page.locator("#tma-btn-next-stage").click()
                mob_page.wait_for_timeout(100)

                # Navigate to Intake view & create a FieldIT White-Label matter
                mob_page.locator(".tma-tab[data-view='intake']").click()
                mob_page.wait_for_timeout(150)
                mob_page.locator(".tma-entity-btn[data-entity='FieldIT-WhiteLabel']").click()
                assert mob_page.locator("#tma-intake-iso-badge").text_content() == "CLIENT-ISOLATED"
                assert mob_page.locator("#tma-btn-toggle-isolation").is_disabled()
                mob_page.fill("#tma-intake-title", "FieldIT Site Survey")
                mob_page.fill("#tma-intake-scope", "Install PoE switch and rack patch panel")
                mob_page.locator("#tma-btn-submit-intake").click()
                mob_page.wait_for_timeout(400)

                # Navigate to Status view & verify authenticated Diagnostics
                mob_page.locator(".tma-tab[data-view='status']").click()
                mob_page.wait_for_timeout(300)
                assert "OK" in (mob_page.locator("#tma-diag-api").text_content() or "")
                assert "telegram_init_data" in (mob_page.locator("#tma-diag-auth").text_content() or "")
                assert not mob_errors, f"Mobile TMA page errors: {mob_errors}"
                mob_ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
