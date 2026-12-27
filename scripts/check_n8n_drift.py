#!/usr/bin/env python3
"""CI drift, schema, secret-hygiene, HTTP resilience, and tenant-isolation guard checker for n8n/ workflows.

Verifies:
1. All 24 tracked n8n workflow IDs are version-controlled under n8n/ with valid JSON structure.
2. Zero committed `credentials` blocks or live credential/account IDs exist in n8n/*.json or root exports.
3. Zero n8n workflow JSON exports exist at the repository root outside n8n/.
4. Every HTTP node sets explicit `Accept` headers (`sendHeaders: true`), `retryOnFail: true`
   with bounded `maxTries` (2-3) and `waitBetweenTries` (1000-2000 ms), and no legacy `continueOnFail`.
5. Every non-alert workflow sets `settings.errorWorkflow` to `51wm6aCPgbnUSRSC`.
6. Required multi-tenant isolation and billing security guards are present in critical workflows:
   - WF_Common_Isolation_Guard (HHsaJGvWPIAg0JIU)
   - WF_03_Rev_Invoicer (OG1VuU1FG25wg9hy)
   - WF_04_Drive_Catalog (f0w1yNOJCJuRaUic)
   - FlightDeck Real-Time Error Alert System (51wm6aCPgbnUSRSC)
   - Tier3 - Redis Concurrency Lock (cPxWZBdZHekJDIgL)
   - Dynamic Intake Compiler (Tier 1 -> Tier 3) (r8bbxVY8HSCuIl66)
   - WF_Billing_Checkout_Portal (bChK9pQ2mN7vX4rL)
   - WF_Billing_Dunning (bDuN6tW8kP3zY5qM)
   - WF_Billing_Stripe_Webhook (bStR4wJ9hC2fV8nK)
7. All tracked workflows pass scripts/lint_n8n_workflows.py Code v2 static checks.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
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
    "bChK9pQ2mN7vX4rL": "WF_Billing_Checkout_Portal",
    "bDuN6tW8kP3zY5qM": "WF_Billing_Dunning",
    "bStR4wJ9hC2fV8nK": "WF_Billing_Stripe_Webhook",
    "HHsaJGvWPIAg0JIU": "WF_Common_Isolation_Guard",
}

ERROR_WORKFLOW_ID = "51wm6aCPgbnUSRSC"
EXPECTED_ERROR_WORKFLOW_ID = ERROR_WORKFLOW_ID
BILLING_CHECKOUT_PORTAL_ID = "bChK9pQ2mN7vX4rL"
BILLING_DUNNING_ID = "bDuN6tW8kP3zY5qM"
BILLING_STRIPE_WEBHOOK_ID = "bStR4wJ9hC2fV8nK"

# The error alert workflow itself cannot recurse.
ERROR_WORKFLOW_EXEMPT_IDS: frozenset[str] = frozenset({ERROR_WORKFLOW_ID})

HTTP_NODE_TYPES: frozenset[str] = frozenset(
    {
        "n8n-nodes-base.httpRequest",
        "n8n-nodes-base.httpRequestTool",
    }
)

FORBIDDEN_CREDENTIAL_TOKENS: tuple[str, ...] = (
    "gXO4TxzGWO2SBo5R",
    "8FHEu6TEkvLJurNu",
    "MSkcwvDpuMpDwZ3E",
    "JD5zSp6ecQFXD9UP",
    "aU4jDp80s2oqIVR3",
)

FORBIDDEN_HOST_AND_ROUTE_TOKENS: tuple[str, ...] = (
    "flightdeck:8000",
    "0.0.0.0:8000",
    "/v1/publish",
    "/api/docs/draft",
)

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


def _is_valid_int_in_range(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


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

    if node.get("retryOnFail") is not True:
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

    return findings


def _is_root_workflow_export(parsed: Any, filename: str) -> bool:
    if lint_n8n_workflows._extract_workflows(parsed):
        return True
    lower = filename.lower()
    return lower.startswith(("n8n-", "n8n_", "wf_"))


def check_n8n_directory(
    n8n_dir: pathlib.Path,
    *,
    repo_root: pathlib.Path | None = None,
) -> list[dict[str, str]]:
    """Run drift, schema, secret-hygiene, HTTP resilience, lint, and guard checks against n8n_dir."""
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
            if not isinstance(val, expected_type) or (expected_type is str and not val.strip()):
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

        # Secret & credential hygiene + HTTP resilience + dead host/route guardrails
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

            if node_type in ("n8n-nodes-base.httpRequest", "n8n-nodes-base.httpRequestTool"):
                url = str(params.get("url") or "")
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
            settings = wf.get("settings") if isinstance(wf.get("settings"), dict) else {}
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
    if guard_wf:
        node = _node_by_name(guard_wf, "Normalize & Enforce Fail-Closed Isolation")
        js = str((node or {}).get("parameters", {}).get("jsCode") or "")
        for needle in ("tenant_id", "missing_tenant_id", "fieldit", "CLIENT-ISOLATED", "INTERNAL_TENANT_IDS"):
            if needle.lower() not in js.lower():
                findings.append(
                    {
                        "rule": "guard-missing-tenant-enforcement",
                        "source": seen_ids["HHsaJGvWPIAg0JIU"].name,
                        "message": f"WF_Common_Isolation_Guard missing required tenant guard logic: '{needle}'.",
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

    redis_wf = by_id.get("cPxWZBdZHekJDIgL")
    if redis_wf:
        init_node = _node_by_name(redis_wf, "Init Lock State")
        js = str((init_node or {}).get("parameters", {}).get("jsCode") or "")
        if "tier3:lock:${tenantId}" not in js or "lock_key: 'tier3:lock'" in js:
            findings.append(
                {
                    "rule": "redis-lock-not-tenant-namespaced",
                    "source": seen_ids["cPxWZBdZHekJDIgL"].name,
                    "message": "Tier3 Redis Lock must namespace lock_key as tier3:lock:<tenant_id>.",
                }
            )

    compiler_wf = by_id.get("r8bbxVY8HSCuIl66")
    if compiler_wf:
        merge_node = _node_by_name(compiler_wf, "Merge Intake JSON")
        js = str((merge_node or {}).get("parameters", {}).get("jsCode") or "")
        if "/data/compiled/${tenantId}/${jobId}.pdf" not in js or "/data/compiled/${jobId}.pdf" in js:
            findings.append(
                {
                    "rule": "compiler-pdf-path-not-namespaced",
                    "source": seen_ids["r8bbxVY8HSCuIl66"].name,
                    "message": "Dynamic Intake Compiler must namespace compiled_pdf as /data/compiled/<tenant_id>/<jobId>.pdf.",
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

    # Root-level workflow export drift check
    effective_root = repo_root
    if effective_root is None and n8n_dir.resolve().name == "n8n":
        effective_root = n8n_dir.resolve().parent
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify all 24 n8n workflows are tracked in Git with valid schemas, stripped secrets, "
            "HTTP resilience settings, errorWorkflow routing, tenant/billing guards, and no root-level exports."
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
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit findings as JSON.",
    )
    args = parser.parse_args(argv)

    findings = check_n8n_directory(args.n8n_dir, repo_root=args.repo_root)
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
