#!/usr/bin/env python3
"""Thread-safe bounded in-memory background job runner for SpatialOps FlightDeck.

Supports multi-step stage execution (Stages 02, 02c, 04, 05) with live step progress,
cooperative cancellation + subprocess termination, and retry-from-failed-step without
repeating already completed steps.
"""
from __future__ import annotations

import copy
import datetime as dt
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any
from collections.abc import Callable

try:
    import colab_cad_client
    import db
    from doc_helpers import validate_matter_id
except ImportError:
    from backend import colab_cad_client  # type: ignore[no-redef]
    from backend import db  # type: ignore[no-redef]
    from backend.doc_helpers import validate_matter_id  # type: ignore[no-redef]

MAX_JOBS = 100
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "canceled"})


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
        """Run a subprocess while honoring cooperative job cancellation."""
        self.check_canceled()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.register_process(proc)
        deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
        try:
            while True:
                if self.is_canceled():
                    _terminate_proc(proc)
                    raise JobCanceledError("Subprocess terminated due to job cancellation.")
                rc = proc.poll()
                if rc is not None:
                    out, err = proc.communicate()
                    return rc, out or "", err or ""
                if deadline is not None and time.monotonic() > deadline:
                    _terminate_proc(proc)
                    raise TimeoutError(f"Subprocess timed out after {timeout}s")
                time.sleep(poll_interval)
        finally:
            self.unregister_process(proc)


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
        self.active_proc: subprocess.Popen[Any] | None = None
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

    def __init__(self, max_jobs: int = MAX_JOBS) -> None:
        self._lock = threading.RLock()
        self._jobs: "OrderedDict[str, _JobRecord]" = OrderedDict()
        self._max_jobs = max(10, int(max_jobs))

    def _evict_if_needed(self) -> None:
        while len(self._jobs) >= self._max_jobs:
            evicted = False
            for jid, rec in list(self._jobs.items()):
                if rec.status in TERMINAL_STATUSES:
                    del self._jobs[jid]
                    evicted = True
                    break
            if not evicted:
                self._jobs.popitem(last=False)

    def start_job(
        self,
        *,
        matter_id: str | None,
        stage: str,
        steps: list[tuple[str, str, Callable[[JobContext], Any]]],
        finalize_fn: Callable[[JobContext], dict[str, Any]] | None = None,
        initial_data: dict[str, Any] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        valid_mid: str | None = None
        if matter_id is not None and str(matter_id).strip() != "":
            valid_mid = validate_matter_id(matter_id)

        resolved_tid = db.validate_tenant_id(tenant_id) if tenant_id is not None else db.get_current_tenant_id()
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
            self._evict_if_needed()
            self._jobs[job_id] = rec
            snapshot = rec.to_public_dict()

        worker = threading.Thread(
            target=self._run_job,
            args=(job_id, 0),
            name=f"fd-job-{job_id}",
            daemon=True,
        )
        worker.start()
        return snapshot

    def _is_job_canceled(self, job_id: str) -> bool:
        with self._lock:
            rec = self._jobs.get(job_id)
            return bool(rec and rec.cancel_event.is_set())

    def _set_active_process(self, job_id: str, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec.active_proc = proc
            if rec.cancel_event.is_set():
                _terminate_proc(proc)

    def _clear_active_process(self, job_id: str, proc: subprocess.Popen[Any] | None) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            if proc is None or rec.active_proc is proc:
                rec.active_proc = None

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
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            tenant_id = rec.tenant_id
        with db.tenant_scope(tenant_id):
            self._run_job_scoped(job_id, start_index)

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
                print(f"[job-runner] Job {rec.job_id} step failed: {err_msg}", file=sys.stderr, flush=True)
                with self._lock:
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
                print(f"[job-runner] Job {rec.job_id} finalization failed: {err_msg}", file=sys.stderr, flush=True)
                with self._lock:
                    rec.status = "failed"
                    rec.error = f"Finalization failed: {err_msg}"
                    rec.ended_at = _utc_now()
                    rec.ended_mono = time.monotonic()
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
            return sum(1 for rec in self._jobs.values() if rec.status in ("pending", "running"))

    def cancel_job(
        self,
        job_id: str,
        *,
        tenant_id: str | None = None,
        allow_all_tenants: bool = False,
    ) -> dict[str, Any] | None:
        effective_tenant = _resolve_effective_tenant(tenant_id, allow_all_tenants)
        proc_to_stop: subprocess.Popen[Any] | None = None
        with self._lock:
            rec = self._jobs.get(str(job_id or "").strip())
            if rec is None:
                return None
            if effective_tenant is not None and rec.tenant_id != effective_tenant:
                return None
            if rec.status in TERMINAL_STATUSES:
                return rec.to_public_dict()
            rec.cancel_event.set()
            proc_to_stop = rec.active_proc
            self._mark_canceled_locked(rec)
            snapshot = rec.to_public_dict()
        if proc_to_stop is not None:
            _terminate_proc(proc_to_stop)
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
            if rec.matter_id is not None:
                try:
                    validate_matter_id(rec.matter_id)
                except ValueError:
                    return None, "invalid_matter_id"
            if rec.status in ("pending", "running"):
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
            rec.active_proc = None
            rec.status = "running"
            rec.error = None
            rec.ended_at = None
            rec.ended_mono = None
            rec.ctx_data.pop("error_result", None)
            rec.retry_count += 1
            snapshot = rec.to_public_dict()

        worker = threading.Thread(
            target=self._run_job,
            args=(job_id, resume_idx),
            name=f"fd-job-retry-{job_id}",
            daemon=True,
        )
        worker.start()
        return snapshot, None

    def reset(self) -> None:
        with self._lock:
            for rec in self._jobs.values():
                rec.cancel_event.set()
                _terminate_proc(rec.active_proc)
            self._jobs.clear()


_OTHER_JR_MOD = (
    sys.modules.get("backend.job_runner")
    if __name__ == "job_runner"
    else sys.modules.get("job_runner")
)
RUNNER: JobRunner = getattr(_OTHER_JR_MOD, "RUNNER", None) or JobRunner(max_jobs=MAX_JOBS)


def start_job(**kwargs: Any) -> dict[str, Any]:
    return RUNNER.start_job(**kwargs)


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


def reset_job_runner() -> None:
    RUNNER.reset()
