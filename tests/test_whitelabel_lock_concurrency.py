"""Concurrency and lock-ordering regression tests for white-label endpoints."""
from __future__ import annotations

import ast
import base64
import io
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher  # noqa: E402
import db  # noqa: E402
import zola_runner  # noqa: E402
from backend.whitelabel import asset_generator as ag  # noqa: E402
from backend.whitelabel import engine as tb  # noqa: E402
from backend.whitelabel import routes as routes_branding  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = str(tmp_path / "state.db")
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", db_file)
    monkeypatch.setattr(db, "DB_PATH", db_file)
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tmp_path / "tenants"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_ASSETS_DIR", str(tmp_path / "assets"))
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLIGHTDECK_AUTH_MODE", "off")
    db.init_db()
    return tmp_path


def _seed_tenant_with_pages(tmp_path: Path, slug: str, page_count: int = 50) -> None:
    tb.save_tenant_brand(
        slug,
        {
            "identity": {"brand_name": f"{slug.title()} Ops"},
            "site": {"enabled": True},
        },
    )
    site_dir = tmp_path / "tenants" / slug / "site"
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "index.html").write_text(
        f"<!doctype html><html><head><title>{slug}</title></head><body><h1>Home</h1></body></html>",
        encoding="utf-8",
    )
    for i in range(page_count):
        pdir = site_dir / f"page-{i:02d}"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "index.html").write_text(
            f"<!doctype html><html><head><title>{slug} {i}</title></head>"
            f"<body><p>{'x' * 2048}</p></body></html>",
            encoding="utf-8",
        )


def test_concurrent_state_lock_read_not_stalled_during_50_page_brand_publish(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 50-page brand publish must NOT stall concurrent STATE_LOCK reads."""
    _seed_tenant_with_pages(isolated_env, "bench-publish", page_count=50)

    in_io = threading.Event()
    orig_stage = brand_publisher._stage_validated_site_tree

    def _hooked_stage(*args: Any, **kwargs: Any) -> list[str]:
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during _stage_validated_site_tree"
        in_io.set()
        return orig_stage(*args, **kwargs)

    monkeypatch.setattr(brand_publisher, "_stage_validated_site_tree", _hooked_stage)

    errors: list[BaseException] = []
    handler = _DummyHandler("/api/tenants/bench-publish/brand/publish")

    def _run_publish() -> None:
        try:
            routes_branding.handle_post_branding(handler, handler.path, {})
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=_run_publish)
    t.start()
    assert in_io.wait(timeout=5.0), "Timed out waiting for publish staging to start"

    t0 = time.perf_counter()
    with db.STATE_LOCK:
        rows = db.list_tenant_brands()
    read_ms = (time.perf_counter() - t0) * 1000.0

    t.join(timeout=15.0)
    assert not t.is_alive()
    assert not errors
    assert handler.status_code == 200
    assert len(rows) == 1
    assert read_ms < 50.0, f"Concurrent STATE_LOCK read stalled for {read_ms:.2f} ms"


def test_concurrent_state_lock_read_not_stalled_during_slow_zola_site_build(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 300 ms simulated Zola site build must NOT stall concurrent STATE_LOCK reads."""
    tb.save_tenant_brand(
        "slow-zola-co",
        {
            "identity": {"brand_name": "Slow Zola Co"},
            "site": {"enabled": True},
        },
    )

    zola_entered = threading.Event()

    def _fake_build_zola_site(out_dir: str, entity: str, **kwargs: Any) -> zola_runner.ZolaBuildResult:
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during zola_runner.build_zola_site"
        zola_entered.set()
        time.sleep(0.30)
        os.makedirs(out_dir, exist_ok=True)
        html_bytes = b"<!doctype html><html><head><title>Slow Zola Co</title></head><body><h1>Built</h1></body></html>"
        with open(os.path.join(out_dir, "index.html"), "wb") as fh:
            fh.write(html_bytes)
        return zola_runner.ZolaBuildResult(
            zola_version=zola_runner.REQUIRED_ZOLA_VERSION,
            entity=entity,
            exit_code=0,
            output_dir=out_dir,
            file_count=1,
            total_bytes=len(html_bytes),
            index_sha256="b" * 64,
            white_label=True,
            manifest_sha256="a" * 64,
            source_date_epoch=1700000000,
            warnings=[],
            warning_count=0,
            timestamp="2026-01-01T00:00:00Z",
        )

    monkeypatch.setattr(zola_runner, "build_zola_site", _fake_build_zola_site)

    errors: list[BaseException] = []
    handler = _DummyHandler("/api/tenants/slow-zola-co/site/build")

    def _run_build() -> None:
        try:
            routes_branding.handle_post_branding(handler, handler.path, {"publish": True})
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t = threading.Thread(target=_run_build)
    t.start()
    assert zola_entered.wait(timeout=5.0), "Timed out waiting for simulated Zola build"

    t0 = time.perf_counter()
    with db.STATE_LOCK:
        rows = db.list_tenant_brands()
    read_ms = (time.perf_counter() - t0) * 1000.0

    t.join(timeout=10.0)
    assert not t.is_alive()
    assert not errors
    assert handler.status_code == 200, (handler.status_code, handler.json_body)
    assert handler.json_body["ok"] is True
    assert len(rows) == 1
    assert read_ms < 50.0, f"Concurrent STATE_LOCK read stalled for {read_ms:.2f} ms during site build"


def test_concurrent_publishes_for_same_tenant_serialize_cleanly(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent publishes for the same tenant serialize without corrupting symlink or releases."""
    _seed_tenant_with_pages(isolated_env, "same-tenant", page_count=5)

    active = 0
    max_active = 0
    counter_lock = threading.Lock()
    orig_swap = brand_publisher._atomic_swap_symlink

    def _tracked_swap(target_dir: str, release_dir: str) -> None:
        nonlocal active, max_active
        with counter_lock:
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.08)
            orig_swap(target_dir, release_dir)
        finally:
            with counter_lock:
                active -= 1

    monkeypatch.setattr(brand_publisher, "_atomic_swap_symlink", _tracked_swap)

    handlers = [
        _DummyHandler("/api/tenants/same-tenant/brand/publish"),
        _DummyHandler("/api/tenants/same-tenant/brand/publish"),
    ]
    errors: list[BaseException] = []

    def _worker(h: _DummyHandler) -> None:
        try:
            routes_branding.handle_post_branding(h, h.path, {})
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(h,)) for h in handlers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert not errors
    assert all(h.status_code == 200 for h in handlers)
    assert max_active == 1, f"Expected same-tenant publishes to serialize, observed overlap={max_active}"

    target_link = isolated_env / "tenants" / "same-tenant"
    assert target_link.is_symlink()
    assert (target_link / "brand.css").is_file()
    assert (target_link / "brand.json").is_file()

    tenant_releases = isolated_env / "tenants" / ".releases" / "same-tenant"
    remaining = [p.name for p in tenant_releases.iterdir() if p.name.startswith("same-tenant-")]
    assert len(remaining) == 1, f"Expected 1 active release after pruning, got {remaining}"


def test_concurrent_publishes_for_different_tenants_overlap_in_parallel(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent publishes for different tenants overlap in execution and do not block STATE_LOCK."""
    _seed_tenant_with_pages(isolated_env, "alpha-co", page_count=3)
    _seed_tenant_with_pages(isolated_env, "beta-co", page_count=3)

    barrier = threading.Barrier(2, timeout=5.0)
    both_entered = threading.Event()
    entered_count = 0
    count_lock = threading.Lock()
    orig_stage = brand_publisher._stage_validated_site_tree

    def _barrier_stage(*args: Any, **kwargs: Any) -> list[str]:
        nonlocal entered_count
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during cross-tenant publish"
        with count_lock:
            entered_count += 1
            if entered_count == 2:
                both_entered.set()
        barrier.wait()
        return orig_stage(*args, **kwargs)

    monkeypatch.setattr(brand_publisher, "_stage_validated_site_tree", _barrier_stage)

    h_alpha = _DummyHandler("/api/tenants/alpha-co/brand/publish")
    h_beta = _DummyHandler("/api/tenants/beta-co/brand/publish")
    errors: list[BaseException] = []

    def _worker(h: _DummyHandler) -> None:
        try:
            routes_branding.handle_post_branding(h, h.path, {})
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=_worker, args=(h_alpha,))
    t2 = threading.Thread(target=_worker, args=(h_beta,))
    t1.start()
    t2.start()

    assert both_entered.wait(timeout=5.0), "Different-tenant publishes did not overlap in parallel"
    t0 = time.perf_counter()
    with db.STATE_LOCK:
        rows = db.list_tenant_brands()
    read_ms = (time.perf_counter() - t0) * 1000.0

    t1.join(timeout=10.0)
    t2.join(timeout=10.0)
    assert not t1.is_alive() and not t2.is_alive()
    assert not errors
    assert h_alpha.status_code == 200
    assert h_beta.status_code == 200
    assert len(rows) == 2
    assert read_ms < 50.0, f"STATE_LOCK read stalled ({read_ms:.2f} ms) during parallel publishes"


def test_readonly_and_asset_routes_keep_disk_io_outside_state_lock(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read-only status/asset/staging/export routes and asset/draft mutations do not hold STATE_LOCK on disk I/O."""
    slug = "io-check-co"
    tb.save_tenant_brand(slug, {"identity": {"brand_name": "IO Check Co"}})

    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#38BDF8"/></svg>'
    h_upload = _DummyHandler(f"/api/tenants/{slug}/assets")
    routes_branding.handle_post_branding(
        h_upload,
        h_upload.path,
        {
            "slot": "mark",
            "filename": "mark.svg",
            "content_type": "image/svg+xml",
            "content_base64": base64.b64encode(svg.encode("utf-8")).decode("ascii"),
        },
    )
    assert h_upload.status_code == 200

    # Verify get_tenant_publish_status is invoked outside STATE_LOCK by GET /brand
    orig_status = brand_publisher.get_tenant_publish_status

    def _check_status(s: str, **kwargs: Any) -> dict[str, Any]:
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during get_tenant_publish_status"
        return orig_status(s, **kwargs)

    monkeypatch.setattr(brand_publisher, "get_tenant_publish_status", _check_status)
    h_brand = _DummyHandler(f"/api/tenants/{slug}/brand")
    routes_branding.handle_get_branding(h_brand, h_brand.path, {})
    assert h_brand.status_code == 200

    # Verify resolve_tenant_asset runs outside STATE_LOCK
    orig_resolve = tb.resolve_tenant_asset

    def _check_resolve(*args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during resolve_tenant_asset"
        return orig_resolve(*args, **kwargs)

    monkeypatch.setattr(tb, "resolve_tenant_asset", _check_resolve)
    h_asset = _DummyHandler(f"/api/tenants/{slug}/assets/mark")
    routes_branding.handle_get_branding(h_asset, h_asset.path, {})
    assert h_asset.status_code == 200

    # Verify build_export_manifest runs outside STATE_LOCK
    orig_export = tb.build_export_manifest

    def _check_export(s: str) -> dict[str, Any]:
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during build_export_manifest"
        return orig_export(s)

    monkeypatch.setattr(tb, "build_export_manifest", _check_export)
    h_export = _DummyHandler(f"/api/tenants/{slug}/brand/export")
    routes_branding.handle_get_branding(h_export, h_export.path, {})
    assert h_export.status_code == 200

    # Verify staging status runs outside STATE_LOCK
    orig_staging = ag.get_staging_status

    def _check_staging(s: str) -> dict[str, Any]:
        assert not db.STATE_LOCK.locked(), "STATE_LOCK must not be held during get_staging_status"
        return orig_staging(s)

    monkeypatch.setattr(ag, "get_staging_status", _check_staging)
    h_stage = _DummyHandler(f"/api/tenants/{slug}/generative/status")
    routes_branding.handle_get_branding(h_stage, h_stage.path, {})
    assert h_stage.status_code == 200


def test_no_state_lock_block_executes_slow_io_or_subprocess_ast_guard() -> None:
    """Static AST guard: no `with STATE_LOCK:` block in white-label/publisher modules performs slow I/O or subprocesses."""
    forbidden_calls = {
        "subprocess.run",
        "os.fsync",
        "os.walk",
        "shutil.copy",
        "shutil.copy2",
        "shutil.copytree",
        "brand_publisher.publish_tenant_brand",
        "brand_publisher.publish_tenant_site",
        "brand_publisher.get_tenant_publish_status",
        "brand_publisher.tenant_lock",
        "zola_runner.build_zola_site",
        "doc_helpers.store_matter_site_tree",
        "tb.build_and_publish_tenant_site",
        "tb.save_tenant_asset",
        "tb.remove_tenant_asset",
        "tb.resolve_tenant_asset",
        "tb.build_export_manifest",
        "ag.get_staging_status",
        "ag.resolve_staged_draft",
        "ag.set_tenant_egress_consent",
        "ag.approve_and_freeze_draft",
        "ag.reject_staged_draft",
        "tenant_lock",
    }

    def _attr_name(node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            prefix = _attr_name(node.value)
            return f"{prefix}.{node.attr}" if prefix else node.attr
        return ""

    target_files = [
        REPO_ROOT / "backend" / "whitelabel" / "routes.py",
        REPO_ROOT / "backend" / "whitelabel" / "engine.py",
        REPO_ROOT / "backend" / "whitelabel" / "asset_generator.py",
        REPO_ROOT / "backend" / "brand_publisher.py",
    ]
    violations: list[str] = []

    for fpath in target_files:
        tree = ast.parse(fpath.read_text(encoding="utf-8"), filename=str(fpath))
        for node in ast.walk(tree):
            if not isinstance(node, ast.With):
                continue
            uses_state_lock = any(
                _attr_name(item.context_expr) in {"STATE_LOCK", "db.STATE_LOCK"}
                for item in node.items
            )
            if not uses_state_lock:
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    callee = _attr_name(sub.func)
                    if callee in forbidden_calls:
                        violations.append(
                            f"{fpath.relative_to(REPO_ROOT)}:{sub.lineno} calls {callee} inside STATE_LOCK"
                        )

    assert not violations, "Forbidden slow I/O or lock-order calls inside STATE_LOCK:\n" + "\n".join(violations)


def test_prefix_sharing_tenants_publish_sequentially_and_concurrently_without_cross_pruning(
    isolated_env: Path,
) -> None:
    """Publishing 'acme' must never prune live releases of prefix-sharing 'acme-west' sequentially or concurrently."""
    tenants_dir = isolated_env / "tenants"
    slugs = ("acme", "acme-west", "acme-west-2")
    for slug in slugs:
        tb.save_tenant_brand(slug, {"identity": {"brand_name": f"{slug.title()} Ops"}})

    # Sequential publish: publish longer slug first, then shorter prefix slug.
    res_west = brand_publisher.publish_tenant_brand("acme-west", output_dir=str(tenants_dir))
    res_west_2 = brand_publisher.publish_tenant_brand("acme-west-2", output_dir=str(tenants_dir))
    res_acme = brand_publisher.publish_tenant_brand("acme", output_dir=str(tenants_dir))

    for slug, res in (("acme-west", res_west), ("acme-west-2", res_west_2), ("acme", res_acme)):
        assert res["status"] == "published"
        link = tenants_dir / slug
        assert link.is_symlink()
        resolved = link.resolve()
        assert resolved.is_dir(), f"Symlink for {slug} dangled -> {resolved}"
        assert resolved.parent == (tenants_dir / ".releases" / slug).resolve()
        assert (link / "brand.css").is_file()
        assert (link / "brand.json").is_file()

    # Concurrent reconciliation across multiple rounds with ThreadPoolExecutor workers.
    for _ in range(3):
        results = brand_publisher.publish_all_tenant_brands(
            output_dir=str(tenants_dir),
            skip_unchanged=False,
            isolate_errors=False,
            workers=4,
        )
        assert len(results) == len(slugs)
        assert all(r["status"] == "published" for r in results)

        for slug in slugs:
            link = tenants_dir / slug
            assert link.is_symlink()
            resolved = link.resolve()
            assert resolved.is_dir(), f"Symlink for {slug} dangled after concurrent publish -> {resolved}"
            assert resolved.parent == (tenants_dir / ".releases" / slug).resolve()
            assert (link / "brand.css").is_file()
            tenant_releases = tenants_dir / ".releases" / slug
            remaining = [p.name for p in tenant_releases.iterdir()]
            assert remaining == [resolved.name], (
                f"Expected only active release {resolved.name!r} in .releases/{slug}, got {remaining!r}"
            )
