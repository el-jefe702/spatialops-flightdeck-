"""Regression, concurrency, parity, and benchmark tests for narrow DB read helpers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as api_app
import db
import doc_helpers
import recursive_self_improve as rsi
import routes_get


class _FakeGetHandler:
    """Minimal HTTP handler stub for routes_get.handle_get."""

    def __init__(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        tenant_id: str | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.path = path
        self.headers = headers or {}
        if tenant_id is not None:
            self.tenant_id = tenant_id
        self.auth_principal = principal or db.LOCAL_ADMIN_PRINCIPAL
        self.status_code: int | None = None
        self.json_body: Any = None
        self.raw_headers: dict[str, str] = {}
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload
        if send_body:
            self.wfile.write(json.dumps(payload).encode("utf-8"))

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, key: str, value: str) -> None:
        self.raw_headers[key] = value

    def end_headers(self) -> None:
        pass


class _FakePostHandler(api_app.FlightDeckAPIHandler):
    """Lightweight handler subclass for directly testing POST entitlement helpers."""

    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        tenant_id: str | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.headers = headers or {}
        if tenant_id is not None:
            self.tenant_id = tenant_id
        self.auth_principal = principal or db.LOCAL_ADMIN_PRINCIPAL


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_file = tmp_path / "flightdeck.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr(db, "DB_PATH", str(db_file))
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "_INITIALIZED_DB_PATH", None, raising=False)
    monkeypatch.setattr(
        rsi,
        "get_rsi_summary",
        lambda: {"generation": 3, "current_score": 98.5},
    )
    db.init_db()
    return db_file


def _seed_populated_matter(
    tenant_id: str = "acme-ops",
    matter_id: str = "MAT-20261230-001",
    *,
    entity: str = "SLCreations",
    triage_count: int = 12,
    event_count: int = 30,
    line_item_count: int = 6,
) -> str:
    db.create_matter(
        tenant_id,
        matter_id,
        entity=entity,
        nickname="Alpha Pavilion",
        intake_summary="Full architectural scan and bespoke pavilion fabrication " * 5,
        isolated=True,
    )
    db.update_state(
        tenant_id,
        {
            "matter_id": matter_id,
            "selectedStage": "03-m1",
            "frozenRelease": True,
            "webhookQueueCount": 4,
            "pricing_tier": "STANDARD_100",
            "overhead_floor_usd": 450.0,
            "full_value_usd": 4800.0,
            "quote_usd": 5125.50,
            "tax_rate_pct": 8.25,
            "tax_exempt": False,
            "deposit_type": "percent",
            "deposit_value": 40.0,
            "payment_terms": "Net 30",
            "issue_date": "2026-12-15",
            "due_date": "2027-01-14",
            "client_name": "Jordan Mercer",
            "client_company": "Mercer Studio LLC",
            "client_email": "jordan@mercer.example",
            "client_address": "400 Main St, Las Vegas, NV 89101",
            "gates": {
                "00": "PASS",
                "01": "PASS",
                "02": "FILES_PRODUCED",
                "02c": "PASS",
                "03-m1": "APPROVED",
                "03-m2": "PENDING",
                "04": "PENDING",
            },
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )
    items = [
        {
            "title": f"Deliverable Package {idx + 1}",
            "category": "Fabrication",
            "quantity": 2.0,
            "unit_label": "hrs",
            "unit_rate": 175.0 + idx * 25.0,
            "taxable": (idx % 2 == 0),
        }
        for idx in range(line_item_count)
    ]
    db.replace_quote_line_items(tenant_id, matter_id, items)

    now = db.utc_now()
    with db.get_conn() as conn:
        for i in range(triage_count):
            conn.execute(
                "INSERT INTO triage_items (tenant_id, id, matter_id, priority, title, detail, status, resolved_at) "
                "VALUES (?, ?, ?, 'P2', ?, ?, 'OPEN', NULL)",
                (tenant_id, f"TRI-{matter_id}-{i:03d}", matter_id, f"Triage {i}", f"Detail {i}"),
            )
        for i in range(event_count):
            conn.execute(
                "INSERT INTO events (tenant_id, matter_id, ts, actor, msg) VALUES (?, ?, ?, 'operator', ?)",
                (tenant_id, matter_id, now, f"Audit event {i} for {matter_id}"),
            )

    doc_helpers.put_matter_bytes(
        matter_id,
        "deliverable_spec.txt",
        b"SpatialOps deliverable content\n",
        tenant_id=tenant_id,
    )
    return matter_id


@contextmanager
def _capture_sqlite_queries(monkeypatch: pytest.MonkeyPatch):
    """Capture every SQL statement executed via db.get_conn()."""
    queries: list[str] = []
    orig_get_conn = db.get_conn

    @contextmanager
    def _traced_get_conn(*args: Any, **kwargs: Any):
        with orig_get_conn(*args, **kwargs) as conn:
            conn.set_trace_callback(queries.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "get_conn", _traced_get_conn)
    yield queries


def _select_queries(sql_log: list[str]) -> list[str]:
    return [q.strip() for q in sql_log if q.strip().upper().startswith("SELECT")]


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


# ---------------------------------------------------------------------------
# 1. SQL Query Count & Table-Access Regression Tests
# ---------------------------------------------------------------------------


def test_identity_call_sites_execute_at_most_one_query_and_skip_get_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    mid = _seed_populated_matter("acme-ops", "MAT-20261230-001")

    def _forbid_get_state(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("db.get_state() must not be called on narrow identity paths")

    monkeypatch.setattr(db, "get_state", _forbid_get_state)
    monkeypatch.setattr(routes_get.db, "get_state", _forbid_get_state)

    # 1. GET /api/stage02/files (explicit matter_id and omitted matter_id)
    for url in (
        f"/api/stage02/files?tenant_id=acme-ops&matter_id={mid}",
        "/api/stage02/files?tenant_id=acme-ops",
    ):
        with _capture_sqlite_queries(monkeypatch) as sql_log:
            handler = _FakeGetHandler(url)
            routes_get.handle_get(handler)
        assert handler.status_code == 200
        assert handler.json_body["matter_id"] == mid
        selects = _select_queries(sql_log)
        assert len(selects) <= 1, f"Expected <=1 SELECT for {url}, got {selects}"
        joined = "\n".join(selects).lower()
        for forbidden in ("stage_gates", "triage_items", "events", "quote_line_items"):
            assert forbidden not in joined

    # 2. GET /api/stage02/file (explicit matter_id and omitted matter_id)
    for url in (
        f"/api/stage02/file?tenant_id=acme-ops&matter_id={mid}&name=deliverable_spec.txt&raw=1",
        "/api/stage02/file?tenant_id=acme-ops&name=deliverable_spec.txt&raw=1",
    ):
        with _capture_sqlite_queries(monkeypatch) as sql_log:
            handler = _FakeGetHandler(url)
            routes_get.handle_get(handler)
        assert handler.status_code == 200
        assert handler.json_body["name"] == "deliverable_spec.txt"
        selects = _select_queries(sql_log)
        assert len(selects) <= 1, f"Expected <=1 SELECT for {url}, got {selects}"
        joined = "\n".join(selects).lower()
        for forbidden in ("stage_gates", "triage_items", "events", "quote_line_items"):
            assert forbidden not in joined

    # 3. _resolve_billable_context (omitted matter_id)
    post_handler = _FakePostHandler(tenant_id="acme-ops")
    with _capture_sqlite_queries(monkeypatch) as sql_log:
        ent, resolved_mid = post_handler._resolve_billable_context("/api/stage02/run", {}, tenant_id="acme-ops")
    assert ent == "SLCreations"
    assert resolved_mid == mid
    selects = _select_queries(sql_log)
    assert len(selects) <= 1, f"Expected <=1 SELECT for _resolve_billable_context, got {selects}"
    joined = "\n".join(selects).lower()
    for forbidden in ("stage_gates", "triage_items", "events", "quote_line_items"):
        assert forbidden not in joined

    # 4. _resolve_entity_and_matter (omitted matter_id)
    with _capture_sqlite_queries(monkeypatch) as sql_log:
        ent2, resolved_mid2 = post_handler._resolve_entity_and_matter("/api/stage02/run", {}, tenant_id="acme-ops")
    assert ent2 == "SLCreations"
    assert resolved_mid2 == mid
    selects = _select_queries(sql_log)
    assert len(selects) <= 1, f"Expected <=1 SELECT for _resolve_entity_and_matter, got {selects}"
    joined = "\n".join(selects).lower()
    for forbidden in ("stage_gates", "triage_items", "events", "quote_line_items"):
        assert forbidden not in joined


def test_hud_and_quote_routes_execute_at_most_two_queries_and_skip_unrelated_tables(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    mid = _seed_populated_matter("acme-ops", "MAT-20261230-002")

    def _forbid_get_state(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("db.get_state() must not be called on HUD or quote routes")

    monkeypatch.setattr(db, "get_state", _forbid_get_state)
    monkeypatch.setattr(routes_get.db, "get_state", _forbid_get_state)

    # 1. GET /api/esp32/hud must run <=2 queries, skip triage/events/quote_line_items and compute_quote_totals
    orig_compute = db.compute_quote_totals

    def _forbid_compute(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("compute_quote_totals() must not be called on /api/esp32/hud")

    monkeypatch.setattr(db, "compute_quote_totals", _forbid_compute)
    for url in (
        f"/api/esp32/hud?tenant_id=acme-ops&matter_id={mid}",
        "/api/esp32/hud?tenant_id=acme-ops",
    ):
        with _capture_sqlite_queries(monkeypatch) as sql_log:
            h_hud = _FakeGetHandler(url)
            routes_get.handle_get(h_hud)
        assert h_hud.status_code == 200
        assert h_hud.json_body["mid"] == mid
        selects = _select_queries(sql_log)
        assert len(selects) <= 2, f"Expected <=2 SELECTs for {url}, got {selects}"
        joined = "\n".join(selects).lower()
        assert "select *" not in joined
        assert "03-m1" in joined or "stage_code in" in joined
        for forbidden in ("triage_items", "events", "quote_line_items"):
            assert forbidden not in joined

    monkeypatch.setattr(db, "compute_quote_totals", orig_compute)

    # 2. GET /api/stage03m1/quote must run <=2 queries and skip stage_gates/triage_items/events
    for url in (
        f"/api/stage03m1/quote?tenant_id=acme-ops&matter_id={mid}",
        "/api/stage03m1/quote?tenant_id=acme-ops",
    ):
        with _capture_sqlite_queries(monkeypatch) as sql_log:
            h_quote = _FakeGetHandler(url)
            routes_get.handle_get(h_quote)
        assert h_quote.status_code == 200
        assert h_quote.json_body["matter_id"] == mid
        assert len(h_quote.json_body["line_items"]) == 6
        selects = _select_queries(sql_log)
        assert len(selects) <= 2, f"Expected <=2 SELECTs for {url}, got {selects}"
        joined = "\n".join(selects).lower()
        assert "select *" not in joined
        for forbidden in ("stage_gates", "triage_items", "events"):
            assert forbidden not in joined


# ---------------------------------------------------------------------------
# 2. Zero STATE_LOCK Acquisition Concurrency Verification
# ---------------------------------------------------------------------------


def test_all_six_call_sites_never_acquire_state_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    mid = _seed_populated_matter("acme-ops", "MAT-20261230-003")

    lock_acquired = threading.Event()
    release_lock = threading.Event()

    def _hold_state_lock() -> None:
        with db.STATE_LOCK:
            lock_acquired.set()
            release_lock.wait(timeout=10.0)

    holder = threading.Thread(target=_hold_state_lock, daemon=True)
    holder.start()
    assert lock_acquired.wait(timeout=2.0), "Background thread failed to acquire STATE_LOCK"

    try:
        assert db.STATE_LOCK.locked() is True

        def _run_all_six() -> dict[str, Any]:
            h_files = _FakeGetHandler(f"/api/stage02/files?tenant_id=acme-ops&matter_id={mid}")
            routes_get.handle_get(h_files)

            h_file = _FakeGetHandler(
                f"/api/stage02/file?tenant_id=acme-ops&matter_id={mid}&name=deliverable_spec.txt&raw=1"
            )
            routes_get.handle_get(h_file)

            h_hud = _FakeGetHandler(f"/api/esp32/hud?tenant_id=acme-ops&matter_id={mid}")
            routes_get.handle_get(h_hud)

            h_quote = _FakeGetHandler(f"/api/stage03m1/quote?tenant_id=acme-ops&matter_id={mid}")
            routes_get.handle_get(h_quote)

            post_h = _FakePostHandler(tenant_id="acme-ops")
            ctx = post_h._resolve_billable_context("/api/stage02/run", {}, tenant_id="acme-ops")
            ent_mid = post_h._resolve_entity_and_matter("/api/stage02/run", {}, tenant_id="acme-ops")

            return {
                "files": (h_files.status_code, h_files.json_body),
                "file": (h_file.status_code, h_file.json_body),
                "hud": (h_hud.status_code, h_hud.json_body),
                "quote": (h_quote.status_code, h_quote.json_body),
                "billable_ctx": ctx,
                "entity_matter": ent_mid,
            }

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_run_all_six)
            results = future.result(timeout=3.0)

        assert results["files"][0] == 200
        assert results["files"][1]["matter_id"] == mid
        assert results["file"][0] == 200
        assert results["file"][1]["name"] == "deliverable_spec.txt"
        assert results["hud"][0] == 200
        assert results["hud"][1]["mid"] == mid
        assert results["quote"][0] == 200
        assert results["quote"][1]["matter_id"] == mid
        assert results["billable_ctx"] == ("SLCreations", mid)
        assert results["entity_matter"] == ("SLCreations", mid)
    finally:
        release_lock.set()
        holder.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 3. Full Response Parity, Empty States, 404 LookupError & Tenant Isolation
# ---------------------------------------------------------------------------


def test_full_response_parity_against_get_state_for_populated_and_empty_tenants(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    mid = _seed_populated_matter("acme-ops", "MAT-20261230-004")

    # Populated matter parity
    full_state = db.get_state("acme-ops", mid)
    ident = db.get_matter_identity("acme-ops", mid)
    hud_state = db.get_hud_state("acme-ops", mid)
    quote_state = db.get_quote_state("acme-ops", mid)

    assert ident == {
        "empty": False,
        "tenant_id": "acme-ops",
        "matter_id": full_state["matter_id"],
        "entity": full_state["entity"],
    }

    for key in (
        "empty",
        "tenant_id",
        "matter_id",
        "nickname",
        "entity",
        "selectedStage",
        "isolated",
        "quote_usd",
        "frozenRelease",
        "webhookQueueCount",
    ):
        assert hud_state[key] == full_state[key], f"HUD mismatch on {key}"
    assert hud_state["gates"] == {
        k: v for k, v in full_state["gates"].items() if k in ("03-m1", "02c")
    }

    for key in (
        "empty",
        "tenant_id",
        "matter_id",
        "entity",
        "pricing_tier",
        "overhead_floor_usd",
        "quote_line_items",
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
        "quote_totals",
    ):
        assert quote_state[key] == full_state[key], f"Quote mismatch on {key}"

    # Verify HTTP route responses match full_state projections
    h_hud = _FakeGetHandler(f"/api/esp32/hud?tenant_id=acme-ops&matter_id={mid}")
    routes_get.handle_get(h_hud)
    assert h_hud.status_code == 200
    hud_json = dict(h_hud.json_body)
    hud_json.pop("ts")
    assert hud_json == {
        "tid": "acme-ops",
        "empty": False,
        "mid": full_state["matter_id"],
        "nick": full_state["nickname"],
        "ent": full_state["entity"],
        "stg": full_state["selectedStage"],
        "iso": bool(full_state["isolated"]),
        "usd": float(full_state["quote_usd"]),
        "m1": full_state["gates"]["03-m1"],
        "qa": full_state["gates"]["02c"],
        "frz": bool(full_state["frozenRelease"]),
        "q": full_state["webhookQueueCount"],
        "gen": 3,
        "fit": 98.5,
    }

    h_quote = _FakeGetHandler(f"/api/stage03m1/quote?tenant_id=acme-ops&matter_id={mid}")
    routes_get.handle_get(h_quote)
    assert h_quote.status_code == 200
    assert h_quote.json_body == {
        "tenant_id": "acme-ops",
        "matter_id": full_state["matter_id"],
        "entity": full_state["entity"],
        "pricing_tier": full_state["pricing_tier"],
        "overhead_floor_usd": full_state["overhead_floor_usd"],
        "line_items": full_state["quote_line_items"],
        "commercial": {
            "tax_rate_pct": full_state["tax_rate_pct"],
            "tax_exempt": full_state["tax_exempt"],
            "deposit_type": full_state["deposit_type"],
            "deposit_value": full_state["deposit_value"],
            "payment_terms": full_state["payment_terms"],
            "issue_date": full_state["issue_date"],
            "due_date": full_state["due_date"],
            "client_name": full_state["client_name"],
            "client_company": full_state["client_company"],
            "client_email": full_state["client_email"],
            "client_address": full_state["client_address"],
        },
        "totals": full_state["quote_totals"],
    }

    # Empty tenant parity (no matters exist for empty-tenant)
    empty_full = db.get_state("empty-tenant", None)
    with _capture_sqlite_queries(monkeypatch) as empty_sql:
        empty_ident = db.get_matter_identity("empty-tenant", None)
        empty_hud = db.get_hud_state("empty-tenant", None)
        empty_quote = db.get_quote_state("empty-tenant", None)
    assert len(_select_queries(empty_sql)) == 3  # 1 query each when empty

    assert empty_ident["matter_id"] is None
    assert empty_ident["entity"] == empty_full["entity"]
    assert empty_hud["empty"] is True
    assert empty_hud["matter_id"] is None
    assert empty_hud["gates"] == {}
    assert empty_quote["empty"] is True
    assert empty_quote["matter_id"] is None
    assert empty_quote["quote_line_items"] == []
    assert empty_quote["quote_totals"] == {}

    # HTTP empty-state routes
    h_hud_empty = _FakeGetHandler("/api/esp32/hud?tenant_id=empty-tenant")
    routes_get.handle_get(h_hud_empty)
    assert h_hud_empty.status_code == 200
    assert h_hud_empty.json_body["empty"] is True
    assert h_hud_empty.json_body["nick"] == "NO ACTIVE MATTER"
    assert h_hud_empty.json_body["qa"] == "IDLE"
    assert h_hud_empty.json_body["m1"] == "UNAPPROVED"

    h_quote_empty = _FakeGetHandler("/api/stage03m1/quote?tenant_id=empty-tenant")
    routes_get.handle_get(h_quote_empty)
    assert h_quote_empty.status_code == 200
    assert h_quote_empty.json_body["matter_id"] is None
    assert h_quote_empty.json_body["line_items"] == []
    assert h_quote_empty.json_body["totals"] == {}

    h_files_empty = _FakeGetHandler("/api/stage02/files?tenant_id=empty-tenant")
    routes_get.handle_get(h_files_empty)
    assert h_files_empty.status_code == 200
    assert h_files_empty.json_body["empty"] is True
    assert h_files_empty.json_body["matter_id"] is None

    h_file_empty = _FakeGetHandler("/api/stage02/file?tenant_id=empty-tenant&name=foo.txt")
    routes_get.handle_get(h_file_empty)
    assert h_file_empty.status_code == 404
    assert h_file_empty.json_body == {"error": "no_active_matter"}


def test_missing_explicit_matter_id_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    mid_a = _seed_populated_matter("tenant-alpha", "MAT-20261230-101")
    missing_mid = "MAT-20261230-999"

    # Missing explicit matter_id raises LookupError in all three helpers
    for helper in (db.get_matter_identity, db.get_hud_state, db.get_quote_state):
        with pytest.raises(LookupError):
            helper("tenant-alpha", missing_mid)
        # Cross-tenant isolation: tenant-beta cannot see tenant-alpha's matter
        with pytest.raises(LookupError):
            helper("tenant-beta", mid_a)
        # Invalid tenant_id fails closed
        with pytest.raises(ValueError):
            helper("../evil-tenant", None)

    # HTTP 404 on missing explicit matter_id across all four GET routes
    for url in (
        f"/api/esp32/hud?tenant_id=tenant-alpha&matter_id={missing_mid}",
        f"/api/stage03m1/quote?tenant_id=tenant-alpha&matter_id={missing_mid}",
        f"/api/stage02/files?tenant_id=tenant-alpha&matter_id={missing_mid}",
        f"/api/stage02/file?tenant_id=tenant-alpha&matter_id={missing_mid}&name=a.txt",
    ):
        h = _FakeGetHandler(url)
        routes_get.handle_get(h)
        assert h.status_code == 404, f"Expected 404 for {url}, got {h.status_code}"
        assert h.json_body == {
            "error": "matter_not_found",
            "tenant_id": "tenant-alpha",
            "matter_id": missing_mid,
        }


# ---------------------------------------------------------------------------
# 4. PostgreSQL RLS Transaction Path Verification
# ---------------------------------------------------------------------------


def test_narrow_helpers_support_postgres_rls_transactions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[tuple[str, str, tuple[Any, ...]]] = []

    class _FakeCursor:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def fetchone(self) -> dict[str, Any] | None:
            return self._rows[0] if self._rows else None

        def fetchall(self) -> list[dict[str, Any]]:
            return list(self._rows)

    class _FakePgConn:
        def __init__(self, tid: str) -> None:
            self._tid = tid

        def execute(self, sql: str, params: Any = ()) -> _FakeCursor:
            pt = tuple(params)
            executed.append((self._tid, sql.strip(), pt))
            low = sql.lower()
            if "from matters" in low:
                return _FakeCursor(
                    [
                        {
                            "matter_id": "MAT-20261230-555",
                            "nickname": "PG Matter",
                            "entity": "SpatialOps",
                            "selected_stage": "03-m1",
                            "isolated": True,
                            "quote_usd": 1200.0,
                            "frozen_release": False,
                            "webhook_queue_count": 2,
                            "pricing_tier": "PARTNER_25",
                            "full_value_usd": 1200.0,
                            "overhead_floor_usd": 200.0,
                            "tax_rate_pct": 0.0,
                            "tax_exempt": True,
                            "deposit_type": "percent",
                            "deposit_value": 50.0,
                            "payment_terms": "Net 15",
                            "issue_date": "2026-12-20",
                            "due_date": "2027-01-04",
                            "client_name": "PG Client",
                            "client_company": "PG Corp",
                            "client_email": "pg@example.com",
                            "client_address": "123 PG Way",
                            "created_at": "2026-12-20T00:00:00Z",
                        }
                    ]
                )
            if "from stage_gates" in low:
                return _FakeCursor(
                    [
                        {"stage_code": "03-m1", "verdict": "APPROVED"},
                        {"stage_code": "02c", "verdict": "PASS"},
                    ]
                )
            if "from quote_line_items" in low:
                return _FakeCursor([])
            raise AssertionError(f"Unexpected PG query: {sql}")

    @contextmanager
    def _fake_pg_transaction(tenant_id: str | None = None):
        yield _FakePgConn(str(tenant_id))

    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)

    ident = db.get_matter_identity("pg-tenant", "MAT-20261230-555")
    hud = db.get_hud_state("pg-tenant", "MAT-20261230-555")
    quote = db.get_quote_state("pg-tenant", "MAT-20261230-555")

    assert ident["matter_id"] == "MAT-20261230-555"
    assert hud["gates"] == {"03-m1": "APPROVED", "02c": "PASS"}
    assert quote["matter_id"] == "MAT-20261230-555"
    assert quote["client_name"] == "PG Client"

    # 1 query for identity + 2 for HUD + 2 for quote = 5 total PG queries
    assert len(executed) == 5
    for tid, sql, params in executed:
        assert tid == "pg-tenant"
        assert "%s" in sql
        assert "?" not in sql
        assert "tenant_id = %s" in sql.lower()
        assert params[0] == "pg-tenant"


# ---------------------------------------------------------------------------
# 5. Repeatable Local Benchmark: Baseline (db.get_state) vs. Narrow Helpers
# ---------------------------------------------------------------------------


def test_benchmark_baseline_vs_narrow_helpers_query_counts_and_latencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    mid = _seed_populated_matter(
        "bench-tenant",
        "MAT-20261230-777",
        triage_count=30,
        event_count=60,
        line_item_count=15,
    )

    iterations = 20

    def _measure(fn) -> dict[str, float | int]:
        with _capture_sqlite_queries(monkeypatch) as sql_log:
            fn()
        q_count = len(_select_queries(sql_log))
        timings_ms: list[float] = []
        for _ in range(iterations):
            t0 = time.perf_counter()
            fn()
            timings_ms.append((time.perf_counter() - t0) * 1000.0)
        timings_ms.sort()
        return {
            "queries": q_count,
            "p50_ms": round(_percentile(timings_ms, 50), 3),
            "p95_ms": round(_percentile(timings_ms, 95), 3),
        }

    baseline_get_state = _measure(lambda: db.get_state("bench-tenant", mid))
    post_h = _FakePostHandler(tenant_id="bench-tenant")

    benchmarks = {
        "GET /api/stage02/files": _measure(
            lambda: routes_get.handle_get(
                _FakeGetHandler(f"/api/stage02/files?tenant_id=bench-tenant&matter_id={mid}")
            )
        ),
        "GET /api/stage02/file": _measure(
            lambda: routes_get.handle_get(
                _FakeGetHandler(
                    f"/api/stage02/file?tenant_id=bench-tenant&matter_id={mid}&name=deliverable_spec.txt&raw=1"
                )
            )
        ),
        "_resolve_billable_context": _measure(
            lambda: post_h._resolve_billable_context("/api/stage02/run", {}, tenant_id="bench-tenant")
        ),
        "_resolve_entity_and_matter": _measure(
            lambda: post_h._resolve_entity_and_matter("/api/stage02/run", {}, tenant_id="bench-tenant")
        ),
        "GET /api/esp32/hud": _measure(
            lambda: routes_get.handle_get(
                _FakeGetHandler(f"/api/esp32/hud?tenant_id=bench-tenant&matter_id={mid}")
            )
        ),
        "GET /api/stage03m1/quote": _measure(
            lambda: routes_get.handle_get(
                _FakeGetHandler(f"/api/stage03m1/quote?tenant_id=bench-tenant&matter_id={mid}")
            )
        ),
    }

    assert baseline_get_state["queries"] == 5
    assert benchmarks["GET /api/stage02/files"]["queries"] == 1
    assert benchmarks["GET /api/stage02/file"]["queries"] == 1
    assert benchmarks["_resolve_billable_context"]["queries"] == 1
    assert benchmarks["_resolve_entity_and_matter"]["queries"] == 1
    assert benchmarks["GET /api/esp32/hud"]["queries"] == 2
    assert benchmarks["GET /api/stage03m1/quote"]["queries"] == 2

    print("\n--- Narrow DB Read Helpers Benchmark (populated matter: 30 triage, 60 events, 15 line items) ---")
    print(
        f"Baseline db.get_state(): queries={baseline_get_state['queries']} "
        f"p50={baseline_get_state['p50_ms']}ms p95={baseline_get_state['p95_ms']}ms"
    )
    for name, stats in benchmarks.items():
        print(
            f"  {name:28s}: queries={stats['queries']} "
            f"p50={stats['p50_ms']}ms p95={stats['p95_ms']}ms"
        )

    # Ensure sqlite3 module import is exercised for type sanity & no unused import
    assert sqlite3.sqlite_version
