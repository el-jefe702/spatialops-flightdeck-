"""Unit and concurrency tests for bounded path-keyed SQLite connection pooling."""
from __future__ import annotations

import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db  # noqa: E402


def _setup_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str = "data") -> tuple[Path, Path]:
    db.reset_init_state()
    data_dir = tmp_path / name
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    return data_dir, db_path


def test_warm_pool_reuses_connection_without_calling_sqlite3_connect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    db.init_db()
    db.create_matter("internal", "MAT-20261227-001", entity="SpatialOps", nickname="Warm Pool")

    # Warm one read checkout
    assert db.get_matter("MAT-20261227-001", unscoped=True) is not None
    assert db.get_state("internal", "MAT-20261227-001")["nickname"] == "Warm Pool"

    connect_calls = {"n": 0}
    orig_connect = sqlite3.connect

    def spy_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connect_calls["n"] += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(db.sqlite3, "connect", spy_connect)

    for _ in range(10):
        with db.get_conn(readonly=True) as conn:
            assert conn.execute("SELECT 1").fetchone()[0] == 1
        matter = db.get_matter("MAT-20261227-001", unscoped=True)
        assert matter is not None and matter["nickname"] == "Warm Pool"
        state = db.get_state("internal", "MAT-20261227-001")
        assert state["matter_id"] == "MAT-20261227-001"

    assert connect_calls["n"] == 0


def test_readonly_checkout_skips_commit_and_write_checkout_commits_or_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    db.init_db()
    db.create_matter("internal", "MAT-20261227-002", entity="SpatialOps", nickname="Initial")
    db.close_sqlite_pools()

    commit_calls = {"n": 0}
    rollback_calls = {"n": 0}
    orig_connect = sqlite3.connect

    class _SpyConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def commit(self) -> None:
            commit_calls["n"] += 1
            self._inner.commit()

        def rollback(self) -> None:
            rollback_calls["n"] += 1
            self._inner.rollback()

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        @property
        def row_factory(self) -> Any:
            return self._inner.row_factory

        @row_factory.setter
        def row_factory(self, value: Any) -> None:
            self._inner.row_factory = value

    def spy_connect(*args: Any, **kwargs: Any) -> Any:
        return _SpyConn(orig_connect(*args, **kwargs))

    monkeypatch.setattr(db.sqlite3, "connect", spy_connect)

    # Read-only checkout must not call commit()
    with db.get_conn(readonly=True) as conn:
        row = conn.execute(
            "SELECT nickname FROM matters WHERE matter_id = ?", ("MAT-20261227-002",)
        ).fetchone()
        assert row["nickname"] == "Initial"
    assert commit_calls["n"] == 0

    # Write checkout must call commit()
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE matters SET nickname = ? WHERE matter_id = ?",
            ("Committed", "MAT-20261227-002"),
        )
    assert commit_calls["n"] == 1

    # Exception during write checkout must roll back and not commit
    with pytest.raises(RuntimeError, match="abort write"):
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE matters SET nickname = ? WHERE matter_id = ?",
                ("RolledBack", "MAT-20261227-002"),
            )
            raise RuntimeError("abort write")
    assert commit_calls["n"] == 1
    assert rollback_calls["n"] >= 1

    # Verify committed value survived and rolled-back value did not
    state = db.get_state("internal", "MAT-20261227-002")
    assert state["nickname"] == "Committed"


def test_db_path_swap_and_file_replacement_evict_stale_connections_and_schema_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Initialize DB A with full schema
    _, db_a = _setup_db(monkeypatch, tmp_path, "dir_a")
    db.init_db()
    db.create_matter("internal", "MAT-20261227-010", entity="SpatialOps", nickname="From A")
    m_a = db.get_matter("MAT-20261227-010", unscoped=True)
    assert m_a is not None and m_a["nickname"] == "From A"

    # 2. Swap DB_PATH to DB B (legacy schema without cad_archetype or tenant_id) WITHOUT reset_init_state()
    dir_b = tmp_path / "dir_b"
    dir_b.mkdir(parents=True, exist_ok=True)
    db_b = dir_b / "flightdeck.db"
    raw = sqlite3.connect(db_b)
    try:
        raw.executescript(
            """
            CREATE TABLE matters (
                matter_id TEXT PRIMARY KEY,
                nickname TEXT NOT NULL DEFAULT '',
                intake_summary TEXT NOT NULL DEFAULT '',
                revision TEXT NOT NULL DEFAULT 'v1.1',
                entity TEXT NOT NULL DEFAULT 'SpatialOps',
                isolated INTEGER NOT NULL DEFAULT 1,
                selected_stage TEXT NOT NULL DEFAULT '03-m1',
                frozen_release INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
                full_value_usd REAL NOT NULL DEFAULT 4800.0,
                overhead_floor_usd REAL NOT NULL DEFAULT 1420.0,
                quote_usd REAL NOT NULL DEFAULT 3600.0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO matters (matter_id, nickname, created_at, updated_at)
            VALUES ('MAT-20261227-010', 'Legacy B', '2026-12-27T00:00:00Z', '2026-12-27T00:00:00Z');
            """
        )
        raw.commit()
    finally:
        raw.close()

    monkeypatch.setattr(db, "DATA_DIR", str(dir_b))
    monkeypatch.setattr(db, "DB_PATH", str(db_b))
    m_b = db.get_matter("MAT-20261227-010", unscoped=True)
    assert m_b is not None
    assert m_b["nickname"] == "Legacy B"
    assert m_b["cad_archetype"] == ""
    assert m_b["tenant_id"] == db.DEFAULT_TENANT_ID

    # 3. Unlink and recreate DB file at the exact same path (db_b) with a full schema WITHOUT reset_init_state()
    os.unlink(db_b)
    raw2 = sqlite3.connect(db_b)
    try:
        raw2.executescript(
            """
            CREATE TABLE matters (
                tenant_id TEXT NOT NULL DEFAULT 'internal',
                matter_id TEXT NOT NULL,
                nickname TEXT NOT NULL DEFAULT '',
                intake_summary TEXT NOT NULL DEFAULT '',
                cad_archetype TEXT NOT NULL DEFAULT '',
                revision TEXT NOT NULL DEFAULT 'v1.1',
                entity TEXT NOT NULL DEFAULT 'SpatialOps',
                isolated INTEGER NOT NULL DEFAULT 1,
                selected_stage TEXT NOT NULL DEFAULT '03-m1',
                frozen_release INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                pricing_tier TEXT NOT NULL DEFAULT 'PARTNER_25',
                full_value_usd REAL NOT NULL DEFAULT 4800.0,
                overhead_floor_usd REAL NOT NULL DEFAULT 1420.0,
                quote_usd REAL NOT NULL DEFAULT 3600.0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, matter_id)
            );
            INSERT INTO matters (tenant_id, matter_id, nickname, cad_archetype, created_at, updated_at)
            VALUES ('acme', 'MAT-20261227-010', 'Recreated Same Path', 'bracket_v2', '2026-12-27T00:00:00Z', '2026-12-27T00:00:00Z');
            """
        )
        raw2.commit()
    finally:
        raw2.close()

    m_recreated = db.get_matter("MAT-20261227-010", unscoped=True)
    assert m_recreated is not None
    assert m_recreated["nickname"] == "Recreated Same Path"
    assert m_recreated["cad_archetype"] == "bracket_v2"
    assert m_recreated["tenant_id"] == "acme"


def test_non_creating_reads_return_none_without_creating_files_or_dirs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir, db_path = _setup_db(monkeypatch, tmp_path, "missing_dir")
    assert not data_dir.exists()
    assert not db_path.exists()

    assert db.get_matter("MAT-20261227-999", unscoped=True) is None
    assert db.lookup_tenant_api_key("fd_live_nonexistent_secret_token_12345") is None
    assert db.get_tenant_brand("acme") is None

    assert not db_path.exists()
    assert not data_dir.exists()


def test_pool_bounding_overflow_and_close_sqlite_pools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FLIGHTDECK_SQLITE_POOL_SIZE", "2")
    _setup_db(monkeypatch, tmp_path)
    db.init_db()
    db.close_sqlite_pools()

    # Check out 3 concurrent connections when max pool size is 2 -> 3rd is overflow
    with db.get_conn(readonly=True) as c1:
        with db.get_conn(readonly=True) as c2:
            with db.get_conn(readonly=True) as c3:
                assert c1.execute("SELECT 1").fetchone()[0] == 1
                assert c2.execute("SELECT 2").fetchone()[0] == 2
                assert c3.execute("SELECT 3").fetchone()[0] == 3
                # All 3 must be distinct underlying handles (single-owner checkout)
                ids = {id(c1._conn), id(c2._conn), id(c3._conn)}  # type: ignore[attr-defined]
                assert len(ids) == 3

    # After all 3 return, at most 2 idle connections remain in the pool
    total_idle = sum(len(b.idle) for b in db._SQLITE_POOLS.values())
    assert total_idle == 2

    # close_sqlite_pools leaves zero open pooled connections
    db.close_sqlite_pools()
    assert len(db._SQLITE_POOLS) == 0
    assert len(db._MATTERS_COLUMNS_CACHE) == 0


def test_cross_thread_connection_reuse_across_fresh_threads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    db.init_db()
    db.create_matter("internal", "MAT-20261227-020", entity="SpatialOps", nickname="MT Pool")
    db.get_state("internal", "MAT-20261227-020")

    connect_calls = {"n": 0}
    orig_connect = sqlite3.connect

    def spy_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connect_calls["n"] += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(db.sqlite3, "connect", spy_connect)

    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            st = db.get_state("internal", "MAT-20261227-020")
            results.append(st["nickname"])
        except BaseException as exc:  # pragma: no cover - assertion below
            errors.append(exc)

    for _ in range(15):
        t = threading.Thread(target=worker)
        t.start()
        t.join()

    assert not errors
    assert results == ["MT Pool"] * 15
    assert connect_calls["n"] == 0
