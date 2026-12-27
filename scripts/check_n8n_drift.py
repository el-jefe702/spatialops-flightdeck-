#!/usr/bin/env python3
"""CI drift, schema, secret-hygiene, and tenant-isolation guard checker for n8n/ workflows.

Verifies:
1. All 21 live n8n workflow IDs are version-controlled under n8n/ with valid JSON structure.
2. Zero committed `credentials` blocks or live credential/account IDs exist in n8n/*.json.
3. Required multi-tenant isolation guards are present in the 6 critical workflows:
   - WF_Common_Isolation_Guard (HHsaJGvWPIAg0JIU)
   - WF_03_Rev_Invoicer (OG1VuU1FG25wg9hy)
   - WF_04_Drive_Catalog (f0w1yNOJCJuRaUic)
   - FlightDeck Real-Time Error Alert System (51wm6aCPgbnUSRSC)
   - Tier3 - Redis Concurrency Lock (cPxWZBdZHekJDIgL)
   - Dynamic Intake Compiler (Tier 1 -> Tier 3) (r8bbxVY8HSCuIl66)
4. All tracked workflows pass scripts/lint_n8n_workflows.py Code v2 static checks.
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

# Canonical inventory of all 21 live workflows on n8n.defiantfungi.com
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
    "HHsaJGvWPIAg0JIU": "WF_Common_Isolation_Guard",
}

FORBIDDEN_CREDENTIAL_TOKENS: tuple[str, ...] = (
    "gXO4TxzGWO2SBo5R",
    "8FHEu6TEkvLJurNu",
    "MSkcwvDpuMpDwZ3E",
    "JD5zSp6ecQFXD9UP",
)


def _node_by_name(wf: dict[str, Any], name: str) -> dict[str, Any] | None:
    for node in wf.get("nodes") or []:
        if isinstance(node, dict) and node.get("name") == name:
            return node
    return None


def check_n8n_directory(n8n_dir: pathlib.Path) -> list[dict[str, str]]:
    """Run drift, schema, secret-hygiene, lint, and guard checks against n8n_dir."""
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

        # Secret & credential hygiene
        for node in wf.get("nodes") or []:
            if isinstance(node, dict) and "credentials" in node:
                findings.append(
                    {
                        "rule": "leaked-credentials-block",
                        "source": path.name,
                        "message": f"Node '{node.get('name')}' contains a live 'credentials' block; strip before committing.",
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

        # Static Code v2 lint
        for lint_issue in lint_n8n_workflows.lint_workflow_data(wf, source=path.name):
            findings.append(
                {
                    "rule": lint_issue["rule"],
                    "source": path.name,
                    "message": lint_issue["message"],
                }
            )

    # Inventory drift check: all 21 live workflow IDs must be tracked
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
        for needle in ("tenant_id", "missing_tenant_id", "fieldit", "CLIENT_ISOLATED", "INTERNAL_TENANT_IDS"):
            if needle.lower() not in js.lower():
                findings.append(
                    {
                        "rule": "guard-missing-tenant-enforcement",
                        "source": seen_ids["HHsaJGvWPIAg0JIU"].name,
                        "message": f"WF_Common_Isolation_Guard missing required tenant guard logic: '{needle}'.",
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
                edge.get("node")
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
                edge.get("node")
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
            edge.get("node")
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

    # Verify canonical CLIENT_ISOLATED output enum (no hyphenated CLIENT-ISOLATED emissions)
    hyphen_output_re = re.compile(
        r"""(?:isolation|classification)\s*[:=]\s*['"]CLIENT-ISOLATED['"]|\?\s*['"]CLIENT-ISOLATED['"]"""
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
                hyphen_output_re.search(js_code)
                or hyphen_output_re.search(json_body)
                or "CLIENT-ISOLATED" in assignments
                or "CLIENT-ISOLATED" in form_fields
            ):
                findings.append(
                    {
                        "rule": "isolation-enum-drift",
                        "source": source_name,
                        "message": (
                            f"Node '{node.get('name')}' emits hyphenated 'CLIENT-ISOLATED'; "
                            "use canonical 'CLIENT_ISOLATED'."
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

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify all 21 n8n workflows are tracked in Git with valid schemas, stripped secrets, and tenant isolation guards."
    )
    parser.add_argument(
        "n8n_dir",
        nargs="?",
        type=pathlib.Path,
        default=pathlib.Path(__file__).resolve().parents[1] / "n8n",
        help="Path to the tracked n8n/ workflow directory.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit findings as JSON.",
    )
    args = parser.parse_args(argv)

    findings = check_n8n_directory(args.n8n_dir)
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
