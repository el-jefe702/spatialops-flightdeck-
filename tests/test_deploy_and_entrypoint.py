"""Tests for hardened deploy/server726-migrate.sh, scripts/entrypoint.sh, and Dockerfile HEALTHCHECK."""

from __future__ import annotations

import http.server
import os
import signal
import socketserver
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import List

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = REPO_ROOT / "deploy" / "server726-migrate.sh"
ENTRYPOINT_SCRIPT = REPO_ROOT / "scripts" / "entrypoint.sh"
DOCKERFILE = REPO_ROOT / "Dockerfile"


def _make_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _init_bare_repo_with_commits(tmp_path: Path, smoke_script_v1: str, smoke_script_v2: str | None = None):
    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "test@spatialops.local"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "Test Bot"], check=True)

    _make_executable(work / "scripts" / "smoke_test.py", smoke_script_v1)
    (work / "VERSION").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "v1"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", "HEAD"], check=True, capture_output=True)
    v1_sha = subprocess.check_output(["git", "-C", str(work), "rev-parse", "HEAD"], text=True).strip()

    v2_sha = None
    if smoke_script_v2 is not None:
        _make_executable(work / "scripts" / "smoke_test.py", smoke_script_v2)
        (work / "VERSION").write_text("v2\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "-m", "v2"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(work), "push", "origin", "HEAD"], check=True, capture_output=True)
        v2_sha = subprocess.check_output(["git", "-C", str(work), "rev-parse", "HEAD"], text=True).strip()

    return bare, v1_sha, v2_sha


class _HealthServer:
    def __init__(self, fail_first_n: int = 0) -> None:
        self.fail_first_n = fail_first_n
        self.requests: List[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                if len(outer.requests) <= outer.fail_first_n:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b'{"status": "starting"}')
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status": "ok"}')

            def log_message(self, format, *args):
                pass

        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._httpd.shutdown()
        self._httpd.server_close()


def test_dockerfile_healthcheck_requires_api_health_without_healthz_fallback() -> None:
    content = DOCKERFILE.read_text(encoding="utf-8")
    health_lines = [line for line in content.splitlines() if "HEALTHCHECK" in line or "/api/health" in line]
    joined = "\n".join(health_lines)
    assert "http://127.0.0.1:8080/api/health" in joined
    assert 'grep -q \'"status": "ok"\'' in joined
    assert "/healthz" not in content


def test_shell_scripts_pass_syntax_checks_and_repo_url() -> None:
    subprocess.run(["bash", "-n", str(DEPLOY_SCRIPT)], check=True)
    subprocess.run(["sh", "-n", str(ENTRYPOINT_SCRIPT)], check=True)
    deploy_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "https://github.com/el-jefe702/spatialops-flightdeck-.git" in deploy_text
    assert "RSI_INTERVAL_SECONDS" in deploy_text
    assert "7200" in deploy_text


def test_fresh_deploy_clones_and_fails_fast_without_qdrant_api_key(tmp_path: Path) -> None:
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")
    app_dir = tmp_path / "target_app"
    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(bin_dir / "docker", f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n')

    env = os.environ.copy()
    env.pop("QDRANT_API_KEY", None)
    env["FLIGHTDECK_REPO_URL"] = str(bare)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    res = subprocess.run(
        ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert (app_dir / ".git").is_dir()
    assert not (app_dir / ".env").exists()
    assert "QDRANT_API_KEY" in res.stderr
    assert not docker_log.exists()


def test_fresh_deploy_bootstraps_env_polls_health_and_runs_smoke_test(tmp_path: Path) -> None:
    smoke_marker = tmp_path / "smoke_ran.txt"
    smoke_script = (
        "#!/usr/bin/env python3\n"
        f"open({str(smoke_marker)!r}, 'w').write('ok')\n"
    )
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, smoke_script)
    app_dir = tmp_path / "target_app"
    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(bin_dir / "docker", f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n')

    secret_val = "super-secret-qdrant-key-987654"
    with _HealthServer(fail_first_n=2) as srv:
        env = os.environ.copy()
        env["QDRANT_API_KEY"] = secret_val
        env["FLIGHTDECK_REPO_URL"] = str(bare)
        env["FLIGHTDECK_PORT"] = str(srv.port)
        env["HEALTH_INTERVAL_SECONDS"] = "1"
        env["HEALTH_TIMEOUT_SECONDS"] = "15"
        env["PATH"] = f"{bin_dir}:{env['PATH']}"

        res = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
        )

    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert secret_val not in res.stdout
    assert secret_val not in res.stderr
    env_content = (app_dir / ".env").read_text(encoding="utf-8")
    assert "RSI_INTERVAL_SECONDS=7200" in env_content
    assert f"QDRANT_API_KEY={secret_val}" in env_content
    assert len(srv.requests) >= 3
    assert all(p == "/api/health" for p in srv.requests)
    assert smoke_marker.exists()


def test_repeat_deploy_preserves_env_and_backs_up_sqlite_with_wal(tmp_path: Path) -> None:
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")
    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)

    with _HealthServer(fail_first_n=0) as srv:
        original_env = (
            "# custom operator env\n"
            f"FLIGHTDECK_PORT={srv.port}\n"
            "RSI_INTERVAL_SECONDS=3600\n"
            'QDRANT_API_KEY="from-dotenv-secret-123"\n'
        )
        (app_dir / ".env").write_text(original_env, encoding="utf-8")
        data_dir = app_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "flightdeck.db").write_bytes(b"sqlite-main-bytes")
        (data_dir / "flightdeck.db-wal").write_bytes(b"sqlite-wal-bytes")
        (data_dir / "flightdeck.db-shm").write_bytes(b"sqlite-shm-bytes")

        bin_dir = tmp_path / "bin"
        _make_executable(bin_dir / "docker", "#!/usr/bin/env bash\nexit 0\n")

        env = os.environ.copy()
        env.pop("QDRANT_API_KEY", None)
        env.pop("FLIGHTDECK_PORT", None)
        env["HEALTH_INTERVAL_SECONDS"] = "1"
        env["HEALTH_TIMEOUT_SECONDS"] = "10"
        env["PATH"] = f"{bin_dir}:{env['PATH']}"

        res = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
        )

    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "from-dotenv-secret-123" not in res.stdout
    assert "from-dotenv-secret-123" not in res.stderr
    assert (app_dir / ".env").read_text(encoding="utf-8") == original_env

    backups = list((data_dir / "backups").glob("pre-deploy-*"))
    assert len(backups) == 1
    bdir = backups[0]
    assert (bdir / "flightdeck.db").read_bytes() == b"sqlite-main-bytes"
    assert (bdir / "flightdeck.db-wal").read_bytes() == b"sqlite-wal-bytes"
    assert (bdir / "flightdeck.db-shm").read_bytes() == b"sqlite-shm-bytes"


def test_smoke_test_failure_triggers_automatic_rollback(tmp_path: Path) -> None:
    bare, v1_sha, v2_sha = _init_bare_repo_with_commits(
        tmp_path,
        smoke_script_v1="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
        smoke_script_v2="#!/usr/bin/env python3\nimport sys; sys.exit(1)\n",
    )
    assert v2_sha is not None and v1_sha != v2_sha

    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(app_dir), "reset", "--hard", v1_sha], check=True, capture_output=True)

    data_dir = app_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "flightdeck.db").write_bytes(b"v1-good-db")

    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    # Mock docker: returns previous image ID & tag on inspect, mutates DB on --build to simulate failed release
    mock_docker = f"""#!/usr/bin/env bash
echo "$@" >> "{docker_log}"
if [[ "$1" == "inspect" && "$*" == *"{{.Image}}"* ]]; then
  echo "sha256:previmage123"
  exit 0
fi
if [[ "$1" == "inspect" && "$*" == *"{{.Config.Image}}"* ]]; then
  echo "spatialops-flightdeck:latest"
  exit 0
fi
if [[ "$1" == "compose" && "$*" == *"up -d --build"* ]]; then
  printf 'v2-corrupt-db' > "{data_dir}/flightdeck.db"
  printf 'stale-wal' > "{data_dir}/flightdeck.db-wal"
  exit 0
fi
exit 0
"""
    _make_executable(bin_dir / "docker", mock_docker)

    with _HealthServer(fail_first_n=0) as srv:
        (app_dir / ".env").write_text(
            f"FLIGHTDECK_PORT={srv.port}\nQDRANT_API_KEY=rollback-test-key\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.pop("QDRANT_API_KEY", None)
        env.pop("FLIGHTDECK_PORT", None)
        env["HEALTH_INTERVAL_SECONDS"] = "1"
        env["HEALTH_TIMEOUT_SECONDS"] = "10"
        env["PATH"] = f"{bin_dir}:{env['PATH']}"

        res = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
        )

    assert res.returncode != 0
    head_after = subprocess.check_output(["git", "-C", str(app_dir), "rev-parse", "HEAD"], text=True).strip()
    assert head_after == v1_sha
    assert (data_dir / "flightdeck.db").read_bytes() == b"v1-good-db"
    assert not (data_dir / "flightdeck.db-wal").exists()

    log_lines = docker_log.read_text(encoding="utf-8")
    assert "tag sha256:previmage123 spatialops-flightdeck:rollback-" in log_lines
    assert "compose up -d --no-build spatialops-flightdeck" in log_lines


def _wait_for_file(path: Path, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            txt = path.read_text(encoding="utf-8").strip()
            if txt:
                return txt
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {path}")


def _setup_stub_entrypoint_env(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    state_dir = tmp_path / "state"
    data_dir = tmp_path / "data"
    state_dir.mkdir(parents=True, exist_ok=True)

    stub_python = f"""#!/bin/sh
script="$1"
case "$script" in
  *app.py)
    echo $$ > "{state_dir}/backend.pid"
    trap 'echo TERM > "{state_dir}/backend.sig"; exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
  *recursive_self_improve.py)
    echo $$ > "{state_dir}/rsi.pid"
    trap 'echo TERM > "{state_dir}/rsi.sig"; exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
esac
"""
    stub_nginx = f"""#!/bin/sh
echo $$ > "{state_dir}/nginx.pid"
trap 'echo TERM > "{state_dir}/nginx.sig"; exit 0' TERM INT
while true; do sleep 1 & wait $!; done
"""
    _make_executable(bin_dir / "python3", stub_python)
    _make_executable(bin_dir / "nginx", stub_nginx)

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["QDRANT_API_KEY"] = "entrypoint-test-key"
    env["FLIGHTDECK_ROOT"] = str(REPO_ROOT)
    env["FLIGHTDECK_DATA_DIR"] = str(data_dir)
    env["RSI_DAEMON_ENABLED"] = "true"
    return env, state_dir


def test_entrypoint_exits_nonzero_and_stops_nginx_when_backend_dies(tmp_path: Path) -> None:
    env, state_dir = _setup_stub_entrypoint_env(tmp_path)
    proc = subprocess.Popen(
        ["sh", str(ENTRYPOINT_SCRIPT)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        backend_pid = int(_wait_for_file(state_dir / "backend.pid"))
        nginx_pid = int(_wait_for_file(state_dir / "nginx.pid"))

        # Simulate sudden backend crash
        os.kill(backend_pid, signal.SIGKILL)

        rc = proc.wait(timeout=6)
        assert rc != 0
        assert _wait_for_file(state_dir / "nginx.sig", timeout=2.0) == "TERM"
        with pytest.raises(ProcessLookupError):
            os.kill(nginx_pid, 0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_entrypoint_forwards_sigterm_cleanly_to_all_children(tmp_path: Path) -> None:
    env, state_dir = _setup_stub_entrypoint_env(tmp_path)
    proc = subprocess.Popen(
        ["sh", str(ENTRYPOINT_SCRIPT)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        backend_pid = int(_wait_for_file(state_dir / "backend.pid"))
        nginx_pid = int(_wait_for_file(state_dir / "nginx.pid"))
        rsi_pid = int(_wait_for_file(state_dir / "rsi.pid", timeout=6.0))

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=6)
        assert rc == 0

        assert _wait_for_file(state_dir / "backend.sig", timeout=2.0) == "TERM"
        assert _wait_for_file(state_dir / "nginx.sig", timeout=2.0) == "TERM"
        assert _wait_for_file(state_dir / "rsi.sig", timeout=2.0) == "TERM"

        for pid in (backend_pid, nginx_pid, rsi_pid):
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
