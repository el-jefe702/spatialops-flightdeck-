#!/usr/bin/env python3
"""Read-only MVP readiness audit helper for the Deliver Live MVP loop.

Performs four non-destructive checks against a SpatialOps FlightDeck checkout:
1. Static guardrails audit (runs the 4 canonical static guardrail scripts).
2. Docker Compose MVP environment variable wiring audit (canonical env vars
   under services.spatialops-flightdeck.environment, parsed with stdlib only;
   never reads, stores, or outputs secret values).
3. Service Worker precache budget audit (extracts PRECACHE_URLS from
   stitch_spatialops_flightdeck_dashboard/sw.js and verifies file existence
   plus raw <= 780,000 B and gzip-1 <= 230,000 B budgets).
4. n8n webhook domain alignment audit (verifies configured n8n webhook URL
   hosts match the effective exact-host SSRF allowlist using hostnames only;
   never reads, stores, or outputs secrets, tokens, credentials, or queries).
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import gzip
import ipaddress
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import urllib.parse
from typing import Any

STATIC_GUARDRAIL_SCRIPTS: tuple[str, ...] = (
    "scripts/ast_quality_audit.py",
    "scripts/check_encoding.py",
    "scripts/lint_n8n_workflows.py",
    "scripts/check_n8n_drift.py",
)

CANONICAL_MVP_ENV_VARS: tuple[str, ...] = (
    "DATABASE_URL",
    "S3_ENDPOINT_URL",
    "S3_BUCKET",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "QDRANT_URL",
    "QDRANT_API_KEY",
    "REQUIRE_CF_ACCESS_JWT",
    "CF_ACCESS_TEAM_DOMAIN",
    "CF_ACCESS_AUD",
    "OIDC_ISSUER",
    "OIDC_AUDIENCE",
    "OIDC_JWKS_URL",
    "TELEGRAM_BOT_TOKEN",
    "N8N_BASE_URL",
    "N8N_PUSH_WEBHOOK_URL",
    "N8N_INTERNAL_SERVICE_TOKEN",
    "N8N_WEBHOOK_TOKEN",
    "N8N_BILLING_CHECKOUT_PORTAL_URL",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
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
    "GDRIVE_ACCESS_TOKEN",
    "GDRIVE_ROOT_FOLDER_ID",
    "GMAIL_ACCESS_TOKEN",
    "FLIGHTDECK_SUBDOMAIN_BASE",
    "FLIGHTDECK_TENANTS_DIR",
    "ZOLA_ENABLED",
)

COMPOSE_TARGET_SERVICE = "spatialops-flightdeck"
STRIPE_INVOICE_REDIRECT_ENV_VARS: tuple[str, ...] = (
    "STRIPE_INVOICE_SUCCESS_URL",
    "STRIPE_INVOICE_CANCEL_URL",
    "FLIGHTDECK_PUBLIC_URL",
)
DEFAULT_N8N_ALLOWED_HOSTS: tuple[str, ...] = ("n8n.spatialops.llc",)
N8N_WEBHOOK_URL_ENV_VARS: tuple[str, ...] = (
    "N8N_BASE_URL",
    "N8N_PUSH_WEBHOOK_URL",
    "N8N_BILLING_CHECKOUT_PORTAL_URL",
)
N8N_WEBHOOK_ALLOWED_HOSTS_ENV_VAR = "N8N_WEBHOOK_ALLOWED_HOSTS"
LIVE_N8N_WEBHOOK_URL_ENV_VARS: tuple[str, ...] = (
    "N8N_WEBHOOK_URL",
    "WEBHOOK_URL",
)
_DISALLOWED_N8N_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "instance-data",
        "host.docker.internal",
    }
)
_DISALLOWED_N8N_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")
_VALID_EXACT_HOST_RE = re.compile(r"^[a-z0-9.-]+$")
SW_RELATIVE_PATH = pathlib.Path("stitch_spatialops_flightdeck_dashboard") / "sw.js"
SW_DASHBOARD_DIR = pathlib.Path("stitch_spatialops_flightdeck_dashboard")
SW_PRECACHE_EXPECTED_COUNT = 10
SW_PRECACHE_RAW_LIMIT_BYTES = 780_000
SW_PRECACHE_GZIP1_LIMIT_BYTES = 230_000

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAPPING_KEY_RE = re.compile(r"""^["']?([A-Za-z_][A-Za-z0-9_]*)["']?\s*:""")
_INNER_COMPOSE_DEFAULT_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?-([^{}]*)\}")
_PRECACHE_ARRAY_RE = re.compile(
    r"(?:const|let|var)\s+PRECACHE_URLS\s*=\s*\[(.*?)\];",
    re.DOTALL,
)
_JS_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_JS_LINE_COMMENT_RE = re.compile(r"//[^\n]*")
_JS_STRING_LITERAL_RE = re.compile(r"""['"]([^'"]+)['"]""")


def _default_repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[1]


def _concise_diagnostic(stderr: str, stdout: str, max_chars: int = 240) -> str:
    """Return a concise single-line diagnostic excerpt from process output."""
    raw = (stderr or "").strip() or (stdout or "").strip()
    if not raw:
        return ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    joined = " | ".join(lines[:3])
    if len(joined) > max_chars:
        return joined[: max_chars - 3].rstrip() + "..."
    return joined


def run_static_guardrails(
    repo_root: pathlib.Path,
    *,
    skip: bool = False,
    scripts: tuple[str, ...] = STATIC_GUARDRAIL_SCRIPTS,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Run all configured static guardrail scripts using sys.executable."""
    total = len(scripts)
    if skip:
        return {
            "skipped": True,
            "passed": True,
            "passing": 0,
            "total": total,
            "pass_rate_pct": None,
            "checks": [],
        }

    checks: list[dict[str, Any]] = []
    passing = 0

    for rel_script in scripts:
        script_path = repo_root / rel_script
        if not script_path.is_file():
            checks.append(
                {
                    "script": rel_script,
                    "passed": False,
                    "returncode": None,
                    "diagnostic": f"Script not found: {rel_script}",
                }
            )
            continue

        try:
            proc = subprocess.run(
                [sys.executable, str(script_path)],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            checks.append(
                {
                    "script": rel_script,
                    "passed": False,
                    "returncode": None,
                    "diagnostic": f"Timed out after {timeout_seconds}s",
                }
            )
            continue
        except OSError as exc:
            checks.append(
                {
                    "script": rel_script,
                    "passed": False,
                    "returncode": None,
                    "diagnostic": f"Failed to execute: {exc}",
                }
            )
            continue

        ok = proc.returncode == 0
        if ok:
            passing += 1
        diag = "" if ok else _concise_diagnostic(proc.stderr, proc.stdout)
        checks.append(
            {
                "script": rel_script,
                "passed": ok,
                "returncode": proc.returncode,
                "diagnostic": diag,
            }
        )

    pass_rate = round((passing / total) * 100.0, 1) if total > 0 else 100.0
    return {
        "skipped": False,
        "passed": passing == total,
        "passing": passing,
        "total": total,
        "pass_rate_pct": pass_rate,
        "checks": checks,
    }


def _line_indent(line: str) -> int:
    expanded = line.expandtabs(2)
    return len(expanded) - len(expanded.lstrip(" "))


def _extract_list_env_key(item_body: str) -> str | None:
    """Extract only the environment variable key name from a YAML list entry."""
    text = item_body.strip()
    if not text:
        return None

    if text[0] in ("'", '"'):
        quote = text[0]
        end_idx = text.find(quote, 1)
        inner = text[1:end_idx] if end_idx != -1 else text[1:]
        candidate = inner.split("=", 1)[0].strip()
    else:
        if "=" in text:
            candidate = text.split("=", 1)[0].strip()
        else:
            candidate = text.split("#", 1)[0].strip()

    if _ENV_KEY_RE.match(candidate):
        return candidate
    return None


def _extract_mapping_env_key(stripped_line: str) -> str | None:
    """Extract only the environment variable key name from a YAML mapping entry."""
    match = _MAPPING_KEY_RE.match(stripped_line)
    if match:
        return match.group(1)
    return None


def parse_compose_service_env_keys(
    compose_text: str,
    service_name: str = COMPOSE_TARGET_SERVICE,
) -> tuple[bool, set[str]]:
    """Parse services.<service_name>.environment keys from docker-compose.yml.

    Returns (section_found, env_keys). Only key names are extracted; values are
    discarded immediately and never returned.
    """
    lines = compose_text.splitlines()
    in_services = False
    services_indent = -1
    in_target_service = False
    service_indent = -1
    in_env = False
    env_indent = -1
    env_item_indent: int | None = None
    section_found = False
    keys: set[str] = set()

    service_header_re = re.compile(
        rf"""^["']?{re.escape(service_name)}["']?\s*:\s*(?:#.*)?$"""
    )

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = _line_indent(raw_line)

        if in_env:
            if indent < env_indent:
                break
            if indent == env_indent and not (stripped == "-" or stripped.startswith("- ")):
                break

            if env_item_indent is None:
                env_item_indent = indent
            elif indent > env_item_indent:
                # Ignore nested multiline scalar continuation lines.
                continue

            if stripped == "-":
                continue
            if stripped.startswith("- "):
                key = _extract_list_env_key(stripped[2:])
                if key is not None:
                    keys.add(key)
            else:
                key = _extract_mapping_env_key(stripped)
                if key is not None:
                    keys.add(key)
            continue

        if not in_services:
            if re.match(r"^services\s*:\s*(?:#.*)?$", stripped):
                in_services = True
                services_indent = indent
            continue

        if indent <= services_indent:
            in_services = False
            in_target_service = False
            continue

        if not in_target_service:
            if service_header_re.match(stripped):
                in_target_service = True
                service_indent = indent
            continue

        if indent <= service_indent:
            in_target_service = False
            continue

        env_inline_empty = re.match(r"^environment\s*:\s*(?:\{\s*\}|\[\s*\])\s*(?:#.*)?$", stripped)
        if env_inline_empty:
            section_found = True
            break

        if re.match(r"^environment\s*:\s*(?:#.*)?$", stripped):
            in_env = True
            env_indent = indent
            section_found = True

    return section_found, keys


def _extract_list_env_entry(item_body: str) -> tuple[str | None, str]:
    """Extract (key, raw_value) from a YAML list entry."""
    text = item_body.strip()
    if not text:
        return None, ""

    if text[0] in ("'", '"'):
        quote = text[0]
        end_idx = text.find(quote, 1)
        inner = text[1:end_idx] if end_idx != -1 else text[1:]
        if "=" in inner:
            candidate, raw_val = inner.split("=", 1)
            candidate = candidate.strip()
            raw_val = raw_val.strip()
        else:
            candidate, raw_val = inner.strip(), ""
    else:
        if "=" in text:
            candidate, raw_val = text.split("=", 1)
            candidate = candidate.strip()
            raw_val = raw_val.split("#", 1)[0].strip()
        else:
            candidate = text.split("#", 1)[0].strip()
            raw_val = ""

    if _ENV_KEY_RE.match(candidate):
        return candidate, raw_val
    return None, ""


def _extract_mapping_env_entry(stripped_line: str) -> tuple[str | None, str]:
    """Extract (key, raw_value) from a YAML mapping entry."""
    match = _MAPPING_KEY_RE.match(stripped_line)
    if not match:
        return None, ""
    key = match.group(1)
    rest = stripped_line[match.end() :].strip()
    if not rest or rest.startswith("#"):
        return key, ""
    if rest[0] in ("'", '"'):
        quote = rest[0]
        end_idx = rest.find(quote, 1)
        raw_val = rest[1:end_idx] if end_idx != -1 else rest[1:]
    else:
        raw_val = rest.split("#", 1)[0].strip()
    return key, raw_val.strip()


def _resolve_compose_default_value(key: str, raw_expr: str) -> str:
    """Resolve the effective default value for a Compose env expression (e.g. `${KEY:-default}`)."""
    expr = raw_expr.strip()
    if not expr:
        return ""
    for prefix in (f"${{{key}:-", f"${{{key}-"):
        if expr.startswith(prefix) and expr.endswith("}"):
            expr = expr[len(prefix) : -1].strip()
            break
    # Resolve nested `${VAR:-default}` expressions iteratively.
    for _ in range(5):
        updated = _INNER_COMPOSE_DEFAULT_RE.sub(r"\1", expr)
        if updated == expr:
            break
        expr = updated
    return expr.strip()


def _is_disallowed_redirect_host(hostname: str) -> bool:
    """Mirror backend/billing.py:_is_disallowed_redirect_host using stdlib only."""
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return True
    if host == "localhost" or host.endswith(".localhost") or host == "local" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_unspecified or ip.is_link_local:
            return True
    except ValueError:
        return False
    return False


def _extract_compose_service_env_exprs(
    compose_text: str,
    service_name: str,
    target_keys: set[str] | frozenset[str],
) -> dict[str, str]:
    """Extract raw Compose expressions only for the specified non-secret env keys."""
    lines = compose_text.splitlines()
    in_services = False
    services_indent = -1
    in_target_service = False
    service_indent = -1
    in_env = False
    env_indent = -1
    env_item_indent: int | None = None
    matched_exprs: dict[str, str] = {}

    service_header_re = re.compile(
        rf"""^["']?{re.escape(service_name)}["']?\s*:\s*(?:#.*)?$"""
    )

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = _line_indent(raw_line)

        if in_env:
            if indent < env_indent:
                break
            if indent == env_indent and not (stripped == "-" or stripped.startswith("- ")):
                break
            if env_item_indent is None:
                env_item_indent = indent
            elif indent > env_item_indent:
                continue
            if stripped == "-":
                continue
            if stripped.startswith("- "):
                key, raw_val = _extract_list_env_entry(stripped[2:])
            else:
                key, raw_val = _extract_mapping_env_entry(stripped)
            if key is not None and key in target_keys:
                matched_exprs[key] = raw_val
            continue

        if not in_services:
            if re.match(r"^services\s*:\s*(?:#.*)?$", stripped):
                in_services = True
                services_indent = indent
            continue
        if indent <= services_indent:
            in_services = False
            in_target_service = False
            continue
        if not in_target_service:
            if service_header_re.match(stripped):
                in_target_service = True
                service_indent = indent
            continue
        if indent <= service_indent:
            in_target_service = False
            continue
        if re.match(r"^environment\s*:\s*(?:\{\s*\}|\[\s*\])\s*(?:#.*)?$", stripped):
            break
        if re.match(r"^environment\s*:\s*(?:#.*)?$", stripped):
            in_env = True
            env_indent = indent

    return matched_exprs


def _audit_compose_redirect_defaults(
    compose_text: str,
    service_name: str = COMPOSE_TARGET_SERVICE,
    redirect_vars: tuple[str, ...] = STRIPE_INVOICE_REDIRECT_ENV_VARS,
) -> list[dict[str, str]]:
    """Audit non-secret Stripe invoice redirect default URLs in docker-compose.yml.

    Only inspects entries whose key is in `redirect_vars`; secret values are never
    stored or returned.
    """
    redirect_exprs = _extract_compose_service_env_exprs(
        compose_text,
        service_name=service_name,
        target_keys=set(redirect_vars),
    )

    disallowed: list[dict[str, str]] = []
    for key in redirect_vars:
        if key not in redirect_exprs:
            continue
        default_val = _resolve_compose_default_value(key, redirect_exprs[key])
        if not default_val:
            continue
        parsed = urllib.parse.urlsplit(default_val)
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme.lower() not in ("http", "https") or _is_disallowed_redirect_host(host):
            disallowed.append({"key": key, "host": host or "<invalid>"})
    return disallowed


def _parse_n8n_ip_literal(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(hostname))
    except OSError:
        return None


def _is_disallowed_n8n_host(hostname: str) -> bool:
    """Reject wildcards, internal hostnames, and private/loopback/non-global IP literals."""
    host = hostname.strip().lower().rstrip(".")
    if not host or "*" in host:
        return True
    if host in _DISALLOWED_N8N_HOSTNAMES or any(host.endswith(suf) for suf in _DISALLOWED_N8N_SUFFIXES):
        return True
    ip_obj = _parse_n8n_ip_literal(host)
    if ip_obj is not None:
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
            or not ip_obj.is_global
        )
    return _VALID_EXACT_HOST_RE.fullmatch(host) is None


def _parse_n8n_allowed_hosts(raw_allowlist: str) -> tuple[list[str], list[str], str]:
    """Parse exact-host SSRF allowlist; fall back to DEFAULT_N8N_ALLOWED_HOSTS when blank."""
    cleaned = raw_allowlist.strip()
    if not cleaned:
        return list(DEFAULT_N8N_ALLOWED_HOSTS), [], "default"

    valid_hosts: list[str] = []
    invalid_hosts: list[str] = []
    for raw_item in cleaned.split(","):
        token = raw_item.strip().lower().rstrip(".")
        if not token:
            continue
        if any(bad in token for bad in ("://", "@", "?", "#", "/", " ", "\t", "\r", "\n", "\x00")):
            invalid_hosts.append("<invalid>")
            continue
        if _is_disallowed_n8n_host(token):
            invalid_hosts.append(token)
            continue
        if token not in valid_hosts:
            valid_hosts.append(token)

    if not valid_hosts and not invalid_hosts:
        invalid_hosts.append("<invalid>")
    return valid_hosts, invalid_hosts, "configured"


def _validate_n8n_webhook_url_host(
    key: str,
    raw_url: str,
    allowed_hosts: set[str],
) -> tuple[dict[str, str], dict[str, str] | None]:
    """Validate a single n8n URL against HTTPS and exact-host SSRF rules (hostnames only)."""
    cleaned = raw_url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00", " ", "\t")):
        entry = {"key": key, "host": "<invalid>", "status": "FAIL", "reason": "invalid_url"}
        return entry, {"key": key, "host": "<invalid>", "reason": "invalid_url"}

    parsed = urllib.parse.urlsplit(cleaned)
    try:
        _ = parsed.port
    except ValueError:
        entry = {"key": key, "host": "<invalid>", "status": "FAIL", "reason": "invalid_url"}
        return entry, {"key": key, "host": "<invalid>", "reason": "invalid_url"}

    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    safe_host = host if (host and not any(ch in host for ch in ("@", "?", "#", "/", " ", "\t"))) else "<invalid>"

    reason = ""
    if parsed.username is not None or parsed.password is not None:
        reason = "embedded_credentials"
    elif not host:
        reason = "invalid_url"
    elif scheme != "https":
        reason = "non_https_scheme"
    elif _is_disallowed_n8n_host(host):
        reason = "disallowed_host"
    elif host not in allowed_hosts:
        reason = "host_not_allowlisted"

    if reason:
        entry = {"key": key, "host": safe_host, "status": "FAIL", "reason": reason}
        return entry, {"key": key, "host": safe_host, "reason": reason}
    return {"key": key, "host": safe_host, "status": "PASS", "reason": ""}, None


def audit_n8n_webhook_domains(
    repo_root: pathlib.Path,
    *,
    service_name: str = COMPOSE_TARGET_SERVICE,
    n8n_webhook_url: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Audit configured n8n webhook URL hosts against the effective exact-host SSRF allowlist.

    Only inspects non-secret n8n URL and allowlist variables; never reads, stores,
    or emits secrets, tokens, embedded credentials, paths, or query strings.
    """
    runtime_env: Mapping[str, str] = os.environ if env is None else env
    compose_defaults: dict[str, str] = {}
    compose_path = repo_root / "docker-compose.yml"
    if compose_path.is_file():
        try:
            compose_text = compose_path.read_text(encoding="utf-8")
        except OSError:
            compose_text = ""
        if compose_text:
            target_keys = set(N8N_WEBHOOK_URL_ENV_VARS) | {N8N_WEBHOOK_ALLOWED_HOSTS_ENV_VAR}
            raw_exprs = _extract_compose_service_env_exprs(
                compose_text,
                service_name=service_name,
                target_keys=target_keys,
            )
            for key, raw_expr in raw_exprs.items():
                compose_defaults[key] = _resolve_compose_default_value(key, raw_expr)

    raw_allowlist = str(runtime_env.get(N8N_WEBHOOK_ALLOWED_HOSTS_ENV_VAR, "") or "").strip()
    if not raw_allowlist:
        raw_allowlist = compose_defaults.get(N8N_WEBHOOK_ALLOWED_HOSTS_ENV_VAR, "").strip()

    effective_allowed, invalid_allowlist, allowlist_source = _parse_n8n_allowed_hosts(raw_allowlist)
    allowed_set = set(effective_allowed)

    checked_urls: list[dict[str, str]] = []
    mismatches: list[dict[str, str]] = []

    for key in N8N_WEBHOOK_URL_ENV_VARS:
        raw_val = str(runtime_env.get(key, "") or "").strip()
        if not raw_val:
            raw_val = compose_defaults.get(key, "").strip()
        if not raw_val:
            continue
        entry, mismatch = _validate_n8n_webhook_url_host(key, raw_val, allowed_set)
        checked_urls.append(entry)
        if mismatch is not None:
            mismatches.append(mismatch)

    live_key = ""
    live_url = str(n8n_webhook_url or "").strip()
    if live_url:
        live_key = "WEBHOOK_URL"
    else:
        for env_key in LIVE_N8N_WEBHOOK_URL_ENV_VARS:
            candidate = str(runtime_env.get(env_key, "") or "").strip()
            if candidate:
                live_key = env_key
                live_url = candidate
                break

    if live_url:
        entry, mismatch = _validate_n8n_webhook_url_host(live_key, live_url, allowed_set)
        checked_urls.append(entry)
        if mismatch is not None:
            mismatches.append(mismatch)

    diagnostics: list[str] = []
    if invalid_allowlist:
        diagnostics.append(
            "Invalid N8N_WEBHOOK_ALLOWED_HOSTS entry (exact public hostnames only): "
            + ", ".join(invalid_allowlist)
        )
    if mismatches:
        allowlist_label = ", ".join(effective_allowed) if effective_allowed else "<none>"
        mismatch_summary = ", ".join(
            f"{item['key']} ({item['host']}: {item['reason']})" for item in mismatches
        )
        diagnostics.append(
            f"n8n webhook host mismatch against allowlist [{allowlist_label}]: {mismatch_summary}"
        )

    passed = len(invalid_allowlist) == 0 and len(mismatches) == 0
    return {
        "passed": passed,
        "allowlist_source": allowlist_source,
        "effective_allowed_hosts": effective_allowed,
        "invalid_allowlist_hosts": invalid_allowlist,
        "checked_urls": checked_urls,
        "mismatches": mismatches,
        "diagnostic": "; ".join(diagnostics),
    }


def audit_compose_env(
    repo_root: pathlib.Path,
    *,
    service_name: str = COMPOSE_TARGET_SERVICE,
    expected_vars: tuple[str, ...] = CANONICAL_MVP_ENV_VARS,
) -> dict[str, Any]:
    """Audit docker-compose.yml against the canonical MVP environment variables."""
    compose_path = repo_root / "docker-compose.yml"
    total = len(expected_vars)
    if not compose_path.is_file():
        return {
            "file_found": False,
            "section_found": False,
            "passed": False,
            "all_wired": False,
            "wired_count": 0,
            "total_expected": total,
            "wired_pct": 0.0,
            "wired_keys": [],
            "missing_keys": list(expected_vars),
            "disallowed_redirect_defaults": [],
            "diagnostic": "docker-compose.yml not found",
        }

    try:
        compose_text = compose_path.read_text(encoding="utf-8")
    except OSError as exc:
        return {
            "file_found": False,
            "section_found": False,
            "passed": False,
            "all_wired": False,
            "wired_count": 0,
            "total_expected": total,
            "wired_pct": 0.0,
            "wired_keys": [],
            "missing_keys": list(expected_vars),
            "disallowed_redirect_defaults": [],
            "diagnostic": f"Unable to read docker-compose.yml: {exc}",
        }

    section_found, declared_keys = parse_compose_service_env_keys(
        compose_text,
        service_name=service_name,
    )
    disallowed_redirects = (
        _audit_compose_redirect_defaults(compose_text, service_name=service_name)
        if section_found
        else []
    )
    wired_keys = [var for var in expected_vars if var in declared_keys]
    missing_keys = [var for var in expected_vars if var not in declared_keys]
    wired_count = len(wired_keys)
    wired_pct = round((wired_count / total) * 100.0, 1) if total > 0 else 100.0

    diagnostics: list[str] = []
    if not section_found:
        diagnostics.append(
            f"services.{service_name}.environment section not found in docker-compose.yml"
        )
    if disallowed_redirects:
        bad_summary = ", ".join(f"{item['key']} ({item['host']})" for item in disallowed_redirects)
        diagnostics.append(f"Disallowed invoice redirect default(s): {bad_summary}")

    return {
        "file_found": True,
        "section_found": section_found,
        "passed": section_found and len(disallowed_redirects) == 0,
        "all_wired": section_found and len(missing_keys) == 0,
        "wired_count": wired_count,
        "total_expected": total,
        "wired_pct": wired_pct,
        "wired_keys": wired_keys,
        "missing_keys": missing_keys,
        "disallowed_redirect_defaults": disallowed_redirects,
        "diagnostic": "; ".join(diagnostics),
    }


def extract_precache_urls(sw_source: str) -> list[str]:
    """Extract precache URL strings from PRECACHE_URLS in sw.js."""
    match = _PRECACHE_ARRAY_RE.search(sw_source)
    if match is None:
        return []
    body = _JS_BLOCK_COMMENT_RE.sub("", match.group(1))
    body = _JS_LINE_COMMENT_RE.sub("", body)
    return _JS_STRING_LITERAL_RE.findall(body)


def audit_sw_precache(
    repo_root: pathlib.Path,
    *,
    raw_limit_bytes: int = SW_PRECACHE_RAW_LIMIT_BYTES,
    gzip1_limit_bytes: int = SW_PRECACHE_GZIP1_LIMIT_BYTES,
    expected_url_count: int = SW_PRECACHE_EXPECTED_COUNT,
) -> dict[str, Any]:
    """Audit Service Worker PRECACHE_URLS existence and raw/gzip-1 byte budgets."""
    sw_path = repo_root / SW_RELATIVE_PATH
    dashboard_root = (repo_root / SW_DASHBOARD_DIR).resolve()

    if not sw_path.is_file():
        return {
            "sw_found": False,
            "passed": False,
            "url_count": 0,
            "expected_url_count": expected_url_count,
            "raw_bytes": 0,
            "raw_limit_bytes": raw_limit_bytes,
            "raw_headroom_bytes": raw_limit_bytes,
            "raw_within_budget": False,
            "gzip1_bytes": 0,
            "gzip1_limit_bytes": gzip1_limit_bytes,
            "gzip1_headroom_bytes": gzip1_limit_bytes,
            "gzip1_within_budget": False,
            "missing_urls": [],
            "assets": [],
            "diagnostic": f"Service worker not found: {SW_RELATIVE_PATH.as_posix()}",
        }

    try:
        sw_source = sw_path.read_text(encoding="utf-8")
    except OSError as exc:
        return {
            "sw_found": False,
            "passed": False,
            "url_count": 0,
            "expected_url_count": expected_url_count,
            "raw_bytes": 0,
            "raw_limit_bytes": raw_limit_bytes,
            "raw_headroom_bytes": raw_limit_bytes,
            "raw_within_budget": False,
            "gzip1_bytes": 0,
            "gzip1_limit_bytes": gzip1_limit_bytes,
            "gzip1_headroom_bytes": gzip1_limit_bytes,
            "gzip1_within_budget": False,
            "missing_urls": [],
            "assets": [],
            "diagnostic": f"Unable to read sw.js: {exc}",
        }

    urls = extract_precache_urls(sw_source)
    if not urls:
        return {
            "sw_found": True,
            "passed": False,
            "url_count": 0,
            "expected_url_count": expected_url_count,
            "raw_bytes": 0,
            "raw_limit_bytes": raw_limit_bytes,
            "raw_headroom_bytes": raw_limit_bytes,
            "raw_within_budget": False,
            "gzip1_bytes": 0,
            "gzip1_limit_bytes": gzip1_limit_bytes,
            "gzip1_headroom_bytes": gzip1_limit_bytes,
            "gzip1_within_budget": False,
            "missing_urls": [],
            "assets": [],
            "diagnostic": "PRECACHE_URLS array not found or empty in sw.js",
        }

    raw_total = 0
    gzip1_total = 0
    missing_urls: list[str] = []
    assets: list[dict[str, Any]] = []

    for url in urls:
        path_only = urllib.parse.urlsplit(url).path
        rel = "index.html" if path_only == "/" else path_only.lstrip("/")
        target = (dashboard_root / rel).resolve()
        if not target.is_relative_to(dashboard_root) or not target.is_file():
            missing_urls.append(url)
            assets.append(
                {
                    "url": url,
                    "exists": False,
                    "raw_bytes": 0,
                    "gzip1_bytes": 0,
                }
            )
            continue

        data = target.read_bytes()
        raw_size = len(data)
        gzip1_size = len(gzip.compress(data, compresslevel=1))
        raw_total += raw_size
        gzip1_total += gzip1_size
        assets.append(
            {
                "url": url,
                "exists": True,
                "raw_bytes": raw_size,
                "gzip1_bytes": gzip1_size,
            }
        )

    raw_within_budget = raw_total <= raw_limit_bytes
    gzip1_within_budget = gzip1_total <= gzip1_limit_bytes
    all_exist = len(missing_urls) == 0
    passed = all_exist and raw_within_budget and gzip1_within_budget

    diagnostics: list[str] = []
    if missing_urls:
        diagnostics.append(f"Missing precached URL(s): {', '.join(missing_urls)}")
    if not raw_within_budget:
        diagnostics.append(f"Raw bytes {raw_total} exceed limit {raw_limit_bytes}")
    if not gzip1_within_budget:
        diagnostics.append(f"Gzip-1 bytes {gzip1_total} exceed limit {gzip1_limit_bytes}")

    return {
        "sw_found": True,
        "passed": passed,
        "url_count": len(urls),
        "expected_url_count": expected_url_count,
        "raw_bytes": raw_total,
        "raw_limit_bytes": raw_limit_bytes,
        "raw_headroom_bytes": raw_limit_bytes - raw_total,
        "raw_within_budget": raw_within_budget,
        "gzip1_bytes": gzip1_total,
        "gzip1_limit_bytes": gzip1_limit_bytes,
        "gzip1_headroom_bytes": gzip1_limit_bytes - gzip1_total,
        "gzip1_within_budget": gzip1_within_budget,
        "missing_urls": missing_urls,
        "assets": assets,
        "diagnostic": "; ".join(diagnostics),
    }


def build_report(
    repo_root: pathlib.Path,
    *,
    skip_static: bool = False,
    n8n_webhook_url: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run all readiness checks and assemble a structured report."""
    static_result = run_static_guardrails(repo_root, skip=skip_static)
    compose_result = audit_compose_env(repo_root)
    sw_result = audit_sw_precache(repo_root)
    n8n_result = audit_n8n_webhook_domains(
        repo_root,
        n8n_webhook_url=n8n_webhook_url,
        env=env,
    )

    overall_passed = bool(
        static_result["passed"]
        and compose_result["passed"]
        and sw_result["passed"]
        and n8n_result["passed"]
    )

    return {
        "repo_root": str(repo_root),
        "overall_passed": overall_passed,
        "static_guardrails": static_result,
        "compose_env": compose_result,
        "sw_precache": sw_result,
        "n8n_webhook_domains": n8n_result,
    }


def format_text_report(report: dict[str, Any]) -> str:
    """Format a human-readable summary of the MVP readiness report."""
    lines: list[str] = []
    status_label = "PASS" if report["overall_passed"] else "FAIL"
    lines.append(f"=== SpatialOps FlightDeck MVP Readiness Audit [{status_label}] ===")

    # 1. Static guardrails
    static = report["static_guardrails"]
    lines.append("")
    if static["skipped"]:
        lines.append(f"1. Static Guardrails: SKIPPED (0/{static['total']})")
    else:
        pct = static["pass_rate_pct"]
        static_status = "PASS" if static["passed"] else "FAIL"
        lines.append(
            f"1. Static Guardrails: {static_status} "
            f"({static['passing']}/{static['total']}, {pct:.1f}%)"
        )
        for item in static["checks"]:
            mark = "PASS" if item["passed"] else "FAIL"
            entry = f"   - [{mark}] {item['script']}"
            if item["diagnostic"]:
                entry += f" :: {item['diagnostic']}"
            lines.append(entry)

    # 2. Docker Compose MVP env vars
    compose = report["compose_env"]
    lines.append("")
    if not compose["file_found"] or not compose["section_found"]:
        lines.append(f"2. Docker Compose MVP Env Vars: FAIL :: {compose['diagnostic']}")
    else:
        wiring_status = "COMPLETE" if compose["all_wired"] else "INCOMPLETE"
        lines.append(
            f"2. Docker Compose MVP Env Vars: {wiring_status} "
            f"({compose['wired_count']}/{compose['total_expected']}, {compose['wired_pct']:.1f}%)"
        )
        if compose["missing_keys"]:
            lines.append(f"   - Missing ({len(compose['missing_keys'])}): {', '.join(compose['missing_keys'])}")
        if compose.get("disallowed_redirect_defaults"):
            lines.append(f"   - Diagnostic: {compose['diagnostic']}")

    # 3. Service Worker precache budget
    sw = report["sw_precache"]
    lines.append("")
    sw_status = "PASS" if sw["passed"] else "FAIL"
    lines.append(
        f"3. Service Worker Precache Budget: {sw_status} "
        f"({sw['url_count']}/{sw['expected_url_count']} URLs)"
    )
    if sw["sw_found"] and sw["url_count"] > 0:
        lines.append(
            f"   - Raw bytes:    {sw['raw_bytes']:,} / {sw['raw_limit_bytes']:,} B "
            f"(headroom: {sw['raw_headroom_bytes']:,} B)"
        )
        lines.append(
            f"   - Gzip-1 bytes: {sw['gzip1_bytes']:,} / {sw['gzip1_limit_bytes']:,} B "
            f"(headroom: {sw['gzip1_headroom_bytes']:,} B)"
        )
    if sw["diagnostic"]:
        lines.append(f"   - Diagnostic: {sw['diagnostic']}")

    # 4. n8n webhook domain alignment
    n8n = report.get("n8n_webhook_domains")
    if isinstance(n8n, dict):
        lines.append("")
        n8n_status = "PASS" if n8n["passed"] else "FAIL"
        allowlist_str = ", ".join(n8n["effective_allowed_hosts"]) or "<none>"
        lines.append(
            f"4. n8n Webhook Domain Alignment: {n8n_status} "
            f"(allowlist [{n8n['allowlist_source']}]: {allowlist_str})"
        )
        for item in n8n["checked_urls"]:
            entry = f"   - [{item['status']}] {item['key']} -> {item['host']}"
            if item.get("reason"):
                entry += f" ({item['reason']})"
            lines.append(entry)
        if n8n["diagnostic"]:
            lines.append(f"   - Diagnostic: {n8n['diagnostic']}")

    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only MVP readiness audit for SpatialOps FlightDeck.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--skip-static",
        action="store_true",
        help="Skip running the 4 static guardrail subprocesses.",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Always exit 0 even when checks fail (informational mode).",
    )
    parser.add_argument(
        "--repo-root",
        type=pathlib.Path,
        default=None,
        help="Optional path to the repository root (defaults to parent of scripts/).",
    )
    parser.add_argument(
        "--n8n-webhook-url",
        type=str,
        default=None,
        help="Optional live n8n WEBHOOK_URL to validate against the effective SSRF allowlist.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve() if args.repo_root is not None else _default_repo_root()

    report = build_report(
        repo_root,
        skip_static=args.skip_static,
        n8n_webhook_url=args.n8n_webhook_url,
    )

    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=False))
    else:
        print(format_text_report(report))

    if args.report_only:
        return 0
    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
