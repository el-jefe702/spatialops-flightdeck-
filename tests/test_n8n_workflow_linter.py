"""Unit tests for the standalone n8n workflow JSON static linter."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LINTER_SCRIPT = REPO_ROOT / "scripts" / "lint_n8n_workflows.py"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import lint_n8n_workflows  # noqa: E402


def _make_workflow(
    *,
    js_code: str,
    mode: str | None = None,
    type_version: int = 2,
    workflow_name: str = "Test Workflow",
    node_name: str = "Test Code Node",
) -> dict[str, Any]:
    params: dict[str, Any] = {"jsCode": js_code}
    if mode is not None:
        params["mode"] = mode
    return {
        "name": workflow_name,
        "nodes": [
            {
                "id": "code-1",
                "name": node_name,
                "type": "n8n-nodes-base.code",
                "typeVersion": type_version,
                "position": [240, 240],
                "parameters": params,
            }
        ],
        "connections": {},
    }


def _write_workflow(tmp_path: Path, filename: str, wf: dict[str, Any]) -> Path:
    path = tmp_path / filename
    path.write_text(json.dumps(wf, indent=2), encoding="utf-8")
    return path


def test_flags_input_item_with_unset_mode(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const inp = $input.item.json || {}; return [{ json: inp }];",
        mode=None,
    )
    path = _write_workflow(tmp_path, "bad_unset_mode.json", wf)
    findings = lint_n8n_workflows.lint_file(path)
    assert len(findings) == 1
    assert findings[0]["rule"] == "code-v2-input-item-mode-mismatch"
    assert findings[0]["mode"] == "runOnceForAllItems"


def test_flags_input_item_with_explicit_run_once_for_all_items(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const inp = $input.item.json || {}; return [{ json: inp }];",
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "bad_all_items_mode.json", wf)
    findings = lint_n8n_workflows.lint_file(path)
    assert len(findings) == 1
    assert findings[0]["rule"] == "code-v2-input-item-mode-mismatch"


def test_allows_input_item_in_run_once_for_each_item_mode(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const inp = $input.item.json || {}; return { json: inp };",
        mode="runOnceForEachItem",
    )
    path = _write_workflow(tmp_path, "ok_each_item_mode.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


@pytest.mark.parametrize(
    "js_code",
    [
        "const raw = $input.first().json || {}; return [{ json: raw }];",
        "const raw = String($input.first().json?.response || ''); return [{ json: { raw } }];",
        "const x = $input.first( ).json; return [{ json: x }];",
    ],
)
def test_flags_unguarded_input_first_json(tmp_path: Path, js_code: str) -> None:
    wf = _make_workflow(js_code=js_code, mode="runOnceForAllItems")
    path = _write_workflow(tmp_path, "bad_first_json.json", wf)
    findings = lint_n8n_workflows.lint_file(path)
    assert len(findings) == 1
    assert findings[0]["rule"] == "code-v2-unguarded-input-first-json"


def test_allows_optional_chained_input_first_json(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code="const raw = $input.first()?.json ?? {}; return [{ json: raw }];",
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "ok_optional_first.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


def test_allows_batch_all_items_loop_with_paired_item(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code=(
            "return $input.all().map((item, index) => ({\n"
            "  json: { ...(item?.json ?? {}), ok: true },\n"
            "  pairedItem: { item: index }\n"
            "}));"
        ),
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "ok_batch_loop.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


def test_ignores_commented_out_patterns(tmp_path: Path) -> None:
    wf = _make_workflow(
        js_code=(
            "// Replaced $input.item.json and $input.first().json with $input.all()\n"
            "/* Legacy: $input.item.json */\n"
            "return $input.all().map((item, index) => ({ json: item?.json ?? {}, pairedItem: { item: index } }));"
        ),
        mode="runOnceForAllItems",
    )
    path = _write_workflow(tmp_path, "ok_comments.json", wf)
    assert lint_n8n_workflows.lint_file(path) == []


def test_cli_exits_nonzero_on_negative_fixtures_and_zero_on_clean_exports(tmp_path: Path) -> None:
    bad_path = _write_workflow(
        tmp_path,
        "bad.json",
        _make_workflow(
            js_code="const a = $input.item.json; const b = $input.first().json; return [{ json: { a, b } }];"
        ),
    )
    good_path = _write_workflow(
        tmp_path,
        "good.json",
        _make_workflow(
            js_code="return $input.all().map((item, index) => ({ json: item?.json ?? {}, pairedItem: { item: index } }));",
            mode="runOnceForAllItems",
        ),
    )

    bad_proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(bad_path)],
        capture_output=True,
        text=True,
    )
    assert bad_proc.returncode == 1
    assert "code-v2-input-item-mode-mismatch" in bad_proc.stderr
    assert "code-v2-unguarded-input-first-json" in bad_proc.stderr

    good_proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(good_path)],
        capture_output=True,
        text=True,
    )
    assert good_proc.returncode == 0
    assert "0 issue(s)" in good_proc.stdout


def test_repo_n8n_workflows_pass_linter() -> None:
    proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(REPO_ROOT / "n8n"), "--repo-root", str(REPO_ROOT)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


def _make_guard_caller_workflow(
    *,
    workflow_name: str = "Test Guard Caller",
    if_conditions: list[dict[str, Any]] | None = None,
    include_if_gate: bool = True,
    false_targets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = [
        {
            "id": "guard-1",
            "name": "Invoke Isolation Guard",
            "type": "n8n-nodes-base.executeWorkflow",
            "typeVersion": 1.2,
            "position": [200, 200],
            "parameters": {
                "source": "database",
                "workflowId": {"__rl": True, "value": "HHsaJGvWPIAg0JIU", "mode": "id"},
            },
        },
        {
            "id": "down-1",
            "name": "Downstream Work",
            "type": "n8n-nodes-base.noOp",
            "typeVersion": 1,
            "position": [600, 200],
            "parameters": {},
        },
    ]
    if include_if_gate:
        conds = if_conditions if if_conditions is not None else [
            {
                "id": "c1",
                "leftValue": "={{ $json.rejected !== true }}",
                "rightValue": True,
                "operator": {"type": "boolean", "operation": "equals"},
            },
            {
                "id": "c2",
                "leftValue": "={{ $json.tenant_valid !== false }}",
                "rightValue": True,
                "operator": {"type": "boolean", "operation": "equals"},
            },
        ]
        nodes.extend(
            [
                {
                    "id": "if-1",
                    "name": "Isolation Guard Accepted?",
                    "type": "n8n-nodes-base.if",
                    "typeVersion": 2.2,
                    "position": [400, 200],
                    "parameters": {"conditions": {"combinator": "and", "conditions": conds}},
                },
                {
                    "id": "rej-1",
                    "name": "Respond Invalid Tenant (400)",
                    "type": "n8n-nodes-base.respondToWebhook",
                    "typeVersion": 1.5,
                    "position": [600, 400],
                    "parameters": {"respondWith": "json", "options": {"responseCode": 400}},
                },
            ]
        )
        connections: dict[str, Any] = {
            "Invoke Isolation Guard": {
                "main": [[{"node": "Isolation Guard Accepted?", "type": "main", "index": 0}]]
            },
            "Isolation Guard Accepted?": {
                "main": [
                    [{"node": "Downstream Work", "type": "main", "index": 0}],
                    false_targets
                    if false_targets is not None
                    else [{"node": "Respond Invalid Tenant (400)", "type": "main", "index": 0}],
                ]
            },
        }
    else:
        connections = {
            "Invoke Isolation Guard": {
                "main": [[{"node": "Downstream Work", "type": "main", "index": 0}]]
            }
        }
    return {"name": workflow_name, "nodes": nodes, "connections": connections}


def test_flags_guard_caller_without_if_gate_or_incomplete_conditions(tmp_path: Path) -> None:
    # 1. Direct connection skipping IF gate
    no_gate_path = _write_workflow(
        tmp_path, "no_gate.json", _make_guard_caller_workflow(include_if_gate=False)
    )
    findings = lint_n8n_workflows.lint_file(no_gate_path)
    assert [f["rule"] for f in findings] == ["isolation-guard-missing-branch"]

    # 2. IF gate checks rejected but omits tenant_valid
    partial_path = _write_workflow(
        tmp_path,
        "partial_gate.json",
        _make_guard_caller_workflow(
            if_conditions=[
                {
                    "id": "c1",
                    "leftValue": "={{ $json.rejected !== true }}",
                    "rightValue": True,
                    "operator": {"type": "boolean", "operation": "equals"},
                }
            ]
        ),
    )
    findings = lint_n8n_workflows.lint_file(partial_path)
    assert [f["rule"] for f in findings] == ["isolation-guard-missing-branch"]

    # 3. IF gate has empty False branch
    empty_false_path = _write_workflow(
        tmp_path, "empty_false.json", _make_guard_caller_workflow(false_targets=[])
    )
    findings = lint_n8n_workflows.lint_file(empty_false_path)
    assert [f["rule"] for f in findings] == ["isolation-guard-missing-branch"]

    # 4. Clean guard caller passes
    good_path = _write_workflow(tmp_path, "good_gate.json", _make_guard_caller_workflow())
    assert lint_n8n_workflows.lint_file(good_path) == []


def test_flags_intake_workflow_missing_isolation_guard(tmp_path: Path) -> None:
    bad_intake = {
        "name": "Custom Intake Pipeline",
        "nodes": [
            {
                "id": "n1",
                "name": "Normalize Intake",
                "type": "n8n-nodes-base.noOp",
                "typeVersion": 1,
                "position": [200, 200],
                "parameters": {},
            }
        ],
        "connections": {},
    }
    bad_path = _write_workflow(tmp_path, "Custom_Intake.json", bad_intake)
    findings = lint_n8n_workflows.lint_file(bad_path)
    assert [f["rule"] for f in findings] == ["intake-workflow-missing-isolation-guard"]

    bad_triage = {
        "name": "Gmail Important Email Triage",
        "nodes": bad_intake["nodes"],
        "connections": {},
    }
    triage_path = _write_workflow(tmp_path, "Gmail_Important_Email_Triage.json", bad_triage)
    findings = lint_n8n_workflows.lint_file(triage_path)
    assert [f["rule"] for f in findings] == ["intake-workflow-missing-isolation-guard"]

    good_intake_path = _write_workflow(
        tmp_path,
        "Good_Intake.json",
        _make_guard_caller_workflow(workflow_name="Custom Intake Pipeline"),
    )
    assert lint_n8n_workflows.lint_file(good_intake_path) == []


def test_flags_qdrant_scroll_or_search_without_internal_must_filter(tmp_path: Path) -> None:
    bad_scroll = {
        "name": "Assistant Test",
        "nodes": [
            {
                "id": "q1",
                "name": "Query_Qdrant_Knowledge",
                "type": "n8n-nodes-base.httpRequestTool",
                "typeVersion": 4.2,
                "position": [200, 200],
                "parameters": {
                    "url": "http://qdrant:6333/collections/drive_knowledge_768d/points/scroll",
                    "jsonBody": "={{ JSON.stringify({ limit: 5, filter: { should: [{ key: 'summary', match: { text: 'foo' } }] } }) }}",
                },
            }
        ],
        "connections": {},
    }
    bad_path = _write_workflow(tmp_path, "bad_qdrant.json", bad_scroll)
    findings = lint_n8n_workflows.lint_file(bad_path)
    assert [f["rule"] for f in findings] == ["qdrant-query-missing-internal-filter"]

    good_scroll = {
        "name": "Assistant Test",
        "nodes": [
            {
                "id": "q1",
                "name": "Query_Qdrant_Knowledge",
                "type": "n8n-nodes-base.httpRequestTool",
                "typeVersion": 4.2,
                "position": [200, 200],
                "parameters": {
                    "url": "http://qdrant:6333/collections/drive_knowledge_768d/points/scroll",
                    "jsonBody": "={{ JSON.stringify({ limit: 5, filter: { must: [{ key: 'isolation', match: { value: 'INTERNAL' } }], should: [{ key: 'summary', match: { text: 'foo' } }] } }) }}",
                },
            }
        ],
        "connections": {},
    }
    good_path = _write_workflow(tmp_path, "good_qdrant.json", good_scroll)
    assert lint_n8n_workflows.lint_file(good_path) == []


def test_cli_repo_root_catches_root_level_workflow_lint_violations(tmp_path: Path) -> None:
    n8n_dir = tmp_path / "n8n"
    n8n_dir.mkdir()
    _write_workflow(
        n8n_dir,
        "clean.json",
        _make_workflow(
            js_code="return $input.all().map((item, index) => ({ json: item?.json ?? {}, pairedItem: { item: index } }));",
            mode="runOnceForAllItems",
        ),
    )
    _write_workflow(
        tmp_path,
        "n8n-stale-root.json",
        _make_workflow(js_code="const raw = $input.first().json || {}; return [{ json: raw }];"),
    )

    proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(n8n_dir), "--repo-root", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "code-v2-unguarded-input-first-json" in proc.stderr
    assert "n8n-stale-root.json" in proc.stderr
