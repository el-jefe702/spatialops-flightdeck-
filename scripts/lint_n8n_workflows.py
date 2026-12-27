#!/usr/bin/env python3
"""Static linter for exported n8n workflow JSON definitions.

Checks n8n-nodes-base.code v2 nodes for:
1. ``$input.item`` usage outside ``runOnceForEachItem`` mode (crashes in n8n v2).
2. Unguarded ``$input.first().json`` access without optional chaining (throws on
   empty inputs and silently drops items 2..N in batch executions).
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
