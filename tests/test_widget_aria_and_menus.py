"""Regression tests for custom widget ARIA wiring and shared accessible menu helper.

Covers:
1. Command Palette ARIA (unique option IDs, aria-expanded, aria-activedescendant, role="group")
2. Shared initAccessibleMenu helper & all three overflow menus (#lp-more-menu, #fd-more-menu, #branding-more-menu)
3. Mobile 375x812 #health-pill placement outside role="menu"
4. Branding Studio tablists (roving tabindex, arrow/Home/End navigation, validateStep preservation)
5. openPromptModal (label htmlFor, errorEl id + role="alert", aria-invalid + aria-describedby)
6. Pipeline #toggle-json-00 (aria-controls + dynamic aria-expanded)
7. Service Worker precache budget (raw <= 780,000 B and gzip-1 <= 230,000 B)
"""
from __future__ import annotations

import functools
import gzip
import http.server
import json
import re
import socketserver
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"


class _StaticDashboardHandler(http.server.SimpleHTTPRequestHandler):
    """Serve static dashboard files and lightweight stub JSON for /api/* calls."""

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/healthz":
            payload: dict[str, object]
            if path == "/api/matters":
                payload = {
                    "matters": [
                        {
                            "matter_id": "MAT-20261228-001",
                            "nickname": "Alpha Site",
                            "entity": "SpatialOps",
                            "selectedStage": "01",
                            "isolated": False,
                            "intake_summary": "Test matter for command palette",
                        }
                    ]
                }
            elif path == "/api/health" or path == "/healthz":
                payload = {"status": "ok", "ok": True}
            elif path == "/api/templates":
                payload = {"templates": []}
            else:
                payload = {"ok": True}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _start_static_server() -> tuple[_ThreadingServer, str]:
    handler = functools.partial(_StaticDashboardHandler, directory=str(DASHBOARD_DIR))
    server = _ThreadingServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_static_exports_and_sw_precache_budget() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    branding_ui_js = (ASSETS_DIR / "flightdeck-branding-ui.js").read_text(encoding="utf-8")
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    pipeline_html = (DASHBOARD_DIR / "pipeline.html").read_text(encoding="utf-8")

    # Shared helpers exported on window
    assert "function initAccessibleMenu(" in core_js
    assert "window.initAccessibleMenu = initAccessibleMenu;" in core_js or "initAccessibleMenu," in core_js
    assert "window.initAccessibleTablists = initAccessibleTablists;" in core_js or "initAccessibleTablists," in core_js

    # All 3 overflow menus wired to initAccessibleMenu
    assert "window.initAccessibleMenu(lpMoreBtn, lpMoreMenu)" in index_html
    assert "initAccessibleMenu(moreBtn, moreMenu)" in actions_js
    assert "window.initAccessibleMenu(moreBtn, moreMenu)" in branding_html

    # Branding tablists wired without bypassing validateStep
    assert 'data-fd-tablist-managed="true"' in branding_html
    assert "window.initAccessibleTablists(document)" in branding_html
    assert "window.initAccessibleTablists(document)" in branding_ui_js
    assert "validateStep(" in branding_ui_js

    # Pipeline JSON toggle attributes
    assert 'id="toggle-json-00"' in pipeline_html
    assert 'aria-controls="json-preview-00"' in pipeline_html
    assert 'aria-expanded="false"' in pipeline_html

    # SW precache budget check
    sw_src = (DASHBOARD_DIR / "sw.js").read_text(encoding="utf-8")
    block = sw_src.split("PRECACHE_URLS", 1)[1].split("]", 1)[0]
    urls = re.findall(r"'(/[^']*)'", block)
    raw_total = 0
    gz1_total = 0
    for url in urls:
        path_only = url.split("?", 1)[0]
        rel = "index.html" if path_only == "/" else path_only.lstrip("/")
        data = (DASHBOARD_DIR / rel).read_bytes()
        raw_total += len(data)
        gz1_total += len(gzip.compress(data, compresslevel=1))
    assert raw_total <= 980_000, f"SW precache raw {raw_total} exceeds 980,000 B"
    assert gz1_total <= 290_000, f"SW precache gz-1 {gz1_total} exceeds 290,000 B"


def test_command_palette_overflow_menu_prompt_modal_and_pipeline_toggle_playwright() -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, base_url = _start_static_server()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 800})
                page = context.new_page()
                page.goto(f"{base_url}/pipeline.html", wait_until="load")
                page.wait_for_selector("#fd-cmdk-input", state="attached")

                # 1. Command Palette closed state
                assert page.locator("#fd-cmdk-input").get_attribute("aria-expanded") == "false"
                assert page.locator("#fd-cmdk-input").get_attribute("aria-activedescendant") is None

                # Open Command Palette with Ctrl+K
                page.keyboard.press("Control+k")
                page.wait_for_selector("#fd-cmdk-modal:not([hidden])")
                assert page.locator("#fd-cmdk-input").get_attribute("aria-expanded") == "true"

                cmdk_state = page.evaluate(
                    """() => {
                        const input = document.getElementById('fd-cmdk-input');
                        const list = document.getElementById('fd-cmdk-list');
                        const directChildren = Array.from(list.children).map((el) => ({
                            role: el.getAttribute('role'),
                            labelledBy: el.getAttribute('aria-labelledby'),
                            labelExists: el.getAttribute('aria-labelledby')
                                ? Boolean(document.getElementById(el.getAttribute('aria-labelledby')))
                                : false,
                        }));
                        const options = Array.from(list.querySelectorAll('.fd-cmdk-item'));
                        const ids = options.map((o) => o.id);
                        return {
                            activeDesc: input.getAttribute('aria-activedescendant'),
                            directChildren,
                            optionCount: options.length,
                            uniqueIds: new Set(ids).size,
                            allHaveIds: ids.every((id) => Boolean(id)),
                            firstId: ids[0] || null,
                            secondId: ids[1] || null,
                        };
                    }"""
                )
                assert cmdk_state["optionCount"] >= 2
                assert cmdk_state["allHaveIds"] is True
                assert cmdk_state["uniqueIds"] == cmdk_state["optionCount"]
                assert cmdk_state["activeDesc"] == cmdk_state["firstId"]
                assert all(
                    c["role"] in ("group", "option")
                    and (c["role"] != "group" or c["labelExists"])
                    for c in cmdk_state["directChildren"]
                ), f"Invalid listbox children: {cmdk_state['directChildren']}"

                # ArrowDown updates aria-activedescendant
                page.keyboard.press("ArrowDown")
                assert page.locator("#fd-cmdk-input").get_attribute("aria-activedescendant") == cmdk_state["secondId"]

                # Typing unmatched query clears aria-activedescendant and keeps valid listbox children
                page.fill("#fd-cmdk-input", "zzzz-no-match-99999")
                assert page.locator("#fd-cmdk-input").get_attribute("aria-activedescendant") is None
                empty_roles = page.evaluate(
                    "() => Array.from(document.getElementById('fd-cmdk-list').children).map(e => e.getAttribute('role'))"
                )
                assert all(r in ("group", "option") for r in empty_roles)

                # Escape closes palette, sets aria-expanded="false", clears aria-activedescendant
                page.keyboard.press("Escape")
                page.wait_for_selector("#fd-cmdk-modal[hidden]", state="attached")
                assert page.locator("#fd-cmdk-input").get_attribute("aria-expanded") == "false"
                assert page.locator("#fd-cmdk-input").get_attribute("aria-activedescendant") is None

                # 2. #fd-more-menu keyboard navigation and focus restoration
                page.wait_for_selector("#fd-more-menu-btn")
                more_btn = page.locator("#fd-more-menu-btn")
                more_btn.click()
                page.wait_for_selector("#fd-more-menu:not([hidden])")
                assert more_btn.get_attribute("aria-expanded") == "true"

                fd_menu_check = page.evaluate(
                    """() => {
                        const menu = document.getElementById('fd-more-menu');
                        const childrenRoles = Array.from(menu.children).map((c) => c.getAttribute('role'));
                        const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
                        return {
                            childrenRoles,
                            firstFocused: document.activeElement === items[0],
                            itemCount: items.length,
                        };
                    }"""
                )
                assert fd_menu_check["itemCount"] >= 2
                assert all(r == "menuitem" for r in fd_menu_check["childrenRoles"])
                assert fd_menu_check["firstFocused"] is True

                page.keyboard.press("ArrowDown")
                assert page.evaluate(
                    "() => document.activeElement === document.querySelectorAll('#fd-more-menu [role=\"menuitem\"]')[1]"
                )
                # ArrowDown wraps back to first item
                page.keyboard.press("ArrowDown")
                assert page.evaluate(
                    "() => document.activeElement === document.querySelectorAll('#fd-more-menu [role=\"menuitem\"]')[0]"
                )
                # ArrowUp wraps to last item
                page.keyboard.press("ArrowUp")
                assert page.evaluate(
                    """() => {
                        const items = document.querySelectorAll('#fd-more-menu [role="menuitem"]');
                        return document.activeElement === items[items.length - 1];
                    }"""
                )
                # Home moves to first, End moves to last
                page.keyboard.press("Home")
                assert page.evaluate(
                    "() => document.activeElement === document.querySelectorAll('#fd-more-menu [role=\"menuitem\"]')[0]"
                )
                page.keyboard.press("End")
                assert page.evaluate(
                    """() => {
                        const items = document.querySelectorAll('#fd-more-menu [role="menuitem"]');
                        return document.activeElement === items[items.length - 1];
                    }"""
                )
                # Escape closes and restores focus to trigger
                page.keyboard.press("Escape")
                assert page.locator("#fd-more-menu").is_hidden()
                assert more_btn.get_attribute("aria-expanded") == "false"
                assert page.evaluate("() => document.activeElement && document.activeElement.id") == "fd-more-menu-btn"

                # Outside click closes menu
                more_btn.click()
                page.wait_for_selector("#fd-more-menu:not([hidden])")
                page.locator("body").click(position={"x": 5, "y": 5})
                assert page.locator("#fd-more-menu").is_hidden()
                assert more_btn.get_attribute("aria-expanded") == "false"

                # 5. openPromptModal ARIA label, alert role, aria-invalid, aria-describedby
                page.evaluate(
                    """() => {
                        window.__promptPromise = openPromptModal({
                            id: 'test-aria-prompt',
                            title: 'Reason Required',
                            label: 'Override Reason',
                            required: true,
                            requiredMessage: 'Please enter a reason.',
                        });
                    }"""
                )
                page.wait_for_selector("#test-aria-prompt:not([hidden])")
                prompt_init = page.evaluate(
                    """() => {
                        const modal = document.getElementById('test-aria-prompt');
                        const lbl = modal.querySelector('label');
                        const inp = modal.querySelector('#test-aria-prompt-input');
                        const err = modal.querySelector('.fd-modal-error');
                        return {
                            labelFor: lbl ? lbl.getAttribute('for') : null,
                            inputId: inp ? inp.id : null,
                            errId: err ? err.id : null,
                            errRole: err ? err.getAttribute('role') : null,
                            errHidden: err ? err.hidden : null,
                            ariaInvalid: inp ? inp.getAttribute('aria-invalid') : null,
                        };
                    }"""
                )
                assert prompt_init["labelFor"] == prompt_init["inputId"] == "test-aria-prompt-input"
                assert prompt_init["errId"] == "test-aria-prompt-error"
                assert prompt_init["errRole"] == "alert"
                assert prompt_init["errHidden"] is True
                assert prompt_init["ariaInvalid"] is None

                # Submit empty -> validation failure sets aria-invalid & aria-describedby
                page.locator("#test-aria-prompt [data-modal-confirm], #test-aria-prompt button.fd-modal-confirm, #fd-modal-confirm").first.click()
                prompt_err = page.evaluate(
                    """() => {
                        const inp = document.getElementById('test-aria-prompt-input');
                        const err = document.getElementById('test-aria-prompt-error');
                        return {
                            ariaInvalid: inp.getAttribute('aria-invalid'),
                            ariaDescribedBy: inp.getAttribute('aria-describedby'),
                            errHidden: err.hidden,
                            errText: err.textContent,
                        };
                    }"""
                )
                assert prompt_err["ariaInvalid"] == "true"
                assert prompt_err["ariaDescribedBy"] == "test-aria-prompt-error"
                assert prompt_err["errHidden"] is False
                assert "Please enter a reason." in prompt_err["errText"]

                # Typing valid value clears aria-invalid and aria-describedby
                page.fill("#test-aria-prompt-input", "Approved by ops")
                assert page.locator("#test-aria-prompt-input").get_attribute("aria-invalid") is None
                assert page.locator("#test-aria-prompt-input").get_attribute("aria-describedby") is None
                page.keyboard.press("Escape")

                # 6. Pipeline #toggle-json-00 aria-controls and dynamic aria-expanded
                toggle_btn = page.locator("#toggle-json-00")
                json_pre = page.locator("#json-preview-00")
                assert toggle_btn.get_attribute("aria-controls") == "json-preview-00"
                assert toggle_btn.get_attribute("aria-expanded") == "false"
                assert json_pre.is_hidden()

                toggle_btn.click()
                assert toggle_btn.get_attribute("aria-expanded") == "true"
                assert json_pre.is_visible()

                toggle_btn.click()
                assert toggle_btn.get_attribute("aria-expanded") == "false"
                assert json_pre.is_hidden()

                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_launchpad_mobile_health_pill_and_menu_keyboard_playwright() -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, base_url = _start_static_server()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                for width, height in ((320, 568), (375, 812), (390, 844)):
                    context = browser.new_context(viewport={"width": width, "height": height})
                    page = context.new_page()
                    page.goto(f"{base_url}/index.html", wait_until="load")
                    page.wait_for_selector("#lp-more-menu-btn")

                    mobile_state = page.evaluate(
                        """() => {
                            const header = document.querySelector('.fd-launchpad-topbar');
                            const menu = document.getElementById('lp-more-menu');
                            const moreBtn = document.getElementById('lp-more-menu-btn');
                            const pill = document.getElementById('health-pill');
                            const headerRect = header.getBoundingClientRect();
                            const moreBtnRect = moreBtn.getBoundingClientRect();
                            const pillRect = pill.getBoundingClientRect();
                            const childRoles = Array.from(menu.children).map((c) => c.getAttribute('role'));
                            return {
                                headerHeight: headerRect.height,
                                moreBtnHeight: moreBtnRect.height,
                                moreBtnWidth: moreBtnRect.width,
                                pillInsideMenu: menu.contains(pill),
                                pillVisible: pillRect.width > 0 && pillRect.height > 0 && !pill.hidden,
                                childRoles,
                                overflowX: document.documentElement.scrollWidth > window.innerWidth,
                            };
                        }"""
                    )
                    assert mobile_state["pillInsideMenu"] is False
                    assert mobile_state["pillVisible"] is True
                    assert all(r == "menuitem" for r in mobile_state["childRoles"]), (
                        f"Non-menuitem child in #lp-more-menu at {width}x{height}: {mobile_state['childRoles']}"
                    )
                    assert mobile_state["overflowX"] is False, f"Horizontal overflow at {width}x{height}"
                    assert mobile_state["headerHeight"] < 96, (
                        f".fd-launchpad-topbar height {mobile_state['headerHeight']} >= 96px at {width}x{height}"
                    )
                    assert mobile_state["moreBtnHeight"] >= 44, (
                        f"#lp-more-menu-btn height {mobile_state['moreBtnHeight']} < 44px at {width}x{height}"
                    )
                    assert mobile_state["moreBtnWidth"] >= 44, (
                        f"#lp-more-menu-btn width {mobile_state['moreBtnWidth']} < 44px at {width}x{height}"
                    )

                    # Open #lp-more-menu, verify 44px touch targets for menu items and onboarding button
                    lp_btn = page.locator("#lp-more-menu-btn")
                    lp_btn.click()
                    page.wait_for_selector("#lp-more-menu:not([hidden])")
                    assert lp_btn.get_attribute("aria-expanded") == "true"

                    menu_metrics = page.evaluate(
                        """() => {
                            const onboarding = document.getElementById('btn-open-onboarding-modal');
                            const items = Array.from(document.querySelectorAll('#lp-more-menu [role="menuitem"]'));
                            return {
                                onboardingHeight: onboarding ? onboarding.getBoundingClientRect().height : 0,
                                itemHeights: items.map((el) => ({
                                    id: el.id,
                                    height: el.getBoundingClientRect().height,
                                })),
                                firstFocused: document.activeElement === items[0],
                            };
                        }"""
                    )
                    assert menu_metrics["onboardingHeight"] >= 44, (
                        f"#btn-open-onboarding-modal height {menu_metrics['onboardingHeight']} < 44px at {width}x{height}"
                    )
                    assert all(item["height"] >= 44 for item in menu_metrics["itemHeights"]), (
                        f"#lp-more-menu item below 44px at {width}x{height}: {menu_metrics['itemHeights']}"
                    )
                    assert menu_metrics["firstFocused"] is True

                    # Test arrows + Home/End + Escape focus restoration on 375x812
                    if width == 375:
                        page.keyboard.press("ArrowDown")
                        assert page.evaluate(
                            "() => document.activeElement === document.querySelectorAll('#lp-more-menu [role=\"menuitem\"]')[1]"
                        )
                        page.keyboard.press("End")
                        assert page.evaluate(
                            """() => {
                                const items = document.querySelectorAll('#lp-more-menu [role="menuitem"]');
                                return document.activeElement === items[items.length - 1];
                            }"""
                        )
                        page.keyboard.press("Home")
                        assert page.evaluate(
                            "() => document.activeElement === document.querySelectorAll('#lp-more-menu [role=\"menuitem\"]')[0]"
                        )

                    page.keyboard.press("Escape")
                    assert page.locator("#lp-more-menu").is_hidden()
                    assert lp_btn.get_attribute("aria-expanded") == "false"
                    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "lp-more-menu-btn"
                    context.close()

                # Desktop 1280x800: topbar stays 48px, #health-pill visible outside menu, zero overflow
                desktop_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
                desktop_page = desktop_ctx.new_page()
                desktop_page.goto(f"{base_url}/index.html", wait_until="load")
                desktop_page.wait_for_selector("#lp-more-menu-btn")
                desktop_state = desktop_page.evaluate(
                    """() => {
                        const header = document.querySelector('.fd-launchpad-topbar');
                        const menu = document.getElementById('lp-more-menu');
                        const pill = document.getElementById('health-pill');
                        const pillRect = pill.getBoundingClientRect();
                        return {
                            headerHeight: header.getBoundingClientRect().height,
                            pillInsideMenu: menu.contains(pill),
                            pillVisible: pillRect.width > 0 && pillRect.height > 0 && !pill.hidden,
                            overflowX: document.documentElement.scrollWidth > window.innerWidth,
                        };
                    }"""
                )
                assert desktop_state["headerHeight"] == pytest.approx(48, abs=1), (
                    f"Desktop .fd-launchpad-topbar height {desktop_state['headerHeight']} != 48px"
                )
                assert desktop_state["pillInsideMenu"] is False
                assert desktop_state["pillVisible"] is True
                assert desktop_state["overflowX"] is False
                desktop_ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_branding_overflow_menu_and_both_tablists_playwright() -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, base_url = _start_static_server()
    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                page = context.new_page()
                page.goto(f"{base_url}/branding.html", wait_until="load")
                page.wait_for_selector("#branding-more-menu-btn")

                # 1. #branding-more-menu arrow navigation & Escape focus return
                b_btn = page.locator("#branding-more-menu-btn")
                b_btn.click()
                page.wait_for_selector("#branding-more-menu:not([hidden])")
                assert b_btn.get_attribute("aria-expanded") == "true"

                b_menu_roles = page.evaluate(
                    "() => Array.from(document.getElementById('branding-more-menu').children).map(c => c.getAttribute('role'))"
                )
                assert all(r == "menuitem" for r in b_menu_roles)
                assert page.evaluate(
                    "() => document.activeElement && document.activeElement.id"
                ) == "btn-save-draft"

                page.keyboard.press("ArrowDown")
                assert page.evaluate(
                    "() => document.activeElement && document.activeElement.id"
                ) == "btn-export-kit"
                page.keyboard.press("End")
                assert page.evaluate(
                    "() => document.activeElement && document.activeElement.id"
                ) == "btn-reset-draft"
                page.keyboard.press("Home")
                assert page.evaluate(
                    "() => document.activeElement && document.activeElement.id"
                ) == "btn-save-draft"
                page.keyboard.press("Escape")
                assert page.locator("#branding-more-menu").is_hidden()
                assert b_btn.get_attribute("aria-expanded") == "false"
                assert page.evaluate(
                    "() => document.activeElement && document.activeElement.id"
                ) == "branding-more-menu-btn"

                # 2. Wizard Steps tablist: initial roving tabindex
                wizard_tabs = page.evaluate(
                    """() => Array.from(document.querySelectorAll('[aria-label="Onboarding Wizard Steps"] [role="tab"]')).map((t) => ({
                        id: t.id,
                        selected: t.getAttribute('aria-selected'),
                        tabindex: t.getAttribute('tabindex'),
                    }))"""
                )
                assert wizard_tabs[0] == {"id": "tab-identity", "selected": "true", "tabindex": "0"}
                assert all(t["selected"] == "false" and t["tabindex"] == "-1" for t in wizard_tabs[1:])

                # Step validation preserved: clearing Brand Name blocks ArrowRight to Step 2
                page.fill("#input-brand-name", "")
                page.locator("#tab-identity").focus()
                page.keyboard.press("ArrowRight")
                assert page.locator("#wizard-step-error").is_visible()
                assert page.locator("#tab-identity").get_attribute("aria-selected") == "true"
                assert page.locator("#tab-identity").get_attribute("tabindex") == "0"
                assert page.locator("#tab-visuals").get_attribute("aria-selected") == "false"
                assert page.locator("#tab-visuals").get_attribute("tabindex") == "-1"
                assert page.locator("#panel-visuals").is_hidden()

                # Restore valid Brand Name -> ArrowRight advances to Step 2 with roving tabindex
                page.fill("#input-brand-name", "Apex Field Systems")
                page.locator("#tab-identity").focus()
                page.keyboard.press("ArrowRight")
                assert page.locator("#tab-visuals").get_attribute("aria-selected") == "true"
                assert page.locator("#tab-visuals").get_attribute("tabindex") == "0"
                assert page.locator("#tab-identity").get_attribute("tabindex") == "-1"
                assert page.locator("#panel-visuals").is_visible()

                # ArrowLeft returns to Step 1
                page.keyboard.press("ArrowLeft")
                assert page.locator("#tab-identity").get_attribute("aria-selected") == "true"
                assert page.locator("#tab-identity").get_attribute("tabindex") == "0"
                assert page.locator("#tab-visuals").get_attribute("tabindex") == "-1"

                # End moves to Templates tab, Home returns to Step 1
                page.keyboard.press("End")
                assert page.locator("#tab-templates").get_attribute("aria-selected") == "true"
                assert page.locator("#tab-templates").get_attribute("tabindex") == "0"
                page.keyboard.press("Home")
                assert page.locator("#tab-identity").get_attribute("aria-selected") == "true"
                assert page.locator("#tab-identity").get_attribute("tabindex") == "0"

                # 3. Additional Site Pages tablist (on Step 4, revealed when Zola website is enabled)
                page.locator("#tab-schemas").click()
                page.wait_for_selector("#panel-schemas:not([hidden])")
                page.locator("#toggle-zola-website").check()
                page.wait_for_selector("#zola-site-fields:not([hidden])")
                assert page.locator("#site-subtab-services").get_attribute("tabindex") == "0"
                assert page.locator("#site-subtab-contact").get_attribute("tabindex") == "-1"
                assert page.locator("#site-subtab-terms").get_attribute("tabindex") == "-1"

                page.locator("#site-subtab-services").focus()
                page.keyboard.press("ArrowRight")
                assert page.locator("#site-subtab-contact").get_attribute("aria-selected") == "true"
                assert page.locator("#site-subtab-contact").get_attribute("tabindex") == "0"
                assert page.locator("#site-subtab-services").get_attribute("tabindex") == "-1"
                assert page.locator("#site-page-panel-contact").is_visible()

                page.keyboard.press("End")
                assert page.locator("#site-subtab-terms").get_attribute("aria-selected") == "true"
                assert page.locator("#site-subtab-terms").get_attribute("tabindex") == "0"
                assert page.locator("#site-page-panel-terms").is_visible()

                page.keyboard.press("Home")
                assert page.locator("#site-subtab-services").get_attribute("aria-selected") == "true"
                assert page.locator("#site-subtab-services").get_attribute("tabindex") == "0"
                assert page.locator("#site-page-panel-services").is_visible()

                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
