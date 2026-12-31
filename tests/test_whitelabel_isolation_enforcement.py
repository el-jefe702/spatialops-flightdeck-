"""Regression tests for enforcing white-label isolation in persistence and write routes."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sqlite3
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402
import routes_stage02c_04  # noqa: E402
import stage_guards  # noqa: E402
import typst_runner  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "", tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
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
        return None

    def _estimate_entity_quote(self, entity: str, content: str) -> dict[str, Any]:
        defs = db.entity_defaults(entity)
        return {
            "entity": entity,
            "source": "heuristic_test",
            "full_value_usd": defs["full"],
            "partner_usd": defs["partner"],
            "overhead_floor_usd": defs["overhead"],
            "inputs": {"scope": content or "test"},
        }


class _FakePgCursor:
    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()


class _FakePgConn:
    """Translates PostgreSQL %s placeholders and ON CONFLICT clauses to SQLite for unit testing."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = None) -> _FakePgCursor:
        pg_sql = sql.replace("%s", "?")
        if params is None:
            return _FakePgCursor(self._conn.execute(pg_sql))
        return _FakePgCursor(self._conn.execute(pg_sql, params))

    def commit(self) -> None:
        self._conn.commit()


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    for mod_name in ("db", "backend.db"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            monkeypatch.setattr(mod, "DATA_DIR", str(data_dir))
            monkeypatch.setattr(mod, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setattr(doc_helpers, "DATA_DIR", str(data_dir), raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_DATABASE_URL", raising=False)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    monkeypatch.delenv("FLIGHTDECK_S3_BUCKET", raising=False)
    doc_helpers.reset_storage_cache()
    db.reset_init_state()
    db.init_db()
    return data_dir


def _enable_fake_postgres(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    db_path = data_dir / "flightdeck.db"

    @contextlib.contextmanager
    def _fake_pg_transaction(tenant_id: str) -> Iterator[_FakePgConn]:
        raw = sqlite3.connect(str(db_path))
        raw.row_factory = sqlite3.Row
        raw.create_function("GREATEST", 2, max)
        try:
            yield _FakePgConn(raw)
            raw.commit()
        finally:
            raw.close()

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    return data_dir


# ---------------------------------------------------------------------------
# 1. Direct persistence invariants: create_matter, seed_matter, update_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("wl_entity", ["FieldIT", "FieldIT-WhiteLabel", "it_whitelabel"])
def test_db_create_matter_enforces_whitelabel_isolation_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wl_entity: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-001"
    state = db.create_matter("internal", mid, entity=wl_entity, isolated=False, nickname="WL Create")
    assert state["entity"] == wl_entity
    assert state["isolated"] is True
    assert db.get_state("internal", mid)["isolated"] is True


@pytest.mark.parametrize("wl_entity", ["FieldIT", "FieldIT-WhiteLabel"])
def test_db_create_matter_enforces_whitelabel_isolation_postgres_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wl_entity: str
) -> None:
    _enable_fake_postgres(monkeypatch, tmp_path)
    mid = "MAT-20261230-002"
    state = db.create_matter("internal", mid, entity=wl_entity, isolated=False, nickname="WL PG Create")
    assert state["entity"] == wl_entity
    assert state["isolated"] is True
    assert db.get_state("internal", mid)["isolated"] is True


def test_db_update_state_enforces_whitelabel_isolation_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    # 1. Switching SpatialOps (isolated=False) -> FieldIT without isolated key forces isolated=True
    mid1 = "MAT-20261230-010"
    db.create_matter("internal", mid1, entity="SpatialOps", isolated=False)
    assert db.get_state("internal", mid1)["isolated"] is False

    st1 = db.update_state("internal", {"matter_id": mid1, "entity": "FieldIT"})
    assert st1["entity"] == "FieldIT"
    assert st1["isolated"] is True
    assert db.get_state("internal", mid1)["isolated"] is True

    # 2. Switching SpatialOps (isolated=False) -> FieldIT with explicit isolated=False forces isolated=True
    mid2 = "MAT-20261230-011"
    db.create_matter("internal", mid2, entity="SpatialOps", isolated=False)
    st2 = db.update_state("internal", {"matter_id": mid2, "entity": "FieldIT", "isolated": False})
    assert st2["entity"] == "FieldIT"
    assert st2["isolated"] is True

    # 3. Updating an existing FieldIT matter with isolated=False keeps isolated=True
    st3 = db.update_state("internal", {"matter_id": mid2, "isolated": False})
    assert st3["isolated"] is True

    # 4. Updating a legacy unisolated FieldIT row with an unrelated field heals isolated=True
    with db.get_conn() as conn:
        conn.execute("UPDATE matters SET isolated = 0 WHERE tenant_id = ? AND matter_id = ?", ("internal", mid2))
    assert db.get_state("internal", mid2)["isolated"] is False
    st4 = db.update_state("internal", {"matter_id": mid2, "nickname": "Healed Row"})
    assert st4["isolated"] is True
    assert db.get_state("internal", mid2)["isolated"] is True

    # 5. Non-whitelabel SpatialOps matter can still be updated with isolated=False
    mid3 = "MAT-20261230-012"
    db.create_matter("internal", mid3, entity="SpatialOps", isolated=True)
    st5 = db.update_state("internal", {"matter_id": mid3, "isolated": False})
    assert st5["isolated"] is False


def test_db_update_state_enforces_whitelabel_isolation_postgres_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _enable_fake_postgres(monkeypatch, tmp_path)

    mid = "MAT-20261230-020"
    db.create_matter("internal", mid, entity="SpatialOps", isolated=False)
    assert db.get_state("internal", mid)["isolated"] is False

    # Switch to FieldIT without isolated field -> forces isolated=True
    st1 = db.update_state("internal", {"matter_id": mid, "entity": "FieldIT"})
    assert st1["entity"] == "FieldIT"
    assert st1["isolated"] is True

    # Attempt to clear isolated on existing FieldIT matter -> forces isolated=True
    st2 = db.update_state("internal", {"matter_id": mid, "isolated": False})
    assert st2["isolated"] is True


# ---------------------------------------------------------------------------
# 2. POST /api/stage03m1/estimate locks isolated=True on white-label switch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("wl_entity", ["FieldIT", "FieldIT-WhiteLabel"])
def test_stage03m1_estimate_entity_switch_locks_whitelabel_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wl_entity: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-030"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="Unisolated Quote Switch",
        intake_summary="Network rack cleanup and switch swap",
    )
    assert db.get_state("internal", mid)["isolated"] is False

    h = _DummyHandler("/api/stage03m1/estimate")
    handled = routes_stage01.handle_post_stage01(
        h,
        "/api/stage03m1/estimate",
        {"matter_id": mid, "entity": wl_entity, "content": "Branch site cutover"},
    )
    assert handled is True
    assert h.status_code == 200, h.json_body
    assert h.json_body["state"]["entity"] == wl_entity
    assert h.json_body["state"]["isolated"] is True
    persisted = db.get_state("internal", mid)
    assert persisted["entity"] == wl_entity
    assert persisted["isolated"] is True


# ---------------------------------------------------------------------------
# 3. POST /api/matters/import enforces canonical it_whitelabel isolation
# ---------------------------------------------------------------------------


def test_matters_import_enforces_fieldit_alias_isolation_and_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    # Reject FieldIT with isolated=False
    h_false = _DummyHandler("/api/matters/import")
    assert routes_stage01.handle_post_stage01(
        h_false,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261230-040",
                    "entity": "FieldIT",
                    "isolated": False,
                }
            ]
        },
    ) is True
    assert h_false.status_code == 400
    assert h_false.json_body["errors"][0]["error"] == "whitelabel_requires_isolation"

    # Reject FieldIT with classification=INTERNAL
    h_internal = _DummyHandler("/api/matters/import")
    assert routes_stage01.handle_post_stage01(
        h_internal,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261230-041",
                    "entity": "FieldIT",
                    "classification": "INTERNAL",
                }
            ]
        },
    ) is True
    assert h_internal.status_code == 400
    assert h_internal.json_body["errors"][0]["error"] == "whitelabel_requires_isolation"

    # FieldIT with omitted isolated defaults to isolated=True
    h_ok = _DummyHandler("/api/matters/import")
    assert routes_stage01.handle_post_stage01(
        h_ok,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261230-042",
                    "entity": "FieldIT",
                    "nickname": "FieldIT Default Isolated",
                }
            ]
        },
    ) is True
    assert h_ok.status_code == 201, h_ok.json_body
    assert h_ok.json_body["imported_count"] == 1
    assert h_ok.json_body["created"][0]["isolated"] is True
    assert db.get_state("internal", "MAT-20261230-042")["isolated"] is True


# ---------------------------------------------------------------------------
# 4. Downstream Stage 03-M2 invoice and Stage 05 bundle stay CLIENT-ISOLATED
# ---------------------------------------------------------------------------


def test_downstream_stage03m2_invoice_and_stage05_bundle_client_isolated_after_estimate_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261230-050"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        isolated=False,
        nickname="Branch Cutover",
        intake_summary="Replace MDF patch panel and label 48 drops",
    )

    # Step 1: Switch matter from unisolated SpatialOps -> FieldIT via POST /api/stage03m1/estimate
    h_est = _DummyHandler("/api/stage03m1/estimate")
    routes_stage01.handle_post_stage01(
        h_est,
        "/api/stage03m1/estimate",
        {"matter_id": mid, "entity": "FieldIT", "content": "MDF rack remediation"},
    )
    assert h_est.status_code == 200
    assert h_est.json_body["state"]["isolated"] is True

    # Approve quote & mark Stage 02 / 02c / 04 committed for downstream Stage 03-M2 and Stage 05 checks
    committed_verdict = stage_guards.format_committed_verdict("v1.1")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "revision": "v1.1",
            "client_name": "Alex Morgan",
            "client_email": "alex@client.example",
            "gates": {
                "03-m1": "APPROVED",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "04": committed_verdict,
            },
        },
        allow_quote_approval=True,
    )

    # Step 2: Run POST /api/stage03m2/invoice -> must stamp CLIENT-ISOLATED and skip create_gmail_draft
    gmail_called = False

    def _fail_if_gmail_called(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal gmail_called
        gmail_called = True
        raise AssertionError("create_gmail_draft must not be invoked for CLIENT-ISOLATED white-label matter")

    def _fake_compile(typ_path: str, pdf_path: str, entity: str, **kwargs: Any) -> typst_runner.TypstCompileResult:
        pdf_bytes = b"%PDF-1.4\n%whitelabel-invoice\n"
        Path(pdf_path).write_bytes(pdf_bytes)
        return typst_runner.TypstCompileResult(
            typst_version="0.15.1",
            entity=entity,
            exit_code=0,
            pdf_path=pdf_path,
            pdf_bytes=len(pdf_bytes),
            pdf_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
            warnings=[],
            warning_count=0,
        )

    monkeypatch.setattr(integrations, "create_gmail_draft", _fail_if_gmail_called)
    monkeypatch.setattr(typst_runner, "compile_typst", _fake_compile)

    h_inv = _DummyHandler("/api/stage03m2/invoice")
    handled_inv = routes_stage02c_04.handle_post_stage02c_04(
        h_inv,
        "/api/stage03m2/invoice",
        {"matter_id": mid},
    )
    assert handled_inv is True
    assert h_inv.status_code == 200, h_inv.json_body
    assert gmail_called is False
    assert h_inv.json_body["gmail"]["mode"] == "blocked_client_isolated"
    assert h_inv.json_body["draft"]["classification"] == "CLIENT-ISOLATED"

    # Step 3: Run GET /api/stage05/bundle -> release_bundle_manifest.json must stamp CLIENT-ISOLATED
    pdf_bytes = b"%PDF-1.4\n%verified-deliverable\n"
    pdf_name = f"{mid}_brief_v1.1.pdf"
    meta_name = f"{pdf_name}.meta.json"
    doc_helpers.put_matter_bytes(mid, pdf_name, pdf_bytes, tenant_id="internal", content_type="application/pdf")
    doc_helpers.put_matter_text(
        mid,
        meta_name,
        json.dumps(
            {
                "tenant_id": "internal",
                "matter_id": mid,
                "revision": "v1.1",
                "stage": "02c",
                "brand": "it_whitelabel",
                "pdf_file": pdf_name,
                "pdf_bytes": len(pdf_bytes),
                "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
                "typst_version": "typst 0.15.1",
            },
            indent=2,
        ),
        tenant_id="internal",
    )

    h_bundle = _DummyHandler(f"/api/stage05/bundle?matter_id={mid}")
    routes_get.handle_get(h_bundle, send_body=True)
    assert h_bundle.status_code == 200, h_bundle.json_body
    with zipfile.ZipFile(io.BytesIO(h_bundle.wfile.getvalue()), "r") as zf:
        manifest = json.loads(zf.read("release_bundle_manifest.json").decode("utf-8"))
    assert manifest["entity"] == "FieldIT"
    assert manifest["classification"] == "CLIENT-ISOLATED"
