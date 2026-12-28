"""Tests for Launchpad onboarding checklist, shared entity starter templates, entity parity, and demo badge."""
from __future__ import annotations

import mimetypes
import re
import sys
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
INDEX_HTML = DASHBOARD_DIR / "index.html"
CORE_JS = DASHBOARD_DIR / "assets" / "flightdeck-core.js"
ACTIONS_JS = DASHBOARD_DIR / "assets" / "flightdeck-actions.js"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

EXPECTED_ENTITIES = [
    "SpatialOps",
    "SLCreations",
    "Defiant Fungi",
    "FieldIT",
    "FieldIT-WhiteLabel",
]


def _extract_select_options(html_snippet: str, select_id: str) -> list[tuple[str, str]]:
    match = re.search(
        rf'<select[^>]*id="{re.escape(select_id)}"[^>]*>(.*?)</select>',
        html_snippet,
        re.DOTALL,
    )
    assert match is not None, f"Could not find <select id='{select_id}'>"
    return re.findall(r'<option value="([^"]+)">([^<]+)</option>', match.group(1))


def test_launchpad_and_modal_entity_selectors_have_exact_parity() -> None:
    index_src = INDEX_HTML.read_text(encoding="utf-8")
    actions_src = ACTIONS_JS.read_text(encoding="utf-8")

    lp_opts = _extract_select_options(index_src, "new-matter-entity")
    modal_opts = _extract_select_options(actions_src, "fd-new-matter-entity")

    assert [v for v, _ in lp_opts] == EXPECTED_ENTITIES
    assert [v for v, _ in modal_opts] == EXPECTED_ENTITIES
    assert lp_opts == modal_opts


def test_shared_starter_template_catalog_covers_all_five_entities() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    assert "const ENTITY_STARTER_TEMPLATES =" in core_src
    for ent in EXPECTED_ENTITIES:
        assert f"'{ent}': [" in core_src, f"Missing starter templates for {ent}"


def _extract_html_csp_from_nginx() -> str:
    for fname in ("nginx-security-headers-html.conf", "nginx.conf"):
        path = REPO_ROOT / fname
        if not path.is_file():
            continue
        nginx = path.read_text(encoding="utf-8")
        matches = re.findall(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', nginx)
        for policy in matches:
            if "base-uri 'self'" in policy:
                return policy
    raise AssertionError("HTML Content-Security-Policy directive not found in nginx configs")


def _start_launchpad_test_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Any, ThreadingHTTPServer, str]:
    import db
    from backend import app as flightdeck_app

    db.reset_init_state()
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

    html_csp = _extract_html_csp_from_nginx()

    class _TestHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return

            rel = parsed.path.lstrip("/") or "index.html"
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
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            if candidate.suffix.lower() == ".html":
                self.send_header("Content-Security-Policy", html_csp)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return db, server, base_url


def test_onboarding_templates_demo_badge_e2e_playwright(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end browser verification of Launchpad onboarding, templates, demo badge, and modal parity."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    db, server, base_url = _start_launchpad_test_server(monkeypatch, tmp_path)

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()

            # 1. Fresh browser lands on Launchpad
            page.goto(f"{base_url}/", wait_until="networkidle")

            # Single Setup & Billing trigger in topbar; no duplicate footer trigger; no archived checkbox
            assert page.locator("#btn-open-onboarding-modal").is_visible()
            assert "Setup & Billing" in (page.locator("#btn-open-onboarding-modal").text_content() or "")
            assert page.locator("#onboarding-restore-btn").count() == 0
            assert page.locator("#launchpad-archived").count() == 0

            # Open modal from topbar -> defaults to Getting Started tab with 4-step unified checklist
            page.locator("#btn-open-onboarding-modal").click()
            page.wait_for_selector("#onboarding-billing-modal:not([hidden])")
            assert page.locator("#tab-getting-started").get_attribute("aria-selected") == "true"
            assert page.locator("#tab-fieldit-billing").get_attribute("aria-selected") == "false"
            assert page.locator("#panel-getting-started").is_visible()
            assert page.locator("#panel-fieldit-billing").is_hidden()
            assert page.locator("#onboarding-steps-list [data-onboarding-step]").count() == 4
            assert page.locator('[data-onboarding-step="entitySelected"] span:last-child').count() == 1

            # Keyboard ArrowRight switches to FieldIT Billing tab, ArrowLeft switches back
            page.locator("#tab-getting-started").focus()
            page.keyboard.press("ArrowRight")
            assert page.locator("#tab-fieldit-billing").get_attribute("aria-selected") == "true"
            assert page.locator("#panel-fieldit-billing").is_visible()
            assert page.locator("#panel-getting-started").is_hidden()
            page.wait_for_selector("#billing-plans-grid [data-plan-code='starter']")
            assert "UNSUBSCRIBED" in (page.locator("#billing-status-pill").text_content() or "")
            assert page.locator("#billing-plans-grid [data-plan-code]").count() == 3

            page.keyboard.press("ArrowLeft")
            assert page.locator("#tab-getting-started").get_attribute("aria-selected") == "true"
            assert page.locator("#panel-getting-started").is_visible()

            # Escape dismisses modal and returns focus to topbar trigger
            page.keyboard.press("Escape")
            assert page.locator("#onboarding-billing-modal").is_hidden()

            # Verify entity options on Launchpad
            lp_values = page.locator("#new-matter-entity option").evaluate_all(
                "els => els.map(e => e.value)"
            )
            assert lp_values == EXPECTED_ENTITIES

            # 2. Switch entity to FieldIT-WhiteLabel and verify starter template chips update
            page.select_option("#new-matter-entity", "FieldIT-WhiteLabel")
            assert page.locator("#launchpad-template-entity").text_content() == "FieldIT-WhiteLabel"
            wl_chips = page.locator("#launchpad-template-chips .fd-template-chip")
            assert wl_chips.count() == 3
            assert "White-Label MSP Dispatch" in (wl_chips.nth(0).text_content() or "")

            # Click starter template chip -> populates brief textarea
            wl_chips.nth(0).click()
            brief_val = page.locator("#new-matter-brief").input_value()
            assert "Partner-branded on-site network" in brief_val
            assert page.locator("#new-matter-iso-btn").get_attribute("data-isolated") == "true"

            # Unsubscribed FieldIT-WhiteLabel matter creation returns 402 -> opens FieldIT Billing tab directly
            page.locator("#btn-new-matter").click()
            page.wait_for_selector("#onboarding-billing-modal:not([hidden])")
            assert page.locator("#tab-fieldit-billing").get_attribute("aria-selected") == "true"
            assert page.locator("#panel-fieldit-billing").is_visible()
            assert page.locator("#panel-getting-started").is_hidden()
            assert page.locator("#billing-feedback-msg").is_visible()
            page.locator("#onboarding-dismiss-btn").click()
            assert page.locator("#onboarding-billing-modal").is_hidden()

            # Also verify an internal template toggles isolation to false
            page.select_option("#new-matter-entity", "SpatialOps")
            page.locator("#launchpad-template-chips .fd-template-chip").nth(1).click()
            assert page.locator("#new-matter-iso-btn").get_attribute("data-isolated") == "false"

            # 3. Verify 3-way lifecycle filter sends archived=0, archived=1, archived=all
            archived_queries: list[str] = []

            def _capture_matters(route: Any) -> None:
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(route.request.url).query)
                archived_queries.append((qs.get("archived") or [""])[0])
                route.continue_()

            page.route("**/api/matters?*", _capture_matters)
            page.locator('#launchpad-lifecycle-filters button[data-lp-archived="1"]').click()
            page.wait_for_timeout(150)
            page.locator('#launchpad-lifecycle-filters button[data-lp-archived="all"]').click()
            page.wait_for_timeout(150)
            page.locator('#launchpad-lifecycle-filters button[data-lp-archived="0"]').click()
            page.wait_for_timeout(150)
            page.unroute("**/api/matters?*", _capture_matters)
            assert archived_queries == ["1", "all", "0"]

            # 4. Simulate 500 error on /api/matters/demo/seed -> inline error in #active-resume-card & re-enabled button
            page.route(
                "**/api/matters/demo/seed",
                lambda route: route.fulfill(
                    status=500,
                    content_type="application/json",
                    body='{"error": "Demo seed backend unavailable"}',
                ),
            )
            page.locator("#btn-load-demo").click()
            page.wait_for_selector("#active-resume-card #demo-action-status:not([hidden])")
            assert "Demo seed backend unavailable" in (
                page.locator("#demo-action-status-text").text_content() or ""
            )
            assert page.locator("#btn-load-demo").is_enabled()
            page.unroute("**/api/matters/demo/seed")

            # Retry succeeds and loads the demo matter
            page.locator("#btn-retry-demo-action").click()
            page.wait_for_selector("#btn-clear-demo:not([hidden])")
            assert page.locator("#demo-action-status").is_hidden()

            # Simulate network failure on /api/matters/demo/clear -> inline error & re-enabled Clear Demo button
            page.route("**/api/matters/demo/clear", lambda route: route.abort("failed"))
            page.locator("#btn-clear-demo").click()
            page.wait_for_selector("#active-resume-card #demo-action-status:not([hidden])")
            assert "Network error" in (page.locator("#demo-action-status-text").text_content() or "")
            assert page.locator("#btn-clear-demo").is_enabled()
            page.unroute("**/api/matters/demo/clear")

            # Retry Clear Demo succeeds
            page.locator("#btn-retry-demo-action").click()
            page.wait_for_selector("#empty-state-actions:not([hidden])")
            assert page.locator("#demo-action-status").is_hidden()

            # 5. Provision an active subscription before creating a real matter under the billing gate
            db.upsert_subscription(
                "internal",
                "fieldit_pro",
                stripe_customer_id="cus_e2e_seed",
                stripe_subscription_id="sub_e2e_seed",
                status="active",
                seat_count=5,
                active_seats=1,
                provisioned=True,
            )

            # Switch back to FieldIT-WhiteLabel and create a real matter
            page.select_option("#new-matter-entity", "FieldIT-WhiteLabel")
            page.locator("#launchpad-template-chips .fd-template-chip").nth(0).click()
            with page.expect_navigation(url=re.compile(r"stage_00_intake_router_canonical_json")):
                page.locator("#btn-new-matter").click()

            # 6. On Stage 00, open in-app + New modal and verify entity parity + template chips
            page.wait_for_selector("#fd-new-matter-btn")
            page.locator("#fd-new-matter-btn").click()
            page.wait_for_selector("#fd-new-matter-modal:not([hidden])")

            modal_values = page.locator("#fd-new-matter-entity option").evaluate_all(
                "els => els.map(e => e.value)"
            )
            assert modal_values == EXPECTED_ENTITIES

            page.select_option("#fd-new-matter-entity", "SLCreations")
            modal_chips = page.locator("#fd-modal-template-chips .fd-template-chip")
            assert modal_chips.count() == 3
            assert "Custom CNC Bracket" in (modal_chips.nth(0).text_content() or "")
            modal_chips.nth(2).click()
            assert "fixture and test jig" in page.locator("#fd-new-matter-brief").input_value()
            assert not page.locator("#fd-new-matter-isolated").is_checked()
            page.locator("#fd-modal-cancel").click()

            # 7. Stripe checkout return URL opens modal directly on FieldIT Billing tab
            page.goto(f"{base_url}/?checkout=canceled", wait_until="networkidle")
            page.wait_for_selector("#onboarding-billing-modal:not([hidden])")
            assert page.locator("#tab-fieldit-billing").get_attribute("aria-selected") == "true"
            assert page.locator("#panel-fieldit-billing").is_visible()
            assert page.locator("#panel-getting-started").is_hidden()

            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_launchpad_mobile_overflow_menu_clickable_above_main_playwright(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify #lp-more-menu paints above main#main-content and stays clickable on 320px and 390px viewports."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    _, server, base_url = _start_launchpad_test_server(monkeypatch, tmp_path)
    expected_item_ids = [
        "btn-open-onboarding-modal",
        "nav-brand-studio-link",
        "fd-tma-link",
        "fd-hud-link",
    ]

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for width, height in ((320, 568), (390, 844)):
                    context = browser.new_context(viewport={"width": width, "height": height})
                    page = context.new_page()
                    try:
                        page.goto(f"{base_url}/index.html", wait_until="load")
                        page.wait_for_selector("#lp-more-menu-btn")
                        page.wait_for_selector("#lp-more-menu button#btn-open-onboarding-modal", state="attached")

                        page.locator("#lp-more-menu-btn").click()
                        page.wait_for_selector("#lp-more-menu:not([hidden])")

                        hit_results = page.evaluate(
                            """() => {
                                const menu = document.getElementById('lp-more-menu');
                                const main = document.getElementById('main-content');
                                const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
                                return items.map((item) => {
                                    const rect = item.getBoundingClientRect();
                                    const cx = rect.left + rect.width / 2;
                                    const cy = rect.top + rect.height / 2;
                                    const stack = document.elementsFromPoint(cx, cy);
                                    const topEl = stack[0] || null;
                                    return {
                                        id: item.id,
                                        width: rect.width,
                                        height: rect.height,
                                        topTag: topEl ? topEl.tagName.toLowerCase() : null,
                                        topId: topEl ? (topEl.id || null) : null,
                                        hitsItem: Boolean(topEl && item.contains(topEl)),
                                        interceptedByMain: Boolean(topEl && main && main.contains(topEl)),
                                    };
                                });
                            }"""
                        )

                        assert [r["id"] for r in hit_results] == expected_item_ids, (
                            f"Unexpected #lp-more-menu items at {width}x{height}: {hit_results}"
                        )
                        for res in hit_results:
                            assert res["width"] > 0 and res["height"] > 0, (
                                f"Menu item {res['id']} has empty box at {width}x{height}: {res}"
                            )
                            assert not res["interceptedByMain"], (
                                f"Menu item {res['id']} intercepted by main#main-content at {width}x{height}: {res}"
                            )
                            assert res["hitsItem"], (
                                f"Menu item {res['id']} not topmost at elementsFromPoint ({width}x{height}): {res}"
                            )

                        # Real Playwright click (no force=True) must open #onboarding-billing-modal without interception
                        page.locator("#lp-more-menu button#btn-open-onboarding-modal").click(timeout=5000)
                        page.wait_for_selector("#onboarding-billing-modal:not([hidden])")
                        assert page.locator("#onboarding-billing-modal").is_visible()
                    finally:
                        context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
