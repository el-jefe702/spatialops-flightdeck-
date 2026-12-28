"""Tests for persistent tenant volume mount and idempotent startup bundle reconciliation."""
from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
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


def test_entrypoint_reconciles_tenants_before_nginx_and_survives_reconcile_error(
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
    # Even if reconciliation exits non-zero, entrypoint must still launch backend & nginx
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

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=6)
        assert rc == 0

        lines = order_log.read_text(encoding="utf-8").splitlines()
        assert len(lines) >= 3
        assert lines[0].startswith("reconcile:")
        assert str(tenants_dir) in lines[0]
        assert lines.index("nginx") > 0
        stderr = proc.stderr.read() if proc.stderr else ""
        assert "tenant bundle reconciliation exited non-zero" in stderr
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
