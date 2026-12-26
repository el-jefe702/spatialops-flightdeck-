"""Regression tests for patched n8n guardrail nodes, WF_05 audit templates, and Telegram Router keys."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
N8N_DIR = REPO_ROOT / "n8n"

GUARDRAIL_WORKFLOWS = (
    "WF_01_Lock_Gate_Planner.json",
    "WF_02_Build_Executor.json",
    "WF_03_Rev_Invoicer.json",
    "WF_05_RSI_Audit.json",
)


def _load_workflow(filename: str) -> Dict[str, Any]:
    return json.loads((N8N_DIR / filename).read_text(encoding="utf-8"))


def _get_node(wf: Dict[str, Any], name: str) -> Dict[str, Any]:
    for node in wf["nodes"]:
        if node.get("name") == name:
            return node
    raise AssertionError(f"Node {name!r} not found in {wf.get('name')}")


def _run_code_node(js_code: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    # Intentionally omit $input.item to enforce n8n v2 runOnceForAllItems safety.
    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0] };\n"
        "const $getWorkflowStaticData = () => ({});\n"
        "const fn = new Function('$input', '$getWorkflowStaticData', " + json.dumps(js_code) + ");\n"
        "const out = fn($input, $getWorkflowStaticData);\n"
        "process.stdout.write(JSON.stringify(out.map(x => x.json)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_code_nodes_are_n8n_v2_safe(filename: str) -> None:
    wf = _load_workflow(filename)
    for node in wf["nodes"]:
        if node.get("type") == "n8n-nodes-base.code":
            js_code = str(node["parameters"]["jsCode"])
            assert "$input.item" not in js_code, f"Unsafe $input.item in {filename}:{node['name']}"
            assert "process.env" not in js_code, f"Forbidden process.env in {filename}:{node['name']}"


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_unwraps_webhook_body_and_accepts_direct_json(filename: str) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]

    direct = {
        "matter_id": "MAT-20261225-001",
        "isolation": "INTERNAL",
        "brand": "spatialops",
        "content": "Direct spec",
        "live": True,
        "dry_run": False,
        "cad_archetype": "enclosure",
    }
    webhook_obj = {"headers": {"authorization": "redacted"}, "query": {}, "body": dict(direct)}
    webhook_str = {"headers": {}, "query": {}, "body": json.dumps(direct)}

    for payload in (direct, webhook_obj, webhook_str):
        [res] = _run_code_node(js_code, [payload])
        assert res["ok"] is True
        assert res["invalid_matter_id"] is False
        assert res["matter_id"] == "MAT-20261225-001"
        assert res["isolation"] == "INTERNAL"
        assert res["brand"] == "spatialops"
        assert res["content"] == "Direct spec"
        assert res["live"] is True
        assert res["dry_run"] is False
        assert res["cad_archetype"] == "enclosure"


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
@pytest.mark.parametrize(
    "iso_value",
    ["client_isolated", "Client_Isolated", "CLIENT_ISOLATED", "client-isolated", "CLIENT-ISOLATED"],
)
def test_guardrail_case_insensitive_client_isolated_preserves_brand(
    filename: str, iso_value: str
) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    [res] = _run_code_node(
        js_code,
        [
            {
                "body": {
                    "matter_id": "MAT-20261225-007",
                    "isolation": iso_value,
                    "brand": "defiantfungi",
                }
            }
        ],
    )
    assert res["isolation"] == "CLIENT_ISOLATED"
    assert res["isolated"] is True
    assert res["qdrant_allowed"] is False
    assert res["qdrant_768d_indexing"] is False
    assert res["allow_qdrant_768d"] is False
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["brand"] == "defiantfungi"


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_normalizes_camelcase_matter_id_and_enforces_regex(filename: str) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]

    [valid] = _run_code_node(js_code, [{"matterId": "MAT-20261225-042", "isolation": "INTERNAL"}])
    assert valid["matter_id"] == "MAT-20261225-042"
    assert valid["invalid_matter_id"] is False
    assert valid["ok"] is True

    for bad_id in ("MAT-2026-1", "MAT-20261225-001-EXTRA", "INVALID-123"):
        [invalid] = _run_code_node(js_code, [{"matter_id": bad_id, "isolation": "INTERNAL"}])
        assert invalid["invalid_matter_id"] is True
        assert invalid["ok"] is False
        assert invalid["error"] == "invalid_matter_id"


def test_wf02_preserves_all_build_fields_without_forcing_dry_run() -> None:
    wf = _load_workflow("WF_02_Build_Executor.json")
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    [res] = _run_code_node(
        js_code,
        [
            {
                "matter_id": "MAT-20261225-011",
                "content": "Build spec v1",
                "live": True,
                "dry_run": False,
                "brand": "slcreations",
                "cad_archetype": "bracket",
                "isolation": "client_isolated",
            }
        ],
    )
    assert res["content"] == "Build spec v1"
    assert res["live"] is True
    assert res["dry_run"] is False
    assert res["brand"] == "slcreations"
    assert res["cad_archetype"] == "bracket"
    assert res["isolation"] == "CLIENT_ISOLATED"


def test_wf03_preserves_quote_fields_and_computes_non_zero_invoice() -> None:
    wf = _load_workflow("WF_03_Rev_Invoicer.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    compute_js = _get_node(wf, "Compute Invoice & Draft Payload")["parameters"]["jsCode"]

    webhook_payload = {
        "headers": {},
        "body": {
            "matter_id": "MAT-20261225-021",
            "mode": "MODE_1_QUOTE",
            "gross_amount": 1200,
            "is_field_nation": True,
            "to": "client@example.com",
            "create_gmail_draft": True,
            "isolation": "client_isolated",
            "brand": "spatialops",
        },
    }
    [guarded] = _run_code_node(guard_js, [webhook_payload])
    assert guarded["ok"] is True
    assert guarded["gross_amount"] == 1200
    assert guarded["create_gmail_draft"] is True

    [computed] = _run_code_node(compute_js, [guarded])
    assert computed["gross_amount"] == 1200
    assert computed["platform_fee_10pct"] == 120
    assert computed["booking_mgr_fee_25pct"] == 300
    assert computed["net_payout"] == 780
    assert computed["create_gmail_draft"] is True
    assert computed["to"] == "client@example.com"
    assert computed["isolation"] == "CLIENT_ISOLATED"


def test_wf05_preserves_audit_metrics_and_emits_iterate_and_wrapped_templates() -> None:
    wf = _load_workflow("WF_05_RSI_Audit.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    scorer_js = _get_node(wf, "Friction Audit & Priority Scorer")["parameters"]["jsCode"]

    webhook_payload = {
        "headers": {},
        "body": {
            "matter_id": "MAT-20261225-031",
            "errors": ["Build error"],
            "retries": 3,
            "manual_steps": 4,
            "smoke_test_pass_count": 4,
            "isolation": "client_isolated",
            "brand": "spatialops",
        },
    }
    [guarded] = _run_code_node(guard_js, [webhook_payload])
    [scored] = _run_code_node(scorer_js, [guarded])
    assert scored["gate"] == "ITERATE"
    assert scored["p1_blockers"] == 2
    assert scored["isolation"] == "CLIENT_ISOLATED"
    assert scored["brand"] == "spatialops"

    for node_name in ("Emit SHIP (Call a Win)", "Emit ITERATE (P1-P3 Action List)"):
        set_node = _get_node(wf, node_name)
        assignments = {a["name"]: a["value"] for a in set_node["parameters"]["assignments"]["assignments"]}
        ledger = assignments["markdown_ledger_entry"]
        assert ledger.startswith("={{"), f"{node_name} markdown_ledger_entry must start with '={{'"
        assert ledger.endswith("}}"), f"{node_name} markdown_ledger_entry must end with '}}'"
        assert re.search(r"new Date\(\)\.toISOString\(\)", ledger)


def test_telegram_router_sends_snake_case_matter_id_for_lock_and_quote() -> None:
    wf = _load_workflow("SpatialOps_FlightDeck_Telegram_Router.json")
    parse_js = _get_node(wf, "Parse Command")["parameters"]["jsCode"]
    [parsed] = _run_code_node(
        parse_js,
        [{"message": {"chat": {"id": 7935209535}, "from": {"id": 7935209535, "username": "op"}, "text": "/quote MAT-20261225-099 1200"}}],
    )
    assert parsed["matter_id"] == "MAT-20261225-099"
    assert parsed["command"] == "/quote"

    for node_name in ("HTTP /lock", "HTTP /quote"):
        http_node = _get_node(wf, node_name)
        json_body = str(http_node["parameters"]["jsonBody"])
        assert "matter_id:" in json_body, f"{node_name} must send snake_case matter_id"
        assert "matterId:" not in json_body, f"{node_name} must not send camelCase matterId key"
