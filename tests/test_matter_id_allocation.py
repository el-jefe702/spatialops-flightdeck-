"""Regression tests for atomic monotonic matter ID allocation and duplicate rejection."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as api_app  # noqa: E402
import db  # noqa: E402
import routes_stage01  # noqa: E402


def _setup_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    db.init_db()
    return db_path


class _FakeHandler:
    def __init__(self, nickname_fn: Any = None, tenant_id: str = "internal") -> None:
        self.status_code: int | None = None
        self.payload: dict[str, Any] | None = None
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self._nickname_fn = nickname_fn

    def _generate_nickname(self, content: str) -> tuple[str, str]:
        if self._nickname_fn is not None:
            return self._nickname_fn(content)
        return (f"Auto-{content[:12]}", "preset")

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self.payload = payload


def _http_post_json(base_url: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "X-Tenant-Id": "internal"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_concurrent_post_matters_allocate_unique_monotonic_ids(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    fixed_ts = "2026-12-26T12:00:00Z"
    monkeypatch.setattr(db, "utc_now", lambda: fixed_ts)
    db.upsert_subscription(
        tenant_id="internal",
        plan_id="fieldit_pro",
        status="active",
        seat_count=5,
        active_seats=1,
        current_period_start="2026-12-01T00:00:00Z",
        current_period_end="2027-01-01T00:00:00Z",
        provisioned=True,
    )

    worker_count = 6
    barrier = threading.Barrier(worker_count, timeout=5.0)

    def slow_nickname(self: Any, content: str) -> tuple[str, str]:
        # All workers reach _generate_nickname concurrently, proving it executes outside STATE_LOCK.
        barrier.wait()
        return (f"Callsign-{content}", "ollama")

    monkeypatch.setattr(api_app.FlightDeckAPIHandler, "_generate_nickname", slow_nickname)

    server = ThreadingHTTPServer(("127.0.0.1", 0), api_app.FlightDeckAPIHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        entities = ["SpatialOps", "SLCreations", "FieldIT", "FieldIT-WhiteLabel", "Defiant Fungi", "SpatialOps"]

        def submit(idx: int) -> tuple[int, dict[str, Any]]:
            return _http_post_json(
                base_url,
                "/api/matters",
                {
                    "entity": entities[idx],
                    "intake_summary": f"Client-{idx}",
                },
            )

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            results = list(pool.map(submit, range(worker_count)))
    finally:
        server.shutdown()
        server.server_close()

    assert all(status == 201 for status, _ in results)
    ids = [payload["matter_id"] for _, payload in results]
    assert len(set(ids)) == worker_count
    assert sorted(ids) == [f"MAT-20261226-{i:03d}" for i in range(1, worker_count + 1)]

    # Verify every distinct payload was persisted intact under its own matter_id
    persisted = {m["matter_id"]: m for m in db.list_matters("internal", archived="all")}
    for idx, (_, payload) in enumerate(results):
        mid = payload["matter_id"]
        assert payload["entity"] == entities[idx]
        assert payload["intake_summary"] == f"Client-{idx}"
        assert payload["nickname"] == f"Callsign-Client-{idx}"
        assert payload["nickname_source"] == "ollama"
        assert persisted[mid]["entity"] == entities[idx]
        assert persisted[mid]["intake_summary"] == f"Client-{idx}"


def test_concurrent_db_create_matter_direct_calls_are_atomic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-27T08:30:00Z")

    worker_count = 8
    barrier = threading.Barrier(worker_count, timeout=5.0)

    def create_one(idx: int) -> dict[str, Any]:
        barrier.wait()
        return db.create_matter("internal", None, entity="SpatialOps", nickname=f"Direct-{idx}")

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        states = list(pool.map(create_one, range(worker_count)))

    ids = [s["matter_id"] for s in states]
    assert sorted(ids) == [f"MAT-20261227-{i:03d}" for i in range(1, worker_count + 1)]


def test_creation_after_deleting_latest_matter_does_not_reuse_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-26T15:00:00Z")

    h1 = _FakeHandler()
    routes_stage01.handle_post_stage01(h1, "/api/matters", {"entity": "SpatialOps", "nickname": "First"})
    assert h1.status_code == 201
    assert h1.payload is not None
    assert h1.payload["matter_id"] == "MAT-20261226-001"

    h2 = _FakeHandler()
    routes_stage01.handle_post_stage01(h2, "/api/matters", {"entity": "SLCreations", "nickname": "Second"})
    assert h2.status_code == 201
    assert h2.payload is not None
    assert h2.payload["matter_id"] == "MAT-20261226-002"

    # Delete the latest matter
    db.delete_matter("internal", "MAT-20261226-002")

    # Next creation must allocate -003 rather than reusing -002
    h3 = _FakeHandler()
    routes_stage01.handle_post_stage01(h3, "/api/matters", {"entity": "FieldIT", "nickname": "Third"})
    assert h3.status_code == 201
    assert h3.payload is not None
    assert h3.payload["matter_id"] == "MAT-20261226-003"
    assert h3.payload["entity"] == "FieldIT"
    assert h3.payload["nickname"] == "Third"


def test_duplicate_explicit_matter_id_returns_409_without_mutating_existing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261226-010"

    h1 = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h1,
        "/api/matters",
        {
            "matter_id": mid,
            "entity": "SLCreations",
            "nickname": "Client A",
            "intake_summary": "Original summary A",
        },
    )
    assert h1.status_code == 201
    before_state = db.get_state("internal", mid)
    before_events = db.list_events("internal", mid)

    # Duplicate POST /api/matters must return 409 Conflict and leave existing row & events untouched
    h2 = _FakeHandler()
    routes_stage01.handle_post_stage01(
        h2,
        "/api/matters",
        {
            "matter_id": mid,
            "entity": "FieldIT",
            "nickname": "Client B",
            "intake_summary": "Conflicting summary B",
        },
    )
    assert h2.status_code == 409
    assert h2.payload == {"error": "matter_already_exists", "matter_id": mid}

    after_state = db.get_state("internal", mid)
    after_events = db.list_events("internal", mid)
    assert after_state["entity"] == "SLCreations"
    assert after_state["nickname"] == "Client A"
    assert after_state["intake_summary"] == "Original summary A"
    assert after_state["gates"] == before_state["gates"]
    assert after_state["triage"] == before_state["triage"]
    assert after_events == before_events

    # Direct db.create_matter() also raises FileExistsError without mutating rows or events
    with pytest.raises(FileExistsError, match="matter_already_exists"):
        db.create_matter("internal", mid, entity="FieldIT", nickname="Client C")
    assert db.list_events("internal", mid) == before_events

    # Direct db.seed_matter() raises sqlite3.IntegrityError
    with db.get_conn() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            db.seed_matter(conn, "internal", mid, "FieldIT", True, db.utc_now(), nickname="Client D")


@pytest.mark.parametrize(
    "bad_mid",
    [
        "",
        "   ",
        "MAT-2026-001",
        "MAT-20261226-1",
        "MAT-20261226-1000",
        "../MAT-20261226-001",
        "MAT-20261226-001; DROP TABLE matters;",
        12345,
    ],
)
def test_invalid_matter_id_rejected_in_db_layer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_mid: Any,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)

    with pytest.raises(ValueError, match="invalid_matter_id"):
        db.create_matter("internal", bad_mid)

    with db.get_conn() as conn:
        with pytest.raises(ValueError, match="invalid_matter_id"):
            db.seed_matter(conn, "internal", bad_mid, "SpatialOps", True, db.utc_now())


def test_explicit_matter_id_advances_sequence_without_regressing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-26T16:00:00Z")

    db.create_matter("internal", "MAT-20261226-010", entity="SpatialOps", nickname="Ten")
    db.create_matter("internal", "MAT-20261226-005", entity="SpatialOps", nickname="Five")

    auto_state = db.create_matter("internal", None, entity="SpatialOps", nickname="Next")
    assert auto_state["matter_id"] == "MAT-20261226-011"


def test_daily_sequence_exhaustion_returns_409_conflict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-26T18:00:00Z")

    db.create_matter("internal", "MAT-20261226-999", entity="SpatialOps", nickname="MaxSeq")

    with pytest.raises(OverflowError, match="matter_sequence_exhausted"):
        db.create_matter("internal", None, entity="SpatialOps")

    handler = _FakeHandler()
    routes_stage01.handle_post_stage01(handler, "/api/matters", {"entity": "SpatialOps", "nickname": "Overflow"})
    assert handler.status_code == 409
    assert handler.payload == {"error": "matter_sequence_exhausted"}


def test_create_matter_postgres_delegates_to_generate_next_matter_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timestamps = iter(["2026-12-28T23:59:59Z", "2026-12-29T00:00:00Z"])
    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "utc_now", lambda: next(timestamps))

    class _FakeCursor:
        def __init__(self, one: dict[str, Any] | None = None, many: list[dict[str, Any]] | None = None) -> None:
            self._one = one
            self._many = many if many is not None else []

        def fetchone(self) -> dict[str, Any] | None:
            return self._one

        def fetchall(self) -> list[dict[str, Any]]:
            return list(self._many)

    class _FakePgConn:
        def __init__(self) -> None:
            self.queries: list[tuple[str, tuple[Any, ...]]] = []

        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
            self.queries.append((sql, params))
            if "FROM matter_sequences" in sql:
                return _FakeCursor(one={"last_seq": 4})
            if "FROM matters" in sql:
                return _FakeCursor(many=[{"matter_id": "MAT-20261228-006"}])
            return _FakeCursor()

    fake_conn = _FakePgConn()
    delegated_calls: list[tuple[Any, str | None, str | None]] = []
    seeded_calls: list[tuple[Any, str, str, str]] = []
    orig_generate = db.generate_next_matter_id

    @contextmanager
    def _fake_pg_transaction(tenant_id: str) -> Any:
        assert tenant_id == "tenant-pg"
        yield fake_conn

    def _spy_generate_next_matter_id(
        conn: Any,
        date_str: str | None = None,
        tenant_id: str | None = None,
    ) -> str:
        delegated_calls.append((conn, date_str, tenant_id))
        return orig_generate(conn, date_str=date_str, tenant_id=tenant_id)

    def _fake_ensure_tenant_pg(conn: Any, tenant_id: str, now: str | None = None) -> None:
        assert conn is fake_conn
        assert tenant_id == "tenant-pg"
        assert now == "2026-12-28T23:59:59Z"

    def _fake_seed_matter_pg(
        conn: Any,
        tenant_id: str,
        matter_id: str,
        entity: str,
        isolated: bool,
        now: str,
        **kwargs: Any,
    ) -> None:
        seeded_calls.append((conn, tenant_id, matter_id, now))

    monkeypatch.setattr(db, "pg_transaction", _fake_pg_transaction)
    monkeypatch.setattr(db, "generate_next_matter_id", _spy_generate_next_matter_id)
    monkeypatch.setattr(db, "_ensure_tenant_pg", _fake_ensure_tenant_pg)
    monkeypatch.setattr(db, "_seed_matter_pg", _fake_seed_matter_pg)
    monkeypatch.setattr(
        db,
        "_read_state",
        lambda conn, tid, mid: {"matter_id": mid, "tenant_id": tid},
    )

    result = db.create_matter("tenant-pg", None, entity="SpatialOps", nickname="PG Test")

    assert result == {"matter_id": "MAT-20261228-007", "tenant_id": "tenant-pg"}
    assert delegated_calls == [(fake_conn, "2026-12-28", "tenant-pg")]
    assert seeded_calls == [(fake_conn, "tenant-pg", "MAT-20261228-007", "2026-12-28T23:59:59Z")]
    assert len(fake_conn.queries) == 2
    assert "FOR UPDATE" in fake_conn.queries[0][0]
    assert fake_conn.queries[0][1] == ("tenant-pg", "20261228")
    assert fake_conn.queries[1][1] == ("tenant-pg", "MAT-20261228-%")


def test_allocate_matter_id_batch_zero_or_negative_returns_empty_without_queries() -> None:
    class _ForbiddenConn:
        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
            raise AssertionError(f"Unexpected SQL execution for non-positive count: {sql}")

    conn = _ForbiddenConn()
    assert db.allocate_matter_id_batch(conn, "internal", 0, date_str="2026-12-28") == []
    assert db.allocate_matter_id_batch(conn, "internal", -5, date_str="2026-12-28") == []


def test_allocate_matter_id_batch_sqlite_reserved_ids_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-28T10:00:00Z")

    # Seed existing matter for tenant-a and a higher-numbered matter for tenant-b
    db.create_matter("tenant-a", "MAT-20261228-004", entity="SpatialOps", nickname="A4")
    db.create_matter("tenant-b", "MAT-20261228-050", entity="SpatialOps", nickname="B50")

    with db.get_write_conn() as conn:
        # Same-day reserved ID (-007) advances start_seq to 008; other-day reserved ID (-900) is ignored.
        batch_a = db.allocate_matter_id_batch(
            conn,
            "tenant-a",
            3,
            date_str="2026-12-28",
            reserved_ids=["MAT-20261228-007", "MAT-20261227-900", "not-a-matter-id"],
        )
        assert batch_a == ["MAT-20261228-008", "MAT-20261228-009", "MAT-20261228-010"]

        seq_a = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            ("tenant-a", "20261228"),
        ).fetchone()
        assert seq_a is not None and seq_a["last_seq"] == 10

        # Tenant B remains unaffected by Tenant A's allocation and starts after its own -050
        batch_b = db.allocate_matter_id_batch(conn, "tenant-b", 2, date_str="2026-12-28")
        assert batch_b == ["MAT-20261228-051", "MAT-20261228-052"]

        # Tenant C (no prior rows) starts at -001
        batch_c = db.allocate_matter_id_batch(conn, "tenant-c", 2, date_str="2026-12-28")
        assert batch_c == ["MAT-20261228-001", "MAT-20261228-002"]


def test_allocate_matter_id_batch_postgres_for_update_and_single_upsert() -> None:
    class _FakeCursor:
        def __init__(self, one: dict[str, Any] | None = None, many: list[dict[str, Any]] | None = None) -> None:
            self._one = one
            self._many = many if many is not None else []

        def fetchone(self) -> dict[str, Any] | None:
            return self._one

        def fetchall(self) -> list[dict[str, Any]]:
            return list(self._many)

    class _FakePgConn:
        def __init__(self) -> None:
            self.queries: list[tuple[str, tuple[Any, ...]]] = []

        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
            self.queries.append((sql, params))
            if "FROM matter_sequences" in sql:
                return _FakeCursor(one={"last_seq": 10})
            if "FROM matters" in sql:
                return _FakeCursor(many=[{"matter_id": "MAT-20261228-012"}])
            return _FakeCursor()

    fake_conn = _FakePgConn()
    allocated = db.allocate_matter_id_batch(
        fake_conn,
        "tenant-pg",
        3,
        date_str="2026-12-28",
        reserved_ids=["MAT-20261228-015", "MAT-20261227-999"],
    )

    assert allocated == ["MAT-20261228-016", "MAT-20261228-017", "MAT-20261228-018"]
    assert len(fake_conn.queries) == 3
    assert "FOR UPDATE" in fake_conn.queries[0][0]
    assert fake_conn.queries[0][1] == ("tenant-pg", "20261228")
    assert "FROM matters" in fake_conn.queries[1][0]
    assert fake_conn.queries[1][1] == ("tenant-pg", "MAT-20261228-%")
    assert "INSERT INTO matter_sequences" in fake_conn.queries[2][0]
    assert "GREATEST" in fake_conn.queries[2][0]
    assert fake_conn.queries[2][1] == ("tenant-pg", "20261228", 18)


def test_allocate_matter_id_batch_overflow_and_mid_transaction_rollback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(db, "utc_now", lambda: "2026-12-28T10:00:00Z")

    db.create_matter("internal", "MAT-20261228-997", entity="SpatialOps", nickname="NearLimit")

    # Requesting 3 IDs (998, 999, 1000) overflows without modifying matter_sequences
    with pytest.raises(OverflowError, match="matter_sequence_exhausted"):
        with db.get_write_conn() as conn:
            db.allocate_matter_id_batch(conn, "internal", 3, date_str="2026-12-28")

    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            ("internal", "20261228"),
        ).fetchone()
        assert row is not None and row["last_seq"] == 997

    # Mid-transaction failure after allocate_matter_id_batch rolls back the matter_sequences upsert
    with pytest.raises(RuntimeError, match="simulated_mid_batch_failure"):
        with db.get_write_conn() as conn:
            ids = db.allocate_matter_id_batch(conn, "internal", 2, date_str="2026-12-28")
            assert ids == ["MAT-20261228-998", "MAT-20261228-999"]
            raise RuntimeError("simulated_mid_batch_failure")

    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT last_seq FROM matter_sequences WHERE tenant_id = ? AND date_ymd = ?",
            ("internal", "20261228"),
        ).fetchone()
        assert row is not None and row["last_seq"] == 997
