"""Regression and runtime verification tests for SQLite WAL hardening."""
from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from collections.abc import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_get  # noqa: E402
import routes_stage01  # noqa: E402


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    return data_dir, db_path


def test_get_conn_closes_on_normal_exit_and_exception(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()
    db.seed_demo_matter()

    with db.get_conn() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")

    leaked_conn: sqlite3.Connection | None = None
    with pytest.raises(RuntimeError, match="forced failure"):
        with db.get_conn() as conn_err:
            leaked_conn = conn_err
            conn_err.execute("BEGIN IMMEDIATE")
            conn_err.execute(
                "UPDATE matters SET nickname = 'SHOULD_ROLLBACK' WHERE matter_id = 'MAT-20261216-001'"
            )
            raise RuntimeError("forced failure")

    assert leaked_conn is not None
    with pytest.raises(sqlite3.ProgrammingError):
        leaked_conn.execute("SELECT 1")

    # Verify rollback occurred
    state = db.get_state("internal", "MAT-20261216-001")
    assert state["nickname"] != "SHOULD_ROLLBACK"


def test_write_helpers_execute_begin_immediate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()

    traced_batches: list[list[str]] = []
    orig_get_conn = db.get_conn

    @contextmanager
    def tracing_get_conn(db_path: str | None = None, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        batch: list[str] = []
        traced_batches.append(batch)
        with orig_get_conn(db_path, readonly=readonly) as conn:
            conn.set_trace_callback(batch.append)
            yield conn

    monkeypatch.setattr(db, "get_conn", tracing_get_conn)

    db.create_matter("internal", "MAT-20261226-201", entity="SpatialOps")
    assert any(s.strip().upper().startswith("BEGIN IMMEDIATE") for s in traced_batches[-1])

    db.update_state("internal", {"matter_id": "MAT-20261226-201", "nickname": "Immediate Lock Test"})
    assert any(s.strip().upper().startswith("BEGIN IMMEDIATE") for s in traced_batches[-1])

    db.record_webhook("internal", "idem-immediate-1", "sha-immediate-1", "n8n", matter_id="MAT-20261226-201")
    assert any(s.strip().upper().startswith("BEGIN IMMEDIATE") for s in traced_batches[-1])

    db.record_hard_failure("internal", "MAT-20261226-201", "Simulated hard failure")
    assert any(s.strip().upper().startswith("BEGIN IMMEDIATE") for s in traced_batches[-1])

    db.delete_matter("internal", "MAT-20261226-201")
    assert any(s.strip().upper().startswith("BEGIN IMMEDIATE") for s in traced_batches[-1])


def test_rolled_back_writes_emit_zero_jsonl_entries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, _ = _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()
    db.seed_demo_matter("internal")
    jsonl_path = data_dir / "tenants" / "internal" / "logs" / "flightdeck_events.jsonl"

    orig_read_state = db._read_state

    def boom_read_state(conn: sqlite3.Connection, tenant_id: str, matter_id: str | None = None) -> dict[str, Any]:
        raise sqlite3.OperationalError("simulated failure before commit")

    monkeypatch.setattr(db, "_read_state", boom_read_state)
    with pytest.raises(sqlite3.OperationalError, match="simulated failure before commit"):
        db.update_state("internal", {"matter_id": "MAT-20261216-001", "event": "phantom update event"})
    monkeypatch.setattr(db, "_read_state", orig_read_state)

    assert not jsonl_path.exists() or jsonl_path.read_text(encoding="utf-8").strip() == ""

    # Trigger rollback inside record_webhook after events INSERT by raising during commit
    orig_get_conn = db.get_conn

    @contextmanager
    def failing_commit_get_conn() -> Iterator[sqlite3.Connection]:
        with orig_get_conn() as conn:
            yield conn
            raise sqlite3.OperationalError("simulated commit failure")

    monkeypatch.setattr(db, "get_conn", failing_commit_get_conn)
    with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
        db.record_webhook("internal", "idem-rollback-1", "sha-rb-1", "n8n", matter_id="MAT-20261216-001")
    monkeypatch.setattr(db, "get_conn", orig_get_conn)

    assert not jsonl_path.exists() or jsonl_path.read_text(encoding="utf-8").strip() == ""

    # Confirm webhook row was also rolled back
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM webhook_idempotency WHERE idempotency_key = 'idem-rollback-1'"
        ).fetchone()
    assert row is None


def test_webhook_idempotency_fk_cascade_fresh_and_migrated_db(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Fresh database has ON DELETE CASCADE
    _setup_isolated_db(monkeypatch, tmp_path / "fresh")
    db.init_db()
    with db.get_conn() as conn:
        fks = conn.execute("PRAGMA foreign_key_list(webhook_idempotency)").fetchall()
    assert any(
        r["table"] == "matters"
        and r["from"] == "matter_id"
        and r["to"] == "matter_id"
        and str(r["on_delete"]).upper() == "CASCADE"
        for r in fks
    )

    # 2. Legacy database without FK is migrated, preserves valid rows, drops orphans, and is idempotent
    _, legacy_db = _setup_isolated_db(monkeypatch, tmp_path / "legacy")
    legacy_db.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(legacy_db)
    try:
        raw.executescript(
            """
            CREATE TABLE matters (
                matter_id TEXT PRIMARY KEY,
                revision TEXT NOT NULL DEFAULT 'v1.1',
                entity TEXT NOT NULL DEFAULT 'SpatialOps',
                isolated INTEGER NOT NULL DEFAULT 1,
                selected_stage TEXT NOT NULL DEFAULT '03-m1',
                frozen_release INTEGER NOT NULL DEFAULT 0,
                pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
                full_value_usd REAL NOT NULL DEFAULT 4800.0,
                overhead_floor_usd REAL NOT NULL DEFAULT 1420.0,
                quote_usd REAL NOT NULL DEFAULT 3600.0,
                quote_breakdown TEXT NOT NULL DEFAULT '',
                webhook_queue_count INTEGER NOT NULL DEFAULT 4,
                idempotency_locked INTEGER NOT NULL DEFAULT 1,
                nickname TEXT NOT NULL DEFAULT '',
                intake_summary TEXT NOT NULL DEFAULT '',
                discovery_json TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE webhook_idempotency (
                idempotency_key TEXT PRIMARY KEY,
                matter_id TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'n8n',
                received_at TEXT NOT NULL
            );
            INSERT INTO matters (matter_id, created_at, updated_at)
            VALUES ('MAT-20261216-001', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z');
            INSERT INTO webhook_idempotency (idempotency_key, matter_id, payload_sha256, source, received_at)
            VALUES
                ('valid-key', 'MAT-20261216-001', 'sha-valid', 'n8n', '2026-12-16T00:01:00Z'),
                ('orphan-key', 'MAT-99999999-999', 'sha-orphan', 'n8n', '2026-12-16T00:02:00Z');
            """
        )
        raw.commit()
    finally:
        raw.close()

    db.init_db()
    with db.get_conn() as conn:
        fks = conn.execute("PRAGMA foreign_key_list(webhook_idempotency)").fetchall()
        assert any(
            r["table"] == "matters"
            and r["from"] == "matter_id"
            and r["to"] == "matter_id"
            and str(r["on_delete"]).upper() == "CASCADE"
            for r in fks
        )
        rows = conn.execute(
            "SELECT idempotency_key, matter_id FROM webhook_idempotency ORDER BY idempotency_key"
        ).fetchall()
        assert [(r["idempotency_key"], r["matter_id"]) for r in rows] == [
            ("valid-key", "MAT-20261216-001")
        ]
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_webhook_idempotency_matter_id'"
        ).fetchone()
        assert idx is not None

    # Repeated init_db() skips table rebuild
    traced: list[str] = []
    orig_get_conn = db.get_conn

    @contextmanager
    def trace_init() -> Iterator[sqlite3.Connection]:
        with orig_get_conn() as conn:
            conn.set_trace_callback(traced.append)
            yield conn

    monkeypatch.setattr(db, "get_conn", trace_init)
    db.init_db()
    monkeypatch.setattr(db, "get_conn", orig_get_conn)
    assert not any("webhook_idempotency_new" in s for s in traced)

    # Deleting a matter cascade-deletes its webhook_idempotency rows
    db.create_matter("internal", "MAT-20261226-301")
    db.record_webhook("internal", "cascade-key-1", "sha-c1", "n8n", matter_id="MAT-20261226-301")
    db.delete_matter("internal", "MAT-20261226-301")
    with db.get_conn() as conn:
        rem = conn.execute(
            "SELECT 1 FROM webhook_idempotency WHERE idempotency_key = 'cascade-key-1'"
        ).fetchone()
    assert rem is None


def test_webhook_intake_unknown_matter_returns_404(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, _ = _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()

    class _FakePostHandler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {"Idempotency-Key": "idem-unknown-404", "X-Tenant-Id": "internal"}
            self.path: str = "/api/webhook/intake"
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = status_code
            self.payload = payload

    handler = _FakePostHandler()
    handled = routes_stage01.handle_post_stage01(
        handler,
        "/api/webhook/intake",
        {"matter_id": "MAT-20991231-999", "source": "n8n"},
    )
    assert handled is True
    assert handler.status_code == 404
    assert handler.payload["error"] == "matter_not_found"
    assert handler.payload["matter_id"] == "MAT-20991231-999"

    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM webhook_idempotency WHERE idempotency_key = 'idem-unknown-404'"
        ).fetchone()
    assert row is None

    jsonl_path = data_dir / "tenants" / "internal" / "logs" / "flightdeck_events.jsonl"
    assert not jsonl_path.exists() or jsonl_path.read_text(encoding="utf-8").strip() == ""


def test_health_endpoint_quick_check_ok_and_503_on_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, db_path = _setup_isolated_db(monkeypatch, tmp_path)
    rsi.reset_rsi_summary_cache()
    ledger_path = data_dir / "rsi_ledger.json"
    data_dir.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps({"generation": 2, "current_score": 98.0}), encoding="utf-8")
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))
    db.init_db()

    class _FakeGetHandler:
        def __init__(self, path: str, principal: Any = None) -> None:
            self.path = path
            self.principal = principal
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = status_code
            self.payload = payload

    # Healthy DB -> HTTP 200 with backward-compatible fields + explicit DB health status
    h_ok = _FakeGetHandler("/api/health")
    routes_get.handle_get(h_ok)
    assert h_ok.status_code == 200
    assert h_ok.payload["status"] == "ok"
    assert h_ok.payload["service"] == "workspace-api"
    assert h_ok.payload["storage"] == "sqlite-wal"
    assert h_ok.payload["db_ok"] is True
    assert h_ok.payload["db_status"] == "ok"

    # Corrupted DB file -> HTTP 503
    corrupt_path = tmp_path / "corrupt" / "flightdeck.db"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_bytes(b"not a valid sqlite database header" * 100)
    monkeypatch.setattr(db, "DATA_DIR", str(corrupt_path.parent))
    monkeypatch.setattr(db, "DB_PATH", str(corrupt_path))

    h_corrupt = _FakeGetHandler("/api/health")
    routes_get.handle_get(h_corrupt)
    assert h_corrupt.status_code == 503
    assert h_corrupt.payload["status"] == "degraded"
    assert h_corrupt.payload["db_ok"] is False
    assert h_corrupt.payload["db_status"] == "error"
    assert h_corrupt.payload["error"] == "database_unhealthy"

    # Default /api/health uses SELECT 1 AS ok (not PRAGMA quick_check) and returns 503 on bad result
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    seen_sql: list[str] = []

    class _FakeSelectOneConn:
        def __init__(self, row: Any) -> None:
            self._row = row

        def execute(self, sql: str) -> Any:
            seen_sql.append(sql)
            row = self._row

            class _Cur:
                def fetchone(self) -> Any:
                    return row

                def fetchall(self) -> list[tuple[str]]:
                    raise AssertionError(f"Unexpected fetchall() for default /api/health SQL: {sql}")

            return _Cur()

    @contextmanager
    def fake_empty_select_one() -> Iterator[Any]:
        yield _FakeSelectOneConn(None)

    monkeypatch.setattr(db, "get_conn", fake_empty_select_one)
    h_empty = _FakeGetHandler("/api/health")
    routes_get.handle_get(h_empty)
    assert seen_sql == ["SELECT 1 AS ok"]
    assert h_empty.status_code == 503
    assert h_empty.payload["status"] == "degraded"
    assert h_empty.payload["db_ok"] is False
    assert h_empty.payload["error"] == "database_unhealthy"
    assert "empty sqlite health check" in h_empty.payload["db_error"]

    seen_sql.clear()

    @contextmanager
    def fake_zero_select_one() -> Iterator[Any]:
        yield _FakeSelectOneConn((0,))

    monkeypatch.setattr(db, "get_conn", fake_zero_select_one)
    h_zero = _FakeGetHandler("/api/health")
    routes_get.handle_get(h_zero)
    assert seen_sql == ["SELECT 1 AS ok"]
    assert h_zero.status_code == 503
    assert h_zero.payload["db_ok"] is False
    assert "unexpected sqlite health check" in h_zero.payload["db_error"]

    # Explicit integrity=1 runs PRAGMA quick_check and returns HTTP 503 on non-ok
    seen_integrity_sql: list[str] = []

    class _FakeCorruptConn:
        def execute(self, sql: str) -> Any:
            seen_integrity_sql.append(sql)

            class _Cur:
                def fetchall(self) -> list[tuple[str]]:
                    return [("*** in database main *** Page 2 is never used",)]

            return _Cur()

    @contextmanager
    def fake_bad_quick_check() -> Iterator[Any]:
        yield _FakeCorruptConn()

    monkeypatch.setattr(db, "get_conn", fake_bad_quick_check)
    h_bad_qc = _FakeGetHandler("/api/health?integrity=1", principal=db.LOCAL_ADMIN_PRINCIPAL)
    routes_get.handle_get(h_bad_qc)
    assert seen_integrity_sql == ["PRAGMA quick_check;"]
    assert h_bad_qc.status_code == 503
    assert h_bad_qc.payload["db_ok"] is False
    assert "Page 2" in h_bad_qc.payload["db_error"]


def test_sigterm_shuts_down_app_and_truncates_wal(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    wal_path = Path(str(db_path) + "-wal")

    # Find a free ephemeral port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = os.environ.copy()
    env.update(
        {
            "FLIGHTDECK_API_HOST": "127.0.0.1",
            "FLIGHTDECK_API_PORT": str(port),
            "FLIGHTDECK_DATA_DIR": str(data_dir),
            "FLIGHTDECK_DB_PATH": str(db_path),
            "FLIGHTDECK_API_TOKEN": "test-sigterm-token",
        }
    )

    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "backend" / "app.py")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait for /api/health to respond 200
        deadline = time.monotonic() + 10.0
        healthy = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.0) as resp:
                    if resp.status == 200:
                        healthy = True
                        break
            except Exception:
                time.sleep(0.1)
        assert healthy, f"Server failed to become healthy. rc={proc.poll()}"

        # Perform writes via HTTP so WAL has frames
        create_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/matters",
            data=json.dumps({"matter_id": "MAT-20261216-001", "entity": "SpatialOps"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-FlightDeck-Token": "test-sigterm-token",
                "X-Tenant-Id": "internal",
            },
            method="POST",
        )
        with urllib.request.urlopen(create_req, timeout=2.0) as resp:
            assert resp.status == 201

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/state",
            data=json.dumps({"matter_id": "MAT-20261216-001", "nickname": "SIGTERM Test"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-FlightDeck-Token": "test-sigterm-token",
                "X-Tenant-Id": "internal",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            assert resp.status == 200

        # Also verify unknown matter_id webhook returns HTTP 404 over live HTTP
        wh_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/webhook/intake",
            data=json.dumps({"matter_id": "MAT-20991231-999", "source": "n8n"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-FlightDeck-Token": "test-sigterm-token",
                "X-Tenant-Id": "internal",
            },
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(wh_req, timeout=2.0)
        assert exc_info.value.code == 404
        err_body = json.loads(exc_info.value.read().decode("utf-8"))
        assert err_body["error"] == "matter_not_found"

        # Send SIGTERM and verify clean exit
        proc.send_signal(signal.SIGTERM)
        stdout, stderr = proc.communicate(timeout=10.0)
        assert proc.returncode == 0, f"Expected exit 0 on SIGTERM, got {proc.returncode}. stderr={stderr}"
        assert "WAL checkpointed" in stdout

        # After TRUNCATE checkpoint, -wal is either removed or 0 bytes
        assert not wal_path.exists() or wal_path.stat().st_size == 0

        # Data written before SIGTERM is safely persisted in main DB file
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                "SELECT nickname FROM matters WHERE matter_id = 'MAT-20261216-001'"
            ).fetchone()
            assert row is not None and row[0] == "SIGTERM Test"
        finally:
            conn.close()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5.0)


def test_all_protected_write_helpers_execute_begin_immediate_first(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()
    db.create_matter("internal", "MAT-20261227-101", entity="SpatialOps")

    traced_batches: list[list[str]] = []
    orig_get_conn = db.get_conn

    @contextmanager
    def tracing_get_conn(db_path: str | None = None, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        batch: list[str] = []
        traced_batches.append(batch)
        with orig_get_conn(db_path, readonly=readonly) as conn:
            conn.set_trace_callback(batch.append)
            yield conn

    monkeypatch.setattr(db, "get_conn", tracing_get_conn)

    def _assert_immediate_first(label: str) -> None:
        assert traced_batches, f"{label}: expected at least one traced SQLite batch"
        batch = traced_batches[-1]
        assert batch, f"{label}: expected SQL statements in traced batch"
        assert batch[0].strip().upper().startswith("BEGIN IMMEDIATE"), (
            f"{label}: expected BEGIN IMMEDIATE as first SQL statement, got {batch[0]!r}"
        )

    # 1. ensure_tenant
    db.ensure_tenant("tenant-trace-a", name="Tenant Trace A")
    _assert_immediate_first("ensure_tenant")

    # 2. next_matter_id
    db.next_matter_id("tenant-trace-a", date_ymd="20261227")
    _assert_immediate_first("next_matter_id")

    # 3. seed_demo_matter
    db.seed_demo_matter("tenant-trace-a")
    _assert_immediate_first("seed_demo_matter")

    # 4. clear_demo_matters
    db.clear_demo_matters("tenant-trace-a")
    _assert_immediate_first("clear_demo_matters")

    # 5. replace_quote_line_items
    replaced = db.replace_quote_line_items(
        "internal",
        "MAT-20261227-101",
        [{"title": "PCB Layout", "quantity": 1, "unit_rate": 500.0}],
    )
    _assert_immediate_first("replace_quote_line_items")
    assert len(replaced) == 1

    # 6. add_quote_line_item
    added = db.add_quote_line_item(
        "internal",
        "MAT-20261227-101",
        {"title": "Enclosure CAD", "quantity": 2, "unit_rate": 250.0},
    )
    _assert_immediate_first("add_quote_line_item")

    # 7. update_quote_line_item
    updated = db.update_quote_line_item(
        "internal",
        "MAT-20261227-101",
        int(added["id"]),
        {"quantity": 3},
    )
    _assert_immediate_first("update_quote_line_item")
    assert updated is not None

    # 8. reorder_quote_line_items
    db.reorder_quote_line_items(
        "internal",
        "MAT-20261227-101",
        [int(added["id"]), int(replaced[0]["id"])],
    )
    _assert_immediate_first("reorder_quote_line_items")

    # 9. delete_quote_line_item
    deleted = db.delete_quote_line_item("internal", "MAT-20261227-101", int(added["id"]))
    _assert_immediate_first("delete_quote_line_item")
    assert deleted is True

    # 10. save_quote_bundle
    db.save_quote_bundle(
        "internal",
        "MAT-20261227-101",
        {"client_name": "Trace Client", "client_email": "trace@example.com"},
    )
    _assert_immediate_first("save_quote_bundle")

    # 11. create_tenant_api_key
    created_key = db.create_tenant_api_key("tenant-trace-a", role="tenant_operator", label="trace-key")
    _assert_immediate_first("create_tenant_api_key")

    # 12. revoke_tenant_api_key
    revoked = db.revoke_tenant_api_key(key_id=int(created_key["id"]))
    _assert_immediate_first("revoke_tenant_api_key")
    assert revoked is True

    # 13. apply_billing_sync_event
    sync_res = db.apply_billing_sync_event(
        event_id="evt-trace-sync-1",
        tenant_id="tenant-trace-a",
        event_type="billing.sync",
        payload_sha256="sha-trace-sync-1",
        plan_data=None,
        subscription_data={"plan_code": "starter", "status": "active"},
    )
    _assert_immediate_first("apply_billing_sync_event")
    assert sync_res["applied"] is True

    # 14. upsert_subscription
    db.upsert_subscription("tenant-trace-a", "starter", status="active")
    _assert_immediate_first("upsert_subscription")

    # 15. record_usage_event
    db.record_usage_event("tenant-trace-a", "typst_compile", matter_id="MAT-20261227-101")
    _assert_immediate_first("record_usage_event")

    # 16. record_stripe_webhook_event
    stripe_res = db.record_stripe_webhook_event(
        "evt-trace-stripe-1",
        "invoice.paid",
        "tenant-trace-a",
        "sha-trace-stripe-1",
    )
    _assert_immediate_first("record_stripe_webhook_event")
    assert stripe_res["accepted"] is True

    # 17. Batch import write block in routes_stage01
    class _FakeImportHandler:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {"X-Tenant-Id": "tenant-trace-a"}
            self.path: str = "/api/matters/import"
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = status_code
            self.payload = payload

    import_handler = _FakeImportHandler()
    handled = routes_stage01.handle_post_stage01(
        import_handler,
        "/api/matters/import",
        {"matters": [{"entity": "SpatialOps", "nickname": "Batch Trace Matter"}]},
    )
    assert handled is True
    assert import_handler.status_code == 201
    _assert_immediate_first("routes_stage01.batch_import")

    # Verify read-only get_conn() callers stay in deferred mode (no BEGIN IMMEDIATE)
    db.get_state("internal", "MAT-20261227-101")
    assert not any(
        s.strip().upper().startswith("BEGIN IMMEDIATE") for s in traced_batches[-1]
    )


def test_concurrent_record_stripe_webhook_event_atomic_dedup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()

    num_threads = 12
    for round_idx in range(5):
        event_id = f"evt_stripe_race_{round_idx}"
        barrier = threading.Barrier(num_threads)
        results: list[dict[str, Any]] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(
            idx: int,
            *,
            _barrier: threading.Barrier = barrier,
            _event_id: str = event_id,
            _round_idx: int = round_idx,
            _lock: threading.Lock = lock,
            _results: list[dict[str, Any]] = results,
            _errors: list[BaseException] = errors,
        ) -> None:
            try:
                _barrier.wait(timeout=5.0)
                res = db.record_stripe_webhook_event(
                    _event_id,
                    "customer.subscription.updated",
                    "tenant-stripe",
                    f"sha-{_round_idx}-{idx}",
                )
                with _lock:
                    _results.append(res)
            except BaseException as exc:  # pragma: no cover - assertion target
                with _lock:
                    _errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15.0)

        assert errors == [], f"Unexpected errors in round {round_idx}: {errors}"
        assert len(results) == num_threads
        accepted = [r for r in results if r["accepted"]]
        deduped = [r for r in results if not r["accepted"]]
        assert len(accepted) == 1
        assert len(deduped) == num_threads - 1
        first_seen = accepted[0]["received_at"]
        assert all(r["first_seen_at"] == first_seen for r in deduped)


def test_concurrent_apply_billing_sync_event_atomic_dedup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()

    num_threads = 12
    for round_idx in range(5):
        event_id = f"evt_billing_race_{round_idx}"
        barrier = threading.Barrier(num_threads)
        results: list[dict[str, Any]] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(
            idx: int,
            *,
            _barrier: threading.Barrier = barrier,
            _event_id: str = event_id,
            _round_idx: int = round_idx,
            _lock: threading.Lock = lock,
            _results: list[dict[str, Any]] = results,
            _errors: list[BaseException] = errors,
        ) -> None:
            try:
                _barrier.wait(timeout=5.0)
                res = db.apply_billing_sync_event(
                    event_id=_event_id,
                    tenant_id="tenant-billing",
                    event_type="billing.sync",
                    payload_sha256=f"sha-sync-{_round_idx}-{idx}",
                    plan_data=None,
                    subscription_data={"plan_code": "starter", "status": "active"},
                )
                with _lock:
                    _results.append(res)
            except BaseException as exc:  # pragma: no cover - assertion target
                with _lock:
                    _errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15.0)

        assert errors == [], f"Unexpected errors in round {round_idx}: {errors}"
        assert len(results) == num_threads
        applied = [r for r in results if r["applied"] and not r["deduplicated"]]
        deduped = [r for r in results if not r["applied"] and r["deduplicated"]]
        assert len(applied) == 1
        assert len(deduped) == num_threads - 1
        first_seen = applied[0]["received_at"]
        assert all(r["first_seen_at"] == first_seen for r in deduped)


def test_concurrent_add_quote_line_item_unique_sequential_sort_order(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()
    db.create_matter("internal", "MAT-20261227-201", entity="SpatialOps")

    num_threads = 8
    barrier = threading.Barrier(num_threads)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            item = db.add_quote_line_item(
                "internal",
                "MAT-20261227-201",
                {
                    "title": f"Concurrent Item {idx}",
                    "quantity": 1,
                    "unit_rate": 100.0 + idx,
                },
            )
            with lock:
                results.append(item)
        except BaseException as exc:  # pragma: no cover - assertion target
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert errors == [], f"Unexpected errors: {errors}"
    assert len(results) == num_threads
    assert sorted(item["sort_order"] for item in results) == list(range(num_threads))

    persisted = db.list_quote_line_items("internal", "MAT-20261227-201")
    assert [item["sort_order"] for item in persisted] == list(range(num_threads))


def test_concurrent_save_quote_bundle_disjoint_fields_no_lost_updates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()
    db.create_matter("internal", "MAT-20261227-301", entity="SpatialOps")

    for round_idx in range(40):
        expected_name = f"Client Round {round_idx}"
        expected_email = f"round{round_idx}@spatialops.test"
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []
        lock = threading.Lock()

        def save_patch(
            patch: dict[str, Any],
            *,
            _barrier: threading.Barrier = barrier,
            _lock: threading.Lock = lock,
            _errors: list[BaseException] = errors,
        ) -> None:
            try:
                _barrier.wait(timeout=5.0)
                db.save_quote_bundle("internal", "MAT-20261227-301", patch)
            except BaseException as exc:  # pragma: no cover - assertion target
                with _lock:
                    _errors.append(exc)

        t1 = threading.Thread(target=save_patch, args=({"client_name": expected_name},))
        t2 = threading.Thread(target=save_patch, args=({"client_email": expected_email},))
        t1.start()
        t2.start()
        t1.join(timeout=15.0)
        t2.join(timeout=15.0)

        assert errors == [], f"Unexpected errors in round {round_idx}: {errors}"
        state = db.get_state("internal", "MAT-20261227-301")
        assert state["client_name"] == expected_name, f"Lost client_name update in round {round_idx}"
        assert state["client_email"] == expected_email, f"Lost client_email update in round {round_idx}"


def test_generate_next_matter_id_filters_sqlite_by_tenant_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    db.init_db()
    db.ensure_tenant("tenant-alpha")
    db.ensure_tenant("tenant-beta")
    db.create_matter("tenant-alpha", "MAT-20261227-005", entity="SpatialOps")

    with db.get_conn() as conn:
        next_beta = db.generate_next_matter_id(conn, date_str="2026-12-27", tenant_id="tenant-beta")
        next_alpha = db.generate_next_matter_id(conn, date_str="2026-12-27", tenant_id="tenant-alpha")

    assert next_beta == "MAT-20261227-001"
    assert next_alpha == "MAT-20261227-006"


def test_health_expensive_flags_gated_behind_admin_auth(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import http.client
    from http.server import ThreadingHTTPServer

    import app as flightdeck_app
    import health_diagnostics

    data_dir, _db_path = _setup_isolated_db(monkeypatch, tmp_path)
    rsi.reset_rsi_summary_cache()
    data_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = data_dir / "rsi_ledger.json"
    ledger_path.write_text(json.dumps({"generation": 1, "current_score": 99.0}), encoding="utf-8")
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))
    db.init_db()
    db.ensure_tenant("tenant-viewer")
    viewer_key = db.create_tenant_api_key("tenant-viewer", role=db.ROLE_TENANT_VIEWER)["api_key"]
    admin_tok = "test-admin-health-token"
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", admin_tok)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.delenv("FLIGHTDECK_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("FLIGHTDECK_OIDC_CLIENT_ID", raising=False)

    refresh_calls: list[bool] = []
    monkeypatch.setattr(
        health_diagnostics,
        "get_health_telemetry",
        lambda refresh_sync=False: (refresh_calls.append(bool(refresh_sync)), {"dependencies": {}})[1],
    )

    seen_sql: list[str] = []
    orig_ro = db._get_existing_readonly_conn

    @contextmanager
    def _tracking_ro_conn() -> Iterator[tuple[Any, Any]]:
        with orig_ro() as (conn, file_key):
            if conn is None:
                yield None, file_key
                return

            class _WrapConn:
                def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
                    seen_sql.append(sql)
                    return conn.execute(sql, *args, **kwargs)

            yield _WrapConn(), file_key

    monkeypatch.setattr(db, "_get_existing_readonly_conn", _tracking_ro_conn)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), flightdeck_app.FlightDeckAPIHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    def _req(method: str, path: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            body = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, body
        finally:
            conn.close()

    try:
        # Protected route confirms auth is active
        assert _req("GET", "/api/matters")[0] == 401

        # Bare GET and HEAD /api/health remain unauthenticated and cached
        st_get, body_get = _req("GET", "/api/health")
        assert st_get == 200 and body_get["db_ok"] is True
        st_head, _ = _req("HEAD", "/api/health")
        assert st_head == 200
        assert refresh_calls == [False, False]
        assert "PRAGMA quick_check;" not in seen_sql

        # Unauthenticated & non-admin refresh=1 fall back to cached telemetry (refresh_sync=False)
        refresh_calls.clear()
        assert _req("GET", "/api/health?refresh=1")[0] == 200
        assert _req("GET", "/api/health?refresh=1")[0] == 200
        assert _req("GET", "/api/health?refresh=1", {"Authorization": f"Bearer {viewer_key}"})[0] == 200
        assert refresh_calls == [False, False, False]

        # Unauthenticated integrity=1 -> 401; non-admin integrity=1 -> 403; never runs PRAGMA quick_check
        seen_sql.clear()
        st_unauth, body_unauth = _req("GET", "/api/health?integrity=1")
        assert st_unauth == 401 and body_unauth["error"] == "UNAUTHORIZED"
        st_viewer, body_viewer = _req("GET", "/api/health?integrity=1", {"Authorization": f"Bearer {viewer_key}"})
        assert st_viewer == 403 and body_viewer["error"] == "FORBIDDEN_ADMIN_ONLY"
        assert "PRAGMA quick_check;" not in seen_sql

        # Authenticated internal_admin succeeds and executes both refresh=1 and integrity=1
        refresh_calls.clear()
        seen_sql.clear()
        admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
        st_adm_ref, body_adm_ref = _req("GET", "/api/health?refresh=1", admin_hdrs)
        assert st_adm_ref == 200 and body_adm_ref["db_ok"] is True
        assert refresh_calls == [True]
        st_adm_int, body_adm_int = _req("GET", "/api/health?integrity=1", admin_hdrs)
        assert st_adm_int == 200 and body_adm_int["db_ok"] is True
        assert "PRAGMA quick_check;" in seen_sql
    finally:
        srv.shutdown()
        srv.server_close()
