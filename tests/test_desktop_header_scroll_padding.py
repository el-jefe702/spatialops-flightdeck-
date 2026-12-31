"""Regression tests for syncing root scroll-padding-top to live sticky header height (WCAG 2.2 SC 2.4.11 / 2.4.12)."""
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
POLISH_CSS_PATH = ASSETS_DIR / "flightdeck-polish.css"
SHELL_JS_PATH = ASSETS_DIR / "flightdeck-shell.js"

DESKTOP_STICKY_VIEWS: tuple[Path, ...] = (
    DASHBOARD_DIR / "pipeline.html",
    DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html",
    DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html",
    DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html",
    DASHBOARD_DIR / "stage_02c_pre_compile_qa_colab_status" / "code.html",
    DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html",
    DASHBOARD_DIR / "stage_04_drive_catalog_architect" / "code.html",
    DASHBOARD_DIR / "stage_05_self_improvement_architect" / "code.html",
)

NON_STICKY_VIEWS: tuple[Path, ...] = (
    DASHBOARD_DIR / "index.html",
    DASHBOARD_DIR / "branding.html",
    DASHBOARD_DIR / "tma.html",
)


def _extract_wire_responsive_header(shell_js: str) -> str:
    match = re.search(
        r"function wireResponsiveHeader\(\)\s*\{.*?\n\}(?=\nfunction renderStage00Payloads\()",
        shell_js,
        re.DOTALL,
    )
    assert match is not None, "Could not locate wireResponsiveHeader() in flightdeck-shell.js"
    return match.group(0)


def test_polish_css_declares_sticky_header_scroll_padding_and_responsive_fallbacks() -> None:
    css = POLISH_CSS_PATH.read_text(encoding="utf-8")

    assert "--fd-header-height:" in css
    assert re.search(
        r"html:has\(header\.sticky\),\s*html:has\(header\.fd-responsive-header\)\s*\{\s*"
        r"scroll-padding-top:\s*calc\(var\(--fd-header-height,\s*64px\)\s*\+\s*16px\);\s*\}",
        css,
    ), "Expected html:has(header.sticky), html:has(header.fd-responsive-header) scroll-padding-top rule with + 16px buffer"

    # Responsive CSS fallback defaults across desktop (>=1280px), mid-width (768-1279px), and mobile (<=767px)
    assert re.search(
        r"@media\s*\(min-width:\s*1280px\)\s*\{[^}]*:root\s*\{\s*--fd-header-height:\s*\d+px;\s*\}",
        css,
    ), "Expected @media (min-width: 1280px) --fd-header-height fallback"
    assert re.search(
        r"@media\s*\(min-width:\s*768px\)\s*and\s*\(max-width:\s*1279px\)\s*\{\s*:root\s*\{\s*--fd-header-height:\s*\d+px;\s*\}\s*\}",
        css,
    ), "Expected @media (min-width: 768px) and (max-width: 1279px) --fd-header-height fallback"
    assert re.search(
        r"@media\s*\(max-width:\s*767px\)\s*\{[^}]*:root\s*\{\s*--fd-header-height:\s*\d+px;\s*\}",
        css,
    ), "Expected @media (max-width: 767px) --fd-header-height fallback"

    # Existing mobile sticky-bar scroll-padding-bottom and launchpad/rail scroll-margin-top preserved
    assert "html:has(body.fd-has-sticky-bar){scroll-padding-bottom:calc(160px + var(--fd-safe-bottom))}" in css
    assert "#launchpad-deck,\n#pipeline-rail{scroll-margin-top:108px}" in css


def test_sticky_header_selector_matches_only_desktop_workflow_views() -> None:
    for view_path in DESKTOP_STICKY_VIEWS:
        html = view_path.read_text(encoding="utf-8")
        assert re.search(r'<header\s+class="[^"]*\bsticky\b[^"]*"', html), (
            f"Expected sticky <header> in {view_path.relative_to(REPO_ROOT)}"
        )

    for view_path in NON_STICKY_VIEWS:
        html = view_path.read_text(encoding="utf-8")
        assert not re.search(r'<header\s+class="[^"]*\b(sticky|fd-responsive-header)\b[^"]*"', html), (
            f"Non-sticky page {view_path.relative_to(REPO_ROOT)} must not have header.sticky or header.fd-responsive-header"
        )


def test_shell_js_wire_responsive_header_static_contract() -> None:
    shell_js = SHELL_JS_PATH.read_text(encoding="utf-8")
    fn_src = _extract_wire_responsive_header(shell_js)

    assert "getBoundingClientRect().height" in fn_src
    assert "--fd-header-height" in fn_src
    assert "document.documentElement.style.setProperty('--fd-header-height'" in fn_src
    assert "ResizeObserver" in fn_src
    assert "window.addEventListener('resize'" in fn_src
    assert "syncHeaderHeightVar();" in fn_src


def test_wire_responsive_header_runtime_syncs_height_var_and_guards_non_sticky() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available on PATH")

    fn_src = _extract_wire_responsive_header(SHELL_JS_PATH.read_text(encoding="utf-8"))

    harness = r"""
const vm = require('vm');
const fnSource = process.env.FD_FN_SRC;

function makeClassList(initial) {
  const set = new Set((initial || []).filter(Boolean));
  return {
    add(...cls) { cls.forEach((c) => set.add(c)); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); },
    contains(c) { return set.has(c); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    toArray() { return Array.from(set); },
  };
}

function makeEl(tag, classes) {
  const el = {
    tagName: tag.toUpperCase(),
    id: '',
    dataset: {},
    classList: makeClassList(classes),
    children: [],
    parentElement: null,
    hidden: false,
    textContent: '',
    innerHTML: '',
    _attrs: {},
    _listeners: {},
    setAttribute(k, v) { this._attrs[k] = String(v); },
    getAttribute(k) { return this._attrs[k]; },
    appendChild(child) {
      if (child.parentElement) {
        const idx = child.parentElement.children.indexOf(child);
        if (idx >= 0) child.parentElement.children.splice(idx, 1);
      }
      child.parentElement = this;
      this.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      if (child.parentElement) {
        const idx = child.parentElement.children.indexOf(child);
        if (idx >= 0) child.parentElement.children.splice(idx, 1);
      }
      child.parentElement = this;
      const refIdx = this.children.indexOf(ref);
      if (refIdx >= 0) this.children.splice(refIdx, 0, child);
      else this.children.push(child);
      return child;
    },
    addEventListener(type, cb) {
      if (!this._listeners[type]) this._listeners[type] = [];
      this._listeners[type].push(cb);
    },
    querySelector() { return null; },
    closest() { return null; },
    contains(other) { return other === this; },
    focus() {},
    getBoundingClientRect() { return { height: this._mockHeight || 0 }; },
    get firstElementChild() { return this.children[0] || null; },
  };
  return el;
}

function runScenario(opts) {
  const rootProps = {};
  const header = makeEl('header', opts.sticky ? ['sticky', 'top-0'] : ['fd-launchpad-topbar']);
  header._mockHeight = opts.initialHeight;
  const leftGroup = makeEl('div', []);
  header.appendChild(leftGroup);

  const mqListeners = [];
  const winListeners = {};
  const roInstances = [];

  const sandbox = {
    Math,
    Number,
    Boolean,
    String,
    Array,
    document: {
      documentElement: {
        style: {
          setProperty(name, value) { rootProps[name] = value; },
          getPropertyValue(name) { return rootProps[name] || ''; },
        },
      },
      querySelector(sel) { return sel === 'header' ? header : null; },
      getElementById() { return null; },
      createElement(tag) { return makeEl(tag, []); },
      addEventListener() {},
    },
    window: {
      matchMedia() {
        return {
          matches: false,
          addEventListener(type, cb) { if (type === 'change') mqListeners.push(cb); },
        };
      },
      getComputedStyle() {
        return { position: opts.sticky ? 'sticky' : 'static' };
      },
      addEventListener(type, cb) {
        if (!winListeners[type]) winListeners[type] = [];
        winListeners[type].push(cb);
      },
    },
  };

  if (opts.withResizeObserver) {
    sandbox.ResizeObserver = class FakeResizeObserver {
      constructor(cb) {
        this.cb = cb;
        this.observed = [];
        roInstances.push(this);
      }
      observe(target) { this.observed.push(target); }
    };
  }

  vm.runInNewContext(fnSource + '\nwireResponsiveHeader();', sandbox);

  const result = {
    afterInit: rootProps['--fd-header-height'] || null,
    roObservedCount: roInstances.reduce((acc, ro) => acc + ro.observed.length, 0),
    resizeListenerCount: (winListeners.resize || []).length,
  };

  if (opts.slotChangeHeight !== undefined && mqListeners.length) {
    header._mockHeight = opts.slotChangeHeight;
    mqListeners.forEach((cb) => cb({ matches: true }));
    result.afterSlotChange = rootProps['--fd-header-height'] || null;
  }

  if (opts.roHeight !== undefined && roInstances.length) {
    header._mockHeight = opts.roHeight;
    roInstances.forEach((ro) => ro.cb([]));
    result.afterResizeObserver = rootProps['--fd-header-height'] || null;
  }

  if (opts.winResizeHeight !== undefined && (winListeners.resize || []).length) {
    header._mockHeight = opts.winResizeHeight;
    winListeners.resize.forEach((cb) => cb());
    result.afterWindowResize = rootProps['--fd-header-height'] || null;
  }

  return result;
}

const out = {
  stickyWithRO: runScenario({
    sticky: true,
    withResizeObserver: true,
    initialHeight: 48.2,
    slotChangeHeight: 56.4,
    roHeight: 154.7,
  }),
  stickyFallbackResize: runScenario({
    sticky: true,
    withResizeObserver: false,
    initialHeight: 47.6,
    winResizeHeight: 162.6,
  }),
  nonStickyGuard: runScenario({
    sticky: false,
    withResizeObserver: true,
    initialHeight: 72.0,
  }),
};

process.stdout.write(JSON.stringify(out));
"""

    proc = subprocess.run(
        [node_bin, "-e", harness],
        env={"FD_FN_SRC": fn_src},
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout)

    sticky_ro = data["stickyWithRO"]
    assert sticky_ro["afterInit"] == "48px"
    assert sticky_ro["afterSlotChange"] == "56px"
    assert sticky_ro["afterResizeObserver"] == "155px"
    assert sticky_ro["roObservedCount"] == 1
    assert sticky_ro["resizeListenerCount"] == 0

    sticky_fb = data["stickyFallbackResize"]
    assert sticky_fb["afterInit"] == "48px"
    assert sticky_fb["roObservedCount"] == 0
    assert sticky_fb["resizeListenerCount"] == 1
    assert sticky_fb["afterWindowResize"] == "163px"

    non_sticky = data["nonStickyGuard"]
    assert non_sticky["afterInit"] is None
    assert non_sticky["roObservedCount"] == 0
    assert non_sticky["resizeListenerCount"] == 0
