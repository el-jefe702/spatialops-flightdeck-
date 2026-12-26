from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.db import DEFAULT_TRIAGE  # noqa: E402

DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
STAGE05_HTML = DASHBOARD_DIR / "stage_05_self_improvement_architect" / "code.html"
SHELL_JS = DASHBOARD_DIR / "assets" / "flightdeck-shell.js"
CORE_JS = DASHBOARD_DIR / "assets" / "flightdeck-core.js"
STAGES_JS = DASHBOARD_DIR / "assets" / "flightdeck-stages.js"
ACTIONS_JS = DASHBOARD_DIR / "assets" / "flightdeck-actions.js"


class _Stage05MarkupParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.triage_items: list[dict[str, str]] = []
        self.manifest_pre_ids: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        if tag.lower() == "div" and "triage-item" in classes:
            self.triage_items.append(attr_map)
        elif tag.lower() == "pre" and attr_map.get("id"):
            self.manifest_pre_ids.append(attr_map["id"])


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


def test_stage05_static_triage_rows_align_with_default_triage_and_manifest_id() -> None:
    parser = _Stage05MarkupParser()
    parser.feed(STAGE05_HTML.read_text(encoding="utf-8"))

    expected_ids = [row[0] for row in DEFAULT_TRIAGE]
    expected_priorities = [row[1] for row in DEFAULT_TRIAGE]

    actual_ids = [item.get("data-triage-id", "") for item in parser.triage_items]
    actual_priorities = [item.get("data-priority", "") for item in parser.triage_items]

    assert actual_ids == expected_ids, (
        f"Static Stage 05 .triage-item data-triage-id values {actual_ids!r} "
        f"must match backend.db.DEFAULT_TRIAGE {expected_ids!r}"
    )
    assert actual_priorities == expected_priorities
    assert "stage05-release-manifest" in parser.manifest_pre_ids


def test_render_triage_status_reconciles_rows_uses_scoped_badge_selector_and_syncs_manifest() -> None:
    shell_src = SHELL_JS.read_text(encoding="utf-8")
    body = _extract_js_function(shell_src, "renderTriageStatusFromRemote")

    # Outer badge selector must target only direct child span, not nested description spans
    assert "el.querySelector(':scope > span:last-child')" in body
    assert "el.querySelector('span:last-child')" not in body

    # Must match both exact triage IDs and matter-scoped "{matter_id}-{tid}" IDs, and prune stale rows
    assert "endsWith('-' + itemId)" in body
    assert "item.remove()" in body

    # Must compute live P1, P2, P3 open counts, update third summary card, and rewrite manifest
    assert "summaryCards[2]" in body
    assert "stage05-release-manifest" in body
    assert "triage_counts: { P1: p1Open, P2: p2Open, P3: p3Open }" in body

    # Must re-apply active .triage-filter and keep Release .zip link synced
    assert ".triage-filter[aria-pressed=\"true\"]" in body
    assert "fd-download-bundle-btn" in body

    # hydrateDynamicMatterDOM should also keep manifest metadata and bundle href synced
    core_src = CORE_JS.read_text(encoding="utf-8")
    hydrate_body = _extract_js_function(core_src, "hydrateDynamicMatterDOM")
    assert "stage05-release-manifest" in hydrate_body
    assert "fd-download-bundle-btn" in hydrate_body


def test_render_rsi_joins_reports_with_real_newlines() -> None:
    stages_src = STAGES_JS.read_text(encoding="utf-8")
    body = _extract_js_function(stages_src, "renderRSI")

    assert ".join('\\\\n')" not in body, "renderRSI must not join report lines with escaped \\\\n literals"
    assert ".join('\\n')" in body
    assert "RSI AUDIT REPORT" in body
    assert "RSI ACTIONS REPORT" in body


def test_stage05_freeze_and_ship_replaces_900ms_redirect_with_inline_confirmation() -> None:
    actions_src = ACTIONS_JS.read_text(encoding="utf-8")
    start = actions_src.index("if (path.includes('stage_05_self_improvement_architect'))")
    stage05_block = actions_src[start : actions_src.index("function wireMatterSwitcher()", start)]

    assert "window.location.href = STAGE_ROUTES.rail" not in stage05_block, (
        "Freeze v1.1 & Ship must not auto-redirect to STAGE_ROUTES.rail"
    )
    assert "900" not in stage05_block
    assert "stage05-ship-confirmation" in stage05_block
    assert "Return to Pipeline Rail" in stage05_block
    assert "STAGE_ROUTES.rail" in stage05_block
    assert "fd-download-bundle-btn" in stage05_block
