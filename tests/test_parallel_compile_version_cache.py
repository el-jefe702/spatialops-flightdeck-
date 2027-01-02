"""Unit and regression tests for Wave 14 Lane 4:
- Stat-keyed thread-safe binary version cache (Typst, Zola, letterhead)
- Parallel Commercial Print Pack batch compilation with upfront validation and tenant_scope
- Concurrent Stage 02c Typst + Zola compilation (sync & async)
- Multi-process JobRunner tracking and clean cancellation of concurrent Stage 02c subprocesses
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db
import doc_helpers
import job_runner
import print_pack
import routes_stage02c_04
import runner_utils
import typst_runner
import zola_runner


class _FakeHandler:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers: dict[str, str] = headers or {"X-Tenant-Id": "internal"}
        self.status_code = 0
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.status_code = code
        self.payload = payload


def _setup_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _seed_ready_matter(
    mid: str,
    *,
    tenant_id: str = "internal",
    entity: str = "SpatialOps",
    nickname: str = "Parallel Stage02c Matter",
    intake_summary: str = "Parallel Typst and Zola test fixture",
    spec_md: str = "# Spec\n\nAluminum enclosure with laser faceplate.",
    bom_csv: str = "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\nPlate,Fab,1,100.00,100.00\n",
) -> None:
    if tenant_id != "internal":
        db.ensure_tenant(tenant_id, display_name=f"Tenant {tenant_id}")
    db.create_matter(
        tenant_id,
        mid,
        entity=entity,
        nickname=nickname,
        intake_summary=intake_summary,
    )
    db.update_state(
        tenant_id,
        {
            "matter_id": mid,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED"},
        },
        allow_quote_approval=True,
    )
    doc_helpers.put_matter_text(mid, f"{mid}_Spec_v1.1.md", spec_md, tenant_id=tenant_id)
    doc_helpers.put_matter_text(mid, f"{mid}_BOM_Pricing_v1.1.csv", bom_csv, tenant_id=tenant_id)


def _write_fake_version_script(path: Path, output: str, exit_code: int = 0) -> Path:
    path.write_text(
        f"#!/bin/sh\necho '{output}'\nexit {exit_code}\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------------
# 1 & 2. Binary version cache (Typst + Zola)
# ---------------------------------------------------------------------------


def test_verify_typst_version_caches_and_invalidates_on_stat_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner_utils.clear_binary_version_cache()
    fake_bin = _write_fake_version_script(tmp_path / "typst", "typst 0.15.1 (test)")

    calls: list[list[str]] = []
    orig_run = subprocess.run

    def _counting_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _counting_run)

    # First call populates cache; repeated calls spawn zero extra --version probes.
    assert typst_runner.verify_typst_version(binary=str(fake_bin)) == "typst 0.15.1 (test)"
    assert typst_runner.verify_typst_version(binary=str(fake_bin)) == "typst 0.15.1 (test)"
    assert typst_runner.verify_typst_version(binary=str(fake_bin)) == "typst 0.15.1 (test)"
    assert len(calls) == 1

    # Changing st_mtime_ns invalidates cache.
    st = os.stat(fake_bin)
    os.utime(fake_bin, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert typst_runner.verify_typst_version(binary=str(fake_bin)) == "typst 0.15.1 (test)"
    assert len(calls) == 2

    # Changing st_size invalidates cache.
    fake_bin.write_text(
        "#!/bin/sh\n# extra comment to change file size\necho 'typst 0.15.1 (rebuilt)'\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    assert typst_runner.verify_typst_version(binary=str(fake_bin)) == "typst 0.15.1 (rebuilt)"
    assert len(calls) == 3


def test_verify_typst_version_never_caches_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner_utils.clear_binary_version_cache()
    fake_bin = _write_fake_version_script(tmp_path / "typst_err", "typst 0.14.0 (old)")

    probe_count = 0
    orig_run = subprocess.run

    def _counting_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal probe_count
        probe_count += 1
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _counting_run)

    # Mismatch error must never be cached.
    with pytest.raises(typst_runner.TypstVersionError):
        typst_runner.verify_typst_version(binary=str(fake_bin))
    with pytest.raises(typst_runner.TypstVersionError):
        typst_runner.verify_typst_version(binary=str(fake_bin))
    assert probe_count == 2

    # Non-zero exit must never be cached.
    _write_fake_version_script(fake_bin, "broken", exit_code=2)
    with pytest.raises(typst_runner.TypstVersionError):
        typst_runner.verify_typst_version(binary=str(fake_bin))
    with pytest.raises(typst_runner.TypstVersionError):
        typst_runner.verify_typst_version(binary=str(fake_bin))
    assert probe_count == 4

    # Missing binary must raise TypstVersionError with exit_code=127 and never cache.
    missing_bin = str(tmp_path / "nonexistent_typst")
    with pytest.raises(typst_runner.TypstVersionError) as exc_info:
        typst_runner.verify_typst_version(binary=missing_bin)
    assert exc_info.value.exit_code == 127


def test_verify_zola_version_caches_and_invalidates_on_stat_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner_utils.clear_binary_version_cache()
    monkeypatch.setenv("ZOLA_ENABLED", "true")
    fake_bin = _write_fake_version_script(
        tmp_path / "zola",
        f"zola {zola_runner.REQUIRED_ZOLA_VERSION}",
    )

    calls: list[list[str]] = []
    orig_run = subprocess.run

    def _counting_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _counting_run)

    expected_str = f"zola {zola_runner.REQUIRED_ZOLA_VERSION}"
    assert zola_runner.verify_zola_version(binary=str(fake_bin)) == expected_str
    assert zola_runner.verify_zola_version(binary=str(fake_bin)) == expected_str
    assert zola_runner.check_zola_availability(binary=str(fake_bin))["available"] is True
    assert len(calls) == 1

    # Disabling Zola via env must still fail immediately despite warm cache.
    monkeypatch.setenv("ZOLA_ENABLED", "false")
    with pytest.raises(zola_runner.ZolaUnavailableError):
        zola_runner.verify_zola_version(binary=str(fake_bin))
    monkeypatch.setenv("ZOLA_ENABLED", "true")

    # Changing st_mtime_ns invalidates cache.
    st = os.stat(fake_bin)
    os.utime(fake_bin, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert zola_runner.verify_zola_version(binary=str(fake_bin)) == expected_str
    assert len(calls) == 2

    # Changing st_size invalidates cache.
    fake_bin.write_text(
        f"#!/bin/sh\n# size bump\necho 'zola {zola_runner.REQUIRED_ZOLA_VERSION}'\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    assert zola_runner.verify_zola_version(binary=str(fake_bin)) == expected_str
    assert len(calls) == 3


def test_verify_zola_version_never_caches_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner_utils.clear_binary_version_cache()
    monkeypatch.setenv("ZOLA_ENABLED", "true")
    fake_bin = _write_fake_version_script(tmp_path / "zola_bad", "zola 0.18.0")

    probe_count = 0
    orig_run = subprocess.run

    def _counting_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal probe_count
        probe_count += 1
        return orig_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _counting_run)

    with pytest.raises(zola_runner.ZolaVersionError):
        zola_runner.verify_zola_version(binary=str(fake_bin))
    with pytest.raises(zola_runner.ZolaVersionError):
        zola_runner.verify_zola_version(binary=str(fake_bin))
    assert probe_count == 2

    missing_bin = str(tmp_path / "missing_zola")
    with pytest.raises(zola_runner.ZolaUnavailableError) as exc_info:
        zola_runner.verify_zola_version(binary=missing_bin)
    assert exc_info.value.exit_code == 127


def test_binary_version_cache_is_thread_safe(tmp_path: Path) -> None:
    runner_utils.clear_binary_version_cache()
    fake_bin = _write_fake_version_script(tmp_path / "typst_mt", "typst 0.15.1 (mt)")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: typst_runner.verify_typst_version(binary=str(fake_bin)),
                range(16),
            )
        )
    assert results == ["typst 0.15.1 (mt)"] * 16


# ---------------------------------------------------------------------------
# 3. Letterhead compile shares verify_typst_version cache
# ---------------------------------------------------------------------------


def test_letterhead_compile_shares_verify_typst_version_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # AST regression guard: routes_stage02c_04.py must not invoke raw subprocess.check_output.
    routes_src = (BACKEND_DIR / "routes_stage02c_04.py").read_text(encoding="utf-8")
    tree = ast.parse(routes_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "check_output":
            pytest.fail("routes_stage02c_04.py must not call subprocess.check_output")

    runner_utils.clear_binary_version_cache()
    _setup_db(monkeypatch, tmp_path)

    # Create a real fake 'typst' on PATH so stat-keyed cache activates.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    _write_fake_version_script(bin_dir / "typst", "typst 0.15.1 (lh-cache)")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    version_calls = 0
    compile_calls = 0

    def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal version_calls, compile_calls
        if len(cmd) >= 2 and cmd[1] == "--version":
            version_calls += 1
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (lh-cache)\n", stderr="")
        compile_calls += 1
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%letterhead-mock\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    for idx in range(2):
        h = _FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(
            h,
            "/api/templates/letterhead/compile",
            {"entity": "SpatialOps", "subject": f"Cache Test {idx}"},
        )
        assert h.status_code == 200, h.payload
        assert h.payload["status"] == "PASS"
        assert h.payload["typst_version"] == "typst 0.15.1 (lh-cache)"

    assert compile_calls == 2
    assert version_calls == 1


# ---------------------------------------------------------------------------
# 4. Parallel compile_print_pack_batch
# ---------------------------------------------------------------------------


def test_compile_print_pack_batch_runs_concurrently_propagates_tenant_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    out_dir = tmp_path / "batch_out"

    # Barrier proves all 4 items overlap concurrently; fails if execution reverts to serial.
    barrier = threading.Barrier(4, timeout=3.0)
    seen_tenants: dict[str, str] = {}
    seen_lock = threading.Lock()

    def _fake_compile(
        template_key: str,
        payload: dict[str, Any] | None,
        output_pdf: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        item_idx = int((payload or {}).get("item_idx", -1))
        with seen_lock:
            seen_tenants[f"item_{item_idx}"] = db.get_current_tenant_id()
        # All 4 workers must reach this point simultaneously.
        barrier.wait()
        # Finish in reverse order (item 3 fastest, item 0 slowest) to test deterministic ordering.
        time.sleep((3 - item_idx) * 0.02)
        return {
            "status": "PASS",
            "template_key": template_key,
            "item_idx": item_idx,
            "pdf_path": output_pdf,
            "tenant_in_worker": db.get_current_tenant_id(),
        }

    monkeypatch.setattr(print_pack, "compile_print_pack", _fake_compile)

    items = [
        {"template": "datasheet", "payload": {"item_idx": i}, "filename_prefix": f"item_{i}"}
        for i in range(4)
    ]

    t0 = time.monotonic()
    with db.tenant_scope("acme-tenant"):
        result = print_pack.compile_print_pack_batch(
            items,
            str(out_dir),
            max_workers=4,
        )
    elapsed = time.monotonic() - t0

    assert result["status"] == "PASS"
    assert result["count"] == 4
    assert [it["item_idx"] for it in result["items"]] == [0, 1, 2, 3]
    assert seen_tenants == {f"item_{i}": "acme-tenant" for i in range(4)}
    assert all(it["tenant_in_worker"] == "acme-tenant" for it in result["items"])
    # Sanity check: parallel run finished well under a serial timeout.
    assert elapsed < 2.0


def test_compile_print_pack_batch_validates_all_items_upfront(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    called = 0

    def _should_not_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called += 1
        return {"status": "PASS"}

    monkeypatch.setattr(print_pack, "compile_print_pack", _should_not_run)

    # Invalid template on the last item must fail upfront with zero compiles launched.
    with pytest.raises(ValueError, match="Unknown print-pack template"):
        print_pack.compile_print_pack_batch(
            [
                {"template": "datasheet", "payload": {}},
                {"template": "sell_sheet", "payload": {}},
                {"template": "does_not_exist", "payload": {}},
            ],
            str(tmp_path / "upfront_bad_tpl"),
        )
    assert called == 0

    # Invalid output_mode on the last item must fail upfront with zero compiles launched.
    with pytest.raises(ValueError, match="Invalid output_mode"):
        print_pack.compile_print_pack_batch(
            [
                {"template": "datasheet", "payload": {}},
                {"template": "datasheet", "output_mode": "invalid_mode", "payload": {}},
            ],
            str(tmp_path / "upfront_bad_mode"),
        )
    assert called == 0

    # Invalid matter_id on the last item must fail upfront with zero compiles launched.
    with pytest.raises(ValueError, match="invalid_matter_id"):
        print_pack.compile_print_pack_batch(
            [
                {"template": "datasheet", "payload": {}},
                {"template": "datasheet", "matter_id": "../escape", "payload": {}},
            ],
            str(tmp_path / "upfront_bad_mid"),
        )
    assert called == 0


def test_compile_print_pack_batch_caps_max_workers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    lock = threading.Lock()
    active = 0
    peak = 0

    def _fake_compile(
        template_key: str,
        payload: dict[str, Any] | None,
        output_pdf: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        nonlocal active, peak
        with lock:
            active += 1
            if active > peak:
                peak = active
        try:
            time.sleep(0.04)
            return {"status": "PASS", "template_key": template_key}
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(print_pack, "compile_print_pack", _fake_compile)

    items = [{"template": "datasheet", "payload": {"n": i}} for i in range(5)]
    res = print_pack.compile_print_pack_batch(items, str(tmp_path / "capped"), max_workers=2)
    assert res["count"] == 5
    assert peak == 2


# ---------------------------------------------------------------------------
# 5. Concurrent Stage 02c (sync & async) + HOLD/error preservation
# ---------------------------------------------------------------------------


def _mock_typst_and_zola_with_barrier(
    monkeypatch: pytest.MonkeyPatch,
    barrier: threading.Barrier,
    *,
    seen_zola_tenants: list[str] | None = None,
) -> None:
    orig_compile_typst = typst_runner.compile_typst
    orig_build_zola = zola_runner.build_zola_site

    def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).name.lower()
        if "typst" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (mock)\n", stderr="")
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%parallel-02c\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "zola" in exe:
            if len(cmd) >= 2 and cmd[1] == "--version":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=f"zola {zola_runner.REQUIRED_ZOLA_VERSION}\n", stderr=""
                )
            out_dir = Path(cmd[cmd.index("--output-dir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "index.html").write_text("<!DOCTYPE html><html><body>OK</body></html>", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="Done in 5ms.\n", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    def _fake_run_cancellable(self_ctx: Any, cmd: list[str], **kwargs: Any) -> tuple[int, str, str]:
        proc = _fake_run(cmd)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _spy_compile_typst(*args: Any, **kwargs: Any) -> typst_runner.TypstCompileResult:
        barrier.wait()
        return orig_compile_typst(*args, **kwargs)

    def _spy_build_zola(*args: Any, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        if seen_zola_tenants is not None:
            seen_zola_tenants.append(db.get_current_tenant_id())
        barrier.wait()
        return orig_build_zola(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(job_runner.JobContext, "run_subprocess_cancellable", _fake_run_cancellable)
    monkeypatch.setattr(routes_stage02c_04.typst_runner, "compile_typst", _spy_compile_typst)
    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _spy_build_zola)


def test_stage02c_sync_runs_typst_and_zola_concurrently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-201"
    _seed_ready_matter(mid)

    # Barrier(2) fails with BrokenBarrierError if Typst and Zola run sequentially.
    barrier = threading.Barrier(2, timeout=3.0)
    zola_tenants: list[str] = []
    _mock_typst_and_zola_with_barrier(monkeypatch, barrier, seen_zola_tenants=zola_tenants)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "include_static_site": True},
    )
    assert h.status_code == 200, h.payload
    assert h.payload["status"] == "PASS"
    assert h.payload["state"]["gates"]["02c"] == "PASS"
    assert h.payload["site_build"]["status"] == "PASS"
    assert zola_tenants == ["internal"]
    assert db.get_state("internal", mid)["gates"]["02c"] == "PASS"


def test_stage02c_async_runs_typst_and_zola_concurrently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-202"
    _seed_ready_matter(mid)

    barrier = threading.Barrier(2, timeout=3.0)
    zola_tenants: list[str] = []
    _mock_typst_and_zola_with_barrier(monkeypatch, barrier, seen_zola_tenants=zola_tenants)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "async": True, "include_static_site": True},
    )
    assert h.status_code == 202
    job_id = h.payload["job_id"]

    deadline = time.monotonic() + 5.0
    final_job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        cur = job_runner.get_job(job_id)
        if cur and cur["status"] in job_runner.TERMINAL_STATUSES:
            final_job = cur
            break
        time.sleep(0.02)

    assert final_job["status"] == "succeeded", final_job
    assert final_job["result"]["status"] == "PASS"
    assert final_job["result"]["state"]["gates"]["02c"] == "PASS"
    assert final_job["result"]["site_build"]["status"] == "PASS"
    assert zola_tenants == ["internal"]


def test_stage02c_preserves_hold_and_error_handling_with_parallel_enabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)

    # 1. QA failure triggers Gate 02c HOLD (422) and never launches Zola.
    mid_hold = "MAT-20261228-203"
    _seed_ready_matter(mid_hold)
    zola_started = False

    def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        nonlocal zola_started
        zola_started = True
        raise AssertionError("Zola should not run when QA scan triggers HOLD")

    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _fail_if_called)

    h_hold = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_hold,
        "/api/stage02c/compile",
        {"matter_id": mid_hold, "include_static_site": True, "require_reference_photo": True},
    )
    assert h_hold.status_code == 422
    assert h_hold.payload["status"] == "HOLD"
    assert db.get_state("internal", mid_hold)["gates"]["02c"] == "HOLD"
    assert zola_started is False

    # 2. Typst compile failure returns 500 and never promotes Gate 02c to PASS.
    mid_err = "MAT-20261228-204"
    _seed_ready_matter(mid_err)

    def _typst_boom(*args: Any, **kwargs: Any) -> Any:
        raise typst_runner.TypstCompileError("simulated typst syntax failure", exit_code=1, stderr="syntax error")

    def _zola_ok(*args: Any, **kwargs: Any) -> Any:
        raise zola_runner.ZolaUnavailableError("simulated zola unavailable", exit_code=127, stderr="missing")

    monkeypatch.setattr(routes_stage02c_04.typst_runner, "compile_typst", _typst_boom)
    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _zola_ok)

    h_err = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_err,
        "/api/stage02c/compile",
        {"matter_id": mid_err, "include_static_site": True},
    )
    assert h_err.status_code == 500
    assert h_err.payload["status"] == "ERROR"
    assert db.get_state("internal", mid_err)["gates"]["02c"] != "PASS"


# ---------------------------------------------------------------------------
# 6. Multi-process JobRunner tracking & concurrent Stage 02c cancellation
# ---------------------------------------------------------------------------


def test_job_runner_tracks_multiple_active_processes_and_cancels_all() -> None:
    runner = job_runner.JobRunner(max_jobs=4, max_workers=2)
    try:
        both_started = threading.Event()
        spawned: list[subprocess.Popen[Any]] = []
        spawn_lock = threading.Lock()

        def _step_two_procs(ctx: job_runner.JobContext) -> str:
            def _run_sleeper() -> tuple[int, str, str]:
                return ctx.run_subprocess_cancellable(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    poll_interval=0.02,
                    timeout=30.0,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_run_sleeper)
                f2 = pool.submit(_run_sleeper)
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    with runner._lock:
                        rec = runner._jobs.get(ctx.job_id)
                        if rec is not None and len(rec.active_procs) == 2:
                            with spawn_lock:
                                spawned.extend(list(rec.active_procs))
                            both_started.set()
                            break
                    time.sleep(0.02)
                f1.result()
                f2.result()
            return "done"

        snap = runner.start_job(
            matter_id="MAT-20261228-205",
            stage="02c",
            steps=[("parallel_procs", "Run Two Subprocesses", _step_two_procs)],
            tenant_id="internal",
        )
        job_id = snap["job_id"]
        assert both_started.wait(timeout=3.0), "Expected both child processes to register"

        with runner._lock:
            rec = runner._jobs[job_id]
            assert len(rec.active_procs) == 2
            assert rec.active_proc is not None  # backward-compatible property

        canceled = runner.cancel_job(job_id)
        assert canceled is not None
        assert canceled["status"] == "canceled"

        # Wait for worker to unwind and verify BOTH child processes exited cleanly.
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if all(p.poll() is not None for p in spawned):
                break
            time.sleep(0.02)

        assert len(spawned) == 2
        assert all(p.poll() is not None for p in spawned), "Orphan subprocess remained alive after cancel"
        with runner._lock:
            assert runner._jobs[job_id].active_proc is None
            assert len(runner._jobs[job_id].active_procs) == 0
    finally:
        runner.shutdown(timeout=2.0)


def test_cancel_async_stage02c_terminates_both_typst_and_zola_subprocesses(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_db(monkeypatch, tmp_path)
    mid = "MAT-20261228-206"
    _seed_ready_matter(mid)

    # Replace Typst and Zola compilers with calls that run real sleeping child processes
    # through ctx.run_subprocess_cancellable (exact production async path).
    def _long_typst(*args: Any, **kwargs: Any) -> Any:
        run_cmd = kwargs.get("run_cmd")
        assert run_cmd is not None
        run_cmd([sys.executable, "-c", "import time; time.sleep(30)"])
        raise AssertionError("Typst subprocess should have been canceled")

    def _long_zola(*args: Any, **kwargs: Any) -> Any:
        run_cmd = kwargs.get("run_cmd")
        assert run_cmd is not None
        run_cmd([sys.executable, "-c", "import time; time.sleep(30)"], env=None)
        raise AssertionError("Zola subprocess should have been canceled")

    monkeypatch.setattr(routes_stage02c_04.typst_runner, "compile_typst", _long_typst)
    monkeypatch.setattr(routes_stage02c_04.zola_runner, "build_zola_site", _long_zola)

    h = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage02c/compile",
        {"matter_id": mid, "async": True, "include_static_site": True},
    )
    assert h.status_code == 202
    job_id = h.payload["job_id"]

    # Wait until BOTH Typst and Zola child subprocesses are actively registered on the job.
    active_children: list[subprocess.Popen[Any]] = []
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with job_runner.RUNNER._lock:
            rec = job_runner.RUNNER._jobs.get(job_id)
            if rec is not None and len(rec.active_procs) == 2:
                active_children = list(rec.active_procs)
                break
        time.sleep(0.02)

    assert len(active_children) == 2, "Expected both Typst and Zola subprocesses to be active concurrently"
    assert all(p.poll() is None for p in active_children)

    canceled = job_runner.cancel_job(job_id)
    assert canceled is not None
    assert canceled["status"] == "canceled"

    # Both child processes must terminate promptly and cleanly with no orphans.
    term_deadline = time.monotonic() + 5.0
    while time.monotonic() < term_deadline:
        final_job = job_runner.get_job(job_id) or {}
        with job_runner.RUNNER._lock:
            rec_now = job_runner.RUNNER._jobs.get(job_id)
            worker_done = rec_now is None or not rec_now.worker_active
        if (
            final_job.get("status") == "canceled"
            and worker_done
            and all(p.poll() is not None for p in active_children)
        ):
            break
        time.sleep(0.02)

    assert all(p.poll() is not None for p in active_children), "Both Typst and Zola processes must be terminated"
    final_snapshot = job_runner.get_job(job_id)
    assert final_snapshot is not None
    assert final_snapshot["status"] == "canceled"
    assert db.get_state("internal", mid)["gates"]["02c"] != "PASS"
