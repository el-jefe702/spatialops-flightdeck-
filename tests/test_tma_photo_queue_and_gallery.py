"""Tests for TMA offline photo queue, multi-select picker, mobile preview modal, and tenant-scoped photo delete."""
from __future__ import annotations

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


def _minimal_valid_jpeg_bytes() -> bytes:
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xdb\x00C\x00" + b"\x08" * 64 + b"\xff\xd9"
    )


def _write_test_bmp(target: Path, width: int = 180, height: int = 120, color: tuple[int, int, int] = (0x60, 0xA5, 0xFA)) -> None:
    row_stride = (width * 3 + 3) & ~3
    pixel_bytes = row_stride * height
    file_size = 54 + pixel_bytes
    header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54) + struct.pack(
        "<IiiHHIIiiII", 40, width, height, 1, 24, 0, pixel_bytes, 2835, 2835, 0, 0
    )
    b, g, r = color
    row = (bytes([b, g, r]) * width).ljust(row_stride, b"\x00")
    with target.open("wb") as fh:
        fh.write(header)
        for _ in range(height):
            fh.write(row)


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


def test_delete_matter_object_local_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import db
    import doc_helpers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)

    mid = "MAT-20261228-001"
    doc_helpers.put_matter_bytes(mid, "panel_01.jpg", _minimal_valid_jpeg_bytes(), tenant_id="tenant-a")
    doc_helpers.put_matter_bytes(mid, "panel_01.jpg", _minimal_valid_jpeg_bytes(), tenant_id="tenant-b")

    assert doc_helpers.matter_object_exists(mid, "panel_01.jpg", tenant_id="tenant-a")
    assert doc_helpers.matter_object_exists(mid, "panel_01.jpg", tenant_id="tenant-b")

    # Deleting from tenant-a removes only tenant-a's file
    assert doc_helpers.delete_matter_object(mid, "panel_01.jpg", tenant_id="tenant-a") is True
    assert not doc_helpers.matter_object_exists(mid, "panel_01.jpg", tenant_id="tenant-a")
    assert doc_helpers.matter_object_exists(mid, "panel_01.jpg", tenant_id="tenant-b")

    # Deleting an absent file returns False
    assert doc_helpers.delete_matter_object(mid, "panel_01.jpg", tenant_id="tenant-a") is False

    # Reject path traversal and blocked DB filenames
    with pytest.raises(ValueError):
        doc_helpers.delete_matter_object(mid, "../escape.jpg", tenant_id="tenant-b")
    with pytest.raises(ValueError):
        doc_helpers.delete_matter_object(mid, "flightdeck.db", tenant_id="tenant-b")


def test_delete_matter_object_s3_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    import types
    import doc_helpers

    monkeypatch.setenv("S3_BUCKET", "test-flightdeck-bucket")
    doc_helpers.reset_storage_cache()

    mid = "MAT-20261228-002"
    tid = "tenant-s3"
    key = doc_helpers.matter_object_key(mid, "site_photo.jpg", tenant_id=tid)
    objects: dict[str, bytes] = {key: _minimal_valid_jpeg_bytes()}
    deleted_calls: list[tuple[str, str]] = []

    try:
        from botocore.exceptions import ClientError as _ClientError
    except ModuleNotFoundError:
        class _ClientError(Exception):  # type: ignore[no-redef]
            def __init__(self, error_response: dict[str, Any], operation_name: str) -> None:
                super().__init__(operation_name)
                self.response = error_response

        fake_botocore = types.ModuleType("botocore")
        fake_exceptions = types.ModuleType("botocore.exceptions")
        fake_exceptions.ClientError = _ClientError  # type: ignore[attr-defined]
        fake_botocore.exceptions = fake_exceptions  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "botocore", fake_botocore)
        monkeypatch.setitem(sys.modules, "botocore.exceptions", fake_exceptions)

    class _FakeS3Client:
        def head_bucket(self, Bucket: str) -> dict[str, Any]:
            return {"Bucket": Bucket}

        def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
            if Key not in objects:
                raise _ClientError(
                    {"Error": {"Code": "404", "Message": "Not Found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                    "HeadObject",
                )
            return {"ContentLength": len(objects[Key]), "Metadata": {}}

        def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
            deleted_calls.append((Bucket, Key))
            objects.pop(Key, None)
            return {}

    monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: _FakeS3Client())
    try:
        assert doc_helpers.delete_matter_object(mid, "site_photo.jpg", tenant_id=tid) is True
        assert deleted_calls == [("test-flightdeck-bucket", key)]
        assert key not in objects

        # Second delete returns False (missing) without calling delete_object again
        assert doc_helpers.delete_matter_object(mid, "site_photo.jpg", tenant_id=tid) is False
        assert len(deleted_calls) == 1
    finally:
        doc_helpers.reset_storage_cache()


def test_stage02_delete_endpoint_security_audit_and_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import db
    import doc_helpers

    bot_token = "987654:TEST-PHOTO-DELETE-BOT"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")
    monkeypatch.delenv("S3_BUCKET", raising=False)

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

    def _post_delete(payload: dict[str, Any], headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            f"{base_url}/api/stage02/delete",
            data=json.dumps(payload).encode("utf-8"),
            headers=req_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        mid = "MAT-20261228-010"
        other_mid = "MAT-20261228-011"
        unapproved_mid = "MAT-20261228-012"
        tg_tenant = "spatialops-internal"
        db.upsert_subscription(tg_tenant, "fieldit_pro", status="active", provisioned=True)
        db.create_matter(tg_tenant, mid, entity="FieldIT-WhiteLabel", isolated=True)
        db.update_state(
            tg_tenant,
            {"matter_id": mid, "gates": {"00": "LOCKED", "01": "LOCKED", "03-m1": "APPROVED"}},
            allow_quote_approval=True,
        )
        doc_helpers.put_matter_bytes(mid, "panel_north_01.jpg", _minimal_valid_jpeg_bytes(), tenant_id=tg_tenant)

        db.create_matter(tg_tenant, unapproved_mid, entity="FieldIT-WhiteLabel", isolated=True)
        doc_helpers.put_matter_bytes(unapproved_mid, "blocked.jpg", _minimal_valid_jpeg_bytes(), tenant_id=tg_tenant)

        db.create_matter("other-tenant", other_mid, entity="FieldIT-WhiteLabel", isolated=True)
        db.update_state(
            "other-tenant",
            {"matter_id": other_mid, "gates": {"03-m1": "APPROVED"}},
            allow_quote_approval=True,
        )
        doc_helpers.put_matter_bytes(other_mid, "secret.jpg", _minimal_valid_jpeg_bytes(), tenant_id="other-tenant")

        auth_hdr = {"X-Telegram-Init-Data": valid_init}

        # 1. Unauthenticated -> 401/403
        code, _ = _post_delete({"matter_id": mid, "name": "panel_north_01.jpg"})
        assert code in (401, 403)

        # 2. Cross-tenant -> 403/404 and file remains intact
        code, _ = _post_delete({"matter_id": other_mid, "name": "secret.jpg"}, auth_hdr)
        assert code in (403, 404)
        assert doc_helpers.matter_object_exists(other_mid, "secret.jpg", tenant_id="other-tenant")

        # 3. Stage guard rejects unapproved quote
        code, _ = _post_delete({"matter_id": unapproved_mid, "name": "blocked.jpg"}, auth_hdr)
        assert code in (409, 422)
        assert doc_helpers.matter_object_exists(unapproved_mid, "blocked.jpg", tenant_id=tg_tenant)

        # 4. Invalid filename / path traversal / disallowed extension -> 400
        for bad_name in ("", "../panel_north_01.jpg", "sub/panel_north_01.jpg", "flightdeck.db", "payload.exe"):
            code, _ = _post_delete({"matter_id": mid, "name": bad_name}, auth_hdr)
            assert code == 400, f"Expected 400 for bad_name={bad_name!r}, got {code}"

        # 5. Missing file -> 404
        code, body = _post_delete({"matter_id": mid, "name": "nonexistent.jpg"}, auth_hdr)
        assert code == 404
        assert body.get("error") == "file_not_found"

        # 6. Read-only role -> 403
        import routes_stage02

        orig_require_write = routes_stage02.db.require_write

        def _deny_write(handler: Any) -> bool:
            handler._send_json(403, {"error": "write_forbidden"})
            return False

        monkeypatch.setattr(routes_stage02.db, "require_write", _deny_write)
        code, body = _post_delete({"matter_id": mid, "name": "panel_north_01.jpg"}, auth_hdr)
        assert code == 403
        assert doc_helpers.matter_object_exists(mid, "panel_north_01.jpg", tenant_id=tg_tenant)
        monkeypatch.setattr(routes_stage02.db, "require_write", orig_require_write)

        # 7. Authorized delete succeeds with 200, removes file, and writes audit log
        code, body = _post_delete({"matter_id": mid, "name": "panel_north_01.jpg"}, auth_hdr)
        assert code == 200
        assert body["deleted"] == "panel_north_01.jpg"
        assert not any(f["name"] == "panel_north_01.jpg" for f in body["files"])
        assert not doc_helpers.matter_object_exists(mid, "panel_north_01.jpg", tenant_id=tg_tenant)

        updated_state = db.get_state(tg_tenant, mid)
        events = updated_state.get("events") or []
        assert any("Stage 02 deleted panel_north_01.jpg" in str(ev) for ev in events), f"Audit log missing delete event: {events}"
    finally:
        server.shutdown()
        server.server_close()


def test_tma_frontend_contracts_for_photo_queue_picker_modal_and_delete() -> None:
    html = (DASHBOARD_DIR / "tma.html").read_text(encoding="utf-8")
    js = (ASSETS_DIR / "flightdeck-tma-app.js").read_text(encoding="utf-8")
    css = (ASSETS_DIR / "flightdeck-tma.css").read_text(encoding="utf-8")

    # Multi-select picker without capture="environment", no Tailwind, no desktop lightbox
    input_match = re.search(r'<input[^>]*id="tma-photo-input"[^>]*>', html)
    assert input_match is not None
    input_tag = input_match.group(0)
    assert 'accept="image/*"' in input_tag
    assert "multiple" in input_tag
    assert 'capture="environment"' not in input_tag
    assert "flightdeck-lightbox.js" not in html
    assert "tailwindcss" not in html

    # Lightweight preview modal uses existing .fd-modal-backdrop and .fd-modal-panel
    assert 'id="tma-photo-preview-modal"' in html
    assert "fd-modal-backdrop" in html
    assert "fd-modal-panel" in html
    assert 'id="tma-photo-preview-prev"' in html
    assert 'id="tma-photo-preview-next"' in html
    assert 'id="tma-photo-preview-delete"' in html

    # JS checks r && r.queued, uses deleteOfflineMutation, and calls POST /api/stage02/delete via tmaApiFetch
    assert "r && r.queued" in js
    assert "deleteOfflineMutation" in js
    assert "tmaApiFetch('/api/stage02/delete'" in js
    assert "uploadSitePhotos" in js
    assert "openPhotoPreviewModal" in js
    direct_fetch_re = re.compile(r"(?<![A-Za-z0-9_])fetch\(\s*['\"]/api/")
    assert not direct_fetch_re.findall(js)

    # CSS hides backdrop when [hidden] and styles pending sync + preview modal
    assert ".fd-modal-backdrop[hidden]" in css
    assert ".tma-photo-pending" in css
    assert ".tma-photo-preview-stage" in css


def test_playwright_tma_multi_upload_preview_modal_delete_and_offline_queue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    import db
    import doc_helpers

    bot_token = "987654:PLAYWRIGHT-GALLERY-TOKEN"
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "7935209535")
    monkeypatch.delenv("S3_BUCKET", raising=False)

    server, base_url, _ = _start_test_server(monkeypatch, tmp_path)
    mid = "MAT-20261228-020"
    now = int(time.time())
    signed_init = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 7935209535, "first_name": "FieldTech", "username": "fieldtech"}),
            "auth_date": str(now),
        },
    )

    img1 = tmp_path / "panel_north_01.bmp"
    img2 = tmp_path / "conduit_east_02.bmp"
    img3 = tmp_path / "offline_meter_03.bmp"
    _write_test_bmp(img1, color=(0xD4, 0xB6, 0x06))
    _write_test_bmp(img2, color=(0x5F, 0xB9, 0xFF))
    _write_test_bmp(img3, color=(0xA3, 0xDE, 0x4E))

    try:
        db.upsert_subscription("internal", "fieldit_pro", status="active", provisioned=True)
        db.create_matter("internal", mid, entity="FieldIT-WhiteLabel", isolated=True)
        db.update_state(
            "internal",
            {
                "matter_id": mid,
                "nickname": "Northside Substation",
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
        doc_helpers.put_matter_text(mid, "spec.md", "# Northside Substation\n", tenant_id="internal")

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
                          bg_color: '#0C1322',
                          secondary_bg_color: '#141B2B',
                          section_bg_color: '#191F2F',
                          text_color: '#DCE2F7',
                          hint_color: '#BCC9CD',
                          button_color: '#4CD7F6',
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
                page.wait_for_timeout(300)

                assert page.locator("#tma-photo-count-text").text_content() == "0 reference photos"
                assert page.locator("#tma-stage02c-photo-warning").is_visible()

                # 1. Multi-select sequential upload of 2 files
                page.locator("#tma-photo-input").set_input_files([str(img1), str(img2)])
                page.wait_for_function(
                    "() => document.getElementById('tma-photo-count-text')?.textContent === '2 reference photos'",
                    timeout=10000,
                )
                assert not page.locator("#tma-stage02c-photo-warning").is_visible()
                assert page.locator("#tma-site-photos-list .tma-photo-row").count() == 2

                # 2. Tap first photo row -> lightweight mobile preview modal opens
                page.locator("#tma-site-photos-list .tma-photo-row").first.click()
                page.wait_for_selector("#tma-photo-preview-modal", state="visible")
                assert page.locator("#tma-photo-preview-counter").text_content() == "1 / 2"
                assert page.locator("#tma-photo-preview-prev").is_disabled()
                assert not page.locator("#tma-photo-preview-next").is_disabled()
                page.screenshot(path="/tmp/tma-photo-preview-modal.png", full_page=False)

                # Navigate Next -> 2 / 2
                page.locator("#tma-photo-preview-next").click()
                assert page.locator("#tma-photo-preview-counter").text_content() == "2 / 2"
                assert not page.locator("#tma-photo-preview-prev").is_disabled()
                assert page.locator("#tma-photo-preview-next").is_disabled()
                second_name = page.locator("#tma-photo-preview-title").text_content() or ""
                assert second_name.endswith(".jpg")

                # 3. Confirmed delete inside modal: first Cancel does not delete, then Confirm deletes
                page.locator("#tma-photo-preview-delete").click()
                page.wait_for_selector("#tma-photo-delete-confirm-modal", state="visible")
                page.locator("#tma-photo-delete-confirm-modal .fd-modal-cancel").click()
                page.wait_for_selector("#tma-photo-delete-confirm-modal", state="detached")
                assert page.locator("#tma-photo-count-text").text_content() == "2 reference photos"

                page.locator("#tma-photo-preview-delete").click()
                page.wait_for_selector("#tma-photo-delete-confirm-modal", state="visible")
                with page.expect_response(lambda r: "/api/stage02/delete" in r.url and r.request.method == "POST") as del_resp:
                    page.locator("#tma-photo-delete-confirm-modal .fd-modal-confirm").click()
                assert del_resp.value.status == 200
                page.wait_for_function(
                    "() => document.getElementById('tma-photo-count-text')?.textContent === '1 reference photo'",
                    timeout=5000,
                )
                assert not doc_helpers.matter_object_exists(mid, second_name, tenant_id="internal")
                page.locator("#tma-photo-preview-close").click()
                page.wait_for_selector("#tma-photo-preview-modal", state="hidden")

                # 4. Offline queued upload: optimistic amber Pending Sync row, positive green toast, 1 IDB mutation
                mob_ctx.set_offline(True)
                page.locator("#tma-photo-input").set_input_files(str(img3))
                page.wait_for_selector("#tma-site-photos-list .tma-photo-row.is-pending", state="visible", timeout=10000)
                assert page.locator("#tma-photo-count-text").text_content() == "2 reference photos"
                assert "Pending Sync" in (page.locator("#tma-site-photos-list .tma-photo-row.is-pending").text_content() or "")
                toast_cls = page.locator("#tma-toast").get_attribute("class") or ""
                toast_txt = page.locator("#tma-toast").text_content() or ""
                assert "is-ok" in toast_cls and "is-error" not in toast_cls
                assert "Offline" in toast_txt and "queued" in toast_txt
                idb_count = page.evaluate("() => window.readOfflineMutations().then(items => items.length)")
                assert idb_count == 1, f"Expected exactly 1 IndexedDB mutation, got {idb_count}"

                page.evaluate("() => { const el = document.getElementById('tma-site-photos-card'); if (el) window.scrollTo(0, el.offsetTop - 68); }")
                page.wait_for_timeout(150)
                page.screenshot(path="/tmp/tma-photo-offline-pending.png", full_page=False)

                # 5. Cancel pending offline photo via deleteOfflineMutation
                page.locator("#tma-site-photos-list .tma-photo-cancel-btn").click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#tma-site-photos-list .tma-photo-row.is-pending').length === 0",
                    timeout=5000,
                )
                assert page.locator("#tma-photo-count-text").text_content() == "1 reference photo"
                idb_count_after = page.evaluate("() => window.readOfflineMutations().then(items => items.length)")
                assert idb_count_after == 0

                # No horizontal overflow on 390px mobile viewport and zero page errors
                scroll_w = page.evaluate("() => document.documentElement.scrollWidth")
                assert scroll_w <= 390, f"Horizontal overflow on 390px viewport: scrollWidth={scroll_w}"
                assert not page_errors, f"Mobile TMA page errors: {page_errors}"
                mob_ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_tma_photo_fetch_queue_dedup_priority_and_blob_cleanup_vm() -> None:
    """Verify bounded concurrency (max 4), in-flight dedup, preview priority, blob revocation, and render guard."""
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
  const listeners = {};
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
    parentNode: null,
    parentElement: null,
    isConnected: true,
    clearCount: 0,
    classList: {
      add: () => {},
      remove: () => {},
      toggle: () => {},
      contains: () => false
    },
    setAttribute: function (k, v) { this['attr_' + k] = String(v); },
    getAttribute: function (k) { return this['attr_' + k] || null; },
    addEventListener: function (ev, fn) {
      listeners[ev] = listeners[ev] || [];
      listeners[ev].push(fn);
    },
    dispatchEvent: function (ev, arg) {
      (listeners[ev] || []).forEach((fn) => fn(arg || {}));
    },
    focus: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    appendChild: function (child) {
      if (!child) return child;
      child.parentNode = this;
      child.parentElement = this;
      this.children.push(child);
      return child;
    },
    get textContent() { return _text; },
    set textContent(v) {
      _text = String(v == null ? '' : v);
      if (_text === '') {
        this.clearCount += 1;
        this.children.forEach((c) => {
          c.isConnected = false;
          c.parentNode = null;
          c.parentElement = null;
        });
        this.children = [];
      }
    }
  };
  return node;
}

function createHarness(opts) {
  const options = opts || {};
  const elements = {};
  const ids = [
    'tma-site-photos-list',
    'tma-photo-count-badge',
    'tma-photo-count-text',
    'tma-stage02c-photo-warning',
    'tma-btn-capture-photo',
    'tma-btn-capture-photo-label',
    'tma-photo-preview-modal',
    'tma-photo-preview-title',
    'tma-photo-preview-meta',
    'tma-photo-preview-img',
    'tma-photo-preview-prev',
    'tma-photo-preview-next',
    'tma-photo-preview-counter',
    'tma-photo-preview-delete',
    'tma-photo-preview-close',
    'tma-toast',
    'tma-pipeline-matter-select',
    'tma-matters-list',
    'tma-intake-form',
    'tma-intake-title',
    'tma-intake-scope',
    'tma-btn-submit-intake'
  ];
  ids.forEach((id) => { elements[id] = makeNode('div', id); });

  const winListeners = {};
  const blobSeq = { n: 0 };
  const createdUrls = [];
  const revokedUrls = [];
  const fileRequests = [];
  const pendingFileResponses = [];
  let activeFileFetches = 0;
  let maxConcurrentFileFetches = 0;
  const matterFilesMap = options.matterFilesMap || {};
  const mattersList = Array.isArray(options.mattersList) ? options.mattersList.slice() : [];
  const createdMatterId = options.createdMatterId || 'MAT-20261230-999';
  const failStateForMatter = options.failStateForMatter || {};
  let offlineMutations = Array.isArray(options.offlineMutations) ? options.offlineMutations : [];
  let autoResolveFiles = options.autoResolveFiles !== false;

  const doc = {
    readyState: 'complete',
    documentElement: { dataset: {}, style: { setProperty: () => {} }, classList: { add: () => {}, remove: () => {} } },
    activeElement: null,
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => makeNode(tag, ''),
    createElementNS: (_ns, tag) => makeNode(tag, ''),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {}
  };

  function makeFileResponse(url) {
    return {
      ok: true,
      status: 200,
      blob: () => Promise.resolve({ type: 'image/jpeg', size: 1024, _url: url })
    };
  }

  function fakeFetch(url, init) {
    const u = String(url || '');
    if (u.indexOf('/api/stage02/file?') !== -1) {
      const parsed = new URL('http://localhost' + u);
      const mid = parsed.searchParams.get('matter_id') || '';
      const name = parsed.searchParams.get('name') || '';
      fileRequests.push({ matterId: mid, name: name, url: u });
      activeFileFetches += 1;
      if (activeFileFetches > maxConcurrentFileFetches) {
        maxConcurrentFileFetches = activeFileFetches;
      }
      if (autoResolveFiles) {
        return new Promise((resolve) => {
          setTimeout(() => {
            activeFileFetches -= 1;
            resolve(makeFileResponse(u));
          }, 5);
        });
      }
      return new Promise((resolve) => {
        pendingFileResponses.push({
          matterId: mid,
          name: name,
          url: u,
          finish: () => {
            activeFileFetches -= 1;
            resolve(makeFileResponse(u));
          }
        });
      });
    }
    if (u.indexOf('/api/state?matter_id=') !== -1) {
      const parsed = new URL('http://localhost' + u);
      const mid = parsed.searchParams.get('matter_id') || '';
      if (failStateForMatter[mid]) {
        return Promise.resolve({
          ok: false,
          status: 500,
          json: () => Promise.resolve({ error: 'offline' })
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          matter_id: mid,
          nickname: 'Site ' + mid,
          entity: 'FieldIT-WhiteLabel',
          isolated: true,
          selectedStage: '02c',
          gates: { '00': 'LOCKED', '01': 'LOCKED', '03-m1': 'APPROVED' }
        })
      });
    }
    if (u.indexOf('/api/stage02/files?matter_id=') !== -1) {
      const parsed = new URL('http://localhost' + u);
      const mid = parsed.searchParams.get('matter_id') || '';
      const files = matterFilesMap[mid] || [];
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ matter_id: mid, files: files })
      });
    }
    if (u.indexOf('/api/stage02/delete') !== -1) {
      const body = JSON.parse((init && init.body) || '{}');
      const mid = body.matter_id || '';
      const delName = body.name || '';
      matterFilesMap[mid] = (matterFilesMap[mid] || []).filter((f) => f.name !== delName);
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ deleted: delName, files: matterFilesMap[mid] })
      });
    }
    if (u.indexOf('/api/matters') !== -1) {
      if (init && String(init.method || '').toUpperCase() === 'POST') {
        const body = JSON.parse((init && init.body) || '{}');
        const created = {
          matter_id: createdMatterId,
          nickname: body.nickname || 'Created Matter',
          entity: body.entity || 'SpatialOps',
          isolated: Boolean(body.isolated),
          selectedStage: body.selectedStage || '00'
        };
        mattersList.unshift(created);
        return Promise.resolve({
          ok: true,
          status: 201,
          json: () => Promise.resolve({ matter_id: createdMatterId, matter: created })
        });
      }
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ matters: mattersList.slice() }) });
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
  }

  const sandbox = {
    console: { log: () => {}, warn: () => {}, error: () => {} },
    document: doc,
    URL: {
      createObjectURL: (blob) => {
        blobSeq.n += 1;
        const out = 'blob:tma-test/' + blobSeq.n + ':' + (blob && blob._url ? blob._url : '');
        createdUrls.push(out);
        return out;
      },
      revokeObjectURL: (url) => {
        revokedUrls.push(url);
      }
    },
    URLSearchParams: URLSearchParams,
    fetch: fakeFetch,
    withTenantUrl: (u) => u,
    readOfflineMutations: () => new Promise((resolve) => setTimeout(() => resolve(offlineMutations.slice()), 2)),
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
  sandbox.location = { search: '', pathname: '/tma.html', href: 'http://localhost/tma.html', origin: 'http://localhost' };
  sandbox.history = { replaceState: () => {} };
  sandbox.addEventListener = (ev, fn) => {
    winListeners[ev] = winListeners[ev] || [];
    winListeners[ev].push(fn);
  };
  sandbox.dispatchWindowEvent = (ev) => {
    (winListeners[ev] || []).forEach((fn) => fn({ type: ev }));
  };
  sandbox.setOfflineMutations = (items) => { offlineMutations = items; };
  sandbox.setAutoResolveFiles = (v) => { autoResolveFiles = v; };

  vm.createContext(sandbox);
  vm.runInContext(tmaSrc, sandbox);

  return {
    sandbox,
    app: sandbox.FlightDeckTmaApp,
    elements,
    createdUrls,
    revokedUrls,
    fileRequests,
    pendingFileResponses,
    getMaxConcurrent: () => maxConcurrentFileFetches,
    getActiveFetches: () => activeFileFetches
  };
}

function makePhotos(count) {
  const out = [];
  for (let i = 1; i <= count; i++) {
    const num = String(i).padStart(2, '0');
    out.push({ name: 'photo_' + num + '.jpg', bytes: 4096 + i });
  }
  return out;
}

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function flushMicrotasks() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve();
  }
}

async function runAll() {
  // 1. P = 20 photos: exactly 20 requests, max concurrency <= 4, 0 discarded wave-1 blobs,
  //    and unchanged empty IDB reconcile does NOT trigger a second renderSitePhotosSection rebuild.
  {
    const mid = 'MAT-20261230-001';
    const h = createHarness({
      matterFilesMap: { [mid]: makePhotos(20) },
      offlineMutations: [],
      autoResolveFiles: true
    });
    h.elements['tma-site-photos-list'].clearCount = 0;
    await h.app.loadMatterDetail(mid);
    await wait(120);

    assert.strictEqual(h.fileRequests.length, 20, 'Expected exactly 20 GET /api/stage02/file requests, got ' + h.fileRequests.length);
    assert.ok(h.getMaxConcurrent() <= 4, 'Expected peak concurrency <= 4, got ' + h.getMaxConcurrent());
    assert.strictEqual(h.getMaxConcurrent(), 4, 'Expected queue to utilize up to 4 concurrent slots, got ' + h.getMaxConcurrent());
    assert.strictEqual(h.createdUrls.length, 20, 'Expected 20 created object URLs (0 discarded wave-1 blobs), got ' + h.createdUrls.length);
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 20, 'Expected 20 cached blob URLs');
    assert.strictEqual(h.elements['tma-site-photos-list'].clearCount, 1, 'Expected exactly 1 gallery render when IDB queue is unchanged/empty');

    // Verify reconcilePendingPhotos DOES re-render when an actual pending photo appears in IDB
    h.sandbox.setOfflineMutations([{
      id: 77,
      idempotencyKey: 'idem-77',
      url: '/api/stage02/save',
      body: JSON.stringify({
        matter_id: mid,
        name: 'offline_new.jpg',
        base64_data: 'data:image/jpeg;base64,/9j/4AAQSkZJRg=='
      })
    }]);
    await h.app.reconcilePendingPhotos(mid);
    assert.strictEqual(h.elements['tma-site-photos-list'].clearCount, 2, 'Expected gallery re-render when pending photos actually change');
  }

  // 2. Preview modal deduplication (in-flight reuse) + priority promotion for queued photo
  {
    const mid = 'MAT-20261230-002';
    const h = createHarness({
      matterFilesMap: { [mid]: makePhotos(10) },
      offlineMutations: [],
      autoResolveFiles: false
    });
    await h.app.loadMatterDetail(mid);
    await flushMicrotasks();

    // First 4 are in flight, 6 are queued
    assert.strictEqual(h.fileRequests.length, 4, 'Expected 4 initial in-flight photo requests');
    assert.strictEqual(h.pendingFileResponses.length, 4);

    // Open preview modal on photo_02.jpg (index 1, currently in flight) -> 0 duplicate requests
    h.app.openPhotoPreviewModal(1, null);
    await flushMicrotasks();
    assert.strictEqual(h.fileRequests.length, 4, 'Preview on in-flight photo must issue 0 duplicate requests');

    // Request preview for photo_09.jpg (currently queued at back) -> 0 duplicate requests, promoted to front
    const preview09Promise = h.app.loadPhotoPreviewSource({ matter_id: mid, name: 'photo_09.jpg', pending: false });
    await flushMicrotasks();
    assert.strictEqual(h.fileRequests.length, 4, 'Preview on queued photo must not exceed concurrency cap of 4');

    // Finish photo_01.jpg -> next started request MUST be photo_09.jpg (promoted ahead of photo_05..08)
    h.pendingFileResponses.shift().finish();
    await flushMicrotasks();
    assert.strictEqual(h.fileRequests.length, 5, 'Expected 5th request to start after 1st completed');
    assert.strictEqual(h.fileRequests[4].name, 'photo_09.jpg', 'Expected promoted preview photo_09.jpg to start next, got ' + h.fileRequests[4].name);

    // Finish photo_02.jpg -> preview modal img.src should receive its blob URL
    const req02 = h.pendingFileResponses.find((r) => r.name === 'photo_02.jpg');
    req02.finish();
    await flushMicrotasks();
    assert.strictEqual(
      h.elements['tma-photo-preview-img'].src,
      h.app.state.photoBlobUrls[mid + ':photo_02.jpg'],
      'Preview modal should reuse in-flight thumbnail blob URL'
    );

    // Finish photo_09.jpg -> preview09Promise resolves with cached blob URL
    const req09 = h.pendingFileResponses.find((r) => r.name === 'photo_09.jpg');
    req09.finish();
    const url09 = await preview09Promise;
    assert.ok(url09 && url09.startsWith('blob:tma-test/'), 'Expected resolved blob URL for photo_09.jpg');
  }

  // 3. Switching across M = 5 matters with P = 10 photos each revokes all 40 prior-matter blobs,
  //    leaves only 10 active entries, and pagehide revokes the remaining 10.
  {
    const matterFilesMap = {};
    const mids = [];
    for (let m = 1; m <= 5; m++) {
      const mid = 'MAT-20261230-10' + m;
      mids.push(mid);
      matterFilesMap[mid] = makePhotos(10);
    }
    const h = createHarness({
      matterFilesMap: matterFilesMap,
      offlineMutations: [],
      autoResolveFiles: true
    });
    for (let i = 0; i < mids.length; i++) {
      await h.app.loadMatterDetail(mids[i]);
      await wait(60);
    }

    assert.strictEqual(h.revokedUrls.length, 40, 'Expected 40 prior-matter blobs revoked across 5 matters, got ' + h.revokedUrls.length);
    const remainingKeys = Object.keys(h.app.state.photoBlobUrls);
    assert.strictEqual(remainingKeys.length, 10, 'Expected exactly 10 active blob URLs for final matter, got ' + remainingKeys.length);
    assert.ok(remainingKeys.every((k) => k.startsWith(mids[4] + ':')), 'All remaining blob URLs must belong to final matter');

    // Page unload revokes remaining 10
    h.sandbox.dispatchWindowEvent('pagehide');
    assert.strictEqual(h.revokedUrls.length, 50, 'Expected pagehide to revoke remaining 10 blobs');
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 0, 'Expected 0 active blob URLs after pagehide');
  }

  // 4. Late blobs discarded without creating object URLs after matter switch or photo delete,
  //    and disconnected thumbHost still caches valid blob URL.
  {
    const midA = 'MAT-20261230-201';
    const midB = 'MAT-20261230-202';
    const h = createHarness({
      matterFilesMap: {
        [midA]: makePhotos(6),
        [midB]: makePhotos(2)
      },
      offlineMutations: [],
      autoResolveFiles: false
    });
    await h.app.loadMatterDetail(midA);
    await flushMicrotasks();
    assert.strictEqual(h.pendingFileResponses.length, 4);

    // Detach first thumbHost while in flight -> blob should STILL be cached in photoBlobUrls
    const firstRow = h.elements['tma-site-photos-list'].children[0];
    const firstThumbHost = firstRow.children[0].children[0];
    firstThumbHost.isConnected = false;
    h.pendingFileResponses.shift().finish();
    await flushMicrotasks();
    assert.ok(h.app.state.photoBlobUrls[midA + ':photo_01.jpg'], 'Disconnected thumbHost must still cache resolved blob URL');

    // Delete photo_02.jpg while its fetch is in flight -> late blob must NOT create an object URL
    const req02 = h.pendingFileResponses.find((r) => r.name === 'photo_02.jpg');
    const createdBeforeDelete = h.createdUrls.length;
    await h.app.deleteSitePhoto('photo_02.jpg');
    req02.finish();
    await flushMicrotasks();
    assert.strictEqual(h.createdUrls.length, createdBeforeDelete, 'Deleted photo late blob must not call URL.createObjectURL');
    assert.strictEqual(h.app.state.photoBlobUrls[midA + ':photo_02.jpg'], undefined);

    // Switch to midB while midA requests are still in flight -> queued midA items cancelled & late blobs discarded
    const staleMidAResponses = h.pendingFileResponses.filter((r) => r.matterId === midA && r !== req02);
    await h.app.loadMatterDetail(midB);
    await flushMicrotasks();
    const createdBeforeStale = h.createdUrls.length;
    staleMidAResponses.forEach((r) => r.finish());
    await flushMicrotasks();
    assert.strictEqual(h.createdUrls.length, createdBeforeStale, 'Stale prior-matter blobs must not call URL.createObjectURL');
    assert.ok(
      Object.keys(h.app.state.photoBlobUrls).every((k) => k.startsWith(midB + ':')),
      'No prior-matter blob URLs may be inserted after matter switch'
    );
  }

  // 5. UI handler: #tma-pipeline-matter-select change revokes prior blobs, cancels queued &
  //    in-flight prior fetches, and preserves blobs on same-matter refresh.
  {
    const midA = 'MAT-20261230-301';
    const midB = 'MAT-20261230-302';
    const h = createHarness({
      matterFilesMap: {
        [midA]: makePhotos(6),
        [midB]: makePhotos(3)
      },
      mattersList: [
        { matter_id: midA, nickname: 'Matter A', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' },
        { matter_id: midB, nickname: 'Matter B', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' }
      ],
      offlineMutations: [],
      autoResolveFiles: true
    });
    await h.app.loadMatterDetail(midA);
    await wait(60);
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 6, 'Expected 6 cached blobs for midA');

    // Same-matter select change -> 0 revocations, all 6 blobs preserved
    const sel = h.elements['tma-pipeline-matter-select'];
    sel.value = midA;
    sel.dispatchEvent('change');
    await wait(60);
    assert.strictEqual(h.revokedUrls.length, 0, 'Same-matter select refresh must revoke 0 blobs, got ' + h.revokedUrls.length);
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 6, 'Same-matter select refresh must keep all 6 blobs');

    // Switch to midB via #tma-pipeline-matter-select change -> all 6 midA blobs revoked
    sel.value = midB;
    sel.dispatchEvent('change');
    await wait(60);
    assert.strictEqual(h.revokedUrls.length, 6, 'Pipeline select switch must revoke all 6 midA blobs, got ' + h.revokedUrls.length);
    const remainingKeys = Object.keys(h.app.state.photoBlobUrls);
    assert.strictEqual(remainingKeys.length, 3, 'Expected 3 active blobs for midB, got ' + remainingKeys.length);
    assert.ok(remainingKeys.every((k) => k.startsWith(midB + ':')), 'All remaining blobs must belong to midB');

    // Queued & in-flight cancellation on #tma-pipeline-matter-select change
    const h2 = createHarness({
      matterFilesMap: {
        [midA]: makePhotos(8),
        [midB]: makePhotos(2)
      },
      offlineMutations: [],
      autoResolveFiles: false
    });
    await h2.app.loadMatterDetail(midA);
    await flushMicrotasks();
    assert.strictEqual(h2.pendingFileResponses.length, 4, 'Expected 4 in-flight midA fetches');
    assert.strictEqual(h2.app.state.photoFetchQueue.length, 4, 'Expected 4 queued midA fetches');

    const staleMidA = h2.pendingFileResponses.slice();
    const sel2 = h2.elements['tma-pipeline-matter-select'];
    sel2.value = midB;
    sel2.dispatchEvent('change');
    await flushMicrotasks();
    assert.ok(
      h2.app.state.photoFetchQueue.every((q) => q.matterId !== midA),
      'Queued midA fetches must be cancelled on pipeline select switch'
    );
    const createdBeforeStale = h2.createdUrls.length;
    staleMidA.forEach((r) => r.finish());
    await flushMicrotasks();
    assert.strictEqual(h2.createdUrls.length, createdBeforeStale, 'Late in-flight midA blobs must not create object URLs after select switch');
    assert.ok(
      Object.keys(h2.app.state.photoBlobUrls).every((k) => k.startsWith(midB + ':')),
      'No midA blobs may remain after select switch'
    );
  }

  // 6. UI handler: Home matter card click revokes prior blobs, cancels queued & in-flight
  //    fetches, avoids hydrating prior filenames under new matter, and preserves same-matter blobs.
  {
    const midA = 'MAT-20261230-401';
    const midB = 'MAT-20261230-402';
    const photosA = [
      { name: 'alpha_only_01.jpg', bytes: 4096 },
      { name: 'alpha_only_02.jpg', bytes: 4097 },
      { name: 'alpha_only_03.jpg', bytes: 4098 },
      { name: 'alpha_only_04.jpg', bytes: 4099 },
      { name: 'alpha_only_05.jpg', bytes: 4100 },
      { name: 'alpha_only_06.jpg', bytes: 4101 }
    ];
    const photosB = [
      { name: 'beta_only_01.jpg', bytes: 4200 },
      { name: 'beta_only_02.jpg', bytes: 4201 }
    ];
    const h = createHarness({
      matterFilesMap: { [midA]: photosA, [midB]: photosB },
      mattersList: [
        { matter_id: midA, nickname: 'Home A', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' },
        { matter_id: midB, nickname: 'Home B', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' }
      ],
      offlineMutations: [],
      autoResolveFiles: true
    });
    await h.app.loadMatterDetail(midA);
    await wait(60);
    await h.app.loadMatters();
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 6, 'Expected 6 cached blobs for midA before Home card click');

    const cards = h.elements['tma-matters-list'].children;
    const cardB = cards.find((c) => c.dataset && c.dataset.matterId === midB);
    assert.ok(cardB, 'Expected Home card button for midB');
    cardB.dispatchEvent('click');
    await wait(60);

    assert.strictEqual(h.revokedUrls.length, 6, 'Home card click must revoke all 6 midA blobs, got ' + h.revokedUrls.length);
    const badCrossReqs = h.fileRequests.filter((r) => r.matterId === midB && r.name.startsWith('alpha_only_'));
    assert.strictEqual(badCrossReqs.length, 0, 'Home card click must clear state.files before renderPipelineView to avoid cross-matter filename requests');
    const keysAfterClick = Object.keys(h.app.state.photoBlobUrls);
    assert.strictEqual(keysAfterClick.length, 2, 'Expected 2 cached blobs for midB, got ' + keysAfterClick.length);
    assert.ok(keysAfterClick.every((k) => k.startsWith(midB + ':')), 'All cached blobs must belong to midB');

    // Clicking the already-active midB Home card again -> 0 revocations
    cardB.dispatchEvent('click');
    await wait(60);
    assert.strictEqual(h.revokedUrls.length, 6, 'Same-matter Home card click must revoke 0 additional blobs');

    // Queued & in-flight cancellation on Home card click
    const h2 = createHarness({
      matterFilesMap: { [midA]: makePhotos(8), [midB]: photosB },
      mattersList: [
        { matter_id: midA, nickname: 'Home A', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' },
        { matter_id: midB, nickname: 'Home B', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' }
      ],
      offlineMutations: [],
      autoResolveFiles: false
    });
    await h2.app.loadMatterDetail(midA);
    await flushMicrotasks();
    await h2.app.loadMatters();
    assert.strictEqual(h2.pendingFileResponses.length, 4);
    assert.strictEqual(h2.app.state.photoFetchQueue.length, 4);

    const staleMidA = h2.pendingFileResponses.slice();
    const cardB2 = h2.elements['tma-matters-list'].children.find((c) => c.dataset && c.dataset.matterId === midB);
    cardB2.dispatchEvent('click');
    await flushMicrotasks();
    assert.ok(
      h2.app.state.photoFetchQueue.every((q) => q.matterId !== midA),
      'Queued midA fetches must be cancelled on Home card click'
    );
    const createdBeforeStale = h2.createdUrls.length;
    staleMidA.forEach((r) => r.finish());
    await flushMicrotasks();
    assert.strictEqual(h2.createdUrls.length, createdBeforeStale, 'Late midA blobs must not create object URLs after Home card click');
  }

  // 7. UI handler: Intake form creation (#tma-intake-form submit) revokes prior blobs and
  //    cancels queued & in-flight prior fetches.
  {
    const midA = 'MAT-20261230-501';
    const midNew = 'MAT-20261230-502';
    const photosA = [
      { name: 'prior_intake_01.jpg', bytes: 4096 },
      { name: 'prior_intake_02.jpg', bytes: 4097 },
      { name: 'prior_intake_03.jpg', bytes: 4098 },
      { name: 'prior_intake_04.jpg', bytes: 4099 },
      { name: 'prior_intake_05.jpg', bytes: 4100 },
      { name: 'prior_intake_06.jpg', bytes: 4101 }
    ];
    const h = createHarness({
      matterFilesMap: { [midA]: photosA, [midNew]: [] },
      mattersList: [
        { matter_id: midA, nickname: 'Prior Matter', entity: 'FieldIT-WhiteLabel', isolated: true, selectedStage: '02c' }
      ],
      createdMatterId: midNew,
      offlineMutations: [],
      autoResolveFiles: true
    });
    await h.app.loadMatterDetail(midA);
    await wait(60);
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 6, 'Expected 6 cached blobs for midA before intake submit');

    h.elements['tma-intake-title'].value = 'New Substation';
    h.elements['tma-intake-scope'].value = 'Site survey scope';
    h.elements['tma-intake-form'].dispatchEvent('submit', { preventDefault: () => {} });
    await wait(80);

    assert.strictEqual(h.app.state.activeMatterId, midNew, 'Expected activeMatterId to switch to newly created matter');
    assert.strictEqual(h.revokedUrls.length, 6, 'Intake creation must revoke all 6 midA blobs, got ' + h.revokedUrls.length);
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 0, 'Expected 0 remaining blobs for empty new matter');
    const leakedReqs = h.fileRequests.filter((r) => r.matterId === midNew && r.name.startsWith('prior_intake_'));
    assert.strictEqual(leakedReqs.length, 0, 'Intake creation must not request prior-matter filenames under new matter ID');

    // Queued & in-flight cancellation on intake creation
    const h2 = createHarness({
      matterFilesMap: { [midA]: makePhotos(8), [midNew]: [] },
      createdMatterId: midNew,
      offlineMutations: [],
      autoResolveFiles: false
    });
    await h2.app.loadMatterDetail(midA);
    await flushMicrotasks();
    assert.strictEqual(h2.pendingFileResponses.length, 4);
    assert.strictEqual(h2.app.state.photoFetchQueue.length, 4);

    const staleMidA = h2.pendingFileResponses.slice();
    h2.elements['tma-intake-title'].value = 'New Substation 2';
    h2.elements['tma-intake-scope'].value = 'Scope 2';
    h2.elements['tma-intake-form'].dispatchEvent('submit', { preventDefault: () => {} });
    await wait(30);
    assert.strictEqual(h2.app.state.photoFetchQueue.length, 0, 'Queued midA fetches must be cancelled on intake creation');
    const createdBeforeStale = h2.createdUrls.length;
    staleMidA.forEach((r) => r.finish());
    await flushMicrotasks();
    assert.strictEqual(h2.createdUrls.length, createdBeforeStale, 'Late midA blobs must not create object URLs after intake creation');
  }

  // 8. Offline/failed /api/state detail fetch fallback & openConflictModal foreign-matter cleanup
  {
    const midA = 'MAT-20261230-601';
    const midB = 'MAT-20261230-602';
    const h = createHarness({
      matterFilesMap: { [midA]: makePhotos(4), [midB]: [] },
      failStateForMatter: { [midB]: true },
      offlineMutations: [],
      autoResolveFiles: true
    });
    await h.app.loadMatterDetail(midA);
    await wait(60);
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 4);

    // Failed /api/state (remote === null) still revokes stale prior-matter blobs using mid fallback
    await h.app.loadMatterDetail(midB);
    await wait(40);
    assert.strictEqual(h.revokedUrls.length, 4, 'Offline/failed loadMatterDetail must still revoke all 4 prior-matter blobs');
    assert.strictEqual(Object.keys(h.app.state.photoBlobUrls).length, 0);

    // openConflictModal accept_server switching to a different matter revokes prior blobs
    const h2 = createHarness({
      matterFilesMap: { [midA]: makePhotos(4), [midB]: [] },
      offlineMutations: [],
      autoResolveFiles: true
    });
    await h2.app.loadMatterDetail(midA);
    await wait(60);
    assert.strictEqual(Object.keys(h2.app.state.photoBlobUrls).length, 4);

    h2.sandbox.openConflictResolutionModal = (opts) => {
      if (opts && typeof opts.onResolved === 'function') {
        opts.onResolved({
          action: 'accept_server',
          state: { matter_id: midB, selectedStage: '02c' }
        });
      }
      return Promise.resolve({ action: 'accept_server', matterId: midB });
    };
    await h2.app.openConflictModal(null, midA);
    assert.strictEqual(h2.app.state.activeMatterId, midB);
    assert.strictEqual(h2.revokedUrls.length, 4, 'Conflict modal matter switch must revoke all 4 prior-matter blobs');
    assert.strictEqual(Object.keys(h2.app.state.photoBlobUrls).length, 0);
  }

  console.log('OK');
}

runAll().catch((err) => {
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
    assert proc.returncode == 0, f"Node VM photo queue test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert proc.stdout.strip() == "OK"


def test_tma_photo_preview_modal_back_stack_and_dismissal_cleanup() -> None:
    """Verify #tma-photo-preview-modal integrates with tg.BackButton LIFO stack and cleans up on all close paths."""
    node_bin = shutil.which("node")
    assert node_bin is not None, "node runtime is required for photo preview back stack test"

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
    contains(c) { return (el.className || '').split(/\s+/).includes(c); }
  };
}

const byId = {};
const docListeners = {};
let focusedEl = null;

function makeEl(tag, id) {
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id: id || '',
    className: '',
    value: '',
    src: '',
    alt: '',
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
      child.parentElement = this;
      this.children.push(child);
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
      const ev = Object.assign({ target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} }, extra || {});
      (this.listeners[evt] || []).slice().forEach((fn) => fn.call(this, ev));
    },
    click() { this.dispatch('click'); },
    focus() { focusedEl = this; },
    querySelector(sel) { return findAll(this, sel)[0] || null; },
    querySelectorAll(sel) { return findAll(this, sel); },
    closest() { return null; }
  };
  el.classList = makeClassList(el);
  if (id) byId[id] = el;
  return el;
}

function findAll(root, sel) {
  const out = [];
  (function walk(node) {
    if (!node || !node.children) return;
    for (const c of node.children) {
      if (
        (sel.startsWith('#') && c.id === sel.slice(1)) ||
        (sel.startsWith('.') && c.classList.contains(sel.slice(1))) ||
        c.tagName === sel.toUpperCase()
      ) {
        out.push(c);
      }
      walk(c);
    }
  })(root);
  return out;
}

const body = makeEl('body');
body.dataset.tmaApp = 'true';
[
  'tma-view-home', 'tma-view-pipeline', 'tma-view-intake', 'tma-view-status',
  'tma-matters-list', 'tma-matters-count', 'tma-pipeline-matter-select',
  'tma-pipeline-matter-title', 'tma-pipeline-entity-badge', 'tma-pipeline-iso-badge',
  'tma-stage-stepper', 'tma-stage-action-title', 'tma-btn-run-stage-action',
  'tma-btn-prev-stage', 'tma-btn-next-stage', 'tma-stage-action-notes',
  'tma-deliverables-list', 'tma-site-photos-list', 'tma-photo-count-text',
  'tma-photo-count-badge', 'tma-stage02c-photo-warning', 'tma-toast',
  'tma-auth-banner', 'tma-conflict-banner', 'tma-mode-pill', 'tma-mode-pill-text',
  'tma-preview-banner', 'tma-intake-title', 'tma-intake-scope'
].forEach((id) => {
  const el = makeEl('div', id);
  if (id.includes('banner') || id === 'tma-toast') el.hidden = true;
  body.appendChild(el);
});

const modal = makeEl('div', 'tma-photo-preview-modal');
modal.hidden = true;
modal.appendChild(makeEl('h2', 'tma-photo-preview-title'));
modal.appendChild(makeEl('span', 'tma-photo-preview-meta'));
modal.appendChild(makeEl('img', 'tma-photo-preview-img'));
modal.appendChild(makeEl('button', 'tma-photo-preview-close'));
modal.appendChild(makeEl('button', 'tma-photo-preview-done'));
modal.appendChild(makeEl('button', 'tma-photo-preview-prev'));
modal.appendChild(makeEl('button', 'tma-photo-preview-next'));
modal.appendChild(makeEl('span', 'tma-photo-preview-counter'));
modal.appendChild(makeEl('button', 'tma-photo-preview-delete'));
body.appendChild(modal);

const doc = {
  readyState: 'complete',
  body,
  documentElement: { dataset: {}, style: { setProperty() {} }, classList: makeClassList({ className: '' }) },
  get activeElement() { return focusedEl; },
  getElementById(id) { return byId[id] || null; },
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
    const ev = { key, preventDefault() {}, stopPropagation() {} };
    (docListeners.keydown || []).slice().forEach((fn) => fn(ev));
  }
};

let backClickCb = null;
let backVisible = false;
const storage = {};
const sandbox = {
  console, setTimeout, clearTimeout, URLSearchParams, Promise, JSON, Math, Date, Object, Array, Number, String, Boolean,
  document: doc,
  navigator: { onLine: true },
  location: { pathname: '/tma.html', search: '', hash: '', hostname: 'localhost', href: 'http://localhost/tma.html' },
  history: { replaceState() {} },
  localStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; },
    setItem(k, v) { storage[k] = String(v); },
    removeItem(k) { delete storage[k]; },
    key(i) { return Object.keys(storage)[i] || null; },
    get length() { return Object.keys(storage).length; }
  },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  Telegram: {
    WebApp: {
      initData: 'user=%7B%22id%22%3A55%7D&hash=abc',
      platform: 'android',
      ready() {},
      expand() {},
      onEvent() {},
      BackButton: {
        show() { backVisible = true; },
        hide() { backVisible = false; },
        onClick(fn) { backClickCb = fn; }
      },
      MainButton: { setText() {}, show() {}, hide() {}, onClick() {}, showProgress() {}, hideProgress() {} },
      HapticFeedback: { impactOccurred() {} }
    }
  },
  addEventListener() {}, removeEventListener() {}, dispatchEvent() {},
  fetch(url) {
    if (String(url).startsWith('/api/matters')) {
      return Promise.resolve({
        ok: true, status: 200, headers: { get: () => 'application/json' },
        json: () => Promise.resolve([{ matter_id: 'MAT-20261231-901', entity: 'SpatialOps', selectedStage: '02c' }]),
        text: () => Promise.resolve(JSON.stringify([{ matter_id: 'MAT-20261231-901', entity: 'SpatialOps', selectedStage: '02c' }]))
      });
    }
    return Promise.resolve({
      ok: true, status: 200, headers: { get: () => 'application/json' },
      json: () => Promise.resolve({ matter_id: 'MAT-20261231-901', files: [{ name: 'site_photo_01.jpg', bytes: 2048 }] }),
      text: () => Promise.resolve(JSON.stringify({ matter_id: 'MAT-20261231-901', files: [{ name: 'site_photo_01.jpg', bytes: 2048 }] }))
    });
  }
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.self = sandbox;

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(corePath, 'utf8'), sandbox, { filename: 'flightdeck-core.js' });
vm.runInContext(fs.readFileSync(tmaAppPath, 'utf8'), sandbox, { filename: 'flightdeck-tma-app.js' });

(async () => {
  await new Promise((r) => setTimeout(r, 30));
  const app = sandbox.FlightDeckTmaApp;
  app.state.activeMatterId = 'MAT-20261231-901';
  app.state.files = [{ name: 'site_photo_01.jpg', bytes: 2048 }];
  app.state.photoPreviewCache['MAT-20261231-901:site_photo_01.jpg'] = 'data:image/jpeg;base64,/9j/4AAQ';
  app.switchView('pipeline');
  assert.strictEqual(app.state.view, 'pipeline');
  assert.deepStrictEqual(Array.from(app.state.viewHistory), ['home']);

  const trigger = makeEl('button');
  // 1. Open photo preview -> BackButton closes modal without changing view or popping viewHistory
  app.openPhotoPreviewModal(0, trigger);
  assert.strictEqual(modal.hidden, false);
  assert.strictEqual(app.hasOpenOverlay(), true);
  assert.strictEqual(backVisible, true);

  backClickCb();
  assert.strictEqual(modal.hidden, true, 'tg.BackButton must close #tma-photo-preview-modal');
  assert.strictEqual(app.hasOpenOverlay(), false);
  assert.strictEqual(app.state.view, 'pipeline', 'state.view must stay pipeline');
  assert.deepStrictEqual(Array.from(app.state.viewHistory), ['home'], 'state.viewHistory must stay intact');

  // 2. Close button dismissal removes entry from back stack
  app.openPhotoPreviewModal(0, trigger);
  byId['tma-photo-preview-close'].click();
  assert.strictEqual(modal.hidden, true);
  assert.strictEqual(app.hasOpenOverlay(), false);

  // 3. Backdrop click dismissal removes entry from back stack
  app.openPhotoPreviewModal(0, trigger);
  modal.dispatch('click', { target: modal });
  assert.strictEqual(modal.hidden, true);
  assert.strictEqual(app.hasOpenOverlay(), false);

  // 4. Escape key dismissal removes entry from back stack
  app.openPhotoPreviewModal(0, trigger);
  doc.dispatchKeydown('Escape');
  assert.strictEqual(modal.hidden, true);
  assert.strictEqual(app.hasOpenOverlay(), false);

  // 5. Subsequent BackButton navigates back to home normally
  backClickCb();
  assert.strictEqual(app.state.view, 'home');
  assert.strictEqual(backVisible, false);

  console.log('OK');
})().catch((err) => {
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
    assert proc.returncode == 0, f"Photo preview back stack test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert proc.stdout.strip() == "OK"

