#!/usr/bin/env python3
"""CI drift, schema, secret-hygiene, HTTP resilience, and tenant-isolation guard checker for n8n/ workflows.

Verifies:
1. All 24 tracked n8n workflow IDs are version-controlled under n8n/ with valid JSON structure.
2. Zero committed `credentials` blocks or live credential/account IDs exist in n8n/*.json or root exports.
3. Zero n8n workflow JSON exports exist at the repository root outside n8n/.
4. No `n8n-nodes-base.httpRequest` node targeting local Ollama (`:11434`, `/api/ollama/`, or `/api/stage02/generate`) exceeds a 15000ms worst-case wall time (`timeout * tries + waitBetweenTries * (tries - 1)`).
5. Every HTTP node sets explicit `Accept` headers (`sendHeaders: true`), `retryOnFail: true`
   (except local Ollama HTTP nodes, which may set fast-fail `retryOnFail: false`),
   bounded `maxTries` (2-3) and `waitBetweenTries` (1000-2000 ms), explicit `onError`
   (`continueRegularOutput` or `continueErrorOutput`), and no legacy `continueOnFail`.
   Every `n8n-nodes-base.googleDrive` node also sets explicit `onError`
   (`continueRegularOutput` or `continueErrorOutput`).
6. Every non-alert workflow sets `settings.errorWorkflow` to `51wm6aCPgbnUSRSC`.
7. Required multi-tenant isolation and billing security guards are present in critical workflows:
   - WF_Common_Isolation_Guard (HHsaJGvWPIAg0JIU)
   - WF_03_Rev_Invoicer (OG1VuU1FG25wg9hy)
   - WF_04_Drive_Catalog (f0w1yNOJCJuRaUic)
   - FlightDeck Real-Time Error Alert System (51wm6aCPgbnUSRSC)
   - Tier3 - Redis Concurrency Lock (cPxWZBdZHekJDIgL)
   - Dynamic Intake Compiler (Tier 1 -> Tier 3) (r8bbxVY8HSCuIl66)
   - WF_Billing_Checkout_Portal (CMBEj0ILCA4a8fL6)
   - WF_Billing_Dunning (r8ELpiTC8ZCc8KyA)
   - WF_Billing_Stripe_Webhook (hj2jefXmYFGfx42l)
8. All tracked workflows pass scripts/lint_n8n_workflows.py Code v2 static checks.
"""
from __future__ import annotations

import argparse
import ast
import json
import pathlib
import re
import sys
import urllib.parse
from typing import Any

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import lint_n8n_workflows  # noqa: E402

# Canonical inventory of all 24 tracked workflows under n8n/
EXPECTED_WORKFLOW_IDS: dict[str, str] = {
    "uCMJICS5EbQRQt48": "Automated Pipeline Checks (Pre-Flight Gate)",
    "r8bbxVY8HSCuIl66": "Dynamic Intake Compiler (Tier 1 -> Tier 3)",
    "1LbsHxu3AJD1pK66": "FlightDeck - Deterministic Doc Auto-Draft (Ollama)",
    "WMStuQYXo6NEiHtb": "FlightDeck Colab URL Sync",
    "51wm6aCPgbnUSRSC": "FlightDeck Real-Time Error Alert System",
    "A4XvMEl1PBSpCaPZ": "Gmail Important Email Triage",
    "3wZGtTFQILW268ME": "SpatialOps FlightDeck - Typst Print Batch (HTTP Runner)",
    "FXa3ZhQaBVHD6mxe": "SpatialOps-FlightDeck Assistant",
    "C0MH5C8Ypa5l8Zfj": "SpatialOps-FlightDeck Intake",
    "DZxpSzSI3BSRl6LW": "SpatialOps: FlightDeck Telegram Router",
    "cPxWZBdZHekJDIgL": "Tier3 - Redis Concurrency Lock",
    "hGcFFX7VD9uWbkx7": "WF_00_Intake_Router",
    "k4gKKV54CGcuktuG": "WF_01_Lock_Gate_Planner",
    "R0PI4j0zpjmTT4x3": "WF_01b_Viability_Gate",
    "SFqWe8jCsfwMZE1O": "WF_02_Build_Executor",
    "iTt97kBXJL3CJIWg": "WF_02b_Client_Dossier",
    "ay9WOz67AWetyzOh": "WF_02c_Verified_Docs",
    "OG1VuU1FG25wg9hy": "WF_03_Rev_Invoicer",
    "f0w1yNOJCJuRaUic": "WF_04_Drive_Catalog",
    "ndJSFOaHQ1kRG6JR": "WF_05_RSI_Audit",
    "CMBEj0ILCA4a8fL6": "WF_Billing_Checkout_Portal",
    "r8ELpiTC8ZCc8KyA": "WF_Billing_Dunning",
    "hj2jefXmYFGfx42l": "WF_Billing_Stripe_Webhook",
    "HHsaJGvWPIAg0JIU": "WF_Common_Isolation_Guard",
}

ERROR_WORKFLOW_ID = "51wm6aCPgbnUSRSC"
EXPECTED_ERROR_WORKFLOW_ID = ERROR_WORKFLOW_ID
TELEGRAM_ROUTER_WORKFLOW_ID = "DZxpSzSI3BSRl6LW"
TELEGRAM_ROUTER_MATTER_ID_NODES: tuple[str, ...] = (
    "HTTP /lock",
    "HTTP /quote",
    "HTTP /docs",
    "HTTP /catalog",
    "HTTP /audit",
)
TELEGRAM_ROUTER_MATTER_ID_FORWARD_RE = re.compile(
    r"\bmatter_id\s*:\s*[^,}]*\$json\.(?:matter_id|matterId)\b"
)
BILLING_CHECKOUT_PORTAL_ID = "CMBEj0ILCA4a8fL6"
BILLING_DUNNING_ID = "r8ELpiTC8ZCc8KyA"
BILLING_STRIPE_WEBHOOK_ID = "hj2jefXmYFGfx42l"
CANONICAL_TENANT_ID_REGEX_LITERAL = "/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/"

# The error alert workflow itself cannot recurse.
ERROR_WORKFLOW_EXEMPT_IDS: frozenset[str] = frozenset({ERROR_WORKFLOW_ID})

HTTP_NODE_TYPES: frozenset[str] = frozenset(
    {
        "n8n-nodes-base.httpRequest",
        "n8n-nodes-base.httpRequestTool",
    }
)

GOOGLE_DRIVE_NODE_TYPE = "n8n-nodes-base.googleDrive"
WEBHOOK_NODE_TYPE = "n8n-nodes-base.webhook"
CANONICAL_N8N_WEBHOOK_URL = "https://n8n.spatialops.llc"
LEGACY_N8N_HOST = "n8n.defiantfungi.com"

ALLOWED_ON_ERROR_MODES: frozenset[str] = frozenset(
    {
        "continueRegularOutput",
        "continueErrorOutput",
    }
)

FORBIDDEN_CREDENTIAL_TOKENS: tuple[str, ...] = (
    "gXO4TxzGWO2SBo5R",
    "8FHEu6TEkvLJurNu",
    "MSkcwvDpuMpDwZ3E",
    "JD5zSp6ecQFXD9UP",
    "aU4jDp80s2oqIVR3",
)

DOWNSTREAM_STAGE_WORKFLOW_IDS: tuple[str, ...] = (
    "k4gKKV54CGcuktuG",  # WF_01_Lock_Gate_Planner
    "SFqWe8jCsfwMZE1O",  # WF_02_Build_Executor
    "OG1VuU1FG25wg9hy",  # WF_03_Rev_Invoicer
    "f0w1yNOJCJuRaUic",  # WF_04_Drive_Catalog
    "ndJSFOaHQ1kRG6JR",  # WF_05_RSI_Audit
)

GUARD_CALLING_WORKFLOW_IDS: tuple[str, ...] = (
    "r8bbxVY8HSCuIl66",  # Dynamic Intake Compiler (Tier 1 -> Tier 3)
    "A4XvMEl1PBSpCaPZ",  # Gmail Important Email Triage
    "hGcFFX7VD9uWbkx7",  # WF_00_Intake_Router
    "FXa3ZhQaBVHD6mxe",  # SpatialOps-FlightDeck Assistant
    "DZxpSzSI3BSRl6LW",  # SpatialOps: FlightDeck Telegram Router
)

FORBIDDEN_DOWNSTREAM_HELPERS_RE = re.compile(
    r"\b(INTERNAL_TENANT_IDS|isFieldItToken|unwrapPayload|CANONICAL_MATTER_ID_RE)\b"
)
FORBIDDEN_GUARD_CALLER_HELPERS_RE = re.compile(
    r"\b(INTERNAL_TENANT_IDS|FIELDIT_NORMALIZED_TOKENS|isFieldItToken|isFalseFlag|normalizeIso)\b"
)
FORBIDDEN_COMPILER_MERGE_HELPERS_RE = re.compile(
    r"\b(INTERNAL_TENANT_IDS|isFieldItToken|FIELDIT_NORMALIZED_TOKENS|isFalseFlag)\b"
)

STANDALONE_ISOLATION_NODES: tuple[tuple[str, str], ...] = (
    ("51wm6aCPgbnUSRSC", "Classify Tenant Error Context"),
)

MAX_OLLAMA_TIMEOUT_MS = 15000
MAX_STAGE02_TIMEOUT_MS = 45000
OLLAMA_URL_TOKENS: tuple[str, ...] = (
    ":11434",
    "/api/ollama/",
    "/api/stage02/generate",
)

FORBIDDEN_HOST_AND_ROUTE_TOKENS: tuple[str, ...] = (
    "flightdeck:8000",
    "0.0.0.0:8000",
    "qdrant:6333",
    "/v1/publish",
    "/api/docs/draft",
)

EXPECTED_QDRANT_BASE_URL = "http://host.docker.internal:6333"

MCP_SERVER_ASSIGNMENT_LINE_RE = re.compile(r"\bmcp_server\b\s*[:=].*")


def _node_by_name(wf: dict[str, Any], name: str) -> dict[str, Any] | None:
    for node in wf.get("nodes") or []:
        if isinstance(node, dict) and node.get("name") == name:
            return node
    return None


def _check_billing_http_node(
    wf: dict[str, Any],
    node_name: str,
    source: str,
    findings: list[dict[str, str]],
) -> None:
    node = _node_by_name(wf, node_name)
    if node is None:
        findings.append(
            {
                "rule": "billing-missing-http-node",
                "source": source,
                "message": f"Expected billing HTTP Request node '{node_name}' is missing.",
            }
        )
        return
    if node.get("retryOnFail") is not True or int(node.get("maxTries") or 0) < 3:
        findings.append(
            {
                "rule": "billing-http-missing-retry",
                "source": source,
                "message": f"HTTP Request node '{node_name}' must set retryOnFail=true and maxTries>=3.",
            }
        )
    params = node.get("parameters") or {}
    headers = (params.get("headerParameters") or {}).get("parameters") or []
    has_accept_json = any(
        isinstance(h, dict)
        and str(h.get("name") or "").strip().lower() == "accept"
        and "application/json" in str(h.get("value") or "").lower()
        for h in headers
    )
    if not params.get("sendHeaders") or not has_accept_json:
        findings.append(
            {
                "rule": "billing-http-missing-accept-header",
                "source": source,
                "message": f"HTTP Request node '{node_name}' must send Accept: application/json header.",
            }
        )


def _check_billing_tenant_validation(
    wf: dict[str, Any],
    code_node_name: str,
    source: str,
    findings: list[dict[str, str]],
) -> None:
    wf_name = str(wf.get("name") or source)
    if "fieldit-default" in json.dumps(wf).lower():
        findings.append(
            {
                "rule": "billing-forbidden-default-tenant-fallback",
                "source": source,
                "message": f"{wf_name} must not contain default-tenant fallback 'fieldit-default'.",
            }
        )
    code_node = _node_by_name(wf, code_node_name)
    raw_js = str((code_node or {}).get("parameters", {}).get("jsCode") or "")
    cleaned_js = lint_n8n_workflows.strip_js_comments(raw_js)
    if (
        "TENANT_ID_RE" not in cleaned_js
        or CANONICAL_TENANT_ID_REGEX_LITERAL not in cleaned_js
        or "TENANT_ID_RE.test(" not in cleaned_js
    ):
        findings.append(
            {
                "rule": "billing-missing-tenant-id-regex",
                "source": source,
                "message": (
                    f"{wf_name} '{code_node_name}' must validate tenant_id against canonical "
                    f"TENANT_ID_RE ({CANONICAL_TENANT_ID_REGEX_LITERAL})."
                ),
            }
        )


def _extract_js_string_set(js_code: str, const_name: str) -> set[str] | None:
    """Extract string literals from `const <const_name> = new Set([...])` in JS code."""
    cleaned = lint_n8n_workflows.strip_js_comments(js_code)
    pattern = re.compile(
        rf"\bconst\s+{re.escape(const_name)}\s*=\s*new\s+Set\s*\(\s*\[(.*?)\]\s*\)",
        re.DOTALL,
    )
    match = pattern.search(cleaned)
    if not match:
        return None
    return {m.group(2) for m in re.finditer(r"(['\"])([^'\"\\]+)\1", match.group(1))}


def _extract_js_function_body(js_code: str, func_name: str) -> str | None:
    """Extract and whitespace-normalize the body of `function <func_name>(...) { ... }`."""
    cleaned = lint_n8n_workflows.strip_js_comments(js_code)
    pattern = re.compile(rf"\bfunction\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{")
    match = pattern.search(cleaned)
    if not match:
        return None
    start = match.end()
    depth = 1
    idx = start
    while idx < len(cleaned) and depth > 0:
        ch = cleaned[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        idx += 1
    if depth != 0:
        return None
    body = cleaned[start : idx - 1]
    return re.sub(r"\s+", " ", body).strip()


def _is_valid_int_in_range(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _ollama_timeout_limit_ms(url: str) -> int:
    if "/api/stage02/generate" in url.lower():
        return MAX_STAGE02_TIMEOUT_MS
    return MAX_OLLAMA_TIMEOUT_MS


def _is_ollama_http_url(url: str) -> bool:
    url_lower = url.lower()
    return any(token in url_lower for token in OLLAMA_URL_TOKENS)


def _check_http_node_resilience(node: dict[str, Any], source: str) -> list[dict[str, str]]:
    """Validate Accept header, retryOnFail, retry bounds, and legacy continueOnFail on an HTTP node."""
    if node.get("type") not in HTTP_NODE_TYPES:
        return []

    findings: list[dict[str, str]] = []
    node_name = str(node.get("name") or node.get("id") or "<unnamed-http-node>")
    params = node.get("parameters")
    if not isinstance(params, dict):
        params = {}

    url = str(params.get("url") or "")
    is_audio_endpoint = "/audio/speech" in url.lower()
    is_ollama_endpoint = _is_ollama_http_url(url)

    send_headers = params.get("sendHeaders") is True
    header_params = params.get("headerParameters")
    headers_list = header_params.get("parameters") if isinstance(header_params, dict) else []
    if not isinstance(headers_list, list):
        headers_list = []

    accept_values = [
        str(entry.get("value") or "").strip().lower()
        for entry in headers_list
        if isinstance(entry, dict) and str(entry.get("name") or "").strip().lower() == "accept"
    ]
    has_valid_accept = send_headers and any(
        ("application/json" in val) or (is_audio_endpoint and "audio/" in val)
        for val in accept_values
    )
    if not has_valid_accept:
        expected_desc = (
            "Accept header with audio/* and/or application/json"
            if is_audio_endpoint
            else "Accept: application/json header"
        )
        findings.append(
            {
                "rule": "http-missing-accept-header",
                "source": source,
                "message": (
                    f"HTTP node '{node_name}' must set sendHeaders: true with an explicit {expected_desc}."
                ),
            }
        )

    if not is_ollama_endpoint and node.get("retryOnFail") is not True:
        findings.append(
            {
                "rule": "http-retry-disabled",
                "source": source,
                "message": f"HTTP node '{node_name}' must set retryOnFail: true.",
            }
        )

    max_tries = node.get("maxTries")
    wait_between_tries = node.get("waitBetweenTries")
    if not (
        _is_valid_int_in_range(max_tries, 2, 3)
        and _is_valid_int_in_range(wait_between_tries, 1000, 2000)
    ):
        findings.append(
            {
                "rule": "http-invalid-retry-config",
                "source": source,
                "message": (
                    f"HTTP node '{node_name}' must set maxTries in [2, 3] and "
                    f"waitBetweenTries in [1000, 2000] (got maxTries={max_tries!r}, "
                    f"waitBetweenTries={wait_between_tries!r})."
                ),
            }
        )

    if "continueOnFail" in node:
        findings.append(
            {
                "rule": "http-legacy-continue-on-fail",
                "source": source,
                "message": (
                    f"HTTP node '{node_name}' uses legacy 'continueOnFail'; "
                    "replace with n8n v2 'onError' (e.g. 'continueRegularOutput' or 'continueErrorOutput')."
                ),
            }
        )

    on_error = node.get("onError")
    if on_error not in ALLOWED_ON_ERROR_MODES:
        findings.append(
            {
                "rule": "http-missing-on-error",
                "source": source,
                "message": (
                    f"HTTP node '{node_name}' must set explicit onError in "
                    f"{sorted(ALLOWED_ON_ERROR_MODES)} (got {on_error!r})."
                ),
            }
        )

    return findings


def _is_root_workflow_export(parsed: Any, filename: str) -> bool:
    if lint_n8n_workflows._extract_workflows(parsed):
        return True
    lower = filename.lower()
    return lower.startswith(("n8n-", "n8n_", "wf_"))


def _normalize_webhook_path(raw_path: str) -> str:
    cleaned = raw_path.strip().lstrip("/")
    if not cleaned:
        return ""
    if cleaned.startswith("webhook/"):
        return f"/{cleaned}"
    return f"/webhook/{cleaned}"


def _load_smoke_test_webhook_paths(smoke_test_path: pathlib.Path) -> set[str] | None:
    """Statically extract SMOKE_TEST_WEBHOOK_PATHS from scripts/n8n_webhook_smoke_test.py."""
    if not smoke_test_path.is_file():
        return None
    try:
        tree = ast.parse(smoke_test_path.read_text(encoding="utf-8"), filename=str(smoke_test_path))
    except (OSError, SyntaxError):
        return None

    for stmt in tree.body:
        value_node: ast.expr | None = None
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == "SMOKE_TEST_WEBHOOK_PATHS":
                value_node = stmt.value
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "SMOKE_TEST_WEBHOOK_PATHS":
                    value_node = stmt.value
                    break
        if value_node is None:
            continue
        try:
            evaluated = ast.literal_eval(value_node)
        except (ValueError, SyntaxError):
            return None
        if not isinstance(evaluated, (tuple, list, set, frozenset)):
            return None
        paths = {
            _normalize_webhook_path(item)
            for item in evaluated
            if isinstance(item, str) and item.strip()
        }
        return {p for p in paths if p}
    return None


def _contains_legacy_n8n_host(obj: Any) -> bool:
    """Return True if any nested string in live workflow metadata references LEGACY_N8N_HOST."""
    if isinstance(obj, str):
        return LEGACY_N8N_HOST in obj.lower()
    if isinstance(obj, dict):
        return any(_contains_legacy_n8n_host(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return any(_contains_legacy_n8n_host(item) for item in obj)
    return False


def check_n8n_directory(
    n8n_dir: pathlib.Path,
    *,
    repo_root: pathlib.Path | None = None,
    smoke_test_path: pathlib.Path | None = None,
) -> list[dict[str, str]]:
    """Run drift, schema, secret-hygiene, HTTP resilience, timeout, lint, and guard checks against n8n_dir."""
    findings: list[dict[str, str]] = []

    if not n8n_dir.is_dir():
        return [
            {
                "rule": "missing-n8n-dir",
                "source": str(n8n_dir),
                "message": f"n8n workflow directory does not exist: {n8n_dir}",
            }
        ]

    json_files = sorted(p for p in n8n_dir.glob("*.json") if p.is_file())
    if not json_files:
        return [
            {
                "rule": "empty-n8n-dir",
                "source": str(n8n_dir),
                "message": f"No workflow JSON files found in {n8n_dir}",
            }
        ]

    seen_ids: dict[str, pathlib.Path] = {}
    by_id: dict[str, dict[str, Any]] = {}

    for path in json_files:
        raw_text = path.read_text(encoding="utf-8")
        try:
            wf = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            findings.append(
                {
                    "rule": "invalid-json",
                    "source": path.name,
                    "message": f"Invalid JSON: {exc}",
                }
            )
            continue

        if not isinstance(wf, dict):
            findings.append(
                {
                    "rule": "invalid-schema",
                    "source": path.name,
                    "message": "Workflow root must be a JSON object.",
                }
            )
            continue

        for req_key, expected_type in (
            ("id", str),
            ("name", str),
            ("nodes", list),
            ("connections", dict),
            ("settings", dict),
        ):
            val = wf.get(req_key)
            if not isinstance(val, expected_type) or (isinstance(val, str) and not val.strip()):
                findings.append(
                    {
                        "rule": "missing-required-field",
                        "source": path.name,
                        "message": f"Workflow missing required {expected_type.__name__} field '{req_key}'.",
                    }
                )

        wf_id = str(wf.get("id") or "").strip()
        if wf_id:
            if wf_id in seen_ids:
                findings.append(
                    {
                        "rule": "duplicate-workflow-id",
                        "source": path.name,
                        "message": f"Duplicate workflow id '{wf_id}' (already in {seen_ids[wf_id].name}).",
                    }
                )
            else:
                seen_ids[wf_id] = path
                by_id[wf_id] = wf

        # Secret & credential hygiene + HTTP resilience + Ollama timeout caps + dead host/route guardrails
        for node in wf.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            if "credentials" in node:
                findings.append(
                    {
                        "rule": "leaked-credentials-block",
                        "source": path.name,
                        "message": f"Node '{node.get('name')}' contains a live 'credentials' block; strip before committing.",
                    }
                )
            findings.extend(_check_http_node_resilience(node, path.name))

            node_type = str(node.get("type") or "")
            node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
            params = node.get("parameters")
            if not isinstance(params, dict):
                params = {}

            if node_type == GOOGLE_DRIVE_NODE_TYPE:
                on_error = node.get("onError")
                if on_error not in ALLOWED_ON_ERROR_MODES:
                    findings.append(
                        {
                            "rule": "google-drive-missing-on-error",
                            "source": path.name,
                            "message": (
                                f"Google Drive node '{node_name}' must set explicit onError in "
                                f"{sorted(ALLOWED_ON_ERROR_MODES)} (got {on_error!r})."
                            ),
                        }
                    )

            if node_type in HTTP_NODE_TYPES:
                url = str(params.get("url") or "")
                if _is_ollama_http_url(url):
                    timeout_limit_ms = _ollama_timeout_limit_ms(url)
                    options = params.get("options")
                    timeout = options.get("timeout") if isinstance(options, dict) else None
                    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
                        findings.append(
                            {
                                "rule": "ollama-timeout-exceeded",
                                "source": path.name,
                                "message": (
                                    f"Node '{node_name}' targets Ollama ({url}) without a positive "
                                    f"numeric timeout <= {timeout_limit_ms}ms (got {timeout!r})."
                                ),
                            }
                        )
                    else:
                        if node.get("retryOnFail") is True:
                            raw_max_tries = node.get("maxTries")
                            tries = (
                                raw_max_tries
                                if isinstance(raw_max_tries, int)
                                and not isinstance(raw_max_tries, bool)
                                and raw_max_tries >= 1
                                else 2
                            )
                        else:
                            tries = 1
                        raw_wait = node.get("waitBetweenTries")
                        wait_ms = (
                            raw_wait
                            if isinstance(raw_wait, (int, float))
                            and not isinstance(raw_wait, bool)
                            and raw_wait >= 0
                            else 0
                        )
                        total_wall_ms = timeout * tries + wait_ms * (tries - 1)
                        if total_wall_ms > timeout_limit_ms:
                            findings.append(
                                {
                                    "rule": "ollama-timeout-exceeded",
                                    "source": path.name,
                                    "message": (
                                        f"Node '{node_name}' targets Ollama ({url}) with worst-case "
                                        f"wall time {total_wall_ms}ms (timeout={timeout}ms, tries={tries}, "
                                        f"waitBetweenTries={wait_ms}ms) exceeding "
                                        f"{timeout_limit_ms}ms limit."
                                    ),
                                }
                            )
                for forbidden in FORBIDDEN_HOST_AND_ROUTE_TOKENS:
                    if forbidden in url:
                        findings.append(
                            {
                                "rule": "forbidden-http-host-or-route",
                                "source": path.name,
                                "message": (
                                    f"HTTP Request node '{node_name}' targets forbidden host/route "
                                    f"'{forbidden}' in url: {url!r}."
                                ),
                            }
                        )
                url_lower = url.lower()
                if ":6333" in url_lower or "/collections/" in url_lower:
                    if not (
                        url == EXPECTED_QDRANT_BASE_URL
                        or url.startswith(f"{EXPECTED_QDRANT_BASE_URL}/")
                    ):
                        findings.append(
                            {
                                "rule": "qdrant-invalid-host",
                                "source": path.name,
                                "message": (
                                    f"Qdrant HTTP node '{node_name}' must target "
                                    f"'{EXPECTED_QDRANT_BASE_URL}' (got url={url!r})."
                                ),
                            }
                        )
                    auth_mode = params.get("authentication")
                    generic_auth_type = params.get("genericAuthType")
                    if (
                        auth_mode != "genericCredentialType"
                        or generic_auth_type != "httpHeaderAuth"
                    ):
                        findings.append(
                            {
                                "rule": "qdrant-missing-http-header-auth",
                                "source": path.name,
                                "message": (
                                    f"Qdrant HTTP node '{node_name}' must set "
                                    "authentication='genericCredentialType' and "
                                    "genericAuthType='httpHeaderAuth' "
                                    f"(got authentication={auth_mode!r}, genericAuthType={generic_auth_type!r})."
                                ),
                            }
                        )

            if node_type == "n8n-nodes-base.code":
                js_code = params.get("jsCode")
                if isinstance(js_code, str) and js_code.strip():
                    cleaned_js = lint_n8n_workflows.strip_js_comments(js_code)
                    for match in MCP_SERVER_ASSIGNMENT_LINE_RE.finditer(cleaned_js):
                        assignment_line = match.group(0)
                        for forbidden in FORBIDDEN_HOST_AND_ROUTE_TOKENS:
                            if forbidden in assignment_line:
                                findings.append(
                                    {
                                        "rule": "forbidden-code-mcp-server",
                                        "source": path.name,
                                        "message": (
                                            f"Code node '{node_name}' assigns forbidden host/route "
                                            f"'{forbidden}' to mcp_server: {assignment_line.strip()!r}."
                                        ),
                                    }
                                )
        for token in FORBIDDEN_CREDENTIAL_TOKENS:
            if token in raw_text:
                findings.append(
                    {
                        "rule": "leaked-credential-id",
                        "source": path.name,
                        "message": f"Workflow export contains live credential/account ID '{token}'.",
                    }
                )

        # Error workflow check (every non-exempt workflow must route errors to 51wm6aCPgbnUSRSC)
        if wf_id and wf_id not in ERROR_WORKFLOW_EXEMPT_IDS:
            raw_settings = wf.get("settings")
            settings: dict[str, Any] = raw_settings if isinstance(raw_settings, dict) else {}
            if settings.get("errorWorkflow") != ERROR_WORKFLOW_ID:
                findings.append(
                    {
                        "rule": "missing-error-workflow",
                        "source": path.name,
                        "message": (
                            f"Workflow settings.errorWorkflow must be set to '{ERROR_WORKFLOW_ID}' "
                            f"(got {settings.get('errorWorkflow')!r})."
                        ),
                    }
                )

        # Static Code v2 lint
        for lint_issue in lint_n8n_workflows.lint_workflow_data(wf, source=path.name):
            findings.append(
                {
                    "rule": lint_issue["rule"],
                    "source": path.name,
                    "message": lint_issue["message"],
                }
            )

    # Cross-file executeWorkflow target resolution check
    for ref_issue in lint_n8n_workflows.lint_cross_workflow_references(
        [(seen_ids[wf_id].name, wf) for wf_id, wf in sorted(by_id.items())]
    ):
        findings.append(
            {
                "rule": ref_issue["rule"],
                "source": ref_issue["source"],
                "message": ref_issue["message"],
            }
        )

    # Inventory drift check: all 24 tracked workflow IDs must be present
    for expected_id, expected_name in sorted(EXPECTED_WORKFLOW_IDS.items()):
        if expected_id not in by_id:
            findings.append(
                {
                    "rule": "missing-live-workflow",
                    "source": str(n8n_dir),
                    "message": f"Tracked workflow missing for live ID '{expected_id}' ({expected_name}).",
                }
            )

    # Guardrail verification on critical workflows
    guard_wf = by_id.get("HHsaJGvWPIAg0JIU")
    canonical_internal_tenants: set[str] | None = None
    canonical_fieldit_tokens: set[str] | None = None
    canonical_fieldit_predicate: str | None = None
    if guard_wf:
        node = _node_by_name(guard_wf, "Normalize & Enforce Fail-Closed Isolation")
        js = str((node or {}).get("parameters", {}).get("jsCode") or "")
        for needle in (
            "tenant_id",
            "missing_tenant_id",
            "fieldit",
            "whitelabel",
            "CLIENT_ISOLATED",
            "INTERNAL_TENANT_IDS",
            "FIELDIT_NORMALIZED_TOKENS",
            "CANONICAL_MATTER_ID_RE",
            "is_internal_tenant",
        ):
            if needle.lower() not in js.lower():
                findings.append(
                    {
                        "rule": "guard-missing-tenant-enforcement",
                        "source": seen_ids["HHsaJGvWPIAg0JIU"].name,
                        "message": f"WF_Common_Isolation_Guard missing required tenant guard logic: '{needle}'.",
                    }
                )
        canonical_internal_tenants = _extract_js_string_set(js, "INTERNAL_TENANT_IDS")
        canonical_fieldit_tokens = _extract_js_string_set(js, "FIELDIT_NORMALIZED_TOKENS")
        canonical_fieldit_predicate = _extract_js_function_body(js, "isFieldItToken")
        if not canonical_internal_tenants:
            findings.append(
                {
                    "rule": "guard-missing-tenant-enforcement",
                    "source": seen_ids["HHsaJGvWPIAg0JIU"].name,
                    "message": "WF_Common_Isolation_Guard must define INTERNAL_TENANT_IDS as a non-empty Set.",
                }
            )
        if not canonical_fieldit_tokens or "whitelabel" not in canonical_fieldit_tokens:
            findings.append(
                {
                    "rule": "guard-missing-tenant-enforcement",
                    "source": seen_ids["HHsaJGvWPIAg0JIU"].name,
                    "message": "WF_Common_Isolation_Guard FIELDIT_NORMALIZED_TOKENS must include 'whitelabel'.",
                }
            )
        if not canonical_fieldit_predicate:
            findings.append(
                {
                    "rule": "guard-missing-tenant-enforcement",
                    "source": seen_ids["HHsaJGvWPIAg0JIU"].name,
                    "message": "WF_Common_Isolation_Guard must define isFieldItToken().",
                }
            )

    # Downstream stage workflows (WF_01..WF_05) must consume WF_Common_Isolation_Guard
    # and must not redefine inline INTERNAL_TENANT_IDS, isFieldItToken, unwrapPayload,
    # or CANONICAL_MATTER_ID_RE.
    for stage_wf_id in DOWNSTREAM_STAGE_WORKFLOW_IDS:
        stage_wf = by_id.get(stage_wf_id)
        if not stage_wf:
            continue
        stage_source = seen_ids[stage_wf_id].name
        for node in stage_wf.get("nodes") or []:
            if not isinstance(node, dict) or node.get("type") != "n8n-nodes-base.code":
                continue
            node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
            js_code = str(node.get("parameters", {}).get("jsCode") or "")
            cleaned = lint_n8n_workflows.strip_js_comments(js_code)
            dups = sorted(set(FORBIDDEN_DOWNSTREAM_HELPERS_RE.findall(cleaned)))
            for helper in dups:
                findings.append(
                    {
                        "rule": "downstream-duplicate-isolation-helper",
                        "source": stage_source,
                        "message": (
                            f"Node '{node_name}' in {stage_source} defines forbidden duplicate helper "
                            f"'{helper}'; consume canonical fields from WF_Common_Isolation_Guard instead."
                        ),
                    }
                )

    # Guard-calling workflows must delegate isolation to WF_Common_Isolation_Guard and
    # must not redefine inline isolation helper Sets or predicates.
    for caller_wf_id in GUARD_CALLING_WORKFLOW_IDS:
        caller_wf = by_id.get(caller_wf_id)
        if not caller_wf:
            continue
        caller_source = seen_ids[caller_wf_id].name
        for node in caller_wf.get("nodes") or []:
            if not isinstance(node, dict) or node.get("type") != "n8n-nodes-base.code":
                continue
            node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
            js_code = str(node.get("parameters", {}).get("jsCode") or "")
            cleaned = lint_n8n_workflows.strip_js_comments(js_code)
            dups = sorted(set(FORBIDDEN_GUARD_CALLER_HELPERS_RE.findall(cleaned)))
            for helper in dups:
                findings.append(
                    {
                        "rule": "guard-caller-duplicate-isolation-helper",
                        "source": caller_source,
                        "message": (
                            f"Node '{node_name}' in {caller_source} defines forbidden duplicate helper "
                            f"'{helper}'; consume canonical fields from WF_Common_Isolation_Guard instead."
                        ),
                    }
                )

    # Standalone isolation workflows must stay synchronized with WF_Common_Isolation_Guard.
    if canonical_internal_tenants is not None and canonical_fieldit_tokens is not None:
        for standalone_id, node_name in STANDALONE_ISOLATION_NODES:
            standalone_wf = by_id.get(standalone_id)
            if not standalone_wf:
                continue
            standalone_source = seen_ids[standalone_id].name
            node = _node_by_name(standalone_wf, node_name)
            js = str((node or {}).get("parameters", {}).get("jsCode") or "")
            actual_tenants = _extract_js_string_set(js, "INTERNAL_TENANT_IDS")
            if actual_tenants != canonical_internal_tenants:
                findings.append(
                    {
                        "rule": "standalone-tenant-allowlist-drift",
                        "source": standalone_source,
                        "message": (
                            f"Node '{node_name}' INTERNAL_TENANT_IDS does not match "
                            "WF_Common_Isolation_Guard.json."
                        ),
                    }
                )
            actual_tokens = _extract_js_string_set(js, "FIELDIT_NORMALIZED_TOKENS")
            if actual_tokens != canonical_fieldit_tokens:
                findings.append(
                    {
                        "rule": "standalone-fieldit-tokens-drift",
                        "source": standalone_source,
                        "message": (
                            f"Node '{node_name}' FIELDIT_NORMALIZED_TOKENS does not match "
                            "WF_Common_Isolation_Guard.json."
                        ),
                    }
                )
            actual_predicate = _extract_js_function_body(js, "isFieldItToken")
            if canonical_fieldit_predicate is not None and actual_predicate != canonical_fieldit_predicate:
                findings.append(
                    {
                        "rule": "standalone-fieldit-predicate-drift",
                        "source": standalone_source,
                        "message": (
                            f"Node '{node_name}' isFieldItToken() implementation does not match "
                            "WF_Common_Isolation_Guard.json."
                        ),
                    }
                )

    # Verify every HHsaJGvWPIAg0JIU caller gates on rejected / tenant_valid
    for wf_id, wf in sorted(by_id.items()):
        if wf_id == "HHsaJGvWPIAg0JIU":
            continue
        source_name = seen_ids[wf_id].name
        guard_nodes = [
            n for n in (wf.get("nodes") or [])
            if isinstance(n, dict)
            and n.get("type") == "n8n-nodes-base.executeWorkflow"
            and "HHsaJGvWPIAg0JIU" in json.dumps(n.get("parameters") or {})
        ]
        if not guard_nodes:
            continue
        has_webhook = any(
            isinstance(n, dict) and n.get("type") == "n8n-nodes-base.webhook"
            for n in (wf.get("nodes") or [])
        )
        connections = wf.get("connections") or {}
        for gnode in guard_nodes:
            gname = str(gnode.get("name") or "")
            outgoing = connections.get(gname, {}).get("main", [])
            next_names = [
                str(edge["node"])
                for branch in outgoing
                for edge in branch
                if isinstance(edge, dict) and edge.get("node")
            ]
            gate_node = next(
                (
                    _node_by_name(wf, nname)
                    for nname in next_names
                    if (_node_by_name(wf, nname) or {}).get("type") == "n8n-nodes-base.if"
                ),
                None,
            )
            gate_str = json.dumps((gate_node or {}).get("parameters") or {})
            if gate_node is None or ("rejected" not in gate_str and "tenant_valid" not in gate_str):
                findings.append(
                    {
                        "rule": "isolation-gate-missing",
                        "source": source_name,
                        "message": (
                            f"Caller of WF_Common_Isolation_Guard ('{gname}') must connect directly "
                            "to an IF gate checking 'rejected' or 'tenant_valid'."
                        ),
                    }
                )
                continue

            gate_branches = connections.get(str(gate_node.get("name") or ""), {}).get("main", [])
            false_targets = [
                str(edge["node"])
                for edge in (gate_branches[1] if len(gate_branches) > 1 else [])
                if isinstance(edge, dict) and edge.get("node")
            ]
            if not false_targets:
                findings.append(
                    {
                        "rule": "isolation-gate-missing-false-branch",
                        "source": source_name,
                        "message": f"Isolation gate '{gate_node.get('name')}' must define a false branch.",
                    }
                )
            elif has_webhook:
                reject_nodes = [
                    _node_by_name(wf, tname)
                    for tname in false_targets
                    if (_node_by_name(wf, tname) or {}).get("type") == "n8n-nodes-base.respondToWebhook"
                ]
                has_400 = any(
                    (rn.get("parameters") or {}).get("options", {}).get("responseCode") == 400
                    for rn in reject_nodes
                    if rn is not None
                )
                if not has_400:
                    findings.append(
                        {
                            "rule": "isolation-gate-missing-400-response",
                            "source": source_name,
                            "message": (
                                f"Webhook-exposed isolation gate '{gate_node.get('name')}' false branch "
                                "must route to a respondToWebhook node returning HTTP 400."
                            ),
                        }
                    )

    # Verify all authenticated stage webhooks use headerAuth (never jwtAuth)
    for wf_id, wf in sorted(by_id.items()):
        source_name = seen_ids[wf_id].name
        for node in wf.get("nodes") or []:
            if not isinstance(node, dict) or node.get("type") != "n8n-nodes-base.webhook":
                continue
            auth = (node.get("parameters") or {}).get("authentication")
            if auth and auth != "headerAuth":
                findings.append(
                    {
                        "rule": "webhook-auth-mode-drift",
                        "source": source_name,
                        "message": (
                            f"Webhook node '{node.get('name')}' uses authentication='{auth}'; "
                            "expected 'headerAuth'."
                        ),
                    }
                )

    # Verify WF_01 and WF_05 use responseMode=responseNode with Valid Matter ID? -> HTTP 400
    for stage_id, stage_label in (
        ("k4gKKV54CGcuktuG", "WF_01_Lock_Gate_Planner"),
        ("ndJSFOaHQ1kRG6JR", "WF_05_RSI_Audit"),
    ):
        stage_wf = by_id.get(stage_id)
        if not stage_wf:
            continue
        source_name = seen_ids[stage_id].name
        wh = _node_by_name(stage_wf, "Webhook Trigger")
        if (wh or {}).get("parameters", {}).get("responseMode") != "responseNode":
            findings.append(
                {
                    "rule": "stage-webhook-response-mode",
                    "source": source_name,
                    "message": f"{stage_label} 'Webhook Trigger' must use responseMode='responseNode'.",
                }
            )
        mid_gate = _node_by_name(stage_wf, "Valid Matter ID?")
        mid_branches = (stage_wf.get("connections") or {}).get("Valid Matter ID?", {}).get("main", [])
        mid_false_targets = [
            str(edge["node"])
            for edge in (mid_branches[1] if len(mid_branches) > 1 else [])
            if isinstance(edge, dict) and edge.get("node")
        ]
        has_mid_400 = any(
            (_node_by_name(stage_wf, tname) or {}).get("type") == "n8n-nodes-base.respondToWebhook"
            and ((_node_by_name(stage_wf, tname) or {}).get("parameters") or {}).get("options", {}).get("responseCode") == 400
            for tname in mid_false_targets
        )
        if mid_gate is None or not has_mid_400:
            findings.append(
                {
                    "rule": "stage-missing-invalid-matter-400",
                    "source": source_name,
                    "message": (
                        f"{stage_label} must route 'Valid Matter ID?' false branch to a "
                        "respondToWebhook node returning HTTP 400."
                    ),
                }
            )

    # Verify canonical CLIENT-ISOLATED output enum (no underscore CLIENT_ISOLATED emissions)
    underscore_output_re = re.compile(
        r"""(?:isolation|classification)\s*[:=]\s*['"]CLIENT_ISOLATED['"]|\?\s*['"]CLIENT_ISOLATED['"]"""
    )
    for wf_id, wf in sorted(by_id.items()):
        source_name = seen_ids[wf_id].name
        for node in wf.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            params = node.get("parameters") or {}
            js_code = str(params.get("jsCode") or "")
            json_body = str(params.get("jsonBody") or "")
            assignments = json.dumps(params.get("assignments") or {})
            form_fields = json.dumps(params.get("formFields") or {})
            if (
                underscore_output_re.search(js_code)
                or underscore_output_re.search(json_body)
                or underscore_output_re.search(assignments)
                or '"CLIENT_ISOLATED"' in assignments
                or '"CLIENT_ISOLATED"' in form_fields
            ):
                findings.append(
                    {
                        "rule": "isolation-enum-drift",
                        "source": source_name,
                        "message": (
                            f"Node '{node.get('name')}' emits underscore 'CLIENT_ISOLATED'; "
                            "use canonical 'CLIENT-ISOLATED'."
                        ),
                    }
                )

    wf03 = by_id.get("OG1VuU1FG25wg9hy")
    if wf03:
        if_node = _node_by_name(wf03, "Create Gmail Draft?")
        if_str = json.dumps(if_node or {})
        if "is_external_tenant" not in if_str:
            findings.append(
                {
                    "rule": "wf03-missing-gmail-tenant-gate",
                    "source": seen_ids["OG1VuU1FG25wg9hy"].name,
                    "message": "WF_03_Rev_Invoicer 'Create Gmail Draft?' must gate against is_external_tenant.",
                }
            )
        inv_billing = _node_by_name(wf03, "Invoke WF_Billing_Checkout_Portal")
        wf_ref = (inv_billing or {}).get("parameters", {}).get("workflowId") or {}
        if (
            not isinstance(wf_ref, dict)
            or wf_ref.get("mode") != "id"
            or wf_ref.get("value") != BILLING_CHECKOUT_PORTAL_ID
            or (inv_billing or {}).get("onError") != "continueErrorOutput"
        ):
            findings.append(
                {
                    "rule": "wf03-invalid-billing-subworkflow-wiring",
                    "source": seen_ids["OG1VuU1FG25wg9hy"].name,
                    "message": (
                        "WF_03_Rev_Invoicer 'Invoke WF_Billing_Checkout_Portal' must invoke "
                        f"workflowId.mode='id' ({BILLING_CHECKOUT_PORTAL_ID}) with onError='continueErrorOutput'."
                    ),
                }
            )

    wf04 = by_id.get("f0w1yNOJCJuRaUic")
    if wf04:
        gate = _node_by_name(wf04, "Allow Internal Drive Search?")
        if gate is None or "is_external_tenant" not in json.dumps(gate):
            findings.append(
                {
                    "rule": "wf04-missing-drive-tenant-gate",
                    "source": seen_ids["f0w1yNOJCJuRaUic"].name,
                    "message": "WF_04_Drive_Catalog must gate 'Drive Search Matter Folder' behind 'Allow Internal Drive Search?'.",
                }
            )
        direct_targets = [
            edge.get("node")
            for branch in wf04.get("connections", {}).get("Drive Org & Dedup Engine", {}).get("main", [])
            for edge in branch
        ]
        if "Drive Search Matter Folder" in direct_targets:
            findings.append(
                {
                    "rule": "wf04-direct-drive-bypass",
                    "source": seen_ids["f0w1yNOJCJuRaUic"].name,
                    "message": "WF_04_Drive_Catalog connects 'Drive Org & Dedup Engine' directly to 'Drive Search Matter Folder'.",
                }
            )

    err_wf = by_id.get("51wm6aCPgbnUSRSC")
    if err_wf:
        gate = _node_by_name(err_wf, "Internal Alert Allowed?")
        if gate is None or "is_external_tenant" not in json.dumps(gate):
            findings.append(
                {
                    "rule": "error-alert-missing-tenant-gate",
                    "source": seen_ids["51wm6aCPgbnUSRSC"].name,
                    "message": "Error Alert System must gate 'Send Telegram Alert' behind 'Internal Alert Allowed?'.",
                }
            )
        if "HHsaJGvWPIAg0JIU" in json.dumps(err_wf.get("nodes") or []):
            findings.append(
                {
                    "rule": "error-alert-circular-guard-call",
                    "source": seen_ids["51wm6aCPgbnUSRSC"].name,
                    "message": "Error Alert System must remain self-contained and never call WF_Common_Isolation_Guard.",
                }
            )

    redis_wf = by_id.get("cPxWZBdZHekJDIgL")
    if redis_wf:
        redis_src = seen_ids["cPxWZBdZHekJDIgL"].name
        init_node = _node_by_name(redis_wf, "Init Lock State")
        js = str((init_node or {}).get("parameters", {}).get("jsCode") or "")
        if "tier3:lock:${tenantId}" not in js or "lock_key: 'tier3:lock'" in js:
            findings.append(
                {
                    "rule": "redis-lock-not-tenant-namespaced",
                    "source": redis_src,
                    "message": "Tier3 Redis Lock must namespace lock_key as tier3:lock:<tenant_id>.",
                }
            )
        worker_node = _node_by_name(redis_wf, "Call Tier 3 Worker")
        worker_params = (worker_node or {}).get("parameters")
        if not isinstance(worker_params, dict):
            worker_params = {}
        worker_auth = worker_params.get("authentication")
        worker_generic_auth = worker_params.get("genericAuthType")
        if (
            worker_node is None
            or worker_auth != "genericCredentialType"
            or worker_generic_auth != "httpHeaderAuth"
        ):
            findings.append(
                {
                    "rule": "tier3-worker-missing-http-header-auth",
                    "source": redis_src,
                    "message": (
                        "Tier3 Redis Lock 'Call Tier 3 Worker' must set "
                        "authentication='genericCredentialType' and genericAuthType='httpHeaderAuth' "
                        f"(got authentication={worker_auth!r}, genericAuthType={worker_generic_auth!r})."
                    ),
                }
            )
        worker_header_params = worker_params.get("headerParameters")
        worker_headers = (
            worker_header_params.get("parameters")
            if isinstance(worker_header_params, dict)
            else []
        )
        if not isinstance(worker_headers, list):
            worker_headers = []
        has_worker_accept_json = worker_params.get("sendHeaders") is True and any(
            isinstance(entry, dict)
            and str(entry.get("name") or "").strip().lower() == "accept"
            and "application/json" in str(entry.get("value") or "").strip().lower()
            for entry in worker_headers
        )
        if worker_node is None or not has_worker_accept_json:
            findings.append(
                {
                    "rule": "tier3-worker-missing-accept-json",
                    "source": redis_src,
                    "message": (
                        "Tier3 Redis Lock 'Call Tier 3 Worker' must send an "
                        "'Accept: application/json' header."
                    ),
                }
            )
        for redis_node_name, require_retry in (
            ("Redis Acquire Lock (SET NX EX)", False),
            ("Verify Lock Ownership", True),
            ("Redis Release Lock (Atomic Lua CAS)", True),
        ):
            rnode = _node_by_name(redis_wf, redis_node_name)
            if rnode is not None and "continueOnFail" in rnode:
                findings.append(
                    {
                        "rule": "redis-lock-legacy-continue-on-fail",
                        "source": redis_src,
                        "message": (
                            f"Tier3 Redis Lock node '{redis_node_name}' uses legacy continueOnFail; "
                            "use onError='continueRegularOutput' instead."
                        ),
                    }
                )
            if rnode is None or rnode.get("onError") != "continueRegularOutput":
                findings.append(
                    {
                        "rule": "redis-lock-missing-on-error",
                        "source": redis_src,
                        "message": (
                            f"Tier3 Redis Lock node '{redis_node_name}' must set "
                            f"onError='continueRegularOutput' (got {(rnode or {}).get('onError')!r})."
                        ),
                    }
                )
            if require_retry:
                r_retry = (rnode or {}).get("retryOnFail")
                r_max_tries = (rnode or {}).get("maxTries")
                if (
                    rnode is None
                    or r_retry is not True
                    or not isinstance(r_max_tries, int)
                    or isinstance(r_max_tries, bool)
                    or r_max_tries < 2
                ):
                    findings.append(
                        {
                            "rule": "redis-lock-missing-retry",
                            "source": redis_src,
                            "message": (
                                f"Tier3 Redis Lock node '{redis_node_name}' must set "
                                "retryOnFail=true and maxTries>=2 "
                                f"(got retryOnFail={r_retry!r}, maxTries={r_max_tries!r})."
                            ),
                        }
                    )

    compiler_wf = by_id.get("r8bbxVY8HSCuIl66")
    if compiler_wf:
        compiler_src = seen_ids["r8bbxVY8HSCuIl66"].name
        merge_node = _node_by_name(compiler_wf, "Merge Intake JSON")
        js = str((merge_node or {}).get("parameters", {}).get("jsCode") or "")
        if "/data/compiled/${tenantId}/${jobId}.pdf" not in js or "/data/compiled/${jobId}.pdf" in js:
            findings.append(
                {
                    "rule": "compiler-pdf-path-not-namespaced",
                    "source": compiler_src,
                    "message": "Dynamic Intake Compiler must namespace compiled_pdf as /data/compiled/<tenant_id>/<jobId>.pdf.",
                }
            )
        cleaned_merge = lint_n8n_workflows.strip_js_comments(js)
        for helper in sorted(set(FORBIDDEN_COMPILER_MERGE_HELPERS_RE.findall(cleaned_merge))):
            findings.append(
                {
                    "rule": "compiler-duplicate-isolation-helper",
                    "source": compiler_src,
                    "message": (
                        f"Dynamic Intake Compiler 'Merge Intake JSON' defines duplicate '{helper}'; "
                        "read canonical isolation fields from $('Invoke Isolation Guard') instead."
                    ),
                }
            )
        if "Invoke Isolation Guard" not in cleaned_merge:
            findings.append(
                {
                    "rule": "compiler-missing-tier1-isolation-ref",
                    "source": compiler_src,
                    "message": "Dynamic Intake Compiler 'Merge Intake JSON' must read canonical isolation fields from $('Invoke Isolation Guard').",
                }
            )
        if (
            "http://host.docker.internal:8726/api/stage02c/compile" not in cleaned_merge
            or "/api/jobs/compile" in cleaned_merge
        ):
            findings.append(
                {
                    "rule": "compiler-invalid-compile-target-url",
                    "source": compiler_src,
                    "message": (
                        "Dynamic Intake Compiler 'Merge Intake JSON' must target "
                        "'http://host.docker.internal:8726/api/stage02c/compile' "
                        "instead of nonexistent '/api/jobs/compile'."
                    ),
                }
            )

    # Billing workflow security, errorWorkflow, retry, and sub-workflow wiring checks
    billing_cp = by_id.get(BILLING_CHECKOUT_PORTAL_ID)
    if billing_cp:
        cp_src = seen_ids[BILLING_CHECKOUT_PORTAL_ID].name
        if (billing_cp.get("settings") or {}).get("errorWorkflow") != EXPECTED_ERROR_WORKFLOW_ID:
            findings.append(
                {
                    "rule": "billing-missing-error-workflow",
                    "source": cp_src,
                    "message": f"WF_Billing_Checkout_Portal must set settings.errorWorkflow='{EXPECTED_ERROR_WORKFLOW_ID}'.",
                }
            )
        wh_trigger = _node_by_name(billing_cp, "Webhook Trigger")
        if (wh_trigger or {}).get("parameters", {}).get("authentication") != "headerAuth":
            findings.append(
                {
                    "rule": "billing-checkout-missing-header-auth",
                    "source": cp_src,
                    "message": "WF_Billing_Checkout_Portal 'Webhook Trigger' must require authentication='headerAuth'.",
                }
            )
        val_node = _node_by_name(billing_cp, "Validate & Build Stripe Session Request")
        val_js = str((val_node or {}).get("parameters", {}).get("jsCode") or "")
        if (
            "if (!secret) return true" in val_js
            or "if (!secret) return false" not in val_js
            or "isWebhook && secret && !verifySignature" in val_js
        ):
            findings.append(
                {
                    "rule": "billing-checkout-fail-open-signature",
                    "source": cp_src,
                    "message": "WF_Billing_Checkout_Portal must fail closed when FLIGHTDECK_BILLING_HMAC_SECRET is empty.",
                }
            )
        _check_billing_http_node(billing_cp, "Stripe Create Checkout Session", cp_src, findings)
        _check_billing_http_node(billing_cp, "Stripe Create Billing Portal Session", cp_src, findings)
        _check_billing_tenant_validation(billing_cp, "Validate & Build Stripe Session Request", cp_src, findings)

    billing_wh = by_id.get(BILLING_STRIPE_WEBHOOK_ID)
    if billing_wh:
        wh_src = seen_ids[BILLING_STRIPE_WEBHOOK_ID].name
        if (billing_wh.get("settings") or {}).get("errorWorkflow") != EXPECTED_ERROR_WORKFLOW_ID:
            findings.append(
                {
                    "rule": "billing-missing-error-workflow",
                    "source": wh_src,
                    "message": f"WF_Billing_Stripe_Webhook must set settings.errorWorkflow='{EXPECTED_ERROR_WORKFLOW_ID}'.",
                }
            )
        _check_billing_http_node(billing_wh, "Sync Entitlement to FlightDeck", wh_src, findings)
        _check_billing_tenant_validation(
            billing_wh,
            "Verify Stripe-Signature & Sign Sync Payload",
            wh_src,
            findings,
        )
        wh_conns = billing_wh.get("connections") or {}
        supported_targets = [
            edge.get("node")
            for branch in (wh_conns.get("Supported Billing Event?") or {}).get("main", [])
            for edge in branch
            if isinstance(edge, dict)
        ]
        tenant_gate = _node_by_name(billing_wh, "Valid Tenant ID?")
        tenant_gate_main = (wh_conns.get("Valid Tenant ID?") or {}).get("main") or []
        tenant_true_targets = [
            edge.get("node")
            for edge in (tenant_gate_main[0] if len(tenant_gate_main) > 0 and isinstance(tenant_gate_main[0], list) else [])
            if isinstance(edge, dict)
        ]
        tenant_false_targets = [
            edge.get("node")
            for edge in (tenant_gate_main[1] if len(tenant_gate_main) > 1 and isinstance(tenant_gate_main[1], list) else [])
            if isinstance(edge, dict)
        ]
        if (
            "Sync Entitlement to FlightDeck" in supported_targets
            or tenant_gate is None
            or tenant_gate.get("type") != "n8n-nodes-base.if"
            or "tenant_valid" not in json.dumps(tenant_gate.get("parameters") or {})
            or "Valid Tenant ID?" not in supported_targets
            or "Sync Entitlement to FlightDeck" not in tenant_true_targets
        ):
            findings.append(
                {
                    "rule": "billing-webhook-missing-tenant-gate",
                    "source": wh_src,
                    "message": (
                        "WF_Billing_Stripe_Webhook must gate 'Sync Entitlement to FlightDeck' "
                        "behind 'Valid Tenant ID?' checking tenant_valid."
                    ),
                }
            )
        wh_verify_node = _node_by_name(billing_wh, "Verify Stripe-Signature & Sign Sync Payload")
        wh_verify_js = lint_n8n_workflows.strip_js_comments(
            str((wh_verify_node or {}).get("parameters", {}).get("jsCode") or "")
        )
        false_respond_nodes = [
            _node_by_name(billing_wh, str(t))
            for t in tenant_false_targets
            if isinstance(t, str)
        ]
        has_valid_400_respond = any(
            n is not None
            and n.get("type") == "n8n-nodes-base.respondToWebhook"
            and "400" in str((n.get("parameters") or {}).get("options", {}).get("responseCode", ""))
            and "$json.error" in str((n.get("parameters") or {}).get("responseBody", ""))
            for n in false_respond_nodes
        )
        if (
            not has_valid_400_respond
            or "missing_tenant_id" not in wh_verify_js
            or "invalid_tenant_id" not in wh_verify_js
            or "http_code: 400" not in wh_verify_js
        ):
            findings.append(
                {
                    "rule": "billing-webhook-missing-400-rejection-path",
                    "source": wh_src,
                    "message": (
                        "WF_Billing_Stripe_Webhook must route missing/invalid tenant_id events "
                        "to an HTTP 400 respondToWebhook node with structured error payloads."
                    ),
                }
            )
        inv_dunning = _node_by_name(billing_wh, "Invoke WF_Billing_Dunning")
        dun_ref = (inv_dunning or {}).get("parameters", {}).get("workflowId") or {}
        if (
            not isinstance(dun_ref, dict)
            or dun_ref.get("mode") != "id"
            or dun_ref.get("value") != BILLING_DUNNING_ID
            or not (inv_dunning or {}).get("onError")
        ):
            findings.append(
                {
                    "rule": "billing-webhook-invalid-dunning-wiring",
                    "source": wh_src,
                    "message": (
                        "WF_Billing_Stripe_Webhook 'Invoke WF_Billing_Dunning' must invoke "
                        f"workflowId.mode='id' ({BILLING_DUNNING_ID}) with explicit onError handling."
                    ),
                }
            )
        ctx_node = _node_by_name(billing_wh, "Preserve Dunning Context")
        ctx_json = json.dumps(ctx_node or {})
        for field_name in (
            "customer_email",
            "hosted_invoice_url",
            "attempt_count",
            "event_id",
            "tenant_id",
            "entity",
            "plan_code",
            "grace_until",
        ):
            if f'"{field_name}"' not in ctx_json:
                findings.append(
                    {
                        "rule": "billing-webhook-missing-dunning-field",
                        "source": wh_src,
                        "message": f"WF_Billing_Stripe_Webhook must preserve '{field_name}' for WF_Billing_Dunning.",
                    }
                )

    billing_dun = by_id.get(BILLING_DUNNING_ID)
    if billing_dun:
        dun_src = seen_ids[BILLING_DUNNING_ID].name
        if (billing_dun.get("settings") or {}).get("errorWorkflow") != EXPECTED_ERROR_WORKFLOW_ID:
            findings.append(
                {
                    "rule": "billing-missing-error-workflow",
                    "source": dun_src,
                    "message": f"WF_Billing_Dunning must set settings.errorWorkflow='{EXPECTED_ERROR_WORKFLOW_ID}'.",
                }
            )
        _check_billing_http_node(billing_dun, "Dispatch Transactional Billing Notice", dun_src, findings)
        _check_billing_http_node(billing_dun, "Sync Dunning Status to FlightDeck", dun_src, findings)
        _check_billing_tenant_validation(billing_dun, "Evaluate Dunning Stage & Build Reminder", dun_src, findings)

    # Telegram Router (DZxpSzSI3BSRl6LW): enforce matter_id forwarding and explicit JSON content-type
    telegram_router = by_id.get(TELEGRAM_ROUTER_WORKFLOW_ID)
    if telegram_router:
        tg_src = seen_ids[TELEGRAM_ROUTER_WORKFLOW_ID].name
        for node_name in TELEGRAM_ROUTER_MATTER_ID_NODES:
            tg_node = _node_by_name(telegram_router, node_name)
            tg_body = str(((tg_node or {}).get("parameters") or {}).get("jsonBody") or "")
            if tg_node is None or not TELEGRAM_ROUTER_MATTER_ID_FORWARD_RE.search(tg_body):
                findings.append(
                    {
                        "rule": "telegram-router-missing-matter-id",
                        "source": tg_src,
                        "message": (
                            f"Telegram Router node '{node_name}' must forward 'matter_id' "
                            "from $json.matter_id / $json.matterId in jsonBody."
                        ),
                    }
                )
        for node in telegram_router.get("nodes") or []:
            if not isinstance(node, dict) or node.get("type") not in HTTP_NODE_TYPES:
                continue
            params = node.get("parameters")
            if not isinstance(params, dict):
                continue
            method = str(params.get("method") or "").strip().upper()
            if method != "POST" or params.get("specifyBody") != "json":
                continue
            node_name = str(node.get("name") or node.get("id") or "<unnamed-http-node>")
            if params.get("contentType") != "json":
                findings.append(
                    {
                        "rule": "telegram-router-missing-json-content-type",
                        "source": tg_src,
                        "message": (
                            f"Telegram Router POST node '{node_name}' with specifyBody='json' "
                            f"must set contentType='json' (got {params.get('contentType')!r})."
                        ),
                    }
                )
            header_params = params.get("headerParameters")
            headers_list = header_params.get("parameters") if isinstance(header_params, dict) else []
            if not isinstance(headers_list, list):
                headers_list = []
            has_content_type_json = params.get("sendHeaders") is True and any(
                isinstance(entry, dict)
                and str(entry.get("name") or "").strip().lower() == "content-type"
                and "application/json" in str(entry.get("value") or "").strip().lower()
                for entry in headers_list
            )
            if not has_content_type_json:
                findings.append(
                    {
                        "rule": "telegram-router-missing-content-type-header",
                        "source": tg_src,
                        "message": (
                            f"Telegram Router POST node '{node_name}' with specifyBody='json' "
                            "must send a 'Content-Type: application/json' header."
                        ),
                    }
                )

        # Telegram Router /wo FieldIT tenant isolation & reply redaction checks
        parse_cmd_node = _node_by_name(telegram_router, "Parse Command")
        parse_cmd_js = str(((parse_cmd_node or {}).get("parameters") or {}).get("jsCode") or "")
        parse_cmd_cleaned = lint_n8n_workflows.strip_js_comments(parse_cmd_js)
        if parse_cmd_node is None or re.search(
            r"\btenant_id\s*:\s*['\"]spatialops['\"]", parse_cmd_cleaned, re.IGNORECASE
        ):
            findings.append(
                {
                    "rule": "telegram-router-wo-spatialops-default",
                    "source": tg_src,
                    "message": (
                        "Telegram Router 'Parse Command' must not unconditionally assign "
                        "tenant_id: 'spatialops'; /wo requires an explicit external tenant_id."
                    ),
                }
            )
        tg_conns = telegram_router.get("connections") or {}
        if parse_cmd_node is not None:
            parse_targets = [
                str(edge.get("node") or "")
                for branch in (tg_conns.get("Parse Command", {}).get("main") or [])
                for edge in branch
                if isinstance(edge, dict)
            ]
            wo_tenant_node = _node_by_name(telegram_router, "Valid /wo Tenant?")
            wo_tenant_params_json = json.dumps((wo_tenant_node or {}).get("parameters") or {})
            has_inline_wo_guard = (
                "TENANT_ID_RE" in parse_cmd_cleaned
                or "INTERNAL_TENANT_IDS" in parse_cmd_cleaned
            )
            wo_gate_enforces_guard = (
                wo_tenant_node is not None
                and wo_tenant_node.get("type") == "n8n-nodes-base.if"
                and "rejected !== true" in wo_tenant_params_json
                and "tenant_valid === true" in wo_tenant_params_json
                and "is_external_tenant === true" in wo_tenant_params_json
                and "is_internal_tenant === false" in wo_tenant_params_json
            )
            if (
                "Invoke Isolation Guard" not in parse_targets
                or has_inline_wo_guard
                or not wo_gate_enforces_guard
            ):
                findings.append(
                    {
                        "rule": "telegram-router-wo-tenant-guard-drift",
                        "source": tg_src,
                        "message": (
                            "Telegram Router 'Parse Command' must delegate /wo tenant validation "
                            "to 'Invoke Isolation Guard' (no inline TENANT_ID_RE/INTERNAL_TENANT_IDS) "
                            "and 'Valid /wo Tenant?' must enforce rejected !== true, "
                            "tenant_valid === true, is_external_tenant === true, and "
                            "is_internal_tenant === false."
                        ),
                    }
                )

        http_wo_node = _node_by_name(telegram_router, "HTTP /wo")
        http_wo_body = str(((http_wo_node or {}).get("parameters") or {}).get("jsonBody") or "")
        if (
            http_wo_node is None
            or re.search(r"['\"]spatialops['\"]", http_wo_body, re.IGNORECASE)
            or not re.search(r"\btenant_id\s*:\s*\$json\.tenant_id\b", http_wo_body)
        ):
            findings.append(
                {
                    "rule": "telegram-router-wo-spatialops-fallback",
                    "source": tg_src,
                    "message": (
                        "Telegram Router 'HTTP /wo' must forward validated $json.tenant_id "
                        "with zero 'spatialops' fallback literal."
                    ),
                }
            )

        cmd_router_targets = [
            str(edge.get("node") or "")
            for branch in (tg_conns.get("Command Router", {}).get("main") or [])
            for edge in branch
            if isinstance(edge, dict)
        ]
        wo_gate_nodes = [
            n
            for n in (telegram_router.get("nodes") or [])
            if isinstance(n, dict)
            and n.get("type") == "n8n-nodes-base.if"
            and any(
                str(edge.get("node") or "") == "HTTP /wo"
                for edge in ((tg_conns.get(str(n.get("name") or ""), {}).get("main") or [[]])[0])
                if isinstance(edge, dict)
            )
        ]
        if "HTTP /wo" in cmd_router_targets or not wo_gate_nodes:
            findings.append(
                {
                    "rule": "telegram-router-wo-missing-tenant-gate",
                    "source": tg_src,
                    "message": (
                        "Telegram Router '/wo' branch must gate 'HTTP /wo' behind an IF "
                        "tenant-validity node instead of wiring Command Router directly to HTTP /wo."
                    ),
                }
            )

        command_reply_nodes = (
            "Reply /wo",
            "Reply /intake",
            "Reply /lock",
            "Reply /quote",
            "Reply /docs",
            "Reply /reinject",
            "Reply /catalog",
            "Reply /audit",
        )
        allowlisted_reply_fields = ("matter_id", "tenant_id", "stage", "status")
        error_code_regex_literal = "/^[A-Za-z0-9_-]{1,32}$/"

        telegram_nodes = [
            n
            for n in (telegram_router.get("nodes") or [])
            if isinstance(n, dict) and n.get("type") == "n8n-nodes-base.telegram"
        ]
        flagged_unredacted_nodes: set[str] = set()
        for tg_node in telegram_nodes:
            tg_node_name = str(tg_node.get("name") or "")
            tg_text = str((tg_node.get("parameters") or {}).get("text") or "")
            is_wo = tg_node_name == "Reply /wo"
            if re.search(r"JSON\.stringify\s*\(\s*\$json\b", tg_text):
                findings.append(
                    {
                        "rule": (
                            "telegram-router-wo-raw-json-reply"
                            if is_wo
                            else "telegram-router-raw-json-reply"
                        ),
                        "source": tg_src,
                        "message": (
                            f"Telegram Router '{tg_node_name}' must not serialize raw $json with "
                            "JSON.stringify($json...); emit only allowlisted summary fields."
                        ),
                    }
                )
            if re.search(r"\$json\.error\??\.message\b", tg_text):
                flagged_unredacted_nodes.add(tg_node_name)
                findings.append(
                    {
                        "rule": (
                            "telegram-router-wo-unredacted-reply"
                            if is_wo
                            else "telegram-router-unredacted-reply"
                        ),
                        "source": tg_src,
                        "message": (
                            f"Telegram Router '{tg_node_name}' must omit raw $json.error.message "
                            "and emit only regex-validated error codes with UPSTREAM_ERROR fallback."
                        ),
                    }
                )

        for cmd_reply_name in command_reply_nodes:
            cmd_reply_node = _node_by_name(telegram_router, cmd_reply_name)
            is_wo = cmd_reply_name == "Reply /wo"
            if cmd_reply_node is None:
                findings.append(
                    {
                        "rule": (
                            "telegram-router-wo-raw-json-reply"
                            if is_wo
                            else "telegram-router-unredacted-reply"
                        ),
                        "source": tg_src,
                        "message": (
                            f"Telegram Router is missing required redacted reply node "
                            f"'{cmd_reply_name}'."
                        ),
                    }
                )
                continue
            cmd_reply_text = str((cmd_reply_node.get("parameters") or {}).get("text") or "")
            missing_fields = [f for f in allowlisted_reply_fields if f not in cmd_reply_text]
            missing_error_redaction = (
                "UPSTREAM_ERROR" not in cmd_reply_text
                or error_code_regex_literal not in cmd_reply_text
            )
            if (missing_fields or missing_error_redaction) and cmd_reply_name not in flagged_unredacted_nodes:
                findings.append(
                    {
                        "rule": (
                            "telegram-router-wo-unredacted-reply"
                            if is_wo
                            else "telegram-router-unredacted-reply"
                        ),
                        "source": tg_src,
                        "message": (
                            f"Telegram Router '{cmd_reply_name}' must emit only allowlisted fields "
                            "(matter_id, tenant_id, stage, status) and regex-validated error codes "
                            "with UPSTREAM_ERROR fallback."
                        ),
                    }
                )

        reply_status_node = _node_by_name(telegram_router, "Reply /status")
        if reply_status_node is None:
            findings.append(
                {
                    "rule": "telegram-router-unredacted-reply",
                    "source": tg_src,
                    "message": "Telegram Router is missing required reply node 'Reply /status'.",
                }
            )
        else:
            reply_status_text = str((reply_status_node.get("parameters") or {}).get("text") or "")
            if (
                "UPSTREAM_ERROR" not in reply_status_text
                or error_code_regex_literal not in reply_status_text
            ) and "Reply /status" not in flagged_unredacted_nodes:
                findings.append(
                    {
                        "rule": "telegram-router-unredacted-reply",
                        "source": tg_src,
                        "message": (
                            "Telegram Router 'Reply /status' must omit raw $json.error.message "
                            "and emit only regex-validated error codes with UPSTREAM_ERROR fallback."
                        ),
                    }
                )

    # Root-level workflow export drift check
    effective_root = repo_root
    if effective_root is None and n8n_dir.resolve().name == "n8n":
        effective_root = n8n_dir.resolve().parent

    # Static webhook-to-smoke-test coverage parity check
    resolved_smoke_path = smoke_test_path
    if resolved_smoke_path is None:
        candidate_from_root = (
            effective_root / "scripts" / "n8n_webhook_smoke_test.py"
            if effective_root is not None
            else None
        )
        if candidate_from_root is not None and candidate_from_root.is_file():
            resolved_smoke_path = candidate_from_root
        else:
            resolved_smoke_path = SCRIPT_DIR / "n8n_webhook_smoke_test.py"

    tracked_webhooks: list[tuple[str, str, str]] = []
    for wf_id, wf in sorted(by_id.items()):
        src_name = seen_ids[wf_id].name if wf_id in seen_ids else wf_id
        for node in wf.get("nodes") or []:
            if not isinstance(node, dict) or node.get("type") != WEBHOOK_NODE_TYPE:
                continue
            params = node.get("parameters")
            if not isinstance(params, dict):
                continue
            norm_path = _normalize_webhook_path(str(params.get("path") or ""))
            if norm_path:
                node_name = str(node.get("name") or node.get("id") or "<unnamed-webhook>")
                tracked_webhooks.append((src_name, node_name, norm_path))

    if tracked_webhooks:
        smoke_paths = _load_smoke_test_webhook_paths(resolved_smoke_path)
        if smoke_paths is None or not smoke_paths:
            findings.append(
                {
                    "rule": "smoke-test-inventory-missing",
                    "source": str(resolved_smoke_path),
                    "message": (
                        "Could not extract SMOKE_TEST_WEBHOOK_PATHS from "
                        f"{resolved_smoke_path}; smoke-test webhook parity cannot be verified."
                    ),
                }
            )
        else:
            for src_name, node_name, norm_path in tracked_webhooks:
                if norm_path not in smoke_paths:
                    findings.append(
                        {
                            "rule": "webhook-missing-smoke-coverage",
                            "source": src_name,
                            "message": (
                                f"Active webhook path '{norm_path}' (node '{node_name}') is missing from "
                                "SMOKE_TEST_WEBHOOK_PATHS in scripts/n8n_webhook_smoke_test.py."
                            ),
                        }
                    )

    if effective_root is not None and effective_root.is_dir():
        for root_path in sorted(p for p in effective_root.glob("*.json") if p.is_file()):
            root_raw = root_path.read_text(encoding="utf-8")
            parsed_root: Any = None
            try:
                parsed_root = json.loads(root_raw)
            except json.JSONDecodeError:
                parsed_root = None
            if not _is_root_workflow_export(parsed_root, root_path.name):
                continue
            findings.append(
                {
                    "rule": "root-level-workflow-export",
                    "source": root_path.name,
                    "message": (
                        f"Root-level n8n workflow export '{root_path.name}' is forbidden; "
                        "track canonical workflow exports exclusively under n8n/."
                    ),
                }
            )
            for token in FORBIDDEN_CREDENTIAL_TOKENS:
                if token in root_raw:
                    findings.append(
                        {
                            "rule": "leaked-credential-id",
                            "source": root_path.name,
                            "message": f"Root workflow export contains live credential/account ID '{token}'.",
                        }
                    )
            for root_wf in lint_n8n_workflows._extract_workflows(parsed_root):
                for node in root_wf.get("nodes") or []:
                    if isinstance(node, dict) and "credentials" in node:
                        findings.append(
                            {
                                "rule": "leaked-credentials-block",
                                "source": root_path.name,
                                "message": (
                                    f"Node '{node.get('name')}' in root export contains a live "
                                    "'credentials' block; strip before committing."
                                ),
                            }
                        )

    return findings


def check_live_n8n_parity(
    n8n_dir: pathlib.Path,
    *,
    base_url: str,
    api_key: str,
    timeout: float = 10.0,
    cf_access_client_id: str | None = None,
    cf_access_client_secret: str | None = None,
    request_fn: Any = None,
) -> list[dict[str, str]]:
    """Compare tracked ``n8n/*.json`` workflows against a live n8n instance (opt-in)."""
    import sync_n8n_workflows  # noqa: PLC0415

    findings: list[dict[str, str]] = []
    parsed_live = urllib.parse.urlparse(base_url)
    live_host = (parsed_live.hostname or "").lower()
    if live_host == LEGACY_N8N_HOST or LEGACY_N8N_HOST in base_url.lower():
        findings.append(
            {
                "rule": "live-webhook-legacy-domain",
                "source": base_url,
                "message": (
                    f"Live n8n URL advertises legacy domain '{LEGACY_N8N_HOST}' instead of "
                    f"'{CANONICAL_N8N_WEBHOOK_URL}'. Follow the WEBHOOK_URL cutover steps in "
                    "docs/N8N_TUNNEL_ACCESS_RUNBOOK.md."
                ),
            }
        )

    inner_request = request_fn if request_fn is not None else sync_n8n_workflows._n8n_request
    observed_live_workflows: dict[str, dict[str, Any]] = {}

    def _record_live_payload(resp: Any) -> None:
        if not isinstance(resp, dict):
            return
        data = resp.get("data")
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    item_id = str(item.get("id") or "").strip()
                    if item_id:
                        observed_live_workflows[item_id] = item
            return
        wf_id = str(resp.get("id") or "").strip()
        if wf_id and isinstance(resp.get("nodes"), list):
            observed_live_workflows[wf_id] = resp

    def _capturing_request(*args: Any, **kwargs: Any) -> dict[str, Any]:
        resp: dict[str, Any] = inner_request(*args, **kwargs)
        _record_live_payload(resp)
        return resp

    report = sync_n8n_workflows.sync_workflows(
        n8n_dir,
        base_url=base_url,
        api_key=api_key,
        apply=False,
        timeout=timeout,
        cf_access_client_id=cf_access_client_id,
        cf_access_client_secret=cf_access_client_secret,
        request_fn=_capturing_request,
    )
    for wf in report["workflows"]:
        status = str(wf.get("status") or "")
        if status == "in_sync":
            continue
        wf_id = str(wf.get("id") or "")
        name = str(wf.get("name") or wf_id)
        reasons = ", ".join(str(r) for r in (wf.get("reasons") or []))
        if status == "missing":
            rule = "live-workflow-missing"
        elif status == "drifted":
            rule = "live-workflow-drifted"
        elif status == "invalid_credentials":
            rule = "live-workflow-invalid-credentials"
        elif status == "duplicate_name":
            rule = "live-workflow-duplicate-name"
        elif status == "id_mismatch":
            rule = "live-workflow-id-mismatch"
        elif status == "invalid_reference":
            rule = "live-workflow-invalid-reference"
        else:
            rule = "live-workflow-fetch-error"
        findings.append(
            {
                "rule": rule,
                "source": f"{wf_id} ({name})",
                "message": f"Live n8n parity check failed ({status}): {reasons}",
            }
        )

    for wf_id in sorted(observed_live_workflows.keys()):
        live_wf = observed_live_workflows[wf_id]
        if _contains_legacy_n8n_host(live_wf):
            wf_name = str(live_wf.get("name") or wf_id)
            findings.append(
                {
                    "rule": "live-webhook-legacy-domain",
                    "source": f"{wf_id} ({wf_name})",
                    "message": (
                        f"Live n8n workflow metadata advertises legacy domain '{LEGACY_N8N_HOST}' "
                        f"instead of '{CANONICAL_N8N_WEBHOOK_URL}'. Follow the WEBHOOK_URL cutover "
                        "steps in docs/N8N_TUNNEL_ACCESS_RUNBOOK.md to update the n8n container "
                        "environment and restart n8n."
                    ),
                }
            )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify all 24 n8n workflows are tracked in Git with valid schemas, stripped secrets, "
            "Ollama timeout caps, HTTP resilience settings, errorWorkflow routing, "
            "tenant/billing guards, and no root-level exports."
        )
    )
    parser.add_argument(
        "n8n_dir",
        nargs="?",
        type=pathlib.Path,
        default=pathlib.Path(__file__).resolve().parents[1] / "n8n",
        help="Path to the tracked n8n/ workflow directory.",
    )
    parser.add_argument(
        "--repo-root",
        type=pathlib.Path,
        default=None,
        help="Optional repository root directory to scan for forbidden root-level workflow JSON exports.",
    )
    parser.add_argument(
        "--live-url",
        default=None,
        help="Optional live n8n base URL for opt-in Git-vs-live parity check.",
    )
    parser.add_argument(
        "--live-api-key",
        default=None,
        help="Optional live n8n API key (required with --live-url).",
    )
    parser.add_argument(
        "--cf-access-client-id",
        default=None,
        help="Optional Cloudflare Access Service Token Client ID for --live-url (env: CF_ACCESS_CLIENT_ID).",
    )
    parser.add_argument(
        "--cf-access-client-secret",
        default=None,
        help="Optional Cloudflare Access Service Token Client Secret for --live-url (env: CF_ACCESS_CLIENT_SECRET).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit findings as JSON.",
    )
    args = parser.parse_args(argv)

    findings = check_n8n_directory(args.n8n_dir, repo_root=args.repo_root)
    if args.live_url:
        import os as _os  # noqa: PLC0415

        live_key = args.live_api_key or _os.environ.get("N8N_API_KEY") or ""
        cf_client_id = (
            args.cf_access_client_id
            if args.cf_access_client_id is not None
            else (_os.environ.get("CF_ACCESS_CLIENT_ID") or "")
        )
        cf_client_secret = (
            args.cf_access_client_secret
            if args.cf_access_client_secret is not None
            else (_os.environ.get("CF_ACCESS_CLIENT_SECRET") or "")
        )
        if not live_key:
            findings.append(
                {
                    "rule": "live-workflow-fetch-error",
                    "source": args.live_url,
                    "message": "N8N_API_KEY or --live-api-key is required with --live-url.",
                }
            )
        else:
            findings.extend(
                check_live_n8n_parity(
                    args.n8n_dir,
                    base_url=args.live_url,
                    api_key=live_key,
                    cf_access_client_id=cf_client_id,
                    cf_access_client_secret=cf_client_secret,
                )
            )
    if args.as_json:
        print(json.dumps({"expected_workflows": len(EXPECTED_WORKFLOW_IDS), "findings": findings}, indent=2))
        return 1 if findings else 0

    if findings:
        for finding in findings:
            print(
                f"ERROR [{finding['rule']}] {finding['source']}: {finding['message']}",
                file=sys.stderr,
            )
        print(
            f"n8n drift & guard check failed: {len(findings)} issue(s).",
            file=sys.stderr,
        )
        return 1

    print(
        f"n8n drift & guard check passed: {len(EXPECTED_WORKFLOW_IDS)}/{len(EXPECTED_WORKFLOW_IDS)} "
        "workflows verified with 0 issue(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
