"""End-to-end tests for TMA mobile site photo capture, client-side compression, Zero Trust auth, and Stage 02c QA gate."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import shutil
import struct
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


def _start_test_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[ThreadingHTTPServer, str, Path]:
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
    return server, f"http://127.0.0.1:{port}", data_dir


def _write_oversized_bmp(target: Path, width: int = 2200, height: int = 1700) -> int:
    """Create a valid uncompressed 24-bit BMP larger than 10 MiB for client-side canvas compression tests."""
    row_stride = (width * 3 + 3) & ~3
    pixel_bytes = row_stride * height
    file_size = 54 + pixel_bytes
    header = struct.pack(
        "<2sIHHI",
        b"BM",
        file_size,
        0,
        0,
        54,
    ) + struct.pack(
        "<IiiHHIIiiII",
        40,
        width,
        height,
        1,
        24,
        0,
        pixel_bytes,
        2835,
        2835,
        0,
        0,
    )
    # Construct a striped dark-cyan technical pattern so the thumbnail looks clear and distinct
    row_a = (b"\x40\x26\x13" * (width // 2)) + (b"\x99\x77\x1a" * (width - width // 2))
    row_a = row_a.ljust(row_stride, b"\x00")
    row_b = (b"\x22\x1b\x10" * width).ljust(row_stride, b"\x00")
    with target.open("wb") as fh:
        fh.write(header)
        for y in range(height):
            fh.write(row_a if (y // 80) % 2 == 0 else row_b)
    return target.stat().st_size


def _minimal_valid_jpeg_bytes() -> bytes:
    """Return a minimal valid JPEG header/payload passing _has_valid_image_magic_bytes."""
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xdb\x00C\x00" + b"\x08" * 64 + b"\xff\xd9"
    )


def test_tma_html_and_js_expose_site_photo_capture_contract() -> None:
    html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")
    js = (ASSETS_DIR / "flightdeck-tma-app.js").read_text(encoding="utf-8")

    assert 'id="tma-site-photos-card"' in html
    assert 'id="tma-photo-count-badge"' in html
    assert 'id="tma-site-photos-list"' in html
    assert 'id="tma-photo-input"' in html
    assert 'accept="image/*"' in html
    assert "multiple" in html
    assert 'capture="environment"' not in html
    assert 'id="tma-btn-capture-photo"' in html
    assert "Capture or Upload Photo" in html
    assert 'id="tma-stage02c-photo-warning"' in html

    # All API calls in TMA must go through tmaApiFetch (zero unauthenticated fetch('/api/...'))
    direct_fetch_re = re.compile(r"(?<![A-Za-z0-9_])fetch\(\s*['\"]/api/")
    assert not direct_fetch_re.findall(js)
    assert "tmaApiFetch('/api/stage02/save'" in js


def test_stage02_save_fails_closed_for_unauth_and_cross_tenant_and_unblocks_stage02c(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import db
    import doc_helpers

    bot_token = "987654:TEST-PHOTO-GATE-BOT"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")

    server, base_url, _ = _start_test_server(monkeypatch, tmp_path)
    now = int(time.time())
    valid_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "Tech", "username": "fieldtech"}),
            "auth_date": str(now),
        },
    )

    try:
        mid = "MAT-20261227-001"
        other_mid = "MAT-20261227-002"
        tg_tenant = "spatialops-internal"
        db.upsert_subscription(tg_tenant, "fieldit_pro", status="active", provisioned=True)
        db.create_matter(tg_tenant, mid, entity="FieldIT-WhiteLabel", isolated=True)
        db.update_state(
            tg_tenant,
            {
                "matter_id": mid,
                "nickname": "FieldIT Site Retrofit",
                "revision": "v2.0",
                "gates": {"00": "LOCKED", "01": "LOCKED", "02": "REVISED_v2.0", "03-m1": "APPROVED"},
            },
            allow_quote_approval=True,
        )
        doc_helpers.put_matter_text(mid, "spec.md", "# FieldIT Retrofit\n- Verified panel", tenant_id=tg_tenant)

        # Create a matter in a different tenant to verify cross-tenant isolation
        db.create_matter("other-tenant", other_mid, entity="FieldIT-WhiteLabel", isolated=True)
        db.update_state(
            "other-tenant",
            {"matter_id": other_mid, "gates": {"03-m1": "APPROVED"}},
            allow_quote_approval=True,
        )

        jpg_b64 = "data:image/jpeg;base64," + base64.b64encode(_minimal_valid_jpeg_bytes()).decode("ascii")

        # 1. Unauthenticated POST /api/stage02/save fails closed (401/403)
        unauth_req = urllib.request.Request(
            f"{base_url}/api/stage02/save",
            data=json.dumps({"matter_id": mid, "name": "site-panel-01.jpg", "base64_data": jpg_b64}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_unauth:
            urllib.request.urlopen(unauth_req, timeout=5)
        assert exc_unauth.value.code in (401, 403)

        # 2. Cross-tenant matter_id fails closed at POST /api/stage02/save
        cross_req = urllib.request.Request(
            f"{base_url}/api/stage02/save",
            data=json.dumps({"matter_id": other_mid, "name": "site-panel-01.jpg", "base64_data": jpg_b64}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": valid_init,
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_cross:
            urllib.request.urlopen(cross_req, timeout=5)
        assert exc_cross.value.code in (403, 404)

        # 3. Before photo upload, Stage 02c compile blocks with REFERENCE_PHOTO_REQUIRED
        compile_req_before = urllib.request.Request(
            f"{base_url}/api/stage02c/compile",
            data=json.dumps({"matter_id": mid, "require_reference_photo": True, "async": False}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": valid_init,
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_before:
            urllib.request.urlopen(compile_req_before, timeout=10)
        before_body = json.loads(exc_before.value.read().decode("utf-8"))
        assert any("REFERENCE_PHOTO_REQUIRED" in str(i) for i in before_body.get("issues", []))

        # 4. Authenticated upload via POST /api/stage02/save succeeds with HTTP 200
        save_req = urllib.request.Request(
            f"{base_url}/api/stage02/save",
            data=json.dumps({"matter_id": mid, "name": "site-panel-01.jpg", "base64_data": jpg_b64}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": valid_init,
            },
            method="POST",
        )
        with urllib.request.urlopen(save_req, timeout=5) as resp:
            assert resp.status == 200
            save_data = json.loads(resp.read().decode("utf-8"))
            assert save_data["saved"] == "site-panel-01.jpg"
            assert any(f["name"] == "site-panel-01.jpg" for f in save_data["files"])

        # 5. After photo upload, Stage 02c compile clears REFERENCE_PHOTO_REQUIRED
        # Stub subprocess.run for typst so test does not require typst binary in CI/sandbox
        def _fake_typst_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%%EOF\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(subprocess, "run", _fake_typst_run)
        compile_req_after = urllib.request.Request(
            f"{base_url}/api/stage02c/compile",
            data=json.dumps({"matter_id": mid, "require_reference_photo": True, "async": False}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": valid_init,
            },
            method="POST",
        )
        with urllib.request.urlopen(compile_req_after, timeout=10) as resp:
            assert resp.status == 200
            after_body = json.loads(resp.read().decode("utf-8"))
        assert after_body.get("status") == "PASS"
        assert not any(
            "REFERENCE_PHOTO_REQUIRED" in str(i) for i in after_body.get("issues", [])
        ), f"REFERENCE_PHOTO_REQUIRED should be cleared after photo upload: {after_body}"
    finally:
        server.shutdown()
        server.server_close()


def test_playwright_mobile_tma_photo_capture_resizes_oversized_image_and_updates_ui(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    import db
    import doc_helpers

    bot_token = "987654:PLAYWRIGHT-PHOTO-TOKEN"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535")

    server, base_url, _ = _start_test_server(monkeypatch, tmp_path)
    mid = "MAT-20261227-001"
    now = int(time.time())
    signed_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "FieldTech", "username": "fieldtech"}),
            "auth_date": str(now),
        },
    )

    # Create a >10 MiB valid image to verify client-side canvas resize & compression
    oversized_img = tmp_path / "site-panel-01.bmp"
    orig_size = _write_oversized_bmp(oversized_img)
    assert orig_size > 10 * 1024 * 1024

    try:
        db.upsert_subscription("internal", "fieldit_pro", status="active", provisioned=True)
        db.create_matter("internal", mid, entity="FieldIT-WhiteLabel", isolated=True)
        db.update_state(
            "internal",
            {
                "matter_id": mid,
                "nickname": "FieldIT Site Retrofit",
                "revision": "v2.0",
                "selectedStage": "02c",
                "gates": {
                    "00": "LOCKED",
                    "01": "LOCKED",
                    "02": "REVISED_v2.0",
                    "03-m1": "APPROVED",
                },
            },
            allow_quote_approval=True,
        )
        doc_helpers.put_matter_text(mid, "spec.md", "# FieldIT Site Retrofit\n", tenant_id="internal")

        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                mob_ctx = browser.new_context(viewport={"width": 390, "height": 844})
                page = mob_ctx.new_page()
                page_errors: list[str] = []
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.route(
                    "**/assets/vendor/telegram-web-app.js",
                    lambda route: route.fulfill(status=200, content_type="application/javascript", body="/* mocked */"),
                )
                page.add_init_script(f"""
                    window.Telegram = {{
                      WebApp: {{
                        initData: {json.dumps(signed_init)},
                        initDataUnsafe: {{ user: {{ id: 7935209535, first_name: 'FieldTech', username: 'fieldtech' }} }},
                        platform: 'ios',
                        colorScheme: 'dark',
                        viewportHeight: 844,
                        viewportStableHeight: 844,
                        themeParams: {{
                          bg_color: '#0B1326',
                          secondary_bg_color: '#171F33',
                          section_bg_color: '#222A3D',
                          text_color: '#DAE2FD',
                          hint_color: '#BCC9CD',
                          button_color: '#06B6D4',
                          button_text_color: '#003640'
                        }},
                        ready: () => {{}},
                        expand: () => {{}},
                        setHeaderColor: () => {{}},
                        setBackgroundColor: () => {{}},
                        setBottomBarColor: () => {{}},
                        onEvent: () => {{}},
                        HapticFeedback: {{ impactOccurred: () => {{}} }},
                        BackButton: {{ show: () => {{}}, hide: () => {{}}, onClick: () => {{}}, offClick: () => {{}} }},
                        MainButton: {{ setText: () => {{}}, show: () => {{}}, hide: () => {{}}, onClick: () => {{}} }}
                      }}
                    }};
                """)

                page.goto(f"{base_url}/tma.html?view=pipeline&stage=02c&matter={mid}", wait_until="load")
                page.wait_for_selector("#tma-site-photos-card", state="visible")
                page.wait_for_timeout(250)

                # Initial state: 0 reference photos badge & Stage 02c warning visible
                assert page.locator("#tma-photo-count-text").text_content() == "0 reference photos"
                assert page.locator("#tma-stage02c-photo-warning").is_visible()
                page.evaluate("() => { const el = document.getElementById('tma-site-photos-card'); if (el) window.scrollTo(0, el.offsetTop - 68); }")
                page.wait_for_timeout(100)
                page.screenshot(path="/tmp/tma-photo-empty-stage02c.png", full_page=False)

                # Upload oversized >10 MiB image through the mobile photo input
                with page.expect_response(lambda r: "/api/stage02/save" in r.url and r.request.method == "POST") as resp_info:
                    page.locator("#tma-photo-input").set_input_files(str(oversized_img))
                save_resp = resp_info.value
                assert save_resp.status == 200
                save_json = save_resp.json()
                saved_name = save_json["saved"]
                assert saved_name.endswith((".jpg", ".jpeg", ".webp"))
                assert 0 < save_json["bytes"] < 10 * 1024 * 1024

                # Wait for UI to update without page reload
                page.wait_for_function(
                    "() => document.getElementById('tma-photo-count-text')?.textContent === '1 reference photo'"
                )
                assert not page.locator("#tma-stage02c-photo-warning").is_visible()
                assert saved_name in (page.locator("#tma-site-photos-list").text_content() or "")
                assert saved_name in (page.locator("#tma-deliverables-list").text_content() or "")

                # Verify thumbnail rendered and no horizontal overflow at 390px
                page.wait_for_selector("#tma-site-photos-list img.tma-photo-thumb", state="visible")
                thumb_loaded = page.evaluate(
                    "() => { const i = document.querySelector('#tma-site-photos-list img.tma-photo-thumb'); return Boolean(i && i.complete && i.naturalWidth > 0); }"
                )
                assert thumb_loaded, "Photo thumbnail failed to load"
                scroll_w = page.evaluate("() => document.documentElement.scrollWidth")
                assert scroll_w <= 390, f"Horizontal overflow detected on 390px mobile viewport: scrollWidth={scroll_w}"

                # Verify saved bytes on disk have valid JPEG/WebP magic bytes
                saved_bytes = doc_helpers.get_matter_bytes(mid, saved_name, tenant_id="internal")
                assert saved_bytes is not None
                assert saved_bytes.startswith(b"\xff\xd8\xff") or (
                    len(saved_bytes) >= 12 and saved_bytes[:4] == b"RIFF" and saved_bytes[8:12] == b"WEBP"
                )

                page.evaluate("() => { const t = document.getElementById('tma-toast'); if (t) t.hidden = true; const el = document.getElementById('tma-site-photos-card'); if (el) window.scrollTo(0, el.offsetTop - 68); }")
                page.wait_for_timeout(100)
                page.screenshot(path="/tmp/tma-photo-attached-stage02c.png", full_page=False)
                assert not page_errors, f"Mobile TMA page errors: {page_errors}"
                mob_ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_tma_batch_upload_updates_progress_label_without_rebuilding_photo_list_vm() -> None:
    """Batch uploading B=5 photos updates #tma-btn-capture-photo-label on every file without rebuilding #tma-site-photos-list until files change."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node runtime not available")
    tma_js_path = ASSETS_DIR / "flightdeck-tma-app.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const tmaSrc = fs.readFileSync(process.env.TMA_JS_PATH, 'utf8');

function makeNode(tag, id) {
  let _text = '';
  const node = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id: id || '',
    className: '',
    hidden: false,
    disabled: false,
    src: '',
    alt: '',
    title: '',
    value: '',
    dataset: {},
    style: { setProperty: () => {} },
    children: [],
    isConnected: true,
    clearCount: 0,
    labelHistory: [],
    classList: {
      add: () => {},
      remove: () => {},
      toggle: () => {},
      contains: () => false
    },
    setAttribute: function (k, v) { this['attr_' + k] = String(v); },
    getAttribute: function (k) { return this['attr_' + k] || null; },
    addEventListener: () => {},
    focus: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    appendChild: function (child) {
      this.children.push(child);
      return child;
    },
    get textContent() { return _text; },
    set textContent(v) {
      _text = String(v == null ? '' : v);
      this.labelHistory.push(_text);
      if (_text === '') {
        this.clearCount += 1;
        this.children = [];
      }
    }
  };
  return node;
}

const elements = {};
[
  'tma-site-photos-list',
  'tma-photo-count-badge',
  'tma-photo-count-text',
  'tma-stage02c-photo-warning',
  'tma-btn-capture-photo',
  'tma-btn-capture-photo-label',
  'tma-toast'
].forEach((id) => { elements[id] = makeNode('div', id); });

const mid = 'MAT-20261230-301';
const existingFiles = [
  { name: 'existing_01.jpg', bytes: 2048 },
  { name: 'existing_02.jpg', bytes: 2048 }
];

const labelsSeenAtSave = [];
const clearCountsSeenAtSave = [];
let saveCount = 0;

function fakeFetch(url, init) {
  const u = String(url || '');
  if (u.indexOf('/api/stage02/save') !== -1) {
    saveCount += 1;
    labelsSeenAtSave.push(elements['tma-btn-capture-photo-label'].textContent);
    clearCountsSeenAtSave.push(elements['tma-site-photos-list'].clearCount);
    const body = JSON.parse((init && init.body) || '{}');
    // Return ok without data.files during batch ticks so we verify busy/tick updates never rebuild listEl
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ saved: body.name, bytes: 1024 })
    });
  }
  if (u.indexOf('/api/state?matter_id=') !== -1) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        matter_id: mid,
        nickname: 'Batch Site',
        entity: 'FieldIT-WhiteLabel',
        isolated: true,
        selectedStage: '02c',
        gates: { '00': 'LOCKED', '01': 'LOCKED', '03-m1': 'APPROVED' }
      })
    });
  }
  if (u.indexOf('/api/stage02/files?matter_id=') !== -1) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ matter_id: mid, files: existingFiles })
    });
  }
  if (u.indexOf('/api/stage02/file?') !== -1) {
    return Promise.resolve({
      ok: true,
      status: 200,
      blob: () => Promise.resolve({ type: 'image/jpeg', size: 1024 })
    });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ matters: [] }) });
}

class FakeImage {
  constructor() {
    this.naturalWidth = 640;
    this.naturalHeight = 480;
    this.onload = null;
    this.onerror = null;
  }
  set src(_v) {
    setTimeout(() => {
      if (typeof this.onload === 'function') this.onload();
    }, 0);
  }
}

const doc = {
  readyState: 'complete',
  documentElement: { dataset: {}, style: { setProperty: () => {} }, classList: { add: () => {}, remove: () => {} } },
  activeElement: null,
  getElementById: (id) => elements[id] || null,
  createElement: (tag) => {
    if (String(tag).toLowerCase() === 'canvas') {
      return {
        width: 0,
        height: 0,
        getContext: () => ({ drawImage: () => {}, fillRect: () => {}, clearRect: () => {}, fillStyle: '' }),
        toDataURL: () => 'data:image/jpeg;base64,/9j/4AAQSkZJRg=='
      };
    }
    return makeNode(tag, '');
  },
  createElementNS: (_ns, tag) => makeNode(tag, ''),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {}
};

const sandbox = {
  console: { log: () => {}, warn: () => {}, error: () => {} },
  document: doc,
  Image: FakeImage,
  URL: {
    createObjectURL: () => 'blob:tma-batch/1',
    revokeObjectURL: () => {}
  },
  URLSearchParams: URLSearchParams,
  fetch: fakeFetch,
  withTenantUrl: (u) => u,
  readOfflineMutations: () => Promise.resolve([]),
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  Promise: Promise,
  Math: Math,
  Date: Date,
  JSON: JSON,
  Object: Object,
  Array: Array,
  String: String,
  Number: Number,
  Boolean: Boolean,
  RegExp: RegExp,
  Error: Error,
  encodeURIComponent: encodeURIComponent,
  decodeURIComponent: decodeURIComponent
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.location = { search: '', href: 'http://localhost/tma.html', origin: 'http://localhost' };
sandbox.addEventListener = () => {};

vm.createContext(sandbox);
vm.runInContext(tmaSrc, sandbox);

async function run() {
  const app = sandbox.FlightDeckTmaApp;
  await app.loadMatterDetail(mid);

  // Reset clearCount after initial matter load
  elements['tma-site-photos-list'].clearCount = 0;

  const batchFiles = [];
  for (let i = 1; i <= 5; i++) {
    batchFiles.push({ name: 'batch_0' + i + '.jpg', size: 2048, type: 'image/jpeg' });
  }

  await app.uploadSitePhotos(batchFiles);

  assert.strictEqual(saveCount, 5, 'Expected 5 uploads in batch');
  assert.deepStrictEqual(
    labelsSeenAtSave,
    [
      'Uploading 1 of 5\u2026',
      'Uploading 2 of 5\u2026',
      'Uploading 3 of 5\u2026',
      'Uploading 4 of 5\u2026',
      'Uploading 5 of 5\u2026'
    ],
    'Expected progress label to update on every file in batch'
  );
  // Zero rebuilds of #tma-site-photos-list during batch start and all 5 per-file progress ticks
  assert.deepStrictEqual(
    clearCountsSeenAtSave,
    [0, 0, 0, 0, 0],
    'Expected 0 #tma-site-photos-list rebuilds during batch start and per-file progress ticks, got ' + JSON.stringify(clearCountsSeenAtSave)
  );
  // Only the single final loadMatterDetail refresh after all 5 uploads succeeded should rebuild the list
  assert.strictEqual(
    elements['tma-site-photos-list'].clearCount,
    1,
    'Expected only 1 final gallery refresh after batch completion, not per-tick or finally rebuilds'
  );
  assert.strictEqual(elements['tma-btn-capture-photo-label'].textContent, 'Capture or Upload Photo');
  assert.strictEqual(elements['tma-btn-capture-photo'].disabled, false);
  console.log('OK');
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    env = {**os.environ, "TMA_JS_PATH": str(tma_js_path)}
    proc = subprocess.run(
        [node_bin],
        input=node_script,
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Node VM batch upload test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert proc.stdout.strip() == "OK"
