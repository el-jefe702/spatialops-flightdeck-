"""Regression tests for compact mobile header, responsive Stage 00 drawer, Cockpit inspector tabs, and Stage 03 controls."""
from __future__ import annotations

import mimetypes
import sys
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"

for _p in (str(REPO_ROOT), str(REPO_ROOT / "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_stage00_hides_backdrop_below_lg_and_expands_drawer_full_width() -> None:
    html = (DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html").read_text(encoding="utf-8")
    assert 'aria-hidden="true" class="hidden lg:flex' in html
    assert 'aria-label="Stage 00 Intake Drawer" class="w-full lg:max-w-2xl' in html


def test_cockpit_widens_inspector_drawer_and_tightens_tabs() -> None:
    html = (DASHBOARD_DIR / "pipeline.html").read_text(encoding="utf-8")
    assert "xl:grid-cols-[1fr_440px]" in html
    assert "xl:grid-cols-[1fr_400px]" not in html
    assert 'data-tab="logs"' in html
    assert "Gate Logs" in html


def test_stage03_full_override_width_and_gmail_preview_wrapping() -> None:
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    assert "fd-line-items-tbody" in stages_js

    stage03_html = (DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html").read_text(encoding="utf-8")
    assert 'id="fd-line-items-table"' in stage03_html
    assert 'id="gmail-draft-preview"' in stage03_html
    assert "whitespace-pre-wrap break-words" in stage03_html


def test_responsive_header_and_stepper_guards_present() -> None:
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "function wireResponsiveHeader()" in shell_js
    assert "fd-header-actions-btn" in shell_js
    assert "fd-header-actions-popover" in shell_js
    assert "e.key === 'Escape'" in shell_js
    assert "overflow-x-auto no-scrollbar" in shell_js

    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "flex-shrink: 0;" in polish_css
    assert "#fd-header-actions-popover" in polish_css

    tailwind_css = (ASSETS_DIR / "vendor" / "tailwind.min.css").read_text(encoding="utf-8")
    assert "1fr_440px" in tailwind_css
    assert "whitespace-pre-wrap" in tailwind_css
    assert "min-w-\\[8rem\\]" in tailwind_css


def test_overflow_x_clip_and_brand_selector_responsive_constraints() -> None:
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "overflow-x: clip;" in polish_css
    assert "overflow-x: hidden;" not in polish_css

    assert ".fd-brand-select-label {" in polish_css
    brand_section = polish_css[polish_css.index(".fd-brand-selector-group {"):polish_css.index(".fd-brand-select:hover {")]
    assert "flex-wrap: wrap;" in brand_section
    assert "max-width: 100%;" in brand_section
    assert "min-width: 0;" in brand_section
    assert "width: 100%;" in brand_section


def test_stepper_and_mobile_nickname_enforce_24px_min_height() -> None:
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "#fd-pipeline-stepper a {" in polish_css
    assert "min-height: 24px;" in polish_css

    nickname_block = polish_css[
        polish_css.index("header.fd-responsive-header #active-matter-nickname {"):
        polish_css.index("#fd-header-actions-popover {")
    ]
    assert "display: inline-flex;" in nickname_block
    assert "align-items: center;" in nickname_block
    assert "min-height: 24px;" in nickname_block
    assert "text-overflow: ellipsis;" in nickname_block
    assert "white-space: nowrap;" in nickname_block

    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    stepper_section = shell_js[:shell_js.index("function stepTitle(")]
    assert "px-sm py-1 rounded bg-surface" in stepper_section
    assert "px-sm py-1 rounded border font-mono" in stepper_section
    assert "fd-step-pill inline-flex items-center gap-1.5 px-sm py-1" in stepper_section
    assert "px-sm py-0.5" not in stepper_section


def test_stage02_and_stage04_rows_wrap_and_break_long_filenames() -> None:
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert ".deliv-row" in polish_css
    assert "#dossier-row" in polish_css
    assert "overflow-wrap: anywhere;" in polish_css

    stage02_html = (DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html").read_text(encoding="utf-8")
    assert stage02_html.count("deliv-row p-md rounded bg-surface") == 5
    assert stage02_html.count("text-left flex flex-wrap items-center justify-between gap-md") == 5
    assert stage02_html.count('<div class="flex flex-col min-w-0 break-words">') == 5
    assert stage02_html.count("deliv-badge shrink-0 font-mono") == 5

    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    assert "p-md rounded bg-secondary-container border border-secondary flex flex-wrap items-center justify-between gap-sm" in actions_js
    assert "p-md rounded bg-surface border border-outline-variant flex flex-wrap items-center justify-between gap-sm" in actions_js
    assert "hover:underline min-w-0 break-words" in actions_js
    assert "flex items-center gap-sm shrink-0" in actions_js


def test_unified_target_size_tokens_and_stage03_mobile_card_deck() -> None:
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "--fd-target-min: 24px;" in polish_css
    assert "--fd-touch-min: 44px;" in polish_css
    assert "--fd-interactive-min: var(--fd-target-min);" in polish_css
    assert "@media (max-width: 639px), (pointer: coarse)" in polish_css
    assert "min-width: var(--fd-interactive-min);" in polish_css
    assert "min-height: var(--fd-interactive-min);" in polish_css
    assert "width: 22px;" not in polish_css
    assert "height: 22px;" not in polish_css

    # #fd-line-items-table min-width: 640px is scoped to >=640px, not global
    assert "@media (min-width: 640px) {\n  #fd-line-items-table {\n    min-width: 640px;" in polish_css
    assert ".fd-grid-2,\n  .fd-grid-3," in polish_css
    assert "grid-template-columns: minmax(0, 1fr) !important;" in polish_css

    stage03_html = (DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html").read_text(encoding="utf-8")
    for step_id in (
        "fd-s03-step1-btn",
        "fd-s03-step2-btn",
        "fd-s03-step3-btn",
        "fd-s03-step4-btn",
        "fd-s03m2-step1-btn",
        "fd-s03m2-step2-btn",
        "fd-s03m2-step3-btn",
        "fd-s03m2-step4-btn",
    ):
        assert f'id="{step_id}"' in stage03_html
    assert 'id="fd-s03-sticky-bar"' in stage03_html
    assert 'id="fd-s03-sticky-total"' in stage03_html
    assert 'id="fd-s03-sticky-hold-btn"' in stage03_html
    assert 'id="fd-s03-sticky-approve-btn"' in stage03_html
    assert "w-10 h-5" not in stage03_html

    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    assert "function mountStage03MobileAccordion()" in stages_js
    assert "tdOrder.dataset.label = 'Order'" in stages_js
    assert "fd-li-order-btn" in stages_js

    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    assert "setTxt('fd-s03-sticky-total'" in core_js


def test_compact_responsive_headers_overflow_menus_and_unified_brand_lockup() -> None:
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")
    assert "function syncLaunchpadNavOverflow(" in index_html
    assert 'id="lp-more-menu-btn"' in index_html
    assert 'id="lp-more-menu"' in index_html
    assert 'id="nav-brand-studio-link"' in index_html

    topbar_start = index_html.index(".fd-launchpad-topbar {")
    topbar_end = index_html.index("}", topbar_start)
    topbar_block = index_html[topbar_start:topbar_end]
    assert "position: relative;" in topbar_block
    assert "z-index: 40;" in topbar_block

    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    assert 'id="branding-more-menu-btn"' in branding_html
    assert 'id="branding-more-menu"' in branding_html
    assert "function syncBrandingOverflow(" in branding_html

    branding_css = (ASSETS_DIR / "flightdeck-branding.css").read_text(encoding="utf-8")
    assert "#saved-tenants-select {" in branding_css
    assert "padding-right: 2.25rem;" in branding_css

    stage03_html = (DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html").read_text(encoding="utf-8")
    assert "flex flex-wrap items-center gap-sm sm:gap-lg min-w-0" in stage03_html
    assert "shrink-0 whitespace-nowrap" in stage03_html

    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "function syncStepperFade()" in shell_js
    assert "fd-stepper-scroll-fade" in shell_js
    assert "fd-lifecycle-inline" in shell_js
    assert "if (nickBtn) matterSection.appendChild(nickBtn);" in shell_js

    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert ".fd-stepper-scroll-fade {" in polish_css
    assert ".fd-lifecycle-bar.fd-lifecycle-inline {" in polish_css
    assert "#fd-header-actions-popover #active-matter-nickname {" in polish_css

    scrubbed_routes = {
        DASHBOARD_DIR / "index.html",
        DASHBOARD_DIR / "branding.html",
    }
    all_11_routes = [
        DASHBOARD_DIR / "index.html",
        DASHBOARD_DIR / "branding.html",
        DASHBOARD_DIR / "tma.html",
        DASHBOARD_DIR / "pipeline.html",
        *sorted(DASHBOARD_DIR.glob("stage_*/code.html")),
    ]
    assert len(all_11_routes) == 11
    for route_path in all_11_routes:
        text = route_path.read_text(encoding="utf-8")
        expected_lockup = (
            "OPERATIONS // FLIGHT DECK" if route_path in scrubbed_routes else "SPATIALOPS // FLIGHT DECK"
        )
        assert expected_lockup in text, f"{route_path.name} missing unified brand lockup ({expected_lockup})"


def test_stage03_order_column_fits_unobstructed_reorder_buttons() -> None:
    stage03_html = (DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html").read_text(encoding="utf-8")
    assert 'class="py-sm px-xs font-label text-label-sm text-on-surface-variant uppercase text-center w-16 min-w-[64px]">Order</th>' in stage03_html
    assert 'uppercase text-center w-12">Order</th>' not in stage03_html

    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "#fd-line-items-table th:nth-child(1),\n#fd-line-items-table td:nth-child(1) { width: 64px; text-align: center; }" in polish_css
    assert ".fd-li-order-group {\n  flex-wrap: nowrap;\n}" in polish_css

    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    assert "orderWrap.className = 'fd-li-order-group inline-flex flex-nowrap items-center gap-1';" in stages_js


def test_pipeline_stepper_autoscroll_and_lifecycle_slot_wrapping_guards() -> None:
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "flex flex-wrap items-center justify-between gap-sm z-20" in shell_js
    assert "function scrollActiveStepperPillIntoView(" in shell_js
    assert '.fd-step-pill[aria-current="page"], .fd-step-pill[aria-current="step"]' in shell_js
    assert "prefers-reduced-motion: reduce" in shell_js
    assert "stepper._scrollActiveStepperPillIntoView" in shell_js
    assert "stepperNav._syncStepperFade" in shell_js
    assert "stepperNav._scrollActiveStepperPillIntoView" in shell_js

    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "#fd-pipeline-stepper:has(#fd-stepper-right #fd-lifecycle-status-bar) #fd-stepper-right" in polish_css
    assert "@media (min-width: 768px) and (max-width: 1279px)" in polish_css
    assert "#fd-stepper-right .fd-lifecycle-bar.fd-lifecycle-inline #fd-lifecycle-readiness { display: none; }" in polish_css


def _start_stepper_test_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[ThreadingHTTPServer, str]:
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

    class _TestHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, format: str, *args: Any) -> None:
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
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, base_url


def test_playwright_pipeline_stepper_active_pill_visible_and_reachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify active stage pill sits within #fd-pipeline-stepper-track across Stages 00-05 and 320/768/1440px."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, base_url = _start_stepper_test_server(monkeypatch, tmp_path)

    stage_routes = [
        ("00", "/stage_00_intake_router_canonical_json/code.html"),
        ("01", "/stage_01_build_solution_planner_01b/code.html"),
        ("03-m1", "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1"),
        ("02", "/stage_02_build_doc_executor_02b/code.html"),
        ("02c", "/stage_02c_pre_compile_qa_colab_status/code.html"),
        ("03-m2", "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2"),
        ("04", "/stage_04_drive_catalog_architect/code.html"),
        ("05", "/stage_05_self_improvement_architect/code.html"),
    ]
    expected_keys = [key for key, _ in stage_routes]
    viewports = ((320, 568), (768, 1024), (1440, 900))

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for width, height in viewports:
                    context = browser.new_context(viewport={"width": width, "height": height})
                    page = context.new_page()
                    page_errors: list[str] = []
                    page.on("pageerror", lambda exc, _errors=page_errors: _errors.append(str(exc)))
                    try:
                        for stage_key, route in stage_routes:
                            page.goto(f"{base_url}{route}", wait_until="load")
                            page.wait_for_selector('#fd-pipeline-stepper-track .fd-step-pill[aria-current="page"]')
                            page.wait_for_timeout(220)

                            metrics = page.evaluate(
                                """() => {
                                    const track = document.getElementById('fd-pipeline-stepper-track');
                                    const active = track.querySelector('.fd-step-pill[aria-current="page"], .fd-step-pill[aria-current="step"]');
                                    const pills = Array.from(track.querySelectorAll('.fd-step-pill'));
                                    const tr = track.getBoundingClientRect();
                                    const ar = active ? active.getBoundingClientRect() : null;
                                    const rightSlot = document.getElementById('fd-stepper-right');
                                    const rr = rightSlot ? rightSlot.getBoundingClientRect() : null;
                                    const lifecycle = document.getElementById('fd-lifecycle-status-bar');
                                    const readiness = document.getElementById('fd-lifecycle-readiness');
                                    const readinessDisplay = readiness ? window.getComputedStyle(readiness).display : null;
                                    return {
                                        activeKey: active ? active.dataset.stepKey : null,
                                        pillKeys: pills.map((el) => el.dataset.stepKey),
                                        allPillsMeasured: pills.every((el) => el.offsetWidth > 0 && el.offsetHeight >= 24),
                                        trackLeft: tr.left,
                                        trackRight: tr.right,
                                        trackBottom: tr.bottom,
                                        activeLeft: ar ? ar.left : null,
                                        activeRight: ar ? ar.right : null,
                                        activeWidth: ar ? ar.width : 0,
                                        activeHeight: ar ? ar.height : 0,
                                        hasLifecycleInRight: Boolean(rightSlot && lifecycle && rightSlot.contains(lifecycle)),
                                        rightTop: rr ? rr.top : null,
                                        readinessDisplay,
                                    };
                                }"""
                            )

                            assert metrics["activeKey"] == stage_key, (
                                f"Expected active stage {stage_key} at {width}x{height}, got {metrics}"
                            )
                            assert metrics["pillKeys"] == expected_keys
                            assert metrics["allPillsMeasured"], f"Some pills collapsed at {width}x{height}: {metrics}"
                            assert metrics["activeWidth"] > 0 and metrics["activeHeight"] >= 24
                            assert metrics["activeLeft"] >= metrics["trackLeft"] - 1.0, (
                                f"Active pill {stage_key} clipped left at {width}x{height}: {metrics}"
                            )
                            assert metrics["activeRight"] <= metrics["trackRight"] + 1.0, (
                                f"Active pill {stage_key} clipped right at {width}x{height}: {metrics}"
                            )

                            if stage_key in ("04", "05") and width >= 768:
                                assert metrics["hasLifecycleInRight"], f"Lifecycle bar not in #fd-stepper-right at {width}x{height}"
                                assert metrics["rightTop"] >= metrics["trackBottom"] - 2.0, (
                                    f"#fd-stepper-right did not wrap below track on stage {stage_key} at {width}x{height}: {metrics}"
                                )
                                if 768 <= width <= 1279:
                                    assert metrics["readinessDisplay"] == "none", (
                                        f"#fd-lifecycle-readiness should hide at {width}x{height}: {metrics}"
                                    )

                        # Verify resize from 1440x900 down to 320x568 keeps Stage 05 active pill visible
                        if (width, height) == (1440, 900):
                            page.set_viewport_size({"width": 320, "height": 568})
                            page.wait_for_timeout(220)
                            resized = page.evaluate(
                                """() => {
                                    const track = document.getElementById('fd-pipeline-stepper-track');
                                    const active = track.querySelector('.fd-step-pill[aria-current="page"]');
                                    const tr = track.getBoundingClientRect();
                                    const ar = active.getBoundingClientRect();
                                    return { trackLeft: tr.left, trackRight: tr.right, activeLeft: ar.left, activeRight: ar.right };
                                }"""
                            )
                            assert resized["activeLeft"] >= resized["trackLeft"] - 1.0, f"Resize left clip: {resized}"
                            assert resized["activeRight"] <= resized["trackRight"] + 1.0, f"Resize right clip: {resized}"

                        # Verify route without an active .fd-step-pill (Rail) does not error
                        page.goto(f"{base_url}/pipeline.html", wait_until="load")
                        page.wait_for_selector("#fd-pipeline-stepper-track")
                        assert not page_errors, f"Page errors at {width}x{height}: {page_errors}"
                    finally:
                        page.close()
                        context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_desktop_1280px_header_shrink_truncation_and_compact_tokens() -> None:
    polish_css = (ASSETS_DIR / "flightdeck-polish.css").read_text(encoding="utf-8")
    assert "@media (min-width: 1280px) and (max-width: 1535px)" in polish_css
    assert "@media (min-width: 1280px) and (max-width: 1439px)" in polish_css
    assert ".fd-mobile-matter-pill #active-matter-nickname:not([hidden])" in polish_css
    assert "text-overflow:ellipsis" in polish_css
    assert '#fd-sync-status-badge[data-sync-state="online"][data-pending-count="0"]' in polish_css
    assert "#classification-toggle .fd-classification-detail" in polish_css

    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    assert "fd-classification-detail" in core_js
    assert "btn.setAttribute('aria-pressed'" in core_js
    assert "btn.setAttribute('aria-label'" in core_js
    assert "nickPill.setAttribute('aria-label'" in core_js

    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    assert "nickBtn.title =" in actions_js
    assert "nickBtn.setAttribute('aria-label'" in actions_js


def test_playwright_desktop_header_no_clipping_1280px_and_breakpoints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify 1280x800 header never clips #classification-toggle across Stage 00-05 and preserves 1536px+ and <768px layouts."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    import db

    server, base_url = _start_stepper_test_server(monkeypatch, tmp_path)

    stage_routes = [
        ("00", "/stage_00_intake_router_canonical_json/code.html"),
        ("01", "/stage_01_build_solution_planner_01b/code.html"),
        ("02", "/stage_02_build_doc_executor_02b/code.html"),
        ("02c", "/stage_02c_pre_compile_qa_colab_status/code.html"),
        ("03-m1", "/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1"),
        ("04", "/stage_04_drive_catalog_architect/code.html"),
        ("05", "/stage_05_self_improvement_architect/code.html"),
    ]

    measure_js = """() => {
        const hdr = document.querySelector('header.fd-responsive-header');
        const cls = document.getElementById('classification-toggle');
        const nick = document.getElementById('active-matter-nickname');
        const sync = document.getElementById('fd-sync-status-badge');
        const health = document.getElementById('fd-health-pill-btn');
        const entities = Array.from(document.querySelectorAll('nav[aria-label="Entity switcher"] button'));
        const hr = hdr ? hdr.getBoundingClientRect() : null;
        const cr = cls ? cls.getBoundingClientRect() : null;
        const sr = sync ? sync.getBoundingClientRect() : null;
        return {
            innerWidth: window.innerWidth,
            scrollWidth: document.documentElement.scrollWidth,
            headerHeight: hr ? Math.round(hr.height) : 0,
            clsRight: cr ? cr.right : 9999,
            clsText: cls ? cls.innerText.trim() : '',
            clsAria: cls ? cls.getAttribute('aria-label') : '',
            clsTitle: cls ? cls.title : '',
            clsPressed: cls ? cls.getAttribute('aria-pressed') : '',
            nickHidden: nick ? nick.hidden : true,
            nickText: nick ? nick.textContent.trim() : '',
            nickClientW: nick ? nick.clientWidth : 0,
            nickScrollW: nick ? nick.scrollWidth : 0,
            nickTitle: nick ? nick.title : '',
            nickAria: nick ? nick.getAttribute('aria-label') : '',
            syncWidth: sr ? sr.width : 0,
            syncText: sync ? sync.textContent.trim() : '',
            syncTitle: sync ? sync.title : '',
            syncAriaLive: sync ? sync.getAttribute('aria-live') : '',
            healthDisplay: health ? window.getComputedStyle(health).display : '',
            entityCount: entities.length,
            entitiesSingleRow: Boolean(cr && entities.length === 4 && entities.every((b) => Math.abs(b.getBoundingClientRect().top - cr.top) < 12)),
        };
    }"""

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # 1. 1280x800 with NO active matter across Stage 00-05
                context = browser.new_context(viewport={"width": 1280, "height": 800})
                page = context.new_page()
                try:
                    for stage_key, route in stage_routes:
                        page.goto(f"{base_url}{route}", wait_until="load")
                        page.wait_for_selector("#classification-toggle")
                        page.wait_for_timeout(150)
                        m = page.evaluate(measure_js)
                        assert m["scrollWidth"] == m["innerWidth"] == 1280, f"Empty stage {stage_key} overflow: {m}"
                        assert m["clsRight"] <= 1280.0, f"Empty stage {stage_key} clipped classification toggle: {m}"
                        assert m["entitiesSingleRow"], f"Empty stage {stage_key} wrapped header row: {m}"
                        assert m["nickHidden"] is True, f"Empty stage {stage_key} should hide nickname pill: {m}"
                        assert "[CLIENT-ISOLATED]" in m["clsText"] and "RAG BLOCKED" not in m["clsText"]
                        assert "RAG BLOCKED" in m["clsAria"] and "RAG BLOCKED" in m["clsTitle"]
                        assert m["syncWidth"] <= 34, f"Online sync badge should compact to dot at 1280px: {m}"
                        assert m["syncText"] == "ONLINE" and m["syncAriaLive"] == "polite" and m["syncTitle"]

                    # 2. Seed active matter MAT-20261216-001 ("726 Telemetry Rig") and check Stage 00-05 at 1280x800
                    db.create_matter(
                        matter_id="MAT-20261216-001",
                        entity="SpatialOps",
                        nickname="726 Telemetry Rig",
                        isolated=True,
                        tenant_id=db.DEFAULT_TENANT_ID,
                    )
                    for stage_key, route in stage_routes:
                        sep = "&" if "?" in route else "?"
                        page.goto(f"{base_url}{route}{sep}matter=MAT-20261216-001", wait_until="load")
                        page.wait_for_function(
                            "() => (document.getElementById('active-matter-nickname')?.textContent || '').includes('726 Telemetry Rig')",
                            timeout=5000,
                        )
                        page.wait_for_timeout(150)
                        m = page.evaluate(measure_js)
                        assert m["scrollWidth"] == m["innerWidth"] == 1280, f"Active stage {stage_key} overflow: {m}"
                        assert m["clsRight"] <= 1280.0, f"Active stage {stage_key} clipped classification toggle: {m}"
                        assert m["entitiesSingleRow"], f"Active stage {stage_key} wrapped header row: {m}"
                        assert m["nickHidden"] is False
                        assert "726 Telemetry Rig" in m["nickTitle"]
                        assert "726 Telemetry Rig" in m["nickAria"]
                        assert m["nickClientW"] <= 150 and m["nickScrollW"] >= m["nickClientW"]
                        assert m["syncWidth"] <= 34, f"Online sync badge should compact to dot at 1280px: {m}"

                    # Toggle to INTERNAL at 1280x800 and confirm concise label + full aria-label/title + aria-pressed
                    page.click("#classification-toggle")
                    page.wait_for_timeout(100)
                    m_internal = page.evaluate(measure_js)
                    assert "INTERNAL" in m_internal["clsText"] and "768-D RAG" not in m_internal["clsText"]
                    assert "INTERNAL" in m_internal["clsAria"] and "768-D RAG" in m_internal["clsAria"]
                    assert "INTERNAL" in m_internal["clsTitle"] and m_internal["clsPressed"] == "false"
                    assert m_internal["clsRight"] <= 1280.0

                    # Toggle back to CLIENT-ISOLATED for 1536px check
                    page.click("#classification-toggle")
                    page.wait_for_timeout(100)

                    # 3. 1536x900 preserves full matter nickname, full sync badge text, health pill, and full classification label
                    page.set_viewport_size({"width": 1536, "height": 900})
                    page.wait_for_timeout(150)
                    m_wide = page.evaluate(measure_js)
                    assert "RAG BLOCKED" in m_wide["clsText"]
                    assert m_wide["syncWidth"] > 50 and m_wide["syncText"] == "ONLINE"
                    assert m_wide["healthDisplay"] != "none"
                    assert m_wide["nickClientW"] >= m_wide["nickScrollW"] - 2

                    # 4. Below 768px keeps #fd-header-actions-btn and #fd-header-actions-popover unchanged
                    page.set_viewport_size({"width": 375, "height": 812})
                    page.wait_for_timeout(150)
                    mobile = page.evaluate(
                        """() => {
                            const btn = document.getElementById('fd-header-actions-btn');
                            const pop = document.getElementById('fd-header-actions-popover');
                            return {
                                btnVisible: Boolean(btn && window.getComputedStyle(btn).display !== 'none'),
                                popExists: Boolean(pop),
                                popHidden: Boolean(pop && pop.hidden),
                            };
                        }"""
                    )
                    assert mobile == {"btnVisible": True, "popExists": True, "popHidden": True}
                finally:
                    page.close()
                    context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_playwright_320px_flex_rows_no_button_clipping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify 320x568 viewports have zero horizontal overflow and zero button/link clipping across the three wrapped flex rows."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    import db

    server, base_url = _start_stepper_test_server(monkeypatch, tmp_path)

    db.create_matter(
        matter_id="MAT-20261216-001",
        entity="SpatialOps",
        nickname="726 Telemetry Rig",
        isolated=True,
        tenant_id=db.DEFAULT_TENANT_ID,
    )

    routes = [
        (
            "/pipeline.html?matter=MAT-20261216-001",
            "#fd-inspector-archive-btn",
        ),
        (
            "/stage_01_build_solution_planner_01b/code.html?matter=MAT-20261216-001",
            "#voice-interview-btn",
        ),
        (
            "/stage_02c_pre_compile_qa_colab_status/code.html?matter=MAT-20261216-001",
            'main a[href^="/pipeline.html"]',
        ),
    ]

    audit_js = """(targetSelector) => {
        const isVisible = (el) => {
            if (!el || el.hidden || el.classList.contains('sr-only')) return false;
            const style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden') return false;
            const rect = el.getBoundingClientRect();
            return rect.width > 1 && rect.height > 1;
        };

        const clipped = [];
        for (const el of document.querySelectorAll('button, a[href]')) {
            if (!isVisible(el)) continue;
            // Skip intentionally truncated elements (e.g. ellipsis nickname pill)
            const style = window.getComputedStyle(el);
            if (style.textOverflow === 'ellipsis') continue;
            if (el.scrollWidth > el.clientWidth) {
                clipped.push({
                    tag: el.tagName.toLowerCase(),
                    id: el.id || '',
                    href: el.getAttribute('href') || '',
                    text: (el.innerText || el.textContent || '').trim().slice(0, 60),
                    scrollWidth: el.scrollWidth,
                    clientWidth: el.clientWidth,
                });
            }
        }

        const target = document.querySelector(targetSelector);
        return {
            innerWidth: window.innerWidth,
            docScrollWidth: document.documentElement.scrollWidth,
            targetFound: Boolean(target),
            targetVisible: isVisible(target),
            targetText: target ? (target.innerText || target.textContent || '').trim() : '',
            targetScrollWidth: target ? target.scrollWidth : -1,
            targetClientWidth: target ? target.clientWidth : -1,
            clipped,
        };
    }"""

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(viewport={"width": 320, "height": 568})
                page = context.new_page()
                try:
                    for route, target_selector in routes:
                        page.goto(f"{base_url}{route}", wait_until="load")
                        page.wait_for_selector(target_selector, timeout=5000)
                        page.wait_for_timeout(150)

                        result = page.evaluate(audit_js, target_selector)
                        assert result["docScrollWidth"] <= result["innerWidth"], (
                            f"{route} horizontal page overflow at 320x568: {result}"
                        )
                        assert result["targetFound"] and result["targetVisible"], (
                            f"{route} target {target_selector} not visible at 320x568: {result}"
                        )
                        assert result["targetScrollWidth"] <= result["targetClientWidth"], (
                            f"{route} target {target_selector} clipped at 320x568: {result}"
                        )
                        assert result["clipped"] == [], (
                            f"{route} clipped interactive controls at 320x568: {result['clipped']}"
                        )

                        # Verify dynamic label expansion on Archive -> Unarchive keeps zero clipping
                        if target_selector == "#fd-inspector-archive-btn":
                            page.evaluate("() => window.__fdSyncInspectorMeta && window.__fdSyncInspectorMeta({ archived: true })")
                            page.wait_for_timeout(50)
                            unarchive_result = page.evaluate(audit_js, target_selector)
                            assert unarchive_result["targetText"] == "Unarchive"
                            assert unarchive_result["docScrollWidth"] <= unarchive_result["innerWidth"], (
                                f"{route} (Unarchive) horizontal page overflow at 320x568: {unarchive_result}"
                            )
                            assert unarchive_result["targetScrollWidth"] <= unarchive_result["targetClientWidth"], (
                                f"{route} (Unarchive) target clipped at 320x568: {unarchive_result}"
                            )
                            assert unarchive_result["clipped"] == [], (
                                f"{route} (Unarchive) clipped controls at 320x568: {unarchive_result['clipped']}"
                            )
                finally:
                    page.close()
                    context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
