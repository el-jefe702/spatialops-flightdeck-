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
    res = subprocess.run([node_bin, "-"], input=script, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip())


def test_reset_matter_state_clears_all_prior_matter_fields() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();
global.window = {{
  __FLIGHTDECK_TENANT_ID__: 'tenant-alpha',
  location: {{ pathname: '/', hash: '' }},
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
  location: {{ pathname: '/', hash: '' }},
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


def test_draft_storage_scoping_isolation_error_fallback_and_beforeunload() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();
const listeners = new Map();
let throwOnSet = false;
let throwOnGet = false;
let throwOnRemove = false;

global.window = {{
  location: {{ pathname: '/spatialops_flight_deck/code.html', hash: '' }},
  localStorage: {{
    getItem: (k) => {{
      if (throwOnGet) throw new Error('SecurityError');
      return store.has(k) ? store.get(k) : null;
    }},
    setItem: (k, v) => {{
      if (throwOnSet) throw new Error('QuotaExceededError');
      store.set(k, String(v));
    }},
    removeItem: (k) => {{
      if (throwOnRemove) throw new Error('SecurityError');
      store.delete(k);
    }}
  }},
  addEventListener: (ev, fn) => {{
    if (!listeners.has(ev)) listeners.set(ev, []);
    listeners.get(ev).push(fn);
  }}
}};

{core_js}

// Cross-matter isolation
const savedA = saveDraft('MAT-A', 'stage02_editor:spec.md', 'Draft for A');
const savedB = saveDraft('MAT-B', 'stage02_editor:spec.md', 'Draft for B');
const loadedA = loadDraft('MAT-A', 'stage02_editor:spec.md');
const loadedB = loadDraft('MAT-B', 'stage02_editor:spec.md');
clearDraft('MAT-A', 'stage02_editor:spec.md');
const loadedAAfterClear = loadDraft('MAT-A', 'stage02_editor:spec.md');
const loadedBAfterClearA = loadDraft('MAT-B', 'stage02_editor:spec.md');

// Corrupt JSON fallback
store.set(draftStorageKey('MAT-CORRUPT', 'stage01_discovery'), '{{bad json');
const corruptLoaded = loadDraft('MAT-CORRUPT', 'stage01_discovery');

// Storage quota/security error fallback
throwOnSet = true;
const setWhenQuotaFull = saveDraft('MAT-A', 'stage02_revise', 'unsent');
throwOnSet = false;
throwOnGet = true;
const getWhenBlocked = loadDraft('MAT-B', 'stage02_editor:spec.md');
throwOnGet = false;
throwOnRemove = true;
const clearWhenBlocked = clearDraft('MAT-B', 'stage02_editor:spec.md');
throwOnRemove = false;

// beforeunload listener behavior
const beforeUnloadFns = listeners.get('beforeunload') || [];
function fireBeforeUnload() {{
  const ev = {{
    prevented: false,
    returnValue: undefined,
    preventDefault() {{ this.prevented = true; }}
  }};
  let ret;
  for (const fn of beforeUnloadFns) {{
    ret = fn(ev);
  }}
  return {{ prevented: ev.prevented, returnValue: ev.returnValue, ret }};
}}

const cleanUnload = fireBeforeUnload();
let isDirty = true;
const unregister = registerDirtyGuard(() => isDirty);
const dirtyUnload = fireBeforeUnload();
isDirty = false;
const afterCleanUnload = fireBeforeUnload();
unregister();

console.log(JSON.stringify({{
  savedA,
  savedB,
  loadedA,
  loadedB,
  loadedAAfterClear,
  loadedBAfterClearA,
  corruptLoaded,
  setWhenQuotaFull,
  getWhenBlocked,
  clearWhenBlocked,
  beforeUnloadCount: beforeUnloadFns.length,
  cleanUnload,
  dirtyUnload,
  afterCleanUnload
}}));
"""
    out = _run_node(script)
    assert out["savedA"] is True
    assert out["savedB"] is True
    assert out["loadedA"] == "Draft for A"
    assert out["loadedB"] == "Draft for B"
    assert out["loadedAAfterClear"] is None
    assert out["loadedBAfterClearA"] == "Draft for B"
    assert out["corruptLoaded"] is None
    assert out["setWhenQuotaFull"] is False
    assert out["getWhenBlocked"] is None
    assert out["clearWhenBlocked"] is False
    assert out["beforeUnloadCount"] == 1
    assert out["cleanUnload"]["prevented"] is False
    assert out["cleanUnload"].get("returnValue") is None
    assert out["dirtyUnload"]["prevented"] is True
    assert out["dirtyUnload"]["returnValue"] == ""
    assert out["afterCleanUnload"]["prevented"] is False
    assert out["afterCleanUnload"].get("returnValue") is None


def test_stage02_draft_autosave_restore_discard_save_offline_and_fail_hard() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    stage02_js = (ASSETS_DIR / "flightdeck-stage02.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();
const winListeners = new Map();
let navigatedTo = null;

function makeEl(id, tag) {{
  const listeners = new Map();
  return {{
    id: id || '',
    tagName: (tag || 'div').toUpperCase(),
    value: '',
    textContent: '',
    innerHTML: '',
    href: '',
    src: '',
    hidden: false,
    disabled: false,
    dataset: {{}},
    className: '',
    classList: {{
      _set: new Set(),
      add(...cls) {{ cls.forEach((c) => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach((c) => this._set.delete(c)); }},
      toggle(c, force) {{
        if (force === undefined) {{
          if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
        }} else if (force) {{
          this._set.add(c);
        }} else {{
          this._set.delete(c);
        }}
      }},
      contains(c) {{ return this._set.has(c); }}
    }},
    addEventListener(ev, fn) {{
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    }},
    dispatch(ev, eventObj) {{
      const fns = listeners.get(ev) || [];
      fns.forEach((fn) => fn.call(this, eventObj || {{ target: this }}));
    }},
    querySelectorAll() {{ return []; }},
    querySelector(sel) {{
      if (sel === '.fd-open-file') return makeEl('', 'button');
      return null;
    }},
    appendChild() {{}},
    removeAttribute() {{}},
    setAttribute() {{}},
    focus() {{}},
    insertAdjacentElement() {{}}
  }};
}}

let els = {{}};
function resetDom() {{
  els = {{
    'fd-s02-file-list': makeEl('fd-s02-file-list'),
    'fd-stage02-editor': makeEl('fd-stage02-editor', 'textarea'),
    'fd-s02-editor-name': makeEl('fd-s02-editor-name'),
    'fd-s02-save-btn': makeEl('fd-s02-save-btn', 'button'),
    'fd-s02-editor-download': makeEl('fd-s02-editor-download', 'a'),
    'fd-stage02-svg-wrap': makeEl('fd-stage02-svg-wrap'),
    'fd-stage02-svg-preview': makeEl('fd-stage02-svg-preview', 'img'),
    'fd-s02-host-path': makeEl('fd-s02-host-path'),
    'fd-s02-editor-draft-banner': makeEl('fd-s02-editor-draft-banner'),
    'fd-s02-editor-draft-msg': makeEl('fd-s02-editor-draft-msg'),
    'fd-s02-editor-draft-restore': makeEl('fd-s02-editor-draft-restore', 'button'),
    'fd-s02-editor-draft-discard': makeEl('fd-s02-editor-draft-discard', 'button'),
    'fd-s02-revise-draft-banner': makeEl('fd-s02-revise-draft-banner'),
    'fd-s02-revise-draft-restore': makeEl('fd-s02-revise-draft-restore', 'button'),
    'fd-s02-revise-draft-discard': makeEl('fd-s02-revise-draft-discard', 'button'),
    'fd-s02-fail-hard-btn': makeEl('fd-s02-fail-hard-btn', 'button'),
    'fd-s02-gen-all': makeEl('fd-s02-gen-all', 'button'),
    'fd-s02-new-file': makeEl('fd-s02-new-file', 'button'),
    'fd-s02-upload-input': makeEl('fd-s02-upload-input', 'input'),
    'fd-s02-copy-brief': makeEl('fd-s02-copy-brief', 'button'),
    'fd-s02-revise-btn': makeEl('fd-s02-revise-btn', 'button'),
    'fd-s02-revise-input': makeEl('fd-s02-revise-input', 'input'),
    'fd-s02-rev-badge': makeEl('fd-s02-rev-badge'),
    'fd-s02-ref-badge': makeEl('fd-s02-ref-badge')
  }};
  els['fd-s02-editor-draft-banner'].hidden = true;
  els['fd-s02-revise-draft-banner'].hidden = true;
}}
resetDom();

global.window = {{
  location: {{
    pathname: '/stage_02_build_doc_executor_02b/code.html',
    hash: '',
    set href(v) {{ navigatedTo = v; }}
  }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }},
  addEventListener: (ev, fn) => {{
    if (!winListeners.has(ev)) winListeners.set(ev, []);
    winListeners.get(ev).push(fn);
  }},
  confirm: () => true,
  prompt: () => 'Hard failure reason'
}};

const mainEl = makeEl('main', 'main');
const telemetryEl = makeEl('telemetry', 'section');
global.document = {{
  body: makeEl('body', 'body'),
  querySelector: (sel) => {{
    if (sel === 'main') return mainEl;
    if (sel.includes('Build Executor Telemetry')) return telemetryEl;
    return null;
  }},
  querySelectorAll: () => [],
  getElementById: (id) => els[id] || null,
  createElement: (tag) => makeEl('', tag)
}};

let saveShouldFail = false;
let reviseShouldFail = false;
let diskContent = '# Original Spec';

global.fetch = (url, opts) => {{
  if (url.startsWith('/api/stage02/files')) {{
    const body = JSON.stringify({{
      host_folder: '/tmp/matter',
      files: [{{ name: 'MAT_Spec_v1.1.md', bytes: 128, editable: true, scope: 'spec' }}]
    }});
    return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve(body), json: () => Promise.resolve(JSON.parse(body)) }});
  }}
  if (url.startsWith('/api/stage02/file?')) {{
    const body = JSON.stringify({{ content: diskContent }});
    return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve(body), json: () => Promise.resolve(JSON.parse(body)) }});
  }}
  if (url === '/api/stage02/save') {{
    if (saveShouldFail) {{
      return Promise.reject(new Error('offline'));
    }}
    const parsed = JSON.parse(opts.body);
    diskContent = parsed.content;
    const body = JSON.stringify({{
      saved: parsed.name,
      bytes: parsed.content.length,
      files: [{{ name: parsed.name, bytes: parsed.content.length, editable: true, scope: 'spec' }}]
    }});
    return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve(body), json: () => Promise.resolve(JSON.parse(body)) }});
  }}
  if (url === '/api/stage02/revise') {{
    if (reviseShouldFail) {{
      return Promise.reject(new Error('offline'));
    }}
    const body = JSON.stringify({{
      revision: 'v1.2',
      params: {{ branch_tiers: 3, secondary_forks: true }},
      generated: [],
      files: [{{ name: 'MAT_Spec_v1.1.md', bytes: 128, editable: true, scope: 'spec' }}]
    }});
    return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve(body), json: () => Promise.resolve(JSON.parse(body)) }});
  }}
  if (url === '/api/matter/fail_hard') {{
    const body = JSON.stringify({{
      status: 'failed_hard',
      project_ended: true,
      selectedStage: '05',
      state: {{ matter_id: 'MAT-S02-1', entity: 'SpatialOps', isolated: true, gates: {{}} }}
    }});
    return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve(body), json: () => Promise.resolve(JSON.parse(body)) }});
  }}
  return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve('{{}}'), json: () => Promise.resolve({{}}) }});
}};

{core_js}
openConfirmModal = () => Promise.resolve(true);
openPromptModal = () => Promise.resolve('Hard failure reason');
{stage02_js}

function tick() {{ return new Promise((r) => setTimeout(r, 15)); }}

(async () => {{
  saveLocalOnly({{ matter_id: 'MAT-S02-1', entity: 'SpatialOps' }});
  mountStage02DeliverableWorkbench();
  await tick();

  // 1. Autosave editor and revision input on input
  els['fd-stage02-editor'].value = 'UNSAVED_STAGE02_DRAFT_SENTINEL';
  els['fd-stage02-editor'].dispatch('input');
  els['fd-s02-revise-input'].value = 'Make brackets 2mm thicker';
  els['fd-s02-revise-input'].dispatch('input');

  const rawStorageValues = Array.from(store.values());
  const sentinelInStorage = rawStorageValues.some((v) => v.includes('UNSAVED_STAGE02_DRAFT_SENTINEL'));
  const dirtyAfterEdit = hasUnsavedChanges();

  // 2. Offline save failure keeps draft intact
  saveShouldFail = true;
  els['fd-s02-save-btn'].dispatch('click');
  await tick();
  const draftAfterOfflineSave = loadDraft('MAT-S02-1', 'stage02_editor:MAT_Spec_v1.1.md');
  const dirtyAfterOfflineSave = hasUnsavedChanges();
  saveShouldFail = false;

  // 3. Simulate reload: remount fresh DOM, verify restore banners appear
  _dirtyGuards.length = 0;
  resetDom();
  mountStage02DeliverableWorkbench();
  await tick();
  const editorBannerVisibleOnReload = !els['fd-s02-editor-draft-banner'].hidden;
  const reviseBannerVisibleOnReload = !els['fd-s02-revise-draft-banner'].hidden;
  const editorBeforeRestore = els['fd-stage02-editor'].value;

  // 4. Restore both drafts
  els['fd-s02-editor-draft-restore'].dispatch('click');
  els['fd-s02-revise-draft-restore'].dispatch('click');
  const editorAfterRestore = els['fd-stage02-editor'].value;
  const reviseAfterRestore = els['fd-s02-revise-input'].value;
  const dirtyAfterRestore = hasUnsavedChanges();

  // 5. Online save & revise clear respective drafts
  els['fd-s02-save-btn'].dispatch('click');
  els['fd-s02-revise-btn'].dispatch('click');
  await tick();
  const editorDraftAfterSave = loadDraft('MAT-S02-1', 'stage02_editor:MAT_Spec_v1.1.md');
  const reviseDraftAfterRevise = loadDraft('MAT-S02-1', 'stage02_revise');
  const dirtyAfterSaveAndRevise = hasUnsavedChanges();

  // 6. Discard clears draft without restoring
  saveDraft('MAT-S02-1', 'stage02_editor:MAT_Spec_v1.1.md', 'DISCARD_ME');
  _dirtyGuards.length = 0;
  resetDom();
  mountStage02DeliverableWorkbench();
  await tick();
  const bannerBeforeDiscard = !els['fd-s02-editor-draft-banner'].hidden;
  els['fd-s02-editor-draft-discard'].dispatch('click');
  const draftAfterDiscard = loadDraft('MAT-S02-1', 'stage02_editor:MAT_Spec_v1.1.md');
  const bannerAfterDiscard = !els['fd-s02-editor-draft-banner'].hidden;

  // 7. FAILED_HARD clears dirty flag before programmatic navigation
  els['fd-stage02-editor'].value = 'Unsaved before fail hard';
  els['fd-stage02-editor'].dispatch('input');
  els['fd-s02-revise-input'].value = 'Client cancelled';
  els['fd-s02-revise-input'].dispatch('input');
  const dirtyBeforeFailHard = hasUnsavedChanges();
  els['fd-s02-fail-hard-btn'].dispatch('click');
  await tick();
  const dirtyAfterFailHard = hasUnsavedChanges();

  console.log(JSON.stringify({{
    sentinelInStorage,
    dirtyAfterEdit,
    draftAfterOfflineSave,
    dirtyAfterOfflineSave,
    editorBannerVisibleOnReload,
    reviseBannerVisibleOnReload,
    editorBeforeRestore,
    editorAfterRestore,
    reviseAfterRestore,
    dirtyAfterRestore,
    editorDraftAfterSave,
    reviseDraftAfterRevise,
    dirtyAfterSaveAndRevise,
    bannerBeforeDiscard,
    draftAfterDiscard,
    bannerAfterDiscard,
    dirtyBeforeFailHard,
    dirtyAfterFailHard
  }}));
}})();
"""
    out = _run_node(script)
    assert out["sentinelInStorage"] is True
    assert out["dirtyAfterEdit"] is True
    assert out["draftAfterOfflineSave"] == "UNSAVED_STAGE02_DRAFT_SENTINEL"
    assert out["dirtyAfterOfflineSave"] is True
    assert out["editorBannerVisibleOnReload"] is True
    assert out["reviseBannerVisibleOnReload"] is True
    assert out["editorBeforeRestore"] == "# Original Spec"
    assert out["editorAfterRestore"] == "UNSAVED_STAGE02_DRAFT_SENTINEL"
    assert out["reviseAfterRestore"] == "Make brackets 2mm thicker"
    assert out["dirtyAfterRestore"] is True
    assert out["editorDraftAfterSave"] is None
    assert out["reviseDraftAfterRevise"] is None
    assert out["dirtyAfterSaveAndRevise"] is False
    assert out["bannerBeforeDiscard"] is True
    assert out["draftAfterDiscard"] is None
    assert out["bannerAfterDiscard"] is False
    assert out["dirtyBeforeFailHard"] is True
    assert out["dirtyAfterFailHard"] is False


def test_stage01_discovery_draft_autosave_restore_discard_lock_and_discover() -> None:
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    stages_js = (ASSETS_DIR / "flightdeck-stages.js").read_text(encoding="utf-8")
    script = f"""
const store = new Map();

function makeInput(qid, question, value) {{
  return {{
    tagName: 'INPUT',
    value: value || '',
    dataset: {{ qid, question }},
    classList: {{
      contains(c) {{ return c === 'fd-disc-answer'; }}
    }}
  }};
}}

let discInputs = [];
function makeEl(id, tag) {{
  const listeners = new Map();
  return {{
    id: id || '',
    tagName: (tag || 'div').toUpperCase(),
    value: '',
    textContent: '',
    _innerHTML: '',
    get innerHTML() {{ return this._innerHTML; }},
    set innerHTML(html) {{
      this._innerHTML = html;
      if (this.id === 'fd-discovery-list') {{
        discInputs = [];
        const re = /data-qid="([^"]*)"\\s+data-question="([^"]*)"\\s+value="([^"]*)"/g;
        let m;
        while ((m = re.exec(html)) !== null) {{
          discInputs.push(makeInput(m[1], m[2], m[3]));
        }}
      }}
    }},
    hidden: false,
    disabled: false,
    open: false,
    dataset: {{}},
    classList: {{ add() {{}}, remove() {{}}, contains() {{ return false; }} }},
    addEventListener(ev, fn) {{
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    }},
    dispatch(ev, eventObj) {{
      const fns = listeners.get(ev) || [];
      fns.forEach((fn) => fn.call(this, eventObj || {{ target: this }}));
    }},
    querySelectorAll(sel) {{
      if (sel.includes('.fd-disc-answer[data-dirty="true"]')) {{
        return discInputs.filter((i) => i.dataset.dirty === 'true');
      }}
      if (sel.includes('.fd-disc-answer')) return discInputs;
      return [];
    }},
    querySelector(sel) {{
      if (sel.includes('.fd-disc-answer[data-dirty="true"]')) {{
        return discInputs.find((i) => i.dataset.dirty === 'true') || null;
      }}
      return null;
    }},
    contains(node) {{ return discInputs.includes(node); }},
    insertAdjacentElement() {{}},
    insertBefore() {{}},
    appendChild() {{}},
    setAttribute() {{}}
  }};
}}

let els = {{}};
let wrapEl = null;
function resetDom() {{
  discInputs = [];
  wrapEl = null;
  els = {{
    'fd-s01-draft-banner': makeEl('fd-s01-draft-banner'),
    'fd-s01-draft-msg': makeEl('fd-s01-draft-msg'),
    'fd-s01-draft-restore': makeEl('fd-s01-draft-restore', 'button'),
    'fd-s01-draft-discard': makeEl('fd-s01-draft-discard', 'button'),
    'fd-discovery-list': makeEl('fd-discovery-list'),
    'fd-voice-prompt-box': makeEl('fd-voice-prompt-box', 'textarea'),
    'fd-voice-prompt-details': makeEl('fd-voice-prompt-details', 'details'),
    'fd-s01-gen-btn': makeEl('fd-s01-gen-btn', 'button'),
    'fd-s01-copy-voice-btn': makeEl('fd-s01-copy-voice-btn', 'button'),
    'fd-s01-lock-btn': makeEl('fd-s01-lock-btn', 'button')
  }};
  els['fd-s01-draft-banner'].hidden = true;
}}
resetDom();

global.window = {{
  location: {{ pathname: '/stage_01_build_solution_planner_01b/code.html', hash: '' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }},
  addEventListener: () => {{}}
}};

const ledgerEl = makeEl('ledger', 'section');
global.document = {{
  body: makeEl('body', 'body'),
  activeElement: null,
  querySelector: (sel) => (sel.includes('Locked and Open Fact Ledger') ? ledgerEl : null),
  querySelectorAll: () => [],
  getElementById: (id) => (id === 'fd-stage01-workbench' ? wrapEl : (els[id] || null)),
  createElement: (tag) => {{
    const el = makeEl('', tag);
    if (tag === 'div' && !wrapEl) wrapEl = el;
    return el;
  }}
}};

let lockShouldFail = false;
const serverQuestions = [
  {{ id: 'SPEC-01', question: 'Material?', answer: '6061 Aluminum' }}
];

global.fetch = (url) => {{
  if (url.startsWith('/api/state')) {{
    return Promise.resolve({{
      ok: true,
      json: () => Promise.resolve({{
        matter_id: 'MAT-S01-1',
        discovery_json: JSON.stringify({{ questions: serverQuestions, voice_prompt: 'VP-1' }}),
        gates: {{}}
      }})
    }});
  }}
  if (url === '/api/stage01/lock_specs') {{
    if (lockShouldFail) return Promise.reject(new Error('offline'));
    return Promise.resolve({{ ok: true, json: () => Promise.resolve({{ status: 'locked' }}) }});
  }}
  if (url === '/api/stage01/discover') {{
    return Promise.resolve({{
      ok: true,
      json: () => Promise.resolve({{
        source: 'ollama',
        questions: [{{ id: 'SPEC-02', question: 'Finish?', answer: '' }}],
        voice_prompt: 'VP-2'
      }})
    }});
  }}
  return Promise.resolve({{ ok: true, json: () => Promise.resolve({{}}) }});
}};

{core_js}
{stages_js}

function tick() {{ return new Promise((r) => setTimeout(r, 15)); }}

(async () => {{
  saveLocalOnly({{ matter_id: 'MAT-S01-1', entity: 'SpatialOps' }});
  mountStage01DiscoveryWorkbench();
  await tick();

  // 1. Typing in .fd-disc-answer marks dirty immediately and debounces local draft via discTracker
  discInputs[0].value = '7075-T6 Billet';
  wrapEl.dispatch('input', {{ target: discInputs[0] }});
  const dirtyAfterInput = hasUnsavedChanges();
  await new Promise((r) => setTimeout(r, 350));
  const localDraftAfterInput = readLocalDraft('MAT-S01-1', '01', 'discovery');
  const draftAfterInput = localDraftAfterInput ? localDraftAfterInput.value : null;

  // 2. Offline lock_specs failure keeps draft intact
  lockShouldFail = true;
  els['fd-s01-lock-btn'].dispatch('click');
  await tick();
  const localDraftAfterOfflineLock = readLocalDraft('MAT-S01-1', '01', 'discovery');
  const draftAfterOfflineLock = localDraftAfterOfflineLock ? localDraftAfterOfflineLock.value : null;
  const dirtyAfterOfflineLock = hasUnsavedChanges();
  lockShouldFail = false;

  // 3. Reload + /api/state hydration shows restore banner for legacy stage01_discovery draft
  clearLocalDraft('MAT-S01-1', '01', 'discovery');
  saveDraft('MAT-S01-1', 'stage01_discovery', {{ questions: [{{ id: 'SPEC-01', question: 'Material?', answer: '7075-T6 Billet' }}], voice_prompt: 'VP-1' }});
  _dirtyGuards.length = 0;
  resetDom();
  mountStage01DiscoveryWorkbench();
  await tick();
  const bannerVisibleOnReload = !els['fd-s01-draft-banner'].hidden;
  const answerBeforeRestore = discInputs[0].value;

  // 4. Restore applies draft and marks dirty
  els['fd-s01-draft-restore'].dispatch('click');
  const answerAfterRestore = discInputs[0].value;
  const dirtyAfterRestore = hasUnsavedChanges();

  // 5. Online lock_specs clears draft and dirty flag
  els['fd-s01-lock-btn'].dispatch('click');
  await tick();
  const draftAfterLock = loadDraft('MAT-S01-1', 'stage01_discovery');
  const dirtyAfterLock = hasUnsavedChanges();

  // 6. Discover endpoint replaces questions and clears any draft
  saveDraft('MAT-S01-1', 'stage01_discovery', {{ questions: [{{ id: 'SPEC-01', question: 'Material?', answer: 'Stale Draft' }}] }});
  els['fd-s01-gen-btn'].dispatch('click');
  await tick();
  const draftAfterDiscover = loadDraft('MAT-S01-1', 'stage01_discovery');

  // 7. Discard clears draft
  saveDraft('MAT-S01-1', 'stage01_discovery', {{ questions: [{{ id: 'SPEC-01', question: 'Material?', answer: 'Discard Me' }}] }});
  _dirtyGuards.length = 0;
  resetDom();
  mountStage01DiscoveryWorkbench();
  await tick();
  const bannerBeforeDiscard = !els['fd-s01-draft-banner'].hidden;
  els['fd-s01-draft-discard'].dispatch('click');
  const draftAfterDiscard = loadDraft('MAT-S01-1', 'stage01_discovery');

  console.log(JSON.stringify({{
    draftAfterInput,
    dirtyAfterInput,
    draftAfterOfflineLock,
    dirtyAfterOfflineLock,
    bannerVisibleOnReload,
    answerBeforeRestore,
    answerAfterRestore,
    dirtyAfterRestore,
    draftAfterLock,
    dirtyAfterLock,
    draftAfterDiscover,
    bannerBeforeDiscard,
    draftAfterDiscard
  }}));
}})();
"""
    out = _run_node(script)
    assert out["draftAfterInput"]["questions"][0]["answer"] == "7075-T6 Billet"
    assert out["dirtyAfterInput"] is True
    assert out["draftAfterOfflineLock"]["questions"][0]["answer"] == "7075-T6 Billet"
    assert out["dirtyAfterOfflineLock"] is True
    assert out["bannerVisibleOnReload"] is True
    assert out["answerBeforeRestore"] == "6061 Aluminum"
    assert out["answerAfterRestore"] == "7075-T6 Billet"
    assert out["dirtyAfterRestore"] is True
    assert out["draftAfterLock"] is None
    assert out["dirtyAfterLock"] is False
    assert out["draftAfterDiscover"] is None
    assert out["bannerBeforeDiscard"] is True
    assert out["draftAfterDiscard"] is None
