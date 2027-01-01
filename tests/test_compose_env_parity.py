"""Stdlib-only parity gate between backend runtime env vars, docker-compose.yml, and .env.example."""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _sys_path_entry in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _sys_path_entry not in sys.path:
        sys.path.insert(0, _sys_path_entry)
DOCKER_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
DOTENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"
CLOUDFLARE_BYPASS_PATH = REPO_ROOT / "deploy" / "cloudflare" / "access-stripe-webhook-bypass.json"
CLOUDFLARE_README_PATH = REPO_ROOT / "deploy" / "cloudflare" / "README.md"

# All 34 MVP runtime variables added to close the Docker Compose allowlist gap.
EXPECTED_ADDED_MVP_VARS: tuple[str, ...] = (
    # Billing (19)
    "STRIPE_API_BASE",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "STRIPE_WEBHOOK_TOLERANCE_SECONDS",
    "BILLING_OFFLINE_GRACE_HOURS",
    "STRIPE_INVOICE_SUCCESS_URL",
    "STRIPE_INVOICE_CANCEL_URL",
    "FLIGHTDECK_PUBLIC_URL",
    "FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS",
    "STRIPE_PRICE_FIELDIT_STARTER",
    "STRIPE_PRICE_FIELDIT_PRO",
    "STRIPE_PRICE_FIELDIT_ENTERPRISE",
    "STRIPE_TENANT_SECRET_KEYS_JSON",
    "STRIPE_TENANT_WEBHOOK_SECRETS_JSON",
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
    "FLIGHTDECK_BILLING_ALLOW_LOCAL_REDIRECTS": "Local-dev-only loopback Stripe redirect relaxation; must not be exposed in Compose.",
    "PYTEST_CURRENT_TEST": "Pytest runtime indicator used only in test-mode fallback; never forwarded in Compose.",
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
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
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
                    is_env_opt_attr = attr == "_env_opt"
                    if (is_os_getenv or is_os_environ_method or is_env_opt_attr) and node.args:
                        arg0 = node.args[0]
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                            found.add(arg0.value)
                elif isinstance(node.func, ast.Name) and node.func.id == "_env_opt" and node.args:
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
                for op, comparator in zip(node.ops, node.comparators, strict=True):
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

    assert len(EXPECTED_ADDED_MVP_VARS) == 34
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


def test_parity_helper_catches_unlisted_env_opt_key(tmp_path: Path) -> None:
    fake_backend = tmp_path / "backend"
    fake_backend.mkdir()
    (fake_backend / "helper_feature.py").write_text(
        "import os\n\n"
        "def _env_opt(key: str) -> str:\n"
        '    return os.environ.get(key, "").strip()\n\n'
        "def load_flag() -> str:\n"
        '    return _env_opt("UNLISTED_ENV_OPT_FLAG")\n',
        encoding="utf-8",
    )

    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    dotenv_text = DOTENV_EXAMPLE_PATH.read_text(encoding="utf-8")

    missing_compose, missing_dotenv = check_backend_env_parity(
        fake_backend,
        compose_text,
        dotenv_text,
    )
    assert missing_compose == {"UNLISTED_ENV_OPT_FLAG"}
    assert missing_dotenv == {"UNLISTED_ENV_OPT_FLAG"}


def test_compose_default_env_allows_primary_flightdeck_redirects_and_blocks_untrusted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify resolved default Compose env allows primary host redirects and rejects untrusted/loopback hosts."""
    from backend import billing
    from scripts import check_mvp_readiness as readiness

    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    env_map = parse_compose_service_environment(compose_text, "spatialops-flightdeck")

    assert "FLIGHTDECK_PUBLIC_URL" in env_map
    assert "FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS" in env_map
    assert "FLIGHTDECK_BILLING_ALLOW_LOCAL_REDIRECTS" not in env_map

    public_url_default = readiness._resolve_compose_default_value(
        "FLIGHTDECK_PUBLIC_URL", env_map["FLIGHTDECK_PUBLIC_URL"]
    )
    allowed_hosts_default = readiness._resolve_compose_default_value(
        "FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS",
        env_map["FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS"],
    )
    subdomain_base_default = readiness._resolve_compose_default_value(
        "FLIGHTDECK_SUBDOMAIN_BASE", env_map["FLIGHTDECK_SUBDOMAIN_BASE"]
    )
    assert public_url_default == "https://flightdeck.spatialops.llc"
    assert allowed_hosts_default == ""

    monkeypatch.setenv("FLIGHTDECK_PUBLIC_URL", public_url_default)
    monkeypatch.setenv("FLIGHTDECK_BILLING_ALLOWED_REDIRECT_HOSTS", allowed_hosts_default)
    monkeypatch.setenv("FLIGHTDECK_SUBDOMAIN_BASE", subdomain_base_default)
    monkeypatch.delenv("FLIGHTDECK_BILLING_ALLOW_LOCAL_REDIRECTS", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    for allowed_url in (
        "https://flightdeck.spatialops.llc/?checkout=success",
        "https://flightdeck.spatialops.llc/",
        "https://flightdeck.spatialops.llc/?payment=success",
    ):
        assert billing._validate_redirect_url(allowed_url, "redirect_url") == allowed_url

    for rejected_url in (
        "https://example.invalid/",
        "http://localhost:8080/",
    ):
        with pytest.raises(ValueError, match="disallowed_redirect_host_redirect_url"):
            billing._validate_redirect_url(rejected_url, "redirect_url")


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


def test_stripe_compose_and_dotenv_defaults_valid_public_urls_and_prices(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify Compose & .env.example wire non-.local redirect URLs and STRIPE_PRICE_FIELDIT_* vars."""
    from backend import billing, db

    compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    dotenv_text = DOTENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    env_map = parse_compose_service_environment(compose_text, "spatialops-flightdeck")
    dotenv_map = parse_dotenv_example_keys(dotenv_text)

    for url_key in ("STRIPE_INVOICE_SUCCESS_URL", "STRIPE_INVOICE_CANCEL_URL"):
        compose_expr = env_map[url_key]
        assert ".local" not in compose_expr.lower(), f"{url_key} in docker-compose.yml must not use .local: {compose_expr!r}"
        assert "FLIGHTDECK_SUBDOMAIN_BASE" in compose_expr, (
            f"{url_key} in docker-compose.yml must derive its default from FLIGHTDECK_SUBDOMAIN_BASE: {compose_expr!r}"
        )
        # Resolve Compose default expression and verify its hostname is allowed under _is_disallowed_redirect_host.
        from scripts import check_mvp_readiness as readiness

        resolved_compose_default = readiness._resolve_compose_default_value(url_key, compose_expr)
        if resolved_compose_default:
            validated_compose = billing._validate_redirect_url(resolved_compose_default, url_key.lower())
            assert validated_compose == resolved_compose_default

        dotenv_val = dotenv_map[url_key]
        assert ".local" not in dotenv_val.lower(), f"{url_key} in .env.example must not use .local: {dotenv_val!r}"
        validated = billing._validate_redirect_url(dotenv_val, url_key.lower())
        assert validated == dotenv_val

    for stripe_optional_key in (
        "STRIPE_PRICE_FIELDIT_STARTER",
        "STRIPE_PRICE_FIELDIT_PRO",
        "STRIPE_PRICE_FIELDIT_ENTERPRISE",
        "STRIPE_TENANT_SECRET_KEYS_JSON",
        "STRIPE_TENANT_WEBHOOK_SECRETS_JSON",
    ):
        assert stripe_optional_key in env_map, f"{stripe_optional_key} missing from docker-compose.yml spatialops-flightdeck"
        assert env_map[stripe_optional_key] == f"${{{stripe_optional_key}:-}}", (
            f"Unexpected Compose expression for {stripe_optional_key}: {env_map[stripe_optional_key]!r}"
        )
        assert stripe_optional_key in dotenv_map, f"{stripe_optional_key} missing from .env.example"
        assert not billing._is_placeholder_stripe_price(dotenv_map[stripe_optional_key]), (
            f"{stripe_optional_key} in .env.example must not be a placeholder price ID"
        )

    # Confirm create_matter_payment_link accepts .env.example redirect defaults without HTTP 400
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "flightdeck.db"
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_file))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for db_mod in {db, billing.db}:
        monkeypatch.setattr(db_mod, "DATA_DIR", str(data_dir))
        monkeypatch.setattr(db_mod, "DB_PATH", str(db_file))
        monkeypatch.setattr(db_mod, "is_postgres_enabled", lambda: False)
        db_mod.init_db()

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_compose_parity")
    monkeypatch.setenv("STRIPE_INVOICE_SUCCESS_URL", dotenv_map["STRIPE_INVOICE_SUCCESS_URL"])
    monkeypatch.setenv("STRIPE_INVOICE_CANCEL_URL", dotenv_map["STRIPE_INVOICE_CANCEL_URL"])
    captured: list[dict[str, Any]] = []

    def _fake_stripe_post(path: str, params: dict[str, Any], *, api_key_override: str | None = None) -> tuple[bool, int, dict[str, Any]]:
        captured.append({"path": path, "params": dict(params), "api_key": api_key_override})
        return True, 200, {"id": "cs_test_parity_1", "url": "https://checkout.stripe.com/c/pay/cs_test_parity_1"}

    monkeypatch.setattr(billing, "stripe_api_post", _fake_stripe_post)
    code, res = billing.create_matter_payment_link(
        tenant_id="internal",
        matter_id="MAT-20261229-101",
        amount_usd=199.0,
        description="Invoice MAT-20261229-101",
    )
    assert code == 200
    assert res["ok"] is True
    assert captured[0]["params"]["success_url"] == dotenv_map["STRIPE_INVOICE_SUCCESS_URL"]
    assert captured[0]["params"]["cancel_url"] == dotenv_map["STRIPE_INVOICE_CANCEL_URL"]


def test_cloudflare_webhook_bypass_covers_global_and_per_tenant_paths() -> None:
    """Verify Cloudflare Access bypass and non-POST WAF block cover /api/billing/webhook and /api/billing/webhook/*."""
    manifest = json.loads(CLOUDFLARE_BYPASS_PATH.read_text(encoding="utf-8"))
    readme_text = CLOUDFLARE_README_PATH.read_text(encoding="utf-8")

    assert manifest["target_path"] == "/api/billing/webhook"
    assert manifest["target_paths"] == ["/api/billing/webhook", "/api/billing/webhook/*"]
    assert manifest["allowed_methods"] == ["POST"]

    app_cfg = manifest["cloudflare_access_application"]
    assert app_cfg["domain"].endswith("/api/billing/webhook")
    assert app_cfg["self_hosted_domains"] == [
        "<FLIGHTDECK_HOSTNAME>/api/billing/webhook",
        "<FLIGHTDECK_HOSTNAME>/api/billing/webhook/*",
    ]
    assert manifest["cloudflare_access_policy"]["decision"] == "bypass"

    waf_expr = manifest["recommended_waf_custom_rule"]["expression"]
    assert 'http.request.uri.path eq "/api/billing/webhook"' in waf_expr
    assert 'starts_with(http.request.uri.path, "/api/billing/webhook/")' in waf_expr
    assert 'http.request.method ne "POST"' in waf_expr

    protected = set(manifest["security_controls"]["protected_routes_unchanged"])
    for route in ("/", "/api/billing/status", "/api/billing/checkout", "/api/billing/portal", "/api/*"):
        assert route in protected

    assert "/api/billing/webhook/*" in readme_text
    assert 'starts_with(http.request.uri.path, "/api/billing/webhook/")' in readme_text


class _SimulatedPgRlsCursor:
    def __init__(self, rows: list[dict[str, Any]], *, rowcount: int | None = None) -> None:
        self._rows = [dict(r) for r in rows]
        self.rowcount = len(self._rows) if rowcount is None else rowcount

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _SimulatedTenantBrandsRlsPg:
    """In-memory PostgreSQL FORCE ROW LEVEL SECURITY simulator for tenant_brands CRUD."""

    def __init__(self) -> None:
        self.brands: dict[str, dict[str, Any]] = {}
        self.tx_scopes: list[str] = []

    @contextlib.contextmanager
    def pg_transaction(self, tenant_id: str | None = None, *, dsn: str | None = None) -> Iterator[Any]:
        active_tid = str(tenant_id or "").strip()
        self.tx_scopes.append(active_tid)
        sim = self

        class _Conn:
            def execute(self, sql: str, params: Any = None) -> _SimulatedPgRlsCursor:
                norm = " ".join(sql.split())
                p = tuple(params or ())

                if "FROM list_tenant_brands_admin()" in norm:
                    rows = sorted(sim.brands.values(), key=lambda r: r["subdomain_slug"])
                    return _SimulatedPgRlsCursor(rows)

                if norm.startswith("INSERT INTO tenant_brands"):
                    slug, row_tid = p[0], p[1]
                    if row_tid != active_tid:
                        raise PermissionError(f"RLS WITH CHECK violation: {row_tid!r} != {active_tid!r}")
                    existing = sim.brands.get(slug)
                    if existing is not None and existing["tenant_id"] != active_tid:
                        raise PermissionError(
                            f"RLS USING violation on ON CONFLICT UPDATE: {existing['tenant_id']!r} != {active_tid!r}"
                        )
                    sim.brands[slug] = {
                        "subdomain_slug": p[0],
                        "tenant_id": p[1],
                        "entity": p[2],
                        "display_name": p[3],
                        "tagline": p[4],
                        "issuer_line": p[5],
                        "logo_path": p[6],
                        "logo_mime": p[7],
                        "primary_color": p[8],
                        "background_color": p[9],
                        "accent_color": p[10],
                        "panel_color": p[11],
                        "masthead_text_color": p[12],
                        "rule_color": p[13],
                        "muted_color": p[14],
                        "text_color": p[15],
                        "font_heading": p[16],
                        "font_body": p[17],
                        "font_mono": p[18],
                        "font_caption": p[19],
                        "website_enabled": p[20],
                        "site_title": p[21],
                        "site_description": p[22],
                        "base_url": p[23],
                        "index_body": p[24],
                        "studio_kit_json": p[25],
                        "site_enabled": p[26],
                        "site_config_json": p[27],
                        "created_at": existing["created_at"] if existing else p[28],
                        "updated_at": p[29],
                    }
                    return _SimulatedPgRlsCursor([], rowcount=1)

                visible = [r for r in sim.brands.values() if r["tenant_id"] == active_tid]

                if norm.startswith("UPDATE tenant_brands SET site_enabled"):
                    eff_enabled, eff_cfg, eff_kit, now, target_slug = p
                    row = next((r for r in visible if r["subdomain_slug"] == target_slug), None)
                    if row is None:
                        return _SimulatedPgRlsCursor([], rowcount=0)
                    row["site_enabled"] = eff_enabled
                    row["site_config_json"] = eff_cfg
                    row["studio_kit_json"] = eff_kit
                    row["updated_at"] = now
                    return _SimulatedPgRlsCursor([], rowcount=1)

                if norm.startswith("UPDATE tenant_brands SET logo_path"):
                    if "studio_kit_json = %s" in norm:
                        logo_path, logo_mime, kit_json, now, target_slug = p
                    else:
                        logo_path, logo_mime, now, target_slug = p
                        kit_json = None
                    row = next((r for r in visible if r["subdomain_slug"] == target_slug), None)
                    if row is None:
                        return _SimulatedPgRlsCursor([], rowcount=0)
                    row["logo_path"] = logo_path
                    row["logo_mime"] = logo_mime
                    if kit_json is not None:
                        row["studio_kit_json"] = kit_json
                    row["updated_at"] = now
                    return _SimulatedPgRlsCursor([], rowcount=1)

                if norm.startswith("DELETE FROM tenant_brands"):
                    if "WHERE tenant_id = %s OR subdomain_slug = %s OR subdomain_slug = %s" in norm:
                        tid_q, slug_q, can_q = p
                        to_del = [
                            r["subdomain_slug"]
                            for r in visible
                            if r["tenant_id"] == tid_q or r["subdomain_slug"] in {slug_q, can_q}
                        ]
                    else:
                        slug_q, tid_q = p[0], p[1] if len(p) > 1 else p[0]
                        to_del = [
                            r["subdomain_slug"]
                            for r in visible
                            if r["subdomain_slug"] == slug_q or r["tenant_id"] == tid_q
                        ]
                    for k in to_del:
                        sim.brands.pop(k, None)
                    return _SimulatedPgRlsCursor([], rowcount=len(to_del))

                if "FROM tenant_brands" in norm:
                    if "WHERE tenant_id = %s OR subdomain_slug = %s OR subdomain_slug = %s" in norm:
                        ident, _, can_slug = p[0], p[1], p[2]
                        matched = [
                            r
                            for r in visible
                            if r["tenant_id"] == ident or r["subdomain_slug"] in {ident, can_slug}
                        ]
                        matched.sort(key=lambda r: r["subdomain_slug"])
                        return _SimulatedPgRlsCursor(matched)
                    if "WHERE subdomain_slug = %s OR tenant_id = %s" in norm or "WHERE tenant_id = %s OR subdomain_slug = %s" in norm:
                        ident = p[0]
                        matched = [
                            r
                            for r in visible
                            if r["subdomain_slug"] == ident or r["tenant_id"] == ident
                        ]
                        matched.sort(key=lambda r: r["subdomain_slug"])
                        return _SimulatedPgRlsCursor(matched)
                    if "WHERE subdomain_slug = %s" in norm:
                        slug_q = p[0]
                        matched = [r for r in visible if r["subdomain_slug"] == slug_q]
                        return _SimulatedPgRlsCursor(matched)

                raise AssertionError(f"Unhandled SQL in RLS simulator: {norm}")

        yield _Conn()


def _sample_brand_cfg(display_name: str, *, primary: str = "#0EA5E9") -> dict[str, Any]:
    return {
        "entity": "it_whitelabel",
        "display_name": display_name,
        "tagline": "Managed Field Services",
        "issuer_line": f"ISSUED BY {display_name.upper()}",
        "logo_path": "",
        "primary": primary,
        "background": "#0B1120",
        "accent": "#F59E0B",
        "panel": "#111827",
        "masthead_text": "#F8FAFC",
        "rule": "#334155",
        "muted": "#94A3B8",
        "text": "#E2E8F0",
        "font_heading": "Inter",
        "font_body": "Inter",
        "font_mono": "JetBrains Mono",
        "font_caption": "Inter",
    }


def test_postgres_rls_tenant_brands_crud_canonical_and_legacy_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify tenant_brands CRUD resolves canonical tenant-fieldit-<slug> and legacy bare-slug RLS scopes."""
    from backend import db

    sim = _SimulatedTenantBrandsRlsPg()
    monkeypatch.setattr(db, "is_postgres_enabled", lambda: True)
    monkeypatch.setattr(db, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(db, "pg_transaction", sim.pg_transaction)

    # Seed an unrelated tenant B to assert strict cross-tenant isolation throughout.
    db.upsert_tenant_brand("other-co", _sample_brand_cfg("Other Co"), tenant_id="tenant-fieldit-other-co")

    # 1. Canonical FieldIT tenant: insert with canonical tenant_id, then mutate/list/delete via bare slug.
    created = db.upsert_tenant_brand(
        "acme-field",
        _sample_brand_cfg("Acme Field"),
        tenant_id="tenant-fieldit-acme-field",
    )
    assert created["tenant_id"] == "tenant-fieldit-acme-field"
    assert created["subdomain_slug"] == "acme-field"

    # Upsert without explicit tenant_id must probe canonical scope and avoid RLS InsufficientPrivilege.
    updated = db.upsert_tenant_brand("acme-field", _sample_brand_cfg("Acme Field Updated", primary="#10B981"))
    assert updated["tenant_id"] == "tenant-fieldit-acme-field"
    assert updated["display_name"] == "Acme Field Updated"
    assert updated["primary"] == "#10B981"

    # Site settings update via bare slug succeeds without LookupError.
    site_updated = db.update_tenant_site_settings(
        "acme-field",
        site_enabled=True,
        site_config={"enabled": True, "title": "Acme Field Portal"},
    )
    assert site_updated["tenant_id"] == "tenant-fieldit-acme-field"
    assert site_updated["site_enabled"] is True
    assert site_updated["site_config"]["title"] == "Acme Field Portal"

    # Logo upload via bare slug updates existing canonical row without ON CONFLICT RLS failure.
    logo_updated = db.update_tenant_brand_logo(
        "acme-field",
        "acme-field/logo.png",
        "image/png",
        fallback_config=_sample_brand_cfg("Fallback Should Not Overwrite"),
    )
    assert logo_updated["tenant_id"] == "tenant-fieldit-acme-field"
    assert logo_updated["display_name"] == "Acme Field Updated"
    assert logo_updated["logo_path"] == "acme-field/logo.png"

    # Scoped listing works for both bare slug and canonical tenant_id, never leaking other-co.
    by_bare = db.list_tenant_brands("acme-field")
    by_canonical = db.list_tenant_brands("tenant-fieldit-acme-field")
    assert [r["subdomain_slug"] for r in by_bare] == ["acme-field"]
    assert [r["subdomain_slug"] for r in by_canonical] == ["acme-field"]

    # Delete via bare slug removes canonical row and leaves other-co intact.
    assert db.delete_tenant_brand("acme-field") is True
    assert db.get_tenant_brand("acme-field") is None
    assert db.get_tenant_brand("other-co") is not None

    # 2. Legacy bare-slug tenant (tenant_id == subdomain_slug) continues to work across full CRUD.
    legacy = db.upsert_tenant_brand("legacy-co", _sample_brand_cfg("Legacy Co"))
    assert legacy["tenant_id"] == "legacy-co"
    legacy_site = db.update_tenant_site_settings("legacy-co", site_enabled=True)
    assert legacy_site["site_enabled"] is True
    legacy_logo = db.update_tenant_brand_logo("legacy-co", "legacy-co/logo.png", "image/png")
    assert legacy_logo["logo_path"] == "legacy-co/logo.png"
    assert [r["subdomain_slug"] for r in db.list_tenant_brands("legacy-co")] == ["legacy-co"]
    assert [r["subdomain_slug"] for r in db.list_tenant_brands("tenant-fieldit-legacy-co")] == ["legacy-co"]
    assert db.delete_tenant_brand("tenant-fieldit-legacy-co") is True
    assert db.get_tenant_brand("legacy-co") is None
    assert db.get_tenant_brand("other-co") is not None


def test_per_tenant_stripe_webhook_canonical_matching_and_cross_tenant_rejection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify POST /api/billing/webhook/<slug> resolves canonical secrets, accepts canonical metadata, and blocks cross-tenant with 403."""
    from backend import billing, db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "flightdeck.db"
    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FLIGHTDECK_DB_PATH", str(db_file))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for db_mod in {db, billing.db}:
        monkeypatch.setattr(db_mod, "DATA_DIR", str(data_dir))
        monkeypatch.setattr(db_mod, "DB_PATH", str(db_file))
        monkeypatch.setattr(db_mod, "is_postgres_enabled", lambda: False)
        db_mod.init_db()

    canonical_acme = "tenant-fieldit-acme-it"
    canonical_beta = "tenant-fieldit-beta-co"
    billing.db.create_matter(canonical_acme, matter_id="MAT-20261229-701", entity="FieldIT", isolated=False, nickname="Acme Job")
    billing.db.create_matter(canonical_beta, matter_id="MAT-20261229-702", entity="FieldIT", isolated=False, nickname="Beta Job")

    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_global_must_not_fallback")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET_TENANT_ACME_IT", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET_TENANT_TENANT_FIELDIT_ACME_IT", raising=False)

    def _make_event(event_id: str, tenant_id: str, matter_id: str, payment_kind: str = "deposit") -> bytes:
        return json.dumps(
            {
                "id": event_id,
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": f"cs_{event_id}",
                        "mode": "payment",
                        "payment_status": "paid",
                        "client_reference_id": matter_id,
                        "metadata": {
                            "tenant_id": tenant_id,
                            "matter_id": matter_id,
                            "payment_kind": payment_kind,
                        },
                    }
                },
            }
        ).encode("utf-8")

    # 1. Fail-closed 401 when neither bare nor canonical tenant secret is configured.
    raw_missing = _make_event("evt_canon_missing_1", canonical_acme, "MAT-20261229-701")
    sig_global = billing.build_stripe_signature_header(raw_missing, "whsec_global_must_not_fallback")
    code_miss, res_miss = billing.handle_webhook(raw_missing, sig_global, tenant_slug="acme-it")
    assert code_miss == 401
    assert res_miss["reason"] == "stripe_webhook_secret_not_configured"

    # 2. Canonical secret env var + canonical metadata[tenant_id] on /api/billing/webhook/acme-it -> 200.
    canonical_secret = "whsec_tenant_fieldit_acme_it"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET_TENANT_TENANT_FIELDIT_ACME_IT", canonical_secret)
    raw_ok = _make_event("evt_canon_ok_1", canonical_acme, "MAT-20261229-701", payment_kind="deposit")
    sig_ok = billing.build_stripe_signature_header(raw_ok, canonical_secret)
    code_ok, res_ok = billing.handle_webhook(raw_ok, sig_ok, tenant_slug="acme-it")
    assert code_ok == 200
    assert res_ok["ok"] is True
    assert res_ok["tenant_id"] == canonical_acme
    assert billing.db.get_state(canonical_acme, "MAT-20261229-701")["payment_status"] == "DEPOSIT_PAID"

    # 3. Bare-slug secret env var + canonical metadata[tenant_id] on /api/billing/webhook/acme-it -> 200.
    bare_secret = "whsec_bare_acme_it"
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET_TENANT_TENANT_FIELDIT_ACME_IT", raising=False)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET_TENANT_ACME_IT", bare_secret)
    raw_ok2 = _make_event("evt_canon_ok_2", canonical_acme, "MAT-20261229-701", payment_kind="full")
    sig_ok2 = billing.build_stripe_signature_header(raw_ok2, bare_secret)
    code_ok2, res_ok2 = billing.handle_webhook(raw_ok2, sig_ok2, tenant_slug="acme-it")
    assert code_ok2 == 200
    assert res_ok2["ok"] is True
    assert billing.db.get_state(canonical_acme, "MAT-20261229-701")["payment_status"] == "PAID"

    # 4. Cross-tenant payloads (both canonical beta and bare beta) MUST return 403 and not mutate beta state.
    for cross_tid, evt_id in ((canonical_beta, "evt_cross_canon_1"), ("beta-co", "evt_cross_bare_1")):
        raw_cross = _make_event(evt_id, cross_tid, "MAT-20261229-702", payment_kind="full")
        sig_cross = billing.build_stripe_signature_header(raw_cross, bare_secret)
        code_cross, res_cross = billing.handle_webhook(raw_cross, sig_cross, tenant_slug="acme-it")
        assert code_cross == 403
        assert res_cross["ok"] is False
        assert res_cross["error"] == "webhook_tenant_mismatch"
    assert billing.db.get_state(canonical_beta, "MAT-20261229-702")["payment_status"] == "UNPAID"


def test_readiness_audit_requires_five_stripe_vars_and_rejects_disallowed_redirect_defaults(
    tmp_path: Path,
) -> None:
    """Verify scripts/check_mvp_readiness.py requires all 5 Stripe vars and rejects .local/loopback defaults."""
    from scripts import check_mvp_readiness as readiness

    for required_var in (
        "STRIPE_PRICE_FIELDIT_STARTER",
        "STRIPE_PRICE_FIELDIT_PRO",
        "STRIPE_PRICE_FIELDIT_ENTERPRISE",
        "STRIPE_TENANT_SECRET_KEYS_JSON",
        "STRIPE_TENANT_WEBHOOK_SECRETS_JSON",
    ):
        assert required_var in readiness.CANONICAL_MVP_ENV_VARS

    # Real repo compose passes with all canonical vars wired and zero disallowed redirect defaults.
    real_audit = readiness.audit_compose_env(REPO_ROOT)
    assert real_audit["passed"] is True
    assert real_audit["all_wired"] is True
    assert real_audit["missing_keys"] == []
    assert real_audit["disallowed_redirect_defaults"] == []

    # Synthetic compose with .local and loopback defaults MUST fail audit_compose_env.
    for bad_success, bad_cancel, expected_host in (
        ("https://pay.local/success", "https://pay.local/cancel", "pay.local"),
        ("http://localhost:8080/ok", "https://fieldit.app/?payment=canceled", "localhost"),
        ("https://127.0.0.1/ok", "https://fieldit.app/?payment=canceled", "127.0.0.1"),
    ):
        env_lines = []
        for key in readiness.CANONICAL_MVP_ENV_VARS:
            if key == "STRIPE_INVOICE_SUCCESS_URL":
                env_lines.append(f"      - {key}=${{{key}:-{bad_success}}}")
            elif key == "STRIPE_INVOICE_CANCEL_URL":
                env_lines.append(f"      - {key}=${{{key}:-{bad_cancel}}}")
            else:
                env_lines.append(f"      - {key}=${{{key}:-}}")
        (tmp_path / "docker-compose.yml").write_text(
            "services:\n  spatialops-flightdeck:\n    environment:\n" + "\n".join(env_lines) + "\n",
            encoding="utf-8",
        )
        bad_audit = readiness.audit_compose_env(tmp_path)
        assert bad_audit["passed"] is False
        assert bad_audit["disallowed_redirect_defaults"]
        assert any(item["host"] == expected_host for item in bad_audit["disallowed_redirect_defaults"])
