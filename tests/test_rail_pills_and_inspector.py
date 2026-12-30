"""Regression tests for Pipeline Rail read-only status pills, live inspector hydration,
Approve Gate routing, Stage 02c verdict badge, and Stage 04 Refresh File Tree."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
RAIL_HTML = DASHBOARD_DIR / "pipeline.html"
STAGE02C_HTML = DASHBOARD_DIR / "stage_02c_pre_compile_qa_colab_status" / "code.html"
STAGE04_HTML = DASHBOARD_DIR / "stage_04_drive_catalog_architect" / "code.html"
CORE_JS = DASHBOARD_DIR / "assets" / "flightdeck-core.js"
SHELL_JS = DASHBOARD_DIR / "assets" / "flightdeck-shell.js"
ACTIONS_JS = DASHBOARD_DIR / "assets" / "flightdeck-actions.js"


class _ElementByIdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, tuple[str, dict[str, str]]] = {}
        self.buttons: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        el_id = attr_map.get("id")
        if el_id:
            self.by_id[el_id] = (tag_l, attr_map)
        if tag_l == "button":
            self.buttons.append(attr_map)


def _parse(path: Path) -> _ElementByIdParser:
    parser = _ElementByIdParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


def test_rail_replaces_unpersisted_switches_and_removes_voice_interview() -> None:
    content = RAIL_HTML.read_text(encoding="utf-8")
    parsed = _parse(RAIL_HTML)

    for removed_id in ("prework-lock-switch", "pilot-zero-switch", "freeze-ship-switch"):
        assert removed_id not in parsed.by_id, f"Unpersisted switch #{removed_id} must be removed"
    assert "toggleSwitch" not in content, "Local toggleSwitch() helper must be removed"
    assert "Voice Interview" not in content, "Redundant Voice Interview button on Stage 01 card must be removed"

    for pill_id in ("prework-lock-pill", "pilot-zero-pill", "freeze-ship-pill"):
        assert pill_id in parsed.by_id, f"Read-only status pill #{pill_id} missing"
        tag, attrs = parsed.by_id[pill_id]
        assert tag == "span", f"#{pill_id} must be a non-interactive <span>, got <{tag}>"
        assert attrs.get("role") != "switch", f"#{pill_id} must not be a switch"
        assert "onclick" not in attrs, f"#{pill_id} must not have an onclick handler"


def test_shell_hydrates_rail_pills_inspector_tabs_and_routes_to_next_stage() -> None:
    shell_js = SHELL_JS.read_text(encoding="utf-8")

    # Rail status pills hydrated from live state
    assert "prework-lock-pill" in shell_js
    assert "pilot-zero-pill" in shell_js
    assert "freeze-ship-pill" in shell_js

    # Inspector hydrates all 4 tabs from live state, /api/stage02/files, and /api/events
    assert "window.__fdHydrateRailInspector = hydrateRailInspector" in shell_js
    assert "/api/stage02/files" in shell_js
    assert "/api/events" in shell_js
    assert "renderInspectorChecklist" in shell_js
    assert "renderInspectorArtifacts" in shell_js
    assert "renderInspectorLogs" in shell_js

    # Approve Gate & Advance routes to nextStage and handles 'rail'
    approve_match = re.search(
        r"approveBtn\.addEventListener\('click',\s*function\s*\(\)\s*\{.*?\n    \}\);",
        shell_js,
        re.DOTALL,
    )
    assert approve_match is not None, "approveBtn handler not found in flightdeck-shell.js"
    approve_block = approve_match.group(0)
    assert "STAGE_ROUTES[nextStage] || STAGE_ROUTES[activeStage]" in approve_block
    assert "if (nextStage === 'rail')" in approve_block


def test_stage02c_uses_readonly_verdict_badge_without_mock_stdout_toggle() -> None:
    content = STAGE02C_HTML.read_text(encoding="utf-8")
    parsed = _parse(STAGE02C_HTML)

    assert "qa-verdict-toggle" not in parsed.by_id, "Clickable #qa-verdict-toggle must be removed"
    assert "qa-verdict-badge" in parsed.by_id, "Read-only #qa-verdict-badge must exist"
    tag, attrs = parsed.by_id["qa-verdict-badge"]
    assert tag == "span", f"#qa-verdict-badge must be a <span>, got <{tag}>"
    assert "cursor-pointer" not in attrs.get("class", "")

    assert "MAT-20261216-001_Deliverable_v1.1.typ" not in content
    assert "PIPELINE HALTED: broken draft prevented from compiling" not in content

    core_js = CORE_JS.read_text(encoding="utf-8")
    assert "function refreshStage02cVerdictBadge(" in core_js
    assert "gates['02c']" in core_js


def test_stage04_replaces_noop_purge_with_live_refresh_file_tree() -> None:
    html = STAGE04_HTML.read_text(encoding="utf-8")
    actions_js = ACTIONS_JS.read_text(encoding="utf-8")

    assert "Purge &amp; Re-Scan Tree" not in html
    assert "Refresh File Tree" in html
    assert 'id="stage04-folder-preview-list"' in html

    assert "Purge & Re-Scan Tree" not in actions_js
    assert "Drive tree re-scanned · 0 new duplicates detected" not in actions_js
    assert "Refresh File Tree" in actions_js
    assert "/api/stage02/files?matter_id=" in actions_js


def test_stage01b_rail_badge_inspector_and_mobile_grid_contracts() -> None:
    import json
    import shutil
    import subprocess

    parsed_rail = _parse(RAIL_HTML)
    assert "mom-rail-badge" in parsed_rail.by_id, "#mom-rail-badge missing in pipeline.html"
    tag, attrs = parsed_rail.by_id["mom-rail-badge"]
    assert tag == "span"
    assert attrs.get("data-status-pill") == "01b-verdict"
    assert "bg-surface-container" in attrs.get("class", "")

    stage01_html = (DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html").read_text(encoding="utf-8")
    assert 'class="grid grid-cols-1 sm:grid-cols-2 gap-sm font-mono text-mono-sm tabular-nums"' in stage01_html

    node = shutil.which("node")
    if node is None:
        return

    script = f"""
const fs = require('fs');
const vm = require('vm');
const assets = {json.dumps(str(DASHBOARD_DIR / 'assets'))};

function makeEl(tag, id) {{
  const attrs = {{}};
  return {{
    tagName: tag.toUpperCase(), id: id || '', className: '', textContent: '',
    dataset: {{}}, style: {{}}, children: [],
    classList: {{ add() {{}}, remove() {{}}, contains() {{ return false; }} }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return k in attrs ? attrs[k] : null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}},
    appendChild(c) {{ this.children.push(c); return c; }}
  }};
}}

const byId = {{}};
const momBadge = makeEl('span', 'mom-rail-badge');
byId['mom-rail-badge'] = momBadge;

const doc = {{
  getElementById: (id) => byId[id] || null,
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: (t) => makeEl(t),
  addEventListener: () => {{}},
  body: makeEl('body'),
  documentElement: makeEl('html'),
}};
const sandbox = {{
  console, Date, Math, JSON, Object, Array, Number, String, Boolean, Set, Map, RegExp, Error, Promise,
  URLSearchParams, setTimeout, clearTimeout,
  document: doc,
  localStorage: {{ _d: {{}}, getItem(k) {{ return this._d[k] || null; }}, setItem(k, v) {{ this._d[k] = String(v); }}, removeItem(k) {{ delete this._d[k]; }} }},
  sessionStorage: {{ _d: {{}}, getItem(k) {{ return this._d[k] || null; }}, setItem(k, v) {{ this._d[k] = String(v); }}, removeItem(k) {{ delete this._d[k]; }} }},
  location: {{ pathname: '/pipeline.html', search: '', hash: '', href: 'http://localhost/pipeline.html', origin: 'http://localhost' }},
  navigator: {{ onLine: true }},
  history: {{ replaceState() {{}}, pushState() {{}} }},
  addEventListener() {{}},
  dispatchEvent() {{}},
  CustomEvent: function (t, o) {{ this.type = t; this.detail = o && o.detail; }},
}};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(assets + '/flightdeck-core.js', 'utf8'), sandbox, {{ filename: 'flightdeck-core.js' }});
vm.runInContext(fs.readFileSync(assets + '/flightdeck-shell.js', 'utf8'), sandbox, {{ filename: 'flightdeck-shell.js' }});

const emptyState = {{ matter_id: '', entity: 'SpatialOps', isolated: false, gates: {{}}, viability_score: 88, viability_factors: {{ margin: 90 }} }};
sandbox.refreshRailGateBadges(emptyState);
const emptyOut = {{
  badgeText: momBadge.textContent,
  badgeClass: momBadge.className,
  stageJson: sandbox.buildInspectorStageJson('01b', emptyState, null),
}};

const unscoredState = {{ matter_id: 'MAT-20261230-001', entity: 'SpatialOps', isolated: false, gates: {{}}, viability_score: null, viability_factors: null }};
sandbox.refreshRailGateBadges(unscoredState);
const unscoredOut = {{
  badgeText: momBadge.textContent,
  badgeClass: momBadge.className,
  rows: sandbox.buildInspectorChecklistRows('01b', unscoredState, null),
  stageJson: sandbox.buildInspectorStageJson('01b', unscoredState, null),
}};

const passState = {{
  matter_id: 'MAT-20261230-001', entity: 'SpatialOps', isolated: false,
  gates: {{ '01b': 'PILOT_PASS' }},
  viability_score: 79.3,
  viability_factors: {{ margin: 82, repeatability: 78, speed: 75 }},
}};
sandbox.refreshRailGateBadges(passState);
const passOut = {{
  badgeText: momBadge.textContent,
  badgeClass: momBadge.className,
  stageJson: sandbox.buildInspectorStageJson('01b', passState, null),
}};

const holdZeroState = {{
  matter_id: 'MAT-20261230-001', entity: 'SpatialOps', isolated: false,
  gates: {{ '01b': 'HOLD_REVIEW' }},
  viability_score: 0,
  viability_factors: {{ margin: 0, repeatability: 0, speed: 0 }},
}};
sandbox.refreshRailGateBadges(holdZeroState);
const holdZeroOut = {{
  badgeText: momBadge.textContent,
  badgeClass: momBadge.className,
  stageJson: sandbox.buildInspectorStageJson('01b', holdZeroState, null),
}};

process.stdout.write(JSON.stringify({{
  defaultStatus: vm.runInContext("RAIL_STAGE_META['01b'].defaultStatus", sandbox),
  emptyOut, unscoredOut, passOut, holdZeroOut,
}}) + '\\n');
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout.strip().splitlines()[-1])

    assert data["defaultStatus"] == "PENDING"
    assert data["emptyOut"]["badgeText"] == "AWAITING SCORE"
    assert "bg-surface-container" in data["emptyOut"]["badgeClass"]
    assert data["emptyOut"]["stageJson"]["gate_verdict"] == "NO_MATTER"
    assert data["emptyOut"]["stageJson"]["viability_score"] is None
    assert data["emptyOut"]["stageJson"]["viability_factors"] is None

    assert data["unscoredOut"]["badgeText"] == "NOT RUN · PENDING"
    assert "bg-surface-container" in data["unscoredOut"]["badgeClass"]
    assert data["unscoredOut"]["rows"][0]["badge"] == "PENDING"
    assert data["unscoredOut"]["rows"][0]["tone"] == "muted"
    assert data["unscoredOut"]["stageJson"]["gate_verdict"] == "PENDING"
    assert data["unscoredOut"]["stageJson"]["viability_score"] is None
    assert data["unscoredOut"]["stageJson"]["viability_factors"] is None

    assert data["passOut"]["badgeText"] == "79.3 / 100 · PILOT PASS"
    assert "bg-tertiary-container" in data["passOut"]["badgeClass"]
    assert data["passOut"]["stageJson"]["viability_score"] == 79.3
    assert data["passOut"]["stageJson"]["viability_factors"] == {"margin": 82, "repeatability": 78, "speed": 75}

    assert data["holdZeroOut"]["badgeText"] == "0.0 / 100 · HOLD REVIEW"
    assert "bg-secondary-container" in data["holdZeroOut"]["badgeClass"]
    assert "text-on-secondary-container" in data["holdZeroOut"]["badgeClass"]
    assert "border-secondary" in data["holdZeroOut"]["badgeClass"]
    assert data["holdZeroOut"]["stageJson"]["viability_score"] == 0
    assert data["holdZeroOut"]["stageJson"]["viability_factors"] == {"margin": 0, "repeatability": 0, "speed": 0}
