"""Regression tests for Ligne Claire flatness, chrome cleanup, entity parity, and plain operational copy."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
POLISH_CSS = ASSETS_DIR / "flightdeck-polish.css"
INDEX_HTML = DASHBOARD_DIR / "index.html"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
STAGE02_JS = ASSETS_DIR / "flightdeck-stage02.js"
STAGE02C_HTML = DASHBOARD_DIR / "stage_02c_pre_compile_qa_colab_status" / "code.html"


def test_polish_css_has_no_infinite_animations_or_drop_shadows() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")

    for banned_keyframe in (
        "fd-card-cyan-pulse",
        "fd-card-brake-pulse",
        "fd-compass-spin",
        "fd-hud-pulse",
        "fd-beacon-ping",
        "fd-flow-dash",
    ):
        assert banned_keyframe not in css, f"Removed keyframe {banned_keyframe} still present in flightdeck-polish.css"

    # Only explicit `box-shadow: none;` is permitted
    for match in re.finditer(r"box-shadow\s*:\s*([^;]+);", css):
        assert match.group(1).strip() == "none", f"Unexpected box-shadow: {match.group(0)}"

    # No decorative infinite loops (only functional loading .fd-spinner may spin infinitely)
    css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    for line in css_no_comments.splitlines():
        if "infinite" in line:
            assert "fd-spin" in line, f"Unexpected infinite animation in flightdeck-polish.css: {line.strip()}"

    assert "drop-shadow(" not in css
    assert "backdrop-filter:" not in css

    # WCAG AA focus rings and tabular-nums preserved
    assert ":focus-visible" in css
    assert "font-variant-numeric: tabular-nums;" in css


def test_launchpad_index_html_is_flat_and_uses_overflow_menu_and_plain_copy() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

    # Flatness: no radial glow, backdrop-filter, scanline bar, rotating reticles, drop shadows, or infinite loops
    assert "radial-gradient(" not in html
    assert "backdrop-filter" not in html
    assert "fd-lp-glow-cyan" not in html
    assert "fd-scanline-bar" not in html
    assert "fd-reticle-outer" not in html
    assert "fd-reticle-inner" not in html
    assert "fd-landing-compass" not in html
    assert "@keyframes" not in html
    assert "drop-shadow-" not in html
    assert "shadow-[" not in html

    # No hardcoded demo matter ID in index.html or pipeline.html
    assert "MAT-20261216-001" not in html
    pipeline_html = (DASHBOARD_DIR / "pipeline.html").read_text(encoding="utf-8")
    assert "MAT-20261216-001" not in pipeline_html

    # Setup & Billing consolidated into a compact hidden two-tab modal with single topbar trigger
    assert 'id="onboarding-billing-modal"' in html
    assert 'aria-controls="onboarding-billing-modal"' in html
    assert 'id="onboarding-dismiss-btn"' in html
    assert 'id="tab-getting-started"' in html
    assert 'id="tab-fieldit-billing"' in html
    assert 'id="panel-getting-started"' in html
    assert 'id="panel-fieldit-billing"' in html
    assert 'id="onboarding-steps-list"' in html
    assert 'id="billing-onboarding-panel"' in html
    assert 'id="first-run-checklist"' not in html
    assert 'id="launchpad-onboarding-card"' not in html
    assert 'id="onboarding-restore-btn"' not in html
    assert 'id="launchpad-archived"' not in html

    # entitySelect declared before applyDefaultLaunchpadIdentity / applyTenantBrandToLaunchpad
    entity_decl_pos = html.find("const entitySelect = document.getElementById('new-matter-entity');")
    default_id_pos = html.find("function applyDefaultLaunchpadIdentity()")
    tenant_brand_pos = html.find("function applyTenantBrandToLaunchpad(")
    assert entity_decl_pos != -1
    assert default_id_pos != -1 and entity_decl_pos < default_id_pos
    assert tenant_brand_pos != -1 and entity_decl_pos < tenant_brand_pos

    # Explicit aria-label on all portfolio entity filter chip buttons
    chips_match = re.search(r'<div id="launchpad-entity-chips".*?</div>', html, re.DOTALL)
    assert chips_match is not None
    chip_buttons = re.findall(r"<button\b[^>]*>", chips_match.group(0))
    assert len(chip_buttons) >= 6
    for btn_tag in chip_buttons:
        assert 'aria-label="' in btn_tag, f"Portfolio filter chip missing aria-label: {btn_tag}"

    # Compact More overflow menu houses /api/esp32/hud
    assert 'id="lp-more-menu-btn"' in html
    assert 'id="lp-more-menu"' in html
    menu_match = re.search(r'<div id="lp-more-menu".*?</div>', html, re.DOTALL)
    assert menu_match is not None
    assert '/api/esp32/hud' in menu_match.group(0)
    # Ensure no top-level /api/esp32/hud link outside the overflow menu
    html_without_menu = html.replace(menu_match.group(0), "")
    assert '/api/esp32/hud' not in html_without_menu

    # All five canonical ENTITY_DISPLAY entities present in #new-matter-entity
    core_js = CORE_JS.read_text(encoding="utf-8")
    entity_block = re.search(r"const ENTITY_DISPLAY\s*=\s*\{(.*?)\};", core_js, re.DOTALL)
    assert entity_block is not None
    canonical_entities = re.findall(r"'([^']+)'\s*:", entity_block.group(1))
    assert len(canonical_entities) == 5
    assert "FieldIT-WhiteLabel" in canonical_entities

    select_match = re.search(r'<select[^>]*id="new-matter-entity"[^>]*>(.*?)</select>', html, re.DOTALL)
    assert select_match is not None
    option_values = re.findall(r'<option value="([^"]+)">', select_match.group(1))
    assert option_values == canonical_entities

    # Accurate shortcut hint
    assert "Ctrl/Cmd+Enter" in html
    assert "[ENTER] Launch" not in html

    # Plain operational copy (no internal stack jargon in user-facing labels)
    for jargon in ("SQLITE-WAL", "SQLite WAL", "RSI GEN", "PROBING /API/HEALTH", "Fetching /api/matters"):
        assert jargon not in html, f"Internal jargon {jargon!r} still present in index.html"


def test_shell_stepper_no_dual_highlight_and_accurate_brand_tooltip() -> None:
    shell_js = SHELL_JS.read_text(encoding="utf-8")

    # No top-level ESP32-P4 HUD link in pipeline stepper
    assert "/api/esp32/hud" not in shell_js

    # refreshStepperVisuals must not highlight stage pills when viewing Rail
    refresh_match = re.search(
        r"function refreshStepperVisuals\(state\)\s*\{.*?(?=\nfunction |\Z)",
        shell_js,
        re.DOTALL,
    )
    assert refresh_match is not None
    refresh_body = refresh_match.group(0)
    assert "currentView === 'rail' && state && state.selectedStage === key" not in refresh_body
    assert "const isCurrent = currentView === key;" in refresh_body

    # Brand tooltip matches single-click navigation (no broken dblclick promise)
    assert "Double-click" not in shell_js
    assert "Return to Flightdeck Launchpad" in shell_js
    assert "Scroll to top of Flightdeck Launchpad" in shell_js


def test_actions_moves_remove_and_hud_into_overflow_menu() -> None:
    actions_js = ACTIONS_JS.read_text(encoding="utf-8")

    assert "id = 'fd-more-menu-btn'" in actions_js
    assert "id = 'fd-more-menu'" in actions_js
    assert "moreMenu.appendChild(hudLink);" in actions_js
    assert "moreMenu.appendChild(removeBtn);" in actions_js
    assert "wrap.appendChild(removeBtn);" not in actions_js
    assert "hudLink.href = '/api/esp32/hud';" in actions_js
    assert "authFetch('/api/matter/remove'" in actions_js


def test_stage02_and_stage02c_use_plain_copy_without_script_or_windows_paths() -> None:
    stage02c_html = STAGE02C_HTML.read_text(encoding="utf-8")
    assert "precompile_qa_stitch.py" not in stage02c_html
    assert "Pre-Compile Quality Checks" in stage02c_html

    stage02_js = STAGE02_JS.read_text(encoding="utf-8")
    assert "C:\\\\" not in stage02_js
    assert "Matter workspace" in stage02_js
