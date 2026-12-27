#!/usr/bin/env python3
"""Static linter for exported n8n workflow JSON definitions.

Checks exported n8n workflows for:
1. Code v2 ``$input.item`` usage outside ``runOnceForEachItem`` mode (crashes in n8n v2).
2. Code v2 unguarded ``$input.first().json`` access without optional chaining (throws on
   empty inputs and silently drops items 2..N in batch executions).
3. ``WF_Common_Isolation_Guard`` callers missing an immediate IF gate branching on both
   ``rejected`` and ``tenant_valid``.
4. Intake / email-triage workflows omitting ``WF_Common_Isolation_Guard`` invocation.
5. Qdrant ``/points/scroll``, ``/points/search``, or ``/points/query`` nodes omitting a
   mandatory ``must`` filter matching ``isolation: 'INTERNAL'``.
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
ISOLATION_GUARD_WORKFLOW_ID = "HHsaJGvWPIAg0JIU"
QDRANT_QUERY_ENDPOINT_RE = re.compile(r"/points/(?:scroll|search|query)\b", re.IGNORECASE)
INTAKE_WORKFLOW_RE = re.compile(r"\b(?:intake|email[_ -]?triage)\b", re.IGNORECASE)
QDRANT_MUST_RE = re.compile(r"""["']?must["']?\s*:\s*\[""", re.IGNORECASE)
QDRANT_ISOLATION_INTERNAL_RE = re.compile(
    r"""["']?key["']?\s*:\s*["']isolation["'][\s\S]{0,160}?["']INTERNAL["']""",
    re.IGNORECASE,
)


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


def _is_isolation_guard_call(node: dict[str, Any]) -> bool:
    if node.get("type") != "n8n-nodes-base.executeWorkflow":
        return False
    params = node.get("parameters")
    if not isinstance(params, dict):
        return False
    serialized = json.dumps(params)
    return (
        ISOLATION_GUARD_WORKFLOW_ID in serialized
        or "WF_Common_Isolation_Guard" in serialized
    )


def _is_intake_workflow(workflow: dict[str, Any], source: str) -> bool:
    if str(workflow.get("id") or "").strip() == ISOLATION_GUARD_WORKFLOW_ID:
        return False
    wf_name = str(workflow.get("name") or "")
    if wf_name == "WF_Common_Isolation_Guard":
        return False
    source_name = pathlib.Path(source).name if source and source != "<memory>" else ""
    return bool(INTAKE_WORKFLOW_RE.search(wf_name) or INTAKE_WORKFLOW_RE.search(source_name))


def _lint_isolation_and_qdrant(
    workflow: dict[str, Any],
    nodes: list[Any],
    workflow_name: str,
    source: str,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    connections = workflow.get("connections")
    if not isinstance(connections, dict):
        connections = {}

    nodes_by_name: dict[str, dict[str, Any]] = {
        str(n.get("name")): n
        for n in nodes
        if isinstance(n, dict) and isinstance(n.get("name"), str)
    }

    guard_call_nodes: list[dict[str, Any]] = []

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_name = str(node.get("name") or node.get("id") or "<unnamed-node>")
        node_type = str(node.get("type") or "")
        params = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}

        if _is_isolation_guard_call(node):
            guard_call_nodes.append(node)
            outgoing_branches = (connections.get(node_name) or {}).get("main") or []
            outgoing_targets: list[str] = [
                str(edge.get("node"))
                for branch in outgoing_branches
                if isinstance(branch, list)
                for edge in branch
                if isinstance(edge, dict) and isinstance(edge.get("node"), str)
            ]

            valid_gate = False
            if outgoing_targets:
                all_targets_valid = True
                for target_name in outgoing_targets:
                    target_node = nodes_by_name.get(target_name)
                    if not target_node or target_node.get("type") != "n8n-nodes-base.if":
                        all_targets_valid = False
                        break
                    cond_str = json.dumps(target_node.get("parameters") or {})
                    if "rejected" not in cond_str or "tenant_valid" not in cond_str:
                        all_targets_valid = False
                        break
                    if_main = (connections.get(target_name) or {}).get("main") or []
                    true_targets = {
                        str(e.get("node"))
                        for e in (if_main[0] if len(if_main) > 0 and isinstance(if_main[0], list) else [])
                        if isinstance(e, dict) and isinstance(e.get("node"), str)
                    }
                    false_targets = {
                        str(e.get("node"))
                        for e in (if_main[1] if len(if_main) > 1 and isinstance(if_main[1], list) else [])
                        if isinstance(e, dict) and isinstance(e.get("node"), str)
                    }
                    if not false_targets or (true_targets and false_targets == true_targets):
                        all_targets_valid = False
                        break
                valid_gate = all_targets_valid

            if not valid_gate:
                findings.append(
                    {
                        "rule": "isolation-guard-missing-branch",
                        "source": source,
                        "workflow": workflow_name,
                        "node": node_name,
                        "mode": "",
                        "message": (
                            f"Guard caller '{node_name}' must route directly to an IF node branching "
                            "on both 'rejected' and 'tenant_valid' with a distinct rejection branch."
                        ),
                    }
                )

        if node_type in ("n8n-nodes-base.httpRequest", "n8n-nodes-base.httpRequestTool"):
            url = str(params.get("url") or "")
            if QDRANT_QUERY_ENDPOINT_RE.search(url):
                body_str = str(params.get("jsonBody") or params.get("body") or json.dumps(params))
                has_must = bool(QDRANT_MUST_RE.search(body_str))
                has_internal_iso = bool(QDRANT_ISOLATION_INTERNAL_RE.search(body_str))
                if not (has_must and has_internal_iso):
                    findings.append(
                        {
                            "rule": "qdrant-query-missing-internal-filter",
                            "source": source,
                            "workflow": workflow_name,
                            "node": node_name,
                            "mode": "",
                            "message": (
                                f"Qdrant query node '{node_name}' ({url}) must enforce a 'must' filter "
                                "matching isolation='INTERNAL'."
                            ),
                        }
                    )

    if _is_intake_workflow(workflow, source) and not guard_call_nodes:
        findings.append(
            {
                "rule": "intake-workflow-missing-isolation-guard",
                "source": source,
                "workflow": workflow_name,
                "node": "<workflow>",
                "mode": "",
                "message": (
                    f"Intake workflow '{workflow_name}' must invoke WF_Common_Isolation_Guard "
                    f"({ISOLATION_GUARD_WORKFLOW_ID}) with an explicit IF gate."
                ),
            }
        )

    return findings


def lint_workflow_data(workflow: dict[str, Any], source: str = "<memory>") -> list[dict[str, Any]]:
    """Lint a parsed n8n workflow dict and return a list of violation dicts."""
    findings: list[dict[str, Any]] = []
    workflow_name = str(workflow.get("name") or "<unnamed>")
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return findings

    findings.extend(_lint_isolation_and_qdrant(workflow, nodes, workflow_name, source))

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
