"""Tests for hardened deploy/server726-migrate.sh, scripts/entrypoint.sh, and Dockerfile HEALTHCHECK."""

from __future__ import annotations

import http.server
import os
import re
import shutil
import signal
import socketserver
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = REPO_ROOT / "deploy" / "server726-migrate.sh"
ENTRYPOINT_SCRIPT = REPO_ROOT / "scripts" / "entrypoint.sh"
DOCKERFILE = REPO_ROOT / "Dockerfile"
DOCKER_COMPOSE = REPO_ROOT / "docker-compose.yml"

REQUIRED_DEPLOY_SECRETS = {
    "QDRANT_API_KEY": "super-secret-qdrant-key-987654",
    "POSTGRES_PASSWORD": "super-secret-pg-pass-456789",
    "FLIGHTDECK_APP_DB_PASSWORD": "super-secret-pg-app-pass-135790",
    "S3_ACCESS_KEY_ID": "super-secret-s3-key-id-112233",
    "S3_SECRET_ACCESS_KEY": "super-secret-s3-secret-445566",
    "FLIGHTDECK_API_TOKEN": "super-secret-api-token-778899",
}


def _docker_compose_available() -> bool:
    if shutil.which("docker") is None:
        return False
    res = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
    return res.returncode == 0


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
        self.requests: list[str] = []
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


def test_deploy_script_matches_docker_compose_required_secrets() -> None:
    compose_text = DOCKER_COMPOSE.read_text(encoding="utf-8")
    compose_required = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?\?", compose_text))
    assert compose_required == set(REQUIRED_DEPLOY_SECRETS) - {"FLIGHTDECK_API_TOKEN"}
    assert "CLOUDFLARE_TUNNEL_TOKEN" not in compose_required
    assert "REQUIRE_CF_ACCESS_JWT=${REQUIRE_CF_ACCESS_JWT:-true}" in compose_text
    assert "DATABASE_ADMIN_URL" not in compose_text

    deploy_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"REQUIRED_ENV_KEYS=\(([^)]*)\)", deploy_text, re.DOTALL)
    assert match is not None, "REQUIRED_ENV_KEYS array missing from deploy/server726-migrate.sh"
    deploy_required = {token.strip("\"'") for token in match.group(1).split() if token.strip()}
    assert deploy_required == compose_required | {"FLIGHTDECK_API_TOKEN"}

    pull_idx = deploy_text.index('git -C "${APP_DIR}" pull --ff-only')
    compose_up_idx = deploy_text.index('docker compose up -d --build "${SERVICE_NAME}"', pull_idx)
    between = deploy_text[pull_idx:compose_up_idx]
    assert "ensure_env" in between, "Expected ensure_env re-check after git pull and before docker compose up"
    assert 'docker compose up -d "${POSTGRES_SERVICE}"' in between
    assert "wait_for_postgres_healthy" in between
    assert "apply_postgres_schema" in between


def test_fresh_deploy_clones_and_fails_fast_without_qdrant_api_key(tmp_path: Path) -> None:
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")
    app_dir = tmp_path / "target_app"
    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(bin_dir / "docker", f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n')

    env = os.environ.copy()
    for key in REQUIRED_DEPLOY_SECRETS:
        env.pop(key, None)
    env.pop("CLOUDFLARE_TUNNEL_TOKEN", None)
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
    for key in REQUIRED_DEPLOY_SECRETS:
        assert key in res.stderr
    assert not docker_log.exists()


def test_fresh_deploy_fails_fast_listing_all_missing_partial_secrets(tmp_path: Path) -> None:
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")
    app_dir = tmp_path / "target_app"
    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(bin_dir / "docker", f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n')

    provided_secret = REQUIRED_DEPLOY_SECRETS["QDRANT_API_KEY"]
    env = os.environ.copy()
    for key in REQUIRED_DEPLOY_SECRETS:
        env.pop(key, None)
    env["QDRANT_API_KEY"] = provided_secret
    env["FLIGHTDECK_REPO_URL"] = str(bare)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    res = subprocess.run(
        ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert not (app_dir / ".env").exists()
    for missing_key in (
        "POSTGRES_PASSWORD",
        "FLIGHTDECK_APP_DB_PASSWORD",
        "S3_ACCESS_KEY_ID",
        "S3_SECRET_ACCESS_KEY",
        "FLIGHTDECK_API_TOKEN",
    ):
        assert missing_key in res.stderr
    assert provided_secret not in res.stdout
    assert provided_secret not in res.stderr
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

    with _HealthServer(fail_first_n=2) as srv:
        env = os.environ.copy()
        env.update(REQUIRED_DEPLOY_SECRETS)
        env.pop("CLOUDFLARE_TUNNEL_TOKEN", None)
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
    for secret_val in REQUIRED_DEPLOY_SECRETS.values():
        assert secret_val not in res.stdout
        assert secret_val not in res.stderr

    env_path = app_dir / ".env"
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    env_content = env_path.read_text(encoding="utf-8")
    assert "RSI_INTERVAL_SECONDS=7200" in env_content
    for key, secret_val in REQUIRED_DEPLOY_SECRETS.items():
        assert f"{key}={secret_val}" in env_content
    assert len(srv.requests) >= 3
    assert all(p == "/api/health" for p in srv.requests)
    assert smoke_marker.exists()

    if _docker_compose_available():
        clean_env = os.environ.copy()
        for key in REQUIRED_DEPLOY_SECRETS:
            clean_env.pop(key, None)
        clean_env.pop("CLOUDFLARE_TUNNEL_TOKEN", None)
        compose_res = subprocess.run(
            ["docker", "compose", "-f", str(DOCKER_COMPOSE), "--env-file", str(env_path), "config", "-q"],
            env=clean_env,
            capture_output=True,
            text=True,
        )
        assert compose_res.returncode == 0, f"docker compose config failed: {compose_res.stderr}"


def test_repeat_deploy_preserves_env_and_backs_up_sqlite_with_wal(tmp_path: Path) -> None:
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")
    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)

    dotenv_secrets = {
        "QDRANT_API_KEY": "from-dotenv-secret-123",
        "POSTGRES_PASSWORD": "pg-dotenv-secret-456",
        "FLIGHTDECK_APP_DB_PASSWORD": "pg-app-dotenv-secret-345",
        "S3_ACCESS_KEY_ID": "s3-access-dotenv-789",
        "S3_SECRET_ACCESS_KEY": "s3-secret-dotenv-012",
        "FLIGHTDECK_API_TOKEN": "api-token-dotenv-678",
    }

    with _HealthServer(fail_first_n=0) as srv:
        original_env = (
            "# custom operator env\n"
            f"FLIGHTDECK_PORT={srv.port}\n"
            "RSI_INTERVAL_SECONDS=3600\n"
            f'QDRANT_API_KEY="{dotenv_secrets["QDRANT_API_KEY"]}"\n'
            f"export POSTGRES_PASSWORD='  {dotenv_secrets['POSTGRES_PASSWORD']}  '\n"
            f'FLIGHTDECK_APP_DB_PASSWORD="{dotenv_secrets["FLIGHTDECK_APP_DB_PASSWORD"]}"\n'
            f"  S3_ACCESS_KEY_ID=  {dotenv_secrets['S3_ACCESS_KEY_ID']}  \n"
            f'export S3_SECRET_ACCESS_KEY="{dotenv_secrets["S3_SECRET_ACCESS_KEY"]}"\n'
            f'FLIGHTDECK_API_TOKEN="{dotenv_secrets["FLIGHTDECK_API_TOKEN"]}"\n'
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
        for key in REQUIRED_DEPLOY_SECRETS:
            env.pop(key, None)
        env.pop("FLIGHTDECK_PORT", None)
        env.pop("CLOUDFLARE_TUNNEL_TOKEN", None)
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
    for secret_val in dotenv_secrets.values():
        assert secret_val not in res.stdout
        assert secret_val not in res.stderr
    assert (app_dir / ".env").read_text(encoding="utf-8") == original_env

    backups = list((data_dir / "backups").glob("pre-deploy-*"))
    assert len(backups) == 1
    bdir = backups[0]
    assert (bdir / "flightdeck.db").read_bytes() == b"sqlite-main-bytes"
    assert (bdir / "flightdeck.db-wal").read_bytes() == b"sqlite-wal-bytes"
    assert (bdir / "flightdeck.db-shm").read_bytes() == b"sqlite-shm-bytes"


def test_repeat_deploy_fails_fast_before_git_pull_when_secrets_missing(tmp_path: Path) -> None:
    bare, v1_sha, v2_sha = _init_bare_repo_with_commits(
        tmp_path,
        smoke_script_v1="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
        smoke_script_v2="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
    )
    assert v2_sha is not None and v1_sha != v2_sha

    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(app_dir), "reset", "--hard", v1_sha], check=True, capture_output=True)

    only_qdrant_secret = "only-qdrant-secret-value-999"
    (app_dir / ".env").write_text(f'QDRANT_API_KEY="{only_qdrant_secret}"\n', encoding="utf-8")

    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(bin_dir / "docker", f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n')

    env = os.environ.copy()
    for key in REQUIRED_DEPLOY_SECRETS:
        env.pop(key, None)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    res = subprocess.run(
        ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0
    for missing_key in (
        "POSTGRES_PASSWORD",
        "FLIGHTDECK_APP_DB_PASSWORD",
        "S3_ACCESS_KEY_ID",
        "S3_SECRET_ACCESS_KEY",
        "FLIGHTDECK_API_TOKEN",
    ):
        assert missing_key in res.stderr
    assert only_qdrant_secret not in res.stdout
    assert only_qdrant_secret not in res.stderr
    head_after = subprocess.check_output(["git", "-C", str(app_dir), "rev-parse", "HEAD"], text=True).strip()
    assert head_after == v1_sha
    assert not docker_log.exists()


def test_repeat_deploy_accepts_secrets_split_across_dotenv_and_env(tmp_path: Path) -> None:
    bare, _, _ = _init_bare_repo_with_commits(tmp_path, "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")
    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)

    with _HealthServer(fail_first_n=0) as srv:
        original_env = (
            f"FLIGHTDECK_PORT={srv.port}\n"
            f'QDRANT_API_KEY="{REQUIRED_DEPLOY_SECRETS["QDRANT_API_KEY"]}"\n'
            f'POSTGRES_PASSWORD="{REQUIRED_DEPLOY_SECRETS["POSTGRES_PASSWORD"]}"\n'
        )
        (app_dir / ".env").write_text(original_env, encoding="utf-8")

        bin_dir = tmp_path / "bin"
        _make_executable(bin_dir / "docker", "#!/usr/bin/env bash\nexit 0\n")

        env = os.environ.copy()
        env.pop("QDRANT_API_KEY", None)
        env.pop("POSTGRES_PASSWORD", None)
        env.pop("FLIGHTDECK_PORT", None)
        env["FLIGHTDECK_APP_DB_PASSWORD"] = REQUIRED_DEPLOY_SECRETS["FLIGHTDECK_APP_DB_PASSWORD"]
        env["S3_ACCESS_KEY_ID"] = REQUIRED_DEPLOY_SECRETS["S3_ACCESS_KEY_ID"]
        env["S3_SECRET_ACCESS_KEY"] = REQUIRED_DEPLOY_SECRETS["S3_SECRET_ACCESS_KEY"]
        env["FLIGHTDECK_API_TOKEN"] = REQUIRED_DEPLOY_SECRETS["FLIGHTDECK_API_TOKEN"]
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
    for secret_val in REQUIRED_DEPLOY_SECRETS.values():
        assert secret_val not in res.stdout
        assert secret_val not in res.stderr
    assert (app_dir / ".env").read_text(encoding="utf-8") == original_env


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
            f"FLIGHTDECK_PORT={srv.port}\n"
            "QDRANT_API_KEY=rollback-test-key\n"
            "POSTGRES_PASSWORD=rollback-pg-pass\n"
            "FLIGHTDECK_APP_DB_PASSWORD=rollback-pg-app-pass\n"
            "S3_ACCESS_KEY_ID=rollback-s3-key\n"
            "S3_SECRET_ACCESS_KEY=rollback-s3-secret\n"
            "FLIGHTDECK_API_TOKEN=rollback-api-token\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        for key in REQUIRED_DEPLOY_SECRETS:
            env.pop(key, None)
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


def test_repeat_deploy_fails_fast_when_flightdeck_api_token_is_blank(tmp_path: Path) -> None:
    bare, v1_sha, v2_sha = _init_bare_repo_with_commits(
        tmp_path,
        smoke_script_v1="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
        smoke_script_v2="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
    )
    assert v2_sha is not None and v1_sha != v2_sha

    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(app_dir), "reset", "--hard", v1_sha], check=True, capture_output=True)

    (app_dir / ".env").write_text(
        f'QDRANT_API_KEY="{REQUIRED_DEPLOY_SECRETS["QDRANT_API_KEY"]}"\n'
        f'POSTGRES_PASSWORD="{REQUIRED_DEPLOY_SECRETS["POSTGRES_PASSWORD"]}"\n'
        f'FLIGHTDECK_APP_DB_PASSWORD="{REQUIRED_DEPLOY_SECRETS["FLIGHTDECK_APP_DB_PASSWORD"]}"\n'
        f'S3_ACCESS_KEY_ID="{REQUIRED_DEPLOY_SECRETS["S3_ACCESS_KEY_ID"]}"\n'
        f'S3_SECRET_ACCESS_KEY="{REQUIRED_DEPLOY_SECRETS["S3_SECRET_ACCESS_KEY"]}"\n'
        'FLIGHTDECK_API_TOKEN=""\n',
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(bin_dir / "docker", f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n')

    env = os.environ.copy()
    for key in REQUIRED_DEPLOY_SECRETS:
        env.pop(key, None)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    res = subprocess.run(
        ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0
    assert "FLIGHTDECK_API_TOKEN" in res.stderr
    for secret_val in REQUIRED_DEPLOY_SECRETS.values():
        assert secret_val not in res.stdout
        assert secret_val not in res.stderr
    head_after = subprocess.check_output(["git", "-C", str(app_dir), "rev-parse", "HEAD"], text=True).strip()
    assert head_after == v1_sha
    assert not docker_log.exists()


def test_deploy_backs_up_postgres_applies_init_rls_and_skips_missing_sqlite(tmp_path: Path) -> None:
    bare, v1_sha, v2_sha = _init_bare_repo_with_commits(
        tmp_path,
        smoke_script_v1="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
        smoke_script_v2="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
    )
    assert v2_sha is not None and v1_sha != v2_sha

    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(app_dir), "reset", "--hard", v1_sha], check=True, capture_output=True)

    backup_root = tmp_path / "custom_backups"
    bin_dir = tmp_path / "bin"
    event_log = tmp_path / "events.log"
    health_counter = tmp_path / "pg_health_count.txt"
    dump_secret_marker = "-- PG_DUMP_SENSITIVE_ROW_999111\nSELECT 1;\n"

    mock_docker = f"""#!/usr/bin/env bash
echo "docker $*" >> "{event_log}"
if [[ "$1" == "inspect" && "$*" == *"{{.State.Running}}"* ]]; then
  echo "true"
  exit 0
fi
if [[ "$1" == "inspect" && "$*" == *"{{.State.Health.Status}}"* ]]; then
  count=0
  if [[ -f "{health_counter}" ]]; then
    count="$(cat "{health_counter}")"
  fi
  count=$((count + 1))
  echo "${{count}}" > "{health_counter}"
  if (( count == 1 )); then
    echo "starting"
  else
    echo "healthy"
  fi
  exit 0
fi
if [[ "$1" == "compose" && "$*" == *"pg_dump"* ]]; then
  printf '%s' "{dump_secret_marker}"
  exit 0
fi
exit 0
"""
    _make_executable(bin_dir / "docker", mock_docker)

    with _HealthServer(fail_first_n=0) as srv:
        (app_dir / ".env").write_text(
            f"FLIGHTDECK_PORT={srv.port}\n"
            "POSTGRES_USER=custom_pg_admin\n"
            "POSTGRES_DB=custom_flightdeck\n"
            + "".join(f"{k}={v}\n" for k, v in REQUIRED_DEPLOY_SECRETS.items()),
            encoding="utf-8",
        )
        env = os.environ.copy()
        for key in REQUIRED_DEPLOY_SECRETS:
            env.pop(key, None)
        env.pop("FLIGHTDECK_PORT", None)
        env.pop("POSTGRES_USER", None)
        env.pop("POSTGRES_DB", None)
        env["BACKUP_ROOT"] = str(backup_root)
        env["HEALTH_INTERVAL_SECONDS"] = "1"
        env["HEALTH_TIMEOUT_SECONDS"] = "10"
        env["POSTGRES_HEALTH_TIMEOUT_SECONDS"] = "10"
        env["PATH"] = f"{bin_dir}:{env['PATH']}"

        res = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
        )

    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    for secret_val in REQUIRED_DEPLOY_SECRETS.values():
        assert secret_val not in res.stdout
        assert secret_val not in res.stderr
    assert "PG_DUMP_SENSITIVE_ROW_999111" not in res.stdout
    assert "PG_DUMP_SENSITIVE_ROW_999111" not in res.stderr

    # Verify non-empty mode-600 PostgreSQL dump under BACKUP_ROOT and no SQLite backup created
    dumps = list(backup_root.glob("pre-deploy-*/postgres-custom_flightdeck.sql"))
    assert len(dumps) == 1
    dump_path = dumps[0]
    assert stat.S_IMODE(dump_path.stat().st_mode) == 0o600
    assert dump_path.read_text(encoding="utf-8") == dump_secret_marker
    assert not list(backup_root.glob("pre-deploy-*/flightdeck.db"))

    # Verify ordering: pg_dump -> postgres up -> pg_isready -> 01-init-rls.sh -> app up --build
    events = event_log.read_text(encoding="utf-8").splitlines()
    idx_dump = next(i for i, line in enumerate(events) if "pg_dump" in line and "-U custom_pg_admin" in line)
    idx_pg_up = next(i for i, line in enumerate(events) if "compose up -d postgres" in line)
    idx_pg_ready = next(i for i, line in enumerate(events) if "pg_isready -U custom_pg_admin -d custom_flightdeck" in line)
    idx_init_rls = next(i for i, line in enumerate(events) if "/docker-entrypoint-initdb.d/01-init-rls.sh" in line)
    idx_app_up = next(i for i, line in enumerate(events) if "compose up -d --build spatialops-flightdeck" in line)
    assert idx_dump < idx_pg_up < idx_pg_ready < idx_init_rls < idx_app_up


def test_smoke_test_failure_rolls_back_postgres_while_app_stopped_without_sqlite(tmp_path: Path) -> None:
    bare, v1_sha, v2_sha = _init_bare_repo_with_commits(
        tmp_path,
        smoke_script_v1="#!/usr/bin/env python3\nimport sys; sys.exit(0)\n",
        smoke_script_v2="#!/usr/bin/env python3\nimport sys; sys.exit(1)\n",
    )
    assert v2_sha is not None and v1_sha != v2_sha

    app_dir = tmp_path / "target_app"
    subprocess.run(["git", "clone", str(bare), str(app_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(app_dir), "reset", "--hard", v1_sha], check=True, capture_output=True)

    backup_root = tmp_path / "pg_rollback_backups"
    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    restored_sql = tmp_path / "restored_postgres.sql"
    dump_payload = "-- pre-deploy-pg-dump-token-554433\nDROP TABLE IF EXISTS demo;\n"

    mock_docker = f"""#!/usr/bin/env bash
echo "$@" >> "{docker_log}"
if [[ "$1" == "inspect" && "$*" == *"{{.State.Running}}"* ]]; then
  echo "true"
  exit 0
fi
if [[ "$1" == "inspect" && "$*" == *"{{.Image}}"* ]]; then
  echo "sha256:previmage999"
  exit 0
fi
if [[ "$1" == "inspect" && "$*" == *"{{.Config.Image}}"* ]]; then
  echo "spatialops-flightdeck:latest"
  exit 0
fi
if [[ "$1" == "compose" && "$*" == *"pg_dump"* ]]; then
  printf '%s' "{dump_payload}"
  exit 0
fi
if [[ "$1" == "compose" && "$*" == *"psql"* ]]; then
  cat > "{restored_sql}"
  echo "RESTORE_STDOUT_MUST_BE_SUPPRESSED"
  exit 0
fi
exit 0
"""
    _make_executable(bin_dir / "docker", mock_docker)

    with _HealthServer(fail_first_n=0) as srv:
        (app_dir / ".env").write_text(
            f"FLIGHTDECK_PORT={srv.port}\n"
            + "".join(f"{k}={v}\n" for k, v in REQUIRED_DEPLOY_SECRETS.items()),
            encoding="utf-8",
        )
        env = os.environ.copy()
        for key in REQUIRED_DEPLOY_SECRETS:
            env.pop(key, None)
        env.pop("FLIGHTDECK_PORT", None)
        env["BACKUP_ROOT"] = str(backup_root)
        env["HEALTH_INTERVAL_SECONDS"] = "1"
        env["HEALTH_TIMEOUT_SECONDS"] = "10"
        env["POSTGRES_HEALTH_TIMEOUT_SECONDS"] = "10"
        env["PATH"] = f"{bin_dir}:{env['PATH']}"

        res = subprocess.run(
            ["bash", str(DEPLOY_SCRIPT), str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
        )

    assert res.returncode != 0
    assert restored_sql.exists(), "Expected rollback() to restore pre-deploy PostgreSQL dump via psql"
    assert restored_sql.read_text(encoding="utf-8") == dump_payload
    assert "pre-deploy-pg-dump-token-554433" not in res.stdout
    assert "pre-deploy-pg-dump-token-554433" not in res.stderr
    assert "RESTORE_STDOUT_MUST_BE_SUPPRESSED" not in res.stdout
    assert not (app_dir / "data" / "flightdeck.db").exists()

    head_after = subprocess.check_output(["git", "-C", str(app_dir), "rev-parse", "HEAD"], text=True).strip()
    assert head_after == v1_sha

    log_lines = docker_log.read_text(encoding="utf-8").splitlines()
    idx_stop = next(i for i, line in enumerate(log_lines) if line == "compose stop spatialops-flightdeck")
    idx_psql = next(i for i, line in enumerate(log_lines) if "psql" in line and "ON_ERROR_STOP=1" in line)
    idx_rollback_up = next(i for i, line in enumerate(log_lines) if line == "compose up -d --no-build spatialops-flightdeck")
    assert idx_stop < idx_psql < idx_rollback_up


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


def test_entrypoint_restarts_crashed_rsi_daemon_and_exits_after_max_restarts(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    state_dir = tmp_path / "state"
    data_dir = tmp_path / "data"
    state_dir.mkdir(parents=True, exist_ok=True)
    rsi_starts = state_dir / "rsi_starts.log"

    stub_python = f"""#!/bin/sh
script="$1"
case "$script" in
  *app.py)
    echo $$ > "{state_dir}/backend.pid"
    trap 'echo TERM > "{state_dir}/backend.sig"; exit 0' TERM INT
    while true; do sleep 1 & wait $!; done
    ;;
  *recursive_self_improve.py)
    echo $$ >> "{rsi_starts}"
    exit 1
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
    env["RSI_START_DELAY"] = "0"
    env["RSI_MAX_RESTARTS"] = "2"
    env["RSI_BACKOFF_BASE"] = "0"
    env["RSI_BACKOFF_MAX"] = "0"

    proc = subprocess.Popen(
        ["sh", str(ENTRYPOINT_SCRIPT)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        rc = proc.wait(timeout=10)
        stderr = proc.stderr.read() if proc.stderr else ""
        assert rc != 0
        # Initial launch + 2 restarts = 3 total starts before exceeding RSI_MAX_RESTARTS=2
        starts = [line for line in rsi_starts.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(starts) == 3
        assert "exceeded max restarts" in stderr
        assert _wait_for_file(state_dir / "backend.sig", timeout=2.0) == "TERM"
        assert _wait_for_file(state_dir / "nginx.sig", timeout=2.0) == "TERM"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_smoke_test_sends_api_token_and_cleans_up_disposable_matter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import json
    import sys
    import urllib.parse
    import zipfile

    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import smoke_test

    api_requests: list[tuple[str, str, str | None, dict | None]] = []
    expected_token = "smoke-secret-token-42"

    class _SmokeHandler(http.server.BaseHTTPRequestHandler):
        def _clean_path(self) -> str:
            return urllib.parse.urlsplit(self.path).path

        def _record_and_check_auth(self, method: str, payload: dict | None = None) -> bool:
            tok = self.headers.get("X-FlightDeck-Token")
            clean = self._clean_path()
            if clean.startswith("/api/"):
                api_requests.append((method, self.path, tok, payload))
                if clean != "/api/health" and tok != expected_token:
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error":"UNAUTHORIZED"}')
                    return False
            return True

        def do_GET(self):
            if not self._record_and_check_auth("GET"):
                return
            if self.path == "/spatialops_flight_deck/code.html":
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not Found")
                return
            if self.path == "/":
                body = (
                    '<html><head><link href="/assets/vendor/tailwind.min.css" rel="stylesheet">'
                    '<link href="/assets/fonts/fonts.css" rel="stylesheet">'
                    '<script src="/assets/flightdeck-core.js"></script></head><body>'
                    '<section id="launchpad-deck">SpatialOps Flightdeck</section>'
                    '<section id="pipeline-rail">'
                    + ("x" * 5200)
                    + "</section></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/spatialops_flight_deck/code.html":
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not Found")
                return
            if self.path == "/healthz":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
                return
            if self.path == "/assets/fonts/fonts.css":
                css = "\n".join(
                    [
                        "@font-face { font-family: 'Space Grotesk'; src: url(/assets/fonts/f1.woff2); }",
                        "@font-face { font-family: 'Inter'; src: url(/assets/fonts/f2.woff2); }",
                        "@font-face { font-family: 'JetBrains Mono'; src: url(/assets/fonts/f3.woff2); }",
                        "@font-face { font-family: 'Material Symbols Outlined'; src: url(/assets/fonts/f4.woff2); }",
                        "url(/assets/fonts/f5.woff2) url(/assets/fonts/f6.woff2) url(/assets/fonts/f7.woff2) url(/assets/fonts/f8.woff2)",
                        ".material-symbols-outlined { font-family: 'Material Symbols Outlined'; }",
                    ]
                ).encode("utf-8")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(css)
                return
            if self.path.endswith(".woff2"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"wOF2" + b"\x00" * 1200)
                return
            if self.path.endswith(".png"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"\x89PNG" + b"\x00" * 32)
                return
            if self.path.endswith("/code.html"):
                html = (
                    '<html><head><link href="/assets/vendor/tailwind.min.css" rel="stylesheet">'
                    '<link href="/assets/fonts/fonts.css" rel="stylesheet">'
                    '<script src="/assets/flightdeck-core.js"></script></head><body>'
                    + ("x" * 5200)
                    + "</body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(html)
                return
            if self.path.startswith("/api/stage02/files"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"files": ["a.md", "b.csv", "c.scad", "d.svg"]}).encode("utf-8"))
                return
            if self.path.startswith("/api/stage02/pdf"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"%PDF-1.7\n" + b"0" * 600)
                return
            if self.path.startswith("/api/stage05/bundle"):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    zf.writestr("spec.md", "# spec")
                    zf.writestr("bom.csv", "item,qty\n")
                    zf.writestr("part.scad", "cube(1);")
                    zf.writestr("dossier.pdf", "%PDF-1.7")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(buf.getvalue())
                return
            if self.path.startswith("/api/"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok","service":"spatialops-flightdeck-api"}')
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            if not self._record_and_check_auth("POST", payload):
                return
            clean = self._clean_path()
            if clean == "/api/matters":
                resp = {"matter_id": payload["matter_id"], "status": "created"}
                self.send_response(201)
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode("utf-8"))
                return
            if clean == "/api/matter/nickname":
                resp = {"nickname": "Test Callsign", "source": "stub", "state": {"nickname": "Test Callsign"}}
            elif clean == "/api/webhook/intake":
                seen = sum(
                    1
                    for m, p, _, _ in api_requests
                    if m == "POST" and urllib.parse.urlsplit(p).path == "/api/webhook/intake"
                )
                resp = {"status": "accepted" if seen == 1 else "deduplicated"}
            elif clean == "/api/stage01/discover":
                resp = {"questions": ["q1", "q2", "q3"], "voice_prompt": "Ask me", "source": "stub"}
            elif clean == "/api/stage02/generate":
                resp = {"generated": ["a.md", "b.csv", "c.scad", "d.svg"]}
            elif clean == "/api/stage02/save":
                resp = {"saved": payload.get("name")}
            elif clean == "/api/stage02c/compile":
                resp = {"status": "PASS", "pdf_bytes": 610, "pdf_file": "out.pdf", "pdf_url": "/api/stage02/pdf"}
            elif clean == "/api/matter/remove":
                resp = {"status": "removed", "removed_matter_id": payload["matter_id"]}
            else:
                resp = {"status": "ok"}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode("utf-8"))

        def log_message(self, format, *args):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _SmokeHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setattr(smoke_test, "BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setattr(smoke_test, "API_TOKEN", expected_token)
        rc = smoke_test.main()
        assert rc == 0

        # Every /api/* request carried X-FlightDeck-Token and tenant_id query parameter
        assert api_requests
        assert all(tok == expected_token for _, _, tok, _ in api_requests)
        assert all(
            urllib.parse.parse_qs(urllib.parse.urlsplit(path).query).get("tenant_id") == [smoke_test.TENANT_ID]
            for _, path, _, _ in api_requests
        )

        # Disposable matter was created, used, and removed; MAT-20261216-001 was never mutated
        created_reqs = [
            p for m, path, _, p in api_requests if m == "POST" and urllib.parse.urlsplit(path).path == "/api/matters"
        ]
        removed_reqs = [
            p
            for m, path, _, p in api_requests
            if m == "POST" and urllib.parse.urlsplit(path).path == "/api/matter/remove"
        ]
        assert len(created_reqs) == 1
        assert len(removed_reqs) == 1
        smoke_mid = created_reqs[0]["matter_id"]
        assert smoke_mid != "MAT-20261216-001"
        assert removed_reqs[0]["matter_id"] == smoke_mid
        for _, path, _, payload in api_requests:
            if isinstance(payload, dict) and "matter_id" in payload:
                assert payload["matter_id"] != "MAT-20261216-001"
            assert "MAT-20261216-001" not in path

        # Also verify unset token omits X-FlightDeck-Token cleanly (loopback REQUIRE_CF_ACCESS_JWT=false mode)
        monkeypatch.setattr(smoke_test, "API_TOKEN", "")
        assert "X-FlightDeck-Token" not in smoke_test._api_headers("/api/state")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_smoke_test_prints_auth_diagnostic_on_401_and_403_with_empty_token(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sys
    import urllib.error
    import urllib.parse

    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import smoke_test

    class _AuthRejectHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            clean = urllib.parse.urlsplit(self.path).path
            if clean == "/api/state":
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'{"error":"CF_ACCESS_REQUIRED"}')
                return
            if clean == "/api/matters":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"error":"UNAUTHORIZED"}')
                return
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"Forbidden")

        def do_POST(self):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b'{"error":"CF_ACCESS_REQUIRED"}')

        def log_message(self, format, *args):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _AuthRejectHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setattr(smoke_test, "BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setattr(smoke_test, "API_TOKEN", "")

        code_403, _, _ = smoke_test.fetch("/api/state")
        assert code_403 == 403
        err_403 = capsys.readouterr().err
        assert "FLIGHTDECK_API_TOKEN" in err_403
        assert "HTTP 403" in err_403
        assert "X-FlightDeck-Token" in err_403

        code_401, _, _ = smoke_test.fetch("/api/matters")
        assert code_401 == 401
        err_401 = capsys.readouterr().err
        assert "FLIGHTDECK_API_TOKEN" in err_401
        assert "HTTP 401" in err_401

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            smoke_test.post_json("/api/matters", {"matter_id": "MAT-20991231-001"})
        assert exc_info.value.code == 403
        err_post = capsys.readouterr().err
        assert "FLIGHTDECK_API_TOKEN" in err_post
        assert "HTTP 403" in err_post

        # Non-/api/ paths should NOT emit the API token diagnostic
        code_static, _, _ = smoke_test.fetch("/assets/protected.js")
        assert code_static == 403
        assert capsys.readouterr().err == ""

        # Non-empty API_TOKEN should NOT emit the empty-token diagnostic
        monkeypatch.setattr(smoke_test, "API_TOKEN", "configured-token-value")
        code_with_tok, _, _ = smoke_test.fetch("/api/state")
        assert code_with_tok == 403
        assert capsys.readouterr().err == ""
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_self_repair_rebuilds_corrupted_nonempty_tailwind_and_runs_without_env_file(
    tmp_path: Path,
) -> None:
    import shutil

    proj = tmp_path / "proj"
    shutil.copytree(REPO_ROOT / "scripts", proj / "scripts")
    shutil.copytree(
        REPO_ROOT / "stitch_spatialops_flightdeck_dashboard",
        proj / "stitch_spatialops_flightdeck_dashboard",
    )
    assert not (proj / ".env").exists()

    # Corrupt tailwind.min.css with non-empty bytes
    orig_tw = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor" / "tailwind.min.css"
    tw = proj / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor" / "tailwind.min.css"
    tw.write_text("/* corrupted non-empty tailwind */\n", encoding="utf-8")

    # Stub build_tailwind.sh to record invocation and restore the valid checksummed tailwind.min.css
    tw_rebuilt_marker = tmp_path / "tailwind_rebuilt.txt"
    _make_executable(
        proj / "scripts" / "build_tailwind.sh",
        f'#!/usr/bin/env bash\ncp "{orig_tw}" "{tw}"\necho rebuilt > "{tw_rebuilt_marker}"\n',
    )
    # Stub smoke_test.py to succeed immediately
    _make_executable(proj / "scripts" / "smoke_test.py", "#!/usr/bin/env python3\nimport sys; sys.exit(0)\n")

    bin_dir = tmp_path / "bin"
    docker_log = tmp_path / "docker.log"
    _make_executable(
        bin_dir / "docker",
        f'#!/usr/bin/env bash\necho "$@" >> "{docker_log}"\n'
        'if [[ "$1" == "inspect" ]]; then echo "true"; exit 0; fi\n'
        'if [[ "$1" == "port" ]]; then echo "127.0.0.1:8726"; exit 0; fi\n'
        'exit 0\n',
    )
    _make_executable(bin_dir / "ss", "#!/usr/bin/env bash\nexit 1\n")
    _make_executable(
        bin_dir / "curl",
        '#!/usr/bin/env bash\necho \'{"status":"ok","service":"spatialops-flightdeck-api"}\'\n',
    )

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["FLIGHTDECK_HEALTH_TIMEOUT"] = "2"

    res = subprocess.run(
        ["bash", str(proj / "scripts" / "self_repair.sh")],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert tw_rebuilt_marker.exists(), "Corrupted non-empty tailwind.min.css did not trigger rebuild"
    compose_lines = [line for line in docker_log.read_text(encoding="utf-8").splitlines() if line.startswith("compose ")]
    assert compose_lines, "Expected docker compose rebuild after repairing tailwind.min.css"
    assert all("--env-file" not in line for line in compose_lines), f"Unexpected --env-file when .env absent: {compose_lines}"
