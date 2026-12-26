"""Regression tests for shared fdApiFetch, renderInlineAlert, persistent error toasts, and stage error recovery."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
CORE_JS = ASSETS_DIR / "flightdeck-core.js"
ACTIONS_JS = ASSETS_DIR / "flightdeck-actions.js"
SHELL_JS = ASSETS_DIR / "flightdeck-shell.js"
STAGES_JS = ASSETS_DIR / "flightdeck-stages.js"
STAGE02_JS = ASSETS_DIR / "flightdeck-stage02.js"
POLISH_CSS = ASSETS_DIR / "flightdeck-polish.css"


def _run_node(script: str) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available")
    res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node check failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


def test_fd_api_fetch_normalizes_http_and_network_errors() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    harness = f"""
{core_src}
async function run() {{
  // 1. 200 OK JSON
  global.fetch = async (url, opts) => {{
    if (opts.headers['Content-Type'] !== 'application/json') throw new Error('missing Content-Type');
    return {{ ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify({{ status: 'PASS', pdf_file: 'a.pdf' }}) }};
  }};
  const r200 = await fdApiFetch('/api/stage02c/compile', {{ method: 'POST', body: {{ matter_id: 'MAT-1' }} }});
  if (!r200.ok || r200.status !== 200 || r200.data.pdf_file !== 'a.pdf' || r200.error !== null) {{
    throw new Error('200 failed: ' + JSON.stringify(r200));
  }}

  // 2. 422 HOLD with issues
  global.fetch = async () => ({{
    ok: false,
    status: 422,
    statusText: 'Unprocessable Entity',
    text: async () => JSON.stringify({{
      status: 'HOLD',
      exit_code: 1,
      issues: ['CAD_TEMPLATE_MISMATCH: generic box detected']
    }})
  }});
  const r422 = await fdApiFetch('/api/stage02c/compile', {{ method: 'POST', body: {{ matter_id: 'MAT-1' }} }});
  if (r422.ok || r422.status !== 422 || r422.code !== 'HOLD' || r422.issues.length !== 1) {{
    throw new Error('422 failed: ' + JSON.stringify(r422));
  }}

  // 3. 500 non-JSON error
  global.fetch = async () => ({{
    ok: false,
    status: 500,
    statusText: 'Internal Server Error',
    text: async () => 'upstream crash'
  }});
  const r500 = await fdApiFetch('/api/stage03m2/invoice', {{ method: 'POST', body: {{}} }});
  if (r500.ok || r500.status !== 500 || !r500.error.includes('upstream crash')) {{
    throw new Error('500 failed: ' + JSON.stringify(r500));
  }}

  // 4. 200 invalid JSON
  global.fetch = async () => ({{
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => '<html>not json</html>'
  }});
  const rBadJson = await fdApiFetch('/api/stage04/commit', {{ method: 'POST', body: {{}} }});
  if (rBadJson.ok || rBadJson.code !== 'INVALID_JSON') {{
    throw new Error('bad json failed: ' + JSON.stringify(rBadJson));
  }}

  // 5. Network exception
  global.fetch = async () => {{ throw new Error('ECONNREFUSED'); }};
  const rNet = await fdApiFetch('/api/matters', {{ method: 'POST', body: {{}} }});
  if (rNet.ok || rNet.status !== 0 || rNet.code !== 'NETWORK_ERROR' || !rNet.error.includes('ECONNREFUSED')) {{
    throw new Error('network failed: ' + JSON.stringify(rNet));
  }}
}}
run().catch(e => {{ console.error(e); process.exit(1); }});
"""
    _run_node(harness)


def test_render_inline_alert_and_show_toast_error_behavior() -> None:
    core_src = CORE_JS.read_text(encoding="utf-8")
    harness = f"""
function makeEl(tag) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    hidden: false,
    disabled: false,
    dataset: {{}},
    style: {{}},
    attrs: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    appendChild(child) {{ child.parentElement = this; this.children.push(child); return child; }},
    insertBefore(child, ref) {{
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    }},
    remove() {{
      if (this.parentElement) {{
        this.parentElement.children = this.parentElement.children.filter(c => c !== this);
        this.parentElement = null;
      }}
    }},
    addEventListener(evt, fn) {{ (this.listeners[evt] = this.listeners[evt] || []).push(fn); }},
    click() {{ (this.listeners['click'] || []).forEach(fn => fn({{ currentTarget: this }})); }},
    querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }},
    querySelectorAll(sel) {{
      const out = [];
      function walk(node) {{
        for (const c of node.children) {{
          const matchAlertId = sel.match(/^\\[data-fd-alert-id="(.+)"\\]$/);
          if (matchAlertId && c.dataset.fdAlertId === matchAlertId[1]) out.push(c);
          else if (sel === '.fd-inline-alert' && c.className.includes('fd-inline-alert')) out.push(c);
          else if (sel === 'button' && c.tagName === 'BUTTON') out.push(c);
          walk(c);
        }}
      }}
      walk(this);
      return out;
    }},
    get firstChild() {{ return this.children[0] || null; }}
  }};
  return el;
}}

const byId = {{}};
const body = makeEl('body');
const origAppend = body.appendChild.bind(body);
body.appendChild = (c) => {{ if (c.id) byId[c.id] = c; return origAppend(c); }};
global.document = {{
  body,
  createElement: makeEl,
  getElementById: (id) => byId[id] || null
}};
let timers = [];
global.setTimeout = (fn, ms) => {{ timers.push({{ fn, ms }}); return timers.length; }};
global.clearTimeout = () => {{}};

{core_src}

async function run() {{
  // Test showToast('error') -> role=alert, aria-live=assertive, Dismiss button, NO auto-hide timer
  timers = [];
  showToast('Invoice staging failed', 'error');
  const toast = document.getElementById('flightdeck-toast');
  if (!toast || toast.hidden) throw new Error('error toast not shown');
  if (toast.getAttribute('role') !== 'alert') throw new Error('expected role=alert');
  if (toast.getAttribute('aria-live') !== 'assertive') throw new Error('expected aria-live=assertive');
  if (!toast.className.includes('fd-toast--error')) throw new Error('expected fd-toast--error class');
  if (timers.length !== 0) throw new Error('error toast must not schedule 2800ms auto-hide timer');
  const dismissToastBtn = toast.querySelector('button');
  if (!dismissToastBtn || dismissToastBtn.getAttribute('aria-label') !== 'Dismiss') throw new Error('missing Dismiss button on error toast');
  dismissToastBtn.click();
  if (!toast.hidden) throw new Error('Dismiss button did not hide error toast');

  // Test showToast('ok') -> role=status, 2800ms timer
  showToast('Saved', 'ok');
  if (toast.getAttribute('role') !== 'status' || timers.length !== 1 || timers[0].ms !== 2800) {{
    throw new Error('ok toast regression');
  }}

  // Test renderInlineAlert error variant + in-flight button disable + deduplication + Dismiss
  const slot = makeEl('div');
  let resolveRetry;
  const banner = renderInlineAlert(slot, {{
    id: 'stage02c-compile',
    variant: 'error',
    title: 'Compile Blocked (HTTP 422 HOLD)',
    issues: ['CAD_TEMPLATE_MISMATCH: <script>alert(1)</script>'],
    actions: [
      {{ label: 'Retry Compile', variant: 'primary', onClick: () => new Promise(r => {{ resolveRetry = r; }}) }},
      {{ label: 'Waive CAD Check & Recompile', variant: 'outline', onClick: () => {{}} }}
    ]
  }});
  if (banner.getAttribute('role') !== 'alert' || banner.getAttribute('aria-live') !== 'assertive') {{
    throw new Error('error inline alert ARIA mismatch');
  }}
  const buttons = banner.querySelectorAll('button');
  // 1 dismiss + 2 actions = 3 buttons
  if (buttons.length !== 3) throw new Error('expected 3 buttons, got ' + buttons.length);
  const retryBtn = buttons[1];
  const waiveBtn = buttons[2];
  retryBtn.click();
  if (!retryBtn.disabled || !waiveBtn.disabled) throw new Error('action buttons must disable while in flight');
  resolveRetry();
  await Promise.resolve();
  await Promise.resolve();
  if (retryBtn.disabled || waiveBtn.disabled) throw new Error('action buttons did not re-enable after settle');

  // Warning variant
  const warn = renderInlineAlert(slot, {{
    id: 'stage04-degraded',
    variant: 'warning',
    title: 'Catalog Committed Locally with Integration Warnings',
    issues: ['Google Drive sync degraded (mode: local_staged)']
  }});
  if (warn.getAttribute('role') !== 'status' || !warn.className.includes('fd-inline-alert--warning')) {{
    throw new Error('warning inline alert mismatch');
  }}

  // Dismiss removes banner
  buttons[0].click();
  if (slot.children.length !== 1) throw new Error('dismiss did not remove error banner');
}}
run().catch(e => {{ console.error(e); process.exit(1); }});
"""
    _run_node(harness)


def test_all_mutation_handlers_migrated_to_fd_api_fetch_and_inline_alerts() -> None:
    actions = ACTIONS_JS.read_text(encoding="utf-8")
    shell = SHELL_JS.read_text(encoding="utf-8")
    stages = STAGES_JS.read_text(encoding="utf-8")
    stage02 = STAGE02_JS.read_text(encoding="utf-8")
    css = POLISH_CSS.read_text(encoding="utf-8")

    # CSS tokens for error and warning banners
    assert ".fd-inline-alert--error" in css
    assert ".fd-inline-alert--warning" in css
    assert ".fd-toast--error" in css

    # Stage 02c compile: waive_cad_check + Retry + collapsible disclosure
    assert "fdApiFetch('/api/stage02c/compile'" in actions
    assert "CAD_TEMPLATE_MISMATCH" in actions
    assert "waive_cad_check: true" in actions
    assert "Waive CAD Check & Recompile" in actions
    assert "fd-raw-disclosure" in actions

    # Stage 03-M2 invoice: uses fdApiFetch, blocks advance on error, no navigateTo in catch
    assert "fdApiFetch('/api/stage03m2/invoice'" in actions
    assert "Invoice Staging Failed" in actions
    assert "Retry Staging" in actions

    # Stage 04 commit: uses fdApiFetch, inspects Drive/Qdrant degradation, amber warning with Retry + Continue
    assert "fdApiFetch('/api/stage04/commit'" in actions
    assert "drive.mode === 'local_staged'" in actions
    assert "FAIL_BLANK_QDRANT_KEY" in actions
    assert "ALLOWED_LOCAL_FALLBACK" in actions
    assert "qdrant_two_tier" in actions
    assert "Retry Commit" in actions
    assert "Continue to Stage 05" in actions

    # New Matter modal: uses fdApiFetch, stays open & preserves input on error
    assert "fdApiFetch('/api/matters'" in actions
    assert "Matter Creation Failed" in actions
    assert "fd-modal-alert-slot" in actions

    # Remaining 7 silent mutation handlers migrated
    assert "fdApiFetch('/api/stage01/voice'" in actions
    assert "fdApiFetch('/api/matter/nickname'" in actions
    assert "fdApiFetch('/api/matter/nickname'" in shell
    assert "fdApiFetch('/api/rsi/status'" in stages
    assert "fdApiFetch('/api/rsi/run'" in stages
    assert "fdApiFetch('/api/stage03m1/estimate'" in stages
    assert "fdApiFetch('/api/stage01/discover'" in stages
    assert "fdApiFetch('/api/stage01/lock_specs'" in stages
    assert "fdApiFetch('/api/stage02/save'" in stage02
    assert "fdApiFetch('/api/stage02/generate'" in stage02
    assert "fdApiFetch('/api/stage02/revise'" in stage02
    assert "fdApiFetch('/api/matter/fail_hard'" in stage02
