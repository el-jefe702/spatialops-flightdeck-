"""Tests for Launchpad onboarding checklist, shared entity starter templates, entity parity, and demo badge."""
from __future__ import annotations

import json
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
    nginx = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    matches = re.findall(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', nginx)
    for policy in matches:
        if "base-uri 'self'" in policy:
            return policy
    raise AssertionError("HTML Content-Security-Policy directive not found in nginx.conf")


def test_onboarding_templates_demo_badge_e2e_playwright(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end browser verification of Launchpad onboarding, templates, demo badge, and modal parity."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    import db
    from backend import app as flightdeck_app

    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    db.init_db()
    db.upsert_subscription(
        "default",
        "fieldit_pro",
        stripe_customer_id="cus_e2e_seed",
        stripe_subscription_id="sub_e2e_seed",
        status="active",
        seat_count=5,
        active_seats=1,
        provisioned=True,
    )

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

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()

            # 1. Fresh browser lands on Launchpad
            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_selector("#launchpad-onboarding-card:not([hidden])")
            assert page.locator("#onboarding-progress-pill").text_content() == "0 / 4 complete"

            # Verify entity options on Launchpad
            lp_values = page.locator("#new-matter-entity option").evaluate_all(
                "els => els.map(e => e.value)"
            )
            assert lp_values == EXPECTED_ENTITIES

            # Verify Sample Data badge is visible on MAT-20261216-001 and Remove Sample is disabled
            assert page.locator("#resume-sample-badge").is_visible()
            assert "Sample Data" in (page.locator("#resume-sample-badge").text_content() or "")
            assert page.locator("#recent-matters-list .fd-sample-badge").first.is_visible()

            rm_resume_btn = page.locator("#btn-remove-sample")
            assert rm_resume_btn.is_disabled()
            assert "Create at least one real matter" in (rm_resume_btn.get_attribute("title") or "")
            rm_list_btn = page.locator("#recent-matters-list button[data-remove-sample]").first
            assert rm_list_btn.is_disabled()

            # 2. Switch entity to FieldIT-WhiteLabel and verify starter template chips update
            page.select_option("#new-matter-entity", "FieldIT-WhiteLabel")
            assert page.locator("#launchpad-template-entity").text_content() == "FieldIT-WhiteLabel"
            wl_chips = page.locator("#launchpad-template-chips .fd-template-chip")
            assert wl_chips.count() == 3
            assert "White-Label MSP Dispatch" in (wl_chips.nth(0).text_content() or "")

            # Click starter template chip -> populates brief textarea and marks onboarding steps
            wl_chips.nth(0).click()
            brief_val = page.locator("#new-matter-brief").input_value()
            assert "Partner-branded on-site network" in brief_val
            assert page.locator("#new-matter-iso-btn").get_attribute("data-isolated") == "true"
            assert page.locator("#onboarding-progress-pill").text_content() == "2 / 4 complete"

            # Also verify an internal template toggles isolation to false
            page.select_option("#new-matter-entity", "SpatialOps")
            page.locator("#launchpad-template-chips .fd-template-chip").nth(1).click()
            assert page.locator("#new-matter-iso-btn").get_attribute("data-isolated") == "false"

            # Switch back to FieldIT-WhiteLabel and create a real matter
            page.select_option("#new-matter-entity", "FieldIT-WhiteLabel")
            page.locator("#launchpad-template-chips .fd-template-chip").nth(0).click()
            with page.expect_navigation(url=re.compile(r"stage_00_intake_router_canonical_json")):
                page.locator("#btn-new-matter").click()

            # 3. On Stage 00, open in-app + New modal and verify entity parity + template chips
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

            # 4. Return to Launchpad -> checklist shows 3/4 complete and Remove Sample is enabled
            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_selector("#recent-matters-list button[data-remove-sample]")
            assert page.locator("#onboarding-progress-pill").text_content() == "3 / 4 complete"

            rm_list_btn = page.locator("#recent-matters-list button[data-remove-sample]").first
            assert rm_list_btn.is_enabled()

            # Click Remove Sample -> succeeds via POST /api/matter/remove
            rm_list_btn.click()
            page.wait_for_function(
                "() => !document.querySelector('#recent-matters-list button[data-mid=\"MAT-20261216-001\"]')"
            )
            assert page.locator("#onboarding-progress-pill").text_content() == "4 / 4 complete"
            assert page.locator("#recent-matters-list .fd-sample-badge").count() == 0

            # 5. Dismiss onboarding checklist and verify persistence across reload
            page.locator("#onboarding-dismiss-btn").click()
            assert page.locator("#launchpad-onboarding-card").is_hidden()
            stored = json.loads(
                page.evaluate("() => localStorage.getItem('spatialops_flightdeck_onboarding_v1')")
            )
            assert stored["dismissed"] is True

            page.reload(wait_until="networkidle")
            assert page.locator("#launchpad-onboarding-card").is_hidden()
            assert page.locator("#onboarding-restore-btn").is_visible()

            browser.close()
    finally:
        server.shutdown()
        server.server_close()
