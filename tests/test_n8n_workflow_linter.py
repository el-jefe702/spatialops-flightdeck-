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
    assert {f["rule"] for f in findings} == {
        "isolation-guard-missing-branch",
        "isolation-guard-missing-if-gate",
    }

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
    assert {f["rule"] for f in findings} == {
        "isolation-guard-missing-branch",
        "isolation-guard-missing-if-gate",
    }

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


def test_flags_missing_if_gate_after_isolation_guard(tmp_path: Path) -> None:
    bad_wf = {
        "name": "Missing Gate WF",
        "nodes": [
            {
                "id": "guard-1",
                "name": "Invoke Isolation Guard",
                "type": "n8n-nodes-base.executeWorkflow",
                "parameters": {"workflowId": {"mode": "id", "value": "HHsaJGvWPIAg0JIU"}},
            },
            {
                "id": "work-1",
                "name": "Do Work",
                "type": "n8n-nodes-base.noOp",
                "parameters": {},
            },
        ],
        "connections": {
            "Invoke Isolation Guard": {
                "main": [[{"node": "Do Work", "type": "main", "index": 0}]]
            }
        },
    }
    findings = lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "missing_gate.json", bad_wf))
    assert any(f["rule"] == "isolation-guard-missing-if-gate" for f in findings)

    good_wf = {
        "name": "Gated WF",
        "nodes": [
            bad_wf["nodes"][0],
            {
                "id": "if-1",
                "name": "Isolation Guard Passed?",
                "type": "n8n-nodes-base.if",
                "parameters": {
                    "conditions": {
                        "conditions": [
                            {"leftValue": "={{ $json.rejected !== true && $json.tenant_valid === true }}"}
                        ]
                    }
                },
            },
            {
                "id": "work-1",
                "name": "Do Work",
                "type": "n8n-nodes-base.noOp",
                "parameters": {},
            },
            {
                "id": "halt-1",
                "name": "Halt on Isolation Guard Rejection",
                "type": "n8n-nodes-base.noOp",
                "parameters": {},
            },
        ],
        "connections": {
            "Invoke Isolation Guard": {
                "main": [[{"node": "Isolation Guard Passed?", "type": "main", "index": 0}]]
            },
            "Isolation Guard Passed?": {
                "main": [
                    [{"node": "Do Work", "type": "main", "index": 0}],
                    [{"node": "Halt on Isolation Guard Rejection", "type": "main", "index": 0}],
                ]
            },
        },
    }
    assert lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "gated.json", good_wf)) == []


def test_flags_tenant_id_internal_fallback_and_missing_x_tenant_id(tmp_path: Path) -> None:
    bad_http_wf = {
        "name": "Bad FlightDeck Callback",
        "nodes": [
            {
                "id": "http-1",
                "name": "Call FlightDeck",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://host.docker.internal:8726/api/stage02/generate",
                    "jsonBody": "={{ JSON.stringify({ tenant_id: $json.tenant_id || 'internal' }) }}",
                    "sendHeaders": True,
                    "headerParameters": {
                        "parameters": [
                            {"name": "Accept", "value": "application/json"},
                        ]
                    },
                },
            }
        ],
        "connections": {},
    }
    findings = lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "bad_http.json", bad_http_wf))
    rules = {f["rule"] for f in findings}
    assert "tenant-id-internal-fallback" in rules
    assert "flightdeck-missing-x-tenant-id" in rules

    bad_header_wf = {
        "name": "Bad Header Fallback",
        "nodes": [
            {
                "id": "http-2",
                "name": "Call FlightDeck",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://host.docker.internal:8726/api/stage02c/compile",
                    "sendHeaders": True,
                    "headerParameters": {
                        "parameters": [
                            {"name": "X-Tenant-Id", "value": "={{ $json.tenant_id || 'internal' }}"},
                        ]
                    },
                },
            }
        ],
        "connections": {},
    }
    header_findings = lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "bad_hdr.json", bad_header_wf))
    assert any(f["rule"] == "tenant-id-internal-fallback" for f in header_findings)

    health_wf = {
        "name": "Health Check Only",
        "nodes": [
            {
                "id": "http-health",
                "name": "Check Health",
                "type": "n8n-nodes-base.httpRequest",
                "parameters": {
                    "url": "http://host.docker.internal:8726/api/health",
                    "sendHeaders": True,
                    "headerParameters": {"parameters": [{"name": "Accept", "value": "application/json"}]},
                },
            }
        ],
        "connections": {},
    }
    assert lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "health.json", health_wf)) == []


def test_flags_fail_open_error_alert_and_non_atomic_redis_release(tmp_path: Path) -> None:
    bad_err_wf = {
        "name": "Fail Open Error Workflow",
        "nodes": [
            {"id": "err-trig", "name": "Error Trigger", "type": "n8n-nodes-base.errorTrigger", "parameters": {}},
            {
                "id": "err-code",
                "name": "Classify",
                "type": "n8n-nodes-base.code",
                "typeVersion": 2,
                "parameters": {
                    "jsCode": "const isExternal = (Boolean(tenantId) && !INTERNAL_TENANT_IDS.has(tenantId)); return [];"
                },
            },
            {"id": "err-tg", "name": "Send Telegram Alert", "type": "n8n-nodes-base.telegram", "parameters": {}},
        ],
        "connections": {
            "Error Trigger": {"main": [[{"node": "Classify", "type": "main", "index": 0}]]},
            "Classify": {"main": [[{"node": "Send Telegram Alert", "type": "main", "index": 0}]]},
        },
    }
    err_findings = lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "bad_err.json", bad_err_wf))
    assert [f["rule"] for f in err_findings].count("error-alert-fail-open") == 2

    bad_redis_wf = {
        "name": "Non-Atomic Lock",
        "nodes": [
            {"id": "r-get", "name": "Verify Lock", "type": "n8n-nodes-base.redis", "parameters": {"operation": "get"}},
            {"id": "r-if", "name": "Still Owns?", "type": "n8n-nodes-base.if", "parameters": {}},
            {"id": "r-del", "name": "Delete Lock", "type": "n8n-nodes-base.redis", "parameters": {"operation": "delete"}},
        ],
        "connections": {
            "Verify Lock": {"main": [[{"node": "Still Owns?", "type": "main", "index": 0}]]},
            "Still Owns?": {"main": [[{"node": "Delete Lock", "type": "main", "index": 0}]]},
        },
    }
    redis_findings = lint_n8n_workflows.lint_file(_write_workflow(tmp_path, "bad_redis.json", bad_redis_wf))
    assert any(f["rule"] == "redis-non-atomic-lock-release" for f in redis_findings)


def test_directory_lint_validates_cross_file_execute_workflow_references(tmp_path: Path) -> None:
    n8n_dir = tmp_path / "n8n"
    n8n_dir.mkdir()

    target_wf = {
        "id": "CMBEj0ILCA4a8fL6",
        "name": "WF_Billing_Checkout_Portal",
        "nodes": [
            {
                "id": "trig-1",
                "name": "When Executed by Another Workflow",
                "type": "n8n-nodes-base.executeWorkflowTrigger",
                "parameters": {},
            }
        ],
        "connections": {},
    }
    valid_caller = {
        "id": "OG1VuU1FG25wg9hy",
        "name": "WF_03_Rev_Invoicer",
        "nodes": [
            {
                "id": "exec-1",
                "name": "Invoke WF_Billing_Checkout_Portal",
                "type": "n8n-nodes-base.executeWorkflow",
                "parameters": {
                    "source": "database",
                    "workflowId": {"__rl": True, "mode": "id", "value": "CMBEj0ILCA4a8fL6"},
                },
            }
        ],
        "connections": {},
    }

    _write_workflow(n8n_dir, "WF_Billing_Checkout_Portal.json", target_wf)
    _write_workflow(n8n_dir, "WF_03_Rev_Invoicer.json", valid_caller)

    ok_proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(n8n_dir)],
        capture_output=True,
        text=True,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr

    # Replace target with a placeholder/unknown workflowId -> directory lint fails closed
    bad_caller = {
        "id": "OG1VuU1FG25wg9hy",
        "name": "WF_03_Rev_Invoicer",
        "nodes": [
            {
                "id": "exec-1",
                "name": "Invoke WF_Billing_Checkout_Portal",
                "type": "n8n-nodes-base.executeWorkflow",
                "parameters": {
                    "source": "database",
                    "workflowId": {"__rl": True, "mode": "id", "value": "bChK9pQ2mN7vX4rL"},
                },
            },
            {
                "id": "exec-2",
                "name": "Invoke Unknown String Ref",
                "type": "n8n-nodes-base.executeWorkflow",
                "parameters": {
                    "source": "database",
                    "workflowId": "nonExistentId99",
                },
            },
        ],
        "connections": {},
    }
    _write_workflow(n8n_dir, "WF_03_Rev_Invoicer.json", bad_caller)

    bad_proc = subprocess.run(
        [sys.executable, str(LINTER_SCRIPT), str(n8n_dir)],
        capture_output=True,
        text=True,
    )
    assert bad_proc.returncode == 1
    assert "execute-workflow-unknown-target" in bad_proc.stderr
    assert "bChK9pQ2mN7vX4rL" in bad_proc.stderr
    assert "nonExistentId99" in bad_proc.stderr
