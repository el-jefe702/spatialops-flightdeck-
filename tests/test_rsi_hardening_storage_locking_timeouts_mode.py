"""Regression tests for RSI storage routing, flock serialization, git timeouts, and CLI RSI_MODE enforcement."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import recursive_self_improve as rsi  # noqa: E402
import routes_stage01  # noqa: E402


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakePgConn:
    """Minimal in-memory PostgreSQL connection harness with tenant-scoped tables."""

    def __init__(
        self,
        tenant_id: str,
        matters: list[dict[str, Any]],
        triage_items: list[dict[str, Any]],
        events: list[dict[str, Any]],
    ) -> None:
        self.tenant_id = tenant_id
        self.matters = matters
        self.triage_items = triage_items
        self.events = events
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeResult:
        self.queries.append((sql, params))
        norm = " ".join(sql.split())
        if norm.startswith("SELECT matter_id, idempotency_locked, updated_at FROM matters"):
            tid = params[0]
            rows = [m for m in self.matters if m["tenant_id"] == tid]
            rows.sort(key=lambda m: m["updated_at"], reverse=True)
            return _FakeResult(rows)
        if norm.startswith("SELECT matter_id, idempotency_locked FROM matters"):
            tid = params[0]
            rows = [m for m in self.matters if m["tenant_id"] == tid]
            rows.sort(key=lambda m: m["updated_at"], reverse=True)
            return _FakeResult(rows)
        if norm.startswith("SELECT matter_id FROM matters"):
            tid = params[0]
            rows = [m for m in self.matters if m["tenant_id"] == tid]
            rows.sort(key=lambda m: m["updated_at"], reverse=True)
            return _FakeResult(rows[:1])
        if norm.startswith("SELECT id, matter_id, priority, title, detail, status FROM triage_items"):
            tid = params[0]
            rows = [t for t in self.triage_items if t["tenant_id"] == tid]
            return _FakeResult(rows)
        if norm.startswith("SELECT id FROM triage_items") and "TRIAGE-P1-001" in norm:
            tid = params[0]
            rows = [
                {"id": t["id"]}
                for t in self.triage_items
                if t["tenant_id"] == tid
                and t["id"] == "TRIAGE-P1-001"
                and t["status"] not in ("HARDENED", "RESOLVED")
            ]
            return _FakeResult(rows)
        if norm.startswith("SELECT id FROM triage_items") and "priority = 'P2'" in norm:
            tid = params[0]
            rows = [
                {"id": t["id"]}
                for t in self.triage_items
                if t["tenant_id"] == tid
                and t["priority"] == "P2"
                and t["status"] not in ("HARDENED", "RESOLVED")
            ]
            return _FakeResult(rows)
        if norm.startswith("UPDATE matters SET idempotency_locked = 1"):
            now, tid = params
            for m in self.matters:
                if m["tenant_id"] == tid and not m["idempotency_locked"]:
                    m["idempotency_locked"] = 1
                    m["updated_at"] = now
            return _FakeResult([])
        if norm.startswith("UPDATE triage_items SET status = 'HARDENED'") and "TRIAGE-P1-001" in norm:
            now, tid = params
            for t in self.triage_items:
                if (
                    t["tenant_id"] == tid
                    and t["id"] == "TRIAGE-P1-001"
                    and t["status"] not in ("HARDENED", "RESOLVED")
                ):
                    t["status"] = "HARDENED"
                    t["resolved_at"] = now
            return _FakeResult([])
        if norm.startswith("UPDATE triage_items SET status = 'HARDENED'") and "priority = 'P2'" in norm:
            now, tid = params
            for t in self.triage_items:
                if (
                    t["tenant_id"] == tid
                    and t["priority"] == "P2"
                    and t["status"] not in ("HARDENED", "RESOLVED")
                ):
                    t["status"] = "HARDENED"
                    t["resolved_at"] = now
            return _FakeResult([])
        if norm.startswith("INSERT INTO events"):
            tid, mid, ts, actor, msg = params
            self.events.append(
                {"tenant_id": tid, "matter_id": mid, "ts": ts, "actor": actor, "msg": msg}
            )
            return _FakeResult([])
        raise AssertionError(f"Unexpected SQL in fake PG harness: {sql}")


def _init_temp_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.check_call(["git", "init", "-b", "main"], cwd=repo_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.check_call(["git", "config", "user.email", "test@spatialops.local"], cwd=repo_dir)
    subprocess.check_call(["git", "config", "user.name", "SpatialOps Test"], cwd=repo_dir)
    (repo_dir / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.check_call(["git", "add", "README.md"], cwd=repo_dir)
    subprocess.check_call(["git", "commit", "-m", "base"], cwd=repo_dir, stdout=subprocess.DEVNULL)


def test_evaluate_fitness_reads_live_postgres_with_tenant_scoping_no_default_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://flightdeck_app:secret@localhost:5432/flightdeck")
    monkeypatch.setenv("FLIGHTDECK_DEFAULT_TENANT_ID", "tenant-alpha")
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(rsi, "DB_PATH", str(tmp_path / "data" / "missing.db"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(tmp_path / "data" / "pipeline_state.json"))
    monkeypatch.setattr(
        rsi,
        "default_pipeline_state",
        lambda: (_ for _ in ()).throw(AssertionError("default_pipeline_state() must not be called in Postgres mode")),
    )

    matters = [
        {"tenant_id": "tenant-alpha", "matter_id": "MAT-20261227-001", "idempotency_locked": 1, "updated_at": "2026-12-27T01:00:00Z"},
        {"tenant_id": "tenant-beta", "matter_id": "MAT-20261227-002", "idempotency_locked": 0, "updated_at": "2026-12-27T02:00:00Z"},
    ]
    triage_items = [
        {"tenant_id": "tenant-alpha", "id": "TRIAGE-P1-001", "matter_id": "MAT-20261227-001", "priority": "P1", "title": "P1", "detail": "d", "status": "HARDENED"},
        {"tenant_id": "tenant-alpha", "id": "TRIAGE-P2-001", "matter_id": "MAT-20261227-001", "priority": "P2", "title": "P2", "detail": "d", "status": "HARDENED"},
        {"tenant_id": "tenant-beta", "id": "TRIAGE-P1-001", "matter_id": "MAT-20261227-002", "priority": "P1", "title": "P1", "detail": "d", "status": "OPEN"},
    ]
    seen_tenants: list[str] = []

    @contextlib.contextmanager
    def fake_pg_tx(tenant_id: str | None = None, *, dsn: str | None = None) -> Iterator[_FakePgConn]:
        tid = db._resolve_tenant(tenant_id)
        seen_tenants.append(tid)
        yield _FakePgConn(tid, matters, triage_items, [])

    monkeypatch.setattr(db, "pg_transaction", fake_pg_tx)

    # Default tenant (FLIGHTDECK_DEFAULT_TENANT_ID=tenant-alpha) has all P1/P2 hardened -> 15/15
    ev_alpha = rsi.evaluate_fitness()
    assert seen_tenants[-1] == "tenant-alpha"
    assert ev_alpha["breakdown"]["triage_closure"] == 15.0
    assert not any(f["id"] in ("TRIAGE_P1_OPEN", "TRIAGE_P2_OPEN", "TELEMETRY_UNAVAILABLE") for f in ev_alpha["findings"])

    # Explicit tenant_id="tenant-beta" sees open P1 and unlocked idempotency -> TRIAGE_P1_OPEN
    ev_beta = rsi.evaluate_fitness(tenant_id="tenant-beta")
    assert seen_tenants[-1] == "tenant-beta"
    assert ev_beta["breakdown"]["triage_closure"] < 15.0
    assert any(f["id"] == "TRIAGE_P1_OPEN" for f in ev_beta["findings"])
    assert not any(f["id"] == "TELEMETRY_UNAVAILABLE" for f in ev_beta["findings"])


def test_evaluate_fitness_emits_telemetry_unavailable_when_postgres_unreachable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://flightdeck_app:secret@localhost:5432/flightdeck")
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(tmp_path / "data" / "pipeline_state.json"))
    monkeypatch.setattr(
        rsi,
        "default_pipeline_state",
        lambda: (_ for _ in ()).throw(AssertionError("default_pipeline_state() must not be called when Postgres fails")),
    )

    @contextlib.contextmanager
    def broken_pg_tx(tenant_id: str | None = None, *, dsn: str | None = None) -> Iterator[Any]:
        raise RuntimeError("connection refused to postgres:5432")
        yield  # pragma: no cover

    monkeypatch.setattr(db, "pg_transaction", broken_pg_tx)

    ev = rsi.evaluate_fitness(tenant_id="internal")
    assert ev["breakdown"]["triage_closure"] == 0.0
    finding_ids = [f["id"] for f in ev["findings"]]
    assert "TELEMETRY_UNAVAILABLE" in finding_ids
    assert "TRIAGE_P1_OPEN" not in finding_ids
    assert "TRIAGE_P2_OPEN" not in finding_ids
    assert "connection refused" in capsys.readouterr().err


def test_p1_and_p2_remediations_persist_through_db_in_postgres_and_sqlite(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. PostgreSQL path
    monkeypatch.setenv("DATABASE_URL", "postgresql://flightdeck_app:secret@localhost:5432/flightdeck")
    state_path = tmp_path / "data" / "pipeline_state.json"
    monkeypatch.setattr(rsi, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(state_path))

    matters = [
        {"tenant_id": "tenant-pg", "matter_id": "MAT-20261227-010", "idempotency_locked": 0, "updated_at": "2026-12-27T00:00:00Z"},
        {"tenant_id": "other-tenant", "matter_id": "MAT-20261227-099", "idempotency_locked": 0, "updated_at": "2026-12-27T00:00:00Z"},
    ]
    triage_items = [
        {"tenant_id": "tenant-pg", "id": "TRIAGE-P1-001", "matter_id": "MAT-20261227-010", "priority": "P1", "title": "P1", "detail": "d", "status": "OPEN"},
        {"tenant_id": "tenant-pg", "id": "TRIAGE-P2-001", "matter_id": "MAT-20261227-010", "priority": "P2", "title": "P2", "detail": "d", "status": "QUEUED"},
        {"tenant_id": "other-tenant", "id": "TRIAGE-P1-001", "matter_id": "MAT-20261227-099", "priority": "P1", "title": "P1", "detail": "d", "status": "OPEN"},
    ]
    events: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def fake_pg_tx(tenant_id: str | None = None, *, dsn: str | None = None) -> Iterator[_FakePgConn]:
        tid = db._resolve_tenant(tenant_id)
        yield _FakePgConn(tid, matters, triage_items, events)

    monkeypatch.setattr(db, "pg_transaction", fake_pg_tx)

    applied_p1, _ = rsi.mutation_remediate_p1_idempotency(tenant_id="tenant-pg")
    assert applied_p1 is True
    assert matters[0]["idempotency_locked"] == 1
    assert matters[1]["idempotency_locked"] == 0  # other tenant untouched
    assert triage_items[0]["status"] == "HARDENED"
    assert triage_items[2]["status"] == "OPEN"  # other tenant untouched

    applied_p2, _ = rsi.mutation_remediate_p2_optimizations(tenant_id="tenant-pg")
    assert applied_p2 is True
    assert triage_items[1]["status"] == "HARDENED"
    assert len(events) == 2
    assert not state_path.exists(), "Postgres remediation must not write pipeline_state.json"

    # Re-running is idempotent
    assert rsi.mutation_remediate_p1_idempotency(tenant_id="tenant-pg")[0] is False
    assert rsi.mutation_remediate_p2_optimizations(tenant_id="tenant-pg")[0] is False

    # 2. SQLite path
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_DATABASE_URL", raising=False)
    db.reset_init_state()
    data_dir = tmp_path / "sqlite_data"
    db_path = data_dir / "flightdeck.db"
    sqlite_state_path = data_dir / "pipeline_state.json"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "STATE_PATH", str(sqlite_state_path))
    db.init_db()
    db.seed_demo_matter()

    with db.get_conn() as conn:
        conn.execute("UPDATE matters SET idempotency_locked = 0 WHERE tenant_id = 'internal'")
        conn.execute("UPDATE triage_items SET status = 'OPEN' WHERE tenant_id = 'internal' AND id = 'TRIAGE-P1-001'")
        conn.execute("UPDATE triage_items SET status = 'QUEUED' WHERE tenant_id = 'internal' AND priority = 'P2'")

    assert rsi.mutation_remediate_p1_idempotency(tenant_id="internal")[0] is True
    assert rsi.mutation_remediate_p2_optimizations(tenant_id="internal")[0] is True
    assert not sqlite_state_path.exists(), "SQLite remediation must persist through backend/db.py, not pipeline_state.json"

    ev_after = rsi.evaluate_fitness(tenant_id="internal")
    assert ev_after["breakdown"]["triage_closure"] == 15.0


def test_checkout_stage_branch_timeout_raises_error_sets_non_interactive_env_and_releases_rsi_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo"
    _init_temp_git_repo(repo_dir)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"

    db.reset_init_state()
    rsi.reset_rsi_summary_cache()
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "PROJECT_DIR", str(repo_dir))
    monkeypatch.setattr(rsi, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(rsi, "DB_PATH", str(db_path))
    monkeypatch.setattr(rsi, "LEDGER_PATH", str(data_dir / "rsi_ledger.json"))
    monkeypatch.setattr(rsi, "STATE_PATH", str(data_dir / "pipeline_state.json"))
    monkeypatch.setattr(rsi, "evaluate_fitness", lambda: {"score": 95.0, "max_score": 100.0, "breakdown": {}, "findings": [], "inner_quality": {}, "manifest_digest": "abcd1234", "evaluated_at": "2026-12-27T00:00:00Z"})
    monkeypatch.setenv("RSI_MODE", "mutate")
    monkeypatch.setenv("RSI_GIT_TIMEOUT_SECONDS", "0.25")
    db.init_db()

    captured_calls: list[dict[str, Any]] = []
    real_run = subprocess.run

    def _hanging_checkout(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        captured_calls.append({"cmd": cmd, "timeout": kwargs.get("timeout"), "env": kwargs.get("env")})
        if isinstance(cmd, list) and cmd[:3] == ["git", "checkout", "-b"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 0.25))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _hanging_checkout)

    class _FakeHandler:
        def __init__(self) -> None:
            self.status_code: int | None = None
            self.payload: Any = None

        def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
            self.status_code = code
            self.payload = payload

    handler = _FakeHandler()
    routes_stage01.handle_post_stage01(
        handler,
        "/api/rsi/run",
        {"cycles": 1, "approve_mutations": True, "stage_branch": "rsi/timeout-test"},
    )
    assert handler.status_code == 500
    assert handler.payload["error"] == "stage_branch_checkout_failed"
    assert "timed out" in handler.payload["message"].lower()

    # Verify all executed git calls passed timeout=0.25 and GIT_TERMINAL_PROMPT=0
    assert len(captured_calls) >= 3
    for call in captured_calls:
        assert call["timeout"] == pytest.approx(0.25)
        assert call["env"]["GIT_TERMINAL_PROMPT"] == "0"

    # Verify RSI_LOCK was released cleanly
    acquired = routes_stage01.RSI_LOCK.acquire(timeout=0.5)
    assert acquired, "RSI_LOCK remained locked after git TimeoutExpired"
    routes_stage01.RSI_LOCK.release()


def test_cross_process_run_single_generation_serializes_with_flock(tmp_path: Path) -> None:
    data_dir = tmp_path / "shared_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    trace_path = data_dir / "overlap_trace.jsonl"

    worker_code = """
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[2])
import recursive_self_improve as rsi

data_dir = sys.argv[3]
trace_path = sys.argv[4]
worker_id = sys.argv[5]

rsi.DATA_DIR = data_dir
rsi.LEDGER_PATH = os.path.join(data_dir, "rsi_ledger.json")
rsi.STATE_PATH = os.path.join(data_dir, "pipeline_state.json")

def slow_eval():
    start = time.monotonic()
    with open(trace_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"worker": worker_id, "event": "enter", "t": start}) + "\\n")
    time.sleep(0.35)
    end = time.monotonic()
    with open(trace_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"worker": worker_id, "event": "exit", "t": end}) + "\\n")
    return {
        "score": 96.0,
        "max_score": 100.0,
        "breakdown": {},
        "findings": [],
        "inner_quality": {},
        "manifest_digest": "deadbeef12345678",
        "evaluated_at": "2026-12-27T00:00:00Z",
    }

rsi.evaluate_fitness = slow_eval
rsi.run_single_generation(allow_mutations=False)
"""
    cmd_base = [
        sys.executable,
        "-c",
        worker_code,
        str(REPO_ROOT / "backend"),
        str(REPO_ROOT / "scripts"),
        str(data_dir),
        str(trace_path),
    ]
    p1 = subprocess.Popen(cmd_base + ["w1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen(cmd_base + ["w2"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, err1 = p1.communicate(timeout=15)
    out2, err2 = p2.communicate(timeout=15)
    assert p1.returncode == 0, f"w1 failed: {out1} {err1}"
    assert p2.returncode == 0, f"w2 failed: {out2} {err2}"

    assert (data_dir / ".rsi.lock").exists()
    ledger = json.loads((data_dir / "rsi_ledger.json").read_text(encoding="utf-8"))
    assert ledger["audit_cycle"] == 2
    assert len(ledger["history"]) == 2
    assert [h["audit_cycle"] for h in ledger["history"]] == [1, 2]

    # Verify intervals did not overlap across the two OS processes
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(events) == 4
    assert events[0]["event"] == "enter"
    assert events[1]["event"] == "exit"
    assert events[0]["worker"] == events[1]["worker"]
    assert events[2]["event"] == "enter"
    assert events[3]["event"] == "exit"
    assert events[2]["worker"] == events[3]["worker"]
    assert events[0]["worker"] != events[2]["worker"]


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--approve-mutations"],
        ["--stage-branch", "rsi/should-be-blocked"],
    ],
)
def test_cli_blocks_mutation_flags_when_rsi_mode_is_audit(
    tmp_path: Path,
    extra_args: list[str],
) -> None:
    data_dir = tmp_path / "cli_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["RSI_MODE"] = "audit"
    env["FLIGHTDECK_DATA_DIR"] = str(data_dir)

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "recursive_self_improve.py"), "--once", *extra_args],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 2
    assert "RSI_MUTATIONS_DISABLED" in proc.stderr
    assert "RSI_MODE must be 'mutate'" in proc.stderr
    assert not (data_dir / "rsi_ledger.json").exists()
