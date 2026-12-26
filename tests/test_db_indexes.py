"""Regression tests for secondary SQLite indexes and EXPLAIN QUERY PLAN."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db  # noqa: E402

EXPECTED_INDEXES = {
    "idx_events_matter_id",
    "idx_triage_items_matter_id",
    "idx_matters_updated_at",
    "idx_webhook_idempotency_matter_id",
}


def test_init_db_creates_secondary_indexes_idempotently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    db.init_db()
    # Second direct init_db() call must remain idempotent
    db.init_db()

    with db.get_conn() as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        index_names = {r["name"] for r in rows}
    assert EXPECTED_INDEXES.issubset(index_names)


def test_explain_query_plan_uses_secondary_indexes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    db.init_db()
    for i in range(1, 6):
        mid = f"MAT-20261225-{i:03d}"
        db.create_matter("internal", mid)
        db.record_webhook("internal", f"key-{i}", f"sha-{i}", "n8n", matter_id=mid)

    def _plan(sql: str, params: tuple = ()) -> str:
        with db.get_conn() as conn:
            rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        return " | ".join(r["detail"] for r in rows)

    events_plan = _plan(
        "SELECT ts, actor, msg FROM events WHERE tenant_id = ? AND matter_id = ? ORDER BY id DESC LIMIT 25",
        ("internal", "MAT-20261225-001"),
    )
    assert "idx_events_tenant_matter_id" in events_plan or "idx_events_matter_id" in events_plan
    assert "USE TEMP B-TREE FOR ORDER BY" not in events_plan

    triage_plan = _plan(
        "SELECT id, priority, title, detail, status FROM triage_items WHERE tenant_id = ? AND matter_id = ?",
        ("internal", "MAT-20261225-001"),
    )
    assert "idx_triage_items_tenant_matter_id" in triage_plan or "idx_triage_items_matter_id" in triage_plan

    matters_plan = _plan(
        "SELECT * FROM matters WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 1",
        ("internal",),
    )
    assert "idx_matters_tenant_updated_at" in matters_plan or "idx_matters_updated_at" in matters_plan
    assert "USE TEMP B-TREE FOR ORDER BY" not in matters_plan

    webhook_plan = _plan(
        "DELETE FROM webhook_idempotency WHERE tenant_id = ? AND matter_id = ?",
        ("internal", "MAT-20261225-001"),
    )
    assert "idx_webhook_idempotency_tenant_matter_id" in webhook_plan or "idx_webhook_idempotency_matter_id" in webhook_plan

    # Confirm row shapes and ordering remain unchanged
    matters = db.list_matters("internal")
    assert len(matters) == 6
    assert all("matter_id" in m and "updated_at" in m for m in matters)
    state = db.get_state("internal", "MAT-20261225-001")
    assert state["matter_id"] == "MAT-20261225-001"
    assert len(state["triage"]) >= 4
    events = db.list_events("internal", "MAT-20261225-001", limit=10)
    assert len(events) >= 1
    fallback = db.delete_matter("internal", "MAT-20261225-001")
    assert fallback["matter_id"] != "MAT-20261225-001"
