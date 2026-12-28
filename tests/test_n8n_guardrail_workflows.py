"""Regression tests for patched n8n guardrail nodes, WF_05 audit templates, and Telegram Router keys."""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
N8N_DIR = REPO_ROOT / "n8n"

GUARDRAIL_WORKFLOWS = (
    "WF_01_Lock_Gate_Planner.json",
    "WF_02_Build_Executor.json",
    "WF_03_Rev_Invoicer.json",
    "WF_04_Drive_Catalog.json",
    "WF_05_RSI_Audit.json",
)


def _load_workflow(filename: str) -> dict[str, Any]:
    return json.loads((N8N_DIR / filename).read_text(encoding="utf-8"))


def _get_node(wf: dict[str, Any], name: str) -> dict[str, Any]:
    for node in wf["nodes"]:
        if node.get("name") == name:
            return node
    raise AssertionError(f"Node {name!r} not found in {wf.get('name')}")


def _run_code_node(js_code: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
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


def _run_each_item_code_node(js_code: str, item: dict[str, Any]) -> dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    harness = (
        "const inputItem = { json: JSON.parse(process.argv[1]) };\n"
        "const $input = { item: inputItem };\n"
        "const fn = new Function('$input', " + json.dumps(js_code) + ");\n"
        "const out = fn($input);\n"
        "process.stdout.write(JSON.stringify(out.json));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(item)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _run_isolation_guard(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    guard_wf = _load_workflow("WF_Common_Isolation_Guard.json")
    guard_js = _get_node(guard_wf, "Normalize & Enforce Fail-Closed Isolation")["parameters"]["jsCode"]
    return _run_code_node(guard_js, items)


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_code_nodes_are_n8n_v2_safe(filename: str) -> None:
    wf = _load_workflow(filename)
    for node in wf["nodes"]:
        if node.get("type") == "n8n-nodes-base.code":
            js_code = str(node["parameters"]["jsCode"])
            assert "$input.item" not in js_code, f"Unsafe $input.item in {filename}:{node['name']}"
            assert "process.env" not in js_code, f"Forbidden process.env in {filename}:{node['name']}"


@pytest.mark.parametrize(
    "filename",
    (
        "WF_01_Lock_Gate_Planner.json",
        "WF_02_Build_Executor.json",
        "WF_03_Rev_Invoicer.json",
        "WF_04_Drive_Catalog.json",
        "WF_05_RSI_Audit.json",
    ),
)
def test_downstream_stage_workflows_contain_zero_duplicated_isolation_helpers(filename: str) -> None:
    wf = _load_workflow(filename)
    for node in wf["nodes"]:
        if node.get("type") == "n8n-nodes-base.code":
            js_code = str(node["parameters"]["jsCode"])
            for forbidden in (
                "unwrapPayload",
                "INTERNAL_TENANT_IDS",
                "isFieldItToken",
                "CANONICAL_MATTER_ID_RE",
            ):
                assert forbidden not in js_code, (
                    f"{filename}:{node['name']} must not redefine {forbidden}"
                )


@pytest.mark.parametrize(
    ("filename", "node_name", "expected_isolation"),
    [
        ("WF_01_Lock_Gate_Planner.json", "Guardrail & Boundary Check", "CLIENT-ISOLATED"),
        ("WF_02_Build_Executor.json", "Guardrail & Boundary Check", "CLIENT-ISOLATED"),
        ("WF_03_Rev_Invoicer.json", "Guardrail & Boundary Check", "CLIENT-ISOLATED"),
        ("WF_03_Rev_Invoicer.json", "Compute Invoice & Draft Payload", "CLIENT-ISOLATED"),
        ("WF_04_Drive_Catalog.json", "Guardrail & Boundary Check", "CLIENT-ISOLATED"),
        ("WF_04_Drive_Catalog.json", "Drive Org & Dedup Engine", "CLIENT-ISOLATED"),
        ("WF_05_RSI_Audit.json", "Guardrail & Boundary Check", "CLIENT-ISOLATED"),
    ],
)
def test_downstream_stage_nodes_fail_closed_without_isolation_guard(
    filename: str, node_name: str, expected_isolation: str
) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, node_name)["parameters"]["jsCode"]
    # Invoke directly without isolation_guard_applied=True even when caller claims INTERNAL
    [res] = _run_code_node(
        js_code,
        [
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261226-001",
                "isolation": "INTERNAL",
                "isolated": False,
                "is_external_tenant": False,
                "internal_connectors_allowed": True,
                "qdrant_768d_indexing": True,
                "qdrant_collection": "drive_knowledge_768d",
                "to": "ops@spatialops.example",
                "create_gmail_draft": True,
            }
        ],
    )
    assert res["isolated"] is True
    assert res["isolation"] == expected_isolation
    assert res["is_external_tenant"] is True
    assert res["internal_connectors_allowed"] is False
    assert res["qdrant_768d_indexing"] is False
    assert res["qdrant_collection"] == "BLOCKED"


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_unwraps_webhook_body_and_accepts_direct_json(filename: str) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]

    direct = {
        "tenant_id": "spatialops",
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
        guarded = _run_isolation_guard([payload])
        [res] = _run_code_node(js_code, guarded)
        assert res["ok"] is True
        assert res["invalid_matter_id"] is False
        assert res["matter_id"] == "MAT-20261225-001"
        assert res["isolation"] == "INTERNAL"
        assert res["isolated"] is False
        assert res["qdrant_collection"] == "drive_knowledge_768d"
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
    guarded = _run_isolation_guard(
        [
            {
                "body": {
                    "tenant_id": "spatialops",
                    "matter_id": "MAT-20261225-007",
                    "isolation": iso_value,
                    "brand": "defiantfungi",
                }
            }
        ]
    )
    [res] = _run_code_node(js_code, guarded)
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["qdrant_allowed"] is False
    assert res["qdrant_768d_indexing"] is False
    assert res["allow_qdrant_768d"] is False
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["brand"] == "defiantfungi"


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_client_name_overrides_internal_isolation(filename: str) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    guarded = _run_isolation_guard(
        [
            {
                "tenant_id": "spatialops",
                "matter_id": "MAT-20261225-008",
                "isolation": "INTERNAL",
                "client_name": "Acme Corp",
            }
        ]
    )
    [res] = _run_code_node(js_code, guarded)
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["qdrant_collection"] == "BLOCKED"


@pytest.mark.parametrize("filename", GUARDRAIL_WORKFLOWS)
def test_guardrail_normalizes_camelcase_matter_id_and_enforces_regex(filename: str) -> None:
    wf = _load_workflow(filename)
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]

    guarded_valid = _run_isolation_guard(
        [{"tenant_id": "spatialops", "matterId": "MAT-20261225-042", "isolation": "INTERNAL"}]
    )
    [valid] = _run_code_node(js_code, guarded_valid)
    assert valid["matter_id"] == "MAT-20261225-042"
    assert valid["invalid_matter_id"] is False
    assert valid["ok"] is True

    for bad_id in ("MAT-2026-1", "MAT-20261225-001-EXTRA", "INVALID-123"):
        guarded_bad = _run_isolation_guard(
            [{"tenant_id": "spatialops", "matter_id": bad_id, "isolation": "INTERNAL"}]
        )
        [invalid] = _run_code_node(js_code, guarded_bad)
        assert invalid["invalid_matter_id"] is True
        assert invalid["ok"] is False
        assert invalid["error"] == "invalid_matter_id"


def test_isolation_guard_client_override_default_entity_omitted_matter_and_tenant_precedence() -> None:
    # 1. client_name and client override INTERNAL to CLIENT-ISOLATED and block Qdrant
    for key in ("client_name", "client"):
        [res] = _run_isolation_guard(
            [{"tenant_id": "spatialops", "isolation": "INTERNAL", key: "Acme Corp"}]
        )
        assert res["ok"] is True
        assert res["invalid_matter_id"] is False
        assert res["matter_id"] is None
        assert "error" not in res
        assert res["entity"] == "SpatialOps, LLC"
        assert res["isolation"] == "CLIENT-ISOLATED"
        assert res["isolated"] is True
        assert res["qdrant_768d_indexing"] is False
        assert res["qdrant_collection"] == "BLOCKED"

    # 2. Non-stage caller omitting matter_id receives ok=True, invalid_matter_id=False, default entity
    [omitted] = _run_isolation_guard([{"tenant_id": "spatialops", "isolation": "INTERNAL"}])
    assert omitted["ok"] is True
    assert omitted["rejected"] is False
    assert omitted["tenant_valid"] is True
    assert omitted["invalid_matter_id"] is False
    assert omitted["matter_id"] is None
    assert omitted["entity"] == "SpatialOps, LLC"
    assert "error" not in omitted

    # 3. Tenant rejection precedence over invalid matter_id
    [missing_tenant] = _run_isolation_guard(
        [{"matter_id": "INVALID-MATTER", "isolation": "INTERNAL"}]
    )
    assert missing_tenant["ok"] is False
    assert missing_tenant["rejected"] is True
    assert missing_tenant["tenant_valid"] is False
    assert missing_tenant["error"] == "missing_tenant_id"

    [invalid_tenant] = _run_isolation_guard(
        [{"tenant_id": "../bad", "matter_id": "INVALID-MATTER", "isolation": "INTERNAL"}]
    )
    assert invalid_tenant["ok"] is False
    assert invalid_tenant["rejected"] is True
    assert invalid_tenant["tenant_valid"] is False
    assert invalid_tenant["error"] == "invalid_tenant_id"


@pytest.mark.parametrize(
    ("extra_fields", "expected_matter_id", "expected_invalid", "expected_ok"),
    [
        ({"matter_id": "MAT-20261225-042"}, "MAT-20261225-042", False, True),
        ({"matter_id": "mat-20261225-042"}, "MAT-20261225-042", False, True),
        ({"matterId": "mat-20261225-043"}, "MAT-20261225-043", False, True),
        ({"args": "please run mat-20261225-044 asap"}, "MAT-20261225-044", False, True),
        ({"rawText": "dispatch MAT-20261225-045 today"}, "MAT-20261225-045", False, True),
        ({}, None, False, True),
        ({"matter_id": "MAT-2026-1"}, "MAT-2026-1", True, False),
        ({"matterId": "INVALID-123"}, "INVALID-123", True, False),
    ],
)
def test_stages_01_through_05_produce_identical_matter_id_handling(
    extra_fields: dict[str, Any],
    expected_matter_id: str | None,
    expected_invalid: bool,
    expected_ok: bool,
) -> None:
    payload = {"tenant_id": "spatialops", "isolation": "INTERNAL", **extra_fields}
    guarded = _run_isolation_guard([payload])

    stage_specific_keys = {"stage", "note", "cad_bom", "client_name"}
    normalized_outputs: list[dict[str, Any]] = []

    for filename in GUARDRAIL_WORKFLOWS:
        wf = _load_workflow(filename)
        js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
        [res] = _run_code_node(js_code, guarded)

        assert res["matter_id"] == expected_matter_id
        assert res["invalid_matter_id"] is expected_invalid
        assert res["ok"] is expected_ok
        if expected_invalid:
            assert res["error"] == "invalid_matter_id"
        else:
            assert "error" not in res
        assert res["stage"] == filename.removesuffix(".json")
        assert isinstance(res["note"], str) and res["note"]
        if filename == "WF_02_Build_Executor.json":
            assert isinstance(res["cad_bom"], dict)
        if filename == "WF_03_Rev_Invoicer.json":
            assert res["client_name"] == ""

        normalized_outputs.append(
            {k: v for k, v in res.items() if k not in stage_specific_keys}
        )

    for output in normalized_outputs[1:]:
        assert output == normalized_outputs[0]


def test_drift_check_forbids_canonical_matter_id_re_in_downstream_stages(tmp_path: Path) -> None:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import check_n8n_drift

    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    for fname in ("WF_02_Build_Executor.json", "WF_04_Drive_Catalog.json"):
        wf_path = n8n_copy / fname
        wf_data = json.loads(wf_path.read_text(encoding="utf-8"))
        guard_node = _get_node(wf_data, "Guardrail & Boundary Check")
        guard_node["parameters"]["jsCode"] = (
            "const CANONICAL_MATTER_ID_RE = /^MAT-\\d{8}-\\d{3}$/;\n"
            + guard_node["parameters"]["jsCode"]
        )
        wf_path.write_text(json.dumps(wf_data, indent=2), encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    flagged = {
        f["source"]
        for f in findings
        if f["rule"] == "downstream-duplicate-isolation-helper"
        and "CANONICAL_MATTER_ID_RE" in f["message"]
    }
    assert flagged == {"WF_02_Build_Executor.json", "WF_04_Drive_Catalog.json"}


def test_wf02_preserves_all_build_fields_without_forcing_dry_run() -> None:
    wf = _load_workflow("WF_02_Build_Executor.json")
    js_code = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    guarded = _run_isolation_guard(
        [
            {
                "tenant_id": "slcreations",
                "matter_id": "MAT-20261225-011",
                "content": "Build spec v1",
                "live": True,
                "dry_run": False,
                "brand": "slcreations",
                "cad_archetype": "bracket",
                "isolation": "client_isolated",
            }
        ]
    )
    [res] = _run_code_node(js_code, guarded)
    assert res["content"] == "Build spec v1"
    assert res["live"] is True
    assert res["dry_run"] is False
    assert res["brand"] == "slcreations"
    assert res["cad_archetype"] == "bracket"
    assert res["isolation"] == "CLIENT-ISOLATED"


def test_wf03_preserves_quote_fields_and_computes_non_zero_invoice() -> None:
    wf = _load_workflow("WF_03_Rev_Invoicer.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    compute_js = _get_node(wf, "Compute Invoice & Draft Payload")["parameters"]["jsCode"]

    webhook_payload = {
        "headers": {},
        "body": {
            "tenant_id": "spatialops",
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
    common_guarded = _run_isolation_guard([webhook_payload])
    [guarded] = _run_code_node(guard_js, common_guarded)
    assert guarded["ok"] is True
    assert guarded["gross_amount"] == 1200
    assert guarded["create_gmail_draft"] is True

    [computed] = _run_code_node(compute_js, [guarded])
    assert computed["gross_amount"] == 1200
    assert computed["platform_fee_10pct"] == 120
    assert computed["booking_mgr_fee_25pct"] == 300
    assert computed["net_payout"] == 780
    assert computed["create_gmail_draft"] is False
    assert computed["gmail_draft_blocked"] is True
    assert computed["to"] == "client@example.com"
    assert computed["isolation"] == "CLIENT-ISOLATED"


def test_wf05_preserves_audit_metrics_and_emits_iterate_and_wrapped_templates() -> None:
    wf = _load_workflow("WF_05_RSI_Audit.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    scorer_js = _get_node(wf, "Friction Audit & Priority Scorer")["parameters"]["jsCode"]

    webhook_payload = {
        "headers": {},
        "body": {
            "tenant_id": "spatialops",
            "matter_id": "MAT-20261225-031",
            "errors": ["Build error"],
            "retries": 3,
            "manual_steps": 4,
            "smoke_test_pass_count": 4,
            "isolation": "client_isolated",
            "brand": "spatialops",
        },
    }
    common_guarded = _run_isolation_guard([webhook_payload])
    [guarded] = _run_code_node(guard_js, common_guarded)
    [scored] = _run_code_node(scorer_js, [guarded])
    assert scored["gate"] == "ITERATE"
    assert scored["p1_blockers"] == 2
    assert scored["isolation"] == "CLIENT-ISOLATED"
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


def test_print_batch_workflow_structure_and_routing_contract() -> None:
    wf = _load_workflow("SpatialOps_FlightDeck_Typst_Print_Batch.json")
    assert wf["id"] == "3wZGtTFQILW268ME"
    assert wf["settings"]["errorWorkflow"] == "51wm6aCPgbnUSRSC"

    for node in wf["nodes"]:
        assert "credentials" not in node, f"Credentials must be sanitized in {node.get('name')}"

    encode_node = _get_node(wf, "Encode Payload B")
    assert encode_node["parameters"].get("mode") == "runOnceForEachItem"
    assert "process.env" not in str(encode_node["parameters"]["jsCode"])

    if_node = _get_node(wf, "Valid Print Payload?")
    conds = if_node["parameters"]["conditions"]
    assert conds["options"]["typeValidation"] == "strict"
    assert conds["conditions"][0]["leftValue"] == "={{ $json.valid === true }}"
    assert conds["conditions"][0]["rightValue"] is True
    assert conds["conditions"][0]["operator"] == {"operation": "equals", "type": "boolean"}

    if_branches = wf["connections"]["Valid Print Payload?"]["main"]
    assert if_branches[0][0]["node"] == "POST Host Print Runner"
    assert if_branches[1][0]["node"] == "Respond Invalid Payload (400)"


def test_print_batch_encode_payload_b_accepts_valid_payloads_and_enforces_isolation() -> None:
    wf = _load_workflow("SpatialOps_FlightDeck_Typst_Print_Batch.json")
    js_code = _get_node(wf, "Encode Payload B")["parameters"]["jsCode"]

    # 1. Valid CLIENT-ISOLATED payload attempting to smuggle qdrant_768d_indexing=true
    res_iso = _run_each_item_code_node(
        js_code,
        {
            "isolation": "CLIENT-ISOLATED",
            "isolated": True,
            "qdrant_768d_indexing": False,
            "allow_qdrant_768d": False,
            "payload": {
                "matter_id": "  MAT-20261225-005  ",
                "template": "quote",
                "isolation": "INTERNAL",
                "isolated": False,
                "qdrant_768d_indexing": True,
                "allow_qdrant_768d": True,
            },
        },
    )
    assert res_iso["valid"] is True
    assert res_iso["matter_id"] == "MAT-20261225-005"
    assert res_iso["isolation"] == "CLIENT-ISOLATED"
    assert res_iso["isolated"] is True
    assert res_iso["qdrant_768d_indexing"] is False
    assert res_iso["allow_qdrant_768d"] is False

    decoded_iso = json.loads(base64.b64decode(res_iso["payload_b64"]).decode("utf-8"))
    assert decoded_iso["matter_id"] == "MAT-20261225-005"
    assert decoded_iso["template"] == "quote"
    assert decoded_iso["isolation"] == "CLIENT-ISOLATED"
    assert decoded_iso["isolated"] is True
    assert decoded_iso["qdrant_768d_indexing"] is False
    assert decoded_iso["allow_qdrant_768d"] is False

    # 2. Valid INTERNAL payload encoded as JSON string in `payload`
    res_int = _run_each_item_code_node(
        js_code,
        {
            "isolation": "INTERNAL",
            "isolated": False,
            "qdrant_768d_indexing": True,
            "allow_qdrant_768d": True,
            "payload": json.dumps({"matter_id": "MAT-20261225-009", "dry_run": True}),
        },
    )
    assert res_int["valid"] is True
    assert res_int["matter_id"] == "MAT-20261225-009"
    assert res_int["isolation"] == "INTERNAL"
    assert res_int["isolated"] is False
    assert res_int["qdrant_768d_indexing"] is True
    assert res_int["allow_qdrant_768d"] is True

    decoded_int = json.loads(base64.b64decode(res_int["payload_b64"]).decode("utf-8"))
    assert decoded_int["matter_id"] == "MAT-20261225-009"
    assert decoded_int["dry_run"] is True
    assert decoded_int["qdrant_768d_indexing"] is True
    assert decoded_int["allow_qdrant_768d"] is True


@pytest.mark.parametrize(
    "bad_input",
    [
        {"payload": "{not-valid-json"},
        {"body": "{not-valid-json"},
        {"payload": ""},
        {"payload": None},
        {"payload": [1, 2, 3]},
        {"payload": "[]"},
        {"payload": "null"},
        {"payload": "123"},
        {"payload": 42},
        {"payload": True},
        {"body": [1, 2]},
        {},
        {"matter_id": ""},
        {"matter_id": "   "},
        {"matter_id": "DRAFT"},
        {"matter_id": "INVALID-PRINT-ID"},
        {"matter_id": "MAT-2026-1"},
        {"matter_id": "MAT-20261225-001-EXTRA"},
        {"matter_id": "mat-20261225-001"},
        {"matter_id": 12345},
    ],
)
def test_print_batch_encode_payload_b_rejects_malformed_and_non_canonical_inputs(
    bad_input: dict[str, Any],
) -> None:
    wf = _load_workflow("SpatialOps_FlightDeck_Typst_Print_Batch.json")
    js_code = _get_node(wf, "Encode Payload B")["parameters"]["jsCode"]

    res = _run_each_item_code_node(js_code, bad_input)
    assert res["valid"] is False
    assert isinstance(res.get("error"), str) and res["error"]
    assert isinstance(res.get("message"), str) and res["message"]
    assert "payload_b64" not in res
