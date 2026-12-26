"""Regression tests for atomic matter resets and Stage 01/02 dirty-edit guards."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"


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


def _run_node(script: str) -> dict:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")
    res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip())


def test_reset_matter_state_clears_all_prior_matter_fields() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();
global.window = {{
  __FLIGHTDECK_TENANT_ID__: 'tenant-alpha',
  location: {{ pathname: '/spatialops_flight_deck/code.html', hash: '' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }}
}};
{core_js}

// Seed rich state for Matter A
saveLocalOnly({{
  matter_id: 'MAT-20261216-001',
  nickname: 'Quoted Rig',
  entity: 'SpatialOps',
  pricing_tier: 'FULL',
  full_value_usd: 9500,
  overhead_floor_usd: 2500,
  quote_usd: 9500,
  quote_breakdown: JSON.stringify({{ design_hrs: 50 }}),
  discovery_json: JSON.stringify({{ questions: [{{ id: 'SPEC-01', question: 'Material?', answer: '6061-T6' }}] }}),
  revision: 'v1.4',
  gates: {{ '00': 'LOCKED', '01': 'SPECS_LOCKED', '03-m1': 'APPROVED' }}
}});

// Switch atomically to fresh Matter B (even if caller passes stale fields)
const after = resetMatterState({{
  matter_id: 'MAT-20261225-002',
  nickname: '',
  intake_summary: '',
  entity: 'SLCreations',
  isolated: true,
  selectedStage: '00',
  frozenRelease: false,
  gates: {{}},
  pricing_tier: 'FULL',
  full_value_usd: 9500,
  overhead_floor_usd: 2500,
  quote_usd: 9500,
  quote_breakdown: 'stale',
  discovery_json: 'stale',
  revision: 'v9.9'
}});

const persisted = JSON.parse(window.localStorage.getItem(getTenantStorageKey()));
const pricing = resolveMatterPricing(persisted);
console.log(JSON.stringify({{ after, persisted, pricingFull: pricing.full, pricingFloor: pricing.floor, pricingTier: pricing.tier }}));
"""
    out = _run_node(script)
    persisted = out["persisted"]
    assert persisted["matter_id"] == "MAT-20261225-002"
    assert persisted["entity"] == "SLCreations"
    assert persisted["gates"] == {}
    for cleared_key in (
        "pricing_tier",
        "full_value_usd",
        "overhead_floor_usd",
        "quote_usd",
        "quote_breakdown",
        "discovery_json",
        "revision",
    ):
        assert cleared_key not in persisted, f"{cleared_key} leaked into localStorage"
    # SLCreations defaults: full=220, floor=65, tier=PARTNER_25
    assert out["pricingFull"] == 220.0
    assert out["pricingFloor"] == 65.0
    assert out["pricingTier"] == "PARTNER_25"


def test_switch_matter_and_remove_btn_call_reset_matter_state() -> None:
    actions_js = (ASSETS_DIR / "flightdeck-actions.js").read_text(encoding="utf-8")
    switcher_body = _extract_function_body(actions_js, "wireMatterSwitcher")
    switch_matter_body = _extract_function_body(switcher_body, "switchMatter")

    assert "resetMatterState(" in switch_matter_body
    assert "saveLocalOnly(" not in switch_matter_body

    remove_section = switcher_body.split("removeBtn.addEventListener('click'")[1].split("listBtn.addEventListener('click'")[0]
    assert "resetMatterState(" in remove_section
    assert "saveLocalOnly(" not in remove_section


def test_wire_header_shell_discards_mismatched_matter_and_drops_local_fallbacks() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    shell_js = (ASSETS_DIR / "flightdeck-shell.js").read_text(encoding="utf-8")
    wire_body = _extract_function_body(shell_js, "wireHeaderShell")

    assert "remote.matter_id !== activeMatterId()" in wire_body
    assert "state.pricing_tier" not in wire_body
    assert "state.full_value_usd" not in wire_body
    assert "state.overhead_floor_usd" not in wire_body
    assert "state.quote_usd" not in wire_body
    assert "state.discovery_json" not in wire_body

    script = f"""
const store = new Map();
const noop = () => {{}};
global.window = {{
  __FLIGHTDECK_TENANT_ID__: 'tenant-alpha',
  location: {{ pathname: '/spatialops_flight_deck/code.html', hash: '' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }},
  addEventListener: noop
}};
global.document = {{
  querySelector: () => null,
  querySelectorAll: () => [],
  getElementById: () => null
}};

let fetchResolver = null;
global.fetch = () => new Promise((resolve) => {{ fetchResolver = resolve; }});

{core_js}
{shell_js}

// Case 1: Mismatched matter_id response must be discarded
saveLocalOnly({{
  matter_id: 'MAT-20261225-002',
  entity: 'SLCreations',
  pricing_tier: 'FULL',
  full_value_usd: 9999,
  overhead_floor_usd: 3333,
  quote_usd: 9999,
  discovery_json: '{{"questions":[{{"id":"OLD"}}]}}'
}});

wireHeaderShell();
Promise.resolve().then(() => {{
  fetchResolver({{
    ok: true,
    json: () => Promise.resolve({{
      matter_id: 'MAT-20261216-001',
      nickname: 'WRONG MATTER',
      entity: 'SpatialOps',
      pricing_tier: 'FULL',
      full_value_usd: 4800
    }})
  }});
}}).then(() => new Promise((r) => setTimeout(r, 15))).then(() => {{
  const afterMismatch = JSON.parse(window.localStorage.getItem(getTenantStorageKey()));

  // Case 2: Matching matter_id with null/empty remote fields must NOT keep stale local pricing/discovery
  wireHeaderShell();
  fetchResolver({{
    ok: true,
    json: () => Promise.resolve({{
      matter_id: 'MAT-20261225-002',
      nickname: 'Fresh Matter',
      entity: 'SLCreations',
      isolated: true,
      selectedStage: '00',
      frozenRelease: false,
      pricing_tier: '',
      full_value_usd: null,
      overhead_floor_usd: null,
      quote_usd: null,
      quote_breakdown: '',
      discovery_json: '',
      gates: {{}}
    }})
  }});
  return new Promise((r) => setTimeout(r, 15)).then(() => {{
    const afterEmptyRemote = JSON.parse(window.localStorage.getItem(getTenantStorageKey()));
    console.log(JSON.stringify({{ afterMismatch, afterEmptyRemote }}));
  }});
}});
"""
    out = _run_node(script)
    assert out["afterMismatch"]["matter_id"] == "MAT-20261225-002"
    assert out["afterMismatch"].get("nickname", "") != "WRONG MATTER"

    after_empty = out["afterEmptyRemote"]
    assert after_empty["matter_id"] == "MAT-20261225-002"
    assert after_empty["nickname"] == "Fresh Matter"
    assert "pricing_tier" not in after_empty
    assert "full_value_usd" not in after_empty
    assert "overhead_floor_usd" not in after_empty
    assert "quote_usd" not in after_empty
    assert after_empty["discovery_json"] == ""


def test_stage02_dirty_guard_request_ordering_and_in_place_list_update() -> None:
    stage02_js = (ASSETS_DIR / "flightdeck-stage02.js").read_text(encoding="utf-8")
    body = _extract_function_body(stage02_js, "mountStage02DeliverableWorkbench")

    assert "isEditorDirty" in body
    assert "openFileSeq" in body
    assert "activeSvgName" in body
    assert "openConfirmModal(" in body
    assert "window.confirm(" not in body
    assert "reqId !== openFileSeq" in body
    assert "sameFileNames" in body
    assert "row.classList.toggle('border-primary', isActive)" in body


def test_stage01_hydration_guard_protects_dirty_and_focused_inputs() -> None:
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    body = _extract_function_body(stages_js, "mountStage01DiscoveryWorkbench")

    assert "hasActiveOrDirtyDiscoveryInput" in body
    assert "document.activeElement" in body
    assert "dataset.dirty = 'true'" in body
    assert "!hasActiveOrDirtyDiscoveryInput()" in body
