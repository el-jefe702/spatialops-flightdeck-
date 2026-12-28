"""Regression tests for P0 MVP Postgres schema/RLS parity, SQLite MAT ID collisions,
usage_events idempotency, and tenant-partitioned print-pack/logo paths.
"""

from __future__ import annotations

import contextlib
import io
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

import app as flightdeck_app  # noqa: E402
import billing  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402
import print_pack  # noqa: E402
import routes_stage01  # noqa: E402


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
        "list_tenant_brands_admin",
    ):
        assert f"CREATE OR REPLACE FUNCTION {fn_name}" in joined
        assert "SECURITY DEFINER" in joined
    assert "REVOKE ALL ON FUNCTION list_tenant_brands_admin() FROM PUBLIC" in joined
    assert "GRANT EXECUTE ON FUNCTION list_tenant_brands_admin() TO flightdeck_app;" in joined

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
        "list_tenant_brands_admin()",
    ):
        assert f"REVOKE ALL ON FUNCTION {fn_sig} FROM PUBLIC;" in init_sql
        assert f"GRANT EXECUTE ON FUNCTION {fn_sig} TO flightdeck_app;" in init_sql
    brands_fn_match = re.search(
        r"CREATE OR REPLACE FUNCTION list_tenant_brands_admin\(\)(.*?)\$\$;",
        init_sql,
        re.DOTALL,
    )
    assert brands_fn_match is not None
    brands_fn_body = brands_fn_match.group(1)
    assert "SECURITY DEFINER" in brands_fn_body
    assert "SET search_path = public, pg_temp" in brands_fn_body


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


# ---------------------------------------------------------------------------
# 5. Wave 7 PostgreSQL Parity & RLS Bug Fixes
# ---------------------------------------------------------------------------


def test_bulk_matter_import_postgres_branch_avoids_sqlite_and_handles_duplicates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Seed a separate backing SQLite file strictly inside the fake PG shim so we can verify
    # real SQL execution, per-tenant sequences, and duplicate checks without touching DB_PATH.
    backing_dir = tmp_path / "pg_backing"
    backing_dir.mkdir(parents=True, exist_ok=True)
    backing_db = backing_dir / "backing.sqlite"
    db.reset_init_state()
    monkeypatch.setattr(db, "DATA_DIR", str(backing_dir))
    monkeypatch.setattr(db, "DB_PATH", str(backing_db))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_DATABASE_URL", raising=False)
    db.init_db()

    # Point DB_PATH at a fresh path that must NEVER be created under PostgreSQL mode.
    forbidden_sqlite = tmp_path / "must_not_exist" / "flightdeck.db"
    monkeypatch.setattr(db, "DB_PATH", str(forbidden_sqlite))

    executed_sql: list[str] = []
    bound_tenants: list[str | None] = []

    class _StrictFakePGConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
            assert "?" not in sql, f"PostgreSQL import query must use %s placeholders, not ?: {sql}"
            executed_sql.append(sql)
            translated = (
                sql.replace("%s", "?")
                .replace(" FOR UPDATE", "")
                .replace("GREATEST(", "MAX(")
            )
            return self._inner.execute(translated, params)

    @contextlib.contextmanager
    def _fake_pg_tx(tenant_id: str | None = None, *, dsn: str | None = None) -> Any:
        bound_tenants.append(tenant_id)
        conn = sqlite3.connect(backing_db, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON;")
            yield _StrictFakePGConn(conn)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _forbid_sqlite(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("SQLite get_write_conn/get_conn must not be called in PostgreSQL mode")

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_tx)
    monkeypatch.setattr(db, "get_write_conn", _forbid_sqlite)
    monkeypatch.setattr(db, "get_conn", _forbid_sqlite)

    handler1 = _DummyHandler("tenant-acme")
    handled1 = routes_stage01.handle_post_stage01(
        handler1,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261228-010",
                    "entity": "FieldIT",
                    "nickname": "Explicit ID Matter",
                },
                {
                    "entity": "FieldIT",
                    "nickname": "Auto Allocated 1",
                },
                {
                    "entity": "FieldIT",
                    "nickname": "Auto Allocated 2",
                },
            ]
        },
    )
    assert handled1 is True
    assert handler1.status_code == 201
    assert handler1.json_body is not None
    assert handler1.json_body["status"] == "imported"
    assert handler1.json_body["imported_count"] == 3
    assert handler1.json_body["error_count"] == 0
    created_ids = [row["matter_id"] for row in handler1.json_body["created"]]
    assert created_ids[0] == "MAT-20261228-010"
    assert len(set(created_ids)) == 3
    assert bound_tenants == ["tenant-acme"]
    assert not forbidden_sqlite.exists()
    assert any("SELECT 1 FROM matters WHERE tenant_id = %s AND matter_id = %s" in s for s in executed_sql)

    # Second import with a duplicate matter_id reports duplicate_matter_id and still imports new rows
    handler2 = _DummyHandler("tenant-acme")
    handled2 = routes_stage01.handle_post_stage01(
        handler2,
        "/api/matters/import",
        {
            "rows": [
                {
                    "matter_id": "MAT-20261228-010",
                    "entity": "FieldIT",
                    "nickname": "Duplicate Row",
                },
                {
                    "entity": "FieldIT",
                    "nickname": "Fresh Row",
                },
            ]
        },
    )
    assert handled2 is True
    assert handler2.status_code == 201
    assert handler2.json_body is not None
    assert handler2.json_body["imported_count"] == 1
    assert handler2.json_body["error_count"] == 1
    assert handler2.json_body["errors"][0]["error"] == "duplicate_matter_id"
    assert handler2.json_body["errors"][0]["matter_id"] == "MAT-20261228-010"
    assert not forbidden_sqlite.exists()


def test_find_subscription_by_stripe_fails_closed_without_aborted_tx_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed_sql: list[str] = []

    class _AbortingPGConn:
        def __init__(self, error_to_raise: Exception) -> None:
            self._aborted = False
            self._error = error_to_raise

        def execute(self, sql: str, params: Any = None) -> Any:
            if self._aborted:
                raise AssertionError(f"Executed SQL on an already-aborted PG transaction: {sql}")
            executed_sql.append(sql)
            self._aborted = True
            raise self._error

    current_error: list[Exception] = [
        RuntimeError("function resolve_subscription_by_stripe(text, text) does not exist")
    ]

    @contextlib.contextmanager
    def _fake_pg_tx(tenant_id: str | None = None, *, dsn: str | None = None) -> Any:
        yield _AbortingPGConn(current_error[0])

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_tx)

    # Missing SECURITY DEFINER resolver must fail closed without any direct subscriptions fallback
    with pytest.raises(RuntimeError, match="resolve_subscription_by_stripe"):
        db.find_subscription_by_stripe(stripe_subscription_id="sub_non_internal")

    assert len(executed_sql) == 1
    assert "resolve_subscription_by_stripe(%s, %s)" in executed_sql[0]
    assert not any("FROM subscriptions" in s for s in executed_sql)

    # Unrelated DB errors are re-raised directly without touching the aborted transaction
    executed_sql.clear()
    current_error[0] = ConnectionError("pg_connection_lost")
    with pytest.raises(ConnectionError, match="pg_connection_lost"):
        db.find_subscription_by_stripe(stripe_customer_id="cus_non_internal")
    assert len(executed_sql) == 1


def test_list_tenant_brands_uses_security_definer_admin_helper_under_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str | None, str, Any]] = []

    def _brand_row(slug: str, name: str) -> dict[str, Any]:
        return {
            "subdomain_slug": slug,
            "tenant_id": slug,
            "entity": "it_whitelabel",
            "display_name": name,
            "tagline": "",
            "issuer_line": f"ISSUED BY {name.upper()}",
            "logo_path": "",
            "logo_mime": "",
            "primary_color": "#0F172A",
            "background_color": "#FFFFFF",
            "accent_color": "#0284C7",
            "panel_color": "#F8FAFC",
            "masthead_text_color": "#FFFFFF",
            "rule_color": "#CBD5E1",
            "muted_color": "#64748B",
            "text_color": "#0F172A",
            "font_heading": "Inter",
            "font_body": "Inter",
            "font_mono": "JetBrains Mono",
            "font_caption": "Inter",
            "website_enabled": 0,
            "site_title": "",
            "site_description": "",
            "base_url": "",
            "index_body": "",
            "studio_kit_json": "",
            "site_enabled": 0,
            "site_config_json": "{}",
            "created_at": "2026-12-28T00:00:00Z",
            "updated_at": "2026-12-28T00:00:00Z",
        }

    all_brands = [
        _brand_row("internal", "Internal Brand"),
        _brand_row("tenant-acme", "Acme FieldIT"),
        _brand_row("tenant-beta", "Beta FieldIT"),
    ]

    class _FakeCursor:
        def __init__(self, sql: str, params: Any) -> None:
            self._sql = sql
            self._params = params

        def fetchall(self) -> list[dict[str, Any]]:
            if "list_tenant_brands_admin()" in self._sql:
                return list(all_brands)
            if "FROM tenant_brands WHERE tenant_id = %s" in self._sql:
                target = self._params[0]
                return [b for b in all_brands if b["tenant_id"] == target]
            raise AssertionError(f"Unexpected SQL in list_tenant_brands: {self._sql}")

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

    # Admin listing (tenant_id=None) uses SECURITY DEFINER list_tenant_brands_admin()
    admin_rows = db.list_tenant_brands()
    assert [r["subdomain_slug"] for r in admin_rows] == ["internal", "tenant-acme", "tenant-beta"]
    assert "list_tenant_brands_admin()" in calls[-1][1]

    # Scoped listing (tenant_id='tenant-acme') binds tenant-acme and queries tenant_brands directly
    scoped_rows = db.list_tenant_brands(tenant_id="tenant-acme")
    assert [r["subdomain_slug"] for r in scoped_rows] == ["tenant-acme"]
    assert calls[-1][0] == "tenant-acme"
    assert "FROM tenant_brands WHERE tenant_id = %s" in calls[-1][1]


def test_billing_normalize_tenant_id_parity_and_status_returns_400(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_isolated_sqlite(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)

    # Valid lowercase tenant IDs and empty default preserve existing behavior
    assert billing.normalize_tenant_id("") == "default"
    assert billing.normalize_tenant_id(None, default="") == ""
    assert billing.normalize_tenant_id("acme-corp") == "acme-corp"
    assert billing.normalize_tenant_id("tenant_pg_a") == "tenant_pg_a"

    # Uppercase letters and dots raise ValueError("invalid_tenant_id") consistently
    for bad_tid in ("Acme.Corp", "ACME", "acme.corp", "Bad_Tenant"):
        with pytest.raises(ValueError, match=r"^invalid_tenant_id$"):
            billing.normalize_tenant_id(bad_tid)

    class _CapturingBillingHandler(flightdeck_app.FlightDeckAPIHandler):
        def __init__(self, path: str, headers: dict[str, str]) -> None:
            self.path = path
            self.headers = headers  # type: ignore[assignment]
            self.rfile = io.BytesIO(b"")
            self.wfile = io.BytesIO()
            self.sent: list[tuple[int, Any]] = []

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.sent.append((int(code), payload))

    # GET /api/billing/status?tenant_id=Acme.Corp returns HTTP 400 (never HTTP 500)
    # on both SQLite and PostgreSQL before touching the database.
    handler_sqlite = _CapturingBillingHandler("/api/billing/status?tenant_id=Acme.Corp", {})
    handler_sqlite.do_GET()
    assert handler_sqlite.sent
    assert handler_sqlite.sent[0][0] == 400
    assert handler_sqlite.sent[0][1] == {"ok": False, "error": "invalid_tenant_id"}

    def _forbid_snapshot(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("get_billing_status_snapshot must not be called for invalid tenant_id")

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "get_billing_status_snapshot", _forbid_snapshot)
    handler_pg = _CapturingBillingHandler("/api/billing/status?tenant_id=Acme.Corp", {})
    handler_pg.do_GET()
    assert handler_pg.sent
    assert handler_pg.sent[0][0] == 400
    assert handler_pg.sent[0][1] == {"ok": False, "error": "invalid_tenant_id"}


def test_init_rls_sql_statements_are_idempotent_and_preserve_dml_only_grants() -> None:
    """Verify every SQL statement in deploy/postgres/init-rls.sql is idempotent across
    repeated runs and keeps flightdeck_app restricted to DML-only grants with NOBYPASSRLS."""
    sql_text = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")

    # Strip full-line SQL comments and split into statements while respecting $$...$$ dollar blocks
    cleaned_lines = [line for line in sql_text.splitlines() if not line.lstrip().startswith("--")]
    cleaned = "\n".join(cleaned_lines)

    statements: list[str] = []
    buf: list[str] = []
    in_dollar = False
    i = 0
    while i < len(cleaned):
        if cleaned[i : i + 2] == "$$":
            in_dollar = not in_dollar
            buf.append("$$")
            i += 2
            continue
        ch = cleaned[i]
        if ch == ";" and not in_dollar:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    trailing = "".join(buf).strip()
    if trailing:
        statements.append(trailing)

    assert len(statements) > 50, "Expected full schema/RLS/grant statement set in init-rls.sql"

    dropped_policies: set[tuple[str, str]] = set()
    for stmt in statements:
        upper = " ".join(stmt.upper().split())
        if upper.startswith("DO $$"):
            assert "NOBYPASSRLS" in upper
            assert "NOSUPERUSER" in upper
            assert "NOCREATEDB" in upper
            assert "NOCREATEROLE" in upper
        elif upper.startswith("CREATE TABLE"):
            assert upper.startswith("CREATE TABLE IF NOT EXISTS "), f"Non-idempotent CREATE TABLE: {stmt[:80]}"
        elif upper.startswith("CREATE INDEX") or upper.startswith("CREATE UNIQUE INDEX"):
            assert "IF NOT EXISTS" in upper, f"Non-idempotent CREATE INDEX: {stmt[:80]}"
        elif upper.startswith("CREATE FUNCTION") or upper.startswith("CREATE OR REPLACE FUNCTION"):
            assert upper.startswith("CREATE OR REPLACE FUNCTION "), f"Non-idempotent CREATE FUNCTION: {stmt[:80]}"
        elif upper.startswith("DROP POLICY"):
            m = re.match(r"DROP POLICY IF EXISTS (\S+) ON (\S+)", upper)
            assert m is not None, f"DROP POLICY must use IF EXISTS: {stmt[:80]}"
            dropped_policies.add((m.group(1), m.group(2)))
        elif upper.startswith("CREATE POLICY"):
            m = re.match(r"CREATE POLICY (\S+) ON (\S+)", upper)
            assert m is not None, f"Unexpected CREATE POLICY syntax: {stmt[:80]}"
            assert (m.group(1), m.group(2)) in dropped_policies, (
                f"CREATE POLICY {m.group(1)} ON {m.group(2)} must be preceded by DROP POLICY IF EXISTS"
            )
        elif upper.startswith("ALTER TABLE"):
            is_rls_toggle = "ENABLE ROW LEVEL SECURITY" in upper or "FORCE ROW LEVEL SECURITY" in upper
            is_add_col_if_not_exists = "ADD COLUMN IF NOT EXISTS" in upper
            assert is_rls_toggle or is_add_col_if_not_exists, (
                f"Non-idempotent ALTER TABLE in init-rls.sql: {stmt[:100]}"
            )
        elif upper.startswith("GRANT "):
            assert "TO FLIGHTDECK_APP" in upper
            assert "ALL PRIVILEGES" not in upper
            assert "CREATE" not in upper
            assert "TRUNCATE" not in upper
            assert "TRIGGER" not in upper
            assert "REFERENCES" not in upper
            assert (
                upper.startswith("GRANT USAGE ON SCHEMA PUBLIC TO FLIGHTDECK_APP")
                or upper.startswith("GRANT SELECT, INSERT, UPDATE, DELETE ON ")
                or upper.startswith("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA PUBLIC TO FLIGHTDECK_APP")
                or upper.startswith("GRANT EXECUTE ON FUNCTION ")
            ), f"Unexpected privilege grant in init-rls.sql: {stmt[:100]}"
        elif upper.startswith("REVOKE "):
            assert "FROM PUBLIC" in upper
        else:
            raise AssertionError(f"Unclassified statement in init-rls.sql (verify idempotency): {stmt[:100]}")

    # Verify all _POSTGRES_MATTERS_MIGRATION_COLUMNS have idempotent ALTER TABLE ADD COLUMN IF NOT EXISTS
    for col_name, _ in db._POSTGRES_MATTERS_MIGRATION_COLUMNS:
        assert f"ALTER TABLE matters ADD COLUMN IF NOT EXISTS {col_name} " in sql_text
    assert "ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS idempotency_key " in sql_text
    assert "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS tenant_id " in sql_text
    assert "ALTER TABLE tenant_brands ADD COLUMN IF NOT EXISTS studio_kit_json " in sql_text

