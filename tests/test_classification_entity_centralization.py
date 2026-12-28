"""Regression tests for centralizing classification and entity handlers in the shared shell."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"

INDEX_HTML = DASHBOARD_DIR / "index.html"
FLIGHT_DECK_HTML = DASHBOARD_DIR / "pipeline.html"
STAGE_02_HTML = DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html"
STAGE_04_HTML = DASHBOARD_DIR / "stage_04_drive_catalog_architect" / "code.html"


def _extract_inline_scripts(html_path: Path) -> str:
    content = html_path.read_text(encoding="utf-8")
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", content, re.DOTALL)
    return "\n".join(blocks)


def _extract_function_body(source: str, func_name: str) -> str:
    match = re.search(rf"function\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{", source)
    assert match is not None, f"Function {func_name!r} not found"
    start = match.start()
    depth = 0
    for idx in range(match.end() - 1, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unbalanced braces while parsing {func_name!r}")


def test_no_inline_classification_or_entity_click_handlers() -> None:
    html_paths = [INDEX_HTML, FLIGHT_DECK_HTML, *sorted(DASHBOARD_DIR.glob("*/code.html"))]
    for html_path in html_paths:
        inline_js = _extract_inline_scripts(html_path)
        assert "getElementById('classification-toggle')" not in inline_js, (
            f"{html_path.relative_to(REPO_ROOT)} still defines an inline #classification-toggle handler"
        )
        assert 'getElementById("classification-toggle")' not in inline_js, (
            f"{html_path.relative_to(REPO_ROOT)} still defines an inline #classification-toggle handler"
        )
        assert "querySelectorAll('.entity-chip')" not in inline_js, (
            f"{html_path.relative_to(REPO_ROOT)} still defines an inline .entity-chip handler"
        )
        assert 'querySelectorAll(".entity-chip")' not in inline_js, (
            f"{html_path.relative_to(REPO_ROOT)} still defines an inline .entity-chip handler"
        )


def test_unrelated_inline_handlers_preserved() -> None:
    flight_deck_js = _extract_inline_scripts(FLIGHT_DECK_HTML)
    assert ".drawer-tab" in flight_deck_js
    assert "function toggleJsonPreview" in flight_deck_js
    assert ".stage-card" in flight_deck_js

    stage_02_js = _extract_inline_scripts(STAGE_02_HTML)
    assert ".deliv-row" not in stage_02_js
    assert "function updateDeliverableCount" not in stage_02_js

    stage_04_js = _extract_inline_scripts(STAGE_04_HTML)
    assert "catalog-version-toggle" not in stage_04_js


def test_shell_uses_single_synchronous_classification_handler() -> None:
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "hadInlineHandler" not in shell_js

    match = re.search(
        r"const classBtn = findClassificationButton\(\);.*?hydrateDynamicMatterDOM\(state\);",
        shell_js,
        re.DOTALL,
    )
    assert match is not None, "Could not locate classification setup block in flightdeck-shell.js"
    block = match.group(0)
    assert "setTimeout" not in block
    assert "applyClassificationVisuals(classBtn, state.isolated);" in block
    assert "classBtn.addEventListener('click'" in block
    assert "applyClassificationVisuals(classBtn, nextIso);" in block


def test_apply_classification_visuals_updates_all_page_elements() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    body = _extract_function_body(core_js, "applyClassificationVisuals")

    assert "material-symbols-outlined text-body-md text-secondary" in body
    assert "material-symbols-outlined text-body-md text-primary" in body
    assert "font-mono text-mono-sm text-secondary" in body
    assert "font-mono text-mono-sm text-tertiary" in body
    assert "qdrant04.className = isIsolated ? 'text-secondary' : 'text-success';" in body
    assert "getElementById('qdrant-firewall-box')" in body
    assert "bg-secondary-container border border-secondary" in body
    assert "bg-primary-container border border-primary" in body
    assert "getElementById('qdrant-firewall-text')" in body
    assert "verified chunks eligible for" in body
    assert "vectors are blocked from" in body
