"""Regression and runtime verification tests for SQLite WAL hardening."""
from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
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
    def tracing_get_conn() -> Iterator[sqlite3.Connection]:
        batch: list[str] = []
        traced_batches.append(batch)
        with orig_get_conn() as conn:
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
        def __init__(self, path: str) -> None:
            self.path = path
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
    assert h_ok.payload["service"] == "spatialops-flightdeck-api"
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
    h_bad_qc = _FakeGetHandler("/api/health?integrity=1")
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
