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
    "idx_events_tenant_id_desc",
    "idx_triage_items_matter_id",
    "idx_matters_updated_at",
    "idx_webhook_idempotency_matter_id",
    "idx_tenant_api_keys_prefix",
    "idx_tenant_brands_tenant_id",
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
    created_key = db.create_tenant_api_key("internal", role="tenant_operator", label="index-test")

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

    tenant_events_plan = _plan(
        "SELECT id, tenant_id, matter_id, ts, actor, msg FROM events WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
        ("internal", 25),
    )
    assert "idx_events_tenant_id_desc" in tenant_events_plan
    assert "USE TEMP B-TREE FOR ORDER BY" not in tenant_events_plan

    api_key_lookup_plan = _plan(
        "SELECT id, key_hash, key_prefix, tenant_id, role, allowed_avenues, "
        "label, expires_at, revoked, revoked_at, created_at "
        "FROM tenant_api_keys WHERE key_prefix = ?",
        (created_key["key_prefix"],),
    )
    assert "idx_tenant_api_keys_prefix" in api_key_lookup_plan
    assert "SCAN tenant_api_keys" not in api_key_lookup_plan

    api_key_revoke_plan = _plan(
        "UPDATE tenant_api_keys SET revoked = 1, revoked_at = ? WHERE key_prefix = ? AND revoked = 0",
        ("2026-12-27T00:00:00Z", created_key["key_prefix"]),
    )
    assert "idx_tenant_api_keys_prefix" in api_key_revoke_plan
    assert "SCAN tenant_api_keys" not in api_key_revoke_plan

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

    tenant_brands_plan = _plan(
        "SELECT * FROM tenant_brands WHERE tenant_id = ? ORDER BY subdomain_slug ASC",
        ("internal",),
    )
    assert "idx_tenant_brands_tenant_id" in tenant_brands_plan
    assert "SCAN tenant_brands" not in tenant_brands_plan
    assert "USE TEMP B-TREE FOR ORDER BY" not in tenant_brands_plan

    # Confirm row shapes and ordering remain unchanged
    matters = db.list_matters("internal")
    assert len(matters) == 5
    assert all("matter_id" in m and "updated_at" in m for m in matters)
    state = db.get_state("internal", "MAT-20261225-001")
    assert state["matter_id"] == "MAT-20261225-001"
    assert len(state["triage"]) >= 4
    events = db.list_events("internal", "MAT-20261225-001", limit=10)
    assert len(events) >= 1
    tenant_events = db.list_events("internal", matter_id=None, limit=10)
    assert len(tenant_events) >= 5
    assert [e["id"] for e in tenant_events] == sorted((e["id"] for e in tenant_events), reverse=True)
    looked_up = db.lookup_tenant_api_key(created_key["api_key"])
    assert looked_up is not None
    assert looked_up["key_prefix"] == created_key["key_prefix"]
    assert db.revoke_tenant_api_key(key_prefix=created_key["key_prefix"]) is True
    assert db.lookup_tenant_api_key(created_key["api_key"]) is None
    fallback = db.delete_matter("internal", "MAT-20261225-001")
    assert fallback["matter_id"] != "MAT-20261225-001"


def test_postgres_ddl_and_init_rls_include_new_secondary_indexes() -> None:
    expected_pg_ddl = (
        "CREATE INDEX IF NOT EXISTS idx_events_tenant_id_desc ON events (tenant_id, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_tenant_api_keys_prefix ON tenant_api_keys (key_prefix)",
    )
    pg_stmts = set(db._POSTGRES_SCHEMA_STATEMENTS)
    init_rls_sql = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")

    for stmt in expected_pg_ddl:
        assert stmt in pg_stmts
        assert f"{stmt};" in init_rls_sql


def test_postgres_ddl_includes_tenant_brands_tenant_id_index() -> None:
    expected_stmt = (
        "CREATE INDEX IF NOT EXISTS idx_tenant_brands_tenant_id "
        "ON tenant_brands (tenant_id, subdomain_slug)"
    )
    assert expected_stmt in set(db._POSTGRES_SCHEMA_STATEMENTS)
