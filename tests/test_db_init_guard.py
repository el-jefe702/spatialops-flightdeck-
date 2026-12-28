"""Regression tests for path-keyed SQLite init_db guard and write connection reuse."""
from __future__ import annotations

import inspect
import re
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import db  # noqa: E402


def test_init_db_runs_once_per_path_and_reruns_on_path_change_or_reset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    calls: list[str] = []
    orig_init = db.init_db

    def spy_init() -> None:
        calls.append(db.DB_PATH)
        orig_init()

    monkeypatch.setattr(db, "init_db", spy_init)

    dir_a = tmp_path / "data_a"
    db_a = dir_a / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(dir_a))
    monkeypatch.setattr(db, "DB_PATH", str(db_a))

    db.get_state("internal")
    db.list_matters("internal")
    db.list_events("internal")
    db.create_matter("internal", "MAT-20261216-001", entity="SpatialOps")
    db.update_state("internal", {"matter_id": "MAT-20261216-001", "nickname": "Updated Rig"})
    db.create_matter("internal", "MAT-20261225-101", entity="SLCreations")
    db.delete_matter("internal", "MAT-20261225-101")
    db.record_webhook("internal", "idem-1", "sha-1", "n8n", matter_id="MAT-20261216-001")

    assert len(calls) == 1
    assert calls[0] == str(db_a)

    # Switching DB_PATH triggers a single initialization for the new path
    dir_b = tmp_path / "data_b"
    db_b = dir_b / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(dir_b))
    monkeypatch.setattr(db, "DB_PATH", str(db_b))

    db.get_state("internal")
    db.list_matters("internal")
    assert len(calls) == 2
    assert calls[1] == str(db_b)

    # reset_init_state() allows re-initialization at the same path
    db.reset_init_state()
    db.get_state("internal")
    assert len(calls) == 3
    assert calls[2] == str(db_b)


def test_steady_state_reads_run_zero_ddl_or_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    # Warm initialization
    db.init_db()

    traced_sql: list[str] = []
    orig_get_conn = db.get_conn

    @contextmanager
    def traced_get_conn(readonly: bool = False) -> Iterator[sqlite3.Connection]:
        with orig_get_conn(readonly=readonly) as conn:
            conn.set_trace_callback(traced_sql.append)
            yield conn

    monkeypatch.setattr(db, "get_conn", traced_get_conn)

    db.get_state("internal")
    db.list_matters("internal")
    db.list_events("internal")

    assert traced_sql, "Expected SQL trace statements"
    for stmt in traced_sql:
        upper = stmt.strip().upper()
        assert not upper.startswith("CREATE TABLE"), f"Unexpected DDL on read: {stmt}"
        assert not upper.startswith("ALTER TABLE"), f"Unexpected ALTER on read: {stmt}"
        assert not upper.startswith("UPDATE "), f"Unexpected UPDATE on read: {stmt}"
        assert "JOURNAL_MODE" not in upper, f"Unexpected WAL pragma on read: {stmt}"


def test_write_helpers_reuse_single_connection_without_second_get_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()

    conn_opens = {"n": 0}
    orig_get_conn = db.get_conn

    @contextmanager
    def counting_get_conn() -> Iterator[sqlite3.Connection]:
        conn_opens["n"] += 1
        with orig_get_conn() as conn:
            yield conn

    monkeypatch.setattr(db, "get_conn", counting_get_conn)

    conn_opens["n"] = 0
    s1 = db.create_matter("internal", "MAT-20261225-102", entity="SpatialOps")
    assert s1["matter_id"] == "MAT-20261225-102"
    assert conn_opens["n"] == 1

    conn_opens["n"] = 0
    s2 = db.update_state("internal", {"matter_id": "MAT-20261225-102", "nickname": "Reused Conn"})
    assert s2["nickname"] == "Reused Conn"
    assert conn_opens["n"] == 1

    conn_opens["n"] = 0
    s3 = db.record_hard_failure("internal", "MAT-20261225-102", "Tolerance failure")
    assert s3["frozenRelease"] is True
    assert conn_opens["n"] == 1

    conn_opens["n"] = 0
    s4 = db.delete_matter("internal", "MAT-20261225-102")
    assert s4["matter_id"] is None
    assert s4["empty"] is True
    assert conn_opens["n"] == 1


def test_failed_init_db_does_not_cache_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))

    attempts = {"n": 0}
    orig_init = db.init_db

    def flaky_init() -> None:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("transient disk error")
        orig_init()

    monkeypatch.setattr(db, "init_db", flaky_init)

    with pytest.raises(RuntimeError, match="transient disk error"):
        db.get_state("internal")

    # Second attempt must retry and succeed (returning empty state on fresh DB)
    state = db.get_state("internal")
    assert state["matter_id"] is None
    assert state["empty"] is True
    assert attempts["n"] == 2


def _extract_create_table_columns(sql_text: str, table_name: str) -> set[str]:
    pattern = re.compile(
        rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{re.escape(table_name)}\s*\((.*?)\)",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(sql_text)
    assert match is not None, f"CREATE TABLE IF NOT EXISTS {table_name} not found"
    body = match.group(1)
    constraint_prefixes = ("PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "CONSTRAINT")
    columns: set[str] = set()
    for raw_line in body.splitlines():
        line = re.sub(r"--.*$", "", raw_line).strip().rstrip(",")
        if not line:
            continue
        first_token = line.split()[0].strip('"`[]')
        if first_token.upper() in constraint_prefixes:
            continue
        columns.add(first_token)
    return columns


def _extract_alter_add_columns(sql_text: str, table_name: str) -> set[str]:
    pattern = re.compile(
        rf"ALTER\s+TABLE\s+{re.escape(table_name)}\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+([a-zA-Z_][a-zA-Z0-9_]*)",
        re.IGNORECASE,
    )
    return {m.group(1) for m in pattern.finditer(sql_text)}


def test_tenant_brands_schema_parity_across_postgres_and_sqlite() -> None:
    expected_website_columns = {
        "website_enabled",
        "site_title",
        "site_description",
        "base_url",
        "index_body",
        "site_enabled",
        "site_config_json",
    }

    init_rls_sql = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")
    pg_schema_sql = "\n".join(db._POSTGRES_SCHEMA_STATEMENTS)
    sqlite_init_src = inspect.getsource(db._init_sqlite_db)

    init_rls_cols = _extract_create_table_columns(init_rls_sql, "tenant_brands")
    pg_schema_cols = _extract_create_table_columns(pg_schema_sql, "tenant_brands")
    sqlite_cols = _extract_create_table_columns(sqlite_init_src, "tenant_brands")

    assert init_rls_cols == pg_schema_cols, (
        f"init-rls.sql vs _POSTGRES_SCHEMA_STATEMENTS column mismatch: "
        f"missing={pg_schema_cols - init_rls_cols}, extra={init_rls_cols - pg_schema_cols}"
    )
    assert pg_schema_cols == sqlite_cols, (
        f"_POSTGRES_SCHEMA_STATEMENTS vs _init_sqlite_db column mismatch: "
        f"missing={sqlite_cols - pg_schema_cols}, extra={pg_schema_cols - sqlite_cols}"
    )
    assert expected_website_columns <= init_rls_cols

    init_rls_alters = _extract_alter_add_columns(init_rls_sql, "tenant_brands")
    pg_schema_alters = _extract_alter_add_columns(pg_schema_sql, "tenant_brands")

    assert expected_website_columns <= init_rls_alters, (
        f"init-rls.sql missing idempotent ALTER TABLE statements for: "
        f"{expected_website_columns - init_rls_alters}"
    )
    assert expected_website_columns <= pg_schema_alters, (
        f"_POSTGRES_SCHEMA_STATEMENTS missing idempotent ALTER TABLE statements for: "
        f"{expected_website_columns - pg_schema_alters}"
    )
