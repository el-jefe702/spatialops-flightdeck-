"""Regression tests for P0 MVP Postgres schema/RLS parity, SQLite MAT ID collisions,
usage_events idempotency, and tenant-partitioned print-pack/logo paths.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import sys
import types
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import branding  # noqa: E402
import db  # noqa: E402
import print_pack  # noqa: E402


EXPECTED_RLS_TABLES = (
    "tenants",
    "matter_sequences",
    "matters",
    "quote_line_items",
    "stage_gates",
    "triage_items",
    "webhook_idempotency",
    "events",
    "subscriptions",
    "usage_events",
    "billing_sync_events",
    "stripe_webhook_events",
    "tenant_brands",
    "tenant_template_defaults",
    "tenant_api_keys",
)

EXPECTED_MATTERS_12_COLUMNS = (
    "tax_rate_pct",
    "tax_exempt",
    "deposit_type",
    "deposit_value",
    "payment_terms",
    "issue_date",
    "due_date",
    "client_name",
    "client_company",
    "client_email",
    "client_address",
    "is_demo",
)

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _DummyHandler:
    def __init__(
        self,
        tenant_id: str,
        *,
        role: str = "tenant_operator",
        allowed_avenues: tuple[str, ...] = ("FieldIT", "FieldIT-WhiteLabel", "SpatialOps"),
    ) -> None:
        self.headers = {"X-Tenant-Id": tenant_id}
        self.principal = db.AuthPrincipal(
            user_id=f"key:{tenant_id}",
            tenant_id=tenant_id,
            role=role,
            allowed_avenues=allowed_avenues,
            auth_method="tenant_api_key",
        )
        self.status_code: int | None = None
        self.json_body: dict[str, Any] | None = None

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = int(code)
        self.json_body = payload


def _init_isolated_sqlite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    for mod_name in ("db", "backend.db"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            monkeypatch.setattr(mod, "DATA_DIR", str(data_dir))
            monkeypatch.setattr(mod, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_TENANT_LOGOS_DIR", raising=False)
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(tmp_path / "tenant_assets"))
    db.init_db()
    return data_dir


# ---------------------------------------------------------------------------
# 1. Postgres Schema & 14-Table RLS Parity
# ---------------------------------------------------------------------------


def test_postgres_schema_and_rls_parity_in_db_py_and_init_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1a. _RLS_TABLES covers all 15 tenant-scoped tables
    assert len(db._RLS_TABLES) == 15
    assert set(db._RLS_TABLES) == set(EXPECTED_RLS_TABLES)

    # 1b. _POSTGRES_SCHEMA_STATEMENTS defines quote_line_items, all 12 matters columns,
    #     and usage_events.idempotency_key
    pg_ddl = "\n".join(db._POSTGRES_SCHEMA_STATEMENTS)
    assert "CREATE TABLE IF NOT EXISTS quote_line_items" in pg_ddl
    matters_match = re.search(
        r"CREATE TABLE IF NOT EXISTS matters\s*\((.*?)\n\s*\)",
        pg_ddl,
        re.DOTALL,
    )
    assert matters_match is not None
    matters_body = matters_match.group(1)
    for col in EXPECTED_MATTERS_12_COLUMNS:
        assert re.search(rf"\b{col}\b", matters_body), f"Missing matters column in Postgres DDL: {col}"
    assert "idempotency_key TEXT NOT NULL DEFAULT ''" in pg_ddl

    # 1c. _apply_postgres_schema executes idempotent ALTER TABLEs, unique partial index,
    #     SECURITY DEFINER resolvers, and ENABLE/FORCE RLS on all 14 tables
    executed: list[str] = []

    class _FakePGConn:
        def __enter__(self) -> "_FakePGConn":
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            return False

        def execute(self, sql: str, params: Any = None) -> None:
            executed.append(sql)

        def commit(self) -> None:
            executed.append("COMMIT")

    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg_rows = types.ModuleType("psycopg.rows")
    fake_psycopg_rows.dict_row = object()  # type: ignore[attr-defined]
    fake_psycopg.connect = lambda dsn, **kwargs: _FakePGConn()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_psycopg_rows)

    db._apply_postgres_schema("postgresql://admin:pass@localhost:5432/flightdeck")
    joined = "\n".join(executed)

    for col in EXPECTED_MATTERS_12_COLUMNS:
        assert f"ALTER TABLE matters ADD COLUMN IF NOT EXISTS {col} " in joined
    assert "ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT ''" in joined
    assert "CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_tenant_idempotency" in joined
    assert "WHERE idempotency_key <> ''" in joined

    for fn_name in (
        "resolve_tenant_api_key_by_prefix",
        "list_tenant_api_keys_admin",
        "revoke_tenant_api_key_scoped",
        "resolve_subscription_by_stripe",
    ):
        assert f"CREATE OR REPLACE FUNCTION {fn_name}" in joined
        assert "SECURITY DEFINER" in joined

    for tbl in EXPECTED_RLS_TABLES:
        assert f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY" in joined
        assert f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY" in joined
        assert f"CREATE POLICY tenant_isolation ON {tbl} " in joined
    assert executed[-1] == "COMMIT"

    # 1d. deploy/postgres/init-rls.sql mirrors all 14 RLS tables, columns, partial index, and grants
    init_sql = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS quote_line_items" in init_sql
    assert "CREATE TABLE IF NOT EXISTS stripe_webhook_events" in init_sql
    for col in EXPECTED_MATTERS_12_COLUMNS:
        assert re.search(rf"\b{col}\b", init_sql), f"Missing {col} in init-rls.sql"
    assert "idempotency_key TEXT NOT NULL DEFAULT ''" in init_sql
    assert "idx_usage_events_tenant_idempotency" in init_sql
    for tbl in EXPECTED_RLS_TABLES:
        assert f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;" in init_sql
        assert f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;" in init_sql
        assert f"CREATE POLICY tenant_isolation ON {tbl}" in init_sql
    for fn_sig in (
        "resolve_tenant_api_key_by_prefix(TEXT)",
        "list_tenant_api_keys_admin()",
        "revoke_tenant_api_key_scoped(BIGINT, TEXT, TEXT)",
        "resolve_subscription_by_stripe(TEXT, TEXT)",
    ):
        assert f"GRANT EXECUTE ON FUNCTION {fn_sig} TO flightdeck_app;" in init_sql


def test_postgres_rls_helpers_bind_tenant_and_use_security_definer_resolvers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str | None, str, Any]] = []

    class _FakeCursor:
        def __init__(self, sql: str, params: Any) -> None:
            self._sql = sql
            self._params = params
            self.rowcount = 1

        def fetchone(self) -> dict[str, Any] | None:
            if "INSERT INTO tenant_api_keys" in self._sql:
                return {"id": 42}
            if "revoke_tenant_api_key_scoped" in self._sql:
                return {"affected": 1}
            if "resolve_subscription_by_stripe" in self._sql:
                return {
                    "tenant_id": "tenant-acme",
                    "entity": "FieldIT",
                    "plan_code": "pro",
                    "plan_id": "fieldit_pro",
                    "status": "active",
                    "stripe_customer_id": "cus_123",
                    "stripe_subscription_id": "sub_123",
                    "seat_count": 5,
                    "active_seats": 1,
                    "current_period_start": None,
                    "current_period_end": "",
                    "grace_until": "",
                    "cancel_at_period_end": 0,
                    "provisioned": 1,
                    "last_payment_error": "",
                    "last_synced_at": "2026-12-27T00:00:00Z",
                    "created_at": "2026-12-27T00:00:00Z",
                    "updated_at": "2026-12-27T00:00:00Z",
                }
            if "SELECT COUNT(*) AS c FROM matters" in self._sql:
                return {"c": 0}
            return None

        def fetchall(self) -> list[dict[str, Any]]:
            if "resolve_tenant_api_key_by_prefix" in self._sql:
                return []
            return []

    class _FakeConn:
        def __init__(self, bound_tid: str | None) -> None:
            self._bound_tid = bound_tid

        def execute(self, sql: str, params: Any = None) -> _FakeCursor:
            calls.append((self._bound_tid, sql, params))
            return _FakeCursor(sql, params)

    @contextlib.contextmanager
    def _fake_pg_tx(tenant_id: str | None = None, *, dsn: str | None = None) -> Any:
        yield _FakeConn(tenant_id)

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_tx)

    # 1. create_tenant_api_key binds the target tenant_id
    created = db.create_tenant_api_key("tenant-acme", role="tenant_operator")
    assert created["id"] == 42
    assert calls[-1][0] == "tenant-acme"

    # 2. lookup_tenant_api_key queries SECURITY DEFINER resolve_tenant_api_key_by_prefix
    db.lookup_tenant_api_key("fd_live_1234567890abcdef")
    assert "resolve_tenant_api_key_by_prefix(%s)" in calls[-1][1]

    # 3. revoke_tenant_api_key calls SECURITY DEFINER revoke_tenant_api_key_scoped
    assert db.revoke_tenant_api_key(key_id=42) is True
    assert "revoke_tenant_api_key_scoped(%s, %s, %s)" in calls[-1][1]

    # 4. list_tenant_api_keys binds tenant_id when scoped and uses admin resolver when unscoped
    db.list_tenant_api_keys(tenant_id="tenant-acme")
    assert calls[-1][0] == "tenant-acme"
    db.list_tenant_api_keys()
    assert "list_tenant_api_keys_admin()" in calls[-1][1]

    # 5. find_subscription_by_stripe calls SECURITY DEFINER resolve_subscription_by_stripe
    sub = db.find_subscription_by_stripe(stripe_subscription_id="sub_123")
    assert sub is not None and sub["tenant_id"] == "tenant-acme"
    assert "resolve_subscription_by_stripe(%s, %s)" in calls[-1][1]

    # 6. get_billing_status_snapshot binds target tenant_id
    calls.clear()
    db.get_billing_status_snapshot(tenant_id="tenant-acme")
    assert all(bound_tid == "tenant-acme" for bound_tid, _, _ in calls)

    # 7. record_stripe_webhook_event normalizes empty tenant_id to DEFAULT_TENANT_ID
    calls.clear()
    res = db.record_stripe_webhook_event("evt_rls_001", "invoice.paid", "", "sha256abc")
    assert res["accepted"] is True
    assert calls[-1][0] == db.DEFAULT_TENANT_ID
    assert calls[-1][2][2] == db.DEFAULT_TENANT_ID


# ---------------------------------------------------------------------------
# 2. SQLite MAT-YYYYMMDD-001 Collision Handling in check_matter_access
# ---------------------------------------------------------------------------


def test_sqlite_check_matter_access_handles_same_day_matter_id_collision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_sqlite(monkeypatch, tmp_path)
    db.ensure_tenant("tenant-a", "Tenant A")
    db.ensure_tenant("tenant-b", "Tenant B")

    # Both tenants allocate their first matter on the same day -> both get MAT-YYYYMMDD-001
    mid_a = db.next_matter_id("tenant-a")
    mid_b = db.next_matter_id("tenant-b")
    assert mid_a == mid_b
    assert mid_a.endswith("-001")

    db.create_matter(matter_id=mid_a, tenant_id="tenant-a", entity="FieldIT", nickname="Alpha 001")
    db.create_matter(matter_id=mid_b, tenant_id="tenant-b", entity="FieldIT", nickname="Beta 001")

    # Tenant A accesses its own MAT-YYYYMMDD-001 -> allowed
    handler_a = _DummyHandler("tenant-a")
    ok_a, resolved_a = db.check_matter_access(handler_a, mid_a)
    assert ok_a is True
    assert resolved_a == mid_a
    assert handler_a.status_code is None

    # Tenant B accesses its own colliding MAT-YYYYMMDD-001 -> allowed (no 403!)
    handler_b = _DummyHandler("tenant-b")
    ok_b, resolved_b = db.check_matter_access(handler_b, mid_b)
    assert ok_b is True
    assert resolved_b == mid_b
    assert handler_b.status_code is None

    # Tenant A creates a second matter (-002) that Tenant B does NOT own -> Tenant B gets 403
    mid_a2 = db.next_matter_id("tenant-a")
    assert mid_a2.endswith("-002")
    db.create_matter(matter_id=mid_a2, tenant_id="tenant-a", entity="FieldIT", nickname="Alpha Only")

    handler_b_denied = _DummyHandler("tenant-b")
    ok_denied, resolved_denied = db.check_matter_access(handler_b_denied, mid_a2)
    assert ok_denied is False
    assert resolved_denied is None
    assert handler_b_denied.status_code == 403
    assert handler_b_denied.json_body is not None
    assert handler_b_denied.json_body["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Nonexistent matter -> 404
    handler_b_404 = _DummyHandler("tenant-b")
    ok_404, resolved_404 = db.check_matter_access(handler_b_404, "MAT-20990101-999")
    assert ok_404 is False
    assert resolved_404 is None
    assert handler_b_404.status_code == 404
    assert handler_b_404.json_body is not None
    assert handler_b_404.json_body["error"] == "matter_not_found"


# ---------------------------------------------------------------------------
# 3. usage_events Idempotency & Legacy Migration
# ---------------------------------------------------------------------------


def test_usage_events_idempotency_deduplicates_retries_and_migrates_legacy_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_sqlite(monkeypatch, tmp_path)

    first = db.record_usage_event(
        tenant_id="tenant-a",
        event_type="typst_compile",
        matter_id="MAT-20261227-001",
        quantity=1,
        billing_period="2026-12",
        idempotency_key="compile-req-001",
    )
    assert first["id"] > 0
    assert first["idempotency_key"] == "compile-req-001"
    assert first["deduplicated"] is False

    # Retry with identical (tenant_id, idempotency_key) returns existing row without double-counting
    retry = db.record_usage_event(
        tenant_id="tenant-a",
        event_type="typst_compile",
        matter_id="MAT-20261227-001",
        quantity=5,
        billing_period="2026-12",
        idempotency_key="compile-req-001",
    )
    assert retry["id"] == first["id"]
    assert retry["quantity"] == 1
    assert retry["deduplicated"] is True

    # Different tenant can reuse the same idempotency_key independently
    other_tenant = db.record_usage_event(
        tenant_id="tenant-b",
        event_type="typst_compile",
        matter_id="MAT-20261227-001",
        quantity=1,
        billing_period="2026-12",
        idempotency_key="compile-req-001",
    )
    assert other_tenant["id"] != first["id"]
    assert other_tenant["deduplicated"] is False

    # Empty idempotency_key still allows multiple events
    e1 = db.record_usage_event(
        tenant_id="tenant-a",
        event_type="matter_create",
        quantity=1,
        billing_period="2026-12",
    )
    e2 = db.record_usage_event(
        tenant_id="tenant-a",
        event_type="matter_create",
        quantity=1,
        billing_period="2026-12",
    )
    assert e1["id"] != e2["id"]

    # Monthly usage totals are accurate (1 compile, 2 matter_create)
    usage = db.get_monthly_usage("tenant-a", billing_period="2026-12")
    assert usage["compiles_used"] == 1
    assert usage["matters_used"] == 2
    assert usage["total_events"] == 3

    # Verify legacy SQLite database without idempotency_key column upgrades cleanly
    legacy_dir = tmp_path / "legacy_usage" / "data"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_db = legacy_dir / "flightdeck.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            """
            CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                matter_id TEXT NOT NULL DEFAULT '',
                event_type TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                stage_code TEXT NOT NULL DEFAULT '',
                billing_period TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(legacy_dir))
    monkeypatch.setattr(db, "DB_PATH", str(legacy_db))
    db.init_db()

    r1 = db.record_usage_event("tenant-legacy", "typst_compile", billing_period="2026-12", idempotency_key="k1")
    r2 = db.record_usage_event("tenant-legacy", "typst_compile", billing_period="2026-12", idempotency_key="k1")
    assert r1["id"] == r2["id"]
    assert r2["deduplicated"] is True


# ---------------------------------------------------------------------------
# 4. Tenant-Partitioned Print-Pack and Logo Paths (with Legacy Fallback)
# ---------------------------------------------------------------------------


def test_standalone_print_pack_and_tenant_logo_paths_are_tenant_partitioned(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = _init_isolated_sqlite(monkeypatch, tmp_path)

    # 4a. Standalone print-pack output resolves inside data/tenants/<tenant_id>/print_pack/
    handler = _DummyHandler("tenant-acme")
    target = print_pack._resolve_output_target(handler, {"entity": "FieldIT"})
    assert target is not None
    out_dir, entity, created_at, resolved_tid, resolved_slug = target
    expected_pp = (data_dir / "tenants" / "tenant-acme" / "print_pack").resolve()
    assert Path(out_dir).resolve() == expected_pp
    assert entity == "FieldIT"
    assert created_at is None
    assert resolved_tid == "tenant-acme"
    assert resolved_slug is None
    assert expected_pp.is_dir()

    # Path traversal in tenant_id is rejected
    bad_handler = _DummyHandler("../escape")
    with pytest.raises(ValueError):
        print_pack._resolve_output_target(bad_handler, {"entity": "FieldIT"})

    # 4b. _tenant_logos_dir partitions under data/tenants/<tenant_id>/logos/ and rejects traversal
    acme_logos_dir = Path(branding._tenant_logos_dir("tenant-acme"))
    assert acme_logos_dir.resolve() == (data_dir / "tenants" / "tenant-acme" / "logos").resolve()
    with pytest.raises(ValueError):
        branding._tenant_logos_dir("../escape")

    # 4c. Legacy fallback works when only data/tenant_logos/<slug>/ file exists
    legacy_dir = data_dir / "tenant_logos" / "northstar"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_logo = legacy_dir / "brand.png"
    legacy_logo.write_bytes(_MINIMAL_PNG)

    resolved_legacy = branding._resolve_logo_path("brand.png", tenant_slug="northstar")
    assert Path(resolved_legacy).resolve() == legacy_logo.resolve()
    resolved_legacy_tid = branding.resolve_tenant_logo_path("brand.png", tenant_id="northstar")
    assert Path(resolved_legacy_tid).resolve() == legacy_logo.resolve()

    # 4d. Partitioned data/tenants/<tenant_id>/logos/ takes precedence over legacy path
    partitioned_dir = data_dir / "tenants" / "northstar" / "logos"
    partitioned_dir.mkdir(parents=True, exist_ok=True)
    partitioned_logo = partitioned_dir / "brand.png"
    partitioned_logo.write_bytes(_MINIMAL_PNG)

    resolved_primary = branding._resolve_logo_path("brand.png", tenant_slug="northstar")
    assert Path(resolved_primary).resolve() == partitioned_logo.resolve()
    resolved_primary_tid = branding.resolve_tenant_logo_path("brand.png", tenant_id="northstar")
    assert Path(resolved_primary_tid).resolve() == partitioned_logo.resolve()

    # 4e. Cross-tenant traversal and symlink escapes are rejected
    other_dir = data_dir / "tenants" / "other-tenant" / "logos"
    other_dir.mkdir(parents=True, exist_ok=True)
    secret_logo = other_dir / "secret.png"
    secret_logo.write_bytes(_MINIMAL_PNG)

    assert branding._resolve_logo_path("../other-tenant/logos/secret.png", tenant_slug="northstar") == ""
    assert branding.resolve_tenant_logo_path("../other-tenant/logos/secret.png", tenant_id="northstar") == ""

    escape_link = partitioned_dir / "escape.png"
    os.symlink(secret_logo, escape_link)
    assert branding._resolve_logo_path("escape.png", tenant_slug="northstar") == ""
    assert branding.resolve_tenant_logo_path("escape.png", tenant_id="northstar") == ""
