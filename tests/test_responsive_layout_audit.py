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

    stage04_html = (DASHBOARD_DIR / "stage_04_drive_catalog_architect" / "code.html").read_text(encoding="utf-8")
    assert 'id="dossier-row" class="p-md rounded bg-secondary-container border border-secondary flex flex-wrap items-center justify-between gap-sm"' in stage04_html
    assert stage04_html.count("flex flex-wrap items-center justify-between gap-sm") >= 5
    assert stage04_html.count("min-w-0 break-words") >= 5
    assert stage04_html.count("shrink-0") >= 5

