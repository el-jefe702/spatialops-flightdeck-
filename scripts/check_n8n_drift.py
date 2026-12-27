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

DOWNSTREAM_STAGE_WORKFLOW_IDS: tuple[str, ...] = (
    "k4gKKV54CGcuktuG",  # WF_01_Lock_Gate_Planner
    "SFqWe8jCsfwMZE1O",  # WF_02_Build_Executor
    "OG1VuU1FG25wg9hy",  # WF_03_Rev_Invoicer
    "f0w1yNOJCJuRaUic",  # WF_04_Drive_Catalog
    "ndJSFOaHQ1kRG6JR",  # WF_05_RSI_Audit
)

FORBIDDEN_DOWNSTREAM_HELPERS_RE = re.compile(
    r"\b(INTERNAL_TENANT_IDS|isFieldItToken|unwrapPayload)\b"
)
FORBIDDEN_COMPILER_MERGE_HELPERS_RE = re.compile(
    r"\b(INTERNAL_TENANT_IDS|isFieldItToken|FIELDIT_NORMALIZED_TOKENS)\b"
)

STANDALONE_ISOLATION_NODES: tuple[tuple[str, str], ...] = (
    ("r8bbxVY8HSCuIl66", "Normalize Tier 1 Isolation"),
    ("51wm6aCPgbnUSRSC", "Classify Tenant Error Context"),
)


def _node_by_name(wf: dict[str, Any], name: str) -> dict[str, Any] | None:
    for node in wf.get("nodes") or []:
        if isinstance(node, dict) and node.get("name") == name:
            return node
    return None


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
    canonical_internal_tenants: set[str] | None = None
    canonical_fieldit_tokens: set[str] | None = None
    if guard_wf:
        node = _node_by_name(guard_wf, "Normalize & Enforce Fail-Closed Isolation")
        js = str((node or {}).get("parameters", {}).get("jsCode") or "")
        for needle in (
            "tenant_id",
            "missing_tenant_id",
            "fieldit",
            "whitelabel",
            "CLIENT-ISOLATED",
            "INTERNAL_TENANT_IDS",
            "FIELDIT_NORMALIZED_TOKENS",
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

    # Downstream stage workflows (WF_01..WF_05) must consume WF_Common_Isolation_Guard
    # and must not redefine inline INTERNAL_TENANT_IDS, isFieldItToken, or unwrapPayload.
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
        cleaned_merge = lint_n8n_workflows.strip_js_comments(js)
        for helper in sorted(set(FORBIDDEN_COMPILER_MERGE_HELPERS_RE.findall(cleaned_merge))):
            findings.append(
                {
                    "rule": "compiler-duplicate-isolation-helper",
                    "source": seen_ids["r8bbxVY8HSCuIl66"].name,
                    "message": (
                        f"Dynamic Intake Compiler 'Merge Intake JSON' defines duplicate '{helper}'; "
                        "read normalized isolation fields from $('Normalize Tier 1 Isolation') instead."
                    ),
                }
            )
        if "Normalize Tier 1 Isolation" not in cleaned_merge:
            findings.append(
                {
                    "rule": "compiler-missing-tier1-isolation-ref",
                    "source": seen_ids["r8bbxVY8HSCuIl66"].name,
                    "message": "Dynamic Intake Compiler 'Merge Intake JSON' must read normalized isolation fields from $('Normalize Tier 1 Isolation').",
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
