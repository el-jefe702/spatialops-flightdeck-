"""Unit tests for SQLite webhook_idempotency FK migration, WAL checkpoint busy checks,
read-only /api/health probes, pooled template defaults lookup, and dynamic storage backend name."""
from __future__ import annotations

import json
import sqlite3
import sys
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

import app as flightdeck_app  # noqa: E402
import db  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_get  # noqa: E402


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str = "data") -> tuple[Path, Path]:
    db.reset_init_state()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_DATABASE_URL", raising=False)
    data_dir = tmp_path / name
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    return data_dir, db_path


def _fk_signatures(conn: sqlite3.Connection, table: str) -> list[tuple[str, list[tuple[str, str]], str]]:
    rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
    groups: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(int(row["id"]), []).append(row)
    sigs: list[tuple[str, list[tuple[str, str]], str]] = []
    for group in groups.values():
        ordered = sorted(group, key=lambda r: int(r["seq"]))
        sigs.append(
            (
                str(ordered[0]["table"]).lower(),
                [(str(r["from"]), str(r["to"])) for r in ordered],
                str(ordered[0]["on_delete"]).upper(),
            )
        )
    return sorted(sigs)


def test_webhook_idempotency_legacy_single_column_fk_upgrades_with_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, db_path = _setup_isolated_db(monkeypatch, tmp_path, "legacy_single_fk")
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # Create a legacy DB where matters has composite PK (tenant_id, matter_id)
    # but webhook_idempotency has the broken single-column FK to matters(matter_id).
    raw = sqlite3.connect(db_path)
    try:
        raw.execute("PRAGMA foreign_keys=OFF;")
        raw.executescript(
            """
            CREATE TABLE tenants (
                tenant_id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                plan TEXT NOT NULL DEFAULT 'saas',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE matters (
                tenant_id TEXT NOT NULL DEFAULT 'internal',
                matter_id TEXT NOT NULL,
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
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, matter_id)
            );
            CREATE TABLE webhook_idempotency (
                tenant_id TEXT NOT NULL DEFAULT 'internal',
                idempotency_key TEXT NOT NULL,
                matter_id TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'n8n',
                received_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, idempotency_key),
                FOREIGN KEY (matter_id) REFERENCES matters(matter_id) ON DELETE CASCADE
            );
            INSERT INTO tenants (tenant_id, name, plan, created_at, updated_at) VALUES
                ('tenant-a', 'Tenant A', 'saas', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z'),
                ('tenant-b', 'Tenant B', 'saas', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z');
            INSERT INTO matters (tenant_id, matter_id, created_at, updated_at) VALUES
                ('tenant-a', 'MAT-20261228-001', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z'),
                ('tenant-b', 'MAT-20261228-001', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z'),
                ('tenant-a', 'MAT-20261228-002', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z');
            INSERT INTO webhook_idempotency (tenant_id, idempotency_key, matter_id, payload_sha256, source, received_at)
            VALUES
                ('tenant-a', 'k-a-valid', 'MAT-20261228-001', 'sha-a1', 'n8n', '2026-12-28T00:01:00Z'),
                ('tenant-b', 'k-b-valid', 'MAT-20261228-001', 'sha-b1', 'n8n', '2026-12-28T00:02:00Z'),
                ('tenant-b', 'k-b-cross-tenant', 'MAT-20261228-002', 'sha-cross', 'n8n', '2026-12-28T00:03:00Z'),
                ('tenant-a', 'k-a-orphan', 'MAT-20991231-999', 'sha-orphan', 'n8n', '2026-12-28T00:04:00Z');
            """
        )
        raw.commit()
    finally:
        raw.close()

    # init_db() runs with PRAGMA foreign_keys=ON on pooled SQLite connections
    db.init_db()

    with db.get_conn() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        sigs = _fk_signatures(conn, "webhook_idempotency")
        assert sigs == [
            ("matters", [("tenant_id", "tenant_id"), ("matter_id", "matter_id")], "CASCADE"),
            ("tenants", [("tenant_id", "tenant_id")], "CASCADE"),
        ]
        rows = conn.execute(
            "SELECT tenant_id, idempotency_key, matter_id FROM webhook_idempotency ORDER BY tenant_id, idempotency_key"
        ).fetchall()
        assert [(r["tenant_id"], r["idempotency_key"], r["matter_id"]) for r in rows] == [
            ("tenant-a", "k-a-valid", "MAT-20261228-001"),
            ("tenant-b", "k-b-valid", "MAT-20261228-001"),
        ]
        idx_names = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'webhook_idempotency'"
            ).fetchall()
        }
        assert "idx_webhook_idempotency_matter_id" in idx_names
        assert "idx_webhook_idempotency_tenant_matter_id" in idx_names

    # Repeated init_db() skips rebuild (idempotent)
    traced: list[str] = []
    orig_get_conn = db.get_conn

    @contextmanager
    def _trace_conn() -> Iterator[sqlite3.Connection]:
        with orig_get_conn() as conn:
            conn.set_trace_callback(traced.append)
            yield conn

    monkeypatch.setattr(db, "get_conn", _trace_conn)
    db.init_db()
    monkeypatch.setattr(db, "get_conn", orig_get_conn)
    assert not any("webhook_idempotency_new" in sql for sql in traced)

    # Subsequent webhook inserts succeed without sqlite3.OperationalError: foreign key mismatch
    db.record_webhook("tenant-a", "k-a-new", "sha-a-new", "n8n", matter_id="MAT-20261228-001")
    db.record_webhook("tenant-b", "k-b-new", "sha-b-new", "n8n", matter_id="MAT-20261228-001")

    # Deleting tenant-a's matter cascades ONLY tenant-a's webhook_idempotency rows
    db.delete_matter("tenant-a", "MAT-20261228-001")
    with db.get_conn() as conn:
        remaining = conn.execute(
            "SELECT tenant_id, idempotency_key FROM webhook_idempotency ORDER BY tenant_id, idempotency_key"
        ).fetchall()
    assert [(r["tenant_id"], r["idempotency_key"]) for r in remaining] == [
        ("tenant-b", "k-b-new"),
        ("tenant-b", "k-b-valid"),
    ]


def test_webhook_idempotency_legacy_missing_fk_upgrades_under_fk_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, db_path = _setup_isolated_db(monkeypatch, tmp_path, "legacy_missing_fk")
    db_path.parent.mkdir(parents=True, exist_ok=True)

    raw = sqlite3.connect(db_path)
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
            VALUES ('MAT-20261228-010', '2026-12-28T00:00:00Z', '2026-12-28T00:00:00Z');
            INSERT INTO webhook_idempotency (idempotency_key, matter_id, payload_sha256, source, received_at)
            VALUES
                ('legacy-ok', 'MAT-20261228-010', 'sha-ok', 'n8n', '2026-12-28T00:01:00Z'),
                ('legacy-orphan', 'MAT-20991231-999', 'sha-orphan', 'n8n', '2026-12-28T00:02:00Z');
            """
        )
        raw.commit()
    finally:
        raw.close()

    db.init_db()
    with db.get_conn() as conn:
        sigs = _fk_signatures(conn, "webhook_idempotency")
        assert sigs == [
            ("matters", [("tenant_id", "tenant_id"), ("matter_id", "matter_id")], "CASCADE"),
            ("tenants", [("tenant_id", "tenant_id")], "CASCADE"),
        ]
        rows = conn.execute("SELECT tenant_id, idempotency_key, matter_id FROM webhook_idempotency").fetchall()
        assert [(r["tenant_id"], r["idempotency_key"], r["matter_id"]) for r in rows] == [
            ("internal", "legacy-ok", "MAT-20261228-010")
        ]

    # Inserting and cascade-deleting work cleanly after upgrade
    db.record_webhook("internal", "post-mig-key", "sha-post", "n8n", matter_id="MAT-20261228-010")
    db.delete_matter("internal", "MAT-20261228-010")
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM webhook_idempotency").fetchone()[0] == 0


def test_health_endpoint_missing_sqlite_db_fails_closed_without_creating_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, db_path = _setup_isolated_db(monkeypatch, tmp_path, "missing_volume")
    rsi.reset_rsi_summary_cache()
    ledger_dir = tmp_path / "rsi_meta"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = ledger_dir / "rsi_ledger.json"
    ledger_path.write_text(json.dumps({"generation": 1, "current_score": 99.0}), encoding="utf-8")
    monkeypatch.setattr(rsi, "DATA_DIR", str(ledger_dir))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(ledger_path))

    assert not data_dir.exists()
    assert not db_path.exists()

    class _FakeGetHandler:
        def __init__(self, path: str) -> None:
            self.path = path
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = status_code
            self.payload = payload

    for probe_path in ("/api/health", "/api/health?integrity=1"):
        handler = _FakeGetHandler(probe_path)
        routes_get.handle_get(handler)
        assert handler.status_code == 503
        assert handler.payload["db_ok"] is False
        assert handler.payload["status"] == "degraded"
        assert handler.payload["db_status"] == "error"
        assert handler.payload["error"] == "database_unhealthy"
        assert not db_path.exists(), f"{probe_path} must not create a 0-byte SQLite file"
        assert not data_dir.exists(), f"{probe_path} must not create DATA_DIR"


def test_checkpoint_wal_truncate_missing_db_and_busy_reader_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Missing DB_PATH returns False without creating a file or directory
    missing_dir, missing_db = _setup_isolated_db(monkeypatch, tmp_path, "missing_wal_dir")
    assert not missing_dir.exists()
    assert not missing_db.exists()

    res_missing = flightdeck_app._checkpoint_wal_truncate()
    assert res_missing is False
    assert not missing_db.exists()
    assert not missing_dir.exists()

    # 2. Active reader holding WAL lock causes busy != 0 warning with busy/log/checkpointed
    _, db_path = _setup_isolated_db(monkeypatch, tmp_path, "busy_wal_dir")
    db.init_db()
    db.create_matter("internal", "MAT-20261228-020", entity="SpatialOps", nickname="Before Reader")

    reader = sqlite3.connect(db_path, isolation_level=None)
    try:
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM matters").fetchone()[0] == 1

        # Perform a write in WAL mode while reader holds the older snapshot
        db.update_state("internal", {"matter_id": "MAT-20261228-020", "nickname": "During Reader"})

        capsys.readouterr()
        res_busy = flightdeck_app._checkpoint_wal_truncate()
        captured = capsys.readouterr()
        assert res_busy is False
        combined_err = captured.err + captured.out
        assert "busy=" in combined_err
        assert "log=" in combined_err
        assert "checkpointed=" in combined_err
        assert "busy=0" not in combined_err
    finally:
        reader.execute("ROLLBACK")
        reader.close()

    # 3. Once reader releases lock, checkpoint succeeds cleanly
    res_clean = flightdeck_app._checkpoint_wal_truncate()
    assert res_clean is True


def test_get_tenant_template_defaults_uses_readonly_pool_without_raw_connect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Missing DB file returns None without creating files
    missing_dir, missing_db = _setup_isolated_db(monkeypatch, tmp_path, "missing_tpl_dir")
    assert db.get_tenant_template_defaults("tenant-alpha") is None
    assert not missing_db.exists()
    assert not missing_dir.exists()

    # 2. Existing DB uses the shared read-only SQLite pool (zero raw sqlite3.connect calls when warm)
    _setup_isolated_db(monkeypatch, tmp_path, "pooled_tpl_dir")
    db.init_db()
    db.upsert_tenant_template_defaults(
        "tenant-alpha",
        enabled_templates=["quote", "invoice"],
        shared_defaults={"currency": "USD"},
    )

    # Warm one pooled connection
    first = db.get_tenant_template_defaults("tenant-alpha")
    assert first is not None
    assert first["enabled_templates"] == ["quote", "invoice"]
    assert first["shared_defaults"] == {"currency": "USD"}

    connect_calls = {"n": 0}
    orig_connect = sqlite3.connect

    def _spy_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connect_calls["n"] += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(db.sqlite3, "connect", _spy_connect)
    for _ in range(5):
        loaded = db.get_tenant_template_defaults("tenant-alpha")
        assert loaded is not None
        assert loaded["shared_defaults"] == {"currency": "USD"}

    assert connect_calls["n"] == 0


def test_get_billing_status_reports_dynamic_storage_backend_name(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path, "billing_backend_dir")
    db.init_db()

    sample_usage = {
        "active_fieldit_matters": 0,
        "compiles_this_month": 0,
        "events_this_month": 0,
    }

    # SQLite mode
    sqlite_status = flightdeck_app.get_billing_status(
        tenant_id="tenant-billing",
        entity="FieldIT",
        subscription=None,
        plan=None,
        usage=sample_usage,
        plans=[],
    )
    assert sqlite_status["sync"]["source"] == "sqlite-wal"

    # PostgreSQL mode
    monkeypatch.setenv("DATABASE_URL", "postgresql://flightdeck_app:secret@127.0.0.1:5432/flightdeck")
    pg_status = flightdeck_app.get_billing_status(
        tenant_id="tenant-billing",
        entity="FieldIT",
        subscription=None,
        plan=None,
        usage=sample_usage,
        plans=[],
    )
    assert pg_status["sync"]["source"] == "postgres-rls"
