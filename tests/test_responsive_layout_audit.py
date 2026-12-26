"""Regression tests for compact mobile header, responsive Stage 00 drawer, Cockpit inspector tabs, and Stage 03 controls."""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"


def test_stage00_hides_backdrop_below_lg_and_expands_drawer_full_width() -> None:
    html = (DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html").read_text(encoding="utf-8")
    assert 'aria-hidden="true" class="hidden lg:flex' in html
    assert 'aria-label="Stage 00 Intake Drawer" class="w-full lg:max-w-2xl' in html


def test_cockpit_widens_inspector_drawer_and_tightens_tabs() -> None:
    html = (DASHBOARD_DIR / "spatialops_flight_deck" / "code.html").read_text(encoding="utf-8")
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
