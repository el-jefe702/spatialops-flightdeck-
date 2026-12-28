"""Unit tests for newly registered stage guards, frozen record_hard_failure guard, and print-pack sidecars."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import sys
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

import db
import doc_helpers
import integrations
import print_pack
import quality_gates
import routes_get
import routes_stage01
import routes_stage02c_04
import stage_guards
import typst_runner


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


def _init_temp_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    doc_helpers.reset_storage_cache()
    db.reset_init_state()
    db.init_db()
    return data_dir


def _install_fake_typst_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, "typst 0.15.1 (test-build)\n", "")
        if len(cmd) >= 4 and cmd[1] == "compile":
            out_pdf = Path(cmd[-1])
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            out_pdf.write_bytes(f"%PDF-1.7 deterministic test bytes for {out_pdf.name}".encode("utf-8"))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(typst_runner.subprocess, "run", _fake_run)


def _seed_matter(
    tenant_id: str,
    matter_id: str,
    *,
    gates: dict[str, str] | None = None,
    frozen: bool = False,
    payment_status: str = "UNPAID",
) -> None:
    db.create_matter(tenant_id, matter_id, entity="SpatialOps", isolated=True)
    patch: dict[str, Any] = {
        "matter_id": matter_id,
        "revision": "v1.1",
        "isolated": True,
        "frozenRelease": frozen,
        "payment_status": payment_status,
    }
    if gates:
        patch["gates"] = gates
    db.update_state(
        tenant_id,
        patch,
        allow_quote_approval=True,
        allow_protected_gates=True,
    )


# ---------------------------------------------------------------------------
# 1. Precondition registration in STAGE_ROUTE_PRECONDITIONS
# ---------------------------------------------------------------------------


def test_four_routes_registered_with_expected_preconditions() -> None:
    fail_hard = stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/matter/fail_hard"]
    assert fail_hard.block_frozen is True
    assert fail_hard.require_quote is False
    assert fail_hard.required_predecessors == ()

    pay_status = stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/stage03m2/payment-status"]
    invoice = stage_guards.STAGE_ROUTE_PRECONDITIONS["POST /api/stage03m2/invoice"]
    assert pay_status.block_frozen is True
    assert pay_status.require_quote is True
    assert pay_status.required_predecessors == ("02c",)
    assert pay_status.block_frozen == invoice.block_frozen
    assert pay_status.require_quote == invoice.require_quote
    assert pay_status.required_predecessors == invoice.required_predecessors

    for route_key in ("POST /api/print-pack/compile", "POST /api/print-pack/batch"):
        spec = stage_guards.STAGE_ROUTE_PRECONDITIONS[route_key]
        assert spec.block_frozen is True
        assert spec.require_quote is False
        assert spec.required_predecessors == ()


# ---------------------------------------------------------------------------
# 2. POST /api/matter/fail_hard stage guard enforcement
# ---------------------------------------------------------------------------


def test_fail_hard_blocks_committed_frozen_stage04_matter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-001"
    _seed_matter(
        "internal",
        mid,
        gates={
            "03-m1": "APPROVED",
            "02": "FILES_PRODUCED",
            "02c": "PASS",
            "04": "COMMITTED_V1_1",
        },
        frozen=True,
    )

    h = _DummyHandler("/api/matter/fail_hard")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matter/fail_hard",
        {"matter_id": mid, "reason": "Attempt to revoke frozen release", "force": True},
    )
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert h.json_body["matter_id"] == mid
    assert h.json_body["frozenRelease"] is True
    assert "blocking_gate" in h.json_body

    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert persisted["gates"]["04"] == "COMMITTED_V1_1"
    assert persisted["gates"]["02"] == "FILES_PRODUCED"


def test_fail_hard_blocks_already_failed_hard_matter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-002"
    _seed_matter("internal", mid, gates={"02": "FAILED_HARD"}, frozen=False)

    h = _DummyHandler("/api/matter/fail_hard")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matter/fail_hard",
        {"matter_id": mid, "reason": "Duplicate failure attempt"},
    )
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert h.json_body["blocking_gate"]["verdict"] == "FAILED_HARD"


def test_fail_hard_allows_active_unapproved_matter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-003"
    _seed_matter("internal", mid, gates={"03-m1": "UNAPPROVED", "02": "PENDING"}, frozen=False)

    h = _DummyHandler("/api/matter/fail_hard")
    routes_stage01.handle_post_stage01(
        h,
        "/api/matter/fail_hard",
        {"matter_id": mid, "reason": "Irrecoverable geometry defect"},
    )
    assert h.status_code == 200
    assert h.json_body["status"] == "failed_hard"
    assert h.json_body["state"]["frozenRelease"] is True
    assert h.json_body["state"]["gates"]["02"] == "FAILED_HARD"
    assert h.json_body["state"]["gates"]["04"] == "REVOKED"


# ---------------------------------------------------------------------------
# 3. db.record_hard_failure defense-in-depth frozen_release guard (SQLite + PG)
# ---------------------------------------------------------------------------


def test_db_record_hard_failure_refuses_frozen_release_in_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-010"
    _seed_matter(
        "internal",
        mid,
        gates={
            "03-m1": "APPROVED",
            "02": "FILES_PRODUCED",
            "02c": "PASS",
            "04": "COMMITTED_V1_1",
        },
        frozen=True,
    )

    with pytest.raises(db.MatterFrozenError):
        db.record_hard_failure("internal", mid, "Direct DB call on frozen release")

    persisted = db.get_state("internal", mid)
    assert persisted["frozenRelease"] is True
    assert persisted["gates"]["02"] == "FILES_PRODUCED"
    assert persisted["gates"]["04"] == "COMMITTED_V1_1"


@pytest.mark.parametrize("row_value", [{"frozen_release": 1}, (1,), {"frozen_release": True}])
def test_db_record_hard_failure_refuses_frozen_release_in_postgres_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, row_value: Any
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-011"
    executed: list[str] = []

    class _FakeResult:
        def __init__(self, row: Any) -> None:
            self._row = row

        def fetchone(self) -> Any:
            return self._row

    class _FakePgConn:
        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeResult:
            executed.append(sql)
            if sql.startswith("SELECT 1 FROM matters"):
                return _FakeResult((1,))
            if sql.startswith("SELECT frozen_release FROM matters"):
                return _FakeResult(row_value)
            raise AssertionError(f"Should not execute write SQL on frozen matter: {sql}")

    @contextlib.contextmanager
    def _fake_pg_transaction(tenant_id: str):
        assert tenant_id == "internal"
        yield _FakePgConn()

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)

    with pytest.raises(db.MatterFrozenError):
        db.record_hard_failure("internal", mid, "Postgres call on frozen release")

    assert not any(sql.startswith(("UPDATE", "INSERT")) for sql in executed)


# ---------------------------------------------------------------------------
# 4. POST /api/stage03m2/payment-status stage guard enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_name,gates,frozen,expected_error",
    [
        (
            "unapproved_quote",
            {"03-m1": "UNAPPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
            False,
            "QUOTE_BRAKE_ENGAGED",
        ),
        (
            "failed_hard",
            {"03-m1": "APPROVED", "02": "FAILED_HARD", "02c": "PASS"},
            False,
            "MATTER_FROZEN",
        ),
        (
            "missing_02c_pass",
            {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PENDING"},
            False,
            "STAGE_PRECONDITION_FAILED",
        ),
        (
            "frozen_release",
            {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"},
            True,
            "MATTER_FROZEN",
        ),
    ],
)
def test_payment_status_rejects_invalid_stage_preconditions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case_name: str,
    gates: dict[str, str],
    frozen: bool,
    expected_error: str,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-020"
    _seed_matter("internal", mid, gates=gates, frozen=frozen, payment_status="UNPAID")

    h = _DummyHandler("/api/stage03m2/payment-status")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage03m2/payment-status",
        {
            "matter_id": mid,
            "payment_status": "PAID",
            "bypass_quote_brake": True,
            "force": True,
            "pilot_zero": True,
        },
    )
    assert h.status_code == 409, f"{case_name} should be rejected with 409, got {h.status_code}: {h.json_body}"
    assert h.json_body["error"] == expected_error
    assert "blocking_gate" in h.json_body

    persisted = db.get_state("internal", mid)
    assert persisted["payment_status"] == "UNPAID"
    assert persisted["paid_at"] == ""


def test_payment_status_allows_valid_stage03m2_matter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    mid = "MAT-20261228-021"
    _seed_matter(
        "internal",
        mid,
        gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        frozen=False,
        payment_status="UNPAID",
    )

    h = _DummyHandler("/api/stage03m2/payment-status")
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage03m2/payment-status",
        {"matter_id": mid, "payment_status": "PAID", "note": "Wire confirmed"},
    )
    assert h.status_code == 200
    assert h.json_body["payment_status"] == "PAID"
    assert db.get_state("internal", mid)["payment_status"] == "PAID"


# ---------------------------------------------------------------------------
# 5. POST /api/print-pack/compile & /batch guards and Stage 05 sidecar parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route_path", ["/api/print-pack/compile", "/api/print-pack/batch"])
@pytest.mark.parametrize("block_mode", ["frozen", "failed_hard"])
def test_print_pack_routes_block_frozen_and_failed_hard_matters_without_writing_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    route_path: str,
    block_mode: str,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    _install_fake_typst_subprocess(monkeypatch)
    mid = "MAT-20261228-030"
    if block_mode == "frozen":
        _seed_matter(
            "internal",
            mid,
            gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS", "04": "COMMITTED_V1_1"},
            frozen=True,
        )
    else:
        _seed_matter(
            "internal",
            mid,
            gates={"03-m1": "APPROVED", "02": "FAILED_HARD"},
            frozen=False,
        )

    mdir = Path(doc_helpers.matter_dir("internal", mid))
    before_files = sorted(p.name for p in mdir.iterdir()) if mdir.exists() else []

    if route_path == "/api/print-pack/compile":
        body: dict[str, Any] = {
            "matter_id": mid,
            "template": "datasheet",
            "filename_prefix": "blocked_datasheet",
            "payload": {"title": "Should Be Blocked"},
            "force": True,
        }
    else:
        body = {
            "matter_id": mid,
            "items": [
                {
                    "template": "datasheet",
                    "filename_prefix": "blocked_batch_datasheet",
                    "payload": {"title": "Should Be Blocked"},
                }
            ],
            "force": True,
        }

    h = _DummyHandler(route_path, tenant_id="internal")
    assert print_pack.handle_post_print_pack(h, route_path, body)
    assert h.status_code == 409
    assert h.json_body["error"] == "MATTER_FROZEN"
    assert h.json_body["matter_id"] == mid

    after_files = sorted(p.name for p in mdir.iterdir()) if mdir.exists() else []
    assert after_files == before_files


def test_print_pack_tenant_level_compile_and_batch_work_without_matter_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_temp_env(monkeypatch, tmp_path)
    _install_fake_typst_subprocess(monkeypatch)
    tenant_id = "tenant-promo"

    h_single = _DummyHandler("/api/print-pack/compile", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "template": "datasheet",
            "filename_prefix": "promo_single",
            "payload": {"title": "Standalone Datasheet"},
        },
    )
    assert h_single.status_code == 200
    pp_dir = data_dir / "tenants" / tenant_id / "print_pack"
    single_meta = json.loads((pp_dir / h_single.json_body["meta_file"]).read_text(encoding="utf-8"))
    assert single_meta["tenant_id"] == tenant_id
    assert single_meta.get("matter_id") is None

    h_batch = _DummyHandler("/api/print-pack/batch", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "items": [
                {
                    "template": "brochure",
                    "filename_prefix": "promo_batch_brochure",
                    "payload": {"title": "Standalone Brochure"},
                }
            ]
        },
    )
    assert h_batch.status_code == 200
    batch_item = h_batch.json_body["items"][0]
    batch_meta = json.loads((pp_dir / batch_item["meta_file"]).read_text(encoding="utf-8"))
    assert batch_meta["tenant_id"] == tenant_id
    assert batch_meta.get("matter_id") is None


def test_print_pack_active_matter_sidecars_pass_stage05_bundle_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    _install_fake_typst_subprocess(monkeypatch)
    monkeypatch.setattr(integrations, "sync_drive_catalog", lambda manifest, path: {"status": "ok"})
    monkeypatch.setattr(integrations, "push_qdrant_768d", lambda manifest, state=None: {"status": "BLOCKED"})

    tenant_id = "internal"
    mid = "MAT-20261228-040"
    _seed_matter(
        tenant_id,
        mid,
        gates={"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        frozen=False,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", "# Spec\n", tenant_id=tenant_id)

    # 1. Compile single print-pack PDF for the active matter
    h_single = _DummyHandler("/api/print-pack/compile", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_single,
        "/api/print-pack/compile",
        {
            "matter_id": mid,
            "template": "datasheet",
            "filename_prefix": f"{mid}_pp_single",
            "payload": {"title": "Matter Datasheet"},
        },
    )
    assert h_single.status_code == 200

    # 2. Compile batch print-pack PDF for the active matter
    h_batch = _DummyHandler("/api/print-pack/batch", tenant_id=tenant_id)
    assert print_pack.handle_post_print_pack(
        h_batch,
        "/api/print-pack/batch",
        {
            "matter_id": mid,
            "items": [
                {
                    "template": "brochure",
                    "filename_prefix": f"{mid}_pp_batch",
                    "payload": {"title": "Matter Brochure"},
                }
            ],
        },
    )
    assert h_batch.status_code == 200

    mdir = Path(doc_helpers.matter_dir(tenant_id, mid))
    single_meta = json.loads((mdir / h_single.json_body["meta_file"]).read_text(encoding="utf-8"))
    batch_meta = json.loads((mdir / h_batch.json_body["items"][0]["meta_file"]).read_text(encoding="utf-8"))
    for meta in (single_meta, batch_meta):
        assert meta["tenant_id"] == tenant_id
        assert meta["matter_id"] == mid

    # 3. Direct quality_gates.verify_pdf_sidecars succeeds
    flat_by_name: dict[str, tuple[bytes, str]] = {}
    for path in sorted(mdir.iterdir()):
        if path.is_file():
            raw = path.read_bytes()
            flat_by_name[path.name] = (raw, hashlib.sha256(raw).hexdigest())
    verified_count = quality_gates.verify_pdf_sidecars(mid, tenant_id, flat_by_name)
    assert verified_count == 2

    # 4. Stage 04 commit followed by GET /api/stage05/bundle succeeds with HTTP 200
    h_commit = _DummyHandler("/api/stage04/commit", tenant_id=tenant_id)
    routes_stage02c_04.handle_post_stage02c_04(h_commit, "/api/stage04/commit", {"matter_id": mid})
    assert h_commit.status_code == 200

    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}", tenant_id=tenant_id)
    routes_get.handle_get(h_bundle)
    assert h_bundle.status_code == 200, f"Stage 05 bundle failed: {h_bundle.json_body}"
    with zipfile.ZipFile(io.BytesIO(h_bundle.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
        assert manifest["sha256_verified"] is True
        assert manifest["verified_sidecar_count"] == 2
