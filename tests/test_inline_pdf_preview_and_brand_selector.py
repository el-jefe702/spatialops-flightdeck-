"""Regression tests for split-pane inline PDF preview and brand/white-label controls (Stage 02c & Stage 03 Mode 2)."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"
NODE_BIN = shutil.which("node")

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


MINIMAL_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()
    return data_dir


def test_stage03m2_invoice_returns_pdf_url_and_supports_whitelabel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """POST /api/stage03m2/invoice returns pdf_url, honors brand_override/white_label, and keeps auto_send disabled."""
    _init_temp_db(monkeypatch, tmp_path)
    state = db.update_state(
        "internal",
        {
            "matter_id": db.DEFAULT_MATTER_ID,
            "entity": "SpatialOps",
            "nickname": "Field Switch Rack",
            "intake_summary": "Rack remediation and field cabling",
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]
    rev = state.get("revision", "v1.1")

    captured_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
        captured_cmds.append(list(cmd))
        Path(cmd[-1]).write_bytes(MINIMAL_PDF)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        routes_stage02c_04.integrations,
        "create_gmail_draft",
        lambda draft, pdf_path: {"mode": "local_only", "auto_send": False},
    )

    h = _DummyHandler("/api/stage03m2/invoice")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 520.0,
            "quote_usd": 390.0,
            "brand_override": "FieldIT-WhiteLabel",
            "white_label": True,
        },
    )
    assert h.status_code == 200
    body = h.json_body
    expected_pdf = f"INV-{mid}_{rev}.pdf"
    expected_url = f"/api/stage02/file?tenant_id=internal&matter_id={urllib.parse.quote(mid)}&name={urllib.parse.quote(expected_pdf)}"

    assert body["status"] == "DRAFT_STAGED"
    assert body["brand"] == "it_whitelabel"
    assert body["invoice_pdf"] == expected_pdf
    assert body["pdf_bytes"] == len(MINIMAL_PDF)
    assert body["pdf_url"] == expected_url
    assert body["draft"]["auto_send"] is False
    assert body["draft"]["messages_send_disabled"] is True
    assert "spatialops" not in body["draft"]["subject"].lower()
    assert "spatialops" not in body["draft"]["body"].lower()

    assert len(captured_cmds) == 1
    joined_cmd = " ".join(captured_cmds[0])
    assert "brand_entity=it_whitelabel" in joined_cmd
    assert "brand_logo=" in joined_cmd
    assert "SpatialOps" not in joined_cmd


def test_stage02_file_pdf_headers_allow_same_origin_iframe_and_keep_sandbox_on_non_pdf(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GET /api/stage02/file serves PDFs for same-origin iframe embedding while keeping sandbox on .svg and .txt."""
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid_a = db.get_state("internal", db.DEFAULT_MATTER_ID)["matter_id"]
    state_b = db.create_matter("internal", "MAT-20261226-099", entity="SpatialOps", nickname="Other Matter")
    mid_b = state_b["matter_id"]

    tdir = data_dir / "tenants" / "internal"
    tdir.mkdir(parents=True, exist_ok=True)
    inv_pdf_name = f"INV-{mid_a}_v1.1.pdf"
    (tdir / inv_pdf_name).write_bytes(MINIMAL_PDF)

    mdir_a = tdir / mid_a
    mdir_a.mkdir(parents=True, exist_ok=True)
    (mdir_a / "notes.txt").write_text("hello", encoding="utf-8")
    (mdir_a / "layout.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")

    # 1. PDF served inline with same-origin framing CSP (no sandbox blocking)
    h_pdf = _DummyHandler(
        f"/api/stage02/file?matter_id={mid_a}&name={urllib.parse.quote(inv_pdf_name)}&_t=12345"
    )
    routes_get.handle_get(h_pdf, send_body=True)
    assert h_pdf.status_code == 200
    assert h_pdf.headers_out.get("Content-Type") == "application/pdf"
    assert h_pdf.headers_out.get("Content-Disposition") == f'inline; filename="{inv_pdf_name}"'
    assert h_pdf.headers_out.get("X-Content-Type-Options") == "nosniff"
    assert h_pdf.headers_out.get("X-Frame-Options") == "SAMEORIGIN"
    pdf_csp = h_pdf.headers_out.get("Content-Security-Policy", "")
    assert "frame-ancestors 'self'" in pdf_csp
    assert "script-src 'none'" in pdf_csp
    assert "sandbox" not in pdf_csp
    assert h_pdf.wfile.getvalue() == MINIMAL_PDF

    # 2. PDF download=1 serves attachment
    h_dl = _DummyHandler(
        f"/api/stage02/file?matter_id={mid_a}&name={urllib.parse.quote(inv_pdf_name)}&download=1"
    )
    routes_get.handle_get(h_dl, send_body=True)
    assert h_dl.status_code == 200
    assert h_dl.headers_out.get("Content-Disposition") == f'attachment; filename="{inv_pdf_name}"'

    # 3. Non-PDF inline assets retain strict CSP sandbox
    h_txt = _DummyHandler(f"/api/stage02/file?matter_id={mid_a}&name=notes.txt")
    routes_get.handle_get(h_txt, send_body=True)
    assert h_txt.status_code == 200
    assert h_txt.headers_out.get("Content-Security-Policy") == "sandbox"

    h_svg = _DummyHandler(f"/api/stage02/file?matter_id={mid_a}&name=layout.svg")
    routes_get.handle_get(h_svg, send_body=True)
    assert h_svg.status_code == 200
    assert h_svg.headers_out.get("Content-Security-Policy") == "sandbox; default-src 'none'"

    # 4. Matter-scoped isolation: mid_b cannot access mid_a's invoice PDF
    h_cross = _DummyHandler(
        f"/api/stage02/file?matter_id={mid_b}&name={urllib.parse.quote(inv_pdf_name)}"
    )
    routes_get.handle_get(h_cross, send_body=True)
    assert h_cross.status_code == 404


def test_stage02c_and_stage03_html_include_brand_selectors_and_split_pane_pdf_preview() -> None:
    s02c_html = (DASHBOARD_DIR / "stage_02c_pre_compile_qa_colab_status" / "code.html").read_text(encoding="utf-8")
    for token in (
        'id="fd-s02c-brand-select"',
        'id="fd-s02c-whitelabel-toggle"',
        'value="SpatialOps"',
        'value="SLCreations"',
        'value="Defiant Fungi"',
        'value="FieldIT-WhiteLabel"',
        'id="fd-s02c-pdf-brand-badge"',
        'id="fd-s02c-pdf-filename"',
        'id="fd-s02c-open-pdf"',
        'id="fd-s02c-download-pdf"',
        'id="fd-s02c-pdf-iframe"',
        "Open PDF in New Tab",
        "Download PDF",
    ):
        assert token in s02c_html, f"Missing {token!r} in Stage 02c HTML"

    s03_html = (DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html").read_text(encoding="utf-8")
    for token in (
        'id="fd-s03m2-brand-select"',
        'id="fd-s03m2-whitelabel-toggle"',
        'value="SpatialOps"',
        'value="SLCreations"',
        'value="Defiant Fungi"',
        'value="FieldIT-WhiteLabel"',
        'id="fd-s03m2-pdf-brand-badge"',
        'id="fd-s03m2-pdf-filename"',
        'id="fd-s03m2-open-pdf"',
        'id="fd-s03m2-download-pdf"',
        'id="fd-s03m2-pdf-iframe"',
        'id="fd-s03m2-preview-stage-btn"',
        'id="fd-s03m2-advance-btn"',
        "Preview &amp; Stage Invoice",
        "Advance to Stage 04",
        "Open PDF in New Tab",
        "Download PDF",
    ):
        assert token in s03_html, f"Missing {token!r} in Stage 03 HTML"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_frontend_stage02c_and_stage03m2_brand_payloads_cache_bust_and_split_advance() -> None:
    script = f"""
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

function createElement(tag) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    value: '',
    checked: false,
    href: '',
    src: '',
    type: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    insertAdjacentElement(pos, child) {{
      child.parentElement = this.parentElement;
      if (this.parentElement) this.parentElement.children.push(child);
      return child;
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}}, stopPropagation() {{}} }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }},
    querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(this, sel); }},
    closest() {{ return null; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

function matchesSel(el, sel) {{
  if (!el) return false;
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
  if (sel === 'button, a') return el.tagName === 'BUTTON' || el.tagName === 'A';
  if (sel.includes('[aria-label=')) {{
    const m = sel.match(/^([a-z]+)\\[aria-label="([^"]+)"\\]$/i);
    if (m) return el.tagName === m[1].toUpperCase() && el.attributes['aria-label'] === m[2];
  }}
  return el.tagName === sel.toUpperCase();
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

function createEnv(pathname, fetchImpl) {{
  const storage = {{}};
  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);
  const doc = {{
    readyState: 'complete',
    body,
    createElement,
    getElementById(id) {{ return queryAll(body, '#' + id)[0] || null; }},
    querySelector(sel) {{ return queryAll(body, sel)[0] || null; }},
    querySelectorAll(sel) {{ return queryAll(body, sel); }},
    addEventListener() {{}}
  }};
  const win = {{
    location: {{ pathname, hash: '', href: 'http://localhost' + pathname }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    addEventListener() {{}}
  }};
  const blobState = {{ seq: 0, created: [], revoked: [] }};
  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    Blob: typeof Blob === 'function' ? Blob : function FakeBlob(parts, opts) {{ this.parts = parts; this.type = (opts && opts.type) || ''; }},
    URL: {{
      createObjectURL() {{ const u = 'blob:http://localhost/pdf-' + (++blobState.seq); blobState.created.push(u); return u; }},
      revokeObjectURL(u) {{ blobState.revoked.push(u); }}
    }},
    setTimeout(fn) {{ fn(); }},
    clearTimeout() {{}},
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
    encodeURIComponent,
    refreshStepperVisuals() {{}},
    renderTriageStatusFromRemote() {{}},
    mountPipelineStepper() {{}},
    wireHeaderShell() {{}},
    wireMainFlightDeck() {{}},
    mountStage00LiveIntake() {{}},
    mountStage01DiscoveryWorkbench() {{}},
    mountStage03QuoteCalculator() {{}}
  }};
  vm.createContext(sandbox);
  return {{ sandbox, doc, win, main, blobState }};
}}

function loadScript(sandbox, name) {{
  vm.runInContext(fs.readFileSync(ASSETS + '/' + name, 'utf8'), sandbox, {{ filename: name }});
}}

(async () => {{
  // 1. Stage 02c compile with brand selector + recompile cache-busting
  const s02cPosts = [];
  const env02c = createEnv('/stage_02c_pre_compile_qa_colab_status/code.html', async (url, opts) => {{
    if (url.startsWith('/api/stage02/files')) {{
      return {{ ok: true, status: 200, json: async () => ({{ matter_id: 'MAT-20261216-001', files: [] }}) }};
    }}
    if (url === '/api/stage02c/compile') {{
      const payload = JSON.parse(opts.body);
      s02cPosts.push(payload);
      return {{
        ok: true,
        status: 200,
        json: async () => ({{
          status: 'PASS',
          brand: payload.white_label ? 'it_whitelabel' : 'slcreations',
          pdf_file: 'MAT-20261216-001_Deliverable_v1.1.pdf',
          pdf_bytes: 1234,
          pdf_url: '/api/stage02/file?matter_id=MAT-20261216-001&name=MAT-20261216-001_Deliverable_v1.1.pdf',
          stdout: '[OK] compiled'
        }})
      }};
    }}
    return {{ ok: true, status: 200, json: async () => ({{}}), text: async () => '{{}}' }};
  }});

  const sec02c = createElement('section');
  sec02c.setAttribute('aria-label', 'Colab Compiler Output');
  sec02c.appendChild(createElement('header'));
  const actionsWrap = createElement('div'); actionsWrap.id = 'fd-s02c-compile-actions'; sec02c.appendChild(actionsWrap);
  const sel02c = createElement('select'); sel02c.id = 'fd-s02c-brand-select'; sec02c.appendChild(sel02c);
  const wl02c = createElement('input'); wl02c.id = 'fd-s02c-whitelabel-toggle'; sec02c.appendChild(wl02c);
  const badge02c = createElement('span'); badge02c.id = 'fd-s02c-pdf-brand-badge'; sec02c.appendChild(badge02c);
  const fname02c = createElement('span'); fname02c.id = 'fd-s02c-pdf-filename'; sec02c.appendChild(fname02c);
  const open02c = createElement('a'); open02c.id = 'fd-s02c-open-pdf'; open02c.hidden = true; sec02c.appendChild(open02c);
  const dl02c = createElement('a'); dl02c.id = 'fd-s02c-download-pdf'; dl02c.hidden = true; sec02c.appendChild(dl02c);
  const empty02c = createElement('div'); empty02c.id = 'fd-s02c-pdf-empty'; sec02c.appendChild(empty02c);
  const iframe02c = createElement('iframe'); iframe02c.id = 'fd-s02c-pdf-iframe'; iframe02c.hidden = true; sec02c.appendChild(iframe02c);
  env02c.main.appendChild(sec02c);

  loadScript(env02c.sandbox, 'flightdeck-core.js');
  env02c.sandbox.saveLocalOnly({{ matter_id: 'MAT-20261216-001', entity: 'SLCreations' }});
  loadScript(env02c.sandbox, 'flightdeck-actions.js');

  const defaultBrand02c = sel02c.value;
  const compileBtn = env02c.doc.getElementById('fd-s02c-compile-btn');
  compileBtn.click();
  await new Promise(r => setTimeout(r, 15));
  const firstIframeSrc = iframe02c.src;

  // Switch to FieldIT-WhiteLabel and recompile
  sel02c.value = 'FieldIT-WhiteLabel';
  sel02c.dispatch('change');
  compileBtn.click();
  await new Promise(r => setTimeout(r, 15));
  const secondIframeSrc = iframe02c.src;

  // 2. Stage 03 Mode 2: Preview & Stage Invoice stays on page, updates preview, enables Advance to Stage 04
  const s03Posts = [];
  const env03 = createEnv('/stage_03_rev_invoicer_mode_1_mode_2/code.html', async (url, opts) => {{
    if (url.startsWith('/api/stage02/files')) {{
      return {{ ok: true, status: 200, json: async () => ({{ matter_id: 'MAT-20261216-001', files: [] }}) }};
    }}
    if (url === '/api/stage03m2/invoice') {{
      const payload = JSON.parse(opts.body);
      s03Posts.push(payload);
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{
          status: 'DRAFT_STAGED',
          brand: 'it_whitelabel',
          invoice_pdf: 'INV-MAT-20261216-001_v1.1.pdf',
          pdf_bytes: 2048,
          pdf_url: '/api/stage02/file?matter_id=MAT-20261216-001&name=INV-MAT-20261216-001_v1.1.pdf',
          draft: {{
            mode: 'PLAIN_TEXT',
            auto_send: false,
            messages_send_disabled: true,
            subject: '[IT Field Services] Invoice INV-MAT-20261216-001_v1.1',
            attachment: 'INV-MAT-20261216-001_v1.1.pdf',
            attachment_bytes: 2048,
            body: 'Attached is your white-label invoice.'
          }}
        }})
      }};
    }}
    return {{ ok: true, status: 200, text: async () => '{{}}' }};
  }});

  const sel03 = createElement('select'); sel03.id = 'fd-s03m2-brand-select'; env03.main.appendChild(sel03);
  const wl03 = createElement('input'); wl03.id = 'fd-s03m2-whitelabel-toggle'; env03.main.appendChild(wl03);
  const badge03 = createElement('span'); badge03.id = 'fd-s03m2-pdf-brand-badge'; env03.main.appendChild(badge03);
  const fname03 = createElement('span'); fname03.id = 'fd-s03m2-pdf-filename'; env03.main.appendChild(fname03);
  const open03 = createElement('a'); open03.id = 'fd-s03m2-open-pdf'; open03.hidden = true; env03.main.appendChild(open03);
  const dl03 = createElement('a'); dl03.id = 'fd-s03m2-download-pdf'; dl03.hidden = true; env03.main.appendChild(dl03);
  const empty03 = createElement('div'); empty03.id = 'fd-s03m2-pdf-empty'; env03.main.appendChild(empty03);
  const iframe03 = createElement('iframe'); iframe03.id = 'fd-s03m2-pdf-iframe'; iframe03.hidden = true; env03.main.appendChild(iframe03);
  const draftPre = createElement('pre'); draftPre.id = 'gmail-draft-preview'; env03.main.appendChild(draftPre);
  const stageBtn = createElement('button'); stageBtn.id = 'fd-s03m2-preview-stage-btn'; stageBtn.textContent = 'Preview & Stage Invoice'; env03.main.appendChild(stageBtn);
  const advBtn = createElement('button'); advBtn.id = 'fd-s03m2-advance-btn'; advBtn.disabled = true; advBtn.textContent = 'Advance to Stage 04'; env03.main.appendChild(advBtn);

  loadScript(env03.sandbox, 'flightdeck-core.js');
  env03.sandbox.saveLocalOnly({{ matter_id: 'MAT-20261216-001', entity: 'SpatialOps', selectedStage: '03-m2', gates: {{ '03-m1': 'APPROVED', '02': 'APPROVED', '02c': 'APPROVED' }} }});
  loadScript(env03.sandbox, 'flightdeck-actions.js');

  const advDisabledBefore = advBtn.disabled;
  wl03.checked = true;
  wl03.dispatch('change');
  stageBtn.click();
  await new Promise(r => setTimeout(r, 15));

  const stayedOnStage03 = env03.win.location.href.includes('stage_03_rev_invoicer_mode_1_mode_2');
  const advDisabledAfterStage = advBtn.disabled;
  const draftTextAfterStage = draftPre.textContent;
  const iframeSrc03 = iframe03.src;
  const openHref03 = open03.href;
  const dlHref03 = dl03.href;

  // Now click Advance to Stage 04 -> navigates to Stage 04
  advBtn.click();
  await new Promise(r => setTimeout(r, 15));
  const navigatedToStage04 = env03.win.location.href.includes('stage_04_drive_catalog_architect');

  process.stdout.write(JSON.stringify({{
    defaultBrand02c,
    s02cPosts,
    firstIframeSrc,
    secondIframeSrc,
    revokedCount02c: env02c.blobState.revoked.length,
    s02cBadge: badge02c.textContent,
    s02cOpenHref: open02c.href,
    s02cDlHref: dl02c.href,
    s03Posts,
    advDisabledBefore,
    stayedOnStage03,
    advDisabledAfterStage,
    draftTextAfterStage,
    iframeSrc03,
    openHref03,
    dlHref03,
    navigatedToStage04
  }}) + '\\n');
}})();
"""
    res = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    out = json.loads(res.stdout.strip().splitlines()[-1])

    assert out["defaultBrand02c"] == "SLCreations"
    assert len(out["s02cPosts"]) == 2
    assert out["s02cPosts"][0]["brand_override"] == "SLCreations"
    assert out["s02cPosts"][0]["white_label"] is False
    assert out["s02cPosts"][1]["brand_override"] == "FieldIT-WhiteLabel"
    assert out["s02cPosts"][1]["white_label"] is True
    assert out["firstIframeSrc"].startswith("blob:http://localhost/pdf-")
    assert out["secondIframeSrc"].startswith("blob:http://localhost/pdf-")
    assert out["firstIframeSrc"] != out["secondIframeSrc"]
    assert out["revokedCount02c"] >= 1
    assert out["s02cBadge"] == "IT Field Services (White-Label)"
    assert out["s02cOpenHref"].startswith("/api/stage02/file?matter_id=MAT-20261216-001&name=MAT-20261216-001_Deliverable_v1.1.pdf")
    assert "download=1" in out["s02cDlHref"]

    assert len(out["s03Posts"]) == 1
    assert out["s03Posts"][0]["brand_override"] == "SpatialOps"
    assert out["s03Posts"][0]["white_label"] is True
    assert out["advDisabledBefore"] is True
    assert out["stayedOnStage03"] is True
    assert out["advDisabledAfterStage"] is False
    assert "[IT Field Services] Invoice INV-MAT-20261216-001_v1.1" in out["draftTextAfterStage"]
    assert "Attached is your white-label invoice." in out["draftTextAfterStage"]
    assert out["iframeSrc03"].startswith("blob:http://localhost/pdf-")
    assert out["openHref03"].startswith("/api/stage02/file?matter_id=MAT-20261216-001&name=INV-MAT-20261216-001_v1.1.pdf")
    assert "download=1" in out["dlHref03"]
    assert out["navigatedToStage04"] is True
