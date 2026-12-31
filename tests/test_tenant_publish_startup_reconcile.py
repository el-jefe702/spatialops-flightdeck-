"""Tests for persistent tenant volume mount and idempotent startup bundle reconciliation."""
from __future__ import annotations

import fcntl
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import brand_publisher  # noqa: E402
import db  # noqa: E402
import publish_tenant_brands  # noqa: E402
import zola_runner  # noqa: E402

DOCKER_COMPOSE = REPO_ROOT / "docker-compose.yml"
ENTRYPOINT_SCRIPT = REPO_ROOT / "scripts" / "entrypoint.sh"

_SAMPLE_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf"
    b"\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _sample_tenant_config(
    display_name: str = "Acme Field Networks",
    primary: str = "#10B981",
    accent: str = "#F59E0B",
    logo_path: str = "",
) -> dict[str, str]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "MANAGED RACK & FIBER OPERATIONS",
        "issuer_line": f"{display_name} · Field Operations",
        "logo_path": logo_path,
        "primary": primary,
        "background": "#0B132B",
        "accent": accent,
        "panel": "#1C2541",
        "masthead_text": "#F8FAFC",
        "rule": primary,
        "muted": "#94A3B8",
        "text": "#0F172A",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


def _setup_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    db.reset_init_state()
    data_dir = tmp_path / "data"
    tenants_dir = tmp_path / "tenants"
    data_dir.mkdir(parents=True, exist_ok=True)
    tenants_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    monkeypatch.setenv("FLIGHTDECK_TENANT_LOGOS_DIR", str(data_dir / "tenant_logos"))
    monkeypatch.setenv("FLIGHTDECK_TENANTS_DIR", str(tenants_dir))
    db.init_db()
    return data_dir, tenants_dir


def _mock_zola_cli(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Mock Zola 0.23.6 CLI so build_and_publish_tenant_site compiles deterministically."""
    invocations: list[list[str]] = []

    def _fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        exe = Path(cmd[0]).name.lower()
        if "zola" not in exe:
            raise AssertionError(f"Unexpected subprocess call: {cmd}")
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"zola {zola_runner.REQUIRED_ZOLA_VERSION}\n", stderr=""
            )
        invocations.append(list(cmd))
        root_idx = cmd.index("--root") + 1
        out_idx = cmd.index("--output-dir") + 1
        stage_root = Path(cmd[root_idx])
        out_dir = Path(cmd[out_idx])
        out_dir.mkdir(parents=True, exist_ok=True)
        index_md = (stage_root / "content" / "_index.md").read_text(encoding="utf-8")
        (out_dir / "index.html").write_text(
            f"<!DOCTYPE html><html><body><main>{index_md}</main></body></html>",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="Done in 5ms.\n", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return invocations


def _parse_compose_sections(compose_text: str) -> tuple[list[str], set[str]]:
    """Stdlib-only parser for spatialops-flightdeck volumes and top-level volumes."""
    lines = compose_text.splitlines()
    in_services = False
    in_flightdeck = False
    in_service_volumes = False
    in_top_volumes = False
    service_volumes: list[str] = []
    top_volumes: set[str] = set()

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_services = stripped == "services:"
            in_top_volumes = stripped == "volumes:"
            in_flightdeck = False
            in_service_volumes = False
            continue
        if in_top_volumes and indent == 2 and stripped.endswith(":"):
            top_volumes.add(stripped[:-1].strip())
            continue
        if in_services:
            if indent == 2:
                in_flightdeck = stripped == "spatialops-flightdeck:"
                in_service_volumes = False
            elif in_flightdeck and indent == 4:
                in_service_volumes = stripped == "volumes:"
            elif in_service_volumes and indent >= 6 and stripped.startswith("- "):
                service_volumes.append(stripped[2:].strip().strip("\"'"))

    return service_volumes, top_volumes


def test_docker_compose_declares_and_mounts_tenants_data_volume() -> None:
    compose_text = DOCKER_COMPOSE.read_text(encoding="utf-8")
    service_volumes, top_volumes = _parse_compose_sections(compose_text)
    assert "tenants_data" in top_volumes
    assert "tenants_data:/usr/share/nginx/tenants" in service_volumes


def test_idempotent_reconciliation_skips_unchanged_and_republishes_missing_or_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    db.upsert_tenant_brand("alpha-net", _sample_tenant_config("Alpha Net", primary="#10B981"))

    # 1. Missing bundle -> published atomically
    first = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(first) == 1
    assert first[0]["subdomain_slug"] == "alpha-net"
    assert first[0]["status"] == "published"
    assert first[0]["published"] is True
    bundle_link = tenants_dir / "alpha-net"
    assert bundle_link.is_symlink()
    release_v1 = os.readlink(bundle_link)

    # 2. Unchanged bundle -> skipped without swapping release symlink
    second = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(second) == 1
    assert second[0]["subdomain_slug"] == "alpha-net"
    assert second[0]["status"] == "skipped"
    assert second[0]["skipped"] is True
    assert second[0]["published"] is True
    assert os.readlink(bundle_link) == release_v1

    # 3. Stale bundle after DB update -> atomically republished with new release symlink
    db.upsert_tenant_brand("alpha-net", _sample_tenant_config("Alpha Net", primary="#38BDF8"))
    assert brand_publisher.get_tenant_publish_status("alpha-net", output_dir=str(tenants_dir))["status"] == "stale"

    third = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(third) == 1
    assert third[0]["subdomain_slug"] == "alpha-net"
    assert third[0]["status"] == "published"
    assert os.readlink(bundle_link) != release_v1
    assert "--fd-brand-primary: #38BDF8;" in (bundle_link / "brand.css").read_text(encoding="utf-8")


def test_reconciliation_recovers_missing_zola_site_when_site_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    zola_calls = _mock_zola_cli(monkeypatch)

    db.upsert_tenant_brand(
        "beta-site",
        _sample_tenant_config("Beta Field Services", primary="#22C55E"),
        site_enabled=True,
        site_config={
            "enabled": True,
            "title": "Beta Field Services — Home",
            "description": "Managed fiber and rack dispatch",
            "index_body": "## Beta Field Services\n\nReady on startup.",
            "extra_pages": [],
        },
    )

    # Fresh empty volume: recovers both portal and Zola /site/ via build_and_publish_tenant_site()
    res1 = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(res1) == 1
    assert res1[0]["subdomain_slug"] == "beta-site"
    assert res1[0]["status"] == "published"
    assert res1[0]["site_published"] is True
    assert res1[0]["site_recovered"] is True
    assert len(zola_calls) == 1

    bundle_link = tenants_dir / "beta-site"
    assert bundle_link.is_symlink()
    assert (bundle_link / "brand.css").is_file()
    assert (bundle_link / "site" / "index.html").is_file()
    assert "Beta Field Services" in (bundle_link / "site" / "index.html").read_text(encoding="utf-8")

    # Second run: portal + /site/ already present -> skipped without invoking Zola again
    res2 = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(res2) == 1
    assert res2[0]["status"] == "skipped"
    assert res2[0]["site_published"] is True
    assert len(zola_calls) == 1

    # Simulate stale portal update while /site/ is intact -> refreshes portal and preserves /site/ without Zola rebuild
    db.upsert_tenant_brand(
        "beta-site",
        _sample_tenant_config("Beta Field Services", primary="#6366F1"),
        site_enabled=True,
        site_config={
            "enabled": True,
            "title": "Beta Field Services — Home",
            "description": "Managed fiber and rack dispatch",
            "index_body": "## Beta Field Services\n\nReady on startup.",
            "extra_pages": [],
        },
    )
    res3 = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(res3) == 1
    assert res3[0]["status"] == "published"
    assert (bundle_link / "site" / "index.html").is_file()
    assert "--fd-brand-primary: #6366F1;" in (bundle_link / "brand.css").read_text(encoding="utf-8")
    assert len(zola_calls) == 1

    # Simulate missing /site/ on an otherwise published portal -> recovers /site/ via Zola
    import shutil

    shutil.rmtree(bundle_link / "site")
    assert not (bundle_link / "site" / "index.html").exists()

    res4 = brand_publisher.publish_all_tenant_brands(output_dir=str(tenants_dir))
    assert len(res4) == 1
    assert res4[0]["status"] == "published"
    assert res4[0]["site_recovered"] is True
    assert (bundle_link / "site" / "index.html").is_file()
    assert len(zola_calls) == 2


def test_per_tenant_error_isolation_in_reconciliation_and_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)

    # Valid tenant A with real logo
    logo_a = data_dir / "tenant_logos" / "alpha-good" / "mark.png"
    logo_a.parent.mkdir(parents=True, exist_ok=True)
    logo_a.write_bytes(_SAMPLE_PNG_BYTES)
    db.upsert_tenant_brand("alpha-good", _sample_tenant_config("Alpha Good", logo_path="mark.png"))

    # Broken tenant B referencing a missing logo file
    db.upsert_tenant_brand("beta-broken", _sample_tenant_config("Beta Broken", logo_path="missing-logo.png"))

    # Valid tenant C (sorted after broken tenant B)
    db.upsert_tenant_brand("gamma-good", _sample_tenant_config("Gamma Good", primary="#0EA5E9"))

    rc = publish_tenant_brands.main(["--output-dir", str(tenants_dir)])
    assert rc == 0

    captured = capsys.readouterr()
    assert "beta-broken" in captured.err
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["subdomain_slug"] == "beta-broken"
    assert payload["errors"][0]["status"] == "error"

    by_slug = {item["subdomain_slug"]: item for item in payload["published"]}
    assert by_slug["alpha-good"]["status"] == "published"
    assert by_slug["beta-broken"]["status"] == "error"
    assert by_slug["gamma-good"]["status"] == "published"

    # Healthy tenants are published; broken tenant has no bundle (fail-closed Nginx 404)
    assert (tenants_dir / "alpha-good" / "brand.css").is_file()
    assert (tenants_dir / "gamma-good" / "brand.css").is_file()
    assert not (tenants_dir / "beta-broken").exists()

    # --strict returns non-zero when any tenant fails
    rc_strict = publish_tenant_brands.main(["--output-dir", str(tenants_dir), "--strict"])
    assert rc_strict == 1


def _make_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _wait_for_file(path: Path, timeout: float = 4.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {path}")


def test_parallel_reconciliation_concurrency_and_error_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)

    logo_a = data_dir / "tenant_logos" / "alpha-conc" / "mark.png"
    logo_a.parent.mkdir(parents=True, exist_ok=True)
    logo_a.write_bytes(_SAMPLE_PNG_BYTES)

    db.upsert_tenant_brand("alpha-conc", _sample_tenant_config("Alpha Conc", primary="#10B981", logo_path="mark.png"))
    db.upsert_tenant_brand("beta-broken-logo", _sample_tenant_config("Beta Broken", logo_path="missing.png"))
    db.upsert_tenant_brand("delta-conc", _sample_tenant_config("Delta Conc", primary="#38BDF8"))
    db.upsert_tenant_brand("epsilon-conc", _sample_tenant_config("Epsilon Conc", primary="#F59E0B"))
    db.upsert_tenant_brand("gamma-conc", _sample_tenant_config("Gamma Conc", primary="#A855F7"))

    active_lock = threading.Lock()
    active_count = 0
    max_active = 0
    barrier = threading.Barrier(2, timeout=3.0)
    orig_render_css = brand_publisher.render_tenant_brand_css

    def _tracking_render_css(slug: str, brand: dict[str, str], logo_url: str = "") -> str:
        nonlocal active_count, max_active
        acquired = db.STATE_LOCK.acquire(timeout=1.0)
        assert acquired, "STATE_LOCK must not be held by current thread during brand rendering"
        db.STATE_LOCK.release()
        with active_lock:
            active_count += 1
            if active_count > max_active:
                max_active = active_count
        try:
            if slug in {"alpha-conc", "delta-conc"}:
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
            return orig_render_css(slug, brand, logo_url=logo_url)
        finally:
            with active_lock:
                active_count -= 1

    monkeypatch.setattr(brand_publisher, "render_tenant_brand_css", _tracking_render_css)

    results = brand_publisher.publish_all_tenant_brands(
        output_dir=str(tenants_dir),
        workers=4,
    )

    assert [r["subdomain_slug"] for r in results] == [
        "alpha-conc",
        "beta-broken-logo",
        "delta-conc",
        "epsilon-conc",
        "gamma-conc",
    ]
    assert max_active >= 2, f"Expected concurrent execution across workers, saw max_active={max_active}"

    by_slug = {r["subdomain_slug"]: r for r in results}
    assert by_slug["beta-broken-logo"]["status"] == "error"
    assert by_slug["beta-broken-logo"]["published"] is False
    assert not (tenants_dir / "beta-broken-logo").exists()

    for healthy in ("alpha-conc", "delta-conc", "epsilon-conc", "gamma-conc"):
        assert by_slug[healthy]["status"] == "published"
        assert by_slug[healthy]["published"] is True
        link = tenants_dir / healthy
        assert link.is_symlink()
        assert (link / "brand.css").is_file()
        assert (link / "brand.json").is_file()
        assert (link / "index.html").is_file()


def test_warm_skip_parity_and_zero_n_plus_one_db_queries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    slugs = ("alpha-warm", "beta-warm", "delta-warm", "gamma-warm")
    for idx, slug in enumerate(slugs):
        db.upsert_tenant_brand(
            slug,
            _sample_tenant_config(f"Tenant {idx}", primary=f"#10B9{idx}1"),
        )

    get_brand_calls = 0
    orig_get_tenant_brand = db.get_tenant_brand

    def _counting_get_tenant_brand(*args: Any, **kwargs: Any) -> Any:
        nonlocal get_brand_calls
        get_brand_calls += 1
        return orig_get_tenant_brand(*args, **kwargs)

    template_load_calls = 0
    orig_load_templates = brand_publisher._load_page_templates

    def _counting_load_templates(*args: Any, **kwargs: Any) -> dict[str, str]:
        nonlocal template_load_calls
        template_load_calls += 1
        return orig_load_templates(*args, **kwargs)

    monkeypatch.setattr(db, "get_tenant_brand", _counting_get_tenant_brand)
    monkeypatch.setattr(brand_publisher, "_load_page_templates", _counting_load_templates)

    # Cold portal-only batch: 1 locked db.get_tenant_brand re-read per tenant and 1 batch template load
    first = brand_publisher.publish_all_tenant_brands(
        output_dir=str(tenants_dir),
        workers=4,
    )
    assert len(first) == len(slugs)
    assert all(item["status"] == "published" for item in first)
    assert get_brand_calls == len(slugs)
    assert template_load_calls == 1

    releases_before = {slug: os.readlink(tenants_dir / slug) for slug in slugs}

    # Warm skip batch: all unchanged bundles skipped without swapping symlinks,
    # 1 locked db.get_tenant_brand re-read per tenant
    second = brand_publisher.publish_all_tenant_brands(
        output_dir=str(tenants_dir),
        workers=4,
    )
    assert len(second) == len(slugs)
    assert all(
        item["status"] == "skipped" and item["skipped"] is True and item["published"] is True
        for item in second
    )
    assert get_brand_calls == 2 * len(slugs)
    for slug in slugs:
        assert os.readlink(tenants_dir / slug) == releases_before[slug]


def test_entrypoint_starts_backend_and_nginx_nonblocking_and_clean_sigterm_shutdown(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    state_dir = tmp_path / "state"
    data_dir = tmp_path / "data"
    tenants_dir = tmp_path / "tenants_mount"
    state_dir.mkdir(parents=True, exist_ok=True)
    order_log = state_dir / "startup_order.log"

    stub_python = f"""#!/bin/sh
script="$1"
case "$script" in
  *publish_tenant_brands.py)
    echo $$ > "{state_dir}/reconcile.pid"
    echo "reconcile_start:$*" >> "{order_log}"
    trap 'echo "reconcile_term" >> "{order_log}"; exit 0' TERM INT
    sleep 5 &
    wait $!
    echo "reconcile_done" >> "{order_log}"
    exit 0
    ;;
  *app.py)
    echo "backend" >> "{order_log}"
    echo $$ > "{state_dir}/backend.pid"
    trap 'exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
  *recursive_self_improve.py)
    trap 'exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
esac
"""
    stub_nginx = f"""#!/bin/sh
echo "nginx" >> "{order_log}"
echo $$ > "{state_dir}/nginx.pid"
trap 'exit 0' TERM INT
while true; do sleep 1 & wait $!; done
"""
    _make_executable(bin_dir / "python3", stub_python)
    _make_executable(bin_dir / "nginx", stub_nginx)

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["QDRANT_API_KEY"] = "entrypoint-test-key"
    env["FLIGHTDECK_ROOT"] = str(REPO_ROOT)
    env["FLIGHTDECK_DATA_DIR"] = str(data_dir)
    env["FLIGHTDECK_TENANTS_DIR"] = str(tenants_dir)
    env["RSI_DAEMON_ENABLED"] = "false"

    t0 = time.monotonic()
    proc = subprocess.Popen(
        ["sh", str(ENTRYPOINT_SCRIPT)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_file(state_dir / "backend.pid", timeout=3.0)
        _wait_for_file(state_dir / "nginx.pid", timeout=3.0)
        boot_elapsed = time.monotonic() - t0
        reconcile_pid = int(_wait_for_file(state_dir / "reconcile.pid", timeout=3.0))

        # Backend and Nginx must start well before the 5s stubbed reconciler completes
        assert boot_elapsed < 3.0, f"Expected non-blocking startup (<3s), took {boot_elapsed:.2f}s"
        assert tenants_dir.is_dir()
        in_flight_lines = order_log.read_text(encoding="utf-8").splitlines()
        assert "backend" in in_flight_lines
        assert "nginx" in in_flight_lines
        assert "reconcile_done" not in in_flight_lines

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=6)
        assert rc == 0

        # Background reconciler must be terminated cleanly during shutdown_children
        with pytest.raises(ProcessLookupError):
            os.kill(reconcile_pid, 0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_entrypoint_logs_warning_when_background_reconciler_exits_nonzero(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    state_dir = tmp_path / "state"
    data_dir = tmp_path / "data"
    tenants_dir = tmp_path / "tenants_mount"
    state_dir.mkdir(parents=True, exist_ok=True)
    order_log = state_dir / "startup_order.log"

    stub_python = f"""#!/bin/sh
script="$1"
case "$script" in
  *publish_tenant_brands.py)
    echo "reconcile:$*" >> "{order_log}"
    exit "${{STUB_RECONCILE_EXIT:-0}}"
    ;;
  *app.py)
    echo "backend" >> "{order_log}"
    echo $$ > "{state_dir}/backend.pid"
    trap 'exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
  *recursive_self_improve.py)
    trap 'exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
esac
"""
    stub_nginx = f"""#!/bin/sh
echo "nginx" >> "{order_log}"
echo $$ > "{state_dir}/nginx.pid"
trap 'exit 0' TERM INT
while true; do sleep 1 & wait $!; done
"""
    _make_executable(bin_dir / "python3", stub_python)
    _make_executable(bin_dir / "nginx", stub_nginx)

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["QDRANT_API_KEY"] = "entrypoint-test-key"
    env["FLIGHTDECK_ROOT"] = str(REPO_ROOT)
    env["FLIGHTDECK_DATA_DIR"] = str(data_dir)
    env["FLIGHTDECK_TENANTS_DIR"] = str(tenants_dir)
    env["RSI_DAEMON_ENABLED"] = "false"
    # Even if background reconciliation exits non-zero, entrypoint must still launch backend & nginx and warn
    env["STUB_RECONCILE_EXIT"] = "1"

    proc = subprocess.Popen(
        ["sh", str(ENTRYPOINT_SCRIPT)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_file(state_dir / "backend.pid")
        _wait_for_file(state_dir / "nginx.pid")
        assert tenants_dir.is_dir()
        # Allow the supervision loop one tick or shutdown_children to reap the exited reconciler
        time.sleep(0.2)

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=6)
        assert rc == 0

        lines = order_log.read_text(encoding="utf-8").splitlines()
        assert any(line.startswith("reconcile:") and str(tenants_dir) in line for line in lines)
        assert "backend" in lines
        assert "nginx" in lines
        stderr = proc.stderr.read() if proc.stderr else ""
        assert "tenant bundle reconciliation exited non-zero" in stderr
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def _probe_flock_from_subprocess(lock_path: Path) -> str:
    """Attempt a non-blocking exclusive flock on lock_path from a child OS process."""
    probe_code = (
        "import fcntl, sys\n"
        "fh = open(sys.argv[1], 'a+b')\n"
        "try:\n"
        "    try:\n"
        "        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "    except BlockingIOError:\n"
        "        print('LOCKED')\n"
        "        raise SystemExit(0)\n"
        "    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)\n"
        "    print('ACQUIRED')\n"
        "finally:\n"
        "    fh.close()\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe_code, str(lock_path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return completed.stdout.strip()


def test_tenant_lock_cross_process_exclusion_reentrancy_and_lockfile_location(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    lock_path = tenants_dir / ".locks" / "alpha-lock.lock"
    other_lock_path = tenants_dir / ".locks" / "beta-lock.lock"

    with brand_publisher.tenant_lock("alpha-lock", output_dir=str(tenants_dir)) as outer_slug:
        assert outer_slug == "alpha-lock"
        # Lockfile lives under .locks/ and never as a public tenant directory
        assert lock_path.is_file()
        assert not (tenants_dir / "alpha-lock.lock").exists()
        assert not (tenants_dir / "alpha-lock").exists()

        # Re-entrant acquisition in the same thread must not self-deadlock
        with brand_publisher.tenant_lock("alpha-lock", output_dir=str(tenants_dir)) as inner_slug:
            assert inner_slug == "alpha-lock"
            assert _probe_flock_from_subprocess(lock_path) == "LOCKED"

        # Exiting the inner re-entrant block must keep the outer cross-process lock held
        assert _probe_flock_from_subprocess(lock_path) == "LOCKED"

        # Different tenant slugs can lock in parallel from another OS process
        assert _probe_flock_from_subprocess(other_lock_path) == "ACQUIRED"

    # Exiting the outermost block releases both fcntl.flock and threading.Lock
    assert _probe_flock_from_subprocess(lock_path) == "ACQUIRED"
    # Verify non-blocking flock succeeds in-process too
    with open(lock_path, "a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_reconciliation_skips_deleted_tenant_cleanly_after_acquiring_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    db.upsert_tenant_brand("alpha-keep", _sample_tenant_config("Alpha Keep", primary="#10B981"))
    db.upsert_tenant_brand("beta-deleted", _sample_tenant_config("Beta Deleted", primary="#F59E0B"))

    orig_list = db.list_tenant_brands

    def _list_then_delete(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        rows = orig_list(*args, **kwargs)
        # Simulate another process deleting beta-deleted after the initial list snapshot
        db.delete_tenant_brand("beta-deleted")
        return rows

    monkeypatch.setattr(db, "list_tenant_brands", _list_then_delete)

    results = brand_publisher.publish_all_tenant_brands(
        output_dir=str(tenants_dir),
        workers=2,
        isolate_errors=False,
    )
    by_slug = {item["subdomain_slug"]: item for item in results}

    assert by_slug["alpha-keep"]["status"] == "published"
    assert by_slug["alpha-keep"]["published"] is True
    assert (tenants_dir / "alpha-keep" / "brand.css").is_file()

    assert by_slug["beta-deleted"]["status"] == "skipped"
    assert by_slug["beta-deleted"]["skipped"] is True
    assert by_slug["beta-deleted"]["published"] is False
    assert not (tenants_dir / "beta-deleted").exists()


def test_multiprocess_reconciliation_does_not_roll_back_concurrent_brand_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    slug = "race-brand"
    db.upsert_tenant_brand(slug, _sample_tenant_config("V1 Startup Brand", primary="#10B981"))
    brand_publisher.publish_tenant_brand(slug, output_dir=str(tenants_dir))

    snapshot_marker = tmp_path / "child_snapshot_ready.txt"
    child_script = tmp_path / "run_reconcile_child.py"
    child_script.write_text(
        "\n".join(
            [
                "import sys",
                "from pathlib import Path",
                f"repo_root = Path({str(REPO_ROOT)!r})",
                "for p in (repo_root, repo_root / 'backend', repo_root / 'scripts'):",
                "    if str(p) not in sys.path:",
                "        sys.path.insert(0, str(p))",
                "import db",
                "import publish_tenant_brands",
                "orig_list = db.list_tenant_brands",
                "def _wrapped_list(*args, **kwargs):",
                "    rows = orig_list(*args, **kwargs)",
                f"    Path({str(snapshot_marker)!r}).write_text('ready', encoding='utf-8')",
                "    return rows",
                "db.list_tenant_brands = _wrapped_list",
                f"raise SystemExit(publish_tenant_brands.main(['--output-dir', {str(tenants_dir)!r}, '--workers', '1']))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["FLIGHTDECK_DATA_DIR"] = str(data_dir)
    env["FLIGHTDECK_DB_PATH"] = str(data_dir / "flightdeck.db")
    env["FLIGHTDECK_TENANTS_DIR"] = str(tenants_dir)
    env["FLIGHTDECK_TENANT_LOGOS_DIR"] = str(data_dir / "tenant_logos")

    # Hold the cross-process tenant lock while the child startup reconciler snapshots v1
    with brand_publisher.tenant_lock(slug, output_dir=str(tenants_dir)):
        child = subprocess.Popen(
            [sys.executable, str(child_script)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            # Wait until child has captured the stale v1 snapshot from db.list_tenant_brands()
            # and is now blocked waiting for the cross-process fcntl.flock.
            assert _wait_for_file(snapshot_marker, timeout=8.0) == "ready"
            time.sleep(0.15)
            assert child.poll() is None, "Child reconciler should block on cross-process tenant_lock"

            # Perform live v2 brand update and publish while holding the lock
            db.upsert_tenant_brand(slug, _sample_tenant_config("V2 Live Brand", primary="#EF4444"))
            pub_v2 = brand_publisher.publish_tenant_brand(slug, output_dir=str(tenants_dir))
            assert pub_v2["status"] == "published"
        except Exception:
            child.kill()
            child.wait(timeout=5)
            raise

    # Lock released: child acquires lock, re-reads fresh v2 row, and skips overwriting
    stdout, stderr = child.communicate(timeout=15)
    assert child.returncode == 0, f"Child failed (rc={child.returncode}): {stderr}"
    payload = json.loads(stdout)
    assert payload["ok"] is True
    assert len(payload["published"]) == 1
    assert payload["published"][0]["subdomain_slug"] == slug
    assert payload["published"][0]["status"] == "skipped"

    bundle_link = tenants_dir / slug
    assert bundle_link.is_symlink()
    assert bundle_link.resolve().is_dir()
    css_text = (bundle_link / "brand.css").read_text(encoding="utf-8")
    meta = json.loads((bundle_link / "brand.json").read_text(encoding="utf-8"))
    assert "--fd-brand-primary: #EF4444;" in css_text
    assert meta["display_name"] == "V2 Live Brand"


def test_multiprocess_concurrent_publishes_never_prune_active_release_or_dangle_symlink(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir, tenants_dir = _setup_isolated_env(monkeypatch, tmp_path)
    slug = "prune-race"
    db.upsert_tenant_brand(slug, _sample_tenant_config("Prune Race Init", primary="#10B981"))
    brand_publisher.publish_tenant_brand(slug, output_dir=str(tenants_dir))

    worker_script = tmp_path / "publish_worker_child.py"
    worker_script.write_text(
        "\n".join(
            [
                "import sys",
                "from pathlib import Path",
                f"repo_root = Path({str(REPO_ROOT)!r})",
                "for p in (repo_root, repo_root / 'backend', repo_root / 'scripts'):",
                "    if str(p) not in sys.path:",
                "        sys.path.insert(0, str(p))",
                "import brand_publisher",
                "import db",
                "worker_id = int(sys.argv[1])",
                "iterations = int(sys.argv[2])",
                "slug = sys.argv[3]",
                "out_dir = sys.argv[4]",
                "palette = ['#10B981', '#38BDF8', '#F59E0B', '#EF4444', '#A855F7', '#EC4899']",
                "for i in range(iterations):",
                "    color = palette[(worker_id + i) % len(palette)]",
                "    cfg = {",
                "        'entity': 'it_whitelabel',",
                "        'display_name': f'Worker {worker_id} Iter {i}',",
                "        'tagline': 'MANAGED RACK & FIBER OPERATIONS',",
                "        'issuer_line': f'Worker {worker_id} · Field Operations',",
                "        'logo_path': '',",
                "        'primary': color,",
                "        'background': '#0B132B',",
                "        'accent': '#F59E0B',",
                "        'panel': '#1C2541',",
                "        'masthead_text': '#F8FAFC',",
                "        'rule': color,",
                "        'muted': '#94A3B8',",
                "        'text': '#0F172A',",
                "        'font_heading': 'Inter',",
                "        'font_body': 'Inter',",
                "        'font_mono': 'JetBrains Mono',",
                "        'font_caption': 'Inter',",
                "    }",
                "    with brand_publisher.tenant_lock(slug, output_dir=out_dir):",
                "        with db.STATE_LOCK:",
                "            db.upsert_tenant_brand(slug, cfg)",
                "        if worker_id == 0 and i % 2 == 0:",
                "            res = brand_publisher.publish_all_tenant_brands(",
                "                output_dir=out_dir, skip_unchanged=False, isolate_errors=False, workers=1",
                "            )",
                "            assert res and res[0]['status'] == 'published'",
                "        else:",
                "            res = brand_publisher.publish_tenant_brand(slug, output_dir=out_dir)",
                "            assert res['status'] == 'published'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["FLIGHTDECK_DATA_DIR"] = str(data_dir)
    env["FLIGHTDECK_DB_PATH"] = str(data_dir / "flightdeck.db")
    env["FLIGHTDECK_TENANTS_DIR"] = str(tenants_dir)
    env["FLIGHTDECK_TENANT_LOGOS_DIR"] = str(data_dir / "tenant_logos")

    procs = [
        subprocess.Popen(
            [sys.executable, str(worker_script), str(wid), "6", slug, str(tenants_dir)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for wid in range(3)
    ]

    bundle_link = tenants_dir / slug
    try:
        # Continuously verify the symlink never dangles while 3 OS processes publish concurrently
        while any(p.poll() is None for p in procs):
            assert bundle_link.is_symlink(), "Tenant symlink missing during concurrent publishes"
            target = bundle_link.resolve()
            assert target.is_dir(), f"Dangling tenant symlink detected -> {target}"
            assert (bundle_link / "brand.css").is_file()
            meta = json.loads((bundle_link / "brand.json").read_text(encoding="utf-8"))
            assert meta["subdomain_slug"] == slug
            time.sleep(0.01)

        for idx, p in enumerate(procs):
            _, stderr = p.communicate(timeout=15)
            assert p.returncode == 0, f"Worker process {idx} failed (rc={p.returncode}): {stderr}"
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)

    # Final state: valid symlink pointing to the single remaining active release directory
    assert bundle_link.is_symlink()
    final_target = bundle_link.resolve()
    assert final_target.is_dir()
    assert (bundle_link / "brand.css").is_file()
    assert (bundle_link / "brand.json").is_file()

    tenant_releases = tenants_dir / ".releases" / slug
    remaining = sorted(os.listdir(tenant_releases))
    assert remaining == [final_target.name], (
        f"Expected only active release {final_target.name!r} in .releases/{slug}, found {remaining!r}"
    )


def test_prune_old_releases_cleans_legacy_flat_dirs_without_touching_siblings_or_live_targets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Legacy flat releases for slug are cleaned without deleting sibling slugs, live symlink targets, or .staging-* dirs."""
    _setup_isolated_env(monkeypatch, tmp_path)
    tenants_dir = tmp_path / "tenants"

    with db.STATE_LOCK:
        db.upsert_tenant_brand("acme", _sample_tenant_config("Acme Field Networks"))
        db.upsert_tenant_brand("acme-west", _sample_tenant_config("Acme West Operations"))

    releases_root = tenants_dir / ".releases"
    releases_root.mkdir(parents=True, exist_ok=True)

    # Legacy flat release for acme (not pointed to by any symlink) -> should be cleaned.
    stale_acme_legacy = releases_root / "acme-0123456789ab-12345-deadbeef"
    stale_acme_legacy.mkdir()
    (stale_acme_legacy / "brand.css").write_text("/* old */", encoding="utf-8")

    # Legacy flat release for acme-west pointed to by live symlink -> must NEVER be deleted.
    live_west_legacy = releases_root / "acme-west-abcdef012345-54321-cafebabe"
    live_west_legacy.mkdir()
    (live_west_legacy / "brand.css").write_text("/* west live */", encoding="utf-8")
    os.symlink(
        os.path.relpath(live_west_legacy, tenants_dir),
        tenants_dir / "acme-west",
    )

    # Non-live legacy flat release for acme-west -> must NOT be deleted when publishing acme.
    other_west_legacy = releases_root / "acme-west-fedcba987654-11111-00112233"
    other_west_legacy.mkdir()

    # Active staging dir inside .releases/acme/ -> must NOT be deleted by pruning.
    acme_staging = releases_root / "acme" / ".staging-acme-inprogress"
    acme_staging.mkdir(parents=True)

    res = brand_publisher.publish_tenant_brand("acme", output_dir=str(tenants_dir))
    assert res["status"] == "published"
    acme_link = tenants_dir / "acme"
    assert acme_link.is_symlink()
    acme_target = acme_link.resolve()
    assert acme_target.is_dir()
    assert acme_target.parent == (releases_root / "acme").resolve()

    # Stale legacy flat dir for acme is pruned; sibling & staging dirs remain untouched.
    assert not stale_acme_legacy.exists()
    assert live_west_legacy.is_dir()
    assert (tenants_dir / "acme-west").resolve() == live_west_legacy.resolve()
    assert other_west_legacy.is_dir()
    assert acme_staging.is_dir()

    # Direct check: a legacy flat dir matching acme's regex that IS a live symlink target is never deleted.
    live_acme_legacy = releases_root / "acme-aaaaaaaaaaaa-99999-bbbbbbbb"
    live_acme_legacy.mkdir()
    os.symlink(
        os.path.relpath(live_acme_legacy, tenants_dir),
        tenants_dir / "acme-live-alias",
    )
    brand_publisher._prune_old_releases(
        str(releases_root),
        "acme",
        acme_target.name,
        tenants_root=str(tenants_dir),
    )
    assert live_acme_legacy.is_dir(), "Live symlink target matching legacy regex must never be pruned"


def test_post_swap_prune_oserror_logs_warning_and_keeps_publish_intact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An OSError during post-swap _prune_old_releases logs a warning to stderr and completes the publish."""
    _setup_isolated_env(monkeypatch, tmp_path)
    tenants_dir = tmp_path / "tenants"
    with db.STATE_LOCK:
        db.upsert_tenant_brand("prune-warn", _sample_tenant_config("Prune Warn Co"))

    def _boom_prune(*args: Any, **kwargs: Any) -> None:
        raise OSError("simulated prune permission denied")

    monkeypatch.setattr(brand_publisher, "_prune_old_releases", _boom_prune)

    res = brand_publisher.publish_tenant_brand("prune-warn", output_dir=str(tenants_dir))
    assert res["status"] == "published"
    assert res["published"] is True

    captured = capsys.readouterr()
    assert "failed to prune old releases" in captured.err
    assert "simulated prune permission denied" in captured.err

    link = tenants_dir / "prune-warn"
    assert link.is_symlink()
    assert link.resolve().is_dir()
    assert (link / "brand.css").is_file()


def test_post_swap_format_mtime_exception_preserves_live_release_and_symlink(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A post-swap exception in _format_utc_mtime surfaces to caller without deleting the live release_dir."""
    _setup_isolated_env(monkeypatch, tmp_path)
    tenants_dir = tmp_path / "tenants"
    with db.STATE_LOCK:
        db.upsert_tenant_brand("post-swap-err", _sample_tenant_config("Post Swap Err Co"))

    def _boom_mtime(_path: str) -> str:
        raise RuntimeError("simulated post-swap stat failure")

    monkeypatch.setattr(brand_publisher, "_format_utc_mtime", _boom_mtime)

    with pytest.raises(RuntimeError, match="simulated post-swap stat failure"):
        brand_publisher.publish_tenant_brand("post-swap-err", output_dir=str(tenants_dir))

    link = tenants_dir / "post-swap-err"
    assert link.is_symlink(), "Live symlink must remain after post-swap exception"
    target = link.resolve()
    assert target.is_dir(), f"Live release_dir was deleted after post-swap exception -> {target}"
    assert (link / "brand.css").is_file()
    assert (link / "brand.json").is_file()


def test_pre_swap_exception_still_cleans_up_unswapped_release_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A pre-swap exception (before symlink swap succeeds) still cleans up the unswapped release_dir."""
    _setup_isolated_env(monkeypatch, tmp_path)
    tenants_dir = tmp_path / "tenants"
    with db.STATE_LOCK:
        db.upsert_tenant_brand("pre-swap-err", _sample_tenant_config("Pre Swap Err Co"))

    def _boom_swap(_target: str, _release: str) -> None:
        raise OSError("simulated atomic swap failure")

    monkeypatch.setattr(brand_publisher, "_atomic_swap_symlink", _boom_swap)

    with pytest.raises(OSError, match="simulated atomic swap failure"):
        brand_publisher.publish_tenant_brand("pre-swap-err", output_dir=str(tenants_dir))

    tenant_releases = tenants_dir / ".releases" / "pre-swap-err"
    assert tenant_releases.is_dir()
    assert list(tenant_releases.iterdir()) == [], (
        "Unswapped release_dir should be cleaned up when _atomic_swap_symlink fails"
    )
