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
