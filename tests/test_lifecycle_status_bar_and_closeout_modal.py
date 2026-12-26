"""Regression tests for the persistent Matter Lifecycle Status Bar, Closeout Modal,
inspector archive redirect, and Launchpad lifecycle filter strip."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
POLISH_CSS = ASSETS_DIR / "flightdeck-polish.css"
INDEX_HTML = DASHBOARD_DIR / "index.html"


def _extract_js_function(source: str, func_name: str) -> str:
    match = re.search(rf"function\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{", source)
    assert match is not None, f"Could not find function {func_name}"
    start = match.start()
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for idx in range(match.end() - 1, len(source)):
        ch = source[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\" and (in_single or in_double):
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return source[start : idx + 1]
    raise AssertionError(f"Unbalanced braces in function {func_name}")


def test_lifecycle_status_bar_mounts_on_stage04_stage05_and_launchpad() -> None:
    shell_js = SHELL_JS.read_text(encoding="utf-8")

    surface_fn = _extract_js_function(shell_js, "isLifecycleSurfacePath")
    assert "isMainFlightDeckPath()" in surface_fn
    assert "stage_04_drive_catalog_architect" in surface_fn
    assert "stage_05_self_improvement_architect" in surface_fn

    stepper_fn = _extract_js_function(shell_js, "mountPipelineStepper")
    assert "mountLifecycleStatusBar();" in stepper_fn

    mount_fn = _extract_js_function(shell_js, "mountLifecycleStatusBar")
    assert "fd-lifecycle-status-bar" in mount_fn
    assert "fd-lifecycle-pill" in mount_fn
    assert "fd-lifecycle-closeout-btn" in mount_fn
    assert "fd-lifecycle-reopen-btn" in mount_fn
    assert "Closeout & Archive" in mount_fn
    assert "Reopen Matter" in mount_fn

    lifecycle_fn = _extract_js_function(shell_js, "computeMatterLifecycleState")
    assert "Boolean(s.archived)" in lifecycle_fn
    assert "Boolean(s.frozenRelease)" in lifecycle_fn
    assert "SHIPPED_V1_1" in lifecycle_fn
    assert "'ARCHIVED'" in lifecycle_fn
    assert "'FROZEN'" in lifecycle_fn
    assert "'ACTIVE'" in lifecycle_fn

    core_js = CORE_JS.read_text(encoding="utf-8")
    save_fn = _extract_js_function(core_js, "saveState")
    assert "__fdRefreshLifecycleBar" in save_fn


def test_closeout_modal_checklist_and_existing_endpoint_wiring() -> None:
    shell_js = SHELL_JS.read_text(encoding="utf-8")

    readiness_fn = _extract_js_function(shell_js, "computeCloseoutReadiness")
    assert "gates['04']" in readiness_fn
    assert "[CLIENT-ISOLATED]" in readiness_fn
    assert "INTERNAL" in readiness_fn
    assert "Stage 04 Drive Catalog committed" in readiness_fn
    assert "Stage 05 P1 blockers" in readiness_fn

    modal_fn = _extract_js_function(shell_js, "openMatterCloseoutModal")
    assert "fd-closeout-modal-backdrop" in modal_fn
    assert 'role="dialog"' in modal_fn
    assert 'aria-modal="true"' in modal_fn
    assert "Pre-Closeout Deliverable Readiness Checklist" in modal_fn
    assert "fd-closeout-waive-p1" in modal_fn
    assert "fd-closeout-freeze-btn" in modal_fn
    assert "fd-closeout-archive-btn" in modal_fn
    assert "fd-closeout-reopen-confirm-btn" in modal_fn
    assert "fd-closeout-unfreeze-checkbox" in modal_fn
    assert "fd-closeout-fail-hard-btn" in modal_fn
    assert "fd-closeout-fail-confirm" in modal_fn
    assert "'/api/state'" in modal_fn
    assert "'/api/matter/fail_hard'" in modal_fn
    assert "'SHIPPED_V1_1'" in modal_fn
    assert "archived: true" in modal_fn
    assert "archived: false" in modal_fn
    assert "frozenRelease: true" in modal_fn
    assert "frozenRelease: false" in modal_fn


def test_inspector_archive_btn_redirects_to_closeout_modal() -> None:
    shell_js = SHELL_JS.read_text(encoding="utf-8")
    inspector_fn = _extract_js_function(shell_js, "mountInspectorEntityMetadata")

    archive_handler_match = re.search(
        r"archiveBtn\.addEventListener\('click',\s*function\s*\(\)\s*\{.*?\n  \}\);",
        inspector_fn,
        re.DOTALL,
    )
    assert archive_handler_match is not None, "archiveBtn click handler not found"
    handler_body = archive_handler_match.group(0)
    assert "openMatterCloseoutModal" in handler_body
    assert "saveState(" not in handler_body, "#fd-inspector-archive-btn must not toggle archived directly"


def test_launchpad_has_lifecycle_filter_strip_and_inline_closeout_reopen() -> None:
    index_html = INDEX_HTML.read_text(encoding="utf-8")

    assert 'id="launchpad-lifecycle-filters"' in index_html
    assert 'data-lp-archived="0"' in index_html
    assert 'data-lp-archived="1"' in index_html
    assert 'data-lp-archived="all"' in index_html
    assert "params.set('archived', lpState.archivedMode || '0')" in index_html
    assert "fd-lp-lifecycle-btn" in index_html
    assert "openMatterCloseoutModal" in index_html
    assert "window.__fdRefreshLaunchpadMatters = loadLaunchpadMatters" in index_html


def test_lifecycle_css_preserves_ligne_claire_flatness() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")
    assert ".fd-lifecycle-bar" in css
    assert ".fd-closeout-panel" in css
    assert ".fd-lp-lifecycle-strip" in css
    assert ".fd-lp-lifecycle-btn" in css
