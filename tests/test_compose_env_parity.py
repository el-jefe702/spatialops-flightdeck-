"""Stdlib-only parity gate between backend runtime env vars, docker-compose.yml, and .env.example."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
DOCKER_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
DOTENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

# All 27 MVP runtime variables added to close the Docker Compose allowlist gap.
EXPECTED_ADDED_MVP_VARS: tuple[str, ...] = (
    # Billing (12)
    "STRIPE_API_BASE",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "STRIPE_WEBHOOK_TOLERANCE_SECONDS",
    "BILLING_OFFLINE_GRACE_HOURS",
    "STRIPE_INVOICE_SUCCESS_URL",
    "STRIPE_INVOICE_CANCEL_URL",
    "FLIGHTDECK_BILLING_ENFORCE",
    "FLIGHTDECK_BILLING_HMAC_SECRET",
    "FLIGHTDECK_BILLING_STALE_GRACE_HOURS",
    "FLIGHTDECK_BILLING_MAX_SKEW_SECONDS",
    "N8N_BILLING_CHECKOUT_PORTAL_URL",
    # Stage 04, n8n, OIDC, and Qdrant (8)
    "N8N_BASE_URL",
    "N8N_WEBHOOK_ALLOWED_HOSTS",
    "GMAIL_ACCESS_TOKEN",
    "GMAIL_DEFAULT_TO",
    "GDRIVE_ACCESS_TOKEN",
    "GDRIVE_ROOT_FOLDER_ID",
    "OIDC_CLIENT_SECRET",
    "QDRANT_ENABLE_PUSH",
    # White-label and Zola (7)
    "FLIGHTDECK_TENANTS_DIR",
    "FLIGHTDECK_SUBDOMAIN_BASE",
    "FLIGHTDECK_TENANT_ASSETS_DIR",
    "FLIGHTDECK_TENANT_LOGOS_DIR",
    "FLIGHTDECK_WHITELABEL_MODE",
    "ZOLA_ENABLED",
    "ZOLA_BIN",
)

# Host-only or privileged secrets that must NEVER be forwarded into `spatialops-flightdeck`.
FORBIDDEN_FLIGHTDECK_SERVICE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "POSTGRES_PASSWORD",
        "CLOUDFLARE_TUNNEL_TOKEN",
        "DATABASE_ADMIN_URL",
        "FLIGHTDECK_DATABASE_ADMIN_URL",
    }
)

# Explicit, documented exemptions for backend `os.environ` / `os.getenv` keys that are
# intentionally NOT forwarded through `docker-compose.yml` `spatialops-flightdeck.environment`.
EXEMPT_BACKEND_ENV_KEYS: dict[str, str] = {
    # Container-internal paths and loopback bind settings controlled by scripts/entrypoint.sh & nginx.conf
    "FLIGHTDECK_ROOT": "Set internally by scripts/entrypoint.sh (/app).",
    "FLIGHTDECK_DASHBOARD_DIR": "Set internally by scripts/entrypoint.sh (/usr/share/nginx/html).",
    "FLIGHTDECK_DATA_DIR": "Set internally by scripts/entrypoint.sh (/app/data).",
    "FLIGHTDECK_DB_PATH": "SQLite path derived from FLIGHTDECK_DATA_DIR or isolated in unit tests.",
    "FLIGHTDECK_API_HOST": "Container loopback bind host (127.0.0.1) coupled to nginx.conf.",
    "FLIGHTDECK_API_PORT": "Container loopback bind port (8081) coupled to nginx.conf.",
    # Privileged / local-dev-only flags intentionally excluded from production Compose
    "DATABASE_ADMIN_URL": "Admin/migration PostgreSQL URL; never forwarded to app container.",
    "FLIGHTDECK_DATABASE_ADMIN_URL": "Alias for DATABASE_ADMIN_URL; never forwarded to app container.",
    "FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN": "Local-dev-only auth bypass; must not be exposed in Compose.",
    "FLIGHTDECK_ALLOW_LOCAL_COLAB_HTTP": "Local-dev/test HTTP SSRF relaxation; excluded from production Compose.",
    "FLIGHTDECK_ALLOW_LOCAL_N8N_HTTP": "Local-dev/test HTTP SSRF relaxation; excluded from production Compose.",
    # Legacy / secondary fallback aliases whose canonical key is already forwarded by Compose
    "AWS_ACCESS_KEY_ID": "Fallback alias for S3_ACCESS_KEY_ID.",
    "AWS_DEFAULT_REGION": "Fallback alias for S3_REGION.",
    "AWS_SECRET_ACCESS_KEY": "Fallback alias for S3_SECRET_ACCESS_KEY.",
    "FLIGHTDECK_DATABASE_URL": "Fallback alias for DATABASE_URL.",
    "FLIGHTDECK_S3_BUCKET": "Fallback alias for S3_BUCKET.",
    "FLIGHTDECK_S3_ENDPOINT_URL": "Fallback alias for S3_ENDPOINT_URL.",
    "GOOGLE_API_KEY": "Fallback alias for GEMINI_API_KEY.",
    "OLLAMA_BASE_URL": "Fallback alias for OLLAMA_URL.",
    "FLIGHTDECK_DEFAULT_TENANT": "Legacy single-tenant fallback alias for FLIGHTDECK_DEFAULT_TENANT_ID.",
    "FLIGHTDECK_TENANT_ID": "CLI/test single-tenant override; multi-tenant runtime uses request principal.",
    # Advanced internal tuning / build-determinism knobs with safe in-code defaults
    "SOURCE_DATE_EPOCH": "Reproducible build timestamp hook for deterministic CI/packaging builds.",
    "CF_ACCESS_ISSUER": "Optional override derived automatically from CF_ACCESS_TEAM_DOMAIN.",
    "CF_ACCESS_JWKS_URL": "Optional override derived automatically from CF_ACCESS_TEAM_DOMAIN.",
    "CF_ACCESS_MAX_TOKEN_LIFETIME": "Internal CF Access JWT lifetime ceiling tuning knob.",
    "OIDC_DEFAULT_TENANT_AVENUES": "Internal OIDC default avenue mapping (defaults to it_whitelabel).",
    "FLIGHTDECK_COLAB_ALLOWED_HOSTS": "Advanced SSRF allowlist override for Colab worker hosts.",
    "FLIGHTDECK_N8N_ALLOWED_HOSTS": "Advanced SSRF allowlist override for Colab-side n8n hosts.",
    "FLIGHTDECK_HTTP_IDLE_TIMEOUT": "Internal HTTP server idle timeout tuning knob.",
    "FLIGHTDECK_HTTP_WORKERS": "Internal HTTP threadpool worker count tuning knob.",
    "FLIGHTDECK_SHUTDOWN_TIMEOUT": "Internal graceful HTTP shutdown timeout tuning knob.",
    "FLIGHTDECK_JOB_MAX_WORKERS": "Internal background job runner concurrency tuning knob.",
    "FLIGHTDECK_JOB_SUBPROCESS_TIMEOUT": "Internal background job subprocess timeout tuning knob.",
    "FLIGHTDECK_PREVIEW_RATE_LIMIT": "Internal template preview rate-limit tuning knob.",
    "FLIGHTDECK_PREVIEW_RATE_WINDOW_SECONDS": "Internal template preview rate-limit window knob.",
    "FLIGHTDECK_PREVIEW_TIMEOUT_SECONDS": "Internal template preview render timeout knob.",
    "FLIGHTDECK_SQLITE_POOL_SIZE": "Internal SQLite connection pool size tuning knob.",
    "PG_POOL_MIN_SIZE": "Internal PostgreSQL pool minimum size tuning knob.",
    "PG_POOL_MAX_SIZE": "Internal PostgreSQL pool maximum size tuning knob.",
    "GEMINI_CAD_MODEL": "Optional Gemini CAD model override (defaults to gemini-2.5-flash).",
    "GEMINI_IMAGE_MODEL": "Optional Gemini image model override.",
    "GEMINI_ONBOARDING_MODEL": "Optional Gemini onboarding model override (defaults to gemini-2.5-flash).",
    "OLLAMA_EMBED_MODEL": "Optional Ollama embedding model override (defaults to nomic-embed-text).",
    "OLLAMA_FALLBACK_MODEL": "Optional Ollama CAD fallback model override (defaults to OLLAMA_MODEL).",
    "QDRANT_PURGE_STAGED_ON_PUSH": "Internal Qdrant staging purge tuning knob.",
    "QDRANT_SHARED_COLLECTION": "Internal Qdrant shared collection name override.",
    "QDRANT_STAGE_TTL_HOURS": "Internal Qdrant staged artifact TTL tuning knob.",
}

REQUIRED_BOOTSTRAP_SECRETS: dict[str, str] = {
    "QDRANT_API_KEY": "parity-test-qdrant-key-12345",
    "POSTGRES_PASSWORD": "parity-test-postgres-super-12345",
    "FLIGHTDECK_APP_DB_PASSWORD": "parity-test-app-db-pass-12345",
    "S3_ACCESS_KEY_ID": "parity-test-s3-access-12345",
    "S3_SECRET_ACCESS_KEY": "parity-test-s3-secret-12345",
}


def extract_backend_env_keys(backend_root: Path) -> set[str]:
    """Extract string-literal env var keys read via os.environ / os.getenv under backend_root."""
    found: set[str] = set()
    for py_file in sorted(backend_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                target = node.func.value
                is_os_getenv = (
                    attr == "getenv"
                    and isinstance(target, ast.Name)
                    and target.id == "os"
                )
                is_os_environ_method = (
                    attr in {"get", "pop", "setdefault"}
                    and isinstance(target, ast.Attribute)
                    and target.attr == "environ"
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "os"
                )
                if (is_os_getenv or is_os_environ_method) and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        found.add(arg0.value)
            elif isinstance(node, ast.Subscript):
                target = node.value
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "environ"
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "os"
                ):
                    if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                        found.add(node.slice.value)
            elif isinstance(node, ast.Compare):
                for op, comparator in zip(node.ops, node.comparators):
                    if (
                        isinstance(op, (ast.In, ast.NotIn))
                        and isinstance(comparator, ast.Attribute)
                        and comparator.attr == "environ"
                        and isinstance(comparator.value, ast.Name)
                        and comparator.value.id == "os"
                        and isinstance(node.left, ast.Constant)
                        and isinstance(node.left.value, str)
                    ):
                        found.add(node.left.value)
    return found


def parse_compose_service_environment(compose_text: str, service_name: str) -> dict[str, str]:
    """Parse `services.<service_name>.environment` entries using Python stdlib only."""
    lines = compose_text.splitlines()
    in_services = False
    in_service = False
    in_environment = False
    services_child_indent: int | None = None
    service_indent = -1
    env_indent = -1
    env_entries: dict[str, str] = {}

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if indent == 0:
            in_services = stripped == "services:"
            in_service = False
            in_environment = False
            services_child_indent = None
            continue

        if not in_services:
            continue

        if services_child_indent is None:
            services_child_indent = indent

        if not in_service:
            if indent == services_child_indent and stripped == f"{service_name}:":
                in_service = True
                service_indent = indent
            continue

        if indent <= service_indent:
            break

        if not in_environment:
            if stripped == "environment:":
                in_environment = True
                env_indent = indent
            continue

        if indent <= env_indent:
            break

        if stripped.startswith("- "):
            item = stripped[2:].strip().strip("\"'")
            if "=" in item:
                key, value = item.split("=", 1)
                env_entries[key.strip()] = value.strip()
            else:
                env_entries[item] = ""
        elif ":" in stripped:
            key, value = stripped.split(":", 1)
            env_entries[key.strip()] = value.strip().strip("\"'")

    return env_entries


def parse_dotenv_example_keys(dotenv_text: str) -> dict[str, str]:
    """Parse `KEY=VALUE` assignments from a `.env.example` file."""
    entries: dict[str, str] = {}
    for raw_line in dotenv_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].strip()
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            entries[key] = value.strip()
    return entries


def check_backend_env_parity(
    backend_root: Path,
    compose_text: str,
    dotenv_text: str,
    *,
    service_name: str = "spatialops-flightdeck",
    exempt_keys: set[str] | frozenset[str] | dict[str, str] = EXEMPT_BACKEND_ENV_KEYS,
) -> tuple[set[str], set[str]]:
    """Return `(missing_from_compose, missing_from_dotenv)` for non-exempt backend env keys."""
    backend_keys = extract_backend_env_keys(backend_root)
    compose_keys = set(parse_compose_service_environment(compose_text, service_name))
    dotenv_keys = set(parse_dotenv_example_keys(dotenv_text))
    exempt = set(exempt_keys)

    required_runtime_keys = backend_keys - exempt
    missing_from_compose = required_runtime_keys - compose_keys
    missing_from_dotenv = required_runtime_keys - dotenv_keys
    return missing_from_compose, missing_from_dotenv


def _docker_compose_available() -> bool:
    if shutil.which("docker") is None:
        return False
    res = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
    return res.returncode == 0


def test_all_27_mvp_variables_forwarded_with_optional_defaults() -> None:
    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    env_map = parse_compose_service_environment(compose_text, "spatialops-flightdeck")

    assert len(EXPECTED_ADDED_MVP_VARS) == 27
    missing = [key for key in EXPECTED_ADDED_MVP_VARS if key not in env_map]
    assert not missing, f"Missing MVP variables in docker-compose.yml spatialops-flightdeck: {missing}"

    for key in EXPECTED_ADDED_MVP_VARS:
        expr = env_map[key]
        assert expr.startswith(f"${{{key}:-") and expr.endswith("}"), (
            f"Expected optional Compose default '${{{key}:-...}}' for {key}, got {expr!r}"
        )
        assert ":?" not in expr, f"Optional MVP variable {key} must not use required '?:?' syntax: {expr!r}"


def test_backend_env_keys_have_compose_and_dotenv_parity() -> None:
    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    dotenv_text = DOTENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    missing_compose, missing_dotenv = check_backend_env_parity(
        BACKEND_DIR,
        compose_text,
        dotenv_text,
    )
    assert not missing_compose, (
        "Backend runtime env vars missing from docker-compose.yml spatialops-flightdeck "
        f"(add to Compose + .env.example or document in EXEMPT_BACKEND_ENV_KEYS): {sorted(missing_compose)}"
    )
    assert not missing_dotenv, (
        "Backend runtime env vars missing from .env.example: "
        f"{sorted(missing_dotenv)}"
    )

    # Every variable forwarded to spatialops-flightdeck and every Compose-interpolated variable
    # must also be documented in .env.example.
    compose_service_keys = set(parse_compose_service_environment(compose_text, "spatialops-flightdeck"))
    all_compose_interpolated = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", compose_text))
    dotenv_keys = set(parse_dotenv_example_keys(dotenv_text))

    undocumented_service = compose_service_keys - dotenv_keys
    assert not undocumented_service, (
        f"spatialops-flightdeck Compose env vars missing from .env.example: {sorted(undocumented_service)}"
    )
    undocumented_compose = all_compose_interpolated - dotenv_keys
    assert not undocumented_compose, (
        f"docker-compose.yml interpolated variables missing from .env.example: {sorted(undocumented_compose)}"
    )

    # Guard against stale exemptions that are no longer referenced anywhere in backend/.
    backend_keys = extract_backend_env_keys(BACKEND_DIR)
    stale_exemptions = set(EXEMPT_BACKEND_ENV_KEYS) - backend_keys
    assert not stale_exemptions, (
        f"Stale keys in EXEMPT_BACKEND_ENV_KEYS no longer present in backend/: {sorted(stale_exemptions)}"
    )


def test_host_only_secrets_never_forwarded_to_flightdeck_service() -> None:
    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    env_map = parse_compose_service_environment(compose_text, "spatialops-flightdeck")

    leaked_keys = FORBIDDEN_FLIGHTDECK_SERVICE_ENV_KEYS & set(env_map)
    assert not leaked_keys, (
        f"Host-only / privileged secrets must NEVER be forwarded into spatialops-flightdeck: {sorted(leaked_keys)}"
    )

    for key, expr in env_map.items():
        for forbidden in FORBIDDEN_FLIGHTDECK_SERVICE_ENV_KEYS:
            assert forbidden not in expr, (
                f"spatialops-flightdeck env var {key} references forbidden secret {forbidden}: {expr!r}"
            )


def test_dotenv_example_has_required_secrets_and_no_real_credentials() -> None:
    assert DOTENV_EXAMPLE_PATH.is_file(), ".env.example must exist at the repository root"
    dotenv_text = DOTENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    entries = parse_dotenv_example_keys(dotenv_text)

    for secret_key in REQUIRED_BOOTSTRAP_SECRETS:
        assert secret_key in entries, f"Required bootstrap secret {secret_key} missing from .env.example"
        assert entries[secret_key].startswith("CHANGE_ME_"), (
            f"Required bootstrap secret {secret_key} in .env.example must use a safe CHANGE_ME_ placeholder"
        )

    forbidden_live_prefixes = ("sk_live_", "sk_test_", "whsec_", "AIza", "ya29.", "ghp_", "xoxb-")
    for key, value in entries.items():
        for prefix in forbidden_live_prefixes:
            assert not value.startswith(prefix), (
                f".env.example entry {key} looks like a real credential (prefix {prefix!r})"
            )


def test_parity_helper_catches_unlisted_backend_env_key(tmp_path: Path) -> None:
    fake_backend = tmp_path / "backend"
    fake_backend.mkdir()
    (fake_backend / "feature.py").write_text(
        "import os\n\n"
        "def load_flag() -> str:\n"
        '    return os.environ.get("UNLISTED_BACKEND_FEATURE_FLAG", "")\n',
        encoding="utf-8",
    )

    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    dotenv_text = DOTENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    missing_compose, missing_dotenv = check_backend_env_parity(
        fake_backend,
        compose_text,
        dotenv_text,
    )
    assert missing_compose == {"UNLISTED_BACKEND_FEATURE_FLAG"}
    assert missing_dotenv == {"UNLISTED_BACKEND_FEATURE_FLAG"}


def test_docker_compose_config_succeeds_with_only_required_secrets(tmp_path: Path) -> None:
    if not _docker_compose_available():
        pytest.skip("docker compose CLI not available in test environment")

    env_file = tmp_path / ".env"
    env_file.write_text(
        "".join(f"{key}={value}\n" for key, value in REQUIRED_BOOTSTRAP_SECRETS.items()),
        encoding="utf-8",
    )

    clean_env = os.environ.copy()
    for key in set(REQUIRED_BOOTSTRAP_SECRETS) | set(EXPECTED_ADDED_MVP_VARS) | FORBIDDEN_FLIGHTDECK_SERVICE_ENV_KEYS:
        clean_env.pop(key, None)

    res = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(DOCKER_COMPOSE_PATH),
            "--env-file",
            str(env_file),
            "config",
            "--format",
            "json",
        ],
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"docker compose config failed: {res.stderr}"

    parsed = json.loads(res.stdout)
    rendered_env = parsed["services"]["spatialops-flightdeck"]["environment"]
    for key in EXPECTED_ADDED_MVP_VARS:
        assert key in rendered_env, f"Rendered docker compose config missing {key} under spatialops-flightdeck"
    for forbidden in FORBIDDEN_FLIGHTDECK_SERVICE_ENV_KEYS:
        assert forbidden not in rendered_env, (
            f"Rendered docker compose config leaked forbidden secret {forbidden} into spatialops-flightdeck"
        )
