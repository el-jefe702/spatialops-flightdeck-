"""Regression & E2E tests for Guided Branding Studio, Unified Auth Notification Slot, Inline Token Drawer, and TMA Auth Handling."""
from __future__ import annotations

import mimetypes
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"

ALL_11_VIEWS = [
    "/",
    "/branding.html",
    "/pipeline.html",
    "/tma.html",
    "/stage_00_intake_router_canonical_json/code.html",
    "/stage_01_build_solution_planner_01b/code.html",
    "/stage_02_build_doc_executor_02b/code.html",
    "/stage_02c_pre_compile_qa_colab_status/code.html",
    "/stage_03_rev_invoicer_mode_1_mode_2/code.html",
    "/stage_04_drive_catalog_architect/code.html",
    "/stage_05_self_improvement_architect/code.html",
]


def _start_test_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    api_token: str = "fd_test_guided_token_98765",
) -> tuple[ThreadingHTTPServer, int]:
    from backend import app as flightdeck_app
    from backend import db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", api_token)

    db.init_db()
    db.seed_demo_matter()

    class _StaticAndApiHandler(flightdeck_app.FlightDeckAPIHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/"):
                super().do_GET()
                return
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            fpath = (DASHBOARD_DIR / rel).resolve()
            if not fpath.is_file() or not str(fpath).startswith(str(DASHBOARD_DIR.resolve())):
                self.send_response(404)
                self.end_headers()
                return
            ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            data = fpath.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticAndApiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_branding_studio_guided_flow_svg_fallbacks_auth_drawer_and_unsaved_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    token = "fd_test_guided_token_98765"
    server, port = _start_test_server(monkeypatch, tmp_path, api_token=token)

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.route(
                "**/*",
                lambda route: route.continue_()
                if route.request.url.startswith(f"http://127.0.0.1:{port}")
                or route.request.url.startswith("data:")
                else route.abort(),
            )

            page.goto(f"http://127.0.0.1:{port}/branding.html", wait_until="load")
            page.wait_for_selector("#fd-auth-notification-slot:not([hidden])", timeout=5000)

            # 1. Unified top notification slot visible (<56px collapsed), zero .fd-toast auth overlays, no duplicate banner
            slot_height = page.eval_on_selector(
                "#fd-auth-notification-slot", "el => el.getBoundingClientRect().height"
            )
            assert 24 <= slot_height <= 56, f"Collapsed auth slot height {slot_height}px exceeds 56px guardrail"
            toast_visible = page.evaluate(
                "() => { const t = document.getElementById('flightdeck-toast'); return Boolean(t && !t.hidden); }"
            )
            assert toast_visible is False, "Bottom-right .fd-toast must not render for HTTP 403 auth errors"
            assert page.eval_on_selector("#brand-status-banner", "el => el.hidden") is True

            # 2. All 4 procedural SVG preview images render cleanly offline / under HTTP 403
            for img_id in ("pv-favicon-img", "pv-emblem-img", "pv-card-motif-img", "pv-wordmark-img"):
                info = page.eval_on_selector(
                    f"#{img_id}",
                    "el => ({ src: el.src || '', complete: el.complete, width: el.naturalWidth })",
                )
                assert info["src"].startswith("data:image/svg+xml"), f"{img_id} missing SVG data URI"
                assert info["complete"] is True and info["width"] > 0, f"{img_id} failed to render: {info}"
            assert page.inner_text("#preview-mode-label").strip() == "Local SVG Mode"

            # 3. Guided 5-step wizard navigation & completion indicators
            assert page.inner_text("#brand-step-indicator").strip() == "Step 1 of 5"
            assert page.is_disabled("#btn-wizard-back") is True
            page.click("#btn-wizard-next")
            assert page.inner_text("#brand-step-indicator").strip() == "Step 2 of 5"
            assert "is-completed" in (page.get_attribute("#tab-identity", "class") or "")
            assert "is-active" in (page.get_attribute("#tab-visuals", "class") or "")
            assert page.is_visible("#panel-visuals") is True

            # 4. Upload custom mark and click Remove / Reset to revert to procedural SVG
            sample_svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><circle cx="16" cy="16" r="12" fill="#00F2FF"/></svg>'
            page.set_input_files(
                "#upload-mark",
                {"name": "custom-mark.svg", "mimeType": "image/svg+xml", "buffer": sample_svg},
            )
            page.wait_for_timeout(150)
            assert "custom-mark.svg" in page.inner_text("#asset-status-mark")
            page.click("#btn-reset-mark")
            assert "Using generated geometric SVG emblem" in page.inner_text("#asset-status-mark")
            assert page.eval_on_selector("#pv-emblem-img", "el => el.src").startswith("data:image/svg+xml")

            # Advance through Steps 3, 4, 5 and back to Step 1
            page.click("#btn-wizard-next")
            assert page.inner_text("#brand-step-indicator").strip() == "Step 3 of 5"
            page.click("#btn-wizard-next")
            assert page.inner_text("#brand-step-indicator").strip() == "Step 4 of 5"
            page.click("#btn-wizard-next")
            assert page.inner_text("#brand-step-indicator").strip() == "Step 5 of 5"
            assert page.is_disabled("#btn-wizard-next") is True
            page.click("#btn-wizard-back")
            page.click("#btn-wizard-back")
            page.click("#btn-wizard-back")
            page.click("#btn-wizard-back")
            assert page.inner_text("#brand-step-indicator").strip() == "Step 1 of 5"

            # 5. Unsaved Changes badge & inline auth drawer recovery without losing form edits
            page.fill("#input-brand-name", "Helios Telemetry Corp")
            assert page.is_visible("#brand-unsaved-badge") is True

            page.click("#fd-auth-toggle-drawer")
            assert page.is_visible("#fd-auth-signin-drawer") is True
            page.fill("#fd-auth-token-input", token)
            page.click("#fd-auth-submit-btn")

            page.wait_for_function(
                "() => document.getElementById('preview-mode-label')?.textContent?.trim() === 'Live API Mode'",
                timeout=5000,
            )
            assert page.input_value("#input-brand-name") == "Helios Telemetry Corp"
            assert page.eval_on_selector("#fd-auth-notification-slot", "el => el.hidden") is True

            # Token stored ONLY in sessionStorage (never localStorage or URL)
            storage_check = page.evaluate(
                """() => ({
                    ss: sessionStorage.getItem('spatialops_flightdeck_auth_token_v1'),
                    lsKeys: Object.keys(localStorage).filter(k => String(localStorage.getItem(k) || '').includes('fd_test_guided_token')),
                    href: window.location.href
                })"""
            )
            assert storage_check["ss"] == token
            assert storage_check["lsKeys"] == []
            assert token not in storage_check["href"]

            # Save Brand Kit clears Unsaved Changes badge
            page.click("#btn-save-kit")
            page.wait_for_function(
                "() => document.getElementById('brand-unsaved-badge')?.hidden === true",
                timeout=5000,
            )
            assert not page_errors, f"Unexpected JS errors: {page_errors}"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_tma_clears_loading_badge_on_403_and_recovers_via_auth_drawer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    token = "fd_test_tma_token_54321"
    server, port = _start_test_server(monkeypatch, tmp_path, api_token=token)

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route(
                "**/*",
                lambda route: route.continue_()
                if route.request.url.startswith(f"http://127.0.0.1:{port}")
                or route.request.url.startswith("data:")
                else route.abort(),
            )

            page.goto(f"http://127.0.0.1:{port}/tma.html", wait_until="load")
            page.wait_for_function(
                "() => document.getElementById('tma-matters-count')?.textContent?.trim() === 'Auth required'",
                timeout=5000,
            )
            assert page.is_visible("#fd-auth-notification-slot") is True
            slot_height = page.eval_on_selector(
                "#fd-auth-notification-slot", "el => el.getBoundingClientRect().height"
            )
            assert slot_height <= 56, f"TMA collapsed auth slot height {slot_height}px exceeds 56px"

            # Authenticate in place via the inline drawer
            page.click("#fd-auth-toggle-drawer")
            page.fill("#fd-auth-token-input", token)
            page.click("#fd-auth-submit-btn")
            page.wait_for_function(
                "() => /\\d+ active/.test(document.getElementById('tma-matters-count')?.textContent || '')",
                timeout=5000,
            )
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_all_11_views_mount_unified_auth_slot_with_zero_auth_toasts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, port = _start_test_server(monkeypatch, tmp_path)

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route(
                "**/*",
                lambda route: route.continue_()
                if route.request.url.startswith(f"http://127.0.0.1:{port}")
                or route.request.url.startswith("data:")
                else route.abort(),
            )

            for route_path in ALL_11_VIEWS:
                page.goto(f"http://127.0.0.1:{port}{route_path}", wait_until="load")
                # Trigger an authenticated API call if the page hasn't already mounted the slot on load
                page.evaluate("() => window.apiFetch ? window.apiFetch('/api/matters') : null")
                page.wait_for_selector("#fd-auth-notification-slot:not([hidden])", timeout=5000)

                metrics = page.evaluate(
                    """() => {
                        const slot = document.getElementById('fd-auth-notification-slot');
                        const toast = document.getElementById('flightdeck-toast');
                        const svg = slot ? slot.querySelector('svg.fd-auth-icon') : null;
                        const sr = svg ? svg.getBoundingClientRect() : null;
                        return {
                            slotHeight: slot ? slot.getBoundingClientRect().height : 999,
                            slotPos: slot ? getComputedStyle(slot).position : '',
                            toastVisible: Boolean(toast && !toast.hidden),
                            svgWidth: sr ? sr.width : 0,
                            svgHeight: sr ? sr.height : 0,
                            svgAttrW: svg ? svg.getAttribute('width') : null,
                            svgAttrH: svg ? svg.getAttribute('height') : null
                        };
                    }"""
                )
                assert metrics["slotHeight"] <= 56, f"{route_path} collapsed slot height {metrics['slotHeight']}px > 56px"
                assert metrics["slotPos"] != "fixed", f"{route_path} auth slot must be non-overlapping in-flow"
                assert metrics["toastVisible"] is False, f"{route_path} showed legacy bottom-right .fd-toast on 403"
                assert metrics["svgAttrW"] == "16" and metrics["svgAttrH"] == "16", (
                    f"{route_path} warning SVG missing explicit 16x16 attributes: {metrics}"
                )
                assert abs(metrics["svgWidth"] - 16) <= 0.5 and abs(metrics["svgHeight"] - 16) <= 0.5, (
                    f"{route_path} warning SVG rendered at {metrics['svgWidth']}x{metrics['svgHeight']}px instead of 16x16px"
                )

            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_auth_slot_svg_size_wcag_contrast_target_sizes_and_320px_non_clipping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify 16x16 SVG, WCAG 2.2 SC 1.4.3 input contrast (dark & TMA light), SC 2.5.8 targets, and 320px layout."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    server, port = _start_test_server(monkeypatch, tmp_path)

    contrast_js = """(el) => {
        const cs = getComputedStyle(el);
        const parse = (s) => {
            const m = s.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
            return m ? [+m[1], +m[2], +m[3]] : [0, 0, 0];
        };
        const lum = ([r, g, b]) => {
            const f = (c) => {
                c /= 255;
                return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
            };
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
        };
        const l1 = lum(parse(cs.color));
        const l2 = lum(parse(cs.backgroundColor));
        return {
            color: cs.color,
            backgroundColor: cs.backgroundColor,
            ratio: (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
        };
    }"""

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])

            def _route_local(route: object) -> None:
                req = getattr(route, "request")
                if req.url.startswith(f"http://127.0.0.1:{port}") or req.url.startswith("data:"):
                    getattr(route, "continue_")()
                else:
                    getattr(route, "abort")()

            # 1. Desktop (1440x900) dark mode: 16x16 SVG, message width, >=24x24 targets, >=4.5:1 input contrast
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.route("**/*", _route_local)
            page.goto(f"http://127.0.0.1:{port}/branding.html", wait_until="load")
            page.wait_for_selector("#fd-auth-notification-slot:not([hidden])", timeout=5000)

            svg_desk = page.eval_on_selector(
                "svg.fd-auth-icon",
                "el => ({ w: el.getBoundingClientRect().width, h: el.getBoundingClientRect().height, aw: el.getAttribute('width'), ah: el.getAttribute('height') })",
            )
            assert svg_desk["aw"] == "16" and svg_desk["ah"] == "16"
            assert abs(svg_desk["w"] - 16) <= 0.5 and abs(svg_desk["h"] - 16) <= 0.5

            msg_width = page.eval_on_selector("#flightdeck-auth-banner-msg", "el => el.getBoundingClientRect().width")
            assert msg_width >= 400, f"Auth banner message prematurely truncated on desktop: {msg_width}px"

            page.click("#fd-auth-toggle-drawer")
            page.wait_for_selector("#fd-auth-signin-drawer:not([hidden])", timeout=5000)

            dark_contrast = page.eval_on_selector("#fd-auth-token-input", contrast_js)
            assert dark_contrast["ratio"] >= 4.5, f"Dark mode token input contrast < 4.5:1: {dark_contrast}"

            for btn_id in (
                "#fd-auth-dismiss-btn",
                "#fd-auth-toggle-drawer",
                "#fd-auth-submit-btn",
                "#fd-auth-oidc-btn",
            ):
                rect = page.eval_on_selector(
                    btn_id,
                    "el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return { w: r.width, h: r.height, borderTopWidth: cs.borderTopWidth }; }",
                )
                assert rect["w"] >= 24 and rect["h"] >= 24, f"{btn_id} fails WCAG 2.2 SC 2.5.8 target size: {rect}"
                assert rect["borderTopWidth"] != "0px", f"{btn_id} missing visible border: {rect}"

            page.close()

            # 2. Mobile 320x568 on branding.html: 16x16 SVG, unclipped single-line toggle button, zero horizontal overflow
            page = browser.new_page(viewport={"width": 320, "height": 568})
            page.route("**/*", _route_local)
            page.goto(f"http://127.0.0.1:{port}/branding.html", wait_until="load")
            page.wait_for_selector("#fd-auth-notification-slot:not([hidden])", timeout=5000)

            m320 = page.evaluate(
                """() => {
                    const bar = document.getElementById('flightdeck-auth-banner');
                    const btn = document.getElementById('fd-auth-toggle-drawer');
                    const svg = document.querySelector('svg.fd-auth-icon');
                    const br = bar.getBoundingClientRect();
                    const tr = btn.getBoundingClientRect();
                    const sr = svg.getBoundingClientRect();
                    return {
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        barTop: br.top,
                        barBottom: br.bottom,
                        barRight: br.right,
                        barHeight: br.height,
                        btnTop: tr.top,
                        btnBottom: tr.bottom,
                        btnRight: tr.right,
                        btnHeight: tr.height,
                        btnWhiteSpace: getComputedStyle(btn).whiteSpace,
                        svgWidth: sr.width,
                        svgHeight: sr.height
                    };
                }"""
            )
            assert abs(m320["svgWidth"] - 16) <= 0.5 and abs(m320["svgHeight"] - 16) <= 0.5
            assert m320["scrollWidth"] <= m320["innerWidth"], f"Horizontal overflow at 320px: {m320}"
            assert m320["barHeight"] < 64, f"320px auth bar height {m320['barHeight']}px >= 64px"
            assert m320["btnWhiteSpace"] == "nowrap", f"Toggle button must not wrap at 320px: {m320}"
            assert m320["btnHeight"] <= 48, f"Toggle button wrapped to multiple lines at 320px: {m320}"
            assert m320["btnTop"] >= m320["barTop"] - 0.5 and m320["btnBottom"] <= m320["barBottom"] + 0.5, (
                f"Toggle button vertically clipped at 320px: {m320}"
            )
            assert m320["btnRight"] <= m320["barRight"] + 0.5, f"Toggle button horizontally clipped at 320px: {m320}"
            page.close()

            # 3. TMA light mode (html.fd-tma-light) at 390x844: token input contrast >= 4.5:1
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/*", _route_local)
            page.goto(f"http://127.0.0.1:{port}/tma.html", wait_until="load")
            page.wait_for_selector("#fd-auth-notification-slot:not([hidden])", timeout=5000)
            page.evaluate("() => document.documentElement.classList.add('fd-tma-light')")
            page.click("#fd-auth-toggle-drawer")
            page.wait_for_selector("#fd-auth-signin-drawer:not([hidden])", timeout=5000)

            light_contrast = page.eval_on_selector("#fd-auth-token-input", contrast_js)
            assert light_contrast["ratio"] >= 4.5, f"TMA light mode token input contrast < 4.5:1: {light_contrast}"

            browser.close()
    finally:
        server.shutdown()
        server.server_close()
