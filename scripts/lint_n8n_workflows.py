#!/usr/bin/env python3
"""Static linter for exported n8n workflow JSON definitions.

Checks exported n8n workflows for:
1. Code v2 ``$input.item`` usage outside ``runOnceForEachItem`` mode (crashes in n8n v2).
2. Code v2 unguarded ``$input.first().json`` access without optional chaining.
3. Missing immediate ``IF`` halt gate checking ``rejected`` and ``tenant_valid`` after
   calling ``WF_Common_Isolation_Guard`` (``HHsaJGvWPIAg0JIU``).
4. Silent ``'internal'`` / ``"internal"`` fallbacks for ``tenant_id`` or ``X-Tenant-Id``.
5. Missing ``X-Tenant-Id`` header on tenant-scoped FlightDeck / Print Runner / Tier 3
   worker HTTP callback nodes.
6. Fail-open error alert gating in ``errorTrigger`` workflows.
7. Non-atomic Redis ``GET`` -> ``IF`` -> ``DEL`` lock release chains.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

INPUT_ITEM_RE = re.compile(r"\$input\.item\b")
UNGUARDED_INPUT_FIRST_JSON_RE = re.compile(r"\$input\.first\s*\(\s*\)\s*\.json\b")
TENANT_INTERNAL_FALLBACK_RE = re.compile(
    r"""(?:\btenant_id\b|\btenantId\b|\bsafeTenantId\b)[^;\n,}\]]*(?:\|\||\?\?)\s*['"]internal['"]""",
    re.IGNORECASE,
)
ANY_INTERNAL_FALLBACK_RE = re.compile(r"""(?:\|\||\?\?)\s*['"]internal['"]""", re.IGNORECASE)
FAIL_OPEN_EXTERNAL_TENANT_RE = re.compile(
    r"""Boolean\s*\(\s*tenantId\s*\)\s*&&\s*!INTERNAL_TENANT_IDS\.has\s*\(""",
)
ISOLATION_GUARD_WORKFLOW_ID = "HHsaJGvWPIAg0JIU"
HTTP_NODE_TYPES = frozenset({"n8n-nodes-base.httpRequest", "n8n-nodes-base.httpRequestTool"})


def strip_js_comments(code: str) -> str:
    """Remove JavaScript // and /* */ comments while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(code)
    in_quote: str | None = None

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue

        if ch in ("'", '"', "`"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue

        if ch == "/" and nxt == "/":
            i += 2
            while i < n and code[i] != "\n":
                i += 1
            continue

        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (code[i] == "*" and code[i + 1] == "/"):
                if code[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _extract_workflows(data: Any) -> list[dict[str, Any]]:
    """Normalize single workflow, wrapped {workflow: ...}, or list exports."""
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict) and "nodes" in item]
    if isinstance(data, dict):
        if isinstance(data.get("nodes"), list):
            return [data]
        inner = data.get("workflow")
        if isinstance(inner, dict) and isinstance(inner.get("nodes"), list):
            return [inner]
    return []


def lint_workflow_data(workflow: dict[str, Any], source: str = "<memory>") -> list[dict[str, Any]]:
    """Lint a parsed n8n workflow dict and return a list of violation dicts."""
    findings: list[dict[str, Any]] = []
    workflow_name = str(workflow.get("name") or "<unnamed>")
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return findings

    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("type") != "n8n-nodes-base.code":
            continue

        type_version = node.get("typeVersion", 1)
        try:
            version_num = float(type_version)
        except (TypeError, ValueError):
            version_num = 1.0
        if version_num < 2:
            continue

        node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
        params = node.get("parameters")
        if not isinstance(params, dict):
            params = {}

        mode = str(params.get("mode") or "runOnceForAllItems")
        js_code = params.get("jsCode")
        if not isinstance(js_code, str) or not js_code.strip():
            continue

        cleaned = strip_js_comments(js_code)

        if mode != "runOnceForEachItem" and INPUT_ITEM_RE.search(cleaned):
            findings.append(
                {
                    "rule": "code-v2-input-item-mode-mismatch",
                    "source": source,
                    "workflow": workflow_name,
                    "node": node_name,
                    "mode": mode,
                    "message": (
                        f"Code v2 node '{node_name}' references '$input.item' in '{mode}' mode; "
                        "iterate '$input.all()' with pairedItem metadata instead."
                    ),
                }
            )

        if UNGUARDED_INPUT_FIRST_JSON_RE.search(cleaned):
            findings.append(
                {
                    "rule": "code-v2-unguarded-input-first-json",
                    "source": source,
                    "workflow": workflow_name,
                    "node": node_name,
                    "mode": mode,
                    "message": (
                        f"Code v2 node '{node_name}' accesses '$input.first().json' without optional "
                        "chaining; use '$input.all()' batch loops or '$input.first()?.json ?? {}'."
                    ),
                }
            )

    nodes_by_name: dict[str, dict[str, Any]] = {
        str(n.get("name") or ""): n
        for n in nodes
        if isinstance(n, dict) and n.get("name")
    }
    connections = workflow.get("connections")
    if not isinstance(connections, dict):
        connections = {}

    def _outgoing_targets(from_name: str) -> list[str]:
        entry = connections.get(from_name)
        if not isinstance(entry, dict):
            return []
        main_branches = entry.get("main")
        if not isinstance(main_branches, list):
            return []
        targets: list[str] = []
        for branch in main_branches:
            if not isinstance(branch, list):
                continue
            for edge in branch:
                if isinstance(edge, dict) and isinstance(edge.get("node"), str):
                    targets.append(edge["node"])
        return targets

    is_error_workflow = any(
        isinstance(n, dict) and n.get("type") == "n8n-nodes-base.errorTrigger"
        for n in nodes
    )

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
        node_type = str(node.get("type") or "")
        params = node.get("parameters")
        if not isinstance(params, dict):
            params = {}

        # Rule: Immediate IF halt gate after calling WF_Common_Isolation_Guard
        if (
            node_type == "n8n-nodes-base.executeWorkflow"
            and ISOLATION_GUARD_WORKFLOW_ID in json.dumps(params)
        ):
            next_nodes = [
                nodes_by_name[t]
                for t in _outgoing_targets(node_name)
                if t in nodes_by_name
            ]
            has_valid_gate = any(
                n.get("type") == "n8n-nodes-base.if"
                and "rejected" in json.dumps(n.get("parameters") or {})
                and "tenant_valid" in json.dumps(n.get("parameters") or {})
                for n in next_nodes
            )
            if not has_valid_gate:
                findings.append(
                    {
                        "rule": "isolation-guard-missing-if-gate",
                        "source": source,
                        "workflow": workflow_name,
                        "node": node_name,
                        "mode": "",
                        "message": (
                            f"Node '{node_name}' invokes WF_Common_Isolation_Guard "
                            f"({ISOLATION_GUARD_WORKFLOW_ID}) without an immediate downstream "
                            "IF halt gate verifying both 'rejected' and 'tenant_valid'."
                        ),
                    }
                )

        # Rule: Forbid silent 'internal' fallbacks for tenant_id or X-Tenant-Id
        if node_type == "n8n-nodes-base.code":
            js_code = params.get("jsCode")
            if isinstance(js_code, str) and js_code.strip():
                cleaned_js = strip_js_comments(js_code)
                if TENANT_INTERNAL_FALLBACK_RE.search(cleaned_js):
                    findings.append(
                        {
                            "rule": "tenant-id-internal-fallback",
                            "source": source,
                            "workflow": workflow_name,
                            "node": node_name,
                            "mode": str(params.get("mode") or "runOnceForAllItems"),
                            "message": (
                                f"Code node '{node_name}' falls back to 'internal' for tenant_id; "
                                "require a validated tenant_id instead."
                            ),
                        }
                    )
                if is_error_workflow and FAIL_OPEN_EXTERNAL_TENANT_RE.search(cleaned_js):
                    findings.append(
                        {
                            "rule": "error-alert-fail-open",
                            "source": source,
                            "workflow": workflow_name,
                            "node": node_name,
                            "mode": str(params.get("mode") or "runOnceForAllItems"),
                            "message": (
                                f"Error alert node '{node_name}' treats missing tenant_id as "
                                "non-external (fail-open); default isExternalTenant to true when "
                                "tenant_id is absent or not in INTERNAL_TENANT_IDS."
                            ),
                        }
                    )

        # Rules for HTTP callback nodes: no 'internal' fallback + require X-Tenant-Id
        if node_type in HTTP_NODE_TYPES:
            url = str(params.get("url") or "")
            json_body = str(params.get("jsonBody") or "")
            if TENANT_INTERNAL_FALLBACK_RE.search(json_body):
                findings.append(
                    {
                        "rule": "tenant-id-internal-fallback",
                        "source": source,
                        "workflow": workflow_name,
                        "node": node_name,
                        "mode": "",
                        "message": (
                            f"HTTP node '{node_name}' falls back to 'internal' for tenant_id in "
                            "jsonBody; require the validated tenant_id."
                        ),
                    }
                )

            send_headers = params.get("sendHeaders") is True
            header_params = params.get("headerParameters")
            headers_list = (
                header_params.get("parameters")
                if isinstance(header_params, dict)
                else []
            )
            if not isinstance(headers_list, list):
                headers_list = []

            has_x_tenant_id = False
            for hdr in headers_list:
                if not isinstance(hdr, dict):
                    continue
                hname = str(hdr.get("name") or "").strip().lower()
                hval = str(hdr.get("value") or "").strip()
                if hname == "x-tenant-id":
                    if hval:
                        has_x_tenant_id = True
                    if ANY_INTERNAL_FALLBACK_RE.search(hval):
                        findings.append(
                            {
                                "rule": "tenant-id-internal-fallback",
                                "source": source,
                                "workflow": workflow_name,
                                "node": node_name,
                                "mode": "",
                                "message": (
                                    f"HTTP node '{node_name}' falls back to 'internal' in "
                                    "X-Tenant-Id header; require the validated tenant_id."
                                ),
                            }
                        )

            requires_tenant_header = (
                (":8726/api/" in url and "/api/health" not in url)
                or ":8787/print-batch" in url
                or node_name == "Call Tier 3 Worker"
            )
            if requires_tenant_header and not (send_headers and has_x_tenant_id):
                findings.append(
                    {
                        "rule": "flightdeck-missing-x-tenant-id",
                        "source": source,
                        "workflow": workflow_name,
                        "node": node_name,
                        "mode": "",
                        "message": (
                            f"FlightDeck callback HTTP node '{node_name}' ({url}) must set "
                            "sendHeaders: true and send an explicit 'X-Tenant-Id' header."
                        ),
                    }
                )

        # Rule: Non-atomic Redis GET -> IF -> DEL lock release
        if node_type == "n8n-nodes-base.redis" and params.get("operation") == "get":
            for mid_name in _outgoing_targets(node_name):
                mid_node = nodes_by_name.get(mid_name)
                if not mid_node or mid_node.get("type") != "n8n-nodes-base.if":
                    continue
                for end_name in _outgoing_targets(mid_name):
                    end_node = nodes_by_name.get(end_name)
                    if (
                        end_node
                        and end_node.get("type") == "n8n-nodes-base.redis"
                        and (end_node.get("parameters") or {}).get("operation") == "delete"
                    ):
                        findings.append(
                            {
                                "rule": "redis-non-atomic-lock-release",
                                "source": source,
                                "workflow": workflow_name,
                                "node": node_name,
                                "mode": "",
                                "message": (
                                    f"Redis lock release chains '{node_name}' (GET) -> "
                                    f"'{mid_name}' (IF) -> '{end_name}' (DEL); replace with an "
                                    "atomic Redis Lua compare-and-delete (eval) operation."
                                ),
                            }
                        )

    # Rule: Error alert workflow must gate Telegram alerts behind an IF node
    if is_error_workflow:
        telegram_nodes = {
            str(n.get("name") or "")
            for n in nodes
            if isinstance(n, dict) and n.get("type") == "n8n-nodes-base.telegram" and n.get("name")
        }
        for tg_name in sorted(telegram_nodes):
            incoming_if_gates = [
                nodes_by_name[src_name]
                for src_name in nodes_by_name
                if tg_name in _outgoing_targets(src_name)
                and nodes_by_name[src_name].get("type") == "n8n-nodes-base.if"
            ]
            has_fail_closed_gate = any(
                "allow_internal_telegram" in json.dumps(g.get("parameters") or {})
                and "is_external_tenant" in json.dumps(g.get("parameters") or {})
                for g in incoming_if_gates
            )
            if not has_fail_closed_gate:
                findings.append(
                    {
                        "rule": "error-alert-fail-open",
                        "source": source,
                        "workflow": workflow_name,
                        "node": tg_name,
                        "mode": "",
                        "message": (
                            f"Error workflow Telegram node '{tg_name}' must be gated behind an IF "
                            "node checking 'allow_internal_telegram' and 'is_external_tenant'."
                        ),
                    }
                )

    return findings


def lint_file(path: pathlib.Path) -> list[dict[str, Any]]:
    """Parse and lint a single exported n8n workflow JSON file."""
    source = str(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [
            {
                "rule": "invalid-workflow-json",
                "source": source,
                "workflow": "<parse-error>",
                "node": "<file>",
                "mode": "",
                "message": f"Failed to parse workflow JSON: {exc}",
            }
        ]

    workflows = _extract_workflows(data)
    findings: list[dict[str, Any]] = []
    for wf in workflows:
        findings.extend(lint_workflow_data(wf, source=source))
    return findings


def collect_json_files(paths: list[pathlib.Path]) -> list[pathlib.Path]:
    """Expand directories to sorted *.json files and preserve explicit file paths."""
    collected: list[pathlib.Path] = []
    for path in paths:
        if path.is_dir():
            collected.extend(sorted(p for p in path.rglob("*.json") if p.is_file()))
        else:
            collected.append(path)
    return collected


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Lint exported n8n workflow JSON files for Code v2 $input.item mode mismatches "
            "and unguarded $input.first().json accesses."
        )
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=pathlib.Path,
        help="Workflow JSON file(s) or directory(ies) to lint. Defaults to ./n8n if omitted.",
    )
    parser.add_argument(
        "--repo-root",
        type=pathlib.Path,
        default=None,
        help="Optional repository root directory to also scan top-level *.json workflow files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit findings as machine-readable JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    target_paths: list[pathlib.Path] = list(args.paths)
    if not target_paths:
        default_dir = pathlib.Path(__file__).resolve().parents[1] / "n8n"
        if default_dir.is_dir():
            target_paths = [default_dir]

    files = collect_json_files(target_paths)
    if args.repo_root is not None and args.repo_root.is_dir():
        seen = {p.resolve() for p in files}
        for root_json in sorted(p for p in args.repo_root.glob("*.json") if p.is_file()):
            if root_json.resolve() not in seen:
                files.append(root_json)
                seen.add(root_json.resolve())
    if not files:
        print("n8n workflow lint: no JSON files found to check.", file=sys.stderr)
        return 1

    all_findings: list[dict[str, Any]] = []
    for file_path in files:
        all_findings.extend(lint_file(file_path))

    if args.as_json:
        print(json.dumps({"files_checked": len(files), "findings": all_findings}, indent=2))
        return 1 if all_findings else 0

    if all_findings:
        for finding in all_findings:
            print(
                f"ERROR [{finding['rule']}] {finding['source']} "
                f"({finding['workflow']} :: {finding['node']}): {finding['message']}",
                file=sys.stderr,
            )
        print(
            f"n8n workflow lint failed: {len(all_findings)} issue(s) across {len(files)} file(s).",
            file=sys.stderr,
        )
        return 1

    print(f"n8n workflow lint passed: 0 issue(s) across {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
