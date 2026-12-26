"""Tests for scoped recursive site/<rev>/ subtree storage and Stage 05 verified bundling."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import sys
import types
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import routes_stage02c_04  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str, tenant_id: str = "internal") -> None:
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


class _FakeS3Client:
    """In-memory S3 client matching the subset of boto3 S3 APIs used by doc_helpers."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, bytes]] = {}

    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        self.buckets.setdefault(Bucket, {})
        return {}

    def create_bucket(self, Bucket: str, **_kwargs: Any) -> dict[str, Any]:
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
        self.buckets.setdefault(Bucket, {})[Key] = bytes(Body)
        return {}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        bucket_map = self.buckets.get(Bucket, {})
        if Key not in bucket_map:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "GetObject")
        return {"Body": io.BytesIO(bucket_map[Key])}

    def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        bucket_map = self.buckets.setdefault(Bucket, {})
        for obj in Delete.get("Objects", []):
            bucket_map.pop(obj["Key"], None)
        return {}

    def get_paginator(self, op_name: str) -> Any:
        assert op_name == "list_objects_v2"
        parent = self

        class _Paginator:
            def paginate(self, Bucket: str, Prefix: str = "") -> list[dict[str, Any]]:
                bucket_map = parent.buckets.get(Bucket, {})
                contents = [
                    {
                        "Key": k,
                        "Size": len(v),
                        "LastModified": dt.datetime(2026, 12, 26, 12, 0, 0, tzinfo=dt.UTC),
                    }
                    for k, v in sorted(bucket_map.items())
                    if k.startswith(Prefix)
                ]
                return [{"Contents": contents}]

        return _Paginator()


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    doc_helpers.reset_storage_cache()
    db.init_db()
    return data_dir


def _install_fake_s3(monkeypatch: pytest.MonkeyPatch) -> _FakeS3Client:
    class _StubClientError(Exception):
        def __init__(self, error_response: dict[str, Any], operation_name: str) -> None:
            super().__init__(str(error_response))
            self.response = error_response
            self.operation_name = operation_name

    botocore_mod = types.ModuleType("botocore")
    botocore_exc_mod = types.ModuleType("botocore.exceptions")
    botocore_exc_mod.ClientError = _StubClientError  # type: ignore[attr-defined]
    botocore_mod.exceptions = botocore_exc_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)

    fake_s3 = _FakeS3Client()
    monkeypatch.setenv("S3_BUCKET", "flightdeck-test-bucket")
    monkeypatch.setattr(doc_helpers, "_get_s3_client", lambda: fake_s3)
    return fake_s3


def _build_sample_zola_public(root: Path) -> Path:
    pub = root / "public"
    (pub / "css").mkdir(parents=True, exist_ok=True)
    (pub / "assets" / "img").mkdir(parents=True, exist_ok=True)
    (pub / "index.html").write_text("<html><body><h1>Hello FlightDeck</h1></body></html>", encoding="utf-8")
    (pub / "css" / "style.css").write_text("body { color: #111; }\n", encoding="utf-8")
    (pub / "assets" / "img" / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    return pub


def _enable_stage05_gates(tenant_id: str, matter_id: str, *, isolated: bool = True) -> None:
    db.create_matter(tenant_id, matter_id, entity="SpatialOps", isolated=isolated)
    db.update_state(
        tenant_id,
        {
            "matter_id": matter_id,
            "revision": "v1.1",
            "isolated": isolated,
            "intake_summary": "Static site packaging test matter",
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "04": "COMMITTED_V1_1",
            },
        },
        allow_quote_approval=True,
    )


def test_local_site_subtree_store_list_get_cleanup_and_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-001"
    rev = "v1.1"
    pub = _build_sample_zola_public(tmp_path / "build1")

    res = doc_helpers.store_matter_site_tree(mid, rev, pub, tenant_id="internal", isolated=True)
    manifest_name = f"{mid}_StaticSite_{rev}.site_manifest.json"
    assert res["manifest_name"] == manifest_name

    # Files live strictly under data/tenants/internal/matters/<mid>/site/<rev>/
    site_root = data_dir / "tenants" / "internal" / "matters" / mid / "site" / rev
    assert (site_root / "index.html").is_file()
    assert (site_root / "css" / "style.css").is_file()
    assert (site_root / "assets" / "img" / "logo.svg").is_file()

    # list_matter_site_objects lists nested files in sorted order
    listed_site = doc_helpers.list_matter_site_objects(mid, rev, tenant_id="internal")
    assert [item["relpath"] for item in listed_site] == [
        "assets/img/logo.svg",
        "css/style.css",
        "index.html",
    ]
    assert all(
        item["key"].startswith(f"tenants/internal/matters/{mid}/site/{rev}/")
        for item in listed_site
    )

    # list_matter_objects remains flat (includes the flat manifest, ignores nested site/ files)
    flat_names = [item["name"] for item in doc_helpers.list_matter_objects(mid, tenant_id="internal")]
    assert manifest_name in flat_names
    assert all("index.html" not in n and "/" not in n for n in flat_names)

    # Manifest contents match exact hashes and metadata
    raw_manifest = doc_helpers.get_matter_bytes(mid, manifest_name, tenant_id="internal")
    assert raw_manifest is not None
    manifest = json.loads(raw_manifest.decode("utf-8"))
    assert manifest["tenant_id"] == "internal"
    assert manifest["matter_id"] == mid
    assert manifest["revision"] == rev
    assert manifest["classification"] == "CLIENT-ISOLATED"
    assert [f["path"] for f in manifest["files"]] == [
        "assets/img/logo.svg",
        "css/style.css",
        "index.html",
    ]
    for entry in manifest["files"]:
        raw = doc_helpers.get_matter_site_file(mid, rev, entry["path"], tenant_id="internal")
        assert raw is not None
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
        assert len(raw) == entry["bytes"]

    # Rebuilding cleans up stale pages so removed pages do not linger
    pub2 = tmp_path / "build2" / "public"
    pub2.mkdir(parents=True, exist_ok=True)
    (pub2 / "index.html").write_text("<html><body>v2</body></html>", encoding="utf-8")
    doc_helpers.store_matter_site_tree(mid, rev, pub2, tenant_id="internal", isolated=True)
    listed_after = doc_helpers.list_matter_site_objects(mid, rev, tenant_id="internal")
    assert [item["relpath"] for item in listed_after] == ["index.html"]
    assert doc_helpers.get_matter_site_file(mid, rev, "css/style.css", tenant_id="internal") is None


def test_s3_site_subtree_store_list_cleanup_and_flat_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    fake_s3 = _install_fake_s3(monkeypatch)

    mid = "MAT-20261226-002"
    rev = "v1.1"
    pub = _build_sample_zola_public(tmp_path / "s3_build1")

    # Also store a flat file so we verify list_matter_objects still sees flat files only
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec", tenant_id="tenant-alpha")
    doc_helpers.store_matter_site_tree(mid, rev, pub, tenant_id="tenant-alpha", isolated=True)

    bucket_keys = sorted(fake_s3.buckets["flightdeck-test-bucket"].keys())
    assert f"tenants/tenant-alpha/matters/{mid}/site/{rev}/index.html" in bucket_keys
    assert f"tenants/tenant-alpha/matters/{mid}/site/{rev}/css/style.css" in bucket_keys
    assert f"tenants/tenant-alpha/matters/{mid}/{mid}_StaticSite_{rev}.site_manifest.json" in bucket_keys

    # Flat listing excludes nested site/ keys
    flat_names = [f["name"] for f in doc_helpers.list_matter_objects(mid, tenant_id="tenant-alpha")]
    assert f"{mid}_Spec_v1.1.md" in flat_names
    assert f"{mid}_StaticSite_{rev}.site_manifest.json" in flat_names
    assert all("/" not in n for n in flat_names)

    # Site listing returns all nested files in sorted order
    site_items = doc_helpers.list_matter_site_objects(mid, tenant_id="tenant-alpha")
    assert [(i["revision"], i["relpath"]) for i in site_items] == [
        (rev, "assets/img/logo.svg"),
        (rev, "css/style.css"),
        (rev, "index.html"),
    ]

    # Tenant isolation in S3 mode
    assert doc_helpers.list_matter_site_objects(mid, tenant_id="tenant-beta") == []
    assert doc_helpers.get_matter_site_file(mid, rev, "index.html", tenant_id="tenant-beta") is None

    # Stale cleanup in S3 mode removes deleted pages
    pub2 = tmp_path / "s3_build2" / "public"
    pub2.mkdir(parents=True, exist_ok=True)
    (pub2 / "index.html").write_text("<html>only index</html>", encoding="utf-8")
    doc_helpers.store_matter_site_tree(mid, rev, pub2, tenant_id="tenant-alpha", isolated=True)
    assert [i["relpath"] for i in doc_helpers.list_matter_site_objects(mid, rev, tenant_id="tenant-alpha")] == [
        "index.html"
    ]
    assert f"tenants/tenant-alpha/matters/{mid}/site/{rev}/css/style.css" not in fake_s3.buckets["flightdeck-test-bucket"]


@pytest.mark.parametrize(
    "bad_relpath",
    [
        "",
        "   ",
        "/index.html",
        "css/",
        "css//style.css",
        ".",
        "..",
        "../escape.html",
        "css/../../escape.html",
        "css/./style.css",
        "css\\style.css",
        "index\x00.html",
        "index\n.html",
        "flightdeck.db",
        "data/app.sqlite",
        "data/app.sqlite3",
        "nested/state.db-wal",
        "nested/state.db-shm",
    ],
)
def test_site_helpers_reject_malformed_traversal_and_db_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_relpath: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-003"
    with pytest.raises(ValueError):
        doc_helpers.put_matter_site_file(mid, "v1.1", bad_relpath, b"payload", tenant_id="internal")
    with pytest.raises(ValueError):
        doc_helpers.get_matter_site_file(mid, "v1.1", bad_relpath, tenant_id="internal")


def test_site_helpers_reject_symlinks_on_write_read_and_tree_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-004"
    rev = "v1.1"
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("SECRET", encoding="utf-8")

    # 1. Symlink inside source_dir fails store_matter_site_tree before writing
    src_pub = _build_sample_zola_public(tmp_path / "sym_pub")
    os.symlink(outside, src_pub / "leak.html")
    with pytest.raises(ValueError, match="symlink_not_allowed"):
        doc_helpers.store_matter_site_tree(mid, rev, src_pub, tenant_id="internal")

    # 2. Pre-existing symlink in target site/<rev>/ rejected on both put and get
    rev_dir = data_dir / "tenants" / "internal" / "matters" / mid / "site" / rev
    rev_dir.mkdir(parents=True, exist_ok=True)
    (rev_dir / "real.html").write_text("ok", encoding="utf-8")
    os.symlink(outside, rev_dir / "escape.html")
    os.symlink(rev_dir / "real.html", rev_dir / "internal_link.html")

    for link_name in ("escape.html", "internal_link.html"):
        with pytest.raises(ValueError, match="symlink_not_allowed"):
            doc_helpers.get_matter_site_file(mid, rev, link_name, tenant_id="internal")
        with pytest.raises(ValueError, match="symlink_not_allowed"):
            doc_helpers.put_matter_site_file(mid, rev, link_name, b"overwrite", tenant_id="internal")

    # Symlinks are also excluded from list_matter_site_objects
    listed = doc_helpers.list_matter_site_objects(mid, rev, tenant_id="internal")
    assert [item["relpath"] for item in listed] == ["real.html"]


def test_flat_validation_and_stage02_file_still_reject_nested_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-005"
    _enable_stage05_gates("internal", mid)

    with pytest.raises(ValueError, match="invalid_filename"):
        doc_helpers._validate_object_filename("site/v1.1/index.html")

    h = _DummyHandler(
        f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote('site/v1.1/index.html')}",
        tenant_id="internal",
    )
    routes_get.handle_get(h)
    assert h.status_code == 400
    assert h.json_body["error"] == "invalid filename"


def test_stage05_bundle_packages_verified_site_tree_and_hashes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-006"
    rev = "v1.1"
    _enable_stage05_gates("internal", mid, isolated=True)

    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id="internal")
    pub = _build_sample_zola_public(tmp_path / "bundle_pub")
    doc_helpers.store_matter_site_tree(mid, rev, pub, tenant_id="internal", isolated=True)

    h = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h)
    assert h.status_code == 200

    with zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()), "r") as zf:
        names = zf.namelist()
        assert f"deliverables/{mid}_Spec_v1.1.md" in names
        assert f"deliverables/{mid}_StaticSite_{rev}.site_manifest.json" in names
        site_arcs = [n for n in names if n.startswith(f"deliverables/site/{rev}/")]
        assert site_arcs == [
            f"deliverables/site/{rev}/assets/img/logo.svg",
            f"deliverables/site/{rev}/css/style.css",
            f"deliverables/site/{rev}/index.html",
        ]
        assert zf.read(f"deliverables/site/{rev}/index.html") == b"<html><body><h1>Hello FlightDeck</h1></body></html>"

        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert manifest["site_revisions"] == [rev]
        assert manifest["classification"] == "CLIENT-ISOLATED"
        entries_by_path = {e["path"]: e for e in manifest["file_entries"]}
        assert set(entries_by_path.keys()) == set(manifest["files"])
        for arc, meta in entries_by_path.items():
            raw = zf.read(arc)
            assert meta["sha256"] == hashlib.sha256(raw).hexdigest()
            assert meta["bytes"] == len(raw)


def test_stage05_bundle_fails_closed_on_modified_missing_extra_or_unmanifested_site_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-007"
    rev = "v1.1"
    _enable_stage05_gates("internal", mid, isolated=True)
    pub = _build_sample_zola_public(tmp_path / "integrity_pub")
    doc_helpers.store_matter_site_tree(mid, rev, pub, tenant_id="internal", isolated=True)

    site_root = data_dir / "tenants" / "internal" / "matters" / mid / "site" / rev

    # 1. Tamper with a file under site/<rev>/ -> fail closed (409)
    (site_root / "index.html").write_text("<html>TAMPERED</html>", encoding="utf-8")
    h_tamper = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_tamper)
    assert h_tamper.status_code == 409
    assert h_tamper.json_body["error"] == "site_integrity_error"
    assert "SHA-256 mismatch" in h_tamper.json_body["detail"]

    # Restore clean build
    doc_helpers.store_matter_site_tree(mid, rev, pub, tenant_id="internal", isolated=True)

    # 2. Delete a manifested file -> fail closed (409)
    (site_root / "css" / "style.css").unlink()
    h_missing = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_missing)
    assert h_missing.status_code == 409
    assert h_missing.json_body["error"] == "site_integrity_error"
    assert "Missing site file" in h_missing.json_body["detail"]

    # Restore clean build
    doc_helpers.store_matter_site_tree(mid, rev, pub, tenant_id="internal", isolated=True)

    # 3. Add an extra unmanifested file -> fail closed (409)
    (site_root / "rogue.html").write_text("<html>rogue</html>", encoding="utf-8")
    h_extra = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_extra)
    assert h_extra.status_code == 409
    assert h_extra.json_body["error"] == "site_integrity_error"
    assert "Unmanifested site file" in h_extra.json_body["detail"]

    # 4. Remove the manifest while site/<rev>/ exists -> fail closed (409)
    (site_root / "rogue.html").unlink()
    manifest_path = data_dir / "tenants" / "internal" / mid / f"{mid}_StaticSite_{rev}.site_manifest.json"
    manifest_path.unlink()
    h_no_manifest = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id="internal")
    routes_get.handle_get(h_no_manifest)
    assert h_no_manifest.status_code == 409
    assert h_no_manifest.json_body["error"] == "site_integrity_error"
    assert "Missing site manifest" in h_no_manifest.json_body["detail"]


def test_stage05_bundle_s3_mode_and_matter_without_site_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    _install_fake_s3(monkeypatch)

    # Matter without site/ succeeds with zero regressions
    mid_plain = "MAT-20261226-008"
    _enable_stage05_gates("tenant-alpha", mid_plain, isolated=True)
    doc_helpers.put_matter_text(mid_plain, f"{mid_plain}_Spec_v1.1.md", "# Plain", tenant_id="tenant-alpha")
    h_plain = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_plain}", tenant_id="tenant-alpha")
    routes_get.handle_get(h_plain)
    assert h_plain.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_plain.wfile.getvalue()), "r") as zf:
        m = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert m["site_revisions"] == []
        assert m["sha256_verified"] is True
        assert any(e["path"] == f"deliverables/{mid_plain}_Spec_v1.1.md" for e in m["file_entries"])

    # Matter with site/ in S3 mode bundles and verifies cleanly
    mid_site = "MAT-20261226-009"
    _enable_stage05_gates("tenant-alpha", mid_site, isolated=True)
    pub = _build_sample_zola_public(tmp_path / "s3_bundle_pub")
    doc_helpers.store_matter_site_tree(mid_site, "v1.1", pub, tenant_id="tenant-alpha", isolated=True)
    h_site = _DummyHandler(f"/api/stage05/bundle?matter_id={mid_site}", tenant_id="tenant-alpha")
    routes_get.handle_get(h_site)
    assert h_site.status_code == 200
    with zipfile.ZipFile(io.BytesIO(h_site.wfile.getvalue()), "r") as zf:
        assert "deliverables/site/v1.1/index.html" in zf.namelist()
        assert "deliverables/site/v1.1/css/style.css" in zf.namelist()


def test_stage04_commit_makes_zero_qdrant_or_llm_calls_for_site_files_and_keeps_client_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-010"
    _enable_stage05_gates("internal", mid, isolated=True)
    pub = _build_sample_zola_public(tmp_path / "stage04_pub")
    doc_helpers.store_matter_site_tree(mid, "v1.1", pub, tenant_id="internal", isolated=True)

    two_tier_calls: list[Any] = []
    qdrant_calls: list[Any] = []
    llm_calls: list[Any] = []

    def _forbid_two_tier(*args: Any, **kwargs: Any) -> dict[str, Any]:
        two_tier_calls.append((args, kwargs))
        return {"status": "unexpected"}

    def _spy_qdrant(manifest: dict[str, Any], state: Any = None) -> dict[str, Any]:
        qdrant_calls.append(manifest)
        return {"mode": "blocked_client_isolated", "status": "BLOCKED"}

    monkeypatch.setattr(integrations, "push_two_tier", _forbid_two_tier)
    monkeypatch.setattr(integrations, "push_qdrant_768d", _spy_qdrant)
    monkeypatch.setattr(integrations, "sync_drive_catalog", lambda *a, **kw: {"status": "blocked"})
    monkeypatch.setattr(
        integrations,
        "embed_text_768d",
        lambda *a, **kw: llm_calls.append((a, kw)) or None,
        raising=False,
    )

    h = _DummyHandler("/api/stage04/commit", tenant_id="internal")
    routes_stage02c_04.handle_post_stage02c_04(h, "/api/stage04/commit", {"matter_id": mid})
    assert h.status_code == 200
    assert two_tier_calls == []
    assert llm_calls == []
    assert len(qdrant_calls) == 1
    assert qdrant_calls[0]["qdrant_firewall"] == "BLOCKED"
    assert qdrant_calls[0]["classification"] == "CLIENT-ISOLATED"
    # Stage 04 manifest artifacts never include nested site/ files
    assert all("site/v1.1" not in a["file"] for a in qdrant_calls[0]["artifacts"])
