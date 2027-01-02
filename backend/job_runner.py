#!/usr/bin/env python3
"""Thread-safe bounded in-memory background job runner for SpatialOps FlightDeck.

Supports multi-step stage execution (Stages 02, 02c, 04, 05) with live step progress,
cooperative cancellation + subprocess termination, and retry-from-failed-step without
repeating already completed steps.
"""
from __future__ import annotations

import copy
import datetime as dt
import os
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from typing import Any

try:
    import colab_cad_client
    import db
    from doc_helpers import validate_matter_id
except ImportError:
    from backend import colab_cad_client  # type: ignore[no-redef]
    from backend import db  # type: ignore[no-redef]
    from backend.doc_helpers import validate_matter_id  # type: ignore[no-redef]

MAX_JOBS = 100
DEFAULT_MAX_WORKERS = 4
DEFAULT_SUBPROCESS_TIMEOUT = 300.0
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "canceled"})


def _default_max_workers() -> int:
    raw = os.environ.get("FLIGHTDECK_JOB_MAX_WORKERS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError as exc:
            print(f"[job-runner] invalid FLIGHTDECK_JOB_MAX_WORKERS={raw!r}: {exc}", file=sys.stderr, flush=True)
    return DEFAULT_MAX_WORKERS


def _default_subprocess_timeout() -> float:
    raw = os.environ.get("FLIGHTDECK_JOB_SUBPROCESS_TIMEOUT", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError as exc:
            print(f"[job-runner] invalid FLIGHTDECK_JOB_SUBPROCESS_TIMEOUT={raw!r}: {exc}", file=sys.stderr, flush=True)
    return DEFAULT_SUBPROCESS_TIMEOUT


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_err(exc_or_msg: Any) -> str:
    return colab_cad_client.sanitize_error_text(str(exc_or_msg or ""))


def _resolve_effective_tenant(
    tenant_id: str | None = None,
    allow_all_tenants: bool = False,
) -> str | None:
    if allow_all_tenants:
        return None
    if tenant_id is not None and str(tenant_id).strip() != "":
        return db.validate_tenant_id(tenant_id)
    return db.get_current_tenant_id()


class JobCanceledError(Exception):
    """Raised inside a step when cooperative cancellation is triggered."""


class JobCapacityError(RuntimeError):
    """Raised when the job runner cannot accept a new job (capacity full or shutting down)."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "job_runner_at_capacity",
        http_status: int = 429,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class JobContext:
    """Execution context passed into each step callable."""

    def __init__(self, runner: "JobRunner", job_id: str, matter_id: str | None, data: dict[str, Any]) -> None:
        self._runner = runner
        self.job_id = job_id
        self.matter_id = matter_id
        self.data = data

    def is_canceled(self) -> bool:
        return self._runner._is_job_canceled(self.job_id)

    def check_canceled(self) -> None:
        if self.is_canceled():
            raise JobCanceledError("Job canceled by operator.")

    def register_process(self, proc: subprocess.Popen[Any]) -> None:
        self._runner._set_active_process(self.job_id, proc)

    def unregister_process(self, proc: subprocess.Popen[Any] | None = None) -> None:
        self._runner._clear_active_process(self.job_id, proc)

    def set_step_detail(self, step_id: str, detail: str) -> None:
        self._runner._set_step_detail(self.job_id, step_id, detail)

    def run_subprocess_cancellable(
        self,
        cmd: list[str],
        *,
        poll_interval: float = 0.05,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """Run a subprocess while draining stdout/stderr concurrently and honoring cancellation."""
        self.check_canceled()
        effective_timeout = (
            _default_subprocess_timeout() if timeout is None else max(0.001, float(timeout))
        )
        slice_interval = max(0.005, float(poll_interval))
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.register_process(proc)
        deadline = time.monotonic() + effective_timeout
        try:
            while True:
                if self.is_canceled():
                    _terminate_proc(proc)
                    _close_proc_pipes(proc)
                    raise JobCanceledError("Subprocess terminated due to job cancellation.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _terminate_proc(proc)
                    _close_proc_pipes(proc)
                    raise TimeoutError(f"Subprocess timed out after {effective_timeout}s")
                wait_slice = min(slice_interval, remaining)
                try:
                    out, err = proc.communicate(timeout=wait_slice)
                except subprocess.TimeoutExpired:
                    continue
                if self.is_canceled():
                    raise JobCanceledError("Subprocess terminated due to job cancellation.")
                rc = proc.returncode if proc.returncode is not None else 0
                return rc, out or "", err or ""
        finally:
            self.unregister_process(proc)


def _close_proc_pipes(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        if stream is not None:
            try:
                stream.close()
            except Exception as exc:
                print(f"[job-runner] subprocess pipe close warning: {exc}", file=sys.stderr, flush=True)


def _terminate_proc(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except Exception as exc:
                    print(f"[job-runner] subprocess wait after kill failed: {exc}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"[job-runner] subprocess terminate failed: {exc}", file=sys.stderr, flush=True)


def _terminate_procs(procs: list[subprocess.Popen[Any]]) -> None:
    """Signal termination to all active subprocesses first, then wait/kill each cleanly."""
    live: list[subprocess.Popen[Any]] = []
    for proc in procs:
        if proc is None:
            continue
        try:
            if proc.poll() is None:
                proc.terminate()
                live.append(proc)
        except Exception as exc:
            print(f"[job-runner] subprocess terminate failed: {exc}", file=sys.stderr, flush=True)
    for proc in live:
        try:
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except Exception as exc:
                    print(f"[job-runner] subprocess wait after kill failed: {exc}", file=sys.stderr, flush=True)
        except Exception as exc:
            print(f"[job-runner] subprocess wait failed: {exc}", file=sys.stderr, flush=True)


class _JobRecord:
    def __init__(
        self,
        job_id: str,
        matter_id: str | None,
        stage: str,
        step_specs: list[tuple[str, str, Callable[[JobContext], Any]]],
        finalize_fn: Callable[[JobContext], dict[str, Any]] | None,
        initial_data: dict[str, Any] | None,
        tenant_id: str | None = None,
    ) -> None:
        self.job_id = job_id
        self.matter_id = matter_id
        self.stage = stage
        self.tenant_id = tenant_id or db.get_current_tenant_id()
        self.status = "pending"
        self.created_at = _utc_now()
        self.started_at: str | None = None
        self.ended_at: str | None = None
        self.started_mono: float | None = None
        self.ended_mono: float | None = None
        self.error: str | None = None
        self.result: dict[str, Any] | None = None
        self.retry_count = 0
        self.cancel_event = threading.Event()
        self.active_procs: set[subprocess.Popen[Any]] = set()
        self.worker_active = False
        self.worker_future: Future[None] | None = None
        self.step_specs = list(step_specs)
        self.finalize_fn = finalize_fn
        self.ctx_data: dict[str, Any] = dict(initial_data or {})
        self.steps: list[dict[str, Any]] = [
            {
                "id": sid,
                "label": label,
                "status": "pending",
                "started_at": None,
                "ended_at": None,
                "started_mono": None,
                "ended_mono": None,
                "error": None,
                "detail": "",
            }
            for sid, label, _ in step_specs
        ]

    @property
    def active_proc(self) -> subprocess.Popen[Any] | None:
        return next(iter(self.active_procs), None)

    @active_proc.setter
    def active_proc(self, proc: subprocess.Popen[Any] | None) -> None:
        self.active_procs.clear()
        if proc is not None:
            self.active_procs.add(proc)

    def to_public_dict(self) -> dict[str, Any]:
        now_mono = time.monotonic()
        if self.started_mono is not None:
            end_m = self.ended_mono if self.ended_mono is not None else now_mono
            elapsed_ms = max(0, int((end_m - self.started_mono) * 1000))
        else:
            elapsed_ms = 0

        pub_steps: list[dict[str, Any]] = []
        for st in self.steps:
            s_mono = st.get("started_mono")
            e_mono = st.get("ended_mono")
            if s_mono is not None:
                s_end = e_mono if e_mono is not None else now_mono
                s_elapsed = max(0, int((s_end - s_mono) * 1000))
            else:
                s_elapsed = 0
            pub_steps.append(
                {
                    "id": st["id"],
                    "label": st["label"],
                    "status": st["status"],
                    "started_at": st["started_at"],
                    "ended_at": st["ended_at"],
                    "elapsed_ms": s_elapsed,
                    "error": st["error"],
                    "detail": st["detail"],
                }
            )

        return {
            "job_id": self.job_id,
            "matter_id": self.matter_id,
            "stage": self.stage,
            "status": self.status,
            "canceled": self.cancel_event.is_set(),
            "retry_count": self.retry_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "elapsed_ms": elapsed_ms,
            "error": self.error,
            "steps": pub_steps,
            "result": copy.deepcopy(self.result) if self.result is not None else None,
        }


class JobRunner:
    """Thread-safe bounded in-memory job runner."""

    def __init__(self, max_jobs: int = MAX_JOBS, max_workers: int | None = None) -> None:
        self._lock = threading.RLock()
        self._jobs: "OrderedDict[str, _JobRecord]" = OrderedDict()
        self._max_jobs = max(1, int(max_jobs))
        self._max_workers = max(
            1,
            int(max_workers) if max_workers is not None else _default_max_workers(),
        )
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="fd-job",
        )
        self._shutting_down = False

    def _evict_if_needed(self) -> None:
        while len(self._jobs) >= self._max_jobs:
            evicted = False
            for jid, rec in list(self._jobs.items()):
                if rec.status in TERMINAL_STATUSES and not rec.worker_active:
                    del self._jobs[jid]
                    evicted = True
                    break
            if not evicted:
                raise JobCapacityError(
                    f"Job runner at capacity ({self._max_jobs} active jobs); retry later.",
                    code="job_runner_at_capacity",
                    http_status=429,
                )

    def start_job(
        self,
        *,
        matter_id: str | None,
        stage: str,
        steps: list[tuple[str, str, Callable[[JobContext], Any]]],
        tenant_id: str,
        finalize_fn: Callable[[JobContext], dict[str, Any]] | None = None,
        initial_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        valid_mid: str | None = None
        if matter_id is not None and str(matter_id).strip() != "":
            valid_mid = validate_matter_id(matter_id)

        resolved_tid = db.validate_tenant_id(tenant_id)
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        rec = _JobRecord(
            job_id=job_id,
            matter_id=valid_mid,
            stage=str(stage),
            step_specs=steps,
            finalize_fn=finalize_fn,
            initial_data=initial_data,
            tenant_id=resolved_tid,
        )
        with self._lock:
            if self._shutting_down:
                raise JobCapacityError(
                    "Job runner is shutting down and cannot accept new jobs.",
                    code="job_runner_shutting_down",
                    http_status=503,
                )
            self._evict_if_needed()
            rec.worker_active = True
            self._jobs[job_id] = rec
            try:
                rec.worker_future = self._executor.submit(self._run_job, job_id, 0)
            except RuntimeError as exc:
                rec.worker_active = False
                self._jobs.pop(job_id, None)
                raise JobCapacityError(
                    "Job runner is shutting down and cannot accept new jobs.",
                    code="job_runner_shutting_down",
                    http_status=503,
                ) from exc
            snapshot = rec.to_public_dict()
        return snapshot

    def _is_job_canceled(self, job_id: str) -> bool:
        with self._lock:
            rec = self._jobs.get(job_id)
            return bool(rec and rec.cancel_event.is_set())

    def _set_active_process(self, job_id: str, proc: subprocess.Popen[Any]) -> None:
        should_terminate = False
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            if rec.cancel_event.is_set():
                should_terminate = True
            else:
                rec.active_procs.add(proc)
        if should_terminate:
            _terminate_proc(proc)

    def _clear_active_process(self, job_id: str, proc: subprocess.Popen[Any] | None) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            if proc is None:
                rec.active_procs.clear()
            else:
                rec.active_procs.discard(proc)

    def _set_step_detail(self, job_id: str, step_id: str, detail: str) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            for st in rec.steps:
                if st["id"] == step_id:
                    st["detail"] = str(detail or "")
                    break

    def _run_job(self, job_id: str, start_index: int) -> None:
        try:
            with self._lock:
                rec = self._jobs.get(job_id)
                if rec is None:
                    return
                tenant_id = rec.tenant_id
            with db.tenant_scope(tenant_id):
                self._run_job_scoped(job_id, start_index)
        finally:
            with self._lock:
                rec = self._jobs.get(job_id)
                if rec is not None:
                    rec.worker_active = False
                    rec.worker_future = None

    def _run_job_scoped(self, job_id: str, start_index: int) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            if rec.cancel_event.is_set():
                self._mark_canceled_locked(rec)
                return
            rec.status = "running"
            if rec.started_at is None:
                rec.started_at = _utc_now()
            if rec.started_mono is None:
                rec.started_mono = time.monotonic()
            rec.ended_at = None
            rec.ended_mono = None
            rec.error = None
            ctx = JobContext(self, job_id, rec.matter_id, rec.ctx_data)

        for idx in range(start_index, len(rec.step_specs)):
            step_id, _label, step_fn = rec.step_specs[idx]
            with self._lock:
                if rec.cancel_event.is_set():
                    self._mark_canceled_locked(rec)
                    return
                st = rec.steps[idx]
                st["status"] = "running"
                st["started_at"] = _utc_now()
                st["started_mono"] = time.monotonic()
                st["ended_at"] = None
                st["ended_mono"] = None
                st["error"] = None

            try:
                step_out = step_fn(ctx)
                if rec.cancel_event.is_set():
                    raise JobCanceledError("Job canceled by operator.")
            except JobCanceledError as cancel_exc:
                with self._lock:
                    st = rec.steps[idx]
                    st["status"] = "canceled"
                    st["ended_at"] = _utc_now()
                    st["ended_mono"] = time.monotonic()
                    st["error"] = _sanitize_err(cancel_exc)
                    self._mark_canceled_locked(rec)
                return
            except Exception as exc:
                err_msg = _sanitize_err(exc)
                with self._lock:
                    if rec.cancel_event.is_set():
                        self._mark_canceled_locked(rec)
                        return
                    st = rec.steps[idx]
                    st["status"] = "failed"
                    st["ended_at"] = _utc_now()
                    st["ended_mono"] = time.monotonic()
                    st["error"] = err_msg
                    rec.status = "failed"
                    rec.error = f"Step '{st['label']}' failed: {err_msg}"
                    rec.ended_at = _utc_now()
                    rec.ended_mono = time.monotonic()
                    if "error_result" in rec.ctx_data and isinstance(rec.ctx_data["error_result"], dict):
                        rec.result = dict(rec.ctx_data["error_result"])
                print(f"[job-runner] Job {rec.job_id} step failed: {err_msg}", file=sys.stderr, flush=True)
                return

            with self._lock:
                st = rec.steps[idx]
                st["status"] = "succeeded"
                st["ended_at"] = _utc_now()
                st["ended_mono"] = time.monotonic()
                if isinstance(step_out, str) and step_out.strip() and not st["detail"]:
                    st["detail"] = step_out.strip()

        final_result: dict[str, Any] | None = None
        if rec.finalize_fn is not None:
            try:
                final_result = rec.finalize_fn(ctx)
            except Exception as exc:
                err_msg = _sanitize_err(exc)
                with self._lock:
                    if rec.cancel_event.is_set():
                        self._mark_canceled_locked(rec)
                        return
                    rec.status = "failed"
                    rec.error = f"Finalization failed: {err_msg}"
                    rec.ended_at = _utc_now()
                    rec.ended_mono = time.monotonic()
                print(f"[job-runner] Job {rec.job_id} finalization failed: {err_msg}", file=sys.stderr, flush=True)
                return

        with self._lock:
            if rec.cancel_event.is_set():
                self._mark_canceled_locked(rec)
                return
            rec.result = final_result if final_result is not None else dict(rec.ctx_data.get("result") or {})
            rec.status = "succeeded"
            rec.ended_at = _utc_now()
            rec.ended_mono = time.monotonic()

    def _mark_canceled_locked(self, rec: _JobRecord) -> None:
        now_iso = _utc_now()
        now_m = time.monotonic()
        for st in rec.steps:
            if st["status"] in ("pending", "running"):
                st["status"] = "canceled"
                if st["ended_at"] is None:
                    st["ended_at"] = now_iso
                if st["ended_mono"] is None:
                    st["ended_mono"] = now_m
        rec.status = "canceled"
        if not rec.error:
            rec.error = "Canceled by operator."
        if rec.ended_at is None:
            rec.ended_at = now_iso
        if rec.ended_mono is None:
            rec.ended_mono = now_m

    def get_job(
        self,
        job_id: str,
        *,
        tenant_id: str | None = None,
        allow_all_tenants: bool = False,
    ) -> dict[str, Any] | None:
        effective_tenant = _resolve_effective_tenant(tenant_id, allow_all_tenants)
        with self._lock:
            rec = self._jobs.get(str(job_id or "").strip())
            if rec is None:
                return None
            if effective_tenant is not None and rec.tenant_id != effective_tenant:
                return None
            return rec.to_public_dict()

    def list_jobs(
        self,
        *,
        matter_id: str | None = None,
        stage: str | None = None,
        limit: int = 50,
        tenant_id: str | None = None,
        allow_all_tenants: bool = False,
    ) -> list[dict[str, Any]]:
        effective_tenant = _resolve_effective_tenant(tenant_id, allow_all_tenants)
        with self._lock:
            items = list(self._jobs.values())
            items.reverse()  # newest first
            out: list[dict[str, Any]] = []
            for rec in items:
                if effective_tenant is not None and rec.tenant_id != effective_tenant:
                    continue
                if matter_id and rec.matter_id != matter_id:
                    continue
                if stage and rec.stage != stage:
                    continue
                out.append(rec.to_public_dict())
                if len(out) >= max(1, min(int(limit), self._max_jobs)):
                    break
            return out

    def active_job_count(self) -> int:
        with self._lock:
            return sum(
                1
                for rec in self._jobs.values()
                if rec.worker_active or rec.status in ("pending", "running")
            )

    def cancel_job(
        self,
        job_id: str,
        *,
        tenant_id: str | None = None,
        allow_all_tenants: bool = False,
    ) -> dict[str, Any] | None:
        effective_tenant = _resolve_effective_tenant(tenant_id, allow_all_tenants)
        procs_to_stop: list[subprocess.Popen[Any]] = []
        with self._lock:
            rec = self._jobs.get(str(job_id or "").strip())
            if rec is None:
                return None
            if effective_tenant is not None and rec.tenant_id != effective_tenant:
                return None
            if rec.status in TERMINAL_STATUSES:
                return rec.to_public_dict()
            rec.cancel_event.set()
            procs_to_stop = list(rec.active_procs)
            rec.active_procs.clear()
            if rec.worker_future is not None and rec.worker_future.cancel():
                rec.worker_active = False
                rec.worker_future = None
            self._mark_canceled_locked(rec)
            snapshot = rec.to_public_dict()
        if procs_to_stop:
            _terminate_procs(procs_to_stop)
        return snapshot

    def retry_job(
        self,
        job_id: str,
        *,
        tenant_id: str | None = None,
        allow_all_tenants: bool = False,
    ) -> tuple[dict[str, Any] | None, str | None]:
        effective_tenant = _resolve_effective_tenant(tenant_id, allow_all_tenants)
        with self._lock:
            rec = self._jobs.get(str(job_id or "").strip())
            if rec is None:
                return None, "job_not_found"
            if effective_tenant is not None and rec.tenant_id != effective_tenant:
                return None, "job_not_found"
            if self._shutting_down:
                return None, "job_runner_shutting_down"
            if rec.matter_id is not None:
                try:
                    validate_matter_id(rec.matter_id)
                except ValueError:
                    return None, "invalid_matter_id"
            if rec.worker_active or rec.status in ("pending", "running"):
                return None, "job_already_active"
            if rec.status == "succeeded":
                return None, "job_already_succeeded"

            resume_idx: int | None = None
            for idx, st in enumerate(rec.steps):
                if st["status"] in ("failed", "canceled", "pending"):
                    resume_idx = idx
                    break
            if resume_idx is None:
                resume_idx = 0

            for idx in range(resume_idx, len(rec.steps)):
                st = rec.steps[idx]
                st["status"] = "pending"
                st["started_at"] = None
                st["ended_at"] = None
                st["started_mono"] = None
                st["ended_mono"] = None
                st["error"] = None
                st["detail"] = ""

            rec.cancel_event.clear()
            rec.active_procs.clear()
            rec.status = "running"
            rec.error = None
            rec.ended_at = None
            rec.ended_mono = None
            rec.ctx_data.pop("error_result", None)
            rec.retry_count += 1
            rec.worker_active = True
            try:
                rec.worker_future = self._executor.submit(self._run_job, job_id, resume_idx)
            except RuntimeError:
                rec.worker_active = False
                rec.status = "canceled"
                return None, "job_runner_shutting_down"
            snapshot = rec.to_public_dict()
        return snapshot, None

    def shutdown(self, timeout: float = 5.0) -> None:
        """Reject new submissions, cancel active jobs, terminate subprocesses, and join workers."""
        procs_to_stop: list[subprocess.Popen[Any]] = []
        futures_to_wait: list[Future[None]] = []
        with self._lock:
            self._shutting_down = True
            executor = self._executor
            for rec in self._jobs.values():
                if rec.worker_active or rec.status not in TERMINAL_STATUSES:
                    rec.cancel_event.set()
                    if rec.active_procs:
                        procs_to_stop.extend(rec.active_procs)
                        rec.active_procs.clear()
                    if rec.worker_future is not None:
                        if rec.worker_future.cancel():
                            rec.worker_active = False
                            rec.worker_future = None
                            if rec.status not in TERMINAL_STATUSES:
                                self._mark_canceled_locked(rec)
                        else:
                            futures_to_wait.append(rec.worker_future)

        if procs_to_stop:
            _terminate_procs(procs_to_stop)

        wait_budget = max(0.0, float(timeout))
        all_done = True
        if futures_to_wait:
            _done, not_done = wait_futures(futures_to_wait, timeout=wait_budget)
            all_done = len(not_done) == 0

        executor.shutdown(wait=all_done, cancel_futures=True)

    def reset(self) -> None:
        procs_to_stop: list[subprocess.Popen[Any]] = []
        with self._lock:
            for rec in self._jobs.values():
                rec.cancel_event.set()
                if rec.active_procs:
                    procs_to_stop.extend(rec.active_procs)
                    rec.active_procs.clear()
                if rec.worker_future is not None:
                    rec.worker_future.cancel()
            self._jobs.clear()
            if self._shutting_down:
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix="fd-job",
                )
                self._shutting_down = False
        if procs_to_stop:
            _terminate_procs(procs_to_stop)


_OTHER_JR_MOD = (
    sys.modules.get("backend.job_runner")
    if __name__ == "job_runner"
    else sys.modules.get("job_runner")
)
RUNNER: JobRunner = getattr(_OTHER_JR_MOD, "RUNNER", None) or JobRunner(max_jobs=MAX_JOBS)


def start_job(
    *,
    matter_id: str | None,
    stage: str,
    steps: list[tuple[str, str, Callable[[JobContext], Any]]],
    tenant_id: str,
    finalize_fn: Callable[[JobContext], dict[str, Any]] | None = None,
    initial_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return RUNNER.start_job(
        matter_id=matter_id,
        stage=stage,
        steps=steps,
        tenant_id=tenant_id,
        finalize_fn=finalize_fn,
        initial_data=initial_data,
    )


def get_job(
    job_id: str,
    *,
    tenant_id: str | None = None,
    allow_all_tenants: bool = False,
) -> dict[str, Any] | None:
    return RUNNER.get_job(job_id, tenant_id=tenant_id, allow_all_tenants=allow_all_tenants)


def list_jobs(
    *,
    matter_id: str | None = None,
    stage: str | None = None,
    limit: int = 50,
    tenant_id: str | None = None,
    allow_all_tenants: bool = False,
) -> list[dict[str, Any]]:
    return RUNNER.list_jobs(
        matter_id=matter_id,
        stage=stage,
        limit=limit,
        tenant_id=tenant_id,
        allow_all_tenants=allow_all_tenants,
    )


def active_job_count() -> int:
    return RUNNER.active_job_count()


def cancel_job(
    job_id: str,
    *,
    tenant_id: str | None = None,
    allow_all_tenants: bool = False,
) -> dict[str, Any] | None:
    return RUNNER.cancel_job(job_id, tenant_id=tenant_id, allow_all_tenants=allow_all_tenants)


def retry_job(
    job_id: str,
    *,
    tenant_id: str | None = None,
    allow_all_tenants: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    return RUNNER.retry_job(job_id, tenant_id=tenant_id, allow_all_tenants=allow_all_tenants)


def shutdown_job_runner(timeout: float = 5.0) -> None:
    RUNNER.shutdown(timeout=timeout)


def reset_job_runner() -> None:
    RUNNER.reset()
