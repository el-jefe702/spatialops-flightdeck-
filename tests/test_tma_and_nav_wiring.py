"""End-to-end tests for Telegram Mini App (tma.html), Telegram initData auth, and window-to-window navigation."""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
ASSETS_DIR = DASHBOARD_DIR / "assets"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))


def _sign_telegram_init_data(bot_token: str, fields: dict[str, str]) -> str:
    data_check_string = "\n".join(
        f"{k}={fields[k]}" for k in sorted(fields.keys()) if k != "hash"
    )
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    digest = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    params = dict(fields)
    params["hash"] = digest
    return urllib.parse.urlencode(params)


def _start_test_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[ThreadingHTTPServer, str]:
    import db
    from backend import app as flightdeck_app

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()

    class _StaticAndApiHandler(flightdeck_app.FlightDeckAPIHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/api/"):
                super().do_GET()
                return

            if parsed.path in ("/", "/index.html"):
                rel = "index.html"
            elif parsed.path in ("/tma", "/tma/", "/tma.html"):
                rel = "tma.html"
            else:
                rel = parsed.path.lstrip("/")

            candidate = (DASHBOARD_DIR / rel).resolve()
            if candidate.is_dir():
                candidate = candidate / "code.html"
            if not str(candidate).startswith(str(DASHBOARD_DIR.resolve())) or not candidate.is_file():
                self.send_response(404)
                self.end_headers()
                return

            ctype, _ = mimetypes.guess_type(str(candidate))
            body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticAndApiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_tma_routes_serve_valid_html_and_expected_buttons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    server, base_url = _start_test_server(monkeypatch, tmp_path)
    try:
        for route in ("/tma", "/tma.html"):
            with urllib.request.urlopen(f"{base_url}{route}", timeout=5) as resp:
                assert resp.status == 200
                html = resp.read().decode("utf-8")
            assert "<!DOCTYPE html>" in html
            assert '<script src="/assets/vendor/telegram-web-app.js" defer></script>' in html
            assert "https://telegram.org/js/telegram-web-app.js" not in html
            assert "/assets/flightdeck-tma-app.js" in html
            assert "/assets/flightdeck-tma.css" in html
            for expected_id in (
                'id="tma-btn-new-matter"',
                'id="tma-btn-fieldit-wo"',
                'id="tma-btn-health"',
                'id="tma-btn-open-desktop"',
                'id="tma-stage-stepper"',
                'id="tma-btn-prev-stage"',
                'id="tma-btn-next-stage"',
                'id="tma-btn-reinject"',
                'id="tma-btn-submit-intake"',
                'id="tma-btn-run-diag"',
            ):
                assert expected_id in html, f"{route} missing {expected_id}"
    finally:
        server.shutdown()
        server.server_close()


def test_telegram_init_data_authenticates_health_and_matters_http(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bot_token = "987654:TEST-TMA-BOT-TOKEN-XYZ"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535,424242")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")

    server, base_url = _start_test_server(monkeypatch, tmp_path)
    now = int(time.time())
    valid_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "ElJefe", "username": "eljefe"}),
            "auth_date": str(now),
        },
    )
    expired_init = _sign_telegram_init_data(
        bot_token,
        {
            "user": json.dumps({"id": 7935209535}),
            "auth_date": str(now - 7200),
        },
    )
    invalid_init = valid_init[:-1] + ("0" if valid_init[-1] != "0" else "1")

    try:
        # Valid initData -> /api/health & /api/matters succeed
        for api_path in ("/api/health", "/api/matters"):
            req = urllib.request.Request(
                f"{base_url}{api_path}",
                headers={"X-Telegram-Init-Data": valid_init},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                body = json.loads(resp.read().decode("utf-8"))
                assert isinstance(body, (dict, list))

        # Invalid & expired initData -> rejected with 401 on /api/matters
        for bad_hdr in (invalid_init, expired_init):
            req = urllib.request.Request(
                f"{base_url}/api/matters",
                headers={"X-Telegram-Init-Data": bad_hdr},
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req, timeout=5)
            assert exc_info.value.code == 401
    finally:
        server.shutdown()
        server.server_close()


def test_all_html_pages_internal_links_and_tma_compatibility() -> None:
    html_pages = [
        DASHBOARD_DIR / "index.html",
        DASHBOARD_DIR / "branding.html",
        DASHBOARD_DIR / "tma.html",
        *sorted(DASHBOARD_DIR.glob("stage_*/code.html")),
    ]
    assert len(html_pages) == 10

    for page in html_pages:
        rel = page.relative_to(REPO_ROOT)
        src = page.read_text(encoding="utf-8")
        assert "viewport-fit=cover" in src, f"{rel} missing viewport-fit=cover"
        if page.name == "tma.html":
            assert "telegram-web-app.js" in src, f"{rel} missing Telegram WebApp SDK"
        else:
            assert "telegram-web-app.js" not in src, (
                f"{rel} must not load synchronous telegram-web-app.js"
            )
        assert "/assets/flightdeck-tma.js" in src, f"{rel} missing flightdeck-tma.js bridge"

        # Every local href/src attribute must resolve to an existing file or valid route
        refs = re.findall(r'(?:href|src)=["\'](/[^"\'#?]*)', src)
        for ref in refs:
            if ref in ("/", "/tma") or ref.startswith("/api/"):
                continue
            target = (DASHBOARD_DIR / ref.lstrip("/")).resolve()
            if target.is_dir():
                target = target / "code.html"
            assert target.is_file(), f"{rel} references missing asset/page {ref!r}"

    # Verify zero unauthenticated direct fetch('/api/...') in new/updated JS modules
    direct_fetch_re = re.compile(r"(?<![A-Za-z0-9_])fetch\(\s*['\"]/api/")
    for fname in ("flightdeck-tma-app.js", "flightdeck-branding-ui.js"):
        js_src = (ASSETS_DIR / fname).read_text(encoding="utf-8")
        assert not direct_fetch_re.findall(js_src), f"{fname} contains unauthenticated direct fetch('/api/...')"


def test_tma_stages_canonical_order_fallback_and_prev_next_navigation() -> None:
    """Verify TMA_STAGES matches PIPELINE_STEPS order, handles fallback, and wires Prev/Next on 03-m1."""
    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    tma_js = (ASSETS_DIR / "flightdeck-tma-app.js").read_text(encoding="utf-8")

    # Extract canonical desktop PIPELINE_STEPS keys directly from flightdeck-core.js
    steps_match = re.search(r"const\s+PIPELINE_STEPS\s*=\s*\[(.*?)\];", core_js, re.S)
    assert steps_match, "PIPELINE_STEPS manifest not found in flightdeck-core.js"
    desktop_keys = re.findall(r"key:\s*'([^']+)'", steps_match.group(1))
    expected_canonical = ["00", "01", "03-m1", "02", "02c", "03-m2", "04", "05"]
    assert desktop_keys == expected_canonical

    # Static check: Prev and Next handlers both call updateDesktopLinks()
    prev_handler = re.search(
        r"prevBtn\.addEventListener\('click',\s*function\s*\(\)\s*\{(.*?)\n      \}\);",
        tma_js,
        re.S,
    )
    next_handler = re.search(
        r"nextBtn\.addEventListener\('click',\s*function\s*\(\)\s*\{(.*?)\n      \}\);",
        tma_js,
        re.S,
    )
    assert prev_handler and "updateDesktopLinks()" in prev_handler.group(1), "Prev handler must call updateDesktopLinks()"
    assert next_handler and "updateDesktopLinks()" in next_handler.group(1), "Next handler must call updateDesktopLinks()"

    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const corePath = process.argv[1];
const tmaPath = process.argv[2];
const coreSrc = fs.readFileSync(corePath, 'utf8');
const tmaSrc = fs.readFileSync(tmaPath, 'utf8');
const stepsMatch = coreSrc.match(/const\s+PIPELINE_STEPS\s*=\s*\[[\s\S]*?\];/);
if (!stepsMatch) throw new Error('PIPELINE_STEPS missing');

function makeNode(tag, id) {
  const listeners = {};
  const attrs = {};
  const children = [];
  const classSet = new Set();
  const node = {
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    type: '',
    value: '',
    href: '',
    disabled: false,
    hidden: false,
    dataset: {},
    style: { setProperty() {} },
    children,
    parentElement: null,
    parentNode: null,
    previousElementSibling: null,
    _text: '',
    get textContent() {
      if (this.children.length) {
        return this.children.map((c) => c.textContent).join('');
      }
      return this._text;
    },
    set textContent(v) {
      this._text = String(v == null ? '' : v);
      this.children.length = 0;
    },
    set className(v) {
      classSet.clear();
      String(v || '').split(/\s+/).filter(Boolean).forEach((c) => classSet.add(c));
    },
    get className() {
      return Array.from(classSet).join(' ');
    },
    classList: {
      add(c) { classSet.add(c); },
      remove(c) { classSet.delete(c); },
      toggle(c, force) {
        if (force === undefined) {
          if (classSet.has(c)) classSet.delete(c); else classSet.add(c);
        } else if (force) {
          classSet.add(c);
        } else {
          classSet.delete(c);
        }
      },
      contains(c) { return classSet.has(c); }
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    appendChild(child) {
      child.parentElement = this;
      child.parentNode = this;
      if (this.children.length > 0) {
        child.previousElementSibling = this.children[this.children.length - 1];
      }
      this.children.push(child);
      return child;
    },
    querySelector(sel) {
      const cls = sel.startsWith('.') ? sel.slice(1) : null;
      for (const child of this.children) {
        if (cls && child.classList.contains(cls)) return child;
        const nested = child.querySelector(sel);
        if (nested) return nested;
      }
      return null;
    },
    addEventListener(ev, fn) {
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(fn);
    },
    click() {
      (listeners.click || []).forEach((fn) => fn({ preventDefault() {}, stopPropagation() {} }));
    }
  };
  return node;
}

function runTmaEnv(preambleCode) {
  const byId = {};
  function register(tag, id, cls) {
    const el = makeNode(tag, id);
    if (cls) el.className = cls;
    if (id) byId[id] = el;
    return el;
  }

  const stepperCard = makeNode('div', '');
  const stepperHeader = makeNode('div', '');
  stepperHeader.className = 'tma-card-header';
  const stepperSub = makeNode('span', '');
  stepperSub.className = 'tma-mono tma-muted';
  stepperSub.textContent = 'Tap stage to switch';
  stepperHeader.appendChild(stepperSub);
  const stepperEl = register('div', 'tma-stage-stepper', 'tma-stepper');
  stepperCard.appendChild(stepperHeader);
  stepperCard.appendChild(stepperEl);

  const prevBtn = register('button', 'tma-btn-prev-stage');
  const nextBtn = register('button', 'tma-btn-next-stage');
  const openStageBtn = register('a', 'tma-btn-open-stage-window');
  const headerMatter = register('span', 'tma-header-matter');
  const actionTitle = register('h2', 'tma-stage-action-title');
  const actionBtn = register('button', 'tma-btn-run-stage-action');
  register('select', 'tma-pipeline-matter-select');
  register('span', 'tma-pipeline-entity-badge');
  register('span', 'tma-pipeline-iso-badge');
  register('h2', 'tma-pipeline-matter-title');
  register('div', 'tma-deliverables-list');

  const haptics = [];
  const mainButtonTexts = [];
  const doc = {
    readyState: 'complete',
    documentElement: { dataset: {}, classList: { add() {}, remove() {} }, style: { setProperty() {} } },
    getElementById(id) {
      if (byId[id]) return byId[id];
      if (id === 'tma-stage-stepper-position' && stepperSub.id === id) return stepperSub;
      return null;
    },
    createElement(tag) { return makeNode(tag, ''); },
    querySelectorAll() { return []; },
    addEventListener() {}
  };

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    document: doc,
    location: { pathname: '/tma.html', search: '?view=pipeline&matter=MAT-20261216-001&stage=03-m1' },
    history: { replaceState() {} },
    fetch: () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) }),
    Telegram: {
      WebApp: {
        initData: 'user=1',
        platform: 'ios',
        colorScheme: 'dark',
        ready() {},
        expand() {},
        onEvent() {},
        HapticFeedback: { impactOccurred(s) { haptics.push(s); } },
        BackButton: { show() {}, hide() {}, onClick() {} },
        MainButton: { setText(t) { mainButtonTexts.push(t); }, show() {}, hide() {}, onClick() {} }
      }
    }
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  if (preambleCode) {
    vm.runInContext(preambleCode, sandbox);
  }
  vm.runInContext(tmaSrc, sandbox);
  return { sandbox, stepperEl, stepperSub, prevBtn, nextBtn, openStageBtn, headerMatter, actionTitle, actionBtn, haptics, mainButtonTexts };
}

// 1. Loaded with flightdeck-core.js PIPELINE_STEPS (global lexical const)
const withCore = runTmaEnv(stepsMatch[0]);
const keysWithCore = withCore.sandbox.FlightDeckTmaApp.stages.map((s) => s.key);
const labelsWithCore = withCore.stepperEl.children.map((btn) => btn.children[0].textContent);
const subtitleOn03m1 = withCore.stepperSub.textContent;
const prevTextOn03m1 = withCore.prevBtn.textContent;
const nextTextOn03m1 = withCore.nextBtn.textContent;

// Click Next from 03-m1 -> should move to 02 and update Open Full Stage Window link
withCore.nextBtn.click();
const stageAfterNext = withCore.sandbox.FlightDeckTmaApp.state.selectedStage;
const stageHrefAfterNext = withCore.openStageBtn.href;
const actionTitleAfterNext = withCore.actionTitle.textContent;
const subtitleAfterNext = withCore.stepperSub.textContent;

// Click Prev back to 03-m1, then Prev again -> should move to 01 and update link
withCore.prevBtn.click();
withCore.prevBtn.click();
const stageAfterPrev = withCore.sandbox.FlightDeckTmaApp.state.selectedStage;
const stageHrefAfterPrev = withCore.openStageBtn.href;

// 2. Fallback when flightdeck-core.js is absent
const withoutCore = runTmaEnv('');
const keysWithoutCore = withoutCore.sandbox.FlightDeckTmaApp.stages.map((s) => s.key);

// 3. Reordered PIPELINE_STEPS manifest is respected dynamically
const reordered = runTmaEnv("const PIPELINE_STEPS = [{ key: '00' }, { key: '03-m1' }, { key: '01' }, { key: '02' }];");
const keysReordered = reordered.sandbox.FlightDeckTmaApp.stages.map((s) => s.key);

console.log(JSON.stringify({
  keysWithCore,
  labelsWithCore,
  subtitleOn03m1,
  prevTextOn03m1,
  nextTextOn03m1,
  stageAfterNext,
  stageHrefAfterNext,
  actionTitleAfterNext,
  subtitleAfterNext,
  stageAfterPrev,
  stageHrefAfterPrev,
  keysWithoutCore,
  keysReordered,
  hapticsCount: withCore.haptics.length,
  lastMainButton: withCore.mainButtonTexts[withCore.mainButtonTexts.length - 1]
}));
"""

    proc = subprocess.run(
        ["node", "-e", node_script, str(ASSETS_DIR / "flightdeck-core.js"), str(ASSETS_DIR / "flightdeck-tma-app.js")],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    res = json.loads(proc.stdout.strip())

    assert res["keysWithCore"] == expected_canonical
    assert res["keysWithoutCore"] == expected_canonical
    assert res["keysReordered"] == ["00", "03-m1", "01", "02"]
    assert res["labelsWithCore"] == [
        "1. 00 Intake",
        "2. 01 Lock Gate",
        "3. 03-M1 Quote",
        "4. 02 Build",
        "5. 02c Docs",
        "6. 03-M2 Invoice",
        "7. 04 Catalog",
        "8. 05 Audit",
    ]
    assert "Step 3 of 8" in res["subtitleOn03m1"]
    assert res["prevTextOn03m1"] == "← 01 Lock Gate"
    assert res["nextTextOn03m1"] == "02 Build →"
    assert res["stageAfterNext"] == "02"
    assert "/stage_02_build_doc_executor_02b/code.html" in res["stageHrefAfterNext"]
    assert "MAT-20261216-001" in res["stageHrefAfterNext"]
    assert res["actionTitleAfterNext"] == "Stage 02 · Build & Doc Executor"
    assert "Step 4 of 8" in res["subtitleAfterNext"]
    assert res["stageAfterPrev"] == "01"
    assert "/stage_01_build_solution_planner_01b/code.html" in res["stageHrefAfterPrev"]
    assert res["hapticsCount"] >= 3
    assert res["lastMainButton"] == "LOCK PRE-WORK SPECS"


def test_playwright_full_window_flow_and_mobile_tma(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")

    bot_token = "987654:PLAYWRIGHT-TMA-TOKEN"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535")

    server, base_url = _start_test_server(monkeypatch, tmp_path)
    seed_mid = "MAT-20261226-001"
    now = int(time.time())
    signed_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "Operator", "username": "spatialops"}),
            "auth_date": str(now),
        },
    )

    try:
        # Seed a canonical matter
        req = urllib.request.Request(
            f"{base_url}/api/matters",
            data=json.dumps({
                "matter_id": seed_mid,
                "nickname": "ESP32 Telemetry Rig",
                "entity": "SpatialOps",
                "isolated": True,
                "selectedStage": "00",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Tenant-Id": "internal"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 201

        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # 1. Desktop full window-to-window flow preserving ?matter=
                ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                page = ctx.new_page()
                page_errors: list[str] = []
                external_tg_requests: list[str] = []
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.on(
                    "request",
                    lambda req: external_tg_requests.append(req.url)
                    if "telegram.org" in req.url
                    else None,
                )

                flow_urls = [
                    f"/?matter={seed_mid}",
                    f"/stage_00_intake_router_canonical_json/code.html?matter={seed_mid}",
                    f"/stage_01_build_solution_planner_01b/code.html?matter={seed_mid}",
                    f"/stage_02_build_doc_executor_02b/code.html?matter={seed_mid}",
                    f"/stage_02c_pre_compile_qa_colab_status/code.html?matter={seed_mid}",
                    f"/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1&matter={seed_mid}",
                    f"/stage_04_drive_catalog_architect/code.html?matter={seed_mid}",
                    f"/stage_05_self_improvement_architect/code.html?matter={seed_mid}",
                    f"/branding.html?matter={seed_mid}",
                    f"/tma.html?matter={seed_mid}",
                ]
                for rel_url in flow_urls:
                    resp = page.goto(f"{base_url}{rel_url}", wait_until="domcontentloaded")
                    assert resp is not None and resp.status == 200
                    page.wait_for_timeout(150)
                    if "/stage_" in rel_url:
                        prev_href = page.locator("#fd-stage-prev-link").get_attribute("href") or ""
                        next_href = page.locator("#fd-stage-next-link").get_attribute("href") or ""
                        hub_href = page.locator("#fd-stage-hub-link").get_attribute("href") or ""
                        assert seed_mid in prev_href, f"{rel_url} prev link lost matter ID: {prev_href}"
                        assert seed_mid in next_href, f"{rel_url} next link lost matter ID: {next_href}"
                        assert seed_mid in hub_href, f"{rel_url} hub link lost matter ID: {hub_href}"

                assert not page_errors, f"Desktop flow page errors: {page_errors}"
                assert not external_tg_requests, f"Unexpected external telegram.org requests: {external_tg_requests}"
                ctx.close()

                # 2. Mobile 390x844 TMA verification with mocked window.Telegram.WebApp
                mob_ctx = browser.new_context(viewport={"width": 390, "height": 844})
                mob_page = mob_ctx.new_page()
                mob_errors: list[str] = []
                mob_page.on("pageerror", lambda e: mob_errors.append(str(e)))
                mob_page.route(
                    "**/assets/vendor/telegram-web-app.js",
                    lambda route: route.fulfill(status=200, content_type="application/javascript", body="/* mocked */"),
                )
                mob_page.add_init_script(f"""
                    window.__tmaCalls = [];
                    window.Telegram = {{
                      WebApp: {{
                        initData: {json.dumps(signed_init)},
                        initDataUnsafe: {{ user: {{ id: 7935209535, first_name: 'Operator', username: 'spatialops' }} }},
                        platform: 'ios',
                        colorScheme: 'dark',
                        viewportHeight: 844,
                        viewportStableHeight: 844,
                        themeParams: {{
                          bg_color: '#0B0A10',
                          secondary_bg_color: '#111624',
                          text_color: '#F8FAFC',
                          hint_color: '#94A3B8',
                          button_color: '#00F2FF',
                          button_text_color: '#0B0A10'
                        }},
                        ready: () => window.__tmaCalls.push('ready'),
                        expand: () => window.__tmaCalls.push('expand'),
                        setHeaderColor: () => {{}},
                        setBackgroundColor: () => {{}},
                        setBottomBarColor: () => {{}},
                        onEvent: () => {{}},
                        HapticFeedback: {{ impactOccurred: (s) => window.__tmaCalls.push('haptic:' + s) }},
                        BackButton: {{ show: () => {{}}, hide: () => {{}}, onClick: () => {{}}, offClick: () => {{}} }},
                        MainButton: {{ setText: () => {{}}, show: () => {{}}, hide: () => {{}}, onClick: () => {{}} }}
                      }}
                    }};
                """)

                mob_page.goto(f"{base_url}/tma.html?matter={seed_mid}", wait_until="networkidle")
                calls = mob_page.evaluate("window.__tmaCalls")
                assert "ready" in calls and "expand" in calls
                assert mob_page.locator("#tma-mode-pill-text").text_content() == "TELEGRAM TMA"
                assert mob_page.locator("#tma-btn-new-matter").is_visible()
                assert mob_page.locator("#tma-btn-fieldit-wo").is_visible()
                assert mob_page.locator("#tma-btn-health").is_visible()
                assert mob_page.locator("#tma-btn-open-desktop").is_visible()

                # Navigate to Pipeline view & verify canonical stage order + Prev/Next around 03-M1
                mob_page.locator(".tma-tab[data-view='pipeline']").click()
                mob_page.wait_for_timeout(150)
                stepper_btns = mob_page.locator("#tma-stage-stepper button")
                assert stepper_btns.count() == 8
                step_labels = mob_page.locator("#tma-stage-stepper .tma-stage-label").all_text_contents()
                assert step_labels == [
                    "1. 00 Intake",
                    "2. 01 Lock Gate",
                    "3. 03-M1 Quote",
                    "4. 02 Build",
                    "5. 02c Docs",
                    "6. 03-M2 Invoice",
                    "7. 04 Catalog",
                    "8. 05 Audit",
                ]
                mob_page.locator("#tma-stage-stepper button[data-stage-key='03-m1']").click()
                mob_page.wait_for_timeout(100)
                assert "Step 3 of 8" in (mob_page.locator("#tma-stage-stepper-position").text_content() or "")
                assert mob_page.locator("#tma-btn-prev-stage").text_content() == "← 01 Lock Gate"
                assert mob_page.locator("#tma-btn-next-stage").text_content() == "02 Build →"

                mob_page.locator("#tma-btn-next-stage").click()
                mob_page.wait_for_timeout(100)
                assert mob_page.locator("#tma-stage-action-title").text_content() == "Stage 02 · Build & Doc Executor"
                stage02_href = mob_page.locator("#tma-btn-open-stage-window").get_attribute("href") or ""
                assert "/stage_02_build_doc_executor_02b/code.html" in stage02_href
                assert seed_mid in stage02_href

                # Navigate to Intake view & create a FieldIT White-Label matter
                mob_page.locator(".tma-tab[data-view='intake']").click()
                mob_page.wait_for_timeout(150)
                mob_page.locator(".tma-entity-btn[data-entity='FieldIT-WhiteLabel']").click()
                assert mob_page.locator("#tma-intake-iso-badge").text_content() == "CLIENT-ISOLATED"
                assert mob_page.locator("#tma-btn-toggle-isolation").is_disabled()
                mob_page.fill("#tma-intake-title", "FieldIT Site Survey")
                mob_page.fill("#tma-intake-scope", "Install PoE switch and rack patch panel")
                mob_page.locator("#tma-btn-submit-intake").click()
                mob_page.wait_for_timeout(400)

                # Navigate to Status view & verify authenticated Diagnostics
                mob_page.locator(".tma-tab[data-view='status']").click()
                mob_page.wait_for_timeout(300)
                assert "OK" in (mob_page.locator("#tma-diag-api").text_content() or "")
                assert "telegram_init_data" in (mob_page.locator("#tma-diag-auth").text_content() or "")
                assert not mob_errors, f"Mobile TMA page errors: {mob_errors}"
                mob_ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_tma_auth_banner_markup_status_help_toggle_and_tenant_footer_slot() -> None:
    """Verify tma.html exposes #tma-auth-banner, Status help toggle, and neutral footer-brand slot."""
    html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")
    tma_js = (ASSETS_DIR / "flightdeck-tma-app.js").read_text(encoding="utf-8")

    # 1. #tma-auth-banner sits below #tma-conflict-banner and is hidden alert with preserved-drafts copy & actions
    conflict_idx = html.index('id="tma-conflict-banner"')
    auth_banner_idx = html.index('id="tma-auth-banner"')
    assert auth_banner_idx > conflict_idx, "#tma-auth-banner must appear below #tma-conflict-banner"

    banner_match = re.search(
        r'<div\s+id="tma-auth-banner"[^>]*>(.*?)</div>\s*<!-- VIEW 1:',
        html,
        re.S,
    )
    assert banner_match, "Could not locate #tma-auth-banner block in tma.html"
    banner_block = banner_match.group(0)
    assert 'role="alert"' in banner_block
    assert "hidden" in banner_block
    assert 'id="tma-btn-auth-reopen"' in banner_block
    assert 'id="tma-btn-auth-token"' in banner_block
    assert 'id="tma-btn-auth-dismiss"' in banner_block
    assert "preserved" in banner_block.lower() and "drafts" in banner_block.lower()

    # 1b. Status tab bottom clearance prevents .tma-tabbar from clipping .tma-status-footer
    tma_css = (ASSETS_DIR / "flightdeck-tma.css").read_text(encoding="utf-8")
    assert "#tma-view-status" in tma_css
    assert re.search(r"#tma-view-status\s*\{[^}]*padding-bottom:\s*calc\(var\(--tma-nav-h\)", tma_css, re.S)
    assert re.search(r"\.tma-status-footer\s*\{[^}]*padding:[^;]*env\(safe-area-inset-bottom", tma_css, re.S)

    # 2. #tma-view-status includes help toggle and [data-brand-slot="footer-brand"] free of parent brand strings
    status_match = re.search(
        r'<section\s+id="tma-view-status"[^>]*>(.*?)</section>',
        html,
        re.S,
    )
    assert status_match, "Could not locate #tma-view-status section in tma.html"
    status_html = status_match.group(1)
    assert 'id="tma-btn-toggle-help"' in status_html
    assert 'aria-controls="tma-troubleshoot-card"' in status_html

    footer_match = re.search(
        r'<[^>]*data-brand-slot="footer-brand"[^>]*>(.*?)</[^>]+>',
        status_html,
        re.S,
    )
    assert footer_match, "#tma-view-status must contain [data-brand-slot=\"footer-brand\"]"
    footer_text = footer_match.group(1).strip().lower()
    assert footer_text, "footer-brand slot must have neutral fallback copy"
    for forbidden_brand in ("spatialops", "flightdeck", "slcreations", "defiant fungi"):
        assert forbidden_brand not in footer_text, (
            f"footer-brand fallback must not contain parent brand string {forbidden_brand!r}"
        )

    # 3. Desktop "Sign In / Token" copy is removed from flightdeck-tma-app.js
    assert "Sign In / Token" not in tma_js


def test_tma_auth_expiry_recovery_diagnostics_reveal_and_help_toggle_runtime() -> None:
    """Verify 401/403 tracking, diagnostics reveal with stale initData, reopen/token actions, auth-retry clear, and help toggle."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const tmaPath = process.argv[1];
const tmaSrc = fs.readFileSync(tmaPath, 'utf8');

function makeNode(tag, id) {
  const listeners = {};
  const attrs = {};
  const children = [];
  const classSet = new Set();
  const node = {
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    type: '',
    value: '',
    href: '',
    disabled: false,
    hidden: false,
    dataset: {},
    style: { setProperty() {} },
    children,
    parentElement: null,
    parentNode: null,
    _text: '',
    get textContent() {
      if (this.children.length) {
        return this.children.map((c) => c.textContent).join('');
      }
      return this._text;
    },
    set textContent(v) {
      this._text = String(v == null ? '' : v);
      this.children.length = 0;
    },
    set className(v) {
      classSet.clear();
      String(v || '').split(/\s+/).filter(Boolean).forEach((c) => classSet.add(c));
    },
    get className() {
      return Array.from(classSet).join(' ');
    },
    classList: {
      add(c) { classSet.add(c); },
      remove(c) { classSet.delete(c); },
      toggle(c, force) {
        if (force === undefined) {
          if (classSet.has(c)) classSet.delete(c); else classSet.add(c);
        } else if (force) {
          classSet.add(c);
        } else {
          classSet.delete(c);
        }
      },
      contains(c) { return classSet.has(c); }
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    appendChild(child) {
      child.parentElement = this;
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    querySelector() { return null; },
    addEventListener(ev, fn) {
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(fn);
    },
    click() {
      (listeners.click || []).forEach((fn) => fn({ preventDefault() {}, stopPropagation() {} }));
    }
  };
  return node;
}

function buildEnv(opts) {
  const byId = {};
  function register(tag, id, hidden) {
    const el = makeNode(tag, id);
    el.hidden = Boolean(hidden);
    byId[id] = el;
    return el;
  }

  const authBanner = register('div', 'tma-auth-banner', true);
  const authBannerTitle = register('strong', 'tma-auth-banner-title', false);
  const authBannerText = register('span', 'tma-auth-banner-text', false);
  const reopenBtn = register('button', 'tma-btn-auth-reopen', false);
  const tokenBtn = register('button', 'tma-btn-auth-token', false);
  const mattersCount = register('span', 'tma-matters-count', false);
  const mattersList = register('div', 'tma-matters-list', false);
  const diagApi = register('span', 'tma-diag-api', false);
  const diagAuth = register('span', 'tma-diag-auth', false);
  const diagTg = register('span', 'tma-diag-telegram', false);
  const diagQueue = register('span', 'tma-diag-queue', false);
  const helpCard = register('div', 'tma-troubleshoot-card', false);
  const helpToggle = register('button', 'tma-btn-toggle-help', false);
  register('div', 'tma-mode-pill', false);
  register('span', 'tma-mode-pill-text', false);
  register('div', 'tma-preview-banner', false);
  register('section', 'tma-view-home', false);
  register('section', 'tma-view-status', true);

  const winListeners = {};
  let tgCloseCalls = 0;
  let reloadCalls = 0;
  const authDrawerCalls = [];

  const doc = {
    readyState: 'complete',
    documentElement: { dataset: {}, classList: { add() {}, remove() {} }, style: { setProperty() {} } },
    getElementById(id) { return byId[id] || null; },
    createElement(tag) { return makeNode(tag, ''); },
    querySelectorAll() { return []; },
    addEventListener() {}
  };

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    document: doc,
    location: {
      pathname: '/tma.html',
      search: '?view=home',
      reload() { reloadCalls += 1; }
    },
    history: { replaceState() {} },
    addEventListener(ev, fn) {
      if (!winListeners[ev]) winListeners[ev] = [];
      winListeners[ev].push(fn);
    },
    dispatchEvent(ev) {
      const name = typeof ev === 'string' ? ev : ev.type;
      (winListeners[name] || []).forEach((fn) => fn(ev));
    },
    toggleAuthDrawer(forceOpen) { authDrawerCalls.push(forceOpen); return true; },
    fetch: opts.fetchImpl
  };

  if (opts.inTelegram) {
    sandbox.Telegram = {
      WebApp: {
        initData: opts.initData || 'user=1&auth_date=1000&hash=stale',
        initDataUnsafe: { user: { id: 7935209535, username: 'tech' } },
        platform: 'ios',
        colorScheme: 'dark',
        ready() {},
        expand() {},
        close: opts.withTgClose === false ? undefined : () => { tgCloseCalls += 1; },
        onEvent() {},
        HapticFeedback: { impactOccurred() {} },
        BackButton: { show() {}, hide() {}, onClick() {} },
        MainButton: { setText() {}, show() {}, hide() {}, onClick() {} }
      }
    };
  }

  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(tmaSrc, sandbox);

  return {
    sandbox,
    authBanner,
    authBannerTitle,
    authBannerText,
    reopenBtn,
    tokenBtn,
    mattersCount,
    mattersList,
    diagApi,
    diagAuth,
    diagTg,
    diagQueue,
    helpCard,
    helpToggle,
    getCounts: () => ({ tgCloseCalls, reloadCalls, authDrawerCalls })
  };
}

(async () => {
  // Scenario 1: Telegram WebApp with stale non-empty initData getting 401
  let authPhase = 'expired';
  const tgEnv = buildEnv({
    inTelegram: true,
    initData: 'user=1&auth_date=1000&hash=stale',
    fetchImpl: (url) => {
      if (String(url).includes('/api/health')) {
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ status: 'healthy' }) });
      }
      if (String(url).includes('/api/auth/whoami')) {
        if (authPhase === 'expired') {
          return Promise.resolve({ ok: false, status: 401, json: () => Promise.resolve({ error: 'TELEGRAM_INIT_DATA_EXPIRED' }) });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ auth_method: 'api_token', user_id: 'operator' }) });
      }
      if (String(url).includes('/api/matters')) {
        if (authPhase === 'expired') {
          return Promise.resolve({ ok: false, status: 401, json: () => Promise.resolve({ error: 'TELEGRAM_INIT_DATA_EXPIRED' }) });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([{ matter_id: 'MAT-20261228-001', nickname: 'Recovered', selectedStage: '00' }]) });
      }
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
    }
  });

  await new Promise((r) => setTimeout(r, 20));
  const after401Load = {
    authExpired: tgEnv.sandbox.FlightDeckTmaApp.state.authExpired,
    bannerHidden: tgEnv.authBanner.hidden,
    bannerText: tgEnv.authBannerText.textContent,
    reopenLabel: tgEnv.reopenBtn.textContent,
    mattersCount: tgEnv.mattersCount.textContent,
    mattersListText: tgEnv.mattersList.textContent
  };

  // Run diagnostics with stale non-empty initData + whoami 401 -> helpCard must be revealed
  await tgEnv.sandbox.FlightDeckTmaApp.runDiagnostics();
  const after401Diag = {
    helpHidden: tgEnv.helpCard.hidden,
    helpExpanded: tgEnv.helpToggle.getAttribute('aria-expanded'),
    diagAuthText: tgEnv.diagAuth.textContent,
    bannerHidden: tgEnv.authBanner.hidden
  };

  // Click Reopen (tg.close) and API Token (toggleAuthDrawer(true))
  tgEnv.reopenBtn.click();
  tgEnv.tokenBtn.click();

  // Manual help toggle collapses and re-expands #tma-troubleshoot-card
  tgEnv.helpToggle.click();
  const afterToggleHide = {
    helpHidden: tgEnv.helpCard.hidden,
    helpExpanded: tgEnv.helpToggle.getAttribute('aria-expanded')
  };
  tgEnv.helpToggle.click();
  const afterToggleShow = {
    helpHidden: tgEnv.helpCard.hidden,
    helpExpanded: tgEnv.helpToggle.getAttribute('aria-expanded')
  };

  // Trigger flightdeck:auth-retry with recovered auth -> clears banner & authExpired
  authPhase = 'ok';
  tgEnv.sandbox.dispatchEvent({ type: 'flightdeck:auth-retry' });
  await new Promise((r) => setTimeout(r, 30));
  const afterRetry = {
    authExpired: tgEnv.sandbox.FlightDeckTmaApp.state.authExpired,
    bannerHidden: tgEnv.authBanner.hidden,
    mattersCount: tgEnv.mattersCount.textContent
  };

  // Scenario 2: Preview mode with 403 -> Reload button calls location.reload()
  const previewEnv = buildEnv({
    inTelegram: false,
    fetchImpl: () => Promise.resolve({ ok: false, status: 403, json: () => Promise.resolve({ error: 'Forbidden' }) })
  });
  await new Promise((r) => setTimeout(r, 20));
  previewEnv.reopenBtn.click();
  const previewRes = {
    authExpired: previewEnv.sandbox.FlightDeckTmaApp.state.authExpired,
    bannerHidden: previewEnv.authBanner.hidden,
    reopenLabel: previewEnv.reopenBtn.textContent,
    reloadCalls: previewEnv.getCounts().reloadCalls
  };

  console.log(JSON.stringify({
    after401Load,
    after401Diag,
    tgCounts: tgEnv.getCounts(),
    afterToggleHide,
    afterToggleShow,
    afterRetry,
    previewRes
  }));
})();
"""

    proc = subprocess.run(
        ["node", "-e", node_script, str(ASSETS_DIR / "flightdeck-tma-app.js")],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    res = json.loads(proc.stdout.strip())

    # 1. 401 on loadMatters reveals #tma-auth-banner and replaces desktop Sign In / Token copy
    assert res["after401Load"]["authExpired"] is True
    assert res["after401Load"]["bannerHidden"] is False
    assert "preserved" in res["after401Load"]["bannerText"].lower()
    assert res["after401Load"]["reopenLabel"] == "Reopen Mini App"
    assert res["after401Load"]["mattersCount"] == "Auth required"
    assert "Sign In / Token" not in res["after401Load"]["mattersListText"]
    assert "Status" in res["after401Load"]["mattersListText"]

    # 2. runDiagnostics reveals #tma-troubleshoot-card on 401 even when tg.initData is non-empty
    assert res["after401Diag"]["helpHidden"] is False
    assert res["after401Diag"]["helpExpanded"] == "true"
    assert "401" in res["after401Diag"]["diagAuthText"]
    assert res["after401Diag"]["bannerHidden"] is False

    # 3. Reopen button calls tg.close() and API Token button calls toggleAuthDrawer(true)
    assert res["tgCounts"]["tgCloseCalls"] == 1
    assert res["tgCounts"]["authDrawerCalls"] == [True]

    # 4. Status help toggle collapses and re-expands #tma-troubleshoot-card
    assert res["afterToggleHide"]["helpHidden"] is True
    assert res["afterToggleHide"]["helpExpanded"] == "false"
    assert res["afterToggleShow"]["helpHidden"] is False
    assert res["afterToggleShow"]["helpExpanded"] == "true"

    # 5. flightdeck:auth-retry success clears auth-expired state and hides #tma-auth-banner
    assert res["afterRetry"]["authExpired"] is False
    assert res["afterRetry"]["bannerHidden"] is True
    assert res["afterRetry"]["mattersCount"] == "1 active"

    # 6. Preview mode 403 triggers banner and Reload Page calls window.location.reload()
    assert res["previewRes"]["authExpired"] is True
    assert res["previewRes"]["bannerHidden"] is False
    assert res["previewRes"]["reopenLabel"] == "Reload Page"
    assert res["previewRes"]["reloadCalls"] == 1


def test_tma_suppresses_global_auth_banner_drawer_handoff_dismiss_and_stage_sync() -> None:
    """Verify TMA suppresses #flightdeck-auth-banner, opens drawer inline, tracks per-key Dismiss, and syncs deep-link stage."""
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const coreSrc = fs.readFileSync(process.argv[1], 'utf8');
const tmaSrc = fs.readFileSync(process.argv[2], 'utf8');

function createDomEnv(opts) {
  const byId = {};
  const allNodes = [];

  function makeNode(tag, id) {
    const listeners = {};
    const attrs = {};
    const children = [];
    const classSet = new Set();
    const node = {
      tagName: String(tag || 'div').toUpperCase(),
      _id: id || '',
      get id() { return this._id; },
      set id(v) {
        if (this._id && byId[this._id] === this) delete byId[this._id];
        this._id = String(v || '');
        if (this._id) byId[this._id] = this;
      },
      type: '',
      value: '',
      href: '',
      disabled: false,
      hidden: false,
      dataset: {},
      style: { setProperty() {} },
      children,
      parentElement: null,
      parentNode: null,
      get firstChild() { return children[0] || null; },
      get nextSibling() {
        if (!this.parentNode || !Array.isArray(this.parentNode.children)) return null;
        const idx = this.parentNode.children.indexOf(this);
        return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
      },
      _text: '',
      get textContent() {
        if (this.children.length) return this.children.map((c) => c.textContent).join('');
        return this._text;
      },
      set textContent(v) {
        this._text = String(v == null ? '' : v);
        this.children.length = 0;
      },
      set className(v) {
        classSet.clear();
        String(v || '').split(/\s+/).filter(Boolean).forEach((c) => classSet.add(c));
      },
      get className() { return Array.from(classSet).join(' '); },
      classList: {
        add(c) { classSet.add(c); },
        remove(c) { classSet.delete(c); },
        toggle(c, force) {
          if (force === undefined) {
            if (classSet.has(c)) classSet.delete(c); else classSet.add(c);
          } else if (force) {
            classSet.add(c);
          } else {
            classSet.delete(c);
          }
        },
        contains(c) { return classSet.has(c); }
      },
      setAttribute(k, v) {
        attrs[k] = String(v);
        if (k === 'id') this.id = v;
      },
      getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
      removeAttribute(k) { delete attrs[k]; },
      appendChild(child) {
        child.parentElement = this;
        child.parentNode = this;
        this.children.push(child);
        if (child.id) byId[child.id] = child;
        return child;
      },
      insertBefore(child, ref) {
        child.parentElement = this;
        child.parentNode = this;
        const idx = ref ? this.children.indexOf(ref) : -1;
        if (idx >= 0) this.children.splice(idx, 0, child);
        else this.children.push(child);
        if (child.id) byId[child.id] = child;
        return child;
      },
      querySelector() { return null; },
      focus() { node._focused = true; },
      addEventListener(ev, fn) {
        if (!listeners[ev]) listeners[ev] = [];
        listeners[ev].push(fn);
      },
      dispatchEvent(ev) {
        const name = typeof ev === 'string' ? ev : ev.type;
        (listeners[name] || []).forEach((fn) => fn(ev));
      },
      click() {
        this.dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} });
      }
    };
    if (id) byId[id] = node;
    allNodes.push(node);
    return node;
  }

  const body = makeNode('body', '');
  if (opts.isTma) {
    body.dataset.tmaApp = 'true';
  }
  const header = makeNode('header', '');
  const main = makeNode('main', 'main-content');
  body.appendChild(header);
  body.appendChild(main);

  function reg(tag, id, hidden) {
    const el = makeNode(tag, id);
    el.hidden = Boolean(hidden);
    main.appendChild(el);
    return el;
  }

  if (opts.isTma) {
    reg('span', 'tma-header-matter', false);
    reg('div', 'tma-mode-pill', false);
    reg('span', 'tma-mode-pill-text', false);
    reg('div', 'tma-preview-banner', false);
    reg('div', 'tma-auth-banner', true);
    reg('strong', 'tma-auth-banner-title', false);
    reg('span', 'tma-auth-banner-text', false);
    reg('button', 'tma-btn-auth-reopen', false);
    reg('button', 'tma-btn-auth-token', false);
    reg('button', 'tma-btn-auth-dismiss', false);
    reg('span', 'tma-matters-count', false);
    reg('div', 'tma-matters-list', false);
    reg('section', 'tma-view-home', false);
    reg('section', 'tma-view-pipeline', true);
    reg('section', 'tma-view-status', true);
    reg('select', 'tma-pipeline-matter-select', false);
    reg('a', 'tma-btn-open-stage-window', false);
    reg('div', 'tma-stage-stepper', false);
    reg('button', 'tma-btn-prev-stage', false);
    reg('button', 'tma-btn-next-stage', false);
    reg('h2', 'tma-stage-action-title', false);
    reg('button', 'tma-btn-run-stage-action', false);
    reg('div', 'tma-deliverables-list', false);
    reg('div', 'tma-troubleshoot-card', false);
    reg('button', 'tma-btn-toggle-help', false);
  }

  const storageMap = new Map();
  if (opts.initialDraft) {
    storageMap.set('fd_draft_MAT-20261216-001', opts.initialDraft);
  }
  const storage = {
    getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
    setItem(k, v) { storageMap.set(k, String(v)); },
    removeItem(k) { storageMap.delete(k); },
    clear() { storageMap.clear(); }
  };

  const winListeners = {};
  const doc = {
    readyState: 'complete',
    body,
    documentElement: { dataset: {}, classList: { add() {}, remove() {} }, style: { setProperty() {} } },
    getElementById(id) { return byId[id] || null; },
    createElement(tag) { return makeNode(tag, ''); },
    createElementNS(ns, tag) { return makeNode(tag, ''); },
    querySelector(sel) {
      if (sel === 'header') return header;
      if (sel === 'main') return main;
      return null;
    },
    querySelectorAll() { return []; },
    addEventListener() {}
  };

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout,
    clearTimeout,
    URLSearchParams,
    URL,
    CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = (init && init.detail) || null; },
    Event: function Event(type) { this.type = type; },
    document: doc,
    localStorage: storage,
    sessionStorage: storage,
    navigator: { onLine: true },
    location: {
      origin: 'http://127.0.0.1:8081',
      pathname: opts.isTma ? '/tma.html' : '/',
      search: opts.search || '',
      href: 'http://127.0.0.1:8081' + (opts.isTma ? '/tma.html' : '/') + (opts.search || ''),
      reload() {}
    },
    history: { replaceState() {} },
    addEventListener(ev, fn) {
      if (!winListeners[ev]) winListeners[ev] = [];
      winListeners[ev].push(fn);
    },
    dispatchEvent(ev) {
      const name = typeof ev === 'string' ? ev : ev.type;
      (winListeners[name] || []).forEach((fn) => fn(ev));
    },
    fetch: opts.fetchImpl
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(coreSrc, sandbox);
  if (opts.isTma) {
    vm.runInContext(tmaSrc, sandbox);
  }
  return { sandbox, doc, byId, storageMap };
}

(async () => {
  // 1. TMA 401 -> suppresses #flightdeck-auth-banner, shows #tma-auth-banner, supports Dismiss & inline drawer handoff
  let phase = '401';
  let retryEvents = 0;
  const tmaEnv = createDomEnv({
    isTma: true,
    search: '?tenant_id=internal&matter_id=MAT-20261216-001',
    initialDraft: '{"notes":"keep-me"}',
    fetchImpl: (url) => {
      const u = String(url);
      if (u.includes('/api/auth/whoami')) {
        return Promise.resolve({
          ok: phase === 'ok',
          status: phase === 'ok' ? 200 : 401,
          headers: { get() { return 'application/json'; } },
          text: () => Promise.resolve(JSON.stringify(phase === 'ok' ? { ok: true } : { error: 'Unauthorized' })),
          json: () => Promise.resolve(phase === 'ok' ? { ok: true } : { error: 'Unauthorized' })
        });
      }
      if (u.includes('/api/matters')) {
        if (phase === '401') {
          return Promise.resolve({
            ok: false,
            status: 401,
            headers: { get() { return 'application/json'; } },
            text: () => Promise.resolve(JSON.stringify({ error: 'Unauthorized' })),
            json: () => Promise.resolve({ error: 'Unauthorized' })
          });
        }
        if (phase === '403') {
          return Promise.resolve({
            ok: false,
            status: 403,
            headers: { get() { return 'application/json'; } },
            text: () => Promise.resolve(JSON.stringify({ error: 'Forbidden' })),
            json: () => Promise.resolve({ error: 'Forbidden' })
          });
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get() { return 'application/json'; } },
          text: () => Promise.resolve(JSON.stringify([
            { matter_id: 'MAT-20261216-001', nickname: 'Alpha Site', selectedStage: '03-m1', entity: 'SpatialOps', isolated: false }
          ])),
          json: () => Promise.resolve([
            { matter_id: 'MAT-20261216-001', nickname: 'Alpha Site', selectedStage: '03-m1', entity: 'SpatialOps', isolated: false }
          ])
        });
      }
      if (u.includes('/api/state')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get() { return 'application/json'; } },
          text: () => Promise.resolve(JSON.stringify({
            matter_id: 'MAT-20261216-001', nickname: 'Alpha Site', selectedStage: '03-m1', gates: { '00': 'OK', '01': 'OK' }
          })),
          json: () => Promise.resolve({
            matter_id: 'MAT-20261216-001', nickname: 'Alpha Site', selectedStage: '03-m1', gates: { '00': 'OK', '01': 'OK' }
          })
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: { get() { return 'application/json'; } },
        text: () => Promise.resolve(JSON.stringify({ files: [] })),
        json: () => Promise.resolve({ files: [] })
      });
    }
  });
  tmaEnv.sandbox.addEventListener('flightdeck:auth-retry', () => { retryEvents += 1; });

  await new Promise((r) => setTimeout(r, 30));
  const after401 = {
    globalBannerMounted: Boolean(tmaEnv.doc.getElementById('flightdeck-auth-banner')),
    hasActiveGlobalBanner: tmaEnv.sandbox.hasActiveAuthBanner(),
    tmaBannerHidden: tmaEnv.byId['tma-auth-banner'].hidden
  };

  // Dismiss hides #tma-auth-banner for current 401 key; repeat 401 keeps it hidden
  tmaEnv.byId['tma-btn-auth-dismiss'].click();
  const afterDismiss = {
    tmaBannerHidden: tmaEnv.byId['tma-auth-banner'].hidden,
    draftPreserved: tmaEnv.storageMap.get('fd_draft_MAT-20261216-001')
  };
  await tmaEnv.sandbox.FlightDeckTmaApp.loadMatters();
  const afterRepeat401 = {
    tmaBannerHidden: tmaEnv.byId['tma-auth-banner'].hidden
  };

  // Different error key (403) re-shows #tma-auth-banner while still suppressing global banner
  phase = '403';
  await tmaEnv.sandbox.FlightDeckTmaApp.loadMatters();
  const after403 = {
    globalBannerMounted: Boolean(tmaEnv.doc.getElementById('flightdeck-auth-banner')),
    tmaBannerHidden: tmaEnv.byId['tma-auth-banner'].hidden,
    tmaBannerTitle: tmaEnv.byId['tma-auth-banner-title'].textContent
  };

  // Click API Token -> opens #fd-auth-signin-drawer without showing #flightdeck-auth-banner
  tmaEnv.byId['tma-btn-auth-token'].click();
  const afterTokenClick = {
    drawerHidden: tmaEnv.doc.getElementById('fd-auth-signin-drawer').hidden,
    slotHidden: tmaEnv.doc.getElementById('fd-auth-notification-slot').hidden,
    globalBannerHidden: tmaEnv.doc.getElementById('flightdeck-auth-banner').hidden,
    hasActiveGlobalBanner: tmaEnv.sandbox.hasActiveAuthBanner()
  };

  // Submit valid token -> dispatches flightdeck:auth-retry, hides banner, reloads matters & syncs stage 03-m1
  phase = 'ok';
  tmaEnv.doc.getElementById('fd-auth-token-input').value = 'valid-token-123';
  tmaEnv.doc.getElementById('fd-auth-signin-drawer').dispatchEvent({ type: 'submit', preventDefault() {} });
  await new Promise((r) => setTimeout(r, 40));
  const stepperBtns = tmaEnv.byId['tma-stage-stepper'].children || [];
  const activeStepBtn = stepperBtns.find((b) => b.classList.contains('is-active'));
  const afterTokenSubmit = {
    retryEvents,
    drawerHidden: tmaEnv.doc.getElementById('fd-auth-signin-drawer').hidden,
    tmaBannerHidden: tmaEnv.byId['tma-auth-banner'].hidden,
    selectedStage: tmaEnv.sandbox.FlightDeckTmaApp.state.selectedStage,
    headerMatter: tmaEnv.byId['tma-header-matter'].textContent,
    stageHref: tmaEnv.byId['tma-btn-open-stage-window'].href,
    activeStepStageKey: activeStepBtn ? activeStepBtn.dataset.stageKey : '',
    activeStepNumber: activeStepBtn ? activeStepBtn.dataset.stepNumber : '',
    draftPreserved: tmaEnv.storageMap.get('fd_draft_MAT-20261216-001')
  };

  // 2. Explicit ?stage=00 override is preserved across loadMatters and loadMatterDetail
  const explicitStageEnv = createDomEnv({
    isTma: true,
    search: '?matter_id=MAT-20261216-001&stage=00',
    fetchImpl: (url) => {
      const u = String(url);
      if (u.includes('/api/matters')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get() { return 'application/json'; } },
          text: () => Promise.resolve(JSON.stringify([
            { matter_id: 'MAT-20261216-001', nickname: 'Alpha Site', selectedStage: '03-m1' }
          ])),
          json: () => Promise.resolve([
            { matter_id: 'MAT-20261216-001', nickname: 'Alpha Site', selectedStage: '03-m1' }
          ])
        });
      }
      if (u.includes('/api/state')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get() { return 'application/json'; } },
          text: () => Promise.resolve(JSON.stringify({ matter_id: 'MAT-20261216-001', selectedStage: '03-m1' })),
          json: () => Promise.resolve({ matter_id: 'MAT-20261216-001', selectedStage: '03-m1' })
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: { get() { return 'application/json'; } },
        text: () => Promise.resolve(JSON.stringify({ files: [] })),
        json: () => Promise.resolve({ files: [] })
      });
    }
  });
  await new Promise((r) => setTimeout(r, 30));
  explicitStageEnv.sandbox.FlightDeckTmaApp.switchView('pipeline');
  await new Promise((r) => setTimeout(r, 30));
  const explicitStageResult = {
    selectedStage: explicitStageEnv.sandbox.FlightDeckTmaApp.state.selectedStage,
    headerMatter: explicitStageEnv.byId['tma-header-matter'].textContent
  };

  // 3. Desktop page without data-tma-app="true" still mounts and shows #flightdeck-auth-banner
  const desktopEnv = createDomEnv({
    isTma: false,
    fetchImpl: () => Promise.resolve({
      ok: false,
      status: 401,
      headers: { get() { return 'application/json'; } },
      text: () => Promise.resolve(JSON.stringify({ error: 'Unauthorized' })),
      json: () => Promise.resolve({ error: 'Unauthorized' })
    })
  });
  await desktopEnv.sandbox.apiFetch('/api/matters');
  const desktopResult = {
    globalBannerMounted: Boolean(desktopEnv.doc.getElementById('flightdeck-auth-banner')),
    globalBannerHidden: desktopEnv.doc.getElementById('flightdeck-auth-banner').hidden,
    hasActiveGlobalBanner: desktopEnv.sandbox.hasActiveAuthBanner()
  };

  console.log(JSON.stringify({
    after401,
    afterDismiss,
    afterRepeat401,
    after403,
    afterTokenClick,
    afterTokenSubmit,
    explicitStageResult,
    desktopResult
  }));
})();
"""
    proc = subprocess.run(
        [
            "node",
            "-e",
            node_script,
            str(ASSETS_DIR / "flightdeck-core.js"),
            str(ASSETS_DIR / "flightdeck-tma-app.js"),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    res = json.loads(proc.stdout.strip())

    # 1. TMA 401 suppresses #flightdeck-auth-banner while showing #tma-auth-banner
    assert res["after401"]["globalBannerMounted"] is False
    assert res["after401"]["hasActiveGlobalBanner"] is False
    assert res["after401"]["tmaBannerHidden"] is False

    # 2. Dismiss hides #tma-auth-banner for that error key and preserves local drafts
    assert res["afterDismiss"]["tmaBannerHidden"] is True
    assert res["afterDismiss"]["draftPreserved"] == '{"notes":"keep-me"}'
    assert res["afterRepeat401"]["tmaBannerHidden"] is True

    # 3. Different error key (403) re-shows #tma-auth-banner while keeping global banner unmounted
    assert res["after403"]["globalBannerMounted"] is False
    assert res["after403"]["tmaBannerHidden"] is False
    assert res["after403"]["tmaBannerTitle"] == "Authentication Required"

    # 4. API Token opens #fd-auth-signin-drawer inline without showing #flightdeck-auth-banner
    assert res["afterTokenClick"]["drawerHidden"] is False
    assert res["afterTokenClick"]["slotHidden"] is False
    assert res["afterTokenClick"]["globalBannerHidden"] is True
    assert res["afterTokenClick"]["hasActiveGlobalBanner"] is False

    # 5. Submitting valid token dispatches flightdeck:auth-retry, hides banner, syncs stage 03-m1, preserves drafts
    assert res["afterTokenSubmit"]["retryEvents"] == 1
    assert res["afterTokenSubmit"]["drawerHidden"] is True
    assert res["afterTokenSubmit"]["tmaBannerHidden"] is True
    assert res["afterTokenSubmit"]["selectedStage"] == "03-m1"
    assert res["afterTokenSubmit"]["headerMatter"] == "MAT-20261216-001 · Stage 03-M1"
    assert "mode=1" in res["afterTokenSubmit"]["stageHref"]
    assert res["afterTokenSubmit"]["activeStepStageKey"] == "03-m1"
    assert res["afterTokenSubmit"]["activeStepNumber"] == "3"
    assert res["afterTokenSubmit"]["draftPreserved"] == '{"notes":"keep-me"}'

    # 6. Explicit ?stage=00 is preserved during matter hydration
    assert res["explicitStageResult"]["selectedStage"] == "00"
    assert res["explicitStageResult"]["headerMatter"] == "MAT-20261216-001 · Stage 00"

    # 7. Desktop mode still mounts and displays #flightdeck-auth-banner
    assert res["desktopResult"]["globalBannerMounted"] is True
    assert res["desktopResult"]["globalBannerHidden"] is False
    assert res["desktopResult"]["hasActiveGlobalBanner"] is True


def test_tma_css_scroll_padding_and_focus_scroll_margin() -> None:
    """Verify flightdeck-tma.css prevents fixed tabbar and sticky header from obscuring focused controls (WCAG 2.2 SC 2.4.11)."""
    tma_css = (ASSETS_DIR / "flightdeck-tma.css").read_text(encoding="utf-8")

    html_block_match = re.search(r"(?:^|\n)html\s*\{([^}]*)\}", tma_css)
    assert html_block_match, "html rule block not found in flightdeck-tma.css"
    html_block = html_block_match.group(1)
    assert (
        "scroll-padding-bottom: calc(var(--tma-nav-h) + env(safe-area-inset-bottom, 0px) + 16px);"
        in html_block
    )
    assert (
        "scroll-padding-top: calc(68px + env(safe-area-inset-top, 0px));"
        in html_block
    )

    focus_margin_match = re.search(
        r"\.tma-main\s+a,\s*"
        r"\.tma-main\s+button,\s*"
        r"\.tma-main\s+input,\s*"
        r"\.tma-main\s+select,\s*"
        r"\.tma-main\s+textarea,\s*"
        r"\.tma-main\s+\[tabindex\]\s*\{([^}]*)\}",
        tma_css,
    )
    assert focus_margin_match, ".tma-main focusable control scroll-margin rule not found in flightdeck-tma.css"
    focus_margin_block = focus_margin_match.group(1)
    assert "scroll-margin-bottom: 16px;" in focus_margin_block
    assert "scroll-margin-top: 16px;" in focus_margin_block


def test_tma_wcag_light_dark_chrome_sync_and_theme_changed() -> None:
    """Verify fixed WCAG Light/Dark tokens, sRGB pickContrastTextColor, meta[name='theme-color'], and themeChanged chrome sync."""
    import shutil

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    tma_css = (ASSETS_DIR / "flightdeck-tma.css").read_text(encoding="utf-8")
    root_match = re.search(r":root\s*\{([^}]*)\}", tma_css, re.DOTALL)
    light_match = re.search(r"html\.fd-tma-light\s*\{([^}]*)\}", tma_css, re.DOTALL)
    assert root_match and light_match
    assert "--tg-theme-" not in root_match.group(1)
    assert "--tg-theme-" not in light_match.group(1)
    assert "--tma-active-surface:" in root_match.group(1)
    assert "--tma-active-surface:" in light_match.group(1)
    assert "rgba(0, 242, 255, 0.14)" not in tma_css

    script = r"""
const assert = require('assert');
const tma = require(process.argv[1]);

// 1. WCAG sRGB contrast ratio & pickContrastTextColor (>= 4.5:1)
for (const bg of ['#00F2FF', '#0369A1', '#2481CC', '#5288C1', '#0B0A10', '#F8FAFC']) {
  const fg = tma.pickContrastTextColor(bg);
  const ratio = tma.contrastRatio(bg, fg);
  assert.ok(ratio >= 4.5, `Expected >= 4.5:1 for ${fg} on ${bg}, got ${ratio.toFixed(2)}`);
}

// 2. Light mode init + themeChanged back to Dark mode
const calls = [];
const events = {};
const styleWrites = {};
const classes = new Set();
const metaAttrs = { content: '#0B0A10' };

const doc = {
  documentElement: {
    style: { setProperty: (k, v) => { styleWrites[k] = v; } },
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
    },
  },
  body: { getAttribute: (k) => (k === 'data-tma-app' ? 'true' : null) },
  querySelector: (sel) => (sel === 'meta[name="theme-color"]'
    ? { setAttribute: (k, v) => { metaAttrs[k] = v; } }
    : null),
};
const tg = {
  initData: 'user=%7B%22id%22%3A1%7D',
  platform: 'ios',
  colorScheme: 'light',
  themeParams: { hint_color: '#999999', button_color: '#2481cc', bg_color: '#ffffff' },
  ready: () => {},
  expand: () => {},
  setHeaderColor: (c) => calls.push('header:' + c),
  setBackgroundColor: (c) => calls.push('bg:' + c),
  setBottomBarColor: (c) => calls.push('bottom:' + c),
  MainButton: {
    setParams: (p) => calls.push('main:' + p.color + '/' + p.text_color),
    hide: () => {},
  },
  BackButton: { hide: () => {} },
  onEvent: (ev, fn) => { events[ev] = fn; },
};

const resLight = tma.init({ webApp: tg, document: doc, location: { pathname: '/tma', search: '' } });
assert.strictEqual(resLight.active, true);
assert.strictEqual(classes.has('fd-tma-light'), true);
assert.strictEqual(styleWrites['--tg-theme-hint-color'], undefined, 'Must not write raw --tg-theme-* overrides');
assert.strictEqual(metaAttrs.content, '#F8FAFC');
assert.deepStrictEqual(calls, [
  'header:#F8FAFC',
  'bg:#F8FAFC',
  'bottom:#F8FAFC',
  'main:#0369A1/#FFFFFF',
]);
assert.strictEqual(typeof events.themeChanged, 'function');

// Switch back to dark via themeChanged
calls.length = 0;
tg.colorScheme = 'dark';
events.themeChanged();
assert.strictEqual(classes.has('fd-tma-light'), false);
assert.strictEqual(metaAttrs.content, '#0B0A10');
assert.deepStrictEqual(calls, [
  'header:#0B0A10',
  'bg:#0B0A10',
  'bottom:#0B0A10',
  'main:#00F2FF/#0B0A10',
]);

console.log('OK: WCAG light/dark chrome sync assertions passed');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(ASSETS_DIR / "flightdeck-tma.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node theme sync test failed:\n{proc.stdout}\n{proc.stderr}"


def test_tma_closeout_sheet_archived_filter_and_deliverable_preview_runtime() -> None:
    """Verify Home Active/Archived/All filter, Matter Lifecycle Closeout/Reopen sheet, and authenticated Deliverable Preview sheet."""
    import shutil

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    tma_html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")
    for required_id in (
        'id="tma-matters-filter"',
        'id="tma-lifecycle-card"',
        'id="tma-btn-open-closeout"',
        'id="tma-btn-open-reopen"',
        'id="tma-closeout-sheet"',
        'id="tma-deliverable-sheet"',
    ):
        assert required_id in tma_html, f"tma.html missing {required_id}"

    script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const tmaBridge = require(process.argv[1]);
const appSrc = fs.readFileSync(process.argv[2], 'utf8');

const byId = {};
const createdBlobUrls = [];
const revokedBlobUrls = [];
const apiCalls = [];
let focusedEl = null;

function makeEl(tag, id) {
  const listeners = {};
  const attrs = {};
  let _text = '';
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    className: '',
    hidden: false,
    disabled: false,
    checked: false,
    type: '',
    href: '',
    src: '',
    alt: '',
    title: '',
    get textContent() { return _text; },
    set textContent(v) { _text = String(v == null ? '' : v); if (_text === '') this.children = []; },
    value: '',
    dataset: {},
    children: [],
    style: { setProperty: () => {} },
    classList: {
      _set: new Set(),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      toggle(c, f) { if (f === undefined ? !this._set.has(c) : f) this._set.add(c); else this._set.delete(c); },
      contains(c) { return this._set.has(c); },
    },
    appendChild(child) {
      this.children.push(child);
      if (child && child.id) byId[child.id] = child;
      return child;
    },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch(ev, payload) { (listeners[ev] || []).forEach((fn) => fn(payload || { target: el, preventDefault() {}, stopPropagation() {} })); },
    click() { this.dispatch('click'); },
    focus() { focusedEl = el; },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] !== undefined ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    querySelectorAll(sel) {
      const out = [];
      const walk = (node) => {
        for (const ch of (node.children || [])) {
          if (sel === '.tma-seg-btn[data-matter-filter]' && ch.dataset && ch.dataset.matterFilter) out.push(ch);
          else if (sel === '.tma-file-row' && String(ch.className || '').includes('tma-file-row')) out.push(ch);
          else if (sel === '.tma-check-row' && String(ch.className || '').includes('tma-check-row')) out.push(ch);
          walk(ch);
        }
      };
      walk(el);
      return out;
    },
    querySelector() { return null; },
  };
  if (id) byId[id] = el;
  return el;
}

[
  ['section', 'tma-view-home'],
  ['section', 'tma-view-pipeline'],
  ['section', 'tma-view-intake'],
  ['section', 'tma-view-status'],
  ['div', 'tma-matters-filter'],
  ['span', 'tma-matters-count'],
  ['div', 'tma-matters-list'],
  ['select', 'tma-pipeline-matter-select'],
  ['div', 'tma-stage-stepper'],
  ['div', 'tma-deliverables-list'],
  ['div', 'tma-lifecycle-card'],
  ['span', 'tma-lifecycle-status-badge'],
  ['span', 'tma-lifecycle-boundary-badge'],
  ['span', 'tma-lifecycle-readiness-count'],
  ['button', 'tma-btn-open-closeout'],
  ['button', 'tma-btn-open-reopen'],
  ['div', 'tma-closeout-sheet'],
  ['h2', 'tma-closeout-sheet-title'],
  ['span', 'tma-closeout-sheet-meta'],
  ['div', 'tma-closeout-sheet-body'],
  ['button', 'tma-closeout-sheet-close'],
  ['button', 'tma-closeout-cancel'],
  ['button', 'tma-closeout-confirm'],
  ['div', 'tma-deliverable-sheet'],
  ['h2', 'tma-deliverable-sheet-title'],
  ['span', 'tma-deliverable-sheet-meta'],
  ['div', 'tma-deliverable-sheet-body'],
  ['button', 'tma-deliverable-sheet-close'],
  ['button', 'tma-deliverable-sheet-done'],
  ['button', 'tma-deliverable-sheet-download'],
  ['a', 'tma-deliverable-sheet-external'],
  ['div', 'tma-toast'],
].forEach(([tag, id]) => makeEl(tag, id));

['active', 'archived', 'all'].forEach((f) => {
  const b = makeEl('button');
  b.className = 'tma-seg-btn';
  b.dataset.matterFilter = f;
  byId['tma-matters-filter'].appendChild(b);
});

let matterState = {
  matter_id: 'MAT-20261231-001',
  nickname: 'Alpha Site',
  entity: 'SpatialOps',
  isolated: true,
  archived: false,
  frozenRelease: false,
  selectedStage: '04',
  gates: { '00': 'LOCKED', '01': 'CLEARED', '03-m1': 'APPROVED', '02': 'CLEARED', '02c': 'CLEARED', '03-m2': 'CLEARED', '04': 'COMMITTED_V1_1' },
  triage: [{ id: 'T1', priority: 'P1', status: 'OPEN' }],
};
const archivedMatter = {
  matter_id: 'MAT-20261201-009',
  nickname: 'Closed Site',
  entity: 'Client',
  isolated: true,
  archived: true,
  frozenRelease: true,
  selectedStage: '05',
};

const tg = {
  initData: 'user=%7B%22id%22%3A77%7D&hash=sig123',
  initDataUnsafe: { user: { id: 77 } },
  platform: 'ios',
  colorScheme: 'dark',
  ready() {},
  expand() {},
  onEvent() {},
  BackButton: { show() {}, hide() {}, onClick() {} },
  MainButton: { setText() {}, show() {}, onClick() {}, setParams() {} },
};

const doc = {
  readyState: 'complete',
  documentElement: makeEl('html'),
  body: Object.assign(makeEl('body'), { getAttribute: (k) => (k === 'data-tma-app' ? 'true' : null) }),
  getElementById: (id) => byId[id] || null,
  createElement: (tag) => makeEl(tag),
  querySelectorAll: () => [],
  querySelector: () => null,
  addEventListener: () => {},
};

const FakeURL = Object.assign(function (u, b) { return new URL(u, b); }, {
  createObjectURL(blob) {
    const u = 'blob:tma-test-' + (createdBlobUrls.length + 1);
    createdBlobUrls.push({ url: u, type: blob && blob.type });
    return u;
  },
  revokeObjectURL(u) { revokedBlobUrls.push(u); },
});

const win = {
  location: { pathname: '/tma', search: '?view=home', hash: '' },
  document: doc,
  history: { replaceState: () => {} },
  Telegram: { WebApp: tg },
  FlightDeckTMA: tmaBridge,
  URL: FakeURL,
  URLSearchParams,
  Blob: function (parts, opts) { this.parts = parts; this.type = (opts && opts.type) || ''; },
  Promise, Set, Map, Array, Object, String, Number, Boolean, Math, Date, RegExp, JSON,
  encodeURIComponent, decodeURIComponent, setTimeout, clearTimeout, console,
  addEventListener: () => {},
  fetch: async (url, opts) => {
    const method = (opts && opts.method) || 'GET';
    const headers = (opts && opts.headers) || {};
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    apiCalls.push({ url, method, headers, body });
    if (url.startsWith('/api/matters')) {
      const items = url.includes('archived=all') ? [matterState, archivedMatter] : [matterState];
      return { ok: true, status: 200, json: async () => ({ items }) };
    }
    if (url.startsWith('/api/state') && method === 'GET') {
      return { ok: true, status: 200, json: async () => matterState };
    }
    if (url === '/api/state' && method === 'POST') {
      matterState = Object.assign({}, matterState, body);
      return { ok: true, status: 200, json: async () => ({ status: 'OK', state: matterState }) };
    }
    if (url.startsWith('/api/stage02/files')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          files: [
            { name: 'render.png', bytes: 2048 },
            { name: 'proposal.pdf', bytes: 8192 },
            { name: 'manifest.json', bytes: 512 },
            { name: 'enclosure.step', bytes: 16384 },
          ],
        }),
      };
    }
    if (url.startsWith('/api/stage02/file?')) {
      if (url.includes('&raw=1')) {
        return { ok: true, status: 200, text: async () => '{"ok":true,"rev":"v1.1"}' };
      }
      return { ok: true, status: 200, blob: async () => ({ type: url.includes('.pdf') ? 'application/pdf' : 'image/png' }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  },
};
win.window = win;
win.globalThis = win;
win.self = win;

(async () => {
  const ctx = vm.createContext(win);
  vm.runInContext(appSrc, ctx, { filename: 'flightdeck-tma-app.js' });
  const app = win.FlightDeckTmaApp;
  await new Promise((r) => setTimeout(r, 25));

  // 1. Segmented filter: switch to Archived -> queries ?limit=20&archived=all and renders ARCHIVED badge
  await app.setMatterFilter('archived');
  assert.ok(apiCalls.some((c) => c.url === '/api/matters?limit=20&archived=all'));
  const archivedRows = byId['tma-matters-list'].children;
  assert.strictEqual(archivedRows.length, 1);
  assert.strictEqual(archivedRows[0].dataset.matterId, 'MAT-20261201-009');
  assert.strictEqual(archivedRows[0].dataset.archived, 'true');

  // 2. Switch to pipeline for active matter and verify Lifecycle card + Closeout sheet + P1 waiver
  app.state.activeMatterId = 'MAT-20261231-001';
  app.switchView('pipeline', { silent: true });
  await new Promise((r) => setTimeout(r, 25));
  assert.strictEqual(byId['tma-lifecycle-status-badge'].textContent, 'ACTIVE');
  assert.strictEqual(byId['tma-lifecycle-readiness-count'].textContent, '3/4 Checks Ready');

  // Open closeout sheet -> 4 checks rendered, confirm disabled until P1 waived
  app.openCloseoutSheet('closeout', byId['tma-btn-open-closeout']);
  assert.strictEqual(byId['tma-closeout-sheet'].hidden, false);
  assert.strictEqual(byId['tma-closeout-sheet-body'].querySelectorAll('.tma-check-row').length, 4);
  assert.strictEqual(byId['tma-closeout-confirm'].disabled, true);

  // Waive P1 -> confirm enabled -> submit POST /api/state { archived: true, frozenRelease: true }
  const waiveCb = byId['tma-closeout-waive-p1'];
  assert.ok(waiveCb, 'Expected P1 waiver checkbox');
  waiveCb.checked = true;
  waiveCb.dispatch('change');
  assert.strictEqual(byId['tma-closeout-confirm'].disabled, false);

  await app.submitLifecycleChange();
  const archivePost = apiCalls.find((c) => c.url === '/api/state' && c.method === 'POST' && c.body && c.body.archived === true);
  assert.ok(archivePost, 'Expected POST /api/state with archived: true');
  assert.strictEqual(archivePost.body.frozenRelease, true);
  assert.strictEqual(byId['tma-lifecycle-status-badge'].textContent, 'ARCHIVED');
  assert.strictEqual(byId['tma-btn-open-reopen'].hidden, false);

  // Reopen matter -> POST /api/state { archived: false, frozenRelease: false } -> ACTIVE
  app.openCloseoutSheet('reopen', byId['tma-btn-open-reopen']);
  await app.submitLifecycleChange();
  const reopenPost = apiCalls.find((c) => c.url === '/api/state' && c.method === 'POST' && c.body && c.body.archived === false);
  assert.ok(reopenPost, 'Expected POST /api/state with archived: false');
  assert.strictEqual(reopenPost.body.frozenRelease, false);
  assert.strictEqual(byId['tma-lifecycle-status-badge'].textContent, 'ACTIVE');

  // 3. Deliverable Preview bottom sheet (image, PDF, text &raw=1, binary metadata + Blob revoke + focus restore)
  const triggerRow = byId['tma-deliverables-list'].children[0];
  const blobsBefore = createdBlobUrls.length;
  const revokedBefore = revokedBlobUrls.length;
  await app.openDeliverablePreview('render.png', triggerRow, 2048);
  assert.strictEqual(byId['tma-deliverable-sheet'].hidden, false);
  assert.strictEqual(createdBlobUrls.length - blobsBefore, 1);
  const imgFetch = apiCalls.find((c) => c.url.includes('render.png'));
  assert.strictEqual(imgFetch.headers['X-Telegram-Init-Data'], tg.initData);

  // Switch to PDF -> previous Blob URL revoked, new PDF Blob URL created, external fallback visible
  await app.openDeliverablePreview('proposal.pdf', triggerRow, 8192);
  assert.strictEqual(revokedBlobUrls.length - revokedBefore, 1);
  assert.strictEqual(createdBlobUrls.length - blobsBefore, 2);
  assert.strictEqual(byId['tma-deliverable-sheet-external'].hidden, false);

  // Close sheet -> PDF Blob URL revoked and focus restored to triggering row
  app.closeDeliverablePreview();
  assert.strictEqual(revokedBlobUrls.length - revokedBefore, 2);
  assert.strictEqual(focusedEl, triggerRow);

  // Text file -> fetches &raw=1 and renders monospace <pre>
  await app.openDeliverablePreview('manifest.json', triggerRow, 512);
  const jsonFetch = apiCalls.find((c) => c.url.includes('manifest.json'));
  assert.ok(jsonFetch && jsonFetch.url.includes('&raw=1'), 'Expected &raw=1 for text preview');
  assert.strictEqual(byId['tma-deliverable-sheet-body'].children[0].tagName, 'PRE');
  app.closeDeliverablePreview();

  // Binary CAD file -> renders metadata card without fetching file bytes
  const beforeBinCalls = apiCalls.length;
  await app.openDeliverablePreview('enclosure.step', triggerRow, 16384);
  assert.strictEqual(apiCalls.length, beforeBinCalls);
  assert.strictEqual(byId['tma-deliverable-sheet-body'].children[0].className, 'tma-deliverable-meta-card');
  app.closeDeliverablePreview();

  console.log('OK: closeout sheet, archived filter, and deliverable preview assertions passed');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(ASSETS_DIR / "flightdeck-tma.js"), str(ASSETS_DIR / "flightdeck-tma-app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node closeout/preview test failed:\n{proc.stdout}\n{proc.stderr}"


def test_tma_back_stack_lifo_and_auth_banner_suppression() -> None:
    """Verify LIFO BackButton overlay dismissal and duplicate desktop auth banner suppression on TMA."""
    import shutil

    node_bin = shutil.which("node")
    assert node_bin is not None, "node runtime is required for TMA back stack & auth tests"

    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const corePath = process.argv[1];
const tmaAppPath = process.argv[2];

function makeClassList(el) {
  return {
    add(...cls) {
      const s = new Set((el.className || '').split(/\s+/).filter(Boolean));
      cls.forEach((c) => s.add(c));
      el.className = Array.from(s).join(' ');
    },
    remove(...cls) {
      const s = new Set((el.className || '').split(/\s+/).filter(Boolean));
      cls.forEach((c) => s.delete(c));
      el.className = Array.from(s).join(' ');
    },
    toggle(c, force) {
      const has = this.contains(c);
      const next = force !== undefined ? Boolean(force) : !has;
      if (next) this.add(c); else this.remove(c);
      return next;
    },
    contains(c) {
      return (el.className || '').split(/\s+/).includes(c);
    }
  };
}

function buildDom(includeTmaBanner) {
  const byId = {};
  const docListeners = {};
  const winListeners = {};
  let focusedEl = null;

  function makeEl(tag, id) {
    const el = {
      tagName: String(tag || 'DIV').toUpperCase(),
      id: id || '',
      className: '',
      value: '',
      type: '',
      hidden: false,
      disabled: false,
      dataset: {},
      style: { setProperty() {} },
      attributes: {},
      children: [],
      parentElement: null,
      listeners: {},
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] !== undefined ? this.attributes[k] : null; },
      removeAttribute(k) { delete this.attributes[k]; },
      appendChild(child) {
        if (child.parentElement && child.parentElement.removeChild) child.parentElement.removeChild(child);
        child.parentElement = this;
        this.children.push(child);
        if (child.id) byId[child.id] = child;
        return child;
      },
      insertBefore(child, ref) {
        if (child.parentElement && child.parentElement.removeChild) child.parentElement.removeChild(child);
        child.parentElement = this;
        const idx = ref ? this.children.indexOf(ref) : -1;
        if (idx >= 0) this.children.splice(idx, 0, child);
        else this.children.push(child);
        if (child.id) byId[child.id] = child;
        return child;
      },
      removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx >= 0) this.children.splice(idx, 1);
        if (child) child.parentElement = null;
        return child;
      },
      contains(node) {
        if (node === this) return true;
        return this.children.some((c) => c.contains && c.contains(node));
      },
      addEventListener(evt, fn) {
        if (!this.listeners[evt]) this.listeners[evt] = [];
        this.listeners[evt].push(fn);
      },
      removeEventListener(evt, fn) {
        if (!this.listeners[evt]) return;
        this.listeners[evt] = this.listeners[evt].filter((f) => f !== fn);
      },
      dispatch(evt, extra) {
        const list = (this.listeners[evt] || []).slice();
        const ev = Object.assign({ target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }, extra || {});
        list.forEach((fn) => fn.call(this, ev));
      },
      click() { this.dispatch('click'); },
      focus() { focusedEl = this; },
      querySelector(sel) { return findAll(this, sel)[0] || null; },
      querySelectorAll(sel) { return findAll(this, sel); },
      closest() { return null; }
    };
    el.classList = makeClassList(el);
    let _text = '';
    Object.defineProperty(el, 'textContent', {
      configurable: true,
      get() { return _text; },
      set(v) { _text = String(v == null ? '' : v); this.children = []; }
    });
    if (id) byId[id] = el;
    return el;
  }

  function matches(el, sel) {
    if (!el) return false;
    if (sel.startsWith('#')) return el.id === sel.slice(1);
    if (sel.startsWith('.')) return el.classList.contains(sel.slice(1));
    if (sel.includes('[')) {
      const m = sel.match(/\[([a-z0-9-]+)(?:=["']?([^"'\]]+)["']?)?\]/i);
      if (m) {
        const attrVal = el.attributes[m[1]];
        if (m[2] !== undefined) return String(attrVal) === m[2];
        return attrVal !== undefined;
      }
    }
    return el.tagName === sel.toUpperCase();
  }

  function findAll(root, sel) {
    const out = [];
    (function walk(node) {
      if (!node || !node.children) return;
      for (const c of node.children) {
        if (matches(c, sel)) out.push(c);
        walk(c);
      }
    })(root);
    return out;
  }

  const body = makeEl('body');
  const mainEl = makeEl('main', 'main-content');
  body.appendChild(mainEl);
  if (includeTmaBanner) {
    body.dataset.tmaApp = 'true';
    const authBanner = makeEl('div', 'tma-auth-banner');
    authBanner.hidden = true;
    authBanner.appendChild(makeEl('strong', 'tma-auth-banner-title'));
    authBanner.appendChild(makeEl('span', 'tma-auth-banner-text'));
    authBanner.appendChild(makeEl('button', 'tma-btn-auth-reopen'));
    authBanner.appendChild(makeEl('button', 'tma-btn-auth-token'));
    authBanner.appendChild(makeEl('button', 'tma-btn-auth-dismiss'));
    mainEl.appendChild(authBanner);
  }
  [
    'tma-view-home', 'tma-view-pipeline', 'tma-view-intake', 'tma-view-status',
    'tma-matters-list', 'tma-matters-count', 'tma-pipeline-matter-select',
    'tma-pipeline-matter-title', 'tma-pipeline-entity-badge', 'tma-pipeline-iso-badge',
    'tma-stage-stepper', 'tma-stage-action-title', 'tma-btn-run-stage-action',
    'tma-btn-prev-stage', 'tma-btn-next-stage', 'tma-stage-action-notes',
    'tma-deliverables-list', 'tma-site-photos-list', 'tma-photo-count-text',
    'tma-photo-count-badge', 'tma-stage02c-photo-warning', 'tma-toast',
    'tma-conflict-banner', 'tma-conflict-banner-text', 'tma-diag-conflict-row',
    'tma-diag-conflict', 'tma-btn-status-review-conflict', 'tma-diag-queue',
    'tma-diag-api', 'tma-diag-auth', 'tma-diag-telegram', 'tma-troubleshoot-card',
    'tma-btn-toggle-help', 'tma-mode-pill', 'tma-mode-pill-text', 'tma-preview-banner',
    'tma-intake-title', 'tma-intake-scope', 'tma-entity-grid', 'tma-intake-iso-badge',
    'tma-btn-toggle-isolation', 'tma-btn-sync-queue'
  ].forEach((id) => {
    const el = makeEl('div', id);
    if (id.includes('banner') || id === 'tma-toast') el.hidden = true;
    mainEl.appendChild(el);
  });

  const previewModal = makeEl('div', 'tma-photo-preview-modal');
  previewModal.hidden = true;
  previewModal.appendChild(makeEl('h2', 'tma-photo-preview-title'));
  previewModal.appendChild(makeEl('span', 'tma-photo-preview-meta'));
  previewModal.appendChild(makeEl('img', 'tma-photo-preview-img'));
  previewModal.appendChild(makeEl('button', 'tma-photo-preview-close'));
  previewModal.appendChild(makeEl('button', 'tma-photo-preview-done'));
  previewModal.appendChild(makeEl('button', 'tma-photo-preview-prev'));
  previewModal.appendChild(makeEl('button', 'tma-photo-preview-next'));
  previewModal.appendChild(makeEl('span', 'tma-photo-preview-counter'));
  previewModal.appendChild(makeEl('button', 'tma-photo-preview-delete'));
  body.appendChild(previewModal);

  const doc = {
    readyState: 'complete',
    body,
    documentElement: { dataset: {}, style: { setProperty() {} }, classList: makeClassList({ className: '' }) },
    get activeElement() { return focusedEl; },
    getElementById(id) {
      if (byId[id]) {
        if (body.contains(byId[id]) || byId[id] === body) return byId[id];
      }
      return findAll(body, '#' + id)[0] || null;
    },
    createElement(tag) { return makeEl(tag); },
    createElementNS(_ns, tag) { return makeEl(tag); },
    querySelector(sel) { return findAll(body, sel)[0] || null; },
    querySelectorAll(sel) { return findAll(body, sel); },
    addEventListener(evt, fn) {
      if (!docListeners[evt]) docListeners[evt] = [];
      docListeners[evt].push(fn);
    },
    removeEventListener(evt, fn) {
      if (!docListeners[evt]) return;
      docListeners[evt] = docListeners[evt].filter((f) => f !== fn);
    },
    dispatchKeydown(key) {
      const list = (docListeners.keydown || []).slice();
      const ev = { key, preventDefault() {}, stopPropagation() {} };
      list.forEach((fn) => fn(ev));
    }
  };

  return { body, doc, byId, winListeners, getFocused: () => focusedEl };
}

async function runTests() {
  // === Part 1: TMA LIFO BackButton stack + auth banner suppression ===
  const dom = buildDom(true);
  const storage = {};
  const sessionStore = {};
  const backButtonEvents = [];
  let backClickCb = null;
  let backVisible = false;
  let nextApiStatus = 200;

  const tg = {
    initData: 'user=%7B%22id%22%3A777%7D&hash=abc',
    platform: 'ios',
    colorScheme: 'dark',
    ready() {},
    expand() {},
    onEvent() {},
    close() {},
    BackButton: {
      show() { backVisible = true; backButtonEvents.push('show'); },
      hide() { backVisible = false; backButtonEvents.push('hide'); },
      onClick(fn) { backClickCb = fn; }
    },
    MainButton: { setText() {}, show() {}, hide() {}, onClick() {}, showProgress() {}, hideProgress() {} },
    HapticFeedback: { impactOccurred() {} }
  };

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    Promise,
    JSON,
    Math,
    Date,
    Object,
    Array,
    Number,
    String,
    Boolean,
    document: dom.doc,
    navigator: { onLine: true },
    location: { pathname: '/tma.html', search: '', hash: '', hostname: 'localhost', href: 'http://localhost/tma.html', reload() {} },
    history: { replaceState() {} },
    localStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
      setItem(k, v) { storage[k] = String(v); },
      removeItem(k) { delete storage[k]; },
      key(i) { return Object.keys(storage)[i] || null; },
      get length() { return Object.keys(storage).length; }
    },
    sessionStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(sessionStore, k) ? sessionStore[k] : null; },
      setItem(k, v) { sessionStore[k] = String(v); },
      removeItem(k) { delete sessionStore[k]; }
    },
    Telegram: { WebApp: tg },
    addEventListener(evt, fn) {
      if (!dom.winListeners[evt]) dom.winListeners[evt] = [];
      dom.winListeners[evt].push(fn);
    },
    removeEventListener() {},
    dispatchEvent() {},
    CustomEvent: function (name, detail) { return { type: name, detail }; },
    fetch(url) {
      if (nextApiStatus === 401) {
        return Promise.resolve({
          ok: false,
          status: 401,
          headers: { get: () => 'application/json' },
          json: () => Promise.resolve({ code: 'TELEGRAM_INIT_DATA_EXPIRED', error: 'TELEGRAM_INIT_DATA_EXPIRED', message: 'Telegram session expired. Reopen FlightDeck from Telegram.' }),
          text: () => Promise.resolve(JSON.stringify({ code: 'TELEGRAM_INIT_DATA_EXPIRED', error: 'TELEGRAM_INIT_DATA_EXPIRED', message: 'Telegram session expired. Reopen FlightDeck from Telegram.' }))
        });
      }
      if (nextApiStatus === 403) {
        return Promise.resolve({
          ok: false,
          status: 403,
          headers: { get: () => 'application/json' },
          json: () => Promise.resolve({ error: 'FORBIDDEN', message: 'Telegram account is not authorized.' }),
          text: () => Promise.resolve(JSON.stringify({ error: 'FORBIDDEN', message: 'Telegram account is not authorized.' }))
        });
      }
      if (String(url).startsWith('/api/matters')) {
        return Promise.resolve({
          ok: true, status: 200, headers: { get: () => 'application/json' },
          json: () => Promise.resolve([{ matter_id: 'MAT-20261231-001', entity: 'SpatialOps', selectedStage: '00', updated_at: '2026-12-31T01:00:00Z' }]),
          text: () => Promise.resolve(JSON.stringify([{ matter_id: 'MAT-20261231-001', entity: 'SpatialOps', selectedStage: '00', updated_at: '2026-12-31T01:00:00Z' }]))
        });
      }
      return Promise.resolve({
        ok: true, status: 200, headers: { get: () => 'application/json' },
        json: () => Promise.resolve({ matter_id: 'MAT-20261231-001', files: [{ name: 'site_01.jpg', bytes: 1024 }] }),
        text: () => Promise.resolve(JSON.stringify({ matter_id: 'MAT-20261231-001', files: [{ name: 'site_01.jpg', bytes: 1024 }] }))
      });
    }
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.self = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(corePath, 'utf8'), sandbox, { filename: 'flightdeck-core.js' });
  vm.runInContext(fs.readFileSync(tmaAppPath, 'utf8'), sandbox, { filename: 'flightdeck-tma-app.js' });
  await new Promise((r) => setTimeout(r, 30));

  const app = sandbox.FlightDeckTmaApp;
  assert.ok(typeof backClickCb === 'function', 'tg.BackButton.onClick must be wired');
  assert.strictEqual(app.state.view, 'home');
  assert.strictEqual(backVisible, false, 'BackButton should be hidden on home with no open overlays');

  // 1. Opening a shared modal while on home shows BackButton; firing BackButton closes modal & hides BackButton without changing view
  const homeTrigger = dom.doc.createElement('button');
  sandbox.openOfflineQueueDrawer({ triggerEl: homeTrigger });
  assert.ok(dom.doc.getElementById('fd-offline-queue-drawer'), 'Offline queue drawer should mount');
  assert.strictEqual(backVisible, true, 'BackButton must show on home when shared modal is open');
  assert.strictEqual(app.hasOpenOverlay(), true);

  backClickCb();
  assert.strictEqual(dom.doc.getElementById('fd-offline-queue-drawer'), null, 'BackButton must close offline queue drawer');
  assert.strictEqual(app.state.view, 'home', 'state.view must stay home');
  assert.strictEqual(app.hasOpenOverlay(), false);
  assert.strictEqual(backVisible, false, 'BackButton must hide on home after modal closes');

  // 2. Navigate home -> pipeline, test nested LIFO overlays (#fd-offline-queue-drawer -> #fd-conflict-modal)
  app.switchView('pipeline');
  assert.strictEqual(app.state.view, 'pipeline');
  assert.deepStrictEqual(Array.from(app.state.viewHistory), ['home']);
  assert.strictEqual(backVisible, true);

  sandbox.openOfflineQueueDrawer({ triggerEl: homeTrigger });
  sandbox.openConflictResolutionModal({ matterId: 'MAT-20261231-001', triggerEl: homeTrigger });
  assert.ok(dom.doc.getElementById('fd-offline-queue-drawer'));
  assert.ok(dom.doc.getElementById('fd-conflict-modal'));

  // First Back tap closes topmost (#fd-conflict-modal) only
  backClickCb();
  assert.strictEqual(dom.doc.getElementById('fd-conflict-modal'), null, 'First Back must close conflict modal');
  assert.ok(dom.doc.getElementById('fd-offline-queue-drawer'), 'Offline queue drawer must remain open after first Back');
  assert.strictEqual(app.state.view, 'pipeline');
  assert.deepStrictEqual(Array.from(app.state.viewHistory), ['home']);

  // Second Back tap closes #fd-offline-queue-drawer only
  backClickCb();
  assert.strictEqual(dom.doc.getElementById('fd-offline-queue-drawer'), null, 'Second Back must close offline queue drawer');
  assert.strictEqual(app.state.view, 'pipeline');
  assert.deepStrictEqual(Array.from(app.state.viewHistory), ['home']);

  // 3. Closing via Close button, backdrop click, and Escape removes stack entry so next Back navigates views
  sandbox.openOfflineQueueDrawer({ triggerEl: homeTrigger });
  const closeBtn = dom.doc.getElementById('fd-offline-queue-drawer').querySelector('.fd-modal-close');
  closeBtn.click();
  assert.strictEqual(app.hasOpenOverlay(), false, 'Close button must remove overlay from back stack');

  sandbox.openConflictResolutionModal({ matterId: 'MAT-20261231-001', triggerEl: homeTrigger });
  const conflictOverlay = dom.doc.getElementById('fd-conflict-modal');
  conflictOverlay.dispatch('click', { target: conflictOverlay });
  assert.strictEqual(app.hasOpenOverlay(), false, 'Backdrop click must remove overlay from back stack');

  sandbox.openOfflineQueueDrawer({ triggerEl: homeTrigger });
  dom.doc.dispatchKeydown('Escape');
  assert.strictEqual(app.hasOpenOverlay(), false, 'Escape key must remove overlay from back stack');

  // Now BackButton pops viewHistory and returns to home
  backClickCb();
  assert.strictEqual(app.state.view, 'home', 'BackButton with no overlays must navigate to home');
  assert.deepStrictEqual(Array.from(app.state.viewHistory), []);
  await new Promise((r) => setTimeout(r, 20));

  // 4. Expired Telegram session (HTTP 401 TELEGRAM_INIT_DATA_EXPIRED) & HTTP 403 on TMA:
  //    shows #tma-auth-banner, clears credentials, and does NOT mount/show #flightdeck-auth-banner
  sandbox.setAuthToken('stale-api-token-123');
  assert.strictEqual(sandbox.getAuthToken(), 'stale-api-token-123');
  nextApiStatus = 401;
  await app.loadMatters();
  assert.strictEqual(sandbox.getAuthToken(), '', '401 must still clearAuthCredentials()');
  assert.strictEqual(dom.byId['tma-auth-banner'].hidden, false, '#tma-auth-banner must unhide on 401');
  const deskBanner401 = dom.doc.getElementById('flightdeck-auth-banner');
  assert.ok(!deskBanner401 || deskBanner401.hidden === true, '#flightdeck-auth-banner must remain unmounted or hidden on TMA 401');

  nextApiStatus = 403;
  await app.loadMatters();
  assert.strictEqual(dom.byId['tma-auth-banner'].hidden, false, '#tma-auth-banner must stay visible on 403');
  const deskBanner403 = dom.doc.getElementById('flightdeck-auth-banner');
  assert.ok(!deskBanner403 || deskBanner403.hidden === true, '#flightdeck-auth-banner must remain unmounted or hidden on TMA 403');

  // 5. Clicking #tma-btn-auth-token opens #fd-auth-signin-drawer and focuses #fd-auth-token-input
  dom.byId['tma-btn-auth-token'].click();
  const signinDrawer = dom.doc.getElementById('fd-auth-signin-drawer');
  const tokenInput = dom.doc.getElementById('fd-auth-token-input');
  const deskBannerAfterDrawer = dom.doc.getElementById('flightdeck-auth-banner');
  assert.ok(signinDrawer && signinDrawer.hidden === false, '#fd-auth-signin-drawer must open on #tma-btn-auth-token click');
  assert.strictEqual(dom.getFocused(), tokenInput, '#fd-auth-token-input must receive focus');
  assert.ok(!deskBannerAfterDrawer || deskBannerAfterDrawer.hidden === true, '#flightdeck-auth-banner must stay hidden on TMA');

  // === Part 2: Desktop page (no #tma-auth-banner) still mounts and shows #flightdeck-auth-banner ===
  const deskDom = buildDom(false);
  const deskSandbox = {
    console, setTimeout, clearTimeout, URLSearchParams, Promise, JSON, Math, Date, Object, Array, Number, String, Boolean,
    document: deskDom.doc,
    navigator: { onLine: true },
    location: { pathname: '/', search: '', hash: '', hostname: 'localhost', href: 'http://localhost/' },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {}, key: () => null, length: 0 },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() {},
    fetch: () => Promise.resolve({
      ok: false, status: 401, headers: { get: () => 'application/json' },
      json: () => Promise.resolve({ error: 'UNAUTHORIZED', message: 'Sign in required' }),
      text: () => Promise.resolve(JSON.stringify({ error: 'UNAUTHORIZED', message: 'Sign in required' }))
    })
  };
  deskSandbox.window = deskSandbox;
  deskSandbox.globalThis = deskSandbox;
  deskSandbox.self = deskSandbox;
  vm.createContext(deskSandbox);
  vm.runInContext(fs.readFileSync(corePath, 'utf8'), deskSandbox, { filename: 'flightdeck-core.js' });
  await deskSandbox.apiFetch('/api/matters');
  const desktopBanner = deskDom.doc.getElementById('flightdeck-auth-banner');
  assert.ok(desktopBanner && desktopBanner.hidden === false, 'Desktop page must still mount and show #flightdeck-auth-banner on 401');

  console.log('OK: TMA back stack LIFO and auth banner suppression passed');
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(ASSETS_DIR / "flightdeck-core.js"), str(ASSETS_DIR / "flightdeck-tma-app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node TMA back stack/auth test failed:\n{proc.stdout}\n{proc.stderr}"


def test_tma_closeout_controls_css_and_empty_matter_lifecycle_guard() -> None:
    """Verify TMA checkbox token overrides, disabled modal buttons, fallback markup, and empty-matter lifecycle guard."""
    import shutil

    tma_css = (ASSETS_DIR / "flightdeck-tma.css").read_text(encoding="utf-8")
    tma_html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")

    # 1. Scoped TMA checkbox pseudo-element overrides using theme tokens + 44px touch target + focus/disabled
    assert re.search(
        r'body\[data-tma-app="true"\]\s+input\[type="checkbox"\]\s*\{[^}]*min-width:\s*var\(--tma-touch\)[^}]*min-height:\s*var\(--tma-touch\)',
        tma_css,
        re.S,
    ), "TMA checkbox must preserve 44px --tma-touch target"
    assert re.search(
        r'body\[data-tma-app="true"\]\s+input\[type="checkbox"\]::before\s*\{[^}]*border:[^;]*var\(--tma-border-control\)[^}]*background-color:\s*var\(--tma-surface\)',
        tma_css,
        re.S,
    ), "TMA unchecked checkbox ::before must use --tma-border-control and --tma-surface"
    assert re.search(
        r'body\[data-tma-app="true"\]\s+input\[type="checkbox"\]:checked::before\s*\{[^}]*background-color:\s*var\(--tma-accent\)[^}]*border-color:\s*var\(--tma-accent\)',
        tma_css,
        re.S,
    ), "TMA checked checkbox ::before must use --tma-accent"
    assert re.search(
        r'body\[data-tma-app="true"\]\s+input\[type="checkbox"\]:checked::after\s*\{[^}]*var\(--tma-accent-text\)',
        tma_css,
        re.S,
    ), "TMA checked checkbox ::after checkmark must use --tma-accent-text"
    assert re.search(
        r'body\[data-tma-app="true"\]\s+input\[type="checkbox"\]:focus-visible::before\s*\{[^}]*outline:[^;]*var\(--tma-accent\)',
        tma_css,
        re.S,
    ), "TMA checkbox must define visible :focus-visible ring"
    assert re.search(
        r'body\[data-tma-app="true"\]\s+input\[type="checkbox"\]:disabled\s*\{[^}]*opacity:\s*0\.52[^}]*cursor:\s*not-allowed',
        tma_css,
        re.S,
    ), "TMA checkbox must define :disabled opacity and cursor"

    # 2. Disabled modal button rules match .tma-btn:disabled
    assert re.search(
        r'body\[data-tma-app="true"\]\s+\.fd-modal-cancel:disabled,\s*body\[data-tma-app="true"\]\s+\.fd-modal-confirm:disabled\s*\{[^}]*opacity:\s*0\.52[^}]*cursor:\s*not-allowed',
        tma_css,
        re.S,
    ), "TMA modal cancel/confirm buttons must style :disabled with opacity: 0.52 and cursor: not-allowed"

    # 3. Fallback HTML in #tma-lifecycle-card uses neutral badges and disabled closeout button
    card_match = re.search(r'<div\s+id="tma-lifecycle-card"[^>]*>(.*?)</div>\s*</section>', tma_html, re.S)
    assert card_match, "Could not locate #tma-lifecycle-card in tma.html"
    card_html = card_match.group(1)
    assert 'id="tma-lifecycle-status-badge" class="tma-badge">NONE</span>' in card_html
    assert 'id="tma-lifecycle-boundary-badge" class="tma-badge">NO MATTER</span>' in card_html
    assert 'id="tma-lifecycle-readiness-count" class="tma-mono tma-muted">0/4 Checks Ready</span>' in card_html
    assert re.search(r'<button\s+id="tma-btn-open-closeout"[^>]*\bdisabled\b', card_html), (
        "#tma-btn-open-closeout must be disabled in empty fallback HTML"
    )

    # 4. Runtime empty-matter guard & unwaived P1 disabled check in Node VM
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const appSrc = fs.readFileSync(process.argv[1], 'utf8');

const byId = {};
function makeEl(tag, id) {
  const listeners = {};
  const attrs = {};
  let _text = '';
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    className: '',
    hidden: false,
    disabled: false,
    checked: false,
    type: '',
    value: '',
    dataset: {},
    children: [],
    style: { setProperty() {} },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    get textContent() { return _text; },
    set textContent(v) { _text = String(v == null ? '' : v); if (_text === '') this.children = []; },
    appendChild(child) { this.children.push(child); if (child && child.id) byId[child.id] = child; return child; },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    dispatch(ev, payload) { (listeners[ev] || []).forEach((fn) => fn(payload || { target: el, preventDefault() {}, stopPropagation() {} })); },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] !== undefined ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    focus() {},
  };
  if (id) byId[id] = el;
  return el;
}

[
  ['section', 'tma-view-home'],
  ['section', 'tma-view-pipeline'],
  ['section', 'tma-view-intake'],
  ['section', 'tma-view-status'],
  ['div', 'tma-lifecycle-card'],
  ['span', 'tma-lifecycle-status-badge'],
  ['span', 'tma-lifecycle-boundary-badge'],
  ['span', 'tma-lifecycle-readiness-count'],
  ['button', 'tma-btn-open-closeout'],
  ['button', 'tma-btn-open-reopen'],
  ['div', 'tma-closeout-sheet'],
  ['h2', 'tma-closeout-sheet-title'],
  ['span', 'tma-closeout-sheet-meta'],
  ['div', 'tma-closeout-sheet-body'],
  ['button', 'tma-closeout-sheet-close'],
  ['button', 'tma-closeout-cancel'],
  ['button', 'tma-closeout-confirm'],
  ['div', 'tma-toast'],
].forEach(([tag, id]) => makeEl(tag, id));

const doc = {
  readyState: 'complete',
  documentElement: makeEl('html'),
  body: Object.assign(makeEl('body'), { getAttribute: (k) => (k === 'data-tma-app' ? 'true' : null) }),
  getElementById: (id) => byId[id] || null,
  createElement: (tag) => makeEl(tag),
  querySelectorAll: () => [],
  querySelector: () => null,
  addEventListener: () => {},
};

const win = {
  location: { pathname: '/tma.html', search: '', hash: '' },
  document: doc,
  history: { replaceState() {} },
  URLSearchParams,
  Promise, Set, Map, Array, Object, String, Number, Boolean, Math, Date, RegExp, JSON,
  encodeURIComponent, decodeURIComponent, setTimeout, clearTimeout, console,
  addEventListener: () => {},
  fetch: async () => ({ ok: true, status: 200, json: async () => ({ items: [] }) }),
};
win.window = win;
win.globalThis = win;
win.self = win;

const ctx = vm.createContext(win);
vm.runInContext(appSrc, ctx, { filename: 'flightdeck-tma-app.js' });
const app = win.FlightDeckTmaApp;

// Empty-matter guards on computeTmaLifecycleState & computeTmaCloseoutReadiness
for (const emptyInput of [null, undefined, {}, { matter_id: '' }, { matter_id: '   ' }, { matter_id: 'MAT-20261231-001', empty: true }]) {
  assert.strictEqual(app.computeTmaLifecycleState(emptyInput), 'NONE');
  const r = app.computeTmaCloseoutReadiness(emptyInput);
  assert.strictEqual(r.readyCount, 0);
  assert.strictEqual(r.totalCount, 4);
  assert.strictEqual(r.p1Open, 0);
  assert.strictEqual(r.boundaryLabel, 'NO MATTER');
  assert.strictEqual(r.items.every((it) => it.ready === false && it.statusText === 'No matter'), true);
}

// Empty workspace renderLifecycleCard renders neutral .tma-badge and disables #tma-btn-open-closeout
app.state.activeMatterId = '';
app.state.activeMatter = null;
app.renderLifecycleCard();
assert.strictEqual(byId['tma-lifecycle-status-badge'].textContent, 'NONE');
assert.strictEqual(byId['tma-lifecycle-status-badge'].className, 'tma-badge');
assert.strictEqual(byId['tma-lifecycle-boundary-badge'].textContent, 'NO MATTER');
assert.strictEqual(byId['tma-lifecycle-boundary-badge'].className, 'tma-badge');
assert.strictEqual(byId['tma-lifecycle-readiness-count'].textContent, '0/4 Checks Ready');
assert.strictEqual(byId['tma-btn-open-closeout'].disabled, true);
assert.strictEqual(byId['tma-btn-open-reopen'].hidden, true);

// Active matter with open P1 keeps #tma-closeout-confirm disabled until waived
app.state.activeMatterId = 'MAT-20261231-041';
app.state.activeMatter = {
  matter_id: 'MAT-20261231-041',
  isolated: true,
  archived: false,
  gates: { '00': 'LOCKED', '01': 'CLEARED', '03-m1': 'APPROVED', '02': 'CLEARED', '02c': 'CLEARED', '03-m2': 'CLEARED', '04': 'PENDING' },
  triage: [{ id: 'P1-1', priority: 'P1', status: 'OPEN' }],
};
app.renderLifecycleCard();
assert.strictEqual(byId['tma-lifecycle-status-badge'].textContent, 'ACTIVE');
assert.strictEqual(byId['tma-lifecycle-status-badge'].className, 'tma-badge tma-badge-ok');
assert.strictEqual(byId['tma-lifecycle-boundary-badge'].textContent, 'CLIENT-ISOLATED');
assert.strictEqual(byId['tma-lifecycle-boundary-badge'].className, 'tma-badge tma-badge-isolated');
assert.strictEqual(byId['tma-lifecycle-readiness-count'].textContent, '2/4 Checks Ready');
assert.strictEqual(byId['tma-btn-open-closeout'].disabled, false);

app.openCloseoutSheet('closeout', byId['tma-btn-open-closeout']);
assert.strictEqual(byId['tma-closeout-confirm'].disabled, true);
const cb = byId['tma-closeout-waive-p1'];
assert.ok(cb, 'Expected #tma-closeout-waive-p1 checkbox');
cb.checked = true;
cb.dispatch('change');
assert.strictEqual(byId['tma-closeout-confirm'].disabled, false);

console.log('OK: TMA closeout controls & empty-matter guard passed');
"""
    proc = subprocess.run(
        [node_bin, "-e", script, str(ASSETS_DIR / "flightdeck-tma-app.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node TMA empty-matter guard test failed:\n{proc.stdout}\n{proc.stderr}"
