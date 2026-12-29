"""Regression tests for shared createAccessibleDialog migration across all five
FlightDeck modal overlays, canClose busy guard, overflow remove-matter trigger
restoration, and portfolio drawer Enter-key scoping."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
INDEX_HTML = DASHBOARD_DIR / "index.html"
NODE_BIN = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE_BIN is not None, "node runtime is required for frontend JS unit tests"
    res = subprocess.run(
        [NODE_BIN, "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip().splitlines()[-1])


_DOM_HARNESS = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function makeClassList(el) {{
  return {{
    add(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.add(c));
      el.className = Array.from(set).join(' ');
    }},
    remove(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.delete(c));
      el.className = Array.from(set).join(' ');
    }},
    toggle(c, force) {{
      const has = this.contains(c);
      const next = force === undefined ? !has : Boolean(force);
      if (next) this.add(c); else this.remove(c);
      return next;
    }},
    contains(c) {{
      return (el.className || '').split(/\\s+/).includes(c);
    }}
  }};
}}

function matchesSingle(el, sel) {{
  if (!el || !sel) return false;
  sel = sel.trim();
  if (!sel) return false;
  if (sel === '[hidden]') return Boolean(el.hidden);
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel === 'a[href]') return el.tagName === 'A' && Boolean(el.href || el.attributes.href);
  if (sel === 'area[href]') return el.tagName === 'AREA' && Boolean(el.href || el.attributes.href);
  if (sel === 'button:not([disabled])') return el.tagName === 'BUTTON' && !el.disabled;
  if (sel === 'input:not([disabled]):not([type="hidden"])') return el.tagName === 'INPUT' && !el.disabled && el.type !== 'hidden';
  if (sel === 'select:not([disabled])') return el.tagName === 'SELECT' && !el.disabled;
  if (sel === 'textarea:not([disabled])') return el.tagName === 'TEXTAREA' && !el.disabled;
  if (sel === '[tabindex]:not([tabindex="-1"])') {{
    const ti = el.attributes.tabindex;
    return ti !== undefined && String(ti) !== '-1';
  }}
  const attrMatch = sel.match(/^([a-z]*)\\[([a-z-]+)(?:="([^"]*)")?\\]$/i);
  if (attrMatch) {{
    const [, tag, attr, val] = attrMatch;
    if (tag && el.tagName !== tag.toUpperCase()) return false;
    if (attr.startsWith('data-')) {{
      const camel = attr.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      if (val === undefined) return el.dataset[camel] !== undefined;
      return String(el.dataset[camel] || '') === val;
    }}
    if (val === undefined) return el.attributes[attr] !== undefined;
    return el.attributes[attr] === val;
  }}
  return el.tagName === sel.toUpperCase();
}}

function matchesSel(el, sel) {{
  return sel.split(',').some(part => {{
    const tokens = part.trim().split(/\\s+/);
    if (tokens.length === 1) return matchesSingle(el, tokens[0]);
    if (!matchesSingle(el, tokens[tokens.length - 1])) return false;
    let cur = el.parentElement;
    for (let i = tokens.length - 2; i >= 0; i--) {{
      let found = false;
      while (cur) {{
        if (matchesSingle(cur, tokens[i])) {{ found = true; cur = cur.parentElement; break; }}
        cur = cur.parentElement;
      }}
      if (!found) return false;
    }}
    return true;
  }});
}}

function queryAll(root, sel) {{
  const out = [];
  function walk(node) {{
    if (!node || !node.children) return;
    for (const c of node.children) {{
      if (matchesSel(c, sel)) out.push(c);
      walk(c);
    }}
  }}
  walk(root);
  return out;
}}

function createEnv(opts) {{
  const o = opts || {{}};
  const docListeners = {{}};
  let activeEl = null;

  function createElement(tag) {{
    const el = {{
      tagName: String(tag).toUpperCase(),
      id: '',
      className: '',
      value: '',
      href: '',
      src: '',
      type: '',
      title: '',
      placeholder: '',
      checked: false,
      disabled: false,
      hidden: false,
      isContentEditable: false,
      dataset: {{}},
      attributes: {{}},
      children: [],
      childNodes: [],
      parentElement: null,
      listeners: {{}},
      setAttribute(k, v) {{
        this.attributes[k] = String(v);
        if (k === 'id') this.id = String(v);
        if (k === 'type') this.type = String(v);
        if (k === 'class') this.className = String(v);
        if (k === 'hidden') this.hidden = true;
        if (k.startsWith('data-')) {{
          const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
          this.dataset[camel] = String(v);
        }}
      }},
      getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
      hasAttribute(k) {{ return this.attributes[k] !== undefined; }},
      removeAttribute(k) {{ delete this.attributes[k]; }},
      appendChild(child) {{
        child.parentElement = this;
        this.children.push(child);
        this.childNodes.push(child);
        return child;
      }},
      removeChild(child) {{
        const i = this.children.indexOf(child);
        if (i >= 0) this.children.splice(i, 1);
        const j = this.childNodes.indexOf(child);
        if (j >= 0) this.childNodes.splice(j, 1);
        child.parentElement = null;
        return child;
      }},
      insertBefore(child, ref) {{
        child.parentElement = this;
        const idx = this.children.indexOf(ref);
        if (idx >= 0) this.children.splice(idx, 0, child);
        else this.children.push(child);
        return child;
      }},
      insertAdjacentElement(pos, child) {{
        child.parentElement = this.parentElement;
        if (this.parentElement) this.parentElement.children.push(child);
        return child;
      }},
      contains(target) {{
        let cur = target;
        while (cur) {{
          if (cur === this) return true;
          cur = cur.parentElement;
        }}
        return false;
      }},
      addEventListener(evt, fn) {{
        if (!this.listeners[evt]) this.listeners[evt] = [];
        this.listeners[evt].push(fn);
      }},
      dispatch(evt, eventObj) {{
        const fns = this.listeners[evt] || [];
        const ev = Object.assign({{
          currentTarget: this,
          target: this,
          defaultPrevented: false,
          preventDefault() {{ this.defaultPrevented = true; }},
          stopPropagation() {{}}
        }}, eventObj || {{}});
        fns.forEach(fn => fn.call(this, ev));
        return ev;
      }},
      click() {{ return this.dispatch('click'); }},
      focus() {{ activeEl = this; }},
      scrollIntoView() {{}},
      querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
      querySelectorAll(sel) {{ return queryAll(this, sel); }},
      closest(sel) {{
        let cur = this;
        while (cur) {{
          if (matchesSel(cur, sel)) return cur;
          cur = cur.parentElement;
        }}
        return null;
      }}
    }};
    el.classList = makeClassList(el);
    let _textContent = '';
    Object.defineProperty(el, 'textContent', {{
      configurable: true,
      get() {{ return _textContent; }},
      set(v) {{ _textContent = String(v == null ? '' : v); this.children = []; this.childNodes = []; }}
    }});
    let _innerHTML = '';
    Object.defineProperty(el, 'innerHTML', {{
      configurable: true,
      get() {{ return _innerHTML; }},
      set(v) {{
        _innerHTML = String(v);
        this.children = [];
        this.childNodes = [];
        const stack = [this];
        const voidTags = new Set(['input', 'br', 'hr', 'img', 'circle', 'line', 'polyline', 'path']);
        const tokenRe = /<(\\/?)([a-z0-9-]+)([^>]*)>/gi;
        let m;
        while ((m = tokenRe.exec(_innerHTML)) !== null) {{
          const isClose = m[1] === '/';
          const tag = m[2].toLowerCase();
          const attrStr = m[3] || '';
          const selfClose = attrStr.trim().endsWith('/') || voidTags.has(tag);
          if (isClose) {{
            if (stack.length > 1) stack.pop();
            continue;
          }}
          const child = createElement(tag);
          const attrRe = /([a-z0-9-]+)(?:="([^"]*)")?/gi;
          let am;
          while ((am = attrRe.exec(attrStr)) !== null) {{
            const k = am[1];
            const val = am[2] !== undefined ? am[2] : '';
            if (k === 'disabled') child.disabled = true;
            else if (k === 'hidden') child.hidden = true;
            else if (k === 'checked') child.checked = true;
            else child.setAttribute(k, val);
          }}
          stack[stack.length - 1].appendChild(child);
          if (!selfClose) stack.push(child);
        }}
      }}
    }});
    return el;
  }}

  const body = createElement('body');
  const header = createElement('header');
  const pillBox = createElement('div');
  const matterSpan = createElement('span');
  matterSpan.id = 'active-matter-id';
  matterSpan.textContent = 'MAT-20261216-001';
  pillBox.appendChild(matterSpan);
  header.appendChild(pillBox);
  body.appendChild(header);
  activeEl = body;

  const doc = {{
    readyState: 'loading',
    body,
    head: createElement('head'),
    documentElement: createElement('html'),
    get activeElement() {{ return activeEl; }},
    set activeElement(v) {{ activeEl = v; }},
    createElement,
    contains(target) {{ return body.contains(target); }},
    getElementById(id) {{ return queryAll(body, '#' + id)[0] || null; }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener(evt, fn) {{
      if (!docListeners[evt]) docListeners[evt] = [];
      docListeners[evt].push(fn);
    }},
    dispatchKeydown(key, extra) {{
      const ev = Object.assign({{
        key,
        shiftKey: false,
        ctrlKey: false,
        metaKey: false,
        altKey: false,
        target: activeEl,
        defaultPrevented: false,
        preventDefault() {{ this.defaultPrevented = true; }},
        stopPropagation() {{}}
      }}, extra || {{}});
      (docListeners['keydown'] || []).forEach(fn => fn(ev));
      return ev;
    }}
  }};

  const storage = {{}};
  const navigations = [];
  const win = {{
    document: doc,
    location: {{
      pathname: o.pathname || '/pipeline.html',
      search: '',
      hash: '',
      href: 'http://localhost' + (o.pathname || '/pipeline.html'),
      assign(url) {{ navigations.push(url); }}
    }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    sessionStorage: {{
      getItem() {{ return null; }},
      setItem() {{}},
      removeItem() {{}}
    }},
    navigator: {{ onLine: true }},
    history: {{ replaceState() {{}} }},
    getComputedStyle() {{ return {{ display: 'block', visibility: 'visible' }}; }},
    addEventListener() {{}},
    setTimeout(fn) {{ fn(); return 1; }},
    clearTimeout() {{}}
  }};

  const ctx = vm.createContext({{
    window: win,
    document: doc,
    location: win.location,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    navigator: win.navigator,
    history: win.history,
    console,
    URL,
    URLSearchParams,
    setTimeout: win.setTimeout,
    clearTimeout: win.clearTimeout,
    Promise,
    fetch: o.fetch || (() => Promise.resolve({{ ok: true, status: 200, json: () => Promise.resolve({{ matters: [], total_count: 0, filtered_count: 0 }}) }}))
  }});

  vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-core.js', 'utf8'), ctx);
  if (o.loadShell) {{
    vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-shell.js', 'utf8'), ctx);
  }}
  if (o.loadActions) {{
    vm.runInContext(fs.readFileSync(ASSETS + '/flightdeck-actions.js', 'utf8'), ctx);
  }}

  return {{ ctx, win, doc, body, createElement, navigations }};
}}
"""


def test_create_accessible_dialog_can_close_guard_and_window_export() -> None:
    result = _run_node(
        _DOM_HARNESS
        + """
const { win, doc, body, createElement } = createEnv();
const trigger = createElement('button');
trigger.id = 'trigger-btn';
body.appendChild(trigger);

const modal = createElement('div');
modal.id = 'test-modal';
modal.hidden = true;
const firstBtn = createElement('button');
firstBtn.id = 'first-btn';
const inactiveTab = createElement('button');
inactiveTab.id = 'inactive-tab';
inactiveTab.setAttribute('tabindex', '-1');
const lastBtn = createElement('button');
lastBtn.id = 'last-btn';
modal.appendChild(firstBtn);
modal.appendChild(inactiveTab);
modal.appendChild(lastBtn);
body.appendChild(modal);

let busy = true;
let onCloseCalls = 0;
const dialog = win.createAccessibleDialog(modal, {
  labelledBy: 'test-title',
  canClose: () => !busy,
  onClose: () => { onCloseCalls += 1; }
});

trigger.focus();
dialog.open(trigger);
const focusedOnOpen = doc.activeElement.id;

// Tab from lastBtn wraps to firstBtn; Shift+Tab from firstBtn wraps to lastBtn
lastBtn.focus();
doc.dispatchKeydown('Tab');
const wrappedForward = doc.activeElement.id;

doc.dispatchKeydown('Tab', { shiftKey: true });
const wrappedBackward = doc.activeElement.id;

// While busy=true, both Escape and direct close() must be blocked
doc.dispatchKeydown('Escape');
const hiddenAfterBusyEsc = modal.hidden;
dialog.close({ restoreFocus: true });
const hiddenAfterBusyClose = modal.hidden;
const onCloseWhileBusy = onCloseCalls;

// Once busy=false, Escape closes modal, fires onClose, and restores focus to trigger
busy = false;
doc.dispatchKeydown('Escape');
const hiddenAfterReadyEsc = modal.hidden;
const focusedAfterClose = doc.activeElement.id;

console.log(JSON.stringify({
  exported: typeof win.createAccessibleDialog === 'function',
  focusedOnOpen,
  wrappedForward,
  wrappedBackward,
  hiddenAfterBusyEsc,
  hiddenAfterBusyClose,
  onCloseWhileBusy,
  hiddenAfterReadyEsc,
  onCloseAfterReady: onCloseCalls,
  focusedAfterClose
}));
"""
    )

    assert result["exported"] is True
    assert result["focusedOnOpen"] == "first-btn"
    assert result["wrappedForward"] == "first-btn"
    assert result["wrappedBackward"] == "last-btn"
    assert result["hiddenAfterBusyEsc"] is False
    assert result["hiddenAfterBusyClose"] is False
    assert result["onCloseWhileBusy"] == 0
    assert result["hiddenAfterReadyEsc"] is True
    assert result["onCloseAfterReady"] == 1
    assert result["focusedAfterClose"] == "trigger-btn"


def test_cmdk_and_portfolio_drawer_focus_trap_enter_scoping_and_remove_trigger() -> None:
    result = _run_node(
        _DOM_HARNESS
        + """
const matters = [
  { matter_id: 'MAT-20261216-001', nickname: '726 Rig', entity: 'SpatialOps', isolated: true, selectedStage: '03-m1', quote_usd: 3600 },
  { matter_id: 'MAT-20261214-004', nickname: 'Grid Array', entity: 'FieldIT', isolated: false, selectedStage: '02', quote_usd: 4800 }
];
const fetchUrls = [];
const env = createEnv({
  loadActions: true,
  fetch: (url) => {
    fetchUrls.push(String(url));
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ matters, total_count: matters.length, filtered_count: matters.length })
    });
  }
});
const { ctx, win, doc, body, createElement, navigations } = env;
ctx.wireMatterSwitcher();
ctx.wireCommandPalette();

// 1. Command Palette: Tab trap, ArrowDown, Escape focus restoration
const cmdkTrigger = createElement('button');
cmdkTrigger.id = 'cmdk-trigger';
body.appendChild(cmdkTrigger);
cmdkTrigger.focus();
win.openCommandPalette(cmdkTrigger);
const cmdkModal = doc.getElementById('fd-cmdk-modal');
const cmdkBackdrop = doc.getElementById('fd-cmdk-backdrop');
const cmdkInput = doc.getElementById('fd-cmdk-input');
const cmdkOpenFocus = doc.activeElement.id;
doc.dispatchKeydown('ArrowDown');
const cmdkSelectedAfterDown = doc.querySelectorAll('#fd-cmdk-list .fd-cmdk-item').findIndex(r => r.getAttribute('aria-selected') === 'true');
doc.dispatchKeydown('Tab', { shiftKey: true });
const cmdkTrappedInside = cmdkModal.contains(doc.activeElement);
doc.dispatchKeydown('Escape');
const cmdkClosedAndRestored = cmdkModal.hidden && cmdkBackdrop.hidden && doc.activeElement.id === 'cmdk-trigger';

// 2. Portfolio Drawer: Tab trap, Enter on SpatialOps chip and isoFilterBtn does NOT switch/close
const listBtn = doc.getElementById('fd-matter-list-btn');
listBtn.focus();
listBtn.click();
const drawer = doc.getElementById('fd-matter-portfolio-drawer');
const searchInput = doc.getElementById('fd-portfolio-search');
const spatialChip = drawer.querySelector('button[data-filter-entity="SpatialOps"]');
const isoBtn = doc.getElementById('fd-portfolio-iso');

// Wait a microtask for fetchPortfolio() to populate rows
Promise.resolve().then(() => Promise.resolve()).then(() => {
  // Shift+Tab from first focusable wraps inside drawer
  const firstFocus = doc.getElementById('fd-portfolio-close');
  firstFocus.focus();
  doc.dispatchKeydown('Tab', { shiftKey: true });
  const drawerShiftTabInside = drawer.contains(doc.activeElement);

  // Enter on SpatialOps chip must NOT preventDefault or close drawer
  spatialChip.focus();
  const chipEnterEv = doc.dispatchKeydown('Enter');
  const drawerOpenAfterChipEnter = !drawer.hidden;
  const chipEnterNotHijacked = !chipEnterEv.defaultPrevented;

  // Enter on isoFilterBtn must NOT preventDefault or close drawer
  isoBtn.focus();
  const isoEnterEv = doc.dispatchKeydown('Enter');
  const drawerOpenAfterIsoEnter = !drawer.hidden;
  const isoEnterNotHijacked = !isoEnterEv.defaultPrevented;

  // Escape closes drawer and restores focus to listBtn
  doc.dispatchKeydown('Escape');
  const drawerRestoredToListBtn = drawer.hidden && doc.activeElement.id === 'fd-matter-list-btn';

  // 3. Overflow Remove Matter modal restores focus to visible #fd-more-menu-btn
  const moreBtn = doc.getElementById('fd-more-menu-btn');
  const removeBtn = doc.getElementById('fd-remove-matter-btn');
  moreBtn.focus();
  moreBtn.click();
  removeBtn.click();
  const removeModal = doc.getElementById('fd-remove-matter-modal');
  const removeModalOpened = Boolean(removeModal);
  doc.dispatchKeydown('Escape');
  const removeFocusAfterCancel = doc.activeElement.id;

  console.log(JSON.stringify({
    cmdkOpenFocus,
    cmdkSelectedAfterDown,
    cmdkTrappedInside,
    cmdkClosedAndRestored,
    drawerShiftTabInside,
    drawerOpenAfterChipEnter,
    chipEnterNotHijacked,
    drawerOpenAfterIsoEnter,
    isoEnterNotHijacked,
    drawerRestoredToListBtn,
    removeModalOpened,
    removeFocusAfterCancel,
    navCount: navigations.length
  }));
});
"""
    )

    assert result["cmdkOpenFocus"] == "fd-cmdk-input"
    assert result["cmdkSelectedAfterDown"] == 1
    assert result["cmdkTrappedInside"] is True
    assert result["cmdkClosedAndRestored"] is True
    assert result["drawerShiftTabInside"] is True
    assert result["drawerOpenAfterChipEnter"] is True
    assert result["chipEnterNotHijacked"] is True
    assert result["drawerOpenAfterIsoEnter"] is True
    assert result["isoEnterNotHijacked"] is True
    assert result["drawerRestoredToListBtn"] is True
    assert result["removeModalOpened"] is True
    assert result["removeFocusAfterCancel"] == "fd-more-menu-btn"
    assert result["navCount"] == 0


def test_closeout_modal_focus_trap_and_busy_guard() -> None:
    result = _run_node(
        _DOM_HARNESS
        + """
let resolvePost = null;
const env = createEnv({
  loadShell: true,
  fetch: (url, opts) => {
    if (opts && opts.method === 'POST') {
      return new Promise((resolve) => { resolvePost = resolve; });
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ matter_id: 'MAT-20261216-001', gates: {} }) });
  }
});
const { win, doc, body, createElement } = env;
const trigger = createElement('button');
trigger.id = 'closeout-trigger';
body.appendChild(trigger);
trigger.focus();

win.openMatterCloseoutModal({ triggerEl: trigger, matterId: 'MAT-20261216-001' });
const backdrop = doc.getElementById('fd-closeout-modal-backdrop');
const panel = doc.getElementById('fd-closeout-modal');
const openedFocus = doc.activeElement.id;

// Shift+Tab from first focusable wraps inside panel
doc.dispatchKeydown('Tab', { shiftKey: true });
const trappedInside = panel.contains(doc.activeElement);

// Trigger an in-flight POST (busy=true) and press Escape
const freezeBtn = doc.getElementById('fd-closeout-freeze-btn');
freezeBtn.click();
doc.dispatchKeydown('Escape');
const stillOpenWhileBusy = !panel.hidden && !backdrop.hidden;

// Complete the POST -> modal closes and restores focus to trigger
resolvePost({ ok: true, status: 200, json: () => Promise.resolve({ state: { matter_id: 'MAT-20261216-001', frozenRelease: true } }) });
Promise.resolve().then(() => Promise.resolve()).then(() => Promise.resolve()).then(() => {
  console.log(JSON.stringify({
    openedFocus,
    trappedInside,
    stillOpenWhileBusy,
    closedAfterPost: panel.hidden && backdrop.hidden,
    restoredFocus: doc.activeElement.id
  }));
});
"""
    )

    assert result["openedFocus"] == "fd-closeout-close-btn"
    assert result["trappedInside"] is True
    assert result["stillOpenWhileBusy"] is True
    assert result["closedAfterPost"] is True
    assert result["restoredFocus"] == "closeout-trigger"


def test_index_html_and_shell_modals_use_create_accessible_dialog_without_duplicate_escape() -> None:
    core_js = CORE_JS.read_text(encoding="utf-8")
    actions_js = ACTIONS_JS.read_text(encoding="utf-8")
    shell_js = SHELL_JS.read_text(encoding="utf-8")
    index_html = INDEX_HTML.read_text(encoding="utf-8")

    # Core exports window.createAccessibleDialog and supports canClose guard
    assert "window.createAccessibleDialog = createAccessibleDialog;" in core_js or "createAccessibleDialog," in core_js
    assert "typeof opts.canClose === 'function' && !opts.canClose()" in core_js

    # Actions wires portfolio drawer + cmdk to createAccessibleDialog and passes moreBtn for remove modal
    assert "const portfolioDialog = createAccessibleDialog(drawer," in actions_js
    assert "const cmdkDialog = createAccessibleDialog(modal," in actions_js
    assert "triggerEl: moreBtn" in actions_js
    assert "triggerEl: removeBtn" not in actions_js

    # Shell wires closeout modal to createAccessibleDialog with canClose and has no legacy Escape listener
    assert "backdrop._fdDialog = createAccessibleDialog(panelEl," in shell_js
    assert "backdrop._canClose = function () { return !busy; };" in shell_js
    closeout_block = shell_js[shell_js.index("function openMatterCloseoutModal") : shell_js.index("window.openMatterCloseoutModal")]
    assert "ev.key === 'Escape'" not in closeout_block

    # index.html wires both #onboarding-billing-modal and #import-matters-modal to window.createAccessibleDialog
    assert "window.createAccessibleDialog(onboardingModal," in index_html
    assert "window.createAccessibleDialog(importModal," in index_html
    # No duplicate legacy Escape listeners for onboardingModal or importModal
    assert re.search(r"e\.key\s*===\s*'Escape'\s*&&\s*onboardingModal", index_html) is None
    assert re.search(r"e\.key\s*===\s*'Escape'\s*&&\s*importModal", index_html) is None
    # Existing arrow-key tab navigation in #onboarding-billing-modal remains intact
    assert "e.key === 'ArrowRight' || e.key === 'ArrowLeft'" in index_html
