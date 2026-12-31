"""Regression tests for the persistent Matter Lifecycle Status Bar, Closeout Modal,
inspector archive redirect, and Launchpad lifecycle filter strip."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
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
    assert ".fd-lifecycle-bar[hidden] { display: none !important; }" in css
    assert "#fd-pipeline-stepper:has(#fd-stepper-right #fd-lifecycle-status-bar[hidden]) #fd-stepper-right" in css
    assert ".fd-closeout-panel" in css
    assert ".fd-lp-lifecycle-strip" in css
    assert ".fd-lp-lifecycle-btn" in css


def _run_lifecycle_vm(test_body_js: str) -> dict:
    node_bin = shutil.which("node")
    assert node_bin is not None, "node runtime is required for lifecycle VM tests"
    shell_js = SHELL_JS.read_text(encoding="utf-8")
    extracted = "\n\n".join(
        [
            _extract_js_function(shell_js, "isLifecycleSurfacePath"),
            _extract_js_function(shell_js, "_isEmptyMatterState"),
            _extract_js_function(shell_js, "computeMatterLifecycleState"),
            _extract_js_function(shell_js, "_resolveTriageListForMatter"),
            _extract_js_function(shell_js, "computeCloseoutReadiness"),
            _extract_js_function(shell_js, "mountLifecycleStatusBar"),
            _extract_js_function(shell_js, "refreshLifecycleStatusBar"),
            _extract_js_function(shell_js, "openMatterCloseoutModal"),
        ]
    )

    harness = r"""
const vm = require('vm');

function makeClassList(el) {
  return {
    add(...cls) {
      const set = new Set((el.className || '').split(/\s+/).filter(Boolean));
      cls.forEach(c => set.add(c));
      el.className = Array.from(set).join(' ');
    },
    remove(...cls) {
      const set = new Set((el.className || '').split(/\s+/).filter(Boolean));
      cls.forEach(c => set.delete(c));
      el.className = Array.from(set).join(' ');
    },
    contains(c) {
      return (el.className || '').split(/\s+/).includes(c);
    }
  };
}

function walk(root, out) {
  out.push(root);
  for (const child of root.children || []) {
    walk(child, out);
  }
}

function findById(root, id) {
  const all = [];
  walk(root, all);
  return all.find(n => n.id === id) || null;
}

function createElement(tag, docRef) {
  const el = {
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    type: '',
    value: '',
    rows: 0,
    placeholder: '',
    checked: false,
    disabled: false,
    hidden: false,
    textContent: '',
    dataset: {},
    attributes: {},
    children: [],
    parentElement: null,
    listeners: {},
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] !== undefined ? this.attributes[k] : null; },
    removeAttribute(k) { delete this.attributes[k]; },
    appendChild(child) {
      child.parentElement = this;
      this.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    },
    insertAdjacentElement(pos, child) {
      if (this.parentElement) {
        child.parentElement = this.parentElement;
        const idx = this.parentElement.children.indexOf(this);
        if (pos === 'afterend' && idx >= 0) {
          this.parentElement.children.splice(idx + 1, 0, child);
        } else {
          this.parentElement.children.push(child);
        }
      }
      return child;
    },
    addEventListener(evt, fn) {
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    },
    click() {
      const fns = this.listeners.click || [];
      fns.forEach(fn => fn.call(this, { target: this, currentTarget: this, preventDefault() {} }));
    },
    querySelector(sel) {
      if (sel && sel.startsWith('#')) {
        return findById(this, sel.slice(1));
      }
      return null;
    },
    querySelectorAll() {
      return [];
    }
  };
  el.classList = makeClassList(el);
  let _innerHTML = '';
  Object.defineProperty(el, 'innerHTML', {
    get() { return _innerHTML; },
    set(html) {
      _innerHTML = String(html || '');
      this.children = [];
      if (_innerHTML.includes('id="fd-closeout-modal"')) {
        const panel = createElement('div', docRef);
        panel.id = 'fd-closeout-modal';
        panel.hidden = true;
        const title = createElement('h2', docRef);
        title.id = 'fd-closeout-modal-title';
        const closeBtn = createElement('button', docRef);
        closeBtn.id = 'fd-closeout-close-btn';
        const body = createElement('div', docRef);
        body.id = 'fd-closeout-modal-body';
        const footer = createElement('div', docRef);
        footer.id = 'fd-closeout-modal-footer';
        panel.appendChild(title);
        panel.appendChild(closeBtn);
        panel.appendChild(body);
        panel.appendChild(footer);
        this.appendChild(panel);
      }
    }
  });
  return el;
}

const body = createElement('body', null);
const doc = {
  body,
  activeElement: null,
  createElement(tag) { return createElement(tag, doc); },
  getElementById(id) { return findById(body, id); },
  querySelector(sel) {
    if (sel && sel.startsWith('#')) return findById(body, sel.slice(1));
    return null;
  },
  querySelectorAll() { return []; }
};

const stepper = doc.createElement('nav');
stepper.id = 'fd-pipeline-stepper';
stepper._fadeSyncCount = 0;
stepper._syncStepperFade = function () { stepper._fadeSyncCount += 1; };
const stepperRight = doc.createElement('div');
stepperRight.id = 'fd-stepper-right';
const cmdk = doc.createElement('button');
cmdk.id = 'fd-cmdk-trigger';
stepperRight.appendChild(cmdk);
stepper.appendChild(stepperRight);
body.appendChild(stepper);

let currentState = { matter_id: '', entity: 'SpatialOps', isolated: true, gates: {} };
const fetchCalls = [];
const toasts = [];

const ctx = {
  document: doc,
  window: {
    location: { pathname: '/stage_05_self_improvement_architect/code.html' },
    matchMedia: () => ({ matches: false }),
    __fdLastRemoteTriageByMatter: {}
  },
  console,
  encodeURIComponent,
  Promise,
  Object,
  Array,
  String,
  Boolean,
  Number,
  Date,
  isMainFlightDeckPath: () => false,
  loadState: () => currentState,
  activeMatterId: () => String((currentState && currentState.matter_id) || '').trim(),
  _fdEnt: (e) => e || 'SpatialOps',
  showToast: (msg, tone) => { toasts.push({ msg: String(msg), tone: String(tone || '') }); },
  apiFetch: (url, opts) => {
    fetchCalls.push({ url: String(url), method: (opts && opts.method) || 'GET', body: opts && opts.body });
    return Promise.resolve({ ok: true, status: 200, data: { matter_id: currentState.matter_id, triage: [] } });
  },
  createAccessibleDialog: (panelEl, cfg) => ({
    open() { panelEl.hidden = false; },
    close() { panelEl.hidden = true; if (cfg && typeof cfg.onClose === 'function') cfg.onClose(); }
  }),
  saveLocalOnly: (patch) => { currentState = Object.assign({}, currentState, patch); return currentState; },
  refreshStepperVisuals: () => {},
  refreshRailGateBadges: () => {},
  __setState: (next) => { currentState = next; },
  __fetchCalls: fetchCalls,
  __toasts: toasts,
  __stepper: stepper
};
ctx.window.document = doc;
vm.createContext(ctx);
vm.runInContext(CODE_UNDER_TEST, ctx);
const result = vm.runInContext('(function () {\n' + TEST_BODY + '\n})()', ctx);
process.stdout.write(JSON.stringify(result));
"""
    script = (
        f"const CODE_UNDER_TEST = {json.dumps(extracted)};\n"
        f"const TEST_BODY = {json.dumps(test_body_js)};\n"
        + harness
    )
    res = subprocess.run(
        [node_bin, "-"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node VM test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_empty_workspace_hides_lifecycle_bar_and_blocks_closeout_modal() -> None:
    result = _run_lifecycle_vm(
        """
        const emptyBlank = { matter_id: '', entity: 'SpatialOps', isolated: true, gates: {} };
        const emptySpaces = { matter_id: '   ', entity: 'SpatialOps', isolated: false, gates: {} };
        const emptyFlag = { matter_id: 'MAT-20260401-999', empty: true, entity: 'SpatialOps', isolated: true, gates: { '04': 'COMMITTED_V1_1' } };

        const states = {
          blank: computeMatterLifecycleState(emptyBlank),
          spaces: computeMatterLifecycleState(emptySpaces),
          flag: computeMatterLifecycleState(emptyFlag),
          nullState: computeMatterLifecycleState(null)
        };
        const readiness = {
          blank: computeCloseoutReadiness(emptyBlank),
          spaces: computeCloseoutReadiness(emptySpaces),
          flag: computeCloseoutReadiness(emptyFlag)
        };

        __setState(emptyBlank);
        mountLifecycleStatusBar();
        const bar = document.getElementById('fd-lifecycle-status-bar');
        const closeoutBtn = document.getElementById('fd-lifecycle-closeout-btn');
        const reopenBtn = document.getElementById('fd-lifecycle-reopen-btn');
        const rText = document.getElementById('fd-lifecycle-readiness-text');
        const pillText = document.getElementById('fd-lifecycle-pill-text');

        const mountedEmpty = {
          barHidden: bar.hidden,
          closeoutHidden: closeoutBtn.hidden,
          reopenHidden: reopenBtn.hidden,
          readinessText: rText.textContent,
          pillText: pillText.textContent
        };

        // Clicking hidden buttons or calling openMatterCloseoutModal directly on empty state must fail closed
        closeoutBtn.click();
        reopenBtn.click();
        openMatterCloseoutModal({});
        openMatterCloseoutModal({ matterId: '' });
        openMatterCloseoutModal({ matterId: '   ' });
        openMatterCloseoutModal({ matterId: 'MAT-20260401-999', stateSnapshot: emptyFlag });

        const afterEmptyAttempts = {
          backdropExists: Boolean(document.getElementById('fd-closeout-modal-backdrop')),
          fetchCount: __fetchCalls.length,
          toastCount: __toasts.length
        };

        // Switching to an active matter unhides bar; switching back to empty hides it again without reload
        const activeMatter = {
          matter_id: 'MAT-20260401-001',
          entity: 'SpatialOps',
          isolated: true,
          gates: { '00': 'PASS', '01': 'PASS', '03-m1': 'APPROVED', '02': 'PASS', '02c': 'PASS', '03-m2': 'PASS', '04': 'COMMITTED_V1_1' }
        };
        __setState(activeMatter);
        refreshLifecycleStatusBar(activeMatter);
        const afterActive = {
          barHidden: bar.hidden,
          closeoutHidden: closeoutBtn.hidden,
          reopenHidden: reopenBtn.hidden,
          readinessText: rText.textContent,
          pillText: pillText.textContent
        };

        // Explicit whitespace matterId still fails closed even when workspace has an active matter
        openMatterCloseoutModal({ matterId: '   ' });
        const whitespaceWithActiveFetchCount = __fetchCalls.length;

        __setState(emptyBlank);
        refreshLifecycleStatusBar(emptyBlank);
        const afterReturnToEmpty = {
          barHidden: bar.hidden,
          closeoutHidden: closeoutBtn.hidden,
          reopenHidden: reopenBtn.hidden,
          readinessText: rText.textContent
        };

        return {
          states,
          readiness,
          mountedEmpty,
          afterEmptyAttempts,
          afterActive,
          whitespaceWithActiveFetchCount,
          afterReturnToEmpty
        };
        """
    )

    assert result["states"] == {
        "blank": "NONE",
        "spaces": "NONE",
        "flag": "NONE",
        "nullState": "NONE",
    }
    for key in ("blank", "spaces", "flag"):
        rd = result["readiness"][key]
        assert rd["readyCount"] == 0
        assert rd["totalCount"] == 4
        assert len(rd["items"]) == 4
        assert all(item["ready"] is False for item in rd["items"])
        assert all(item["statusText"] == "No matter" for item in rd["items"])

    assert result["mountedEmpty"]["barHidden"] is True
    assert result["mountedEmpty"]["closeoutHidden"] is True
    assert result["mountedEmpty"]["reopenHidden"] is True
    assert result["mountedEmpty"]["readinessText"] == ""
    assert result["mountedEmpty"]["pillText"] == "LIFECYCLE: NONE"

    assert result["afterEmptyAttempts"]["backdropExists"] is False
    assert result["afterEmptyAttempts"]["fetchCount"] == 0
    assert result["afterEmptyAttempts"]["toastCount"] >= 6

    assert result["afterActive"]["barHidden"] is False
    assert result["afterActive"]["closeoutHidden"] is False
    assert result["afterActive"]["reopenHidden"] is True
    assert result["afterActive"]["readinessText"] == "4/4 Checks Ready"
    assert result["afterActive"]["pillText"] == "LIFECYCLE: ACTIVE"

    assert result["whitespaceWithActiveFetchCount"] == 0

    assert result["afterReturnToEmpty"]["barHidden"] is True
    assert result["afterReturnToEmpty"]["closeoutHidden"] is True
    assert result["afterReturnToEmpty"]["reopenHidden"] is True
    assert result["afterReturnToEmpty"]["readinessText"] == ""


def test_active_frozen_and_archived_matters_render_and_open_closeout_modal() -> None:
    result = _run_lifecycle_vm(
        """
        const activeMatter = {
          matter_id: 'MAT-20260401-101',
          entity: 'SpatialOps',
          isolated: true,
          gates: { '04': 'DRAFT' }
        };
        const frozenMatter = {
          matter_id: 'MAT-20260401-102',
          entity: 'SpatialOps',
          isolated: false,
          frozenRelease: true,
          gates: { '04': 'COMMITTED_V1_1', '05': 'SHIPPED_V1_1' }
        };
        const archivedMatter = {
          matter_id: 'MAT-20260401-103',
          entity: 'SpatialOps',
          isolated: true,
          frozenRelease: true,
          archived: true,
          gates: { '04': 'COMMITTED_V1_1', '05': 'SHIPPED_V1_1' }
        };

        __setState(activeMatter);
        mountLifecycleStatusBar();
        const bar = document.getElementById('fd-lifecycle-status-bar');
        const pillText = document.getElementById('fd-lifecycle-pill-text');
        const closeoutBtn = document.getElementById('fd-lifecycle-closeout-btn');
        const reopenBtn = document.getElementById('fd-lifecycle-reopen-btn');

        const activeBar = {
          lifecycle: computeMatterLifecycleState(activeMatter),
          barHidden: bar.hidden,
          pillText: pillText.textContent,
          closeoutHidden: closeoutBtn.hidden,
          reopenHidden: reopenBtn.hidden
        };
        closeoutBtn.click();
        const activeModal = {
          backdropHidden: document.getElementById('fd-closeout-modal-backdrop').hidden,
          title: document.getElementById('fd-closeout-modal-title').textContent,
          fetchCount: __fetchCalls.length,
          lastUrl: __fetchCalls[__fetchCalls.length - 1].url
        };

        __setState(frozenMatter);
        refreshLifecycleStatusBar(frozenMatter);
        const frozenBar = {
          lifecycle: computeMatterLifecycleState(frozenMatter),
          barHidden: bar.hidden,
          pillText: pillText.textContent,
          closeoutHidden: closeoutBtn.hidden,
          reopenHidden: reopenBtn.hidden
        };

        __setState(archivedMatter);
        refreshLifecycleStatusBar(archivedMatter);
        const archivedBar = {
          lifecycle: computeMatterLifecycleState(archivedMatter),
          barHidden: bar.hidden,
          pillText: pillText.textContent,
          closeoutHidden: closeoutBtn.hidden,
          reopenHidden: reopenBtn.hidden
        };
        reopenBtn.click();
        const archivedModal = {
          backdropHidden: document.getElementById('fd-closeout-modal-backdrop').hidden,
          title: document.getElementById('fd-closeout-modal-title').textContent,
          fetchCount: __fetchCalls.length,
          lastUrl: __fetchCalls[__fetchCalls.length - 1].url
        };

        return { activeBar, activeModal, frozenBar, archivedBar, archivedModal };
        """
    )

    assert result["activeBar"] == {
        "lifecycle": "ACTIVE",
        "barHidden": False,
        "pillText": "LIFECYCLE: ACTIVE",
        "closeoutHidden": False,
        "reopenHidden": True,
    }
    assert result["activeModal"]["backdropHidden"] is False
    assert result["activeModal"]["title"] == "Closeout & Archive — MAT-20260401-101"
    assert result["activeModal"]["fetchCount"] == 1
    assert "MAT-20260401-101" in result["activeModal"]["lastUrl"]

    assert result["frozenBar"] == {
        "lifecycle": "FROZEN",
        "barHidden": False,
        "pillText": "LIFECYCLE: FROZEN",
        "closeoutHidden": False,
        "reopenHidden": False,
    }

    assert result["archivedBar"] == {
        "lifecycle": "ARCHIVED",
        "barHidden": False,
        "pillText": "LIFECYCLE: ARCHIVED",
        "closeoutHidden": True,
        "reopenHidden": False,
    }
    assert result["archivedModal"]["backdropHidden"] is False
    assert result["archivedModal"]["title"] == "Reopen Matter — MAT-20260401-103"
    assert result["archivedModal"]["fetchCount"] == 2
    assert "MAT-20260401-103" in result["archivedModal"]["lastUrl"]
