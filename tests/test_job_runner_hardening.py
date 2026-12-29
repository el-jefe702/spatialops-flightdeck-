"""Hardening tests for JobRunner: concurrent pipe draining, single-worker cancel/retry,
bounded ThreadPoolExecutor and non-eviction of active jobs, tenant isolation across
JobRunner and HTTP handlers, and graceful server shutdown.
"""
from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import app  # noqa: E402
import db  # noqa: E402
import job_runner as jr  # noqa: E402
import routes_stage01  # noqa: E402


def _wait_for_condition(predicate: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"Condition not met within {timeout}s")


def test_run_subprocess_cancellable_drains_large_stdout_and_stderr() -> None:
    """Subprocess emitting >100 KiB to both stdout and stderr must not deadlock."""
    runner = jr.JobRunner(max_jobs=4, max_workers=2)
    try:
        payload_bytes = 120_000
        script = (
            "import sys; "
            f"sys.stdout.write('O' * {payload_bytes}); sys.stdout.flush(); "
            f"sys.stderr.write('E' * {payload_bytes}); sys.stderr.flush()"
        )

        def step_large_output(ctx: jr.JobContext) -> str:
            rc, out, err = ctx.run_subprocess_cancellable(
                [sys.executable, "-c", script],
                poll_interval=0.02,
                timeout=10.0,
            )
            ctx.data["rc"] = rc
            ctx.data["out_len"] = len(out)
            ctx.data["err_len"] = len(err)
            return "drained"

        snap = runner.start_job(
            matter_id="MAT-20261227-001",
            stage="02c",
            steps=[("large_io", "Emit large stdout/stderr", step_large_output)],
            tenant_id="internal",
            finalize_fn=lambda ctx: {
                "rc": ctx.data.get("rc"),
                "out_len": ctx.data.get("out_len"),
                "err_len": ctx.data.get("err_len"),
            },
        )
        _wait_for_condition(
            lambda: (runner.get_job(snap["job_id"]) or {}).get("status") in jr.TERMINAL_STATUSES,
            timeout=10.0,
        )
        final = runner.get_job(snap["job_id"])
        assert final is not None
        assert final["status"] == "succeeded", f"Unexpected error: {final.get('error')}"
        assert final["result"] == {"rc": 0, "out_len": payload_bytes, "err_len": payload_bytes}
    finally:
        runner.shutdown(timeout=2.0)


def test_cancel_followed_by_immediate_retry_prevents_concurrent_workers() -> None:
    """retry_job must return job_already_active until the canceled worker exits."""
    runner = jr.JobRunner(max_jobs=4, max_workers=2)
    try:
        step_entered = threading.Event()
        allow_exit = threading.Event()
        concurrency_lock = threading.Lock()
        active_workers = 0
        max_concurrent_workers = 0
        run_count = 0

        def slow_step(ctx: jr.JobContext) -> str:
            nonlocal active_workers, max_concurrent_workers, run_count
            with concurrency_lock:
                active_workers += 1
                run_count += 1
                current_run = run_count
                if active_workers > max_concurrent_workers:
                    max_concurrent_workers = active_workers
            try:
                if current_run == 1:
                    step_entered.set()
                    allow_exit.wait(timeout=5.0)
                return f"run-{current_run}"
            finally:
                with concurrency_lock:
                    active_workers -= 1

        snap = runner.start_job(
            matter_id="MAT-20261227-002",
            stage="02",
            steps=[("slow", "Slow Step", slow_step)],
            tenant_id="internal",
        )
        job_id = snap["job_id"]
        assert step_entered.wait(timeout=2.0)

        canceled = runner.cancel_job(job_id)
        assert canceled is not None
        assert canceled["status"] == "canceled"

        # Immediate retry while worker #1 is still blocked must be rejected
        retried_early, err_early = runner.retry_job(job_id)
        assert retried_early is None
        assert err_early == "job_already_active"
        assert max_concurrent_workers == 1

        # Let worker #1 exit, then wait until worker_active clears
        allow_exit.set()
        _wait_for_condition(lambda: runner.active_job_count() == 0, timeout=3.0)

        # Now retry succeeds and runs cleanly as a single worker
        retried, err = runner.retry_job(job_id)
        assert err is None
        assert retried is not None
        assert retried["retry_count"] == 1

        _wait_for_condition(
            lambda: (runner.get_job(job_id) or {}).get("status") == "succeeded",
            timeout=3.0,
        )
        assert max_concurrent_workers == 1
        assert run_count == 2
    finally:
        runner.shutdown(timeout=2.0)


def test_max_jobs_capacity_never_evicts_active_jobs_and_rejects_new_submissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Filling JobRunner to max_jobs with active jobs must reject new jobs instead of evicting."""
    runner = jr.JobRunner(max_jobs=2, max_workers=2)
    started_1 = threading.Event()
    started_2 = threading.Event()
    release = threading.Event()
    try:
        def make_blocker(ev: threading.Event) -> Any:
            def _step(ctx: jr.JobContext) -> str:
                ev.set()
                release.wait(timeout=5.0)
                return "done"
            return _step

        j1 = runner.start_job(
            matter_id="MAT-20261227-010",
            stage="02",
            steps=[("s1", "S1", make_blocker(started_1))],
            tenant_id="internal",
        )
        j2 = runner.start_job(
            matter_id="MAT-20261227-011",
            stage="02",
            steps=[("s1", "S1", make_blocker(started_2))],
            tenant_id="internal",
        )
        assert started_1.wait(timeout=2.0)
        assert started_2.wait(timeout=2.0)

        with pytest.raises(jr.JobCapacityError) as exc_info:
            runner.start_job(
                matter_id="MAT-20261227-012",
                stage="02",
                steps=[("s1", "S1", lambda ctx: "ok")],
                tenant_id="internal",
            )
        assert exc_info.value.http_status == 429
        assert exc_info.value.code == "job_runner_at_capacity"

        # Both active jobs must still exist and never have been evicted
        assert runner.get_job(j1["job_id"]) is not None
        assert runner.get_job(j2["job_id"]) is not None

        # Verify HTTP route returns 429 when global runner raises JobCapacityError
        monkeypatch.setattr(jr, "RUNNER", runner)

        class _FakePostHandler:
            def __init__(self) -> None:
                self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
                self.status_code: int | None = None
                self.payload: Any = None

            def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
                self.status_code = code
                self.payload = payload

        h = _FakePostHandler()
        routes_stage01.handle_post_stage01(
            h,
            "/api/rsi/run",
            {"cycles": 1, "async": True},
        )
        assert h.status_code == 429
        assert h.payload["error"] == "job_runner_at_capacity"

        # Once active jobs complete, terminal jobs can be evicted for new submissions
        release.set()
        _wait_for_condition(lambda: runner.active_job_count() == 0, timeout=3.0)
        j3 = runner.start_job(
            matter_id="MAT-20261227-013",
            stage="02",
            steps=[("s1", "S1", lambda ctx: "ok")],
            tenant_id="internal",
        )
        _wait_for_condition(
            lambda: (runner.get_job(j3["job_id"]) or {}).get("status") == "succeeded",
            timeout=3.0,
        )
    finally:
        release.set()
        runner.shutdown(timeout=2.0)


def test_job_runner_and_http_routes_enforce_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """tenant-beta must not list, inspect, cancel, or retry tenant-alpha's job."""
    db.reset_init_state()
    jr.reset_job_runner()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.delenv("FLIGHTDECK_API_KEY", raising=False)
    monkeypatch.delenv("FLIGHTDECK_API_KEYS", raising=False)
    db.init_db()

    started = threading.Event()
    release = threading.Event()

    def hold_step(ctx: jr.JobContext) -> str:
        started.set()
        release.wait(timeout=5.0)
        return "done"

    with db.tenant_scope("tenant-alpha"):
        snap = jr.start_job(
            matter_id="MAT-20261227-020",
            stage="02",
            steps=[("hold", "Hold Step", hold_step)],
            tenant_id="tenant-alpha",
        )
    job_id = snap["job_id"]
    assert started.wait(timeout=2.0)

    # 1. Direct JobRunner API checks
    with db.tenant_scope("tenant-alpha"):
        assert jr.get_job(job_id) is not None
        assert any(j["job_id"] == job_id for j in jr.list_jobs())

    with db.tenant_scope("tenant-beta"):
        assert jr.get_job(job_id) is None
        assert jr.list_jobs() == []
        assert jr.cancel_job(job_id) is None
        retried, err = jr.retry_job(job_id)
        assert retried is None
        assert err == "job_not_found"

    # 2. Full HTTP route checks via FlightDeckAPIHandler with tenant-scoped API keys
    alpha_key = db.create_tenant_api_key(
        tenant_id="tenant-alpha",
        role=db.ROLE_TENANT_OPERATOR,
        label="alpha-test",
    )["api_key"]
    beta_key = db.create_tenant_api_key(
        tenant_id="tenant-beta",
        role=db.ROLE_TENANT_OPERATOR,
        label="beta-test",
    )["api_key"]
    tenant_keys = {"tenant-alpha": alpha_key, "tenant-beta": beta_key}

    server = ThreadingHTTPServer(("127.0.0.1", 0), app.FlightDeckAPIHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        def _req(method: str, path: str, tenant: str) -> tuple[int, dict[str, Any]]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            headers = {
                "X-Tenant-Id": tenant,
                "Authorization": f"Bearer {tenant_keys[tenant]}",
                "Content-Type": "application/json",
            }
            body = b"{}" if method == "POST" else None
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            conn.close()
            return resp.status, json.loads(raw)

        # tenant-beta gets empty list and 404 on get/cancel/retry
        code, data = _req("GET", "/api/jobs", "tenant-beta")
        assert code == 200
        assert data["count"] == 0
        assert data["jobs"] == []

        code, data = _req("GET", f"/api/jobs/{job_id}", "tenant-beta")
        assert code == 404
        assert data["error"] == "job_not_found"

        code, data = _req("POST", f"/api/jobs/{job_id}/cancel", "tenant-beta")
        assert code == 404
        assert data["error"] == "job_not_found"

        code, data = _req("POST", f"/api/jobs/{job_id}/retry", "tenant-beta")
        assert code == 404
        assert data["error"] == "job_not_found"

        # tenant-alpha can inspect and cancel its own job
        code, data = _req("GET", f"/api/jobs/{job_id}", "tenant-alpha")
        assert code == 200
        assert data["job_id"] == job_id

        code, data = _req("POST", f"/api/jobs/{job_id}/cancel", "tenant-alpha")
        assert code == 200
        assert data["status"] == "canceled"

        # Immediate retry while worker is still active -> HTTP 409
        code, data = _req("POST", f"/api/jobs/{job_id}/retry", "tenant-alpha")
        assert code == 409
        assert data["error"] == "job_already_active"
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        srv_thread.join(timeout=2.0)
        jr.reset_job_runner()


def test_main_shutdown_drains_jobs_and_closes_pg_pools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """app.main() cleanup must shut down JobRunner and close PG pools before WAL checkpoint."""
    db.reset_init_state()
    jr.reset_job_runner()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    monkeypatch.setenv("FLIGHTDECK_API_PORT", "0")

    call_order: list[str] = []
    subproc_started = threading.Event()

    def slow_subproc(ctx: jr.JobContext) -> str:
        subproc_started.set()
        ctx.run_subprocess_cancellable(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=30.0,
        )
        return "done"

    orig_shutdown = jr.shutdown_job_runner

    def spy_shutdown(timeout: float = 5.0) -> None:
        call_order.append("shutdown_job_runner")
        orig_shutdown(timeout=timeout)

    def spy_close_pg_pools() -> None:
        call_order.append("close_pg_pools")

    def spy_checkpoint() -> None:
        call_order.append("checkpoint_wal")

    class _FakeServer:
        def __init__(self, addr: Any, handler: Any) -> None:
            self.addr = addr
            self.handler = handler

        def serve_forever(self) -> None:
            jr.start_job(
                matter_id="MAT-20261227-030",
                stage="02c",
                steps=[("sleep", "Sleep Subproc", slow_subproc)],
                tenant_id="internal",
            )
            assert subproc_started.wait(timeout=2.0)
            time.sleep(0.1)

        def shutdown(self) -> None:
            pass

        def server_close(self) -> None:
            call_order.append("server_close")

    monkeypatch.setattr(app, "ThreadingHTTPServer", _FakeServer)
    monkeypatch.setattr(jr, "shutdown_job_runner", spy_shutdown)
    monkeypatch.setattr(db, "close_pg_pools", spy_close_pg_pools)
    monkeypatch.setattr(app, "_checkpoint_wal_truncate", spy_checkpoint)

    try:
        app.main()
        assert call_order == [
            "server_close",
            "shutdown_job_runner",
            "close_pg_pools",
            "checkpoint_wal",
        ]
        # New submissions must be rejected after shutdown
        with pytest.raises(jr.JobCapacityError) as exc_info:
            jr.start_job(
                matter_id="MAT-20261227-031",
                stage="02",
                steps=[("noop", "Noop", lambda ctx: "ok")],
                tenant_id="internal",
            )
        assert exc_info.value.http_status == 503
        assert exc_info.value.code == "job_runner_shutting_down"
    finally:
        jr.reset_job_runner()


def test_canceled_step_raising_runtime_error_preserves_canceled_status() -> None:
    """A canceled step raising a standard exception must keep terminal canceled status."""
    runner = jr.JobRunner(max_jobs=4, max_workers=2)
    step_entered = threading.Event()
    allow_raise = threading.Event()
    try:
        def failing_on_cancel_step(ctx: jr.JobContext) -> str:
            step_entered.set()
            allow_raise.wait(timeout=5.0)
            raise RuntimeError("subprocess exited with non-zero status after SIGTERM")

        snap = runner.start_job(
            matter_id="MAT-20261227-040",
            stage="02c",
            steps=[("compile", "Compile Step", failing_on_cancel_step)],
            tenant_id="internal",
        )
        job_id = snap["job_id"]
        assert step_entered.wait(timeout=2.0)

        canceled = runner.cancel_job(job_id)
        assert canceled is not None
        assert canceled["status"] == "canceled"

        allow_raise.set()
        _wait_for_condition(lambda: runner.active_job_count() == 0, timeout=3.0)

        final = runner.get_job(job_id)
        assert final is not None
        assert final["status"] == "canceled"
        assert final["canceled"] is True
        assert final["ended_at"] is not None
        assert final["steps"][0]["status"] == "canceled"
    finally:
        allow_raise.set()
        runner.shutdown(timeout=2.0)


def test_canceled_finalizer_raising_runtime_error_preserves_canceled_status() -> None:
    """A canceled job whose finalize_fn raises RuntimeError must keep terminal canceled status."""
    runner = jr.JobRunner(max_jobs=4, max_workers=2)
    finalize_entered = threading.Event()
    allow_raise = threading.Event()
    try:
        def failing_on_cancel_finalize(ctx: jr.JobContext) -> dict[str, Any]:
            finalize_entered.set()
            allow_raise.wait(timeout=5.0)
            raise RuntimeError("finalizer aborted during cancellation")

        snap = runner.start_job(
            matter_id="MAT-20261227-041",
            stage="02c",
            steps=[("prep", "Prep Step", lambda ctx: "ok")],
            finalize_fn=failing_on_cancel_finalize,
            tenant_id="internal",
        )
        job_id = snap["job_id"]
        assert finalize_entered.wait(timeout=2.0)

        canceled = runner.cancel_job(job_id)
        assert canceled is not None
        assert canceled["status"] == "canceled"

        allow_raise.set()
        _wait_for_condition(lambda: runner.active_job_count() == 0, timeout=3.0)

        final = runner.get_job(job_id)
        assert final is not None
        assert final["status"] == "canceled"
        assert final["canceled"] is True
        assert final["ended_at"] is not None
        assert final["steps"][0]["status"] == "succeeded"
    finally:
        allow_raise.set()
        runner.shutdown(timeout=2.0)


def test_set_active_process_on_canceled_job_terminates_outside_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_set_active_process on an already-canceled job must release self._lock before terminating."""
    runner = jr.JobRunner(max_jobs=4, max_workers=2)
    step_entered = threading.Event()
    release_step = threading.Event()
    terminate_entered = threading.Event()
    allow_terminate_finish = threading.Event()
    terminated_procs: list[Any] = []

    def blocking_terminate(proc: Any) -> None:
        terminated_procs.append(proc)
        terminate_entered.set()
        allow_terminate_finish.wait(timeout=5.0)

    monkeypatch.setattr(jr, "_terminate_proc", blocking_terminate)
    try:
        def hold_step(ctx: jr.JobContext) -> str:
            step_entered.set()
            release_step.wait(timeout=5.0)
            return "done"

        snap = runner.start_job(
            matter_id="MAT-20261227-042",
            stage="02c",
            steps=[("hold", "Hold Step", hold_step)],
            tenant_id="internal",
        )
        job_id = snap["job_id"]
        assert step_entered.wait(timeout=2.0)

        canceled = runner.cancel_job(job_id)
        assert canceled is not None
        assert canceled["status"] == "canceled"

        fake_proc: Any = object()
        reg_thread = threading.Thread(
            target=runner._set_active_process,
            args=(job_id, fake_proc),
            daemon=True,
        )
        reg_thread.start()
        assert terminate_entered.wait(timeout=2.0)

        # While _terminate_proc is blocked, get_job must complete promptly without stalling on self._lock
        result_box: list[dict[str, Any] | None] = []
        get_done = threading.Event()

        def call_get_job() -> None:
            result_box.append(runner.get_job(job_id))
            get_done.set()

        probe_thread = threading.Thread(target=call_get_job, daemon=True)
        probe_thread.start()
        assert get_done.wait(timeout=1.0), "get_job blocked on self._lock during _terminate_proc"
        probe_thread.join(timeout=1.0)
        assert result_box and result_box[0] is not None
        assert result_box[0]["status"] == "canceled"

        # Canceled job must not store fake_proc in rec.active_proc
        with runner._lock:
            rec = runner._jobs[job_id]
            assert rec.active_proc is None

        allow_terminate_finish.set()
        reg_thread.join(timeout=2.0)
        assert not reg_thread.is_alive()
        assert terminated_procs == [fake_proc]
    finally:
        allow_terminate_finish.set()
        release_step.set()
        runner.shutdown(timeout=2.0)


def test_start_job_requires_explicit_valid_tenant_id() -> None:
    """start_job must reject missing, empty, None, or invalid tenant_id instead of inheriting contextvar."""
    runner = jr.JobRunner(max_jobs=4, max_workers=2)
    try:
        with db.tenant_scope("tenant-alpha"):
            with pytest.raises(TypeError):
                runner.start_job(  # type: ignore[call-arg]
                    matter_id="MAT-20261227-050",
                    stage="02",
                    steps=[("s1", "S1", lambda ctx: "ok")],
                )
            with pytest.raises(TypeError):
                jr.start_job(  # type: ignore[call-arg]
                    matter_id="MAT-20261227-051",
                    stage="02",
                    steps=[("s1", "S1", lambda ctx: "ok")],
                )
            for bad_tid in (None, "", "   ", "../evil", "tenant/bad"):
                with pytest.raises(ValueError):
                    runner.start_job(
                        matter_id="MAT-20261227-052",
                        stage="02",
                        steps=[("s1", "S1", lambda ctx: "ok")],
                        tenant_id=bad_tid,  # type: ignore[arg-type]
                    )
        assert runner.list_jobs(allow_all_tenants=True) == []
    finally:
        runner.shutdown(timeout=2.0)
