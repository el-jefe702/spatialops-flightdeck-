"""Regression tests verifying consolidation of pricing, storage, and state mapping into flightdeck-core.js."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for frontend JS unit tests"
    res = subprocess.run(
        [NODE_BIN],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_single_source_of_truth_for_constants_storage_and_helpers() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    stage02_js = (ASSETS_DIR / "flightdeck-stage02.js").read_text(encoding="utf-8")
    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    index_html = (DASHBOARD_DIR / "index.html").read_text(encoding="utf-8")

    # Core defines canonical constants and helpers
    assert "const STORAGE_KEY_PREFIX = 'flightdeck_state_v2:';" in core_js
    assert "const STAGE_ROUTES = {" in core_js
    assert "function readRawState(" in core_js
    assert "function buildMatterStatePatch(" in core_js
    assert "function computeTierQuote(" in core_js

    # index.html loads flightdeck-core.js?v=2 before inline script and has no duplicates
    core_tag_pos = index_html.find('<script src="/assets/flightdeck-core.js?v=2"></script>')
    inline_script_pos = index_html.find("<script>\n    (function () {")
    assert core_tag_pos != -1, "index.html must load /assets/flightdeck-core.js?v=2"
    assert inline_script_pos != -1 and core_tag_pos < inline_script_pos
    assert "const STORAGE_KEY" not in index_html
    assert "const STAGE_ROUTES" not in index_html
    assert "const LP_STAGE_ROUTES" not in index_html
    assert "function loadLocal" not in index_html
    assert "function saveLocal" not in index_html
    assert "function getUrlMatterId" not in index_html
    assert "function buildMatterUrl" not in index_html
    assert "loadLocal(" not in index_html
    assert "saveLocal(" not in index_html
    assert "readRawState()" in index_html
    assert index_html.count("buildMatterStatePatch(") == 3

    # Pricing tier switch exists only in flightdeck-core.js
    for name, src in (
        ("flightdeck-shell.js", shell_js),
        ("flightdeck-stages.js", stages_js),
        ("flightdeck-stage02.js", stage02_js),
        ("flightdeck-actions.js", actions_js),
        ("index.html", index_html),
    ):
        assert "FULL_VALUE" not in src, f"Duplicate tier branch FULL_VALUE found in {name}"
        assert "OVERHEAD_FLOOR" not in src or name == "flightdeck-stages.js", (
            f"Unexpected OVERHEAD_FLOOR in {name}"
        )
    assert "computeTierQuote(" in shell_js
    assert "computeQuoteTotalsClient(" in stages_js
    assert len(re.findall(r"normalizedTier === 'FULL'", core_js)) == 1
    assert len(re.findall(r"\*\s*0\.75\s*\*\s*100", core_js + shell_js + stages_js)) == 1
    assert len(re.findall(r"\*\s*0\.50?\s*\*\s*100", core_js + shell_js + stages_js)) == 1

    # All seven matter-state mapping call sites delegate to buildMatterStatePatch
    assert shell_js.count("buildMatterStatePatch(") == 1
    assert stage02_js.count("buildMatterStatePatch(") == 1
    assert actions_js.count("buildMatterStatePatch(") == 2
    assert index_html.count("buildMatterStatePatch(") == 3


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_compute_tier_quote_and_resolve_matter_pricing_parity() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();
global.window = {{
  location: {{ pathname: '/', hash: '' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }}
}};
{core_js}

const tiers = ['FULL', 'FULL_VALUE', 'PARTNER_25', 'PARTNER', 'FF', 'FF_50', 'OVERHEAD', 'OVERHEAD_FLOOR', 'PILOT_ZERO', undefined];
const cases = [
  {{ full: 4800, floor: 1420 }},
  {{ full: 220, floor: 65 }},
  {{ full: 333.33, floor: 99.95 }},
  {{ full: 100.01, floor: 30.0 }}
];

const results = [];
for (const c of cases) {{
  for (const t of tiers) {{
    const direct = computeTierQuote(c.full, c.floor, t);
    const resolved = resolveMatterPricing({{
      entity: 'SpatialOps',
      full_value_usd: c.full,
      overhead_floor_usd: c.floor,
      pricing_tier: t,
      quote_breakdown: '{{}}'
    }});
    results.push({{
      full: c.full,
      floor: c.floor,
      tier: t || null,
      direct,
      resolvedDue: resolved.due,
      tierLabel: resolved.tierLabel
    }});
  }}
}}
process.stdout.write(JSON.stringify({{ results }}) + '\\n');
"""
    out = _run_node(script)
    for row in out["results"]:
        assert row["direct"] == row["resolvedDue"], f"Mismatch for {row}"

    # Spot-check rounding precision on 333.33
    by_key = {(r["full"], r["tier"]): r["direct"] for r in out["results"]}
    assert by_key[(333.33, "FULL")] == 333.33
    assert by_key[(333.33, "FULL_VALUE")] == 333.33
    assert by_key[(333.33, "PARTNER_25")] == 250.0  # Math.round(333.33 * 0.75 * 100) / 100 = 250
    assert by_key[(333.33, "FF_50")] == 166.67  # Math.round(333.33 * 0.50 * 100) / 100 = 166.67
    assert by_key[(333.33, "OVERHEAD_FLOOR")] == 99.95
    assert by_key[(333.33, "PILOT_ZERO")] == 0
    assert by_key[(100.01, "PARTNER_25")] == 75.01
    assert by_key[(100.01, "FF")] == 50.01


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_raw_storage_mode_and_build_matter_state_patch() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();
global.window = {{
  __FLIGHTDECK_TENANT_ID__: 'tenant-test',
  location: {{ pathname: '/', hash: '' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }}
}};
{core_js}

// Empty storage: loadState() returns defaults; readRawState() returns {{}}
const emptyDefault = loadState();
const emptyRaw = readRawState();
const emptyOpts = loadState({{ includeDefaults: false }});

// Offline fallback simulation from index.html
const offlineNick = emptyRaw.nickname || emptyRaw.matter_id || 'Pipeline Rail';
const offlineMid = emptyRaw.matter_id || 'LOCAL';

// Invalid JSON in storage
const storageKey = getTenantStorageKey();
window.localStorage.setItem(storageKey, '{{bad-json');
const badRaw = readRawState();

// Valid stored state
window.localStorage.setItem(storageKey, JSON.stringify({{ matter_id: 'MAT-20261225-007', nickname: 'Alpha' }}));
const populatedRaw = readRawState();

// buildMatterStatePatch with fallbackState (remote hydration pattern)
const fallback = {{ entity: 'FieldIT', isolated: false, selectedStage: '02' }};
const hydratedPatch = buildMatterStatePatch(
  {{ matter_id: 'MAT-20261225-007', nickname: 'Alpha', frozenRelease: 0 }},
  {{ pricing_tier: undefined, full_value_usd: undefined, webhookQueueCount: 7 }},
  fallback
);

// buildMatterStatePatch with overrides (FAILED_HARD / launchNewMatter pattern)
const failHardPatch = buildMatterStatePatch(
  {{ matter_id: 'MAT-20261225-007', entity: 'SLCreations', isolated: true, gates: {{ '02': 'FAILED_HARD' }} }},
  {{ selectedStage: '05', frozenRelease: true, lastRoute: STAGE_ROUTES['05'] }}
);

process.stdout.write(JSON.stringify({{
  emptyDefault,
  emptyRaw,
  emptyOpts,
  offlineNick,
  offlineMid,
  badRaw,
  populatedRaw,
  hydratedPatch,
  failHardPatch
}}) + '\\n');
"""
    out = _run_node(script)
    assert out["emptyDefault"]["matter_id"] == "MAT-20261216-001"
    assert out["emptyRaw"] == {}
    assert out["emptyOpts"] == {}
    assert out["offlineNick"] == "Pipeline Rail"
    assert out["offlineMid"] == "LOCAL"
    assert out["badRaw"] == {}
    assert out["populatedRaw"] == {"matter_id": "MAT-20261225-007", "nickname": "Alpha"}

    hp = out["hydratedPatch"]
    assert hp["matter_id"] == "MAT-20261225-007"
    assert hp["entity"] == "FieldIT"
    assert hp["isolated"] is False
    assert hp["selectedStage"] == "02"
    assert hp["frozenRelease"] is False
    assert hp["archived"] is False
    assert hp["gates"] == {}
    assert hp["webhookQueueCount"] == 7
    assert "pricing_tier" not in hp  # undefined stripped on JSON serialization

    fh = out["failHardPatch"]
    assert fh["matter_id"] == "MAT-20261225-007"
    assert fh["entity"] == "SLCreations"
    assert fh["isolated"] is True
    assert fh["selectedStage"] == "05"
    assert fh["frozenRelease"] is True
    assert fh["gates"] == {"02": "FAILED_HARD"}
    assert fh["lastRoute"] == "/stage_05_self_improvement_architect/code.html"
