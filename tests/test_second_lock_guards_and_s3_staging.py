"""Unit tests for second-STATE_LOCK guard checks, batch print-pack guards, and S3 staging/persistence."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import sys
import threading
import time
import types
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import branding
import db
import doc_helpers
import job_runner
import print_pack
import routes_get
import routes_stage02
import routes_stage02c_04
import typst_runner
import zola_runner


class _DummyHandler:
    def __init__(self, path: str = "", tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.headers_out[key] = value

    def end_headers(self) -> None:
        return None

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload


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

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        with self._lock:
            bucket_map = self.buckets.get(Bucket, {})
            if Key not in bucket_map:
                raise _FakeClientError("404")
            raw = bucket_map[Key]
        return {"ContentLength": len(raw)}

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        with self._lock:
            self.buckets.setdefault(Bucket, {}).pop(Key, None)
        return {}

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
                            "LastModified": dt.datetime(2026, 12, 29, 12, 0, 0, tzinfo=dt.UTC),
                        }
                        for k, v in sorted(bucket_map.items())
                        if k.startswith(Prefix)
                    ]
                return [{"Contents": contents}]

        return _Paginator()


def _init_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, s3_enabled: bool = False
) -> tuple[Path, _FakeS3Client | None]:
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
            setattr(botocore_exc_mod, "ClientError", _FakeClientError)
            setattr(botocore_mod, "exceptions", botocore_exc_mod)
            monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
            monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)
        fake_s3 = _FakeS3Client()
        monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: fake_s3)
        return data_dir, fake_s3

    for key in ("S3_BUCKET", "FLIGHTDECK_S3_BUCKET", "S3_ENDPOINT_URL", "FLIGHTDECK_S3_ENDPOINT_URL"):
        monkeypatch.delenv(key, raising=False)
    return data_dir, None


def _seed_matter(
    mid: str,
    *,
    gates: dict[str, str],
    frozen: bool = False,
    entity: str = "SpatialOps",
) -> dict[str, Any]:
    db.create_matter("internal", mid)
    return db.update_state(
        "internal",
        {
            "matter_id": mid,
            "entity": entity,
            "nickname": f"Matter {mid}",
            "intake_summary": "Precision telemetry enclosure",
            "isolated": False,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 300.0,
            "quote_usd": 225.0,
            "gates": gates,
            "frozenRelease": frozen,
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )


def _wait_for_job(job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = job_runner.get_job(job_id, tenant_id="internal")
        if last and last.get("status") in ("succeeded", "failed", "canceled"):
            return last
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s (last={last})")


def _make_fake_compile_typst(on_compile: Any = None):
    def _fake_compile_typst(
        typ_path: str,
        output_pdf: str,
        brand: str,
        *,
        build_log_path: str | None = None,
        **kwargs: Any,
    ) -> typst_runner.TypstCompileResult:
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
        if on_compile is not None:
            on_compile(typ_path, output_pdf, kwargs)
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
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

    return _fake_compile_typst


# ---------------------------------------------------------------------------
# 1. Second-lock TOCTOU guards across all six mutating routes
# ---------------------------------------------------------------------------


def test_stage02_delete_second_lock_rejects_after_concurrent_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    mid = "MAT-20261229-001"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})
    doc_helpers.put_matter_text(mid, "notes.txt", "draft", tenant_id="internal")

    real_delete = doc_helpers.delete_matter_object

    def _delete_and_freeze(matter_id: str, filename: str, *, tenant_id: str | None = None) -> bool:
        res = real_delete(matter_id, filename, tenant_id=tenant_id)
        db.update_state("internal", {"matter_id": mid, "frozenRelease": True})
        return res

    monkeypatch.setattr(doc_helpers, "delete_matter_object", _delete_and_freeze)
    h = _DummyHandler("/api/stage02/delete")
    routes_stage02.handle_post_stage02(h, "/api/stage02/delete", {"matter_id": mid, "name": "notes.txt"})

    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert not any("deleted notes.txt" in str(ev) for ev in persisted.get("events", []))


def test_stage02c_zola_site_build_success_path_rejects_after_concurrent_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    mid = "MAT-20261229-002"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    def _fake_build_zola(out_dir: str, *args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        index_html = out_path / "index.html"
        index_html.write_text("<html><body>ok</body></html>", encoding="utf-8")
        # Freeze matter concurrently before second STATE_LOCK
        db.update_state("internal", {"matter_id": mid, "frozenRelease": True})
        return zola_runner.ZolaBuildResult(
            zola_version="0.23.6",
            entity="SpatialOps",
            exit_code=0,
            output_dir=out_dir,
            file_count=1,
            total_bytes=index_html.stat().st_size,
            index_sha256=hashlib.sha256(index_html.read_bytes()).hexdigest(),
            manifest_sha256="a" * 64,
            files=[],
        )

    monkeypatch.setattr(zola_runner, "build_zola_site", _fake_build_zola)

    # Sync call returns HTTP 409
    h = _DummyHandler("/api/stage02c/compile-site")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert not any("compiled static site" in str(ev) for ev in persisted.get("events", []))


def test_stage02c_zola_site_build_failure_path_rejects_after_concurrent_hard_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    mid = "MAT-20261229-003"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    def _failing_build_zola(*args: Any, **kwargs: Any) -> Any:
        db.record_hard_failure("internal", mid, "Operator failed Gate 02 mid-Zola")
        raise RuntimeError("zola exploded")

    monkeypatch.setattr(zola_runner, "build_zola_site", _failing_build_zola)

    # Sync failure path returns HTTP 409 instead of recording failure event on frozen/failed matter
    h = _DummyHandler("/api/stage02c/compile-site")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage02c/compile-site", {"matter_id": mid})
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert not any("static site build failed" in str(ev) for ev in persisted.get("events", []))


def test_stage02c_zola_site_build_async_fails_job_with_409_payload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    mid = "MAT-20261229-004"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    def _failing_build_zola(*args: Any, **kwargs: Any) -> Any:
        db.update_state("internal", {"matter_id": mid, "frozenRelease": True})
        raise RuntimeError("zola async failure")

    monkeypatch.setattr(zola_runner, "build_zola_site", _failing_build_zola)

    h = _DummyHandler("/api/stage02c/compile-site")
    routes_stage02c_04.handle_post_stage02c_04(
        h, "/api/stage02c/compile-site", {"matter_id": mid, "async": True}
    )
    assert h.status_code == 202
    finished = _wait_for_job(h.json_body["job_id"])
    assert finished["status"] == "failed"
    assert isinstance(finished.get("result"), dict)
    assert finished["result"]["error"] == "MATTER_FROZEN"


def test_letterhead_compile_second_lock_rejects_after_concurrent_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    mid = "MAT-20261229-005"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    def _on_compile(*_args: Any) -> None:
        db.update_state("internal", {"matter_id": mid, "frozenRelease": True})

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_compile_typst(_on_compile))

    h = _DummyHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/templates/letterhead/compile",
        {
            "matter_id": mid,
            "payload": {
                "subject": "Formal Notice",
                "body": "Body text",
                "recipient": {"name": "Client", "organization": "Acme"},
            },
        },
    )
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert not any("Compiled letterhead" in str(ev) for ev in persisted.get("events", []))


@pytest.mark.parametrize(
    ("route_path", "gates"),
    [
        ("/api/stage01/discovery_brief", {"03-m1": "UNAPPROVED"}),
        ("/api/stage03m1/quote_sow", {"03-m1": "UNAPPROVED"}),
        ("/api/stage04/handoff_signoff", {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"}),
    ],
)
def test_lifecycle_pdf_routes_second_lock_reject_after_concurrent_hard_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    route_path: str,
    gates: dict[str, str],
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    mid = f"MAT-20261229-0{10 + len(route_path) % 80}"
    _seed_matter(mid, gates=gates)

    def _fake_compile_lifecycle(template_name: str, pdf_path: str, **kwargs: Any) -> dict[str, Any]:
        db.record_hard_failure("internal", mid, f"Hard failure during {template_name}")
        return {
            "template": template_name,
            "stage": doc_helpers.LIFECYCLE_TEMPLATES[template_name]["stage"],
            "brand": kwargs.get("entity", "SpatialOps"),
            "white_label": False,
            "pdf_file": os.path.basename(pdf_path),
            "meta_file": f"{os.path.basename(pdf_path)}.meta.json",
            "pdf_bytes": 128,
            "pdf_sha256": "b" * 64,
            "compiled_at": db.utc_now(),
            "build_timestamp": db.utc_now(),
            "creation_timestamp": 1700000000,
            "warnings": [],
        }

    monkeypatch.setattr(doc_helpers, "compile_lifecycle_template", _fake_compile_lifecycle)

    h = _DummyHandler(route_path)
    routes_stage02c_04.handle_post_stage02c_04(h, route_path, {"matter_id": mid})
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    persisted = db.get_state("internal", mid)
    assert persisted["gates"]["02"] == "FAILED_HARD"
    assert not any("compiled" in str(ev).lower() for ev in persisted.get("events", []))


# ---------------------------------------------------------------------------
# 2. Batch print-pack per-item guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["frozen", "failed_hard"])
def test_print_pack_batch_rejects_blocked_per_item_matter_before_compiling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    _init_env(monkeypatch, tmp_path, s3_enabled=False)
    ok_mid = "MAT-20261229-201"
    bad_mid = "MAT-20261229-202"
    _seed_matter(ok_mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})
    if mode == "frozen":
        _seed_matter(bad_mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"}, frozen=True)
    else:
        _seed_matter(bad_mid, gates={"03-m1": "APPROVED", "02": "FAILED_HARD"})

    compile_calls: list[str] = []

    def _spy_compile(*args: Any, **kwargs: Any) -> Any:
        compile_calls.append(str(args))
        raise AssertionError("compile_typst must not be called when any batch item fails stage_guards")

    monkeypatch.setattr(typst_runner, "compile_typst", _spy_compile)

    h = _DummyHandler("/api/print-pack/batch")
    print_pack.handle_post_print_pack(
        h,
        "/api/print-pack/batch",
        {
            "items": [
                {"template": "cards", "matter_id": ok_mid, "payload": {"person_name": "Alice"}},
                {"template": "cards", "matter_id": bad_mid, "payload": {"person_name": "Bob"}},
            ]
        },
    )
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert h.json_body["matter_id"] == bad_mid
    assert compile_calls == []


# ---------------------------------------------------------------------------
# 3. Print-pack S3 artifact persistence (compile + batch) and listing/bundling
# ---------------------------------------------------------------------------


def test_print_pack_compile_and_batch_persist_artifacts_to_s3_for_files_and_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir, fake_s3 = _init_env(monkeypatch, tmp_path, s3_enabled=True)
    assert fake_s3 is not None
    mid = "MAT-20261229-301"
    _seed_matter(
        mid,
        gates={
            "03-m1": "APPROVED",
            "02": "FILES_PRODUCED",
            "02c": "PASS",
            "04": "COMMITTED_V1_1",
        },
    )
    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_compile_typst())

    # 1. Single matter-scoped print-pack compile
    h_single = _DummyHandler("/api/print-pack/compile")
    print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "matter_id": mid,
            "template": "cards",
            "filename_prefix": f"{mid}_cards_single",
            "payload": {"person_name": "Operator One"},
        },
    )
    assert h_single.status_code == 200
    single_pdf = h_single.json_body["pdf_file"]
    single_meta = h_single.json_body["meta_file"]
    single_log = h_single.json_body["build_log"]

    # 2. Batch print-pack compile using per-item matter_id
    h_batch = _DummyHandler("/api/print-pack/batch")
    print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "items": [
                {
                    "template": "cards",
                    "matter_id": mid,
                    "filename_prefix": f"{mid}_cards_batch",
                    "payload": {"person_name": "Operator Two"},
                }
            ]
        },
    )
    assert h_batch.status_code == 200
    batch_item = h_batch.json_body["items"][0]
    batch_pdf = batch_item["pdf_file"]
    batch_meta = batch_item["meta_file"]
    batch_log = batch_item["build_log"]

    # Verify all 6 artifacts were written to S3 under matter prefix
    bucket_keys = set(fake_s3.buckets["flightdeck-test-bucket"].keys())
    for fname in (single_pdf, single_meta, single_log, batch_pdf, batch_meta, batch_log):
        expected_key = doc_helpers.matter_object_key(mid, fname, tenant_id="internal")
        assert expected_key in bucket_keys

    # Verify no persistent PDFs were left in local matter_dir
    local_mdir = data_dir / "tenants" / "internal" / mid
    if local_mdir.exists():
        assert list(local_mdir.glob("*.pdf")) == []

    # Verify GET /api/stage02/files lists both print-pack PDFs and sidecars
    h_files = _DummyHandler(f"/api/stage02/files?matter_id={mid}")
    routes_get.handle_get(h_files)
    assert h_files.status_code == 200
    listed_names = {entry["name"] for entry in h_files.json_body["files"]}
    for fname in (single_pdf, single_meta, single_log, batch_pdf, batch_meta, batch_log):
        assert fname in listed_names

    # Verify GET /api/stage05/bundle includes both print-pack PDFs and sidecars
    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_bundle.wfile.getvalue()), "r") as zf:
        zip_names = set(zf.namelist())
    for fname in (single_pdf, single_meta, single_log, batch_pdf, batch_meta, batch_log):
        assert any(name.endswith(fname) for name in zip_names), f"{fname} missing from bundle: {zip_names}"


# ---------------------------------------------------------------------------
# 4. Template compile S3 payload_file staging
# ---------------------------------------------------------------------------


def test_templates_compile_stages_s3_payload_file_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, fake_s3 = _init_env(monkeypatch, tmp_path, s3_enabled=True)
    assert fake_s3 is not None
    mid = "MAT-20261229-401"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    sample_payload = {
        "document_title": "S3 Staged Invoice",
        "invoice_number": "INV-401",
        "line_items": [{"description": "Bracket", "qty": 1, "unit_price": 100.0}],
    }
    doc_helpers.put_matter_text(
        mid,
        "s3_payload.json",
        json.dumps(sample_payload),
        tenant_id="internal",
        content_type="application/json",
    )

    seen_staged_paths: list[str] = []
    real_compile_dynamic = branding.compile_dynamic_template

    def _spy_compile_dynamic(*args: Any, **kwargs: Any) -> Any:
        pf = kwargs.get("payload_file")
        assert pf is not None and os.path.isfile(pf)
        loaded = json.loads(Path(pf).read_text(encoding="utf-8"))
        assert loaded == sample_payload
        seen_staged_paths.append(pf)
        return real_compile_dynamic(*args, **kwargs)

    monkeypatch.setattr(branding, "compile_dynamic_template", _spy_compile_dynamic)
    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_compile_typst())

    h = _DummyHandler("/api/templates/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/templates/compile",
        {
            "matter_id": mid,
            "template": "field_runsheet",
            "payload_file": "s3_payload.json",
            "use_payload_file_input": True,
        },
    )
    assert h.status_code == 200, f"Unexpected response: {h.json_body}"
    assert seen_staged_paths, "Expected S3 payload file to be staged for compilation"
    # Temporary staging directory must be cleaned up after compile
    for staged in seen_staged_paths:
        assert not os.path.exists(staged)

    # Path traversal still returns 400
    h_bad = _DummyHandler("/api/templates/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_bad,
        "/api/templates/compile",
        {"matter_id": mid, "template": "field_runsheet", "payload_file": "../escape.json"},
    )
    assert h_bad.status_code == 400

    # Missing S3 object still returns 404
    h_missing = _DummyHandler("/api/templates/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_missing,
        "/api/templates/compile",
        {"matter_id": mid, "template": "field_runsheet", "payload_file": "does_not_exist.json"},
    )
    assert h_missing.status_code == 404


# ---------------------------------------------------------------------------
# 5. Letterhead compile S3 image staging
# ---------------------------------------------------------------------------


def test_letterhead_compile_stages_s3_image_assets_and_enforces_allowlist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _data_dir, fake_s3 = _init_env(monkeypatch, tmp_path, s3_enabled=True)
    assert fake_s3 is not None
    mid = "MAT-20261229-501"
    _seed_matter(mid, gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED"})

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    for fname in ("sig.png", "watermark.png", "stamp.svg"):
        doc_helpers.put_matter_bytes(
            mid,
            fname,
            png_bytes if fname.endswith(".png") else b"<svg xmlns='http://www.w3.org/2000/svg'/>",
            tenant_id="internal",
        )
    # Also upload a disallowed extension to verify extension allowlist is preserved
    doc_helpers.put_matter_bytes(mid, "bad.exe", b"MZ...", tenant_id="internal")

    staged_asset_paths: list[str] = []

    def _on_compile(_typ: str, _pdf: str, kwargs: dict[str, Any]) -> None:
        assets = kwargs.get("assets") or {}
        for rel_key in ("/assets/signature_image_sig.png", "/assets/watermark_image_watermark.png", "/assets/stamp_image_stamp.svg"):
            assert rel_key in assets, f"Missing staged asset {rel_key} in {assets}"
            assert os.path.isfile(assets[rel_key])
            staged_asset_paths.append(assets[rel_key])

    monkeypatch.setattr(typst_runner, "compile_typst", _make_fake_compile_typst(_on_compile))

    h = _DummyHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/templates/letterhead/compile",
        {
            "matter_id": mid,
            "payload": {
                "subject": "S3 Asset Letterhead",
                "body": "Body text",
                "signature_image": "sig.png",
                "watermark_image": "watermark.png",
                "stamp_image": "stamp.svg",
            },
        },
    )
    assert h.status_code == 200, f"Unexpected response: {h.json_body}"
    assert len(staged_asset_paths) == 3
    # Temporary staging directory must be cleaned up after compile
    for staged in staged_asset_paths:
        assert not os.path.exists(staged)

    # Disallowed extension still returns 400
    h_ext = _DummyHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_ext,
        "/api/templates/letterhead/compile",
        {
            "matter_id": mid,
            "payload": {"subject": "Bad Ext", "body": "Body", "signature_image": "bad.exe"},
        },
    )
    assert h_ext.status_code == 400
    assert h_ext.json_body["error"] == "invalid_asset_path"

    # Path traversal still returns 400
    h_trav = _DummyHandler("/api/templates/letterhead/compile")
    routes_stage02c_04.handle_post_stage02c_04(
        h_trav,
        "/api/templates/letterhead/compile",
        {
            "matter_id": mid,
            "payload": {"subject": "Traversal", "body": "Body", "stamp_image": "../sig.png"},
        },
    )
    assert h_trav.status_code == 400
    assert h_trav.json_body["error"] == "invalid_asset_path"
