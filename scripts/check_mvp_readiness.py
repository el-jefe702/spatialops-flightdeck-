#!/usr/bin/env python3
"""Read-only MVP readiness audit helper for the Deliver Live MVP loop.

Performs three non-destructive checks against a SpatialOps FlightDeck checkout:
1. Static guardrails audit (runs the 4 canonical static guardrail scripts).
2. Docker Compose MVP environment variable wiring audit (31 canonical env vars
   under services.spatialops-flightdeck.environment, parsed with stdlib only;
   never reads, stores, or outputs secret values).
3. Service Worker precache budget audit (extracts PRECACHE_URLS from
   stitch_spatialops_flightdeck_dashboard/sw.js and verifies file existence
   plus raw <= 780,000 B and gzip-1 <= 230,000 B budgets).
"""

from __future__ import annotations

import argparse
import gzip
import ipaddress
import json
import pathlib
import re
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
)
SW_RELATIVE_PATH = pathlib.Path("stitch_spatialops_flightdeck_dashboard") / "sw.js"
SW_DASHBOARD_DIR = pathlib.Path("stitch_spatialops_flightdeck_dashboard")
SW_PRECACHE_EXPECTED_COUNT = 11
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


def _audit_compose_redirect_defaults(
    compose_text: str,
    service_name: str = COMPOSE_TARGET_SERVICE,
    redirect_vars: tuple[str, ...] = STRIPE_INVOICE_REDIRECT_ENV_VARS,
) -> list[dict[str, str]]:
    """Audit non-secret Stripe invoice redirect default URLs in docker-compose.yml.

    Only inspects entries whose key is in `redirect_vars`; secret values are never
    stored or returned.
    """
    redirect_set = set(redirect_vars)
    lines = compose_text.splitlines()
    in_services = False
    services_indent = -1
    in_target_service = False
    service_indent = -1
    in_env = False
    env_indent = -1
    env_item_indent: int | None = None
    redirect_exprs: dict[str, str] = {}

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
            if key is not None and key in redirect_set:
                redirect_exprs[key] = raw_val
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
) -> dict[str, Any]:
    """Run all readiness checks and assemble a structured report."""
    static_result = run_static_guardrails(repo_root, skip=skip_static)
    compose_result = audit_compose_env(repo_root)
    sw_result = audit_sw_precache(repo_root)

    overall_passed = bool(
        static_result["passed"]
        and compose_result["passed"]
        and sw_result["passed"]
    )

    return {
        "repo_root": str(repo_root),
        "overall_passed": overall_passed,
        "static_guardrails": static_result,
        "compose_env": compose_result,
        "sw_precache": sw_result,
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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve() if args.repo_root is not None else _default_repo_root()

    report = build_report(repo_root, skip_static=args.skip_static)

    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=False))
    else:
        print(format_text_report(report))

    if args.report_only:
        return 0
    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
