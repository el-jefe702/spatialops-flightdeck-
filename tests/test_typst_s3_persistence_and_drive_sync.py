"""Tests for Typst S3 artifact persistence, s3:// Drive catalog sync, and tenant-scoped Stage 05 bundle URLs."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
import threading
import types
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02c_04  # noqa: E402
import typst_runner  # noqa: E402


class _FakeHandler:
    def __init__(self, path: str = "", tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.payload: Any = None
        self.wfile = io.BytesIO()

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.headers_out[key] = value

    def end_headers(self) -> None:
        return None

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


class _FakeClientError(Exception):
    def __init__(self, code: str = "404") -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": 404}}


class _FakeS3Client:
    """In-memory S3 client implementing the boto3 subset used by doc_helpers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.buckets: dict[str, dict[str, bytes]] = {}
        self.put_keys: list[str] = []

    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        with self._lock:
            self.buckets.setdefault(Bucket, {})
        return {}

    def create_bucket(self, Bucket: str, **_kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self.buckets.setdefault(Bucket, {})
        return {}

    def put_object(
        self,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str = "application/octet-stream",
        Metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.buckets.setdefault(Bucket, {})[Key] = bytes(Body)
            self.put_keys.append(Key)
        return {}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        with self._lock:
            bucket_map = self.buckets.get(Bucket, {})
            if Key not in bucket_map:
                raise _FakeClientError("NoSuchKey")
            raw = bucket_map[Key]
        return {"Body": io.BytesIO(raw)}

    def get_paginator(self, op_name: str) -> Any:
        assert op_name == "list_objects_v2"
        client = self

        class _Paginator:
            def paginate(self, Bucket: str, Prefix: str = "") -> list[dict[str, Any]]:
                with client._lock:
                    bucket_map = client.buckets.get(Bucket, {})
                    contents = [
                        {
                            "Key": k,
                            "Size": len(v),
                            "LastModified": dt.datetime(2026, 12, 28, 12, 0, 0, tzinfo=dt.UTC),
                        }
                        for k, v in sorted(bucket_map.items())
                        if k.startswith(Prefix)
                    ]
                return [{"Contents": contents}]

        return _Paginator()


def _init_temp_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, s3_enabled: bool) -> tuple[Path, _FakeS3Client | None]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_path))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(tmp_path / "tenant_assets"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    doc_helpers.reset_storage_cache()
    db.reset_init_state()
    db.init_db()

    if s3_enabled:
        monkeypatch.setenv("S3_BUCKET", "flightdeck-test-bucket")
        monkeypatch.setenv("S3_ENDPOINT_URL", "http://minio:9000")
        if "botocore" not in sys.modules:
            botocore_mod = types.ModuleType("botocore")
            botocore_exc_mod = types.ModuleType("botocore.exceptions")
            botocore_exc_mod.ClientError = _FakeClientError
            botocore_mod.exceptions = botocore_exc_mod
            monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
            monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)
        fake_s3 = _FakeS3Client()
        monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: fake_s3)
        return data_dir, fake_s3

    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_ENDPOINT_URL", raising=False)
    return data_dir, None


def _install_mock_compile_typst(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_compile_typst(
        typ_path: str,
        output_pdf: str,
        brand: str,
        *,
        build_log_path: str | None = None,
        **kwargs: Any,
    ) -> typst_runner.CompileResult:
        out = Path(output_pdf)
        out.parent.mkdir(parents=True, exist_ok=True)
        pdf_raw = f"%PDF-1.7\n% mock {Path(typ_path).name} {brand}\n%%EOF\n".encode("utf-8")
        out.write_bytes(pdf_raw)
        if build_log_path:
            blp = Path(build_log_path)
            blp.parent.mkdir(parents=True, exist_ok=True)
            blp.write_text(
                json.dumps({"template": os.path.basename(typ_path), "brand": brand, "warnings": []}),
                encoding="utf-8",
            )
        return typst_runner.TypstCompileResult(
            typst_version="typst 0.15.1 (mock)",
            entity=brand,
            exit_code=0,
            pdf_path=str(out),
            pdf_bytes=len(pdf_raw),
            pdf_sha256=hashlib.sha256(pdf_raw).hexdigest(),
            warnings=[],
            warning_count=0,
            stderr="",
            stdout="",
            build_log_path=build_log_path,
        )

    monkeypatch.setattr(typst_runner, "compile_typst", _fake_compile_typst)


def test_all_five_typst_endpoints_persist_to_s3_and_serve_http_200(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, fake_s3 = _init_temp_env(monkeypatch, tmp_path, s3_enabled=True)
    assert fake_s3 is not None
    _install_mock_compile_typst(monkeypatch)

    tid = "tenant-s3-acme"
    mid = "MAT-20261228-101"
    db.create_matter(
        tid,
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="S3 Persistence Verification",
        intake_summary="Verify all five Typst endpoints persist to S3.",
    )
    db.update_state(
        tid,
        {
            "matter_id": mid,
            "gates": {"03-m1": "APPROVED", "02": "PASS", "02c": "PASS", "03-m2": "PASS"},
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    endpoints: list[tuple[str, dict[str, Any]]] = [
        (
            "/api/templates/letterhead/compile",
            {
                "matter_id": mid,
                "entity": "SpatialOps",
                "payload": {
                    "subject": "S3 Letterhead Verification",
                    "sender": {"name": "Ops Lead"},
                    "recipient": {"name": "Client Contact"},
                    "paragraphs": ["Persisted cleanly to MinIO S3."],
                },
            },
        ),
        (
            "/api/templates/compile",
            {
                "matter_id": mid,
                "template": "field_runsheet",
                "entity": "SpatialOps",
                "payload": {
                    "site_name": "Austin IDF-01",
                    "technician": "Field Tech",
                },
            },
        ),
        (
            "/api/stage01/discovery_brief",
            {
                "matter_id": mid,
                "entity": "SpatialOps",
                "payload": {"client_name": "Acme Corp"},
            },
        ),
        (
            "/api/stage03m1/quote_sow",
            {
                "matter_id": mid,
                "entity": "SpatialOps",
                "payload": {"client_name": "Acme Corp"},
            },
        ),
        (
            "/api/stage04/handoff_signoff",
            {
                "matter_id": mid,
                "entity": "SpatialOps",
                "payload": {"client_name": "Acme Corp"},
            },
        ),
    ]

    expected_pdf_files: list[str] = []
    for route_path, req_body in endpoints:
        h = _FakeHandler(route_path, tenant_id=tid)
        handled = routes_stage02c_04.handle_post_stage02c_04(h, route_path, req_body)
        assert handled is True, f"{route_path} was not handled"
        assert h.status_code == 200, f"{route_path} failed: {h.status_code} {h.payload}"

        pdf_file = h.payload["pdf_file"]
        meta_file = h.payload["meta_file"]
        pdf_url = h.payload["pdf_url"]
        build_log_file = pdf_file[:-4] + "_build_log.json"
        expected_pdf_files.append(pdf_file)

        assert pdf_url.startswith("/api/stage02/file?")
        assert f"tenant_id={urllib.parse.quote(tid)}" in pdf_url
        assert f"matter_id={urllib.parse.quote(mid)}" in pdf_url

        # Verify PDF, sidecar .meta.json, and build log are in S3 and visible via list_matter_objects
        listed_names = {item["name"] for item in doc_helpers.list_matter_objects(mid, tenant_id=tid)}
        assert pdf_file in listed_names, f"{pdf_file} missing from S3 listing for {route_path}"
        assert meta_file in listed_names, f"{meta_file} missing from S3 listing for {route_path}"
        assert build_log_file in listed_names, f"{build_log_file} missing from S3 listing for {route_path}"

        # Verify GET /api/stage02/file serves HTTP 200 with exact PDF bytes
        h_get = _FakeHandler(pdf_url, tenant_id=tid)
        routes_get.handle_get(h_get)
        assert h_get.status_code == 200, f"GET {pdf_url} returned {h_get.status_code}"
        pdf_body = h_get.wfile.getvalue()
        assert pdf_body.startswith(b"%PDF-1.7")
        assert len(pdf_body) == h.payload["pdf_bytes"]
        assert hashlib.sha256(pdf_body).hexdigest() == h.payload["pdf_sha256"]

        # Verify sidecar JSON parses cleanly from S3
        sidecar_raw = doc_helpers.get_matter_bytes(mid, meta_file, tenant_id=tid)
        assert sidecar_raw is not None
        sidecar_obj = json.loads(sidecar_raw.decode("utf-8"))
        assert sidecar_obj["pdf_sha256"] == h.payload["pdf_sha256"]
        assert sidecar_obj["tenant_id"] == tid

    # Verify zero orphaned local PDFs/meta/build_logs accumulated under tenant dir in S3 mode
    tdir = data_dir / "tenants" / tid
    orphaned_local_files = [
        p for p in tdir.rglob("*") if p.is_file() and p.name.endswith((".pdf", ".meta.json", "_build_log.json"))
    ]
    assert orphaned_local_files == [], f"Found orphaned local files in S3 mode: {orphaned_local_files}"
    assert len(expected_pdf_files) == 5


def test_persist_typst_artifacts_local_mode_writes_root_and_workspace_copies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, _ = _init_temp_env(monkeypatch, tmp_path, s3_enabled=False)
    _install_mock_compile_typst(monkeypatch)

    tid = "internal"
    mid = "MAT-20261228-102"
    db.create_matter(tid, mid, entity="SpatialOps", nickname="Local Mode Compat")

    # Test dynamic template endpoint in local mode
    h = _FakeHandler("/api/templates/compile", tenant_id=tid)
    assert (
        routes_stage02c_04.handle_post_stage02c_04(
            h,
            "/api/templates/compile",
            {
                "matter_id": mid,
                "template": "field_runsheet",
                "entity": "SpatialOps",
                "payload": {"site_name": "Local Site"},
            },
        )
        is True
    )
    assert h.status_code == 200
    pdf_file = h.payload["pdf_file"]
    meta_file = h.payload["meta_file"]
    build_log_file = pdf_file[:-4] + "_build_log.json"

    tdir = data_dir / "tenants" / tid
    mdir = tdir / mid
    for fname in (pdf_file, meta_file, build_log_file):
        assert (tdir / fname).is_file(), f"Missing root copy {fname} in local mode"
        assert (mdir / fname).is_file(), f"Missing workspace copy {fname} in local mode"

    # Test lifecycle endpoint in local mode
    h_lc = _FakeHandler("/api/stage01/discovery_brief", tenant_id=tid)
    assert (
        routes_stage02c_04.handle_post_stage02c_04(
            h_lc,
            "/api/stage01/discovery_brief",
            {"matter_id": mid, "entity": "SpatialOps", "payload": {"client_name": "Local Client"}},
        )
        is True
    )
    assert h_lc.status_code == 200
    lc_pdf = h_lc.payload["pdf_file"]
    lc_meta = h_lc.payload["meta_file"]
    lc_log = lc_pdf[:-4] + "_build_log.json"
    for fname in (lc_pdf, lc_meta, lc_log):
        assert (tdir / fname).is_file(), f"Missing lifecycle root copy {fname} in local mode"
        assert (mdir / fname).is_file(), f"Missing lifecycle workspace copy {fname} in local mode"

    # GET /api/stage02/file returns HTTP 200 in local mode
    h_get = _FakeHandler(h_lc.payload["pdf_url"], tenant_id=tid)
    routes_get.handle_get(h_get)
    assert h_get.status_code == 200
    assert h_get.wfile.getvalue().startswith(b"%PDF-1.7")


def test_sync_drive_catalog_serializes_in_memory_manifest_for_s3_uri_and_preserves_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GDRIVE_ACCESS_TOKEN", "test-drive-token-123")
    monkeypatch.delenv("N8N_PUSH_WEBHOOK_URL", raising=False)

    captured_requests: list[bytes] = []

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def read(self) -> bytes:
            return json.dumps({"id": "drive-file-999"}).encode("utf-8")

    def _fake_urlopen(req: Any, timeout: int = 12) -> _FakeResp:
        captured_requests.append(bytes(req.data))
        return _FakeResp()

    monkeypatch.setattr(integrations.urllib.request, "urlopen", _fake_urlopen)

    manifest = {
        "matter_id": "MAT-20261228-103",
        "tenant_id": "internal",
        "entity": "SpatialOps",
        "isolated": False,
        "artifacts": ["MAT-20261228-103_Discovery_Brief_v1.1.pdf"],
    }
    s3_uri = "s3://flightdeck-artifacts/tenants/internal/MAT-20261228-103/MAT-20261228-103_manifest_v1.1.json"

    res = integrations.sync_drive_catalog(manifest, s3_uri, isolated=False)
    assert res == {"mode": "gdrive_api", "file_id": "drive-file-999"}
    assert len(captured_requests) == 1
    body_text = captured_requests[0].decode("utf-8")
    assert '"name": "MAT-20261228-103_manifest_v1.1.json"' in body_text
    assert '"MAT-20261228-103_Discovery_Brief_v1.1.pdf"' in body_text

    # Non-existent local path also falls back to in-memory JSON serialization without FileNotFoundError
    res_missing = integrations.sync_drive_catalog(manifest, "/does/not/exist/manifest_v1.1.json", isolated=False)
    assert res_missing == {"mode": "gdrive_api", "file_id": "drive-file-999"}
    assert len(captured_requests) == 2

    # Client-isolated and Qdrant-blocked gates must still block Drive upload with zero HTTP calls
    for blocked_kwargs in (
        {"manifest": manifest, "isolated": True},
        {"manifest": {**manifest, "qdrant_firewall": "BLOCKED"}, "isolated": False},
        {"manifest": {**manifest, "is_external_tenant": True}, "isolated": False},
    ):
        blocked = integrations.sync_drive_catalog(
            blocked_kwargs["manifest"],
            s3_uri,
            isolated=blocked_kwargs["isolated"],
        )
        assert blocked["mode"] == "blocked_client_isolated"
        assert blocked["status"] == "BLOCKED"
    assert len(captured_requests) == 2


def test_stage05_bundle_urls_preserve_tenant_id_in_shell_and_core_js() -> None:
    shell_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-shell.js"
    ).read_text(encoding="utf-8")
    core_js = (
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-core.js"
    ).read_text(encoding="utf-8")

    bundle_re = re.compile(
        r"withTenantUrl\(\s*'/api/stage05/bundle\?matter_id='\s*\+\s*encodeURIComponent\("
    )
    assert bundle_re.search(shell_js), "flightdeck-shell.js must wrap /api/stage05/bundle in withTenantUrl(...)"
    assert bundle_re.search(core_js), "flightdeck-core.js must wrap /api/stage05/bundle in withTenantUrl(...)"
    # Ensure no raw unwrapped /api/stage05/bundle?matter_id= assignment remains in either file
    raw_re = re.compile(r"\.href\s*=\s*'/api/stage05/bundle\?matter_id=")
    assert not raw_re.search(shell_js), "Found unwrapped /api/stage05/bundle href in flightdeck-shell.js"
    assert not raw_re.search(core_js), "Found unwrapped /api/stage05/bundle href in flightdeck-core.js"


def test_stage02c_stage03m2_and_stage02_batch_uploads_run_concurrently_in_s3_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import time
    import routes_stage02

    _data_dir, fake_s3 = _init_temp_env(monkeypatch, tmp_path, s3_enabled=True)
    assert fake_s3 is not None
    _install_mock_compile_typst(monkeypatch)

    sleep_s = 0.06
    orig_put_key_bytes = doc_helpers.put_key_bytes
    in_flight_lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    upload_intervals: list[tuple[float, float]] = []

    def _reset_upload_metrics() -> None:
        nonlocal in_flight, max_in_flight
        with in_flight_lock:
            in_flight = 0
            max_in_flight = 0
            upload_intervals.clear()

    def _merged_active_duration(intervals: list[tuple[float, float]]) -> float:
        if not intervals:
            return 0.0
        merged: list[list[float]] = []
        for start, end in sorted(intervals):
            if not merged or start > merged[-1][1]:
                merged.append([start, end])
            elif end > merged[-1][1]:
                merged[-1][1] = end
        return sum(end - start for start, end in merged)

    def _upload_timing_summary() -> tuple[float, float, int]:
        with in_flight_lock:
            snapshot = list(upload_intervals)
        serial_s = sum(end - start for start, end in snapshot)
        active_s = _merged_active_duration(snapshot)
        return active_s, serial_s, len(snapshot)

    def _delayed_put_key_bytes(key: str, data: bytes, content_type: str | None = None) -> dict[str, Any]:
        nonlocal in_flight, max_in_flight
        t_start = time.perf_counter()
        with in_flight_lock:
            in_flight += 1
            if in_flight > max_in_flight:
                max_in_flight = in_flight
        try:
            time.sleep(sleep_s)
            return orig_put_key_bytes(key, data, content_type=content_type)
        finally:
            t_end = time.perf_counter()
            with in_flight_lock:
                in_flight -= 1
                upload_intervals.append((t_start, t_end))

    monkeypatch.setattr(doc_helpers, "put_key_bytes", _delayed_put_key_bytes)

    gmail_calls: list[tuple[dict[str, Any], str]] = []

    def _fake_create_gmail_draft(draft_payload: dict[str, Any], attachment_path: str) -> dict[str, Any]:
        gmail_calls.append((draft_payload, attachment_path))
        return {"mode": "mock_gmail", "status": "STAGED"}

    monkeypatch.setattr(integrations, "create_gmail_draft", _fake_create_gmail_draft)

    tid = "tenant-s3-batch"
    mid = "MAT-20261230-301"
    db.create_matter(
        tid,
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="Batch Parallel Test",
        intake_summary="Vertical laser cut jewelry stand",
    )
    db.update_state(
        tid,
        {
            "matter_id": mid,
            "gates": {"01": "LOCKED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m1": "APPROVED"},
            "quote_usd": 1200.0,
            "full_value_usd": 1200.0,
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    # 1. Stage 02 generate (.scad + .svg uploaded concurrently via put_matter_batch)
    _reset_upload_metrics()
    h_s02 = _FakeHandler("/api/stage02/generate", tenant_id=tid)
    assert routes_stage02.handle_post_stage02(h_s02, "/api/stage02/generate", {"matter_id": mid}) is True
    assert h_s02.status_code == 200, f"Stage 02 generate failed: {h_s02.status_code} {h_s02.payload}"
    assert max_in_flight >= 2, "Expected .scad and .svg uploads to overlap concurrently"
    s02_active_s, s02_serial_s, s02_puts = _upload_timing_summary()
    assert s02_puts >= 2
    assert s02_active_s < s02_serial_s * 0.85, (
        f"Stage 02 uploads appear serial (active={s02_active_s:.3f}s vs serial={s02_serial_s:.3f}s)"
    )
    s02_listed = {item["name"] for item in doc_helpers.list_matter_objects(mid, tenant_id=tid)}
    assert any(name.endswith(".scad") for name in s02_listed)
    assert any(name.endswith(".svg") for name in s02_listed)

    # 2. Stage 02c compile (PDF + build_log + .meta.json uploaded concurrently)
    _reset_upload_metrics()
    h_02c = _FakeHandler("/api/stage02c/compile", tenant_id=tid)
    assert routes_stage02c_04.handle_post_stage02c_04(h_02c, "/api/stage02c/compile", {"matter_id": mid}) is True
    assert h_02c.status_code == 200, f"Stage 02c compile failed: {h_02c.status_code} {h_02c.payload}"
    assert max_in_flight >= 2, "Expected Stage 02c PDF/log/meta uploads to overlap concurrently"
    s02c_active_s, s02c_serial_s, s02c_puts = _upload_timing_summary()
    assert s02c_puts >= 3
    assert s02c_active_s < s02c_serial_s * 0.80, (
        f"Stage 02c uploads appear serial (active={s02c_active_s:.3f}s vs serial={s02c_serial_s:.3f}s)"
    )
    s02c_listed = {item["name"] for item in doc_helpers.list_matter_objects(mid, tenant_id=tid)}
    pdf_02c = h_02c.payload["pdf_file"]
    assert pdf_02c in s02c_listed
    assert pdf_02c[:-4] + ".meta.json" in s02c_listed
    assert h_02c.payload["build_log"] in s02c_listed

    # 3. Stage 03-M2 invoice (pre-compile .typ + 4 concurrent post-compile PUTs + S3 URI passed to Gmail draft)
    _reset_upload_metrics()
    h_inv = _FakeHandler("/api/stage03m2/invoice", tenant_id=tid)
    assert routes_stage02c_04.handle_post_stage02c_04(h_inv, "/api/stage03m2/invoice", {"matter_id": mid}) is True
    assert h_inv.status_code == 200, f"Stage 03-M2 invoice failed: {h_inv.status_code} {h_inv.payload}"
    assert max_in_flight >= 2, "Expected Stage 03-M2 post-compile 4 uploads to overlap concurrently"
    # Isolate S3 upload wall-clock time (1 pre-compile PUT + 1 parallel batch RTT ~= 2 RTTs vs 5 serial RTTs)
    # from Typst compilation, DB I/O, and xdist worker CPU contention.
    inv_active_s, inv_serial_s, inv_puts = _upload_timing_summary()
    assert inv_puts == 5, f"Expected 5 S3 PUTs for Stage 03-M2 invoice, got {inv_puts}"
    assert inv_active_s < inv_serial_s * 0.80, (
        f"Stage 03-M2 invoice uploads appear serial (active={inv_active_s:.3f}s vs serial={inv_serial_s:.3f}s)"
    )

    inv_pdf = h_inv.payload["invoice_pdf"]
    inv_stem = inv_pdf[:-4]
    inv_listed = {item["name"] for item in doc_helpers.list_matter_objects(mid, tenant_id=tid)}
    for expected_name in (
        f"{inv_stem}.typ",
        inv_pdf,
        f"{inv_stem}_build_log.json",
        f"{inv_stem}.meta.json",
        f"{inv_stem}_gmail_draft.json",
    ):
        assert expected_name in inv_listed, f"Missing {expected_name} in S3 after Stage 03-M2"

    assert len(gmail_calls) == 1
    assert gmail_calls[0][1] == f"s3://flightdeck-test-bucket/{doc_helpers.matter_object_key(mid, inv_pdf, tenant_id=tid)}"

    # 4. Stage 03-M2 compile failure must still keep the pre-compile .typ file in S3
    mid_fail = "MAT-20261230-302"
    db.create_matter(tid, mid_fail, entity="SpatialOps", isolated=False, nickname="Invoice Compile Fail")
    db.update_state(
        tid,
        {
            "matter_id": mid_fail,
            "gates": {"01": "LOCKED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m1": "APPROVED"},
            "quote_usd": 500.0,
            "full_value_usd": 500.0,
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    def _boom_compile(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("mock compile failure")

    monkeypatch.setattr(typst_runner, "compile_typst", _boom_compile)
    h_fail = _FakeHandler("/api/stage03m2/invoice", tenant_id=tid)
    assert routes_stage02c_04.handle_post_stage02c_04(h_fail, "/api/stage03m2/invoice", {"matter_id": mid_fail}) is True
    assert h_fail.status_code == 500
    fail_listed = {item["name"] for item in doc_helpers.list_matter_objects(mid_fail, tenant_id=tid)}
    assert any(name.endswith(".typ") for name in fail_listed), "Pre-compile .typ must be preserved on compile failure"
    assert not any(name.endswith(".pdf") for name in fail_listed)


def test_stage02c_stage03m2_and_stage02_local_mode_parity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import routes_stage02

    data_dir, _ = _init_temp_env(monkeypatch, tmp_path, s3_enabled=False)
    _install_mock_compile_typst(monkeypatch)

    gmail_calls: list[tuple[dict[str, Any], str]] = []
    monkeypatch.setattr(
        integrations,
        "create_gmail_draft",
        lambda payload, path: (gmail_calls.append((payload, path)) or {"mode": "mock_gmail", "status": "STAGED"}),
    )

    tid = "internal"
    mid = "MAT-20261230-303"
    db.create_matter(
        tid,
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="Local Parity Test",
        intake_summary="Vertical laser cut jewelry stand",
    )
    db.update_state(
        tid,
        {
            "matter_id": mid,
            "gates": {"01": "LOCKED", "02": "FILES_PRODUCED", "02c": "PASS", "03-m1": "APPROVED"},
            "quote_usd": 900.0,
            "full_value_usd": 900.0,
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    tdir = data_dir / "tenants" / tid
    mdir = tdir / mid

    # 1. Stage 02 generate writes .scad and .svg into workspace scope
    h_s02 = _FakeHandler("/api/stage02/generate", tenant_id=tid)
    assert routes_stage02.handle_post_stage02(h_s02, "/api/stage02/generate", {"matter_id": mid}) is True
    assert h_s02.status_code == 200
    assert any(p.name.endswith(".scad") for p in mdir.iterdir())
    assert any(p.name.endswith(".svg") for p in mdir.iterdir())

    # 2. Stage 02c compile writes root+workspace for PDF & meta, workspace for build_log
    h_02c = _FakeHandler("/api/stage02c/compile", tenant_id=tid)
    assert routes_stage02c_04.handle_post_stage02c_04(h_02c, "/api/stage02c/compile", {"matter_id": mid}) is True
    assert h_02c.status_code == 200
    pdf_02c = h_02c.payload["pdf_file"]
    meta_02c = pdf_02c[:-4] + ".meta.json"
    log_02c = h_02c.payload["build_log"]
    assert (tdir / pdf_02c).is_file() and (mdir / pdf_02c).is_file()
    assert (tdir / pdf_02c).read_bytes() == (mdir / pdf_02c).read_bytes()
    assert (tdir / meta_02c).is_file() and (mdir / meta_02c).is_file()
    assert (tdir / meta_02c).read_bytes() == (mdir / meta_02c).read_bytes()
    assert (mdir / log_02c).is_file()

    # 3. Stage 03-M2 invoice writes root+workspace for PDF, workspace for build_log, root for .typ/.meta.json/draft
    h_inv = _FakeHandler("/api/stage03m2/invoice", tenant_id=tid)
    assert routes_stage02c_04.handle_post_stage02c_04(h_inv, "/api/stage03m2/invoice", {"matter_id": mid}) is True
    assert h_inv.status_code == 200
    inv_pdf = h_inv.payload["invoice_pdf"]
    inv_stem = inv_pdf[:-4]
    assert (tdir / inv_pdf).is_file() and (mdir / inv_pdf).is_file()
    assert (tdir / inv_pdf).read_bytes() == (mdir / inv_pdf).read_bytes()
    assert (mdir / f"{inv_stem}_build_log.json").is_file()
    assert (tdir / f"{inv_stem}.typ").is_file()
    assert (tdir / f"{inv_stem}.meta.json").is_file()
    assert (tdir / f"{inv_stem}_gmail_draft.json").is_file()
    assert len(gmail_calls) == 1
    assert gmail_calls[0][1] == str(tdir / inv_pdf)
