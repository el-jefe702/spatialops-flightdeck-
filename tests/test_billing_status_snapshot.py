"""Regression tests for single-snapshot GET /api/billing/status and indexed usage aggregation."""
from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(REPO_ROOT / "backend"), str(REPO_ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import billing  # noqa: E402
import db  # noqa: E402
from backend import app as flightdeck_app  # noqa: E402


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    db.init_db()
    return data_dir


class _CapturingHandler(flightdeck_app.FlightDeckAPIHandler):
    def __init__(self, path: str, headers: Dict[str, str], raw_body: bytes = b"") -> None:
        self.path = path
        self.headers = headers  # type: ignore[assignment]
        self.rfile = io.BytesIO(raw_body)
        self.wfile = io.BytesIO()
        self.sent: List[Tuple[int, Any]] = []

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self._last_status_code = int(code)
        self._last_json_payload = payload
        self.sent.append((code, payload))


class _CountingLock:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.acquisitions = 0

    def __enter__(self) -> Any:
        self.acquisitions += 1
        return self._inner.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._inner.__exit__(exc_type, exc, tb)


def _trace_billing_status_request(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    headers: Dict[str, str],
) -> Tuple[int, Dict[str, Any], int, List[str], int]:
    orig_get_conn = db.get_conn
    tx_count = 0
    select_queries: List[str] = []

    @contextlib.contextmanager
    def _traced_get_conn(db_path: str | None = None, *, readonly: bool = False):
        nonlocal tx_count
        tx_count += 1
        with orig_get_conn(db_path, readonly=readonly) as conn:
            def _trace(sql: str) -> None:
                normalized = " ".join(sql.strip().split())
                if normalized.upper().startswith("SELECT"):
                    select_queries.append(normalized)

            conn.set_trace_callback(_trace)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    lock_counter = _CountingLock(flightdeck_app.STATE_LOCK)
    monkeypatch.setattr(db, "get_conn", _traced_get_conn)
    monkeypatch.setattr(flightdeck_app, "STATE_LOCK", lock_counter)

    handler = _CapturingHandler(path, headers)
    handler.do_GET()
    assert handler.sent, "Expected handler to send a JSON response"
    code, payload = handler.sent[0]
    return code, payload, tx_count, select_queries, lock_counter.acquisitions


def _legacy_expected_status(tenant_id: str, entity: str, now_ts: float) -> Dict[str, Any]:
    """Compose the exact pre-consolidation merged payload using direct helper calls."""
    stdlib_status = billing.get_billing_status(tenant_id=tenant_id, now=now_ts)
    sync_status = flightdeck_app.get_billing_status(tenant_id=tenant_id, entity=entity, now=now_ts)
    merged_usage = dict(stdlib_status.get("usage") or {})
    merged_usage.update(sync_status.get("usage") or {})
    merged_status = dict(sync_status)
    merged_status.update(stdlib_status)
    merged_status["usage"] = merged_usage
    return merged_status


def _seed_sample_tenant_data(tenant_id: str, *, billing_period: str | None = None) -> None:
    now = db.utc_now()
    period = billing_period or db.current_billing_period()
    with db.get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tenants (tenant_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (tenant_id, "Snapshot Test Tenant", now, now),
        )
        matters = [
            ("MAT-20261227-001", "FieldIT", 0),
            ("MAT-20261227-002", "FieldIT-WhiteLabel", 0),
            ("MAT-20261227-003", "it_whitelabel", 0),
            ("MAT-20261227-004", "IT Field Services", 0),
            ("MAT-20261227-005", "FieldIT", 1),  # archived: excluded
            ("MAT-20261227-006", "SpatialOps", 0),  # non-FieldIT: excluded
        ]
        for mid, entity, archived in matters:
            conn.execute(
                """
                INSERT INTO matters (
                    matter_id, revision, entity, isolated, selected_stage, frozen_release,
                    pricing_tier, quote_usd, webhook_queue_count, idempotency_locked,
                    created_at, updated_at, archived, tenant_id
                ) VALUES (?, 'v1.1', ?, 1, '00', 0, 'PARTNER_25', 3600.0, 0, 1, ?, ?, ?, ?)
                """,
                (mid, entity, now, now, archived, tenant_id),
            )
    db.record_usage_event(tenant_id, "matter_create", matter_id="MAT-20261227-001", quantity=2, billing_period=period)
    db.record_usage_event(tenant_id, "typst_compile", matter_id="MAT-20261227-001", quantity=3, billing_period=period)
    db.record_usage_event(tenant_id, "invoice_compile", matter_id="MAT-20261227-002", quantity=1, billing_period=period)
    db.record_usage_event(tenant_id, "stage_mutation", matter_id="MAT-20261227-002", quantity=5, billing_period=period)
    # Earlier billing period must not pollute current period counts
    db.record_usage_event(tenant_id, "typst_compile", matter_id="MAT-20261227-001", quantity=9, billing_period="2020-01")


def test_billing_status_active_plan_query_budget_and_payload_equivalence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    tid = "tenant-active"
    fixed_now = 1798365600.0
    _seed_sample_tenant_data(tid, billing_period=db.current_billing_period(fixed_now))
    db.upsert_subscription(
        tid,
        plan_id="fieldit_pro",
        status="active",
        seat_count=5,
        active_seats=2,
        provisioned=True,
        last_synced_at=db.utc_now(),
    )

    monkeypatch.setattr(flightdeck_app.time, "time", lambda: fixed_now)

    expected = _legacy_expected_status(tid, "FieldIT", fixed_now)
    code, payload, tx_count, select_queries, lock_acquisitions = _trace_billing_status_request(
        monkeypatch,
        f"/api/billing/status?tenant_id={tid}&entity=FieldIT",
        {"X-Tenant-Id": tid},
    )

    assert code == 200
    assert tx_count == 1
    assert len(select_queries) <= 4, f"Expected <=4 SELECTs, got {len(select_queries)}: {select_queries}"
    assert lock_acquisitions == 1
    assert all("created_at LIKE" not in q for q in select_queries)
    assert payload == expected
    assert payload["usage"]["active_fieldit_matters"] == 4
    assert payload["usage"]["compiles_this_month"] == 4
    assert payload["usage"]["events_this_month"] == 11
    assert payload["usage"]["matters_used"] == 2
    assert payload["usage"]["compiles_used"] == 4
    assert payload["usage"]["total_events"] == 11


def test_billing_status_inactive_plan_fallback_stays_in_single_transaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    tid = "tenant-legacy-plan"
    fixed_now = 1798365600.0
    _seed_sample_tenant_data(tid, billing_period=db.current_billing_period(fixed_now))
    now = db.utc_now()
    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO plans (
                plan_code, plan_id, display_name, name, description,
                monthly_price_usd, monthly_price_cents, currency, stripe_price_id,
                seat_limit, max_matters, monthly_matter_quota,
                max_compiles_per_month, monthly_compile_quota,
                features_json, active, created_at, updated_at
            ) VALUES (
                'legacy_tier', 'fieldit_legacy_tier', 'FieldIT Legacy', 'FieldIT Legacy',
                'Retired plan', 29.0, 2900, 'usd', 'price_legacy',
                3, 15, 15, 40, 40, '[]', 0, ?, ?
            )
            """,
            (now, now),
        )
    db.upsert_subscription(
        tid,
        plan_id="fieldit_legacy_tier",
        status="active",
        seat_count=3,
        active_seats=1,
        provisioned=True,
        last_synced_at=now,
    )

    monkeypatch.setattr(flightdeck_app.time, "time", lambda: fixed_now)

    expected = _legacy_expected_status(tid, "FieldIT", fixed_now)
    code, payload, tx_count, select_queries, lock_acquisitions = _trace_billing_status_request(
        monkeypatch,
        f"/api/billing/status?tenant_id={tid}&entity=FieldIT",
        {"X-Tenant-Id": tid},
    )

    assert code == 200
    assert tx_count == 1
    assert len(select_queries) <= 5, f"Expected <=5 SELECTs for inactive plan, got {len(select_queries)}: {select_queries}"
    assert lock_acquisitions == 1
    assert payload == expected
    assert payload["plan"]["plan_id"] == "fieldit_legacy_tier"
    assert payload["plan"]["active"] is False
    assert all(p["plan_id"] != "fieldit_legacy_tier" for p in payload["plans"])


def test_billing_status_unsubscribed_and_exempt_entity_equivalence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    tid = "tenant-unsub"
    fixed_now = 1798365600.0
    monkeypatch.setattr(flightdeck_app.time, "time", lambda: fixed_now)

    for entity in ("FieldIT", "SpatialOps"):
        expected = _legacy_expected_status(tid, entity, fixed_now)
        code, payload, tx_count, select_queries, lock_acquisitions = _trace_billing_status_request(
            monkeypatch,
            f"/api/billing/status?tenant_id={tid}&entity={entity}",
            {"X-Tenant-Id": tid},
        )
        assert code == 200
        assert tx_count == 1
        assert len(select_queries) <= 4
        assert lock_acquisitions == 1
        assert payload == expected


def test_explain_query_plan_uses_idx_usage_events_tenant_period(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    tid = "tenant-eqp"
    period = db.current_billing_period()
    db.record_usage_event(tid, "typst_compile", quantity=1, billing_period=period)

    def _capture_usage_sql(fn: Any) -> List[str]:
        orig_get_conn = db.get_conn
        captured: List[str] = []

        @contextlib.contextmanager
        def _traced(db_path: str | None = None, *, readonly: bool = False):
            with orig_get_conn(db_path, readonly=readonly) as conn:
                def _trace(sql: str) -> None:
                    norm = " ".join(sql.strip().split())
                    if "FROM usage_events" in norm:
                        captured.append(norm)

                conn.set_trace_callback(_trace)
                try:
                    yield conn
                finally:
                    conn.set_trace_callback(None)

        monkeypatch.setattr(db, "get_conn", _traced)
        try:
            fn()
        finally:
            monkeypatch.setattr(db, "get_conn", orig_get_conn)
        return captured

    snapshot_sql = _capture_usage_sql(lambda: db.get_billing_status_snapshot(tid, billing_period=period))
    summary_sql = _capture_usage_sql(lambda: db.get_usage_summary(tid, month_prefix=period))

    assert len(snapshot_sql) == 1
    assert len(summary_sql) == 1
    for sql in snapshot_sql + summary_sql:
        assert "created_at LIKE" not in sql
        assert f"billing_period = '{period}'" in sql

    with db.get_conn() as conn:
        for sql in snapshot_sql + summary_sql:
            traced_plan = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
            traced_details = " | ".join(str(r["detail"]) for r in traced_plan)
            assert (
                "SEARCH usage_events USING INDEX idx_usage_events_tenant_period (tenant_id=? AND billing_period=?)"
                in traced_details
            )


def test_direct_helper_calls_preserve_backward_compatible_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    tid = "tenant-direct"
    _seed_sample_tenant_data(tid)
    db.upsert_subscription(
        tid,
        plan_id="fieldit_starter",
        status="active",
        seat_count=2,
        active_seats=1,
        provisioned=True,
        last_synced_at=db.utc_now(),
    )

    usage = db.get_usage_summary(tid)
    assert usage == {
        "active_fieldit_matters": 4,
        "compiles_this_month": 4,
        "events_this_month": 11,
    }

    ent = billing.check_entitlement("FieldIT", tenant_id=tid, action="stage_mutation")
    assert ent["allowed"] is True

    stdlib_status = billing.get_billing_status(tenant_id=tid)
    assert stdlib_status["ok"] is True
    assert stdlib_status["usage"]["compiles_used"] == 4

    app_ent = flightdeck_app.evaluate_billing_entitlement("FieldIT", tenant_id=tid, action="mutation")
    assert app_ent["allowed"] is True

    app_status = flightdeck_app.get_billing_status(tenant_id=tid, entity="FieldIT")
    assert app_status["ok"] is True
    assert app_status["entitled"] is True
    assert app_status["usage"]["active_fieldit_matters"] == 4


def test_billing_status_snapshot_isolates_active_fieldit_matters_by_tenant_sqlite_and_postgres(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sqlite3

    data_dir = _init_temp_db(monkeypatch, tmp_path)
    db_path = data_dir / "flightdeck.db"
    now = db.utc_now()
    with db.get_conn() as conn:
        for tid in ("tenant-a", "tenant-b"):
            conn.execute(
                "INSERT OR IGNORE INTO tenants (tenant_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (tid, f"Tenant {tid}", now, now),
            )
        rows = [
            ("MAT-20261227-101", "FieldIT", 0, "tenant-a"),
            ("MAT-20261227-102", "FieldIT-WhiteLabel", 0, "tenant-a"),
            ("MAT-20261227-103", "FieldIT", 1, "tenant-a"),  # archived
            ("MAT-20261227-201", "FieldIT", 0, "tenant-b"),
            ("MAT-20261227-202", "it_whitelabel", 0, "tenant-b"),
            ("MAT-20261227-203", "IT Field Services", 0, "tenant-b"),
            ("MAT-20261227-204", "SpatialOps", 0, "tenant-b"),  # internal exempt
        ]
        for mid, entity, archived, tid in rows:
            conn.execute(
                """
                INSERT INTO matters (
                    matter_id, revision, entity, isolated, selected_stage, frozen_release,
                    pricing_tier, quote_usd, webhook_queue_count, idempotency_locked,
                    created_at, updated_at, archived, tenant_id
                ) VALUES (?, 'v1.1', ?, 1, '00', 0, 'PARTNER_25', 3600.0, 0, 1, ?, ?, ?, ?)
                """,
                (mid, entity, now, now, archived, tid),
            )

    # SQLite snapshot & HTTP endpoint isolation
    snap_a = db.get_billing_status_snapshot("tenant-a")
    snap_b = db.get_billing_status_snapshot("tenant-b")
    assert snap_a["usage_summary"]["active_fieldit_matters"] == 2
    assert snap_b["usage_summary"]["active_fieldit_matters"] == 3

    code_a, body_a, _, _, _ = _trace_billing_status_request(
        monkeypatch, "/api/billing/status?tenant_id=tenant-a&entity=FieldIT", {"X-Tenant-Id": "tenant-a"}
    )
    code_b, body_b, _, _, _ = _trace_billing_status_request(
        monkeypatch, "/api/billing/status?tenant_id=tenant-b&entity=FieldIT", {"X-Tenant-Id": "tenant-b"}
    )
    assert code_a == 200 and body_a["usage"]["active_fieldit_matters"] == 2
    assert code_b == 200 and body_b["usage"]["active_fieldit_matters"] == 3

    # PostgreSQL path: explicit pg_transaction(tid) binding + tenant_id = %s predicate
    recorded_tenants: List[Any] = []
    executed_sql: List[str] = []

    class _FakePgConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str, params: Any = ()) -> Any:
            executed_sql.append(" ".join(sql.strip().split()))
            return self._inner.execute(sql.replace("%s", "?"), params)

    @contextlib.contextmanager
    def _fake_pg_transaction(tenant_id: str | None = None, *, dsn: str | None = None):
        recorded_tenants.append(tenant_id)
        conn = sqlite3.connect(db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield _FakePgConn(conn)
            conn.commit()
        finally:
            conn.close()

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)

    pg_snap_a = db.get_billing_status_snapshot("tenant-a")
    pg_snap_b = db.get_billing_status_snapshot("tenant-b")
    assert pg_snap_a["usage_summary"]["active_fieldit_matters"] == 2
    assert pg_snap_b["usage_summary"]["active_fieldit_matters"] == 3
    assert recorded_tenants == ["tenant-a", "tenant-b"]
    assert any("FROM matters" in sql and "tenant_id = %s" in sql for sql in executed_sql)
