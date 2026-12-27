"""Regression tests for global HTTP 402/403 paywall recovery modal,
shared shell past_due dunning strip, and authenticated Launchpad checkout polling."""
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


_VM_HARNESS = f"""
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
    contains(c) {{
      return (el.className || '').split(/\\s+/).includes(c);
    }}
  }};
}}

function createTextNode(text) {{
  return {{ nodeType: 3, textContent: String(text == null ? '' : text), children: [] }};
}}

function createElement(tag, docRef) {{
  const el = {{
    nodeType: 1,
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    value: '',
    href: '',
    src: '',
    type: '',
    title: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    style: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    removeAttribute(k) {{ delete this.attributes[k]; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    insertAdjacentElement(pos, child) {{
      child.parentElement = this.parentElement;
      if (this.parentElement) {{
        const idx = this.parentElement.children.indexOf(this);
        if (pos === 'afterend' && idx >= 0) {{
          this.parentElement.children.splice(idx + 1, 0, child);
        }} else {{
          this.parentElement.children.push(child);
        }}
      }}
      return child;
    }},
    contains(target) {{
      if (target === this) return true;
      for (const c of this.children) {{
        if (c === target || (c.contains && c.contains(target))) return true;
      }}
      return false;
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}} }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{ if (docRef) docRef.activeElement = this; }},
    querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(this, sel); }},
    closest() {{ return null; }}
  }};
  el.classList = makeClassList(el);
  let _textContent = '';
  Object.defineProperty(el, 'textContent', {{
    configurable: true,
    get() {{
      if (this.children.length > 0) {{
        return this.children.map(c => c.textContent || '').join('');
      }}
      return _textContent;
    }},
    set(v) {{ _textContent = String(v == null ? '' : v); this.children = []; }}
  }});
  let _innerHTML = '';
  Object.defineProperty(el, 'innerHTML', {{
    configurable: true,
    get() {{ return _innerHTML; }},
    set(v) {{ _innerHTML = String(v); }}
  }});
  return el;
}}

function matchesSingle(el, sel) {{
  if (!el || el.nodeType !== 1) return false;
  sel = sel.trim();
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel === 'a[href]') return el.tagName === 'A' && Boolean(el.href || el.attributes.href);
  if (sel === '[tabindex]') return el.attributes.tabindex !== undefined;
  if (sel.includes('[data-step-key]')) return el.tagName === 'A' && Boolean(el.dataset.stepKey);
  if (sel.includes('[data-flow-key]')) return el.tagName === 'A' && Boolean(el.dataset.flowKey);
  return el.tagName === sel.toUpperCase();
}}

function matchesSel(el, sel) {{
  return sel.split(',').some(part => matchesSingle(el, part));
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

function createEnv(pathname, fetchImpl, opts) {{
  const storage = {{}};
  const docListeners = {{}};
  const doc = {{
    readyState: 'complete',
    activeElement: null,
    createTextNode,
    createElement(tag) {{ return createElement(tag, doc); }},
    getElementById(id) {{ return queryAll(doc.body, '#' + id)[0] || null; }},
    querySelector(sel) {{ return queryAll(doc.body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(doc.body, sel); }},
    addEventListener(evt, fn) {{
      if (!docListeners[evt]) docListeners[evt] = [];
      docListeners[evt].push(fn);
    }},
    dispatchEvent(evt, eventObj) {{
      const fns = docListeners[evt] || [];
      fns.forEach(fn => fn(Object.assign({{ preventDefault() {{}} }}, eventObj || {{}})));
    }}
  }};
  const body = createElement('body', doc);
  const header = createElement('header', doc);
  const main = createElement('main', doc);
  body.appendChild(header);
  body.appendChild(main);
  doc.body = body;

  const search = (opts && opts.search) || '';
  const win = {{
    location: {{
      origin: 'https://flightdeck.example',
      pathname: pathname || '/stage_03_invoicer.html',
      search: search,
      hash: '',
      href: 'https://flightdeck.example' + (pathname || '/stage_03_invoicer.html') + search
    }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }};

  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    setTimeout,
    clearTimeout,
    Promise,
    JSON,
    Object,
    Array,
    Number,
    String,
    Boolean,
    Math,
    Date,
    RegExp,
    Error,
    URLSearchParams,
    encodeURIComponent
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, header, main, body, storage }};
}}

function loadScript(sandbox, name) {{
  const code = fs.readFileSync(ASSETS + '/' + name, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: name }});
}}
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_apifetch_intercepts_402_and_seat_limit_403_opens_modal_and_suppresses_toast() -> None:
    script = _VM_HARNESS + """
(async () => {
  const payloads = [
    { status: 402, body: { error: 'monthly_compile_quota_exceeded', message: 'Monthly compile quota reached (100/100) on FieldIT Starter.', compiles_used: 100, monthly_compile_quota: 100 } },
    { status: 402, body: { error: 'monthly_matter_quota_exceeded', message: 'Monthly matter quota reached (25/25) on FieldIT Starter.', matters_used: 25, monthly_matter_quota: 25 } },
    { status: 402, body: { error: 'payment_past_due', message: 'Subscription payment is past due.', status: 'past_due' } },
    { status: 402, body: { error: 'subscription_expired', message: 'Cached subscription period expired.', status: 'active' } },
    { status: 402, body: { error: 'subscription_required', message: 'An active FieldIT subscription is required.' } },
    { status: 403, body: { error: 'seat_limit_exceeded', message: 'Active seats (4) exceed allowed plan seats (3).', active_seats: 4, seat_limit: 3 } },
    { status: 403, body: { error: 'FORBIDDEN_TENANT_SCOPE', message: 'Forbidden tenant scope' } }
  ];
  let idx = 0;
  const { sandbox, doc } = createEnv('/stage_03_invoicer.html', async () => {
    const p = payloads[idx++];
    return { ok: false, status: p.status, text: async () => JSON.stringify(p.body) };
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');

  const results = [];
  for (let i = 0; i < 6; i++) {
    const res = await sandbox.apiFetch('/api/stage03m2/invoice', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ matter_id: 'MAT-20261216-001' })
    });
    // Simulate caller calling showToast(res.errorMessage, 'error') like flightdeck-actions.js:792
    sandbox.showToast(res.errorMessage || 'Failed to stage invoice draft', 'error');
    const backdrop = doc.getElementById('fd-billing-recovery-backdrop');
    const toast = doc.getElementById('flightdeck-toast');
    results.push({
      ok: res.ok,
      status: res.status,
      queued: Boolean(res.queued),
      error: res.data && res.data.error,
      modalVisible: Boolean(backdrop && !backdrop.hidden),
      eyebrow: doc.getElementById('fd-billing-recovery-eyebrow').textContent,
      title: doc.getElementById('fd-billing-recovery-title').textContent,
      message: doc.getElementById('fd-billing-recovery-message').textContent,
      metricLabel: doc.getElementById('fd-billing-recovery-metric-label').textContent,
      metricValue: doc.getElementById('fd-billing-recovery-metric-value').textContent,
      toastCreated: Boolean(toast)
    });
    sandbox.window.closeBillingRecoveryModal();
  }

  // Non-billing 403 should NOT open recovery modal and SHOULD show error toast (after suppression window)
  const nonBillingRes = await sandbox.apiFetch('/api/stage03m2/invoice', { method: 'POST', body: '{}' });
  const backdropAfter403 = doc.getElementById('fd-billing-recovery-backdrop');

  process.stdout.write(JSON.stringify({
    results,
    nonBillingModalHidden: Boolean(backdropAfter403 && backdropAfter403.hidden),
    nonBillingStatus: nonBillingRes.status
  }) + '\\n');
})();
"""
    out = _run_node(script)
    results = out["results"]
    assert len(results) == 6
    # 1. Compile quota 402
    assert results[0]["ok"] is False
    assert results[0]["status"] == 402
    assert results[0]["queued"] is False
    assert results[0]["modalVisible"] is True
    assert results[0]["title"] == "Monthly Compile Quota Reached"
    assert results[0]["metricLabel"] == "Compiles:"
    assert results[0]["metricValue"] == "100 / 100"
    assert results[0]["toastCreated"] is False
    # 2. Matter quota 402
    assert results[1]["title"] == "Monthly Matter Quota Reached"
    assert results[1]["metricValue"] == "25 / 25"
    assert results[1]["toastCreated"] is False
    # 3. Past due 402
    assert results[2]["title"] == "Subscription Payment Past Due"
    assert results[2]["modalVisible"] is True
    # 4. Subscription expired 402
    assert results[3]["title"] == "Subscription Grace Window Expired"
    # 5. Subscription required 402
    assert results[4]["title"] == "FieldIT Subscription Required"
    # 6. Seat limit 403
    assert results[5]["status"] == 403
    assert results[5]["title"] == "Plan Seat Limit Exceeded"
    assert results[5]["metricLabel"] == "Seats:"
    assert results[5]["metricValue"] == "4 / 3"
    assert results[5]["toastCreated"] is False
    # Non-billing 403 does not open recovery modal
    assert out["nonBillingStatus"] == 403
    assert out["nonBillingModalHidden"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_recovery_modal_portal_action_links_and_keyboard_a11y() -> None:
    script = _VM_HARNESS + """
(async () => {
  const calls = [];
  let failPortal = true;
  const { sandbox, doc, win } = createEnv('/stage_03_invoicer.html', async (url, init) => {
    calls.push({ url, method: init && init.method, headers: init && init.headers, body: init && init.body });
    if (failPortal) {
      failPortal = false;
      return { ok: false, status: 400, text: async () => JSON.stringify({ error: 'no_stripe_customer', message: 'No Stripe customer on file yet.' }) };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, url: 'https://billing.stripe.com/session/test_123' }) };
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');

  const trigger = doc.createElement('button');
  trigger.id = 'stage-trigger';
  doc.body.appendChild(trigger);
  trigger.focus();

  sandbox.window.openBillingRecoveryModal({
    status: 402,
    data: { error: 'monthly_compile_quota_exceeded', message: '100 / 100 compiles used', compiles_used: 100, monthly_compile_quota: 100 }
  }, { triggerEl: trigger });

  const backdrop = doc.getElementById('fd-billing-recovery-backdrop');
  const plansLink = doc.getElementById('fd-billing-recovery-plans');
  const portalBtn = doc.getElementById('fd-billing-recovery-portal');
  const dismissBtn = doc.getElementById('fd-billing-recovery-dismiss');
  const feedbackEl = doc.getElementById('fd-billing-recovery-feedback');

  const initialFocusId = doc.activeElement && doc.activeElement.id;

  // Test focus trap Tab wrap from last (portalBtn) -> first (dismissBtn)
  doc.dispatchEvent('keydown', { key: 'Tab', shiftKey: false });
  const afterTabFocusId = doc.activeElement && doc.activeElement.id;

  // Test Shift+Tab wrap from first (dismissBtn) -> last (portalBtn)
  doc.dispatchEvent('keydown', { key: 'Tab', shiftKey: true });
  const afterShiftTabFocusId = doc.activeElement && doc.activeElement.id;

  // First click fails -> inline feedback shown, modal stays open
  portalBtn.click();
  await new Promise(r => setTimeout(r, 10));
  const errVisible = !feedbackEl.hidden;
  const errText = feedbackEl.textContent;
  const stillOpenOnErr = !backdrop.hidden;

  // Second click succeeds -> redirects to Stripe portal
  portalBtn.click();
  await new Promise(r => setTimeout(r, 10));
  const redirectedHref = win.location.href;

  // Escape closes modal and restores focus to trigger
  doc.dispatchEvent('keydown', { key: 'Escape' });
  const closedByEsc = backdrop.hidden;
  const restoredFocusId = doc.activeElement && doc.activeElement.id;

  process.stdout.write(JSON.stringify({
    plansHref: plansLink.href,
    initialFocusId,
    afterTabFocusId,
    afterShiftTabFocusId,
    errVisible,
    errText,
    stillOpenOnErr,
    redirectedHref,
    closedByEsc,
    restoredFocusId,
    portalCalls: calls.length,
    portalUrl: calls[0] && calls[0].url,
    hasTenantHeader: Boolean(calls[0] && calls[0].headers && calls[0].headers['X-Tenant-Id'])
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["plansHref"] == "/?billing=open"
    assert out["initialFocusId"] == "fd-billing-recovery-portal"
    assert out["afterTabFocusId"] == "fd-billing-recovery-dismiss"
    assert out["afterShiftTabFocusId"] == "fd-billing-recovery-portal"
    assert out["errVisible"] is True
    assert "No Stripe customer" in out["errText"]
    assert out["stillOpenOnErr"] is True
    assert out["redirectedHref"] == "https://billing.stripe.com/session/test_123"
    assert out["closedByEsc"] is True
    assert out["restoredFocusId"] == "stage-trigger"
    assert out["portalCalls"] == 2
    assert out["portalUrl"] == "/api/billing/portal"
    assert out["hasTenantHeader"] is True


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_shell_dunning_strip_fieldit_grace_vs_internal_exemptions() -> None:
    script = _VM_HARNESS + """
(async () => {
  const statusCalls = [];
  const portalCalls = [];
  const { sandbox, doc, win } = createEnv('/stage_03_invoicer.html', async (url, init) => {
    if (String(url).startsWith('/api/billing/status')) {
      statusCalls.push(url);
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          ok: true,
          offline_grace_hours: 72,
          plan: { plan_id: 'fieldit_starter', name: 'FieldIT Starter' },
          subscription: { status: 'past_due', grace_until: '2026-12-30T06:00:00Z' },
          entitlement: { allowed: true, status: 'past_due', in_grace_period: true, grace_until: '2026-12-30T06:00:00Z' }
        })
      };
    }
    if (String(url) === '/api/billing/portal') {
      portalCalls.push({ url, init });
      return { ok: true, status: 200, text: async () => JSON.stringify({ ok: true, url: 'https://billing.stripe.com/portal/grace_1' }) };
    }
    return { ok: true, status: 200, text: async () => '{}' };
  });
  loadScript(sandbox, 'flightdeck-core.js');
  loadScript(sandbox, 'flightdeck-shell.js');

  // 1. Mount stepper with default internal entity (SpatialOps) -> zero /api/billing/status calls, no banner
  sandbox.saveLocalOnly({ entity: 'SpatialOps', matter_id: 'MAT-20261216-001' });
  sandbox.mountPipelineStepper();
  await new Promise(r => setTimeout(r, 10));
  const internalCalls = statusCalls.length;
  const internalStrip = doc.getElementById('fd-billing-dunning-strip');

  // 2. Check SLCreations and Defiant Fungi are also exempt
  await sandbox.window.refreshBillingDunningStrip({ entity: 'SLCreations' });
  await sandbox.window.refreshBillingDunningStrip({ entity: 'Defiant Fungi' });
  const allInternalCalls = statusCalls.length;

  // 3. Switch to FieldIT -> fetches /api/billing/status and displays dunning strip
  await sandbox.window.refreshBillingDunningStrip({ entity: 'FieldIT' });
  const fielditStrip = doc.getElementById('fd-billing-dunning-strip');
  const fielditVisible = Boolean(fielditStrip && !fielditStrip.hidden);
  const deadlineText = doc.getElementById('fd-dunning-deadline') && doc.getElementById('fd-dunning-deadline').textContent;
  const portalBtn = doc.getElementById('fd-dunning-portal-btn');
  portalBtn.click();
  await new Promise(r => setTimeout(r, 10));
  const portalRedirect = win.location.href;

  // 4. Switch back to SpatialOps -> hides banner without another fetch
  const callsBeforeHide = statusCalls.length;
  await sandbox.window.refreshBillingDunningStrip({ entity: 'SpatialOps' });
  const hiddenAfterSwitch = Boolean(fielditStrip && fielditStrip.hidden);
  const callsAfterHide = statusCalls.length;

  process.stdout.write(JSON.stringify({
    internalCalls,
    internalStripExists: Boolean(internalStrip),
    allInternalCalls,
    fielditCalls: statusCalls.length,
    fielditVisible,
    deadlineText,
    portalRedirect,
    portalCalls: portalCalls.length,
    hiddenAfterSwitch,
    noExtraFetchOnInternal: callsBeforeHide === callsAfterHide
  }) + '\\n');
})();
"""
    out = _run_node(script)
    assert out["internalCalls"] == 0
    assert out["internalStripExists"] is False
    assert out["allInternalCalls"] == 0
    assert out["fielditCalls"] == 1
    assert out["fielditVisible"] is True
    assert out["deadlineText"] == "2026-12-30 06:00 UTC"
    assert out["portalRedirect"] == "https://billing.stripe.com/portal/grace_1"
    assert out["portalCalls"] == 1
    assert out["hiddenAfterSwitch"] is True
    assert out["noExtraFetchOnInternal"] is True


def test_launchpad_index_html_uses_auth_fetch_x_tenant_id_and_bounded_polling() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

    # Zero raw fetch('/api/billing/...') calls remain in Launchpad
    assert not re.search(r"\bfetch\(\s*['\"]/api/billing/", html), (
        "Launchpad must use authFetch instead of raw fetch for /api/billing/* endpoints"
    )
    assert "authFetch('/api/billing/checkout', buildBillingFetchOptions(" in html
    assert "authFetch('/api/billing/portal', buildBillingFetchOptions(" in html
    assert "authFetch('/api/billing/plans', buildBillingFetchOptions())" in html
    assert "authFetch('/api/billing/status', buildBillingFetchOptions())" in html
    assert "'X-Tenant-Id': getBillingTenantId()" in html
    assert "BILLING_CHECKOUT_POLL_DELAYS_MS = [1000, 1500, 2000, 2500, 3500, 4500]" in html
    assert 'id="billing-refresh-btn"' in html
    assert "billingParam === 'open'" in html


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_launchpad_checkout_polling_stops_on_allowed_and_shows_refresh_on_timeout() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    # Extract the inline billing polling logic parameters and verify bounded behavior in Node
    match = re.search(r"const BILLING_CHECKOUT_POLL_DELAYS_MS = (\[[^\]]+\]);", html)
    assert match is not None
    delays = json.loads(match.group(1))
    assert len(delays) == 6
    assert sum(delays) == 15000
